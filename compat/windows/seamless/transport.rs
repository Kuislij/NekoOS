//! Single-use local display transport for the disposable NekoOS QA profile.
//! Xvfb, the Xpra server and its trusted viewer have three different roots,
//! PID and network namespaces. No application is launched by this process.
//! The caller can only choose between two scales and end the lease.
use std::env;
use std::fs;
use std::io::{self, BufRead, Read};
use std::os::unix::fs::{FileTypeExt, MetadataExt};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::thread;
use std::time::{Duration, Instant};

const INNER: &str = ":117";
const SOCKET: &str = "/tmp/.X11-unix/X117";
const FORWARD: &str = "/link/local";
const PYTHON: &str = include_str!("xpra_session.py");
// Only pixel data, window management, keyboard, mouse and cursor updates.
// The Arch 6.4.4 XKB extension needs Xlib symbols visible to the interpreter.
// Load the system library for the two trusted Xpra processes only.
const COMMON: &[&str] = &[
    "--splash=no",
    "--clipboard=no",
    "--file-transfer=no",
    "--open-files=no",
    "--open-url=no",
    "--printing=no",
    "--audio=no",
    "--speaker=off",
    "--microphone=off",
    "--webcam=no",
    "--opengl=no",
    "--dbus=no",
    "--dbus-control=no",
    "--dbus-launch=",
    "--pulseaudio=no",
    "--notifications=no",
    "--system-tray=no",
    "--tray=no",
    "--mmap=no",
    "--sharing=no",
    "--lock=yes",
    "--bell=no",
    "--remote-logging=no",
    "--mdns=no",
    "--reconnect=no",
    "--http=no",
    "--html=no",
    "--systemd-run=no",
    "--gstreamer=no",
    "--encoding=auto",
    "--encodings=rgb24,rgb32",
    "--video-encoders=none",
    "--video-decoders=none",
    "--forward-xdg-open=no",
    "--control=no",
    "--commands=no",
    "--shell=no",
    "--start-new-commands=no",
    "--ssl-upgrade=no",
    "--ssh-upgrade=no",
    "--rfb-upgrade=no",
    "--rdp-upgrade=no",
    "--xsettings=no",
    "--source=",
    "--source-start=",
    "--key-shortcut=none",
    "--socket-dirs=/run/user/1000/xpra",
    "--client-socket-dirs=/run/user/1000/xpra",
];

#[derive(Copy, Clone, PartialEq, Eq)]
enum Role {
    Display,
    Server,
    Viewer,
}

struct Plan {
    space: PathBuf,
    display: String,
    outer: PathBuf,
    scale: String,
}

fn invalid() -> io::Error {
    io::Error::other("invalid local display lease")
}

fn outer_socket(display: &str) -> io::Result<PathBuf> {
    let short = display.strip_suffix(".0").unwrap_or(display);
    let id = short.strip_prefix(':').ok_or_else(invalid)?;
    let number = id.parse::<u16>().map_err(|_| invalid())?;
    if number > 99 || id != number.to_string() {
        return Err(invalid());
    }
    Ok(PathBuf::from(format!("/tmp/.X11-unix/X{number}")))
}

fn own(path: &Path, dir: bool) -> io::Result<()> {
    let info = path.symlink_metadata()?;
    if info.uid() != 1000
        || info.mode() & 0o077 != 0
        || path.canonicalize()? != path
        || (if dir {
            !info.is_dir()
        } else {
            !info.is_file() || info.nlink() != 1 || !(1..=4096).contains(&info.len())
        })
    {
        return Err(invalid());
    }
    Ok(())
}

