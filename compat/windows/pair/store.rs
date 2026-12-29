//! Only the per-user, per-application directories mounted by the disposable VM.
//! No fallback to a user home directory or the system registry.
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions, TryLockError};
use std::io::{self, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::fs::{FileExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

pub const QUERY: u32 = 1;
pub const SET: u32 = 2;
pub const TEXT: u32 = 1;
pub const DWORD: u32 = 4;
pub const MODIFY: u32 = 2;
pub const SYNCHRONIZE: u32 = 0x0010_0000;
const LIMIT: u64 = 32768;
pub const GENERATION: u32 = if cfg!(feature = "next-profile") { 2 } else { 1 };

fn deny() -> io::Error {
    io::ErrorKind::PermissionDenied.into()
}
fn invalid() -> io::Error {
    io::ErrorKind::InvalidData.into()
}
fn missing() -> io::Error {
    io::ErrorKind::NotFound.into()
}

fn own_private(meta: &fs::Metadata) -> bool {
    // SAFETY: geteuid has no arguments.
    meta.mode() & 0o077 == 0 && meta.uid() == unsafe { libc::geteuid() }
}

#[derive(Clone, Debug)]
pub struct Directory(PathBuf);
impl Directory {
    pub fn private(path: &Path) -> io::Result<Self> {
        let stat = fs::symlink_metadata(path)?;
        if !stat.is_dir() || !own_private(&stat) || path.canonicalize()? != path {
            return Err(deny());
        }
        Ok(Self(path.to_owned()))
    }

    fn file(&self, name: &str, create: bool) -> io::Result<File> {
        let f = OpenOptions::new()
            .read(true)
            .write(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .create(create)
            .open(self.0.join(name))?;
        let meta = f.metadata()?;
        if !meta.is_file() || meta.nlink() != 1 || !own_private(&meta) || meta.len() > LIMIT {
            return Err(deny());
        }
        Ok(f)
    }

    fn lock(&self) -> io::Result<File> {
        let f = self.file("gate", true)?;
        f.lock()?;
        Ok(f)
    }

    /// Hold for a complete application invocation, including the helper.
    /// Converting a live group of processes is never permitted.
    pub fn session(&self) -> io::Result<File> {
        let session = self.file("session", true)?;
        session.try_lock_shared().map_err(|_| deny())?;
        Ok(session)
    }

    /// The new worker exports a whole settings key to a fresh generation.
    /// Both directories are private QA mounts. No existing key is replaced.
    #[cfg(feature = "next-profile")]
    pub fn convert(&self, subkey: &str, target: &Directory, version: u32) -> io::Result<()> {
        if !matches!(version, 1 | 2) {
            return Err(invalid());
        }
        let read = self.file("session", true)?;
        read.try_lock().map_err(|_| deny())?;
        let write = target.file("session", true)?;
        write.try_lock().map_err(|_| deny())?;
        let src = self.descriptor(subkey, QUERY)?;
        let _source = self.lock()?;
        let _target = target.lock()?;
        let dst = Key {
            directory: target.clone(),
            name: src.name.clone(),
            rights: SET,
        };
        for row in fs::read_dir(&target.0)? {
            let name = row?.file_name();
            if name != "gate" && name != "session" {
                return Err(deny());
            }
        }
        let (old, values) = src.read()?;
        if old == version || values.contains_key("incoming") {
            return Err(invalid());
        }
        dst.save_as(&values, version)?;
        let (written, back) = dst.read()?;
        if written != version || back != values {
            return Err(invalid());
        }
        Ok(())
    }

    /// The gate only protects open/close. A shared file lock lives for as
    /// long as the event handle. The kernel drops it on an abrupt exit.
    pub fn event(
        &self,
        name: &str,
        create: Option<bool>,
        access: u32,
    ) -> io::Result<(Event, bool)> {
        let leaf = name.strip_prefix("Local\\").ok_or_else(deny)?;
        if !identifier(leaf) || access == 0 || access & !(MODIFY | SYNCHRONIZE) != 0 {
            return Err(deny());
        }
        let key = format!("event-{:x}", Sha256::digest(leaf.as_bytes()));
        let _gate = self.lock()?;
        let f = self.file(&key, create.is_some())?;
        let exists = match f.try_lock() {
            Ok(()) => {
                let Some(initial) = create else {
                    fs::remove_file(self.0.join(&key))?;
                    return Err(missing());
                };
                f.set_len(1)?;
                f.write_all_at(&[u8::from(initial)], 0)?;
                f.unlock()?;
                false
            }
            Err(TryLockError::WouldBlock) => true,
            Err(TryLockError::Error(e)) => return Err(e),
        };
        f.lock_shared()?;
        Ok((
            Event {
                directory: self.clone(),
                key,
                f,
                access,
            },
            exists,
        ))
    }

    /// This QA implementation accepts only an application subkey in the
    /// caller's private software hive. Names never become path components.
    fn descriptor(&self, subkey: &str, rights: u32) -> io::Result<Key> {
        let id = subkey.to_ascii_lowercase();
        let leaf = id.strip_prefix("software\\").ok_or_else(deny)?;
        if !identifier(leaf) || rights == 0 || rights & !(SET | QUERY) != 0 {
            return Err(deny());
        }
        Ok(Key {
            directory: self.clone(),
            name: format!("key-{:x}", Sha256::digest(id.as_bytes())),
            rights,
        })
    }

    pub fn key(&self, subkey: &str, create: bool, rights: u32) -> io::Result<Key> {
        let key = self.descriptor(subkey, rights)?;
        let _gate = self.lock()?;
        match key.load() {
            Ok(_) => {}
            Err(e) if e.kind() == io::ErrorKind::NotFound && create => {
                key.save(&serde_json::Map::new())?
            }
            Err(e) => return Err(e),
        }
        Ok(key)
    }
}

fn identifier(value: &str) -> bool {
    (1..=96).contains(&value.len())
        && !value.starts_with('.')
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b'.'))
}

#[derive(Debug)]
pub struct Event {
    directory: Directory,
    key: String,
    f: File,
    access: u32,
}

impl Event {
    pub fn signal(&self) -> io::Result<()> {
        if self.access & MODIFY == 0 {
            return Err(deny());
        }
        self.f.write_all_at(&[1], 0)
    }

    fn signalled(&self) -> io::Result<bool> {
        let mut b = [0u8];
        self.f.read_exact_at(&mut b, 0)?;
        match b[0] {
            0 => Ok(false),
            1 => Ok(true),
            _ => Err(invalid()),
        }
    }

    /// Only manual-reset events are implemented. Arm the watch before the
    /// second read so that a signal during registration cannot be missed.
    pub fn wait(&self, timeout_ms: u32) -> io::Result<bool> {
        if self.access & SYNCHRONIZE == 0 {
            return Err(deny());
        }
        if timeout_ms > 60000 {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let until = Instant::now() + Duration::from_millis(timeout_ms.into());
        if self.signalled()? {
            return Ok(true);
        }
        if timeout_ms == 0 {
            return Ok(false);
        }
        let path = std::ffi::CString::new(
            self.directory
                .0
                .join(&self.key)
                .as_os_str()
                .as_encoded_bytes(),
        )?;
        // SAFETY: own the new descriptor, hold the path and the event for the whole wait.
        let fd = unsafe { libc::inotify_init1(libc::IN_CLOEXEC | libc::IN_NONBLOCK) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        let watch = unsafe { OwnedFd::from_raw_fd(fd) };
        if unsafe { libc::inotify_add_watch(watch.as_raw_fd(), path.as_ptr(), libc::IN_MODIFY) } < 0
        {
            return Err(io::Error::last_os_error());
        }
        loop {
            if self.signalled()? {
                return Ok(true);
            }
            let remaining = until.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return self.signalled();
            }
            let mut item = libc::pollfd {
                fd: watch.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            };
            // SAFETY: item is one initialized pollfd with a live descriptor.
            let rc = unsafe { libc::poll(&mut item, 1, remaining.as_millis() as i32 + 1) };
            if rc < 0 {
                let e = io::Error::last_os_error();
                if e.kind() == io::ErrorKind::Interrupted {
                    continue;
                }
                return Err(e);
            }
            if item.revents & (libc::POLLERR | libc::POLLNVAL | libc::POLLHUP) != 0 {
                return Err(invalid());
            }
            // A manual-reset event can only change from zero to one.
            return self.signalled();
        }
    }
}

impl Drop for Event {
    fn drop(&mut self) {
        if let Ok(_gate) = self.directory.lock()
            && self.f.unlock().is_ok()
            && self.f.try_lock().is_ok()
        {
            let _ = fs::remove_file(self.directory.0.join(&self.key));
        }
    }
}

#[derive(Debug)]
pub struct Key {
    directory: Directory,
    name: String,
    rights: u32,
}
type Values = serde_json::Map<String, serde_json::Value>;

fn valid(kind: u32, bytes: &[u8]) -> bool {
    match kind {
        DWORD => bytes.len() == 4,
        TEXT if (2..=1024).contains(&bytes.len())
            && bytes.len().is_multiple_of(2)
            && bytes.ends_with(&[0, 0]) =>
        {
            let units = bytes[..bytes.len() - 2]
                .chunks_exact(2)
                .map(|p| u16::from_le_bytes([p[0], p[1]]));
            char::decode_utf16(units).all(|c| c.is_ok_and(|s| s != '\0'))
        }
        _ => false,
    }
}

fn value(row: &serde_json::Value) -> io::Result<(u32, Vec<u8>)> {
    let (kind, data): (u32, Vec<u8>) =
        serde_json::from_value(row.clone()).map_err(|_| invalid())?;
    if !valid(kind, &data) {
        return Err(invalid());
    }
    Ok((kind, data))
}

impl Key {
    fn load(&self) -> io::Result<Values> {
        let (version, values) = self.read()?;
        if version != GENERATION {
            return Err(invalid());
        }
        Ok(values)
    }

    fn encode(version: u32, values: &Values) -> io::Result<Vec<u8>> {
        match version {
            1 => Ok(serde_json::to_vec(&(1, values))?),
            #[cfg(feature = "next-profile")]
            2 => {
                // Detect torn or corrupted values, without treating this
                // checksum as authentication of a user-writable hive.
                let digest = format!("{:x}", Sha256::digest(serde_json::to_vec(values)?));
                Ok(serde_json::to_vec(&(2, values, digest))?)
            }
            _ => Err(invalid()),
        }
    }

    fn read(&self) -> io::Result<(u32, Values)> {
        let mut bytes = Vec::new();
        self.directory
            .file(&self.name, false)?
            .take(LIMIT + 1)
            .read_to_end(&mut bytes)?;
        if bytes.len() as u64 > LIMIT {
            return Err(invalid());
        }
        let (version, values) = if bytes.starts_with(b"[1,") {
            serde_json::from_slice::<(u32, Values)>(&bytes).map_err(|_| invalid())?
        } else if bytes.starts_with(b"[2,") && cfg!(feature = "next-profile") {
            let (n, v, _) =
                serde_json::from_slice::<(u32, Values, String)>(&bytes).map_err(|_| invalid())?;
            (n, v)
        } else {
            return Err(invalid());
        };
        // Accept only the canonical representation. Duplicate fields or a
        // malformed value must not be silently lost on the next save.
        if values.len() > 32 || Self::encode(version, &values)? != bytes {
            return Err(invalid());
        }
        for (name, row) in &values {
            if !identifier(name) || name.to_ascii_lowercase() != *name {
                return Err(invalid());
            }
            value(row)?;
        }
        Ok((version, values))
    }

    fn save(&self, values: &Values) -> io::Result<()> {
        self.save_as(values, GENERATION)
    }
    fn save_as(&self, values: &Values, version: u32) -> io::Result<()> {
        let bytes = Self::encode(version, values)?;
        if bytes.len() as u64 > LIMIT || values.len() > 32 {
            return Err(invalid());
        }
        let pending = self.directory.0.join(format!("pending-{}", self.name));
        let final_name = self.directory.0.join(&self.name);
        // Only this per-key staging name is ever recovered. No user file
        // or complete key is deleted when an earlier write was interrupted.
        if let Ok(meta) = fs::symlink_metadata(&pending) {
            if !meta.is_file() || meta.nlink() != 1 || !own_private(&meta) {
                return Err(deny());
            }
            fs::remove_file(&pending)?;
        }
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&pending)?;
        file.write_all(&bytes)?;
        file.sync_all()?;
        fs::rename(&pending, final_name)?;
        File::open(&self.directory.0)?.sync_all()
    }

    pub fn query(&self, name: &str) -> io::Result<(u32, Vec<u8>)> {
        if self.rights & QUERY == 0 || !identifier(name) {
            return Err(deny());
        }
        let _gate = self.directory.lock()?;
        let values = self.load()?;
        value(values.get(&name.to_ascii_lowercase()).ok_or_else(missing)?)
    }

    pub fn set(&self, name: &str, kind: u32, data: &[u8]) -> io::Result<()> {
        if self.rights & SET == 0 || !identifier(name) {
            return Err(deny());
        }
        if !valid(kind, data) {
            return Err(invalid());
        }
        let _gate = self.directory.lock()?;
        let mut values = self.load()?;
        values.insert(name.to_ascii_lowercase(), serde_json::json!([kind, data]));
        self.save(&values)
    }

    pub fn delete(&self, name: &str) -> io::Result<()> {
        if self.rights & SET == 0 || !identifier(name) {
            return Err(deny());
        }
        let _gate = self.directory.lock()?;
        let mut values = self.load()?;
        values
            .remove(&name.to_ascii_lowercase())
            .ok_or_else(missing)?;
        self.save(&values)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{DirBuilderExt, symlink};
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::thread;

    const EVENT: &str = "Local\\Reader.new";
    const KEY: &str = "Software\\Desk";
    struct Scratch(PathBuf);
    impl Scratch {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
                "neko-pair-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
            Self(dir)
        }
        fn private(&self) -> Directory {
            Directory::private(&self.0).unwrap()
        }
    }
    impl Drop for Scratch {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn one_signal_reaches_late_and_blocking_waiters_until_the_last_close() {
        let folder = Scratch::new();
        let d = folder.private();
        assert_eq!(
            d.event(EVENT, None, MODIFY).unwrap_err().kind(),
            io::ErrorKind::NotFound
        );
        let (reader, prior) = d.event(EVENT, Some(false), SYNCHRONIZE).unwrap();
        assert!(!prior);
        let (sender, prior) = d.event(EVENT, Some(true), MODIFY).unwrap();
        assert!(prior);
        assert!(reader.signal().is_err() && sender.wait(0).is_err());
        assert!(!reader.wait(0).unwrap() && !reader.wait(4).unwrap());
        let t = thread::spawn(move || {
            thread::sleep(Duration::from_millis(12));
            sender.signal().unwrap();
        });
        assert!(reader.wait(3000).unwrap());
        t.join().unwrap();
        let (again, existing) = d.event(EVENT, None, SYNCHRONIZE).unwrap();
        assert!(existing);
        drop(reader);
        assert!(again.wait(0).unwrap());
        drop(again);
        assert!(d.event(EVENT, None, SYNCHRONIZE).is_err());
        let (other, existing) = d.event(EVENT, Some(false), MODIFY | SYNCHRONIZE).unwrap();
        assert!(!existing && !other.wait(0).unwrap());
    }

    #[test]
    fn same_names_do_not_cross_user_or_app_boundaries() {
        let folders = [Scratch::new(), Scratch::new(), Scratch::new()];
        let groups = folders.map(|folder| {
            let d = folder.private();
            let e = d.event(EVENT, Some(false), MODIFY | SYNCHRONIZE).unwrap().0;
            let k = d.key(KEY, true, QUERY | SET).unwrap();
            (folder, e, k)
        });
        groups[0].1.signal().unwrap();
        groups[0]
            .2
            .set("Scale", DWORD, &125u32.to_le_bytes())
            .unwrap();
        for other in &groups[1..] {
            assert!(!other.1.wait(0).unwrap());
            assert_eq!(
                other.2.query("Scale").unwrap_err().kind(),
                io::ErrorKind::NotFound
            );
        }
    }

    #[test]
    fn stale_bytes_left_by_a_crash_do_not_keep_an_object_alive() {
        let folder = Scratch::new();
        let d = folder.private();
        let key = format!("event-{:x}", Sha256::digest(b"Reader.new"));
        let file = d.file(&key, true).unwrap();
        file.write_all_at(&[1], 0).unwrap();
        drop(file);
        assert!(d.event(EVENT, None, SYNCHRONIZE).is_err());
        let (e, prior) = d.event(EVENT, Some(false), SYNCHRONIZE).unwrap();
        assert!(!prior && !e.wait(0).unwrap());
        for path in [
            "Global\\Desk",
            "Local\\..",
            "Local\\a/b",
            "Local\\a\\b",
            "Local\\",
        ] {
            assert!(d.event(path, Some(true), SYNCHRONIZE).is_err());
        }
    }

    #[test]
    fn typed_values_round_trip_and_rights_apply_to_each_handle() {
        let folder = Scratch::new();
        let d = folder.private();
        assert_eq!(
            d.key(KEY, false, QUERY).unwrap_err().kind(),
            io::ErrorKind::NotFound
        );
        let writer = d.key(KEY, true, SET).unwrap();
        let reader = d.key("SOFTWARE\\desk", false, QUERY).unwrap();
        assert!(writer.query("Scale").is_err());
        assert!(reader.set("Scale", DWORD, &[0; 4]).is_err());
        let bytes: Vec<_> = "Путь с пробелами\0"
            .encode_utf16()
            .flat_map(u16::to_le_bytes)
            .collect();
        writer.set("Path", TEXT, &bytes).unwrap();
        writer.set("Scale", DWORD, &125u32.to_le_bytes()).unwrap();
        drop(writer);
        assert_eq!(reader.query("PATH").unwrap(), (TEXT, bytes));
        assert_eq!(reader.query("scale").unwrap(), (DWORD, vec![125, 0, 0, 0]));
        assert!(reader.delete("Scale").is_err());
        let k = d.key(KEY, false, QUERY | SET).unwrap();
        k.delete("Path").unwrap();
        assert!(reader.query("Path").is_err());
        for (kind, b) in [
            (TEXT, vec![0]),
            (TEXT, vec![1, 0]),
            (TEXT, vec![0, 0, 0, 0]),
            (TEXT, vec![0, 216, 0, 0]),
            (DWORD, vec![127]),
            (0, vec![0; 4]),
        ] {
            assert!(k.set("Scale", kind, &b).is_err());
        }
        assert_eq!(reader.query("scale").unwrap(), (DWORD, vec![125, 0, 0, 0]));
        assert!(d.key("System\\Desk", true, QUERY).is_err());
        assert!(d.key("Software\\..\\Desk", true, QUERY).is_err());
    }

    #[test]
    #[cfg(feature = "next-profile")]
    fn convert_to_a_separate_location_and_recover_all_current_values() {
        let a = Scratch::new();
        let b = Scratch::new();
        let c = Scratch::new();
        let (old, new, back) = (a.private(), b.private(), c.private());
        let k = old.key(KEY, true, QUERY | SET).unwrap();
        k.set("Scale", DWORD, &125u32.to_le_bytes()).unwrap();
        let original = k.load().unwrap();
        k.save_as(&original, 1).unwrap();
        assert!(k.load().is_err());
        let active = old.session().unwrap();
        assert!(old.convert(KEY, &new, 2).is_err());
        drop(active);
        assert!(old.convert(KEY, &old, 2).is_err());
        old.convert(KEY, &new, 2).unwrap();
        let live = new.key(KEY, false, QUERY | SET).unwrap();
        assert_eq!(live.load().unwrap(), original);
        live.set("Scale", DWORD, &150u32.to_le_bytes()).unwrap();
        live.set("Incoming", TEXT, &[65, 0, 0, 0]).unwrap();
        assert!(new.convert(KEY, &back, 1).is_err());
        live.delete("Incoming").unwrap();
        assert!(new.convert(KEY, &old, 1).is_err());
        new.convert(KEY, &back, 1).unwrap();
        assert_eq!(
            back.descriptor(KEY, QUERY).unwrap().read().unwrap(),
            (1, live.load().unwrap())
        );
        assert_eq!(k.read().unwrap(), (1, original));
        let path = b.0.join(&live.name);
        let data = String::from_utf8(fs::read(&path).unwrap()).unwrap();
        let changed = data.replace("150", "151");
        assert_ne!(data, changed);
        fs::write(&path, changed).unwrap();
        assert!(live.load().is_err());
    }

    #[test]
    fn interrupted_write_keeps_previous_value_and_does_not_follow_links() {
        let folder = Scratch::new();
        let d = folder.private();
        let k = d.key(KEY, true, QUERY | SET).unwrap();
        k.set("Scale", DWORD, &[1; 4]).unwrap();
        let scratch = format!("pending-{}", k.name);
        let mut f = d.file(&scratch, true).unwrap();
        f.write_all(b"[").unwrap();
        drop(f);
        assert_eq!(k.query("Scale").unwrap(), (DWORD, vec![1; 4]));
        k.set("Scale", DWORD, &[2; 4]).unwrap();
        let other = folder.0.join("other");
        fs::write(&other, b"untouched").unwrap();
        symlink(&other, folder.0.join(&scratch)).unwrap();
        assert!(k.set("Scale", DWORD, &[3; 4]).is_err());
        assert_eq!(fs::read(other).unwrap(), b"untouched");
        assert_eq!(k.query("Scale").unwrap(), (DWORD, vec![2; 4]));
    }

    #[test]
    fn overlapping_updates_do_not_erase_other_values_or_bad_data() {
        let dir = Scratch::new();
        let d = dir.private();
        let k = d.key(KEY, true, QUERY | SET).unwrap();
        thread::scope(|s| {
            for i in 1..=8u32 {
                let d = &d;
                s.spawn(move || {
                    d.key(KEY, false, SET)
                        .unwrap()
                        .set(&format!("v{i}"), DWORD, &i.to_le_bytes())
                        .unwrap()
                });
            }
        });
        for i in 1..=8u32 {
            assert_eq!(k.query(&format!("V{i}")).unwrap().1, i.to_le_bytes());
        }
        let corrupt = b"[1,{\"v\":[4,[0,0,0,0]],\"v\":[4,[1,1,1,1]]}]";
        let path = dir.0.join(&k.name);
        fs::write(&path, corrupt).unwrap();
        assert!(k.set("v", DWORD, &[2; 4]).is_err());
        assert_eq!(fs::read(&path).unwrap(), corrupt);
    }
}
