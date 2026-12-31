//! Bounded, inert copies of a single game folder. No original directory is
//! passed to Wine. An approved set of bytes cannot grow between plan and use.
use crate::formats;
use crate::store::{MAX, Result, create, directory, ensure, hash, read, sync, uid};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File, Metadata, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

const COUNT: usize = 1024;
pub const CAP: u64 = 64 * 1024 * 1024;
// This allowance belongs only to the explicitly selected Windows executable.
// It consumes the same folder budget as other files, not a second budget.
const SELECTED_PE: u64 = CAP / 2;

// Case-only aliases, device names and alternate streams are ambiguous on Windows.
fn component(s: &str) -> bool {
    let stem = s
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end()
        .to_ascii_uppercase();
    let port = stem
        .strip_prefix("COM")
        .or_else(|| stem.strip_prefix("LPT"));
    !s.is_empty()
        && !s.ends_with([' ', '.'])
        && s.len() <= 180
        && !s.chars().any(|ch| {
            ch.is_control()
                || r#"<>:"/\|?*"#.contains(ch)
                || matches!(ch, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
        })
        && !matches!(
            stem.as_str(),
            "AUX" | "PRN" | "NUL" | "CON" | "CONIN$" | "CONOUT$"
        )
        && !port.is_some_and(|s| s.chars().count() == 1 && "0123456789¹²³".contains(s))
}

pub fn title(s: &str) -> bool {
    component(s)
        && !s.starts_with([' ', '.'])
        && s.chars().count() <= 48
        && s.chars()
            .all(|c| c.is_alphanumeric() || " _-().".contains(c))
}

fn open_dir(p: &Path) -> Result<File> {
    Ok(OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_DIRECTORY)
        .open(p)?)
}

fn anchor(folder: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", folder.as_raw_fd()))
}

fn owned(m: &Metadata, device: u64) -> Result<()> {
    ensure(
        m.uid() == uid() && m.dev() == device && m.mode() & 0o022 == 0,
        "Проверьте владельца, диск и права файлов игры.",
    )
}

fn key(m: &Metadata) -> Result<String> {
    // Device numbers can change across boots. Check the home filesystem
    // separately and use creation time to distinguish reused inode numbers.
    Ok(format!(
        "{}-{}",
        m.ino(),
        m.created()?.duration_since(UNIX_EPOCH)?.as_nanos()
    ))
}

#[derive(Default)]
pub struct Tree {
    pub identity: String,
    pub size: u64,
    files: BTreeMap<String, Option<Vec<u8>>>,
}

impl Tree {
    /// Opening a file directly in Downloads must never copy the rest of Downloads.
    pub fn single(home: &Path, path: &Path) -> Result<Self> {
        Self::download(home, path, MAX)
    }

    fn download(home: &Path, path: &Path, limit: u64) -> Result<Self> {
        let name = path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("Нужно имя в UTF-8.")?;
        ensure(
            component(name)
                && path.parent() == Some(home.join("Downloads").as_path())
                && path.canonicalize()?.as_os_str() == path.as_os_str(),
            "Нужен обычный файл в папке загрузок.",
        )?;
        let root = open_dir(home)?;
        let device = root.metadata()?.dev();
        let dir = open_dir(&anchor(&root).join("Downloads"))?;
        owned(&dir.metadata()?, device)?;
        let file = anchor(&dir).join(name);
        let before = file.symlink_metadata()?;
        owned(&before, device)?;
        ensure(
            before.is_file() && before.nlink() == 1,
            "Ссылки на другие файлы не поддерживаются.",
        )?;
        let content = read(&file, limit)?;
        let after = file.symlink_metadata()?;
        ensure(
            key(&before)? == key(&after)?
                && before.ctime() == after.ctime()
                && before.ctime_nsec() == after.ctime_nsec(),
            "Файл изменился.",
        )?;
        Ok(Self {
            identity: key(&before)?,
            size: content.len() as u64,
            files: BTreeMap::from([(name.to_owned(), Some(content))]),
        })
    }

    pub fn entries(&self) -> impl Iterator<Item = (&str, Option<&[u8]>)> {
        self.files
            .iter()
            .map(|(name, data)| (name.as_str(), data.as_deref()))
    }

