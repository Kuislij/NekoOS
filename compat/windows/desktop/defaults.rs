//! Change the calling user's EXE/MSI choices only after an explicit selection.
//! No privileged helper, application files, or general-purpose file arguments.
mod associations;

use associations::{ID, edit, types};
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const MAX: u64 = 256 * 1024;
const HELP: &str = "neko-windows-defaults status | enable|disable exe|msi|both ВЕРСИЯ";

unsafe extern "C" {
    fn getuid() -> u32;
    fn geteuid() -> u32;
}

fn location() -> Result<(PathBuf, u32)> {
    // SAFETY: Linux uid accessors have no input or lifetime requirements.
    let (uid, effective) = unsafe { (getuid(), geteuid()) };
    if uid == 0 || uid != effective {
        return Err("Настройки доступны только обычному пользователю.".into());
    }
    let dir = match env::var_os("XDG_CONFIG_HOME").map(PathBuf::from) {
        Some(dir) if dir.is_absolute() => dir,
        _ => PathBuf::from(env::var_os("HOME").ok_or("Не задан HOME.")?).join(".config"),
    };
    let meta = dir.symlink_metadata()?;
    if dir.canonicalize()? != dir || !meta.is_dir() || meta.uid() != uid || meta.mode() & 0o022 != 0
    {
        return Err("Проверьте права на папку настроек.".into());
    }
    Ok((dir, uid))
}

fn gio() -> Command {
    let mut cmd = Command::new("/usr/bin/gio");
    cmd.env("LC_ALL", "C")
        .env("GIO_USE_VFS", "local")
        .stdin(Stdio::null());
    cmd
}

fn chosen(kind: &str) -> Result<bool> {
    let result = gio().args(["mime", kind]).output()?;
    if !result.status.success() {
        return Err("Не удалось получить выбор Xfce.".into());
    }
    let output = std::str::from_utf8(&result.stdout)?;
    let first = output.lines().next().ok_or("Нет ответа GIO.")?;
    if first.starts_with("No default applications for ") {
        return Ok(false);
    }
    if !first.starts_with("Default application for ") {
        return Err("Непонятный ответ GIO.".into());
    }
    Ok(first.rsplit_once(": ").is_some_and(|(_, name)| name == ID))
}

fn version(path: &Path) -> Result<String> {
    let result = gio()
        .args(["info", "-n", "-a", "etag::value"])
        .arg(path)
        .output()?;
    let tag = std::str::from_utf8(&result.stdout)?
        .lines()
        .find_map(|line| line.trim().strip_prefix("etag::value: "))
        .ok_or("Нет версии mimeapps.list.")?;
    if !result.status.success()
        || tag.is_empty()
        || !tag.bytes().all(|b| b.is_ascii_digit() || b == b':')
    {
        return Err("Не удалось проверить версию mimeapps.list.".into());
    }
    Ok(tag.into())
}

fn read(path: &Path, uid: u32) -> Result<(String, String)> {
    let meta = match path.symlink_metadata() {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            return Ok(("absent".into(), String::new()));
        }
        other => other?,
    };
    if !meta.is_file()
        || meta.uid() != uid
        || meta.nlink() != 1
        || meta.len() > MAX
        || meta.mode() & 0o022 != 0
    {
        return Err("Нужен собственный обычный mimeapps.list без ссылок.".into());
    }
    let tag = version(path)?;
    // O_NOFOLLOW | O_NONBLOCK on the x86-64 Linux target.
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(0x20000 | 0x800)
        .open(path)?;
    let actual = file.metadata()?;
    let mut contents = String::new();
    if (actual.dev(), actual.ino()) != (meta.dev(), meta.ino())
        || file.take(MAX + 1).read_to_string(&mut contents)? > MAX as usize
        || version(path)? != tag
    {
        return Err("Настройки изменились при чтении.".into());
    }
    Ok((tag, contents))
}

fn save(path: &Path, tag: &str, data: &str) -> Result<()> {
    if data.len() as u64 > MAX {
        return Err("Слишком большой файл настроек.".into());
    }
    // Complete the input before spawning GIO so a stopped controller
    // cannot send half a file. The temporary file is unlinked immediately.
    let tmp = path.with_file_name(format!(".neko-mime-{}", std::process::id()));
    let mut input = OpenOptions::new()
        .create_new(true)
        .mode(0o600)
        .read(true)
        .write(true)
        .open(&tmp)?;
    fs::remove_file(tmp)?;
    input.write_all(data.as_bytes())?;
    input.rewind()?;
    let mut cmd = gio();
    cmd.args(["save", "--private"]);
    if tag == "absent" {
        cmd.arg("--create");
    } else {
        cmd.args(["--etag", tag]);
    }
    if !cmd.arg(path).stdin(input).status()?.success() {
        return Err("Настройки изменились или не удалось сохранить файл.".into());
    }
    Ok(())
}

fn execute() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    if args == ["--help"] {
        println!("{HELP}");
        return Ok(());
    }
    let (folder, uid) = location()?;
    let lock = File::open(&folder)?;
    lock.try_lock()
        .map_err(|_| "Папка настроек занята. Повторите действие.")?;
    let path = folder.join("mimeapps.list");
    let (tag, old) = read(&path, uid)?;
    if args == ["status"] {
        println!("version={tag}");
        for kind in types("both")? {
            println!("{kind}={}", chosen(kind)?);
        }
        return Ok(());
    }
    let [verb, scope, expected] = &args[..] else {
        return Err(HELP.into());
    };
    let enable = match verb.as_str() {
        "enable" => true,
        "disable" => false,
        _ => return Err(HELP.into()),
    };
    if expected != &tag {
        return Err("Настройки изменились. Проверьте выбор ещё раз.".into());
    }
    let kinds = types(scope)?;
    let new = edit(&old, kinds, enable)?;
    if new != old {
        save(&path, &tag, &new)?;
    }
    let (current_tag, actual) = read(&path, uid)?;
    if actual != new {
        return Err("Другой процесс изменил настройки. Проверьте выбор в Xfce.".into());
    }
    for kind in kinds {
        if !matches!(chosen(kind), Ok(enabled) if enabled == enable) {
            // A desktop-specific or system override may win. Never replace
            // another change with the previous snapshot.
            if new != old {
                save(&path, &current_tag, &old)?;
            }
            return Err("Xfce не подтвердил выбор. Проверьте обработчики в настройках.".into());
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    if let Err(error) = execute() {
        eprintln!("neko-windows-defaults: {error}");
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
