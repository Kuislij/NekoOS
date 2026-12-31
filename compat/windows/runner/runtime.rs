//! Local only. A Wine prefix isolates settings, not access to the Linux session.
use crate::cli::Options;
use crate::protocol::{Outcome, request, windows_path};
use std::env;
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{self, Read, Write};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

const WINE: &str = "/usr/bin/wine";
const BOOT: &str = "/usr/bin/wineboot";
const BRIDGE: &str = "/usr/local/lib/nekoos/windows/neko-win32.exe";
const MONO: &str = "wine-11.18-1-mono-11.3.0-1";
static CANCELLED: AtomicBool = AtomicBool::new(false);

fn select_runtime(request: &str, packages: &[u8]) -> Option<&'static str> {
    if request == "wine-mono" {
        return (packages == b"wine 11.18-1\nntsync-autoload 1-1\nwine-mono 11.3.0-1\n")
            .then_some(MONO);
    }
    let installed = match packages {
        b"wine 11.17-1\nntsync-autoload 1-1\n" => "wine-11.17-1",
        b"wine 11.18-1\nntsync-autoload 1-1\n" => "wine-11.18-1",
        _ => return None,
    };
    (request == "wine" || request == installed).then_some(installed)
}

fn installed_runtime(request: &str) -> Option<&'static str> {
    if !matches!(
        request,
        "wine" | "wine-11.17-1" | "wine-11.18-1" | "wine-mono"
    ) {
        return None;
    }
    let mut args = vec!["-Q", "wine", "ntsync-autoload"];
    if request == "wine-mono" {
        args.push("wine-mono");
    }
    let output = Command::new("/usr/bin/pacman")
        .env_clear()
        .env("LC_ALL", "C")
        .args(args)
        .stdin(Stdio::null())
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let selected = select_runtime(request, &output.stdout)?;
    // Missing files must stop the launch before Wine can initialise a
    // prefix. This is a presence check after signed package installation.
    if selected == MONO
        && !Command::new("/usr/bin/pacman")
            .env_clear()
            .env("LC_ALL", "C")
            .args(["-Qk", "wine-mono"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .status()
            .ok()?
            .success()
    {
        return None;
    }
    Some(selected)
}

fn overrides(mono: bool) -> &'static str {
    if mono {
        "mscoree=b;mshtml,winemenubuilder.exe="
    } else {
        "mscoree,mshtml,winemenubuilder.exe="
    }
}

// Linux, x86_64. The handler only sets an atomic flag. No I/O inside a signal.
unsafe extern "C" {
    fn signal(sig: i32, handler: extern "C" fn(i32)) -> usize;
    fn getuid() -> u32;
    fn geteuid() -> u32;
}

extern "C" fn interrupt(_: i32) {
    CANCELLED.store(true, Ordering::SeqCst);
}

fn owner() -> Result<u32, String> {
    // SAFETY: libc's uid accessors have no input or lifetime requirements.
    let (uid, effective) = unsafe { (getuid(), geteuid()) };
    if uid == 0 || uid != effective {
        return Err("Запускайте программу от обычного пользователя.".into());
    }
    Ok(uid)
}

fn signals() -> Result<(), String> {
    for number in [2, 15, 1] {
        // SAFETY: Linux signal(2) with a static C handler for SIGINT, TERM, HUP.
        if unsafe { signal(number, interrupt) } == usize::MAX {
            return Err("Не удалось настроить прерывание.".into());
        }
    }
    Ok(())
}

pub fn new_file(path: &Path) -> io::Result<File> {
    OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(path)
}

fn guarded_dir(path: &Path, uid: u32) -> Result<(), String> {
    if !path.try_exists().map_err(|e| e.to_string())? {
        DirBuilder::new()
            .mode(0o700)
            .create(path)
            .map_err(|e| e.to_string())?;
    }
    let meta = path.symlink_metadata().map_err(|e| e.to_string())?;
    if !meta.is_dir() || meta.uid() != uid || meta.mode() & 0o077 != 0 {
        return Err("Нужен собственный закрытый каталог без ссылок.".into());
    }
    Ok(())
}