    pub fn from(home: &Path, path: &Path) -> Result<Self> {
        Self::folder(home, path, None)
    }

    /// Only for a local launch, its private working copy and profile transfer.
    /// The caller still inspects the full tree and binds approval to its digest.
    pub fn selected(home: &Path, file: &Path) -> Result<Self> {
        let parent = file.parent().ok_or("Укажите папку с программой.")?;
        let name = file
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("Нужно имя в UTF-8.")?;
        ensure(
            parent.join(name).as_os_str() == file.as_os_str(),
            "Неверный путь к программе.",
        )?;
        let selected = name.to_ascii_lowercase().ends_with(".exe").then_some(name);
        let tree = if parent == home.join("Downloads") {
            Self::download(
                home,
                file,
                if selected.is_some() { SELECTED_PE } else { MAX },
            )?
        } else {
            Self::folder(home, parent, selected)?
        };
        if let Some(Some(bytes)) = tree.files.get(name)
            && bytes.len() as u64 > MAX
        {
            ensure(bytes.starts_with(b"MZ"), "Нужна оконная программа Windows.")?;
            let kind = formats::identify(bytes);
            ensure(
                kind.format == "pe-gui" && matches!(kind.machine, "x86" | "x64"),
                "Нужна оконная программа Windows x86 или x64.",
            )?;
        }
        Ok(tree)
    }

    fn folder(home: &Path, path: &Path, selected: Option<&str>) -> Result<Self> {
        let relative = path.strip_prefix(home)?;
        ensure(
            !relative.as_os_str().is_empty()
                && path.canonicalize()?.as_os_str() == path.as_os_str(),
            "Укажите настоящую папку без ссылок.",
        )?;
        let mut current = open_dir(home)?;
        let device = current.metadata()?.dev();
        for part in relative {
            let name = part.to_str().ok_or("Имя папки должно быть в UTF-8.")?;
            ensure(component(name), "Некорректное имя папки.")?;
            current = open_dir(&anchor(&current).join(part))?;
            owned(&current.metadata()?, device)?;
        }
        let mut result = Self {
            identity: key(&current.metadata()?)?,
            ..Self::default()
        };
        result.visit(current, device, "", 0, selected)?;
        Ok(result)
    }

    fn visit(
        &mut self,
        dir: File,
        dev: u64,
        prefix: &str,
        depth: u32,
        selected: Option<&str>,
    ) -> Result<()> {
        ensure(depth <= 10, "Слишком много вложенных папок.")?;
        let before = dir.metadata()?;
        let mut seen = HashSet::new();
        for item in fs::read_dir(anchor(&dir))? {
            let item = item?;
            let component_name = item
                .file_name()
                .into_string()
                .map_err(|_| "Нужно имя в UTF-8.")?;
            let path = format!("{prefix}{component_name}");
            ensure(
                component(&component_name)
                    && path.encode_utf16().count() <= 210
                    && seen.insert(component_name.to_uppercase()),
                "Неоднозначное имя Windows или слишком длинный путь.",
            )?;
            ensure(
                self.files.len() < COUNT,
                "Слишком много файлов. Лимит теста — 1024 записи.",
            )?;
            let m = item.metadata()?;
            owned(&m, dev)?;
            if m.is_dir() {
                let child = open_dir(&item.path())?;
                ensure(
                    child.metadata()?.ino() == m.ino() && child.metadata()?.dev() == dev,
                    "Папка изменилась.",
                )?;
                self.files.insert(path.clone(), None);
                self.visit(child, dev, &format!("{path}/"), depth + 1, None)?;
            } else {
                ensure(
                    m.is_file() && m.nlink() == 1,
                    "Нужны обычные файлы без ссылок.",
                )?;
                let limit = if selected == Some(path.as_str()) {
                    SELECTED_PE
                } else {
                    MAX
                };
                ensure(
                    m.len() <= CAP - self.size,
                    "Лимит проверки — 64 МиБ на папку.",
                )?;
                ensure(
                    m.len() <= limit,
                    if limit == MAX {
                        "Лимит проверки — 16 МиБ на файл."
                    } else {
                        "Лимит проверки — 32 МиБ на выбранную программу."
                    },
                )?;
                let data = read(&item.path(), m.len())?;
                let after = item.metadata()?;
                ensure(
                    m.ino() == after.ino()
                        && m.ctime() == after.ctime()
                        && m.ctime_nsec() == after.ctime_nsec()
                        && after.nlink() == 1
                        && data.len() as u64 == m.len(),
                    "Файл изменился.",
                )?;
                self.size += m.len();
                self.files.insert(path, Some(data));
            }
        }
        let after = dir.metadata()?;
        ensure(
            before.ctime() == after.ctime() && before.ctime_nsec() == after.ctime_nsec(),
            "Состав папки изменился.",
        )
    }

