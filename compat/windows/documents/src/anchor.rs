//! File grants are scoped to one owned directory on Linux. No path from
//! the guest selects a host destination. All operations use pinned dirfds.
use crate::{Error, Result, ensure};
use std::collections::BTreeSet;
use std::ffi::CString;
use std::fs::{self, File, Metadata, OpenOptions, Permissions};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};

const LIMIT: usize = 1024 * 1024;
type Key = (u64, u64);
fn key(m: &Metadata) -> Key {
    (m.dev(), m.ino())
}

fn uid() -> u32 {
    unsafe { libc::geteuid() }
}

pub fn name_ok(name: &str) -> bool {
    let lower = name.to_lowercase();
    let stem = lower.split('.').next().unwrap().trim_end();
    !name.is_empty()
        && name.len() <= 180
        && !name.starts_with(['.', ' '])
        && lower.ends_with(".txt")
        && !name.contains(['<', '>', ':', '"', '/', '\\', '|', '?', '*'])
        && !name.chars().any(|c| {
            c.is_control() || matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
        })
        && !matches!(stem, "con" | "prn" | "aux" | "nul" | "conin$" | "conout$")
        && !["com", "lpt"].iter().any(|p| {
            stem.strip_prefix(p)
                .is_some_and(|tail| tail.chars().count() == 1 && "0123456789¹²³".contains(tail))
        })
}

fn path_at(dir: &File, name: &str) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd())).join(name)
}

fn directory(path: &Path) -> Result<File> {
    ensure(
        path.is_absolute()
            && path
                .to_str()
                .is_some_and(|s| !s.chars().any(char::is_control)),
    )?;
    let mut fd = File::open("/")?;
    for part in path.components().skip(1) {
        let Component::Normal(value) = part else {
            return Err(Error::Denied);
        };
        let name = value.to_str().ok_or(Error::Denied)?;
        fd = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_DIRECTORY)
            .open(path_at(&fd, name))?;
    }
    let m = fd.metadata()?;
    ensure(m.uid() == uid() && m.mode() & 0o022 == 0)?;
    Ok(fd)
}

pub struct Folder {
    path: PathBuf,
    dir: File,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ReadMode {
    Original,
    LockedOriginal,
    PrivateDraft,
}

impl Folder {
    pub fn new(path: &Path) -> Result<Self> {
        Ok(Self {
            path: path.to_owned(),
            dir: directory(path)?,
        })
    }

    pub fn same(&self, other: &Folder) -> Result<bool> {
        Ok(key(&self.dir.metadata()?) == key(&other.dir.metadata()?))
    }

    fn at(&self, name: &str) -> PathBuf {
        path_at(&self.dir, name)
    }

    pub fn check(&self) -> Result<()> {
        if self.same(&Self::new(&self.path)?)? {
            Ok(())
        } else {
            Err(Error::Changed)
        }
    }

    pub fn empty_private(&self) -> Result<()> {
        ensure(
            self.dir.metadata()?.mode() & 0o777 == 0o700
                && fs::read_dir(self.at(""))?.next().is_none(),
        )
    }

    pub fn entries(&self) -> Result<Vec<String>> {
        let mut names = Vec::new();
        let mut folded = BTreeSet::new();
        for entry in fs::read_dir(self.at(""))?.take(1025) {
            let item = entry?
                .file_name()
                .into_string()
                .map_err(|_| Error::Denied)?;
            ensure(names.len() < 1024 && folded.insert(item.to_lowercase()))?;
            names.push(item);
        }
        Ok(names)
    }

    pub fn project(&self) -> Result<Vec<(String, Snapshot)>> {
        let names = self.entries()?;
        ensure(!names.is_empty() && names.len() <= 32)?;
        let mut total = 0;
        let mut files = Vec::new();
        for name in names {
            let row = self.read(&name, false)?;
            total += row.bytes.len();
            ensure(total <= LIMIT)?;
            files.push((name, row));
        }
        Ok(files)
    }

    fn owns(&self, name: &str, id: Key) -> bool {
        fs::symlink_metadata(self.at(name)).is_ok_and(|m| key(&m) == id)
    }

    pub fn read(&self, name: &str, lock: bool) -> Result<Snapshot> {
        ensure(name_ok(name))?;
        self.inspect(
            name,
            if lock {
                ReadMode::LockedOriginal
            } else {
                ReadMode::Original
            },
        )
    }