impl Plan {
    fn new(space: PathBuf, display: String, scale: String) -> io::Result<Self> {
        if !matches!(scale.as_str(), "1" | "1.25") || !space.is_absolute() {
            return Err(invalid());
        }
        own(&space, true)?;
        for folder in ["sockets", "link"] {
            let dir = space.join(folder);
            own(&dir, true)?;
            if dir.read_dir()?.next().is_some() {
                return Err(invalid());
            }
        }
        for file in ["outer", "inner", "passwd", "group"] {
            own(&space.join(file), false)?
        }
        if fs::read(space.join("inner"))? == fs::read(space.join("outer"))? {
            return Err(invalid());
        }
        let outer = outer_socket(&display)?;
        if !outer.symlink_metadata()?.file_type().is_socket() {
            return Err(invalid());
        }
        Ok(Self {
            space,
            display,
            outer,
            scale,
        })
    }
    fn command(&self, role: Role) -> Command {
        let mut cmd = Command::new("/usr/bin/bwrap");
        let viewer = role == Role::Viewer;
        cmd.env_clear()
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        cmd.args([
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--assert-userns-disabled",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            "--clearenv",
            "--ro-bind",
            "/usr",
            "/usr",
            "--symlink",
            "usr/bin",
            "/bin",
            "--symlink",
            "usr/bin",
            "/sbin",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/run",
            "--perms",
            "0700",
            "--dir",
            "/run/user/1000",
            "--tmpfs",
            "/home/check",
            "--chdir",
            "/home/check",
        ]);
        for (name, value) in [
            ("HOME", "/home/check"),
            ("PATH", "/usr/bin"),
            ("USER", "check"),
            ("XDG_RUNTIME_DIR", "/run/user/1000"),
            ("XDG_SESSION_TYPE", "x11"),
            ("LC_ALL", "C.UTF-8"),
            ("GDK_BACKEND", "x11"),
            ("NO_AT_BRIDGE", "1"),
            ("XPRA_XSHM", "0"),
            ("XAUTHORITY", "/auth"),
            ("DISPLAY", if viewer { &self.display } else { INNER }),
        ] {
            cmd.args(["--setenv", name, value]);
        }
        for name in [
            "/etc/ld.so.cache",
            "/etc/fonts",
            "/etc/nsswitch.conf",
            "/etc/xpra",
        ] {
            cmd.args(["--ro-bind", name, name]);
        }
        if viewer {
            let folder = self.space.parent().and_then(Path::file_name);
            let name = match folder.and_then(|s| s.to_str()) {
                Some("folio") => "Folio",
                Some("tally") => "Tally",
                _ => "NekoOS",
            };
            cmd.args(["--setenv", "NEKO_TASK_TITLE", name]);
        }
        for (source, target) in [
            ("passwd", "/etc/passwd"),
            ("group", "/etc/group"),
            (if viewer { "outer" } else { "inner" }, "/auth"),
        ] {
            cmd.arg("--ro-bind")
                .arg(self.space.join(source))
                .arg(target);
        }
        match role {
            Role::Display => {
                cmd.arg("--bind")
                    .arg(self.space.join("sockets"))
                    .arg("/tmp/.X11-unix");
            }
            Role::Server => {
                cmd.arg("--ro-bind")
                    .arg(self.space.join("sockets/X117"))
                    .arg(SOCKET);
                cmd.arg("--bind").arg(self.space.join("link")).arg("/link");
            }
            Role::Viewer => {
                cmd.arg("--ro-bind").arg(&self.outer).arg(&self.outer);
                cmd.arg("--ro-bind")
                    .arg(self.space.join("link/local"))
                    .arg(FORWARD);
            }
        }
        cmd.args(["--remount-ro", "/", "--"]);
        if role == Role::Display {
            let size = if self.scale == "1" {
                "1280x800x24"
            } else {
                "1024x640x24"
            };
            cmd.args([
                "/usr/bin/Xvfb",
                INNER,
                "-noreset",
                "-auth",
                "/auth",
                "-nolisten",
                "tcp",
                "-extension",
                "MIT-SHM",
                "-screen",
                "0",
                size,
            ]);
        } else {
            cmd.args(["/usr/bin/python3", "-IB", "-c", PYTHON]);
            if viewer {
                cmd.args([
                    "attach",
                    "socket:///link/local",
                    "--modal-windows=yes",
                    "--window-close=forward",
                    "--headerbar=no",
                    // Both ends use X11 on this machine. Preserve XKB groups
                    // instead of rebuilding a translated table of keysyms.
                    "--keyboard-raw=yes",
                    "--title=@title@",
                ])
                .arg(format!("--desktop-scaling={}", self.scale));
            } else {
                cmd.args([
                    "seamless",
                    INNER,
                    "--use-display=yes",
                    "--exit-with-client=yes",
                    "--attach=no",
                    "--daemon=no",
                    "--socket-permissions=600",
                    "--bind=/link/local",
                    "--sessions-dir=/run/user/1000/sessions",
                    "--resize-display=no",
                ]);
            }
            cmd.args(COMMON);
        }
        cmd
    }
}

struct Lease(Vec<Child>);

