//! Small, user-owned transaction directories for the Windows QA fixtures.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::error::Error;
use std::ffi::CString;
use std::fs::{self, DirBuilder, File, Metadata, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

pub type Result<T> = std::result::Result<T, Box<dyn Error>>;
pub const MAX: u64 = 16 * 1024 * 1024;
pub const TRUST: &str = "/usr/local/share/nekoos/windows-qa";
pub const IDS: [&str; 2] = ["neko-pad-x64", "neko-pad-x86"];

pub fn uid() -> u32 {
    // SAFETY: this reads the effective UID without borrowing memory.
    unsafe { libc::geteuid() }
}

pub fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub fn ensure(ok: bool, reason: &str) -> Result<()> {
    if !ok {
        return Err(reason.to_owned().into());
    }
    Ok(())
}

pub fn exists(path: &Path) -> Result<bool> {
    match path.symlink_metadata() {
        Ok(_) => Ok(true),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e.into()),
    }
}

fn stamp(meta: &Metadata) -> (u64, u64, u64, i64, i64, u32, u32, u64) {
    (
        meta.dev(),
        meta.ino(),
        meta.len(),
        meta.ctime(),
        meta.ctime_nsec(),
        meta.mode(),
        meta.uid(),
        meta.nlink(),
    )
}

pub fn read(path: &Path, max: u64) -> Result<Vec<u8>> {
    let f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW | libc::O_NOCTTY)
        .open(path)?;
    let before = f.metadata()?;
    ensure(
        before.is_file() && before.len() <= max,
        "Нужен обычный файл допустимого размера.",
    )?;
    let mut buffer = Vec::new();
    (&f).take(max + 1).read_to_end(&mut buffer)?;
    ensure(
        buffer.len() as u64 == before.len()
            && stamp(&before) == stamp(&f.metadata()?)
            && stamp(&before) == stamp(&path.symlink_metadata()?),
        "Файл изменился при чтении.",
    )?;
    Ok(buffer)
}

pub fn trusted(name: &str) -> Result<PathBuf> {
    trusted_file(TRUST, name)
}

pub fn trusted_file(base: &str, name: &str) -> Result<PathBuf> {
    let p = Path::new(base).join(name);
    ensure(
        p.parent() == Some(Path::new(base)) && p.canonicalize()? == p,
        "Неверный путь к системному компоненту.",
    )?;
    for (i, path) in p.ancestors().enumerate() {
        let meta = path.symlink_metadata()?;
        ensure(
            meta.uid() == 0
                && meta.mode() & 0o022 == 0
                && (if i == 0 {
                    meta.is_file()
                } else {
                    meta.is_dir()
                }),
            "Проверьте владельца и права системного компонента.",
        )?;
    }
    Ok(p)
}

pub fn sync(path: &Path) -> Result<()> {
    File::open(path)?.sync_all()?;
    Ok(())
}

pub fn directory(path: &Path) -> Result<()> {
    if !exists(path)? {
        if let Err(e) = DirBuilder::new().mode(0o700).create(path)
            && e.kind() != std::io::ErrorKind::AlreadyExists
        {
            return Err(e.into());
        }
        sync(path.parent().ok_or("Нет родительской папки")?)?;
    }
    let m = path.symlink_metadata()?;
    ensure(
        m.is_dir() && m.uid() == uid() && m.mode() & 0o022 == 0 && path.canonicalize()? == path,
        "Небезопасный рабочий каталог.",
    )
}

pub fn create(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut f = OpenOptions::new()
        .write(true)
        .mode(0o600)
        .create_new(true)
        .open(path)?;
    f.write_all(bytes)?;
    f.sync_all()?;
    Ok(())
}

pub fn discard(path: &Path) -> Result<()> {
    if exists(path)? {
        let meta = path.symlink_metadata()?;
        ensure(
            meta.is_file() && meta.uid() == uid() && meta.nlink() == 1,
            "Неожиданный файл в хранилище.",
        )?;
        fs::remove_file(path)?;
    }
    Ok(())
}

pub fn atomic(path: &Path, data: &[u8]) -> Result<()> {
    let parent = path.parent().ok_or("Некорректный путь")?;
    let tmp = path.with_file_name(format!(
        ".{}.new",
        path.file_name().unwrap().to_string_lossy()
    ));
    discard(&tmp)?;
    create(&tmp, data)?;
    fs::rename(&tmp, path)?;
    sync(parent)
}