struct Profile {
    home: PathBuf,
    dir: PathBuf,
    prefix: PathBuf,
    mono: bool,
    _lock: File,
}

impl Profile {
    fn open(uid: u32, exe: &Path, name: &Option<String>, version: &str) -> Result<Self, String> {
        let home = env::var_os("HOME")
            .map(PathBuf::from)
            .ok_or("Не задан HOME.")?;
        let root = home.join(".neko-windows");
        if !home.is_absolute()
            || home.canonicalize().ok().as_ref() != Some(&home)
            || home.metadata().map_err(|e| e.to_string())?.uid() != uid
        {
            return Err("Проверьте домашнюю папку.".into());
        }
        guarded_dir(&root, uid)?;
        let (key, identity) = match name {
            Some(label) => (format!("named-{label}"), format!("suite:{label}")),
            None => {
                // A short directory name, never an identity or trust check.
                let mut h = DefaultHasher::new();
                exe.hash(&mut h);
                (
                    format!("file-{:016x}", h.finish()),
                    format!("exe:{}", exe.display()),
                )
            }
        };
        let dir = root.join(key);
        guarded_dir(&dir, uid)?;
        let lock = File::open(&dir).map_err(|e| e.to_string())?;
        lock.try_lock()
            .map_err(|_| "Профиль занят другим запуском.")?;
        let tag = dir.join("identity");
        if !tag.try_exists().map_err(|e| e.to_string())? {
            new_file(&tag)
                .and_then(|mut f| f.write_all(identity.as_bytes()))
                .map_err(|e| e.to_string())?;
        }
        if !tag.symlink_metadata().is_ok_and(|m| m.is_file())
            || fs::read(&tag).ok().as_deref() != Some(identity.as_bytes())
        {
            return Err("Профиль принадлежит другой программе или повреждён.".into());
        }
        // Never open an older registry with another build or guess the
        // runtime of an unversioned experimental prefix.
        if dir.join("prefix").symlink_metadata().is_ok() {
            return Err("Для старого профиля без версии нужна явная миграция.".into());
        }
        let dir = dir.join(version);
        guarded_dir(&dir, uid)?;
        let prefix = dir.join("prefix");
        guarded_dir(&prefix, uid)?;
        Ok(Self {
            home,
            dir,
            prefix,
            mono: version == MONO,
            _lock: lock,
        })
    }

    fn command(&self, binary: &str, cwd: &Path) -> Command {
        let mut cmd = Command::new(binary);
        cmd.env_clear()
            .env("PATH", "/usr/bin")
            .env("HOME", &self.home)
            .env("LANG", "C.UTF-8")
            .env("LC_ALL", "C.UTF-8")
            .env("WINEPREFIX", &self.prefix)
            .env("WINEDEBUG", "-all")
            .env("WINEDLLOVERRIDES", overrides(self.mono))
            .current_dir(cwd);
        for key in ["DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR"] {
            if let Some(value) = env::var_os(key) {
                cmd.env(key, value);
            }
        }
        cmd
    }
}

struct Exchange(PathBuf);

impl Exchange {
    fn create(profile: &Profile) -> Result<Self, String> {
        let dir = profile.dir.join(format!("request-{}", std::process::id()));
        DirBuilder::new()
            .mode(0o700)
            .create(&dir)
            .map_err(|e| e.to_string())?;
        Ok(Self(dir))
    }
}

impl Drop for Exchange {
    fn drop(&mut self) {
        // Never recurse into an application-controlled directory.
        for name in ["request", "reply", "confirmed.exe"] {
            let _ = fs::remove_file(self.0.join(name));
        }
        let _ = fs::remove_dir(&self.0);
    }
}