    pub fn draft(&self, name: &str) -> Result<Vec<u8>> {
        self.check()?;
        ensure(name_ok(name) && self.dir.metadata()?.mode() & 0o777 == 0o700)?;
        ensure(self.entries()? == [name])?;
        Ok(self.inspect(name, ReadMode::PrivateDraft)?.bytes)
    }

    fn inspect(&self, name: &str, mode: ReadMode) -> Result<Snapshot> {
        let lock = mode != ReadMode::Original;
        // Check the inode before opening it for I/O (FIFO, device, link).
        let anchor = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_PATH | libc::O_NOFOLLOW)
            .open(self.at(name))?;
        let m = anchor.metadata()?;
        ensure(
            m.is_file()
                && m.nlink() == 1
                && m.uid() == uid()
                && m.len() <= LIMIT as u64
                && m.mode() & 0o7133 == 0
                && m.mode() & 0o400 != 0,
        )?;
        if lock {
            ensure(m.mode() & 0o200 != 0)?;
        }
        let file = OpenOptions::new()
            .read(true)
            .write(lock)
            .open(format!("/proc/self/fd/{}", anchor.as_raw_fd()))?;
        ensure(key(&file.metadata()?) == key(&m))?;
        if lock {
            exclusive(&file)?;
        }
        // Wine sets this marker on ReplaceFileW in the private workspace.
        // Import UTF-8 bytes only. Never copy attributes from the editor,
        // or silently discard any metadata on an original or published file.
        const DOS: &[u8] = b"user.DOSATTRIB\0";
        let mut names = [0u8; DOS.len()];
        // SAFETY: The descriptor is live and names is writable for exactly names.len() bytes.
        let n =
            unsafe { libc::flistxattr(file.as_raw_fd(), names.as_mut_ptr().cast(), names.len()) };
        // A longer list (including an ACL) fails with ERANGE. Fail closed.
        ensure(
            n == 0 || (mode == ReadMode::PrivateDraft && n == DOS.len() as isize && names == DOS),
        )?;
        let mut bytes = Vec::new();
        (&file).take((LIMIT + 1) as u64).read_to_end(&mut bytes)?;
        ensure(
            bytes.len() as u64 == m.len()
                && std::str::from_utf8(&bytes).is_ok()
                && !bytes.contains(&0),
        )?;
        let stamp = Stamp::of(&m);
        if stamp != Stamp::of(&file.metadata()?) || !self.owns(name, stamp.id) {
            return Err(Error::Changed);
        }
        Ok(Snapshot {
            _held: file,
            bytes,
            stamp,
        })
    }

    fn create(&self, name: &str, bytes: &[u8], mode: u32) -> Result<File> {
        let mut f = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(self.at(name))?;
        let id = key(&f.metadata()?);
        let result = (|| -> Result<()> {
            f.write_all(bytes)?;
            f.set_permissions(Permissions::from_mode(mode))?;
            f.sync_all()?;
            ensure(self.owns(name, id))?;
            Ok(())
        })();
        if result.is_err() && self.owns(name, id) {
            let _ = fs::remove_file(self.at(name));
        }
        result?;
        Ok(f)
    }

    pub fn stage(&self, name: &str, bytes: &[u8], edit: bool) -> Result<()> {
        ensure(name_ok(name))?;
        self.create(name, bytes, if edit { 0o600 } else { 0o400 })?;
        self.dir.sync_all()?;
        Ok(())
    }

    fn rename(&self, from: &str, to: &str, flags: u32) -> Result<()> {
        let first = CString::new(from).map_err(|_| Error::Denied)?;
        let second = CString::new(to).map_err(|_| Error::Denied)?;
        let dir = self.dir.as_raw_fd();
        if unsafe { libc::renameat2(dir, first.as_ptr(), dir, second.as_ptr(), flags) } != 0 {
            return Err(io::Error::last_os_error().into());
        }
        Ok(())
    }