pub fn free(folder: &Path) -> Result<u64> {
    let name = CString::new(folder.as_os_str().as_bytes())?;
    let mut stats = std::mem::MaybeUninit::uninit();
    // SAFETY: statvfs writes the result on success. name is NUL terminated.
    if unsafe { libc::statvfs(name.as_ptr(), stats.as_mut_ptr()) } != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    // SAFETY: statvfs returned success.
    let stats = unsafe { stats.assume_init() };
    Ok(stats.f_bavail.saturating_mul(stats.f_frsize))
}

fn rename(source: &Path, target: &Path, flags: u32) -> Result<()> {
    sync(source)?;
    let a = CString::new(source.as_os_str().as_bytes())?;
    let b = CString::new(target.as_os_str().as_bytes())?;
    // SAFETY: both NUL terminated paths are live until renameat2 returns.
    let rc = unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            a.as_ptr(),
            libc::AT_FDCWD,
            b.as_ptr(),
            flags,
        )
    };
    if rc != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    sync(target.parent().unwrap())?;
    sync(source.parent().unwrap())
}

pub fn move_new(source: &Path, target: &Path) -> Result<()> {
    rename(source, target, libc::RENAME_NOREPLACE)
}

pub fn publish(source: &Path, target: &Path) -> Result<()> {
    if exists(target)? {
        directory(target)?;
        rename(source, target, libc::RENAME_EXCHANGE)
    } else {
        move_new(source, target)
    }
}

pub fn acquire(root: &Path) -> Result<File> {
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(root.join("lock"))?;
    let m = lock.metadata()?;
    ensure(
        m.is_file() && m.uid() == uid() && m.nlink() == 1,
        "Неверный файл блокировки.",
    )?;
    lock.try_lock()
        .map_err(|_| "Приложение или его установка уже запущены.")?;
    Ok(lock)
}

pub fn valid_version(id: &str, v: &str) -> bool {
    match id {
        "neko-pad-x64" => matches!(v, "1.0" | "1.1"),
        "neko-pad-x86" => v == "1.0",
        _ => false,
    }
}

pub struct Store {
    pub id: String,
    pub root: PathBuf,
    pub menu: PathBuf,
    pub home: PathBuf,
}

impl Store {
    pub fn new(id: &str) -> Result<Self> {
        ensure(IDS.contains(&id), "Неизвестный идентификатор приложения.")?;
        // SAFETY: getuid only reads the process identity.
        ensure(
            uid() != 0 && uid() == unsafe { libc::getuid() },
            "Нужен обычный пользователь без sudo.",
        )?;
        let home = PathBuf::from(std::env::var_os("HOME").ok_or("Не задан HOME.")?);
        ensure(
            home.is_absolute() && home.canonicalize()? == home && home.metadata()?.uid() == uid(),
            "Нужен собственный домашний каталог.",
        )?;
        let menu = home.join(format!(".local/share/applications/neko-qa-{id}.desktop"));
        let root = home.join(".local/share/nekoos/qa-apps").join(id);
        let store = Self {
            id: id.into(),
            root,
            home,
            menu,
        };
        store.check_paths(false)?;
        Ok(store)
    }

    fn check_paths(&self, create: bool) -> Result<()> {
        for dir in [self.root.as_path(), self.menu.parent().unwrap()] {
            let mut here = self.home.clone();
            for component in dir.strip_prefix(&self.home)?.components() {
                here.push(component.as_os_str());
                if !create && !exists(&here)? {
                    break;
                }
                directory(&here)?;
            }
        }
        if exists(&self.root)? {
            ensure(
                self.root.metadata()?.mode() & 0o077 == 0,
                "Папка приложения должна быть личной.",
            )?;
            for sub in ["versions", "cache", "documents", "stage"] {
                let p = self.root.join(sub);
                if exists(&p)? {
                    directory(&p)?;
                }
            }
        }
        Ok(())
    }

    pub fn lock(&self) -> Result<File> {
        self.check_paths(true)?;
        let lock = acquire(&self.root)?;
        for sub in ["versions", "cache"] {
            directory(&self.root.join(sub))?;
        }
        Ok(lock)
    }