fn wait(child: &mut Child, end: Option<Instant>) -> Result<(), Outcome> {
    loop {
        let stop = if CANCELLED.load(Ordering::SeqCst) {
            Some(Outcome::Interrupted)
        } else if end.is_some_and(|t| Instant::now() >= t) {
            Some(Outcome::Timeout)
        } else {
            None
        };
        if let Some(reason) = stop {
            let _ = child.kill();
            let _ = child.wait();
            return Err(reason);
        }
        match child.try_wait() {
            Ok(Some(exit)) if exit.success() => return Ok(()),
            Ok(Some(_)) => return Err(Outcome::RunnerError),
            Ok(None) => thread::sleep(Duration::from_millis(10)),
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(Outcome::RunnerError);
            }
        }
    }
}

fn file(path: PathBuf) -> Result<PathBuf, String> {
    let path = path.canonicalize().map_err(|e| e.to_string())?;
    if !path.is_file() {
        return Err("Требуется обычный файл.".into());
    }
    Ok(path)
}

#[cfg(feature = "planner")]
pub fn available(name: &str) -> bool {
    [WINE, BOOT, BRIDGE].iter().all(|b| Path::new(b).is_file()) && installed_runtime(name).is_some()
}

pub fn run(cfg: Options) -> Result<Outcome, String> {
    run_image(cfg, None)
}