    pub fn publish(
        &self,
        name: &str,
        bytes: &[u8],
        expected: Option<&Snapshot>,
    ) -> Result<Snapshot> {
        ensure(name_ok(name))?;
        self.check()?;
        let names = self.entries()?;
        let current = if let Some(old) = expected {
            let live = self.read(name, true)?;
            if !old.matches(&live) {
                return Err(Error::Changed);
            }
            if live.bytes == bytes {
                let unchanged = self.read(name, false)?;
                if !unchanged.matches(&live) {
                    return Err(Error::Changed);
                }
                return Ok(unchanged);
            }
            Some(live)
        } else {
            if names
                .iter()
                .any(|n| n.to_lowercase() == name.to_lowercase())
            {
                return Err(Error::Changed);
            }
            None
        };
        let mut nonce = [0u8; 16];
        File::open("/dev/urandom")?.read_exact(&mut nonce)?;
        let tmp = format!(".neko-stage-{:032x}", u128::from_ne_bytes(nonce));
        let mode = current.as_ref().map_or(0o600, |s| s.stamp.mode & 0o777);
        let fresh = self.create(&tmp, bytes, mode)?;
        let id = key(&fresh.metadata()?);
        let result = (|| -> Result<Snapshot> {
            let staged = self.inspect(&tmp, ReadMode::Original)?;
            ensure(staged.stamp.id == id && staged.bytes == bytes)?;
            self.check()?;
            if let Some(old) = &current {
                // Exchange keeps the previous inode even if a different editor
                // replaces the pathname between our last check and the rename.
                if old.stamp.gid != staged.stamp.gid || !self.read(name, false)?.matches(old) {
                    return Err(Error::Changed);
                }
                self.rename(&tmp, name, libc::RENAME_EXCHANGE)?;
                let displaced = key(&fs::symlink_metadata(self.at(&tmp))?);
                if !self
                    .inspect(&tmp, ReadMode::Original)
                    .as_ref()
                    .is_ok_and(|v| old.same_after_rename(v))
                {
                    // Undo only while both names still designate our exchange.
                    if self.owns(name, id) && self.owns(&tmp, displaced) {
                        self.rename(&tmp, name, libc::RENAME_EXCHANGE)?;
                        self.dir.sync_all()?;
                    }
                    return Err(Error::Changed);
                }
            } else {
                self.rename(&tmp, name, libc::RENAME_NOREPLACE)?;
            }
            self.dir.sync_all()?;
            self.check()?;
            let saved = self.read(name, false)?;
            if !staged.same_after_rename(&saved) {
                return Err(Error::Changed);
            }
            if let Some(old) = &current {
                if !old.same_after_rename(&self.inspect(&tmp, ReadMode::Original)?) {
                    return Err(Error::Changed);
                }
                fs::remove_file(self.at(&tmp))?;
                self.dir.sync_all()?;
            }
            Ok(saved)
        })();
        // On interruption the displaced original may live under the reserved
        // name. Never unlink it as part of generic error cleanup.
        if result.is_err() && self.owns(&tmp, id) {
            let _ = fs::remove_file(self.at(&tmp));
        }
        result
    }
}

fn exclusive(file: &File) -> Result<()> {
    file.try_lock().map_err(|_| Error::Busy)?;
    let mut lock: libc::flock = unsafe { std::mem::zeroed() };
    lock.l_type = libc::F_WRLCK as _;
    lock.l_whence = libc::SEEK_SET as _;
    if unsafe { libc::fcntl(file.as_raw_fd(), libc::F_OFD_SETLK, &lock) } == -1 {
        return Err(Error::Busy);
    }
    Ok(())
}

#[derive(PartialEq, Eq)]
struct Stamp {
    id: Key,
    mode: u32,
    gid: u32,
    modified: (i64, i64),
    changed: (i64, i64),
}
impl Stamp {
    fn of(m: &Metadata) -> Self {
        Self {
            id: key(m),
            mode: m.mode(),
            gid: m.gid(),
            modified: (m.mtime(), m.mtime_nsec()),
            changed: (m.ctime(), m.ctime_nsec()),
        }
    }
}
pub struct Snapshot {
    _held: File,
    pub bytes: Vec<u8>,
    stamp: Stamp,
}
impl Snapshot {
    pub fn matches(&self, other: &Self) -> bool {
        self.stamp == other.stamp && self.bytes == other.bytes
    }
    fn same_after_rename(&self, other: &Self) -> bool {
        self.stamp.id == other.stamp.id
            && self.stamp.mode == other.stamp.mode
            && self.stamp.gid == other.stamp.gid
            && self.stamp.modified == other.stamp.modified
            && self.bytes == other.bytes
    }
}