    pub fn document(&self) -> PathBuf {
        self.root.join("documents/Мои проекты/Тест 01.txt")
    }
    pub fn version(&self, v: &str) -> Result<PathBuf> {
        ensure(valid_version(&self.id, v), "Неизвестная версия приложения.")?;
        Ok(self.root.join("versions").join(v))
    }
    pub fn selection(&self) -> Result<Value> {
        let path = self.root.join("selection.json");
        if !exists(&path)? {
            return Ok(json!({"schema":1,"serial":0,"current":null,"previous":null}));
        }
        let state: Value = serde_json::from_slice(&read(&path, 4096)?)?;
        ensure(
            state["schema"] == 1
                && state["serial"].as_u64().is_some()
                && state.as_object().is_some_and(|o| {
                    o.len() == 4 && o.contains_key("current") && o.contains_key("previous")
                })
                && ["current", "previous"].iter().all(|k| {
                    state[*k].is_null()
                        || state[*k]
                            .as_str()
                            .is_some_and(|v| valid_version(&self.id, v))
                })
                && (state["previous"].is_null()
                    || (!state["current"].is_null() && state["current"] != state["previous"])),
            "Не удалось проверить выбранную версию. Файлы оставлены на месте.",
        )?;
        Ok(state)
    }

    pub fn select(&self, state: &Value, current: &Value, previous: &Value) -> Result<()> {
        ensure(
            &self.selection()? == state,
            "Пока окно было открыто, версия изменилась.",
        )?;
        let serial = state["serial"]
            .as_u64()
            .and_then(|n| n.checked_add(1))
            .ok_or("Некорректная запись версии.")?;
        let new = json!({"schema":1,"serial":serial,"current":current,"previous":previous});
        atomic(
            &self.root.join("selection.json"),
            &serde_json::to_vec(&new)?,
        )
    }

    pub fn clear_stage(&self) -> Result<()> {
        let stage = self.root.join("stage");
        if exists(&stage)? {
            directory(&stage)?;
            // This QA package has a fixed layout. A foreign file under e.g.
            // "output" must survive recovery. Never recurse through a link.
            let dirs = ["media", "output", "check", "check/Мои проекты"];
            for name in dirs {
                if exists(&stage.join(name))? {
                    directory(&stage.join(name))?;
                }
            }
            let allowed = [
                "media/NekoTest.id",
                "media/Setup.exe",
                "media/Program.msi",
                "output/NekoPad.exe",
                "output/Start.exe",
                "output/NekoSupport.dll",
                "check/.neko-test-root",
                "check/Мои проекты/Тест 01.txt",
                "download.part",
            ];
            for name in allowed {
                discard(&stage.join(name))?;
            }
            for name in dirs.into_iter().rev() {
                let path = stage.join(name);
                if exists(&path)? {
                    fs::remove_dir(&path)?;
                }
            }
            fs::remove_dir(&stage)?;
            sync(&self.root)?;
        }
        Ok(())
    }