impl Drop for Lease {
    fn drop(&mut self) {
        for child in self.0.iter_mut().rev() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn socket(path: &Path, private: bool) -> io::Result<bool> {
    let stat = match path.symlink_metadata() {
        Ok(value) => value,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(error) => return Err(error),
    };
    if stat.uid() != 1000 || !stat.file_type().is_socket() || private && stat.mode() & 0o077 != 0 {
        return Err(invalid());
    }
    Ok(true)
}

impl Lease {
    fn alive(&mut self) -> io::Result<()> {
        for task in &mut self.0 {
            if task.try_wait()?.is_some() {
                return Err(io::Error::other("display process stopped"));
            }
        }
        Ok(())
    }
    fn wait(
        &mut self,
        stop: &Receiver<()>,
        mut condition: impl FnMut() -> io::Result<bool>,
    ) -> io::Result<()> {
        let limit = Instant::now() + Duration::from_secs(20);
        while Instant::now() < limit {
            self.alive()?;
            if !matches!(stop.try_recv(), Err(TryRecvError::Empty)) {
                return Err(invalid());
            }
            if condition()? {
                return Ok(());
            }
            thread::sleep(Duration::from_millis(40));
        }
        Err(io::Error::other("display not ready"))
    }
}

fn run(plan: Plan) -> io::Result<()> {
    let (release, stop) = mpsc::channel();
    thread::spawn(move || {
        let _ = io::stdin().read(&mut [0]);
        let _ = release.send(());
    });
    let mut lease = Lease(Vec::new());
    lease.0.push(plan.command(Role::Display).spawn()?);
    lease.wait(&stop, || socket(&plan.space.join("sockets/X117"), false))?;
    lease.0.push(plan.command(Role::Server).spawn()?);
    lease.wait(&stop, || socket(&plan.space.join("link/local"), true))?;
    let mut client = plan.command(Role::Viewer).stdout(Stdio::piped()).spawn()?;
    let log = client.stdout.take().ok_or_else(invalid)?;
    lease.0.push(client);
    let (send, attached) = mpsc::channel();
    thread::spawn(move || {
        // Match only the handshake emitted by the pinned client. Keep draining
        // messages without forwarding titles, clipboard data or local paths.
        let mut reader = io::BufReader::new(log);
        let mut line = String::new();
        loop {
            line.clear();
            let Ok(size) = reader.by_ref().take(4097).read_line(&mut line) else {
                break;
            };
            if size == 0 || size > 4096 {
                break;
            }
            if line
                .trim_end()
                .ends_with("Attached to xpra server at socket:///link/local")
            {
                let _ = send.send(());
            }
        }
    });
    lease.wait(&stop, || match attached.try_recv() {
        Ok(()) => Ok(true),
        Err(TryRecvError::Empty) => Ok(false),
        Err(_) => Err(invalid()),
    })?;
    println!("READY");
    loop {
        lease.alive()?;
        match stop.recv_timeout(Duration::from_millis(100)) {
            Err(mpsc::RecvTimeoutError::Timeout) => (),
            _ => return Ok(()),
        }
    }
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    if args.len() != 3 {
        return Err(invalid());
    }
    run(Plan::new(
        PathBuf::from(&args[0]),
        args[1].clone(),
        args[2].clone(),
    )?)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn args(role: Role) -> Vec<String> {
        let plan = Plan {
            space: "/private".into(),
            display: ":0".into(),
            outer: outer_socket(":0").unwrap(),
            scale: "1".into(),
        };
        let c = plan.command(role);
        c.get_args()
            .map(|x| x.to_str().unwrap().to_string())
            .collect()
    }
    #[test]
    fn local_only() {
        for s in [
            "remote:0", "::0", ":117", "0", ":2.1", ":00", ":0/./1", ":+1", "-1", ":1.0.0",
        ] {
            assert!(outer_socket(s).is_err())
        }
        assert_eq!(
            outer_socket(":0.0").unwrap(),
            Path::new("/tmp/.X11-unix/X0")
        );
    }
    #[test]
    fn preserve_local_layout_groups() {
        assert!(args(Role::Viewer).contains(&"--keyboard-raw=yes".to_string()));
        for role in [Role::Display, Role::Server, Role::Viewer] {
            let a = args(role);
            assert_eq!(a.contains(&"NEKO_TASK_TITLE".to_string()), role == Role::Viewer);
        }
    }
    #[test]
    fn desktop_key_only_in_viewer() {
        for role in [Role::Display, Role::Server, Role::Viewer] {
            let a = args(role);
            for path in ["/tmp/.X11-unix/X0", "/private/outer", ":0"] {
                assert_eq!(a.contains(&path.to_string()), role == Role::Viewer);
            }
            assert_eq!(
                a.contains(&"/private/inner".to_string()),
                role != Role::Viewer
            );
            for required in [
                "--unshare-all",
                "--die-with-parent",
                "--disable-userns",
                "--remount-ro",
                "--clearenv",
            ] {
                assert!(a.contains(&required.to_string()))
            }
            assert!(
                !a.iter()
                    .any(|s| s.starts_with("/home/neko") || s.starts_with("--bind-tcp"))
            );
        }
    }
    #[test]
    fn no_implicit_transfers() {
        for role in [Role::Server, Role::Viewer] {
            let a = args(role);
            for feature in [
                "file-transfer",
                "open-files",
                "open-url",
                "forward-xdg-open",
                "clipboard",
                "audio",
                "webcam",
                "printing",
                "dbus",
                "control",
                "shell",
                "commands",
                "start-new-commands",
                "system-tray",
                "http",
                "mdns",
            ] {
                let flag = format!("--{feature}=");
                assert_eq!(
                    a.iter()
                        .filter(|s| s.starts_with(&flag))
                        .collect::<Vec<_>>(),
                    [&format!("{flag}no")]
                );
            }
        }
    }
}