pub fn run_image(mut cfg: Options, reviewed: Option<&[u8]>) -> Result<Outcome, String> {
    let uid = owner()?;
    let Some(version) = installed_runtime(&cfg.runtime) else {
        return Ok(Outcome::Unavailable);
    };
    if [WINE, BOOT, BRIDGE].iter().any(|b| !Path::new(b).is_file()) {
        return Ok(Outcome::Unavailable);
    }
    let cwd = cfg.cwd.canonicalize().map_err(|e| e.to_string())?;
    if !cwd.is_dir() {
        return Err("Рабочая папка недоступна.".into());
    }
    windows_path(&cwd)?;
    // The executable path belongs to the calling shell. Marked file arguments
    // are relative to the chosen working directory, exactly like the child.
    let exe = file(cfg.exe)?;
    if !exe
        .extension()
        .is_some_and(|s| s.eq_ignore_ascii_case("exe"))
    {
        return Err("Поддерживаются только файлы .exe.".into());
    }
    for i in cfg.paths {
        cfg.args[i] = windows_path(&file(cwd.join(&cfg.args[i]))?)?;
    }
    let profile = Profile::open(uid, &exe, &cfg.profile, version)?;
    let exchange = Exchange::create(&profile)?;
    // Approved portable fixtures use the bytes we inspected. A replaced
    // download must not become the image passed to CreateProcessW.
    let exe = if let Some(image) = reviewed {
        let target = exchange.0.join("confirmed.exe");
        new_file(&target)
            .and_then(|mut file| file.write_all(image))
            .map_err(|e| e.to_string())?;
        target
    } else {
        exe
    };
    let bytes = request(&windows_path(&exe)?, &cfg.args)?;
    let inbox = exchange.0.join("request");
    let reply = exchange.0.join("reply");
    new_file(&inbox)
        .and_then(|mut f| f.write_all(&bytes))
        .map_err(|e| e.to_string())?;
    signals()?;
    let end = cfg.timeout.map(|t| Instant::now() + t);
    let ready = profile.dir.join("initialized");
    if !ready.is_file() || !profile.prefix.join("system.reg").is_file() {
        let mut child = profile
            .command(BOOT, &profile.home)
            .arg("--init")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| e.to_string())?;
        if let Err(outcome) = wait(&mut child, end) {
            return Ok(outcome);
        }
        // A private software X11 session has no DRI devices. With Wine 11.18 +
        // Mesa 26.2.3, the EGL surface can retain its previous height across
        // DXGI fullscreen changes. Configure only this new, short-lived prefix.
        #[cfg(feature = "desktop")]
        if env::var_os("NEKO_PRIVATE_GLX").as_deref() == Some(std::ffi::OsStr::new("1")) {
            if !crate::local::in_session() || version != "wine-11.18-1" || ready.exists() {
                return Ok(Outcome::RunnerError);
            }
            let mut reg = profile
                .command(WINE, &profile.home)
                .args([
                    r"C:\windows\system32\reg.exe",
                    "add",
                    r"HKCU\Software\Wine\X11 Driver",
                    "/v",
                    "UseEGL",
                    "/t",
                    "REG_SZ",
                    "/d",
                    "N",
                    "/f",
                ])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .map_err(|e| e.to_string())?;
            let limit = Instant::now() + Duration::from_secs(30);
            if let Err(outcome) = wait(&mut reg, Some(end.map_or(limit, |t| t.min(limit)))) {
                return Ok(outcome);
            }
        }
        if !ready.exists() {
            new_file(&ready).map_err(|e| e.to_string())?;
        }
    }
    let drive = profile.prefix.join("dosdevices/z:");
    if drive.canonicalize().as_deref().ok() != Some(Path::new("/")) {
        return Err("Сопоставление диска Z: изменилось.".into());
    }
    let mut child = profile
        .command(WINE, &cwd)
        // Configure the host EGL logger at the source. Never inspect, filter
        // or rewrite any of the application's three inherited streams.
        .env("EGL_LOG_LEVEL", &cfg.egl_log)
        .arg(BRIDGE)
        .arg(windows_path(&inbox)?)
        .arg(windows_path(&reply)?)
        .spawn()
        .map_err(|e| e.to_string())?;
    if let Err(outcome) = wait(&mut child, end) {
        return Ok(outcome);
    }
    let mut record = Vec::new();
    if !reply
        .symlink_metadata()
        .is_ok_and(|m| m.is_file() && m.len() == 12)
    {
        return Ok(Outcome::RunnerError);
    }
    File::open(&reply)
        .and_then(|f| f.take(13).read_to_end(&mut record))
        .map_err(|e| e.to_string())?;
    Ok(Outcome::from_reply(&record))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mono_is_opt_in_and_bound_to_the_complete_runtime() {
        let all = b"wine 11.18-1\nntsync-autoload 1-1\nwine-mono 11.3.0-1\n";
        assert_eq!(select_runtime("wine-mono", all), Some(MONO));
        assert_eq!(select_runtime("wine", all), None);
        assert_eq!(
            select_runtime("wine-mono", b"wine 11.18-1\nntsync-autoload 1-1\n"),
            None
        );
        for item in [
            "wine 11.17-1\nntsync-autoload 1-1\nwine-mono 11.3.0-1\n",
            "wine 11.18-1\nntsync-autoload 1-1\nwine-mono 11.3.0-2\n",
        ] {
            assert_eq!(select_runtime("wine-mono", item.as_bytes()), None);
        }
        assert_eq!(overrides(false), "mscoree,mshtml,winemenubuilder.exe=");
        assert_eq!(overrides(true), "mscoree=b;mshtml,winemenubuilder.exe=");
    }

    #[test]
    fn reviewed_versions_never_fall_back_to_another_build() {
        let a = b"wine 11.17-1\nntsync-autoload 1-1\n";
        let b = b"wine 11.18-1\nntsync-autoload 1-1\n";
        assert_eq!(select_runtime("wine", a), Some("wine-11.17-1"));
        assert_eq!(select_runtime("wine-11.18-1", b), Some("wine-11.18-1"));
        assert_eq!(select_runtime("wine-11.18-1", a), None);
        assert_eq!(select_runtime("wine-11.17-1", b), None);
        assert_eq!(select_runtime("proton", b), None);
        assert_eq!(select_runtime("wine", b"wine 11.18-1\n"), None);
        assert_eq!(
            select_runtime("wine", b"wine 11.18-2\nntsync-autoload 1-1\n"),
            None
        );
    }
}