    pub fn menu_text(&self) -> String {
        let arch = self.id.strip_prefix("neko-pad-").unwrap();
        format!(
            "[Desktop Entry]\nType=Application\nName=NekoPad ({arch})\nIcon=accessories-text-editor\nExec=/usr/local/bin/neko app open {}\nTerminal=false\nCategories=Utility;TextEditor;\n",
            self.id
        )
    }
    pub fn menu_matches(&self) -> Result<bool> {
        if !exists(&self.menu)? {
            return Ok(false);
        }
        let meta = self.menu.symlink_metadata()?;
        ensure(
            meta.uid() == uid()
                && meta.nlink() == 1
                && read(&self.menu, 8192)? == self.menu_text().as_bytes(),
            "Ярлык с таким именем создан другой программой. Он сохранён.",
        )?;
        Ok(true)
    }
    pub fn reconcile(&self) -> Result<()> {
        let present = self.menu_matches()?;
        if self.selection()?["current"].is_null() {
            if present {
                discard(&self.menu)?;
                sync(self.menu.parent().unwrap())?;
            }
        } else if !present {
            // Never replace a foreign desktop entry, including one created
            // between the check and publication.
            let tmp = self.root.join(".menu.new");
            discard(&tmp)?;
            create(&tmp, self.menu_text().as_bytes())?;
            let source = CString::new(tmp.as_os_str().as_bytes())?;
            let dest = CString::new(self.menu.as_os_str().as_bytes())?;
            // SAFETY: both absolute paths live until renameat2 returns.
            if unsafe {
                libc::renameat2(
                    libc::AT_FDCWD,
                    source.as_ptr(),
                    libc::AT_FDCWD,
                    dest.as_ptr(),
                    libc::RENAME_NOREPLACE,
                )
            } != 0
            {
                return Err(std::io::Error::last_os_error().into());
            }
            sync(self.menu.parent().unwrap())?;
            sync(&self.root)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::sync::atomic::{AtomicU64, Ordering};

    struct Fixture(Store);

    impl Fixture {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let name = format!(
                "neko-app-test-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            );
            let home = std::env::temp_dir().canonicalize().unwrap().join(name);
            DirBuilder::new().mode(0o700).create(&home).unwrap();
            let id = "neko-pad-x64".to_owned();
            Self(Store {
                root: home.join("apps").join(&id),
                menu: home.join("menu/neko.desktop"),
                home,
                id,
            })
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0.home).unwrap();
        }
    }

    #[test]
    fn commits_reject_old_selection_and_restore_one_menu() {
        let Fixture(ref s) = Fixture::new();
        let _guard = s.lock().unwrap();
        assert!(s.lock().is_err());
        let first = s.selection().unwrap();
        s.select(&first, &json!("1.0"), &Value::Null).unwrap();
        assert!(s.select(&first, &json!("1.1"), &Value::Null).is_err());
        assert!(!s.menu.exists());
        s.reconcile().unwrap();
        let inode = s.menu.metadata().unwrap().ino();
        s.reconcile().unwrap();
        assert_eq!(s.menu.metadata().unwrap().ino(), inode);
        assert!(s.menu_matches().unwrap());
        s.select(&s.selection().unwrap(), &Value::Null, &Value::Null)
            .unwrap();
        s.reconcile().unwrap();
        assert!(!s.menu.exists());
        assert_eq!(s.selection().unwrap()["serial"], 2);
    }

    #[test]
    fn refuse_foreign_menu_links_and_unsafe_versions() {
        let Fixture(ref s) = Fixture::new();
        let _guard = s.lock().unwrap();
        create(&s.menu, b"unrelated").unwrap();
        assert!(s.reconcile().is_err());
        assert_eq!(read(&s.menu, 100).unwrap(), b"unrelated");
        assert!(s.version("../1.0").is_err());
        let state = s.root.join("selection.json");
        for (now, old) in [
            (json!("../other"), Value::Null),
            (json!("1.0"), json!("1.0")),
            (Value::Null, json!("1.0")),
        ] {
            let value = json!({"schema":1,"serial":0,"current":now,"previous":old});
            atomic(&state, &serde_json::to_vec(&value).unwrap()).unwrap();
            assert!(s.selection().is_err());
        }
        discard(&state).unwrap();
        symlink(&s.menu, &state).unwrap();
        assert!(s.selection().is_err());
        assert!(discard(&state).is_err());
        symlink(&s.home, s.root.join("stage")).unwrap();
        assert!(s.clear_stage().is_err());
        assert!(s.lock().is_err());
        assert!(s.menu.exists());
    }

    #[test]
    fn repair_is_an_atomic_directory_exchange() {
        let Fixture(ref s) = Fixture::new();
        let _guard = s.lock().unwrap();
        let target = s.version("1.0").unwrap();
        let stage = s.root.join("stage");
        directory(&stage).unwrap();
        let output = stage.join("output");
        directory(&output).unwrap();
        create(&output.join("NekoPad.exe"), b"one").unwrap();
        publish(&output, &target).unwrap();
        assert!(!output.exists());
        directory(&output).unwrap();
        create(&output.join("NekoPad.exe"), b"two").unwrap();
        publish(&output, &target).unwrap();
        assert_eq!(read(&target.join("NekoPad.exe"), 20).unwrap(), b"two");
        assert_eq!(read(&output.join("NekoPad.exe"), 20).unwrap(), b"one");
        s.clear_stage().unwrap();
        assert!(!stage.exists());
        assert!(target.is_dir());
    }
}