    pub fn count(&self) -> usize {
        self.files.len()
    }

    pub fn digest(&self) -> String {
        let mut sha = Sha256::new();
        for (path, entry) in &self.files {
            sha.update((path.len() as u64).to_le_bytes());
            sha.update(path.as_bytes());
            sha.update([u8::from(entry.is_some())]);
            if let Some(data) = entry {
                sha.update((data.len() as u64).to_le_bytes());
                sha.update(data);
            }
        }
        format!("{:x}", sha.finalize())
    }

    pub fn executable(&self, name: &str) -> Result<(&'static str, String)> {
        ensure(
            !name.contains('/') && name.to_ascii_lowercase().ends_with(".exe"),
            "Выберите EXE в корне папки игры.",
        )?;
        let data = self
            .files
            .get(name)
            .and_then(Option::as_ref)
            .ok_or("Нет выбранного EXE.")?;
        let kind = formats::identify(data);
        ensure(
            kind.format == "pe-gui" && matches!(kind.machine, "x86" | "x64"),
            "Поддерживается оконная программа Windows x86 или x64.",
        )?;
        Ok((kind.machine, hash(data)))
    }

    pub fn main_program(&self) -> Result<String> {
        let mut candidates = self
            .files
            .keys()
            .filter(|name| self.executable(name).is_ok());
        let first = candidates
            .next()
            .ok_or("Мастер не создал оконную программу в выбранной папке.")?;
        ensure(
            candidates.next().is_none(),
            "Найдено несколько программ. Нельзя выбрать игру автоматически.",
        )?;
        Ok(first.clone())
    }

    pub fn writable_target(&self) -> Result<()> {
        ensure(
            !self.files.keys().any(|s| s.eq_ignore_ascii_case("install")),
            "В исходной папке уже есть Install. Выберите отдельную папку установщика.",
        )
    }

    pub fn write(&self, target: &Path) -> Result<()> {
        for (key, value) in &self.files {
            let path = target.join(key);
            match value {
                Some(bytes) => create(&path, bytes)?,
                None => directory(&path)?,
            }
        }
        for (key, _) in self.files.iter().rev().filter(|(_, v)| v.is_none()) {
            sync(&target.join(key))?;
        }
        sync(target)
    }

    // Reject data overlays colliding with the program, including case aliases.
    pub fn fits(&self, data: &Self) -> Result<()> {
        let names: HashSet<_> = self.files.keys().map(|s| s.to_uppercase()).collect();
        ensure(
            self.files.len() + data.files.len() <= COUNT
                && self.size + data.size <= CAP
                && data.files.keys().all(|name| {
                    !names.contains(&name.to_uppercase())
                        || (self.files.get(name) == Some(&None)
                            && data.files.get(name) == Some(&None))
                }),
            "Данные профиля конфликтуют с файлами игры.",
        )
    }

    pub fn changes(&self, mut after: Self) -> Result<Self> {
        for (name, original) in &self.files {
            ensure(
                after.files.get(name) == Some(original),
                "Игра изменила исходные файлы. Сохранена прежняя версия профиля.",
            )?;
            if let Some(data) = original {
                after.size -= data.len() as u64;
                after.files.remove(name);
            }
        }
        // Include only directories necessary to restore added files.
        let mut parents = HashSet::new();
        for (name, _) in after.files.iter().filter(|(_, v)| v.is_some()) {
            for p in Path::new(name).ancestors().skip(1) {
                parents.insert(p.to_path_buf());
            }
        }
        after
            .files
            .retain(|name, v| v.is_some() || parents.contains(Path::new(name)));
        self.fits(&after)?;
        Ok(after)
    }
}
