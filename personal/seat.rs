//! First account and login readiness for the dedicated installed-profile VM.
//! No listening port, guest shell, host command execution or automatic user login.
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread::sleep;
use std::time::{Duration, Instant};

type Check<T> = Result<T, &'static str>;
const PORT: &str = "/dev/virtio-ports/org.nekoos.seat.1";
const IDENTITY: &str = "/etc/nekoos/person";
const GENERATION: &str = "/etc/nekoos/generation";

fn ensure(test: bool, code: &'static str) -> Check<()> {
    if test { Ok(()) } else { Err(code) }
}

fn hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn login_name(value: &str) -> bool {
    !matches!(value, "root" | "neko" | "lightdm" | "nobody" | "daemon")
        && (1..=31).contains(&value.len())
        && value.as_bytes()[0].is_ascii_lowercase()
        && value.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_' || c == b'-')
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Job { Create, Boot, CheckLogin, Stage }

struct Request<'a> {
    job: Job,
    id: &'a str,
    login: &'a str,
    locale: &'a str,
    role: &'a str,
    release: &'a [&'a str],
}

fn request<'a>(words: &'a [&'a str]) -> Check<Request<'a>> {
    ensure(words.len() >= 5, "FIELDS")?;
    let job = match words[0] {
        "CREATE" => Job::Create,
        "BOOT" => Job::Boot,
        "LOGIN" => Job::CheckLogin,
        "STAGE" => Job::Stage,
        _ => return Err("JOB"),
    };
    let id = words[1];
    ensure(id.strip_prefix("gen-").is_some_and(|s| hex(s, 32)), "GENERATION")?;
    ensure(login_name(words[2]), "LOGIN_NAME")?;
    ensure(matches!(words[3], "en_US.UTF-8" | "ru_RU.UTF-8"), "LOCALE")?;
    ensure(matches!(words[4], "admin" | "standard"), "ROLE")?;
    if job == Job::Stage {
        ensure(words.len() == 8 && words[5] == "2026/10/01" && hex(words[6], 64)
               && hex(words[7], 64), "RELEASE")?;
    } else {
        ensure(words.len() == 5, "EXTRA_FIELDS")?;
    }
    Ok(Request { job, id, login: words[2], locale: words[3], role: words[4], release: &words[5..] })
}

fn cmd(binary: &str) -> Command {
    let mut child = Command::new(binary);
    child.env_clear().env("PATH", "/usr/bin").env("LC_ALL", "C").env("HOME", "/root")
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    child
}

fn ok(binary: &str, args: &[&str]) -> bool {
    cmd(binary).args(args).status().is_ok_and(|s| s.success())
}

fn output(binary: &str, args: &[&str]) -> Check<String> {
    let result = cmd(binary).args(args).stdout(Stdio::piped()).output().map_err(|_| "EXEC")?;
    ensure(result.status.success(), "COMMAND")?;
    Ok(String::from_utf8(result.stdout).map_err(|_| "UTF8")?.trim().to_owned())
}

fn wait(seconds: u64, mut predicate: impl FnMut() -> bool, error: &'static str) -> Check<()> {
    let start = Instant::now();
    loop {
        if predicate() { return Ok(()); }
        if start.elapsed().as_secs() >= seconds { return Err(error); }
        sleep(Duration::from_millis(350));
    }
}

fn read_line(input: &mut impl BufRead, limit: u64) -> Check<String> {
    let mut text = String::new();
    input.take(limit).read_line(&mut text).map_err(|_| "READ")?;
    ensure(text.ends_with('\n') && text.is_ascii(), "FRAME")?;
    text.pop();
    Ok(text)
}

fn send(port: &mut File, event: &str) -> Check<()> {
    writeln!(port, "{event}").map_err(|_| "CHANNEL")
}

// Only the first offline boot receives a password. It never forms part of
// an argument, environment variable, event, diagnostic or configuration file.
struct Secret([u8; 128]);
impl Drop for Secret {
    fn drop(&mut self) {
        self.0.fill(0);
        std::hint::black_box(&mut self.0);
    }
}

fn set_password(login: &str, stream: &mut impl Read) -> Check<()> {
    let mut size = [0; 1];
    stream.read_exact(&mut size).map_err(|_| "SECRET_LENGTH")?;
    let n = usize::from(size[0]);
    ensure((12..=128).contains(&n), "SECRET_LENGTH")?;
    let mut secret = Secret([0; 128]);
    stream.read_exact(&mut secret.0[..n]).map_err(|_| "SECRET_INPUT")?;
    let data = &secret.0[..n];
    ensure(std::str::from_utf8(data).is_ok_and(|s| !s.contains(':') && !s.chars().any(char::is_control)
           && s.trim() == s), "SECRET_FORMAT")?;
    let mut child = cmd("/usr/bin/chpasswd").stdin(Stdio::piped()).spawn().map_err(|_| "PASSWORD_TOOL")?;
    let mut pipe = child.stdin.take().ok_or("PASSWORD_PIPE")?;
    let written = write!(pipe, "{login}:").and_then(|_| pipe.write_all(data))
        .and_then(|_| pipe.write_all(b"\n")).is_ok();
    drop(pipe);
    ensure(child.wait().is_ok_and(|s| s.success()) && written, "PASSWORD")
}

fn write_private(name: &str, text: &str) -> Check<()> {
    let mut file = OpenOptions::new().create_new(true).mode(0o600).write(true)
        .open(name).map_err(|_| "CREATE_FILE")?;
    writeln!(file, "{text}").and_then(|_| file.sync_all()).map_err(|_| "SAVE_FILE")
}

// A fallback root has its own /etc/shadow. Never silently re-enable a previous
// password on rollback. Only a random revision is stored on the shared HOME.
// The comparison value never leaves the root-only /etc/nekoos directory.
const ACCOUNT_STATE: &str = "/etc/nekoos/account-state";
const HOME_REVISION: &str = "/home/.nekoos-account";
const AUTH_READY: &str = "/run/nekoos-account-ready";

fn authorization(login: &str) -> Check<String> {
    let shadow = fs::read_to_string("/etc/shadow").map_err(|_| "SHADOW")?;
    let field = shadow.lines().filter_map(|s| s.split_once(':'))
        .find(|(name, _)| *name == login).and_then(|(_, data)| data.split_once(':'))
        .map(|(password, _)| password).ok_or("SHADOW")?;
    ensure(!field.is_empty(), "SHADOW")?;
    let mut child = cmd("/usr/bin/sha256sum").stdin(Stdio::piped()).stdout(Stdio::piped())
        .spawn().map_err(|_| "SHADOW")?;
    let written = child.stdin.take().ok_or("SHADOW")?.write_all(field.as_bytes()).is_ok();
    let result = child.wait_with_output().map_err(|_| "SHADOW")?;
    ensure(result.status.success() && written, "SHADOW")?;
    let response = String::from_utf8(result.stdout).map_err(|_| "SHADOW")?;
    let proof = response.split_whitespace().next().ok_or("SHADOW")?;
    ensure(hex(proof, 64), "SHADOW")?;
    Ok(proof.to_owned())
}

fn revision() -> Check<String> {
    let id = fs::read_to_string("/proc/sys/kernel/random/uuid").map_err(|_| "TOKEN")?;
    let id = id.trim().replace('-', "");
    ensure(hex(&id, 32), "TOKEN")?;
    Ok(id)
}

fn private_record(path: &str) -> Check<String> {
    let meta = fs::symlink_metadata(path).map_err(|_| "REVISION_FILE")?;
    ensure(meta.is_file() && meta.nlink() == 1 && meta.uid() == 0 && meta.mode() & 0o077 == 0
           && meta.len() <= 160, "REVISION_FILE")?;
    Ok(fs::read_to_string(path).map_err(|_| "REVISION_FILE")?.trim_end().to_owned())
}

fn replace_private(path: &str, data: &str) -> Check<()> {
    let temp = format!("{path}.{}", revision()?);
    write_private(&temp, data)?;
    fs::rename(&temp, path).map_err(|_| "SAVE_FILE")?;
    File::open(Path::new(path).parent().ok_or("SAVE_FILE")?).and_then(|file| file.sync_all())
        .map_err(|_| "SAVE_FILE")
}

fn compare_revision<'a>(record: &'a str, shared: &str) -> Check<(&'a str, &'a str, bool)> {
    let parts: Vec<_> = record.split(' ').collect();
    ensure((2..=3).contains(&parts.len()) && hex(parts[0], 32) && hex(parts[1], 64)
           && (parts.len() == 2 || hex(parts[2], 32)) && hex(shared, 32), "REVISION_FILE")?;
    ensure(shared == parts[0] || parts.get(2).copied() == Some(shared), "CREDENTIAL_DRIFT")?;
    Ok((parts[0], parts[1], parts.len() == 3))
}

fn synchronize(login: &str, creating: bool) -> Check<()> {
    let proof = authorization(login)?;
    if creating {
        let id = revision()?;
        write_private(ACCOUNT_STATE, &format!("{id} {proof}"))?;
        return write_private(HOME_REVISION, &id);
    }
    let record = private_record(ACCOUNT_STATE)?;
    let shared = private_record(HOME_REVISION)?;
    let (active, previous_proof, interrupted) = compare_revision(&record, &shared)?;
    if interrupted {
        // Finish only our own pending write, never adopt an unrelated HOME.
        if shared != active { replace_private(HOME_REVISION, active)?; }
        replace_private(ACCOUNT_STATE, &format!("{active} {previous_proof}"))?;
    }
    if proof != previous_proof {
        let new = revision()?;
        replace_private(ACCOUNT_STATE, &format!("{new} {proof} {active}"))?;
        replace_private(HOME_REVISION, &new)?;
        replace_private(ACCOUNT_STATE, &format!("{new} {proof}"))?;
    }
    Ok(())
}

fn checkpoint() -> Check<()> {
    ensure(Path::new(AUTH_READY).is_file(), "NOT_READY")?;
    ensure(output("/usr/bin/findmnt", &["-rn","-o","SOURCE,FSTYPE","/home"])? == "/dev/vdb ext4", "HOME")?;
    let record = private_record(IDENTITY)?;
    let login = record.split_whitespace().next().ok_or("PERSON")?;
    ensure(login_name(login), "LOGIN_NAME")?;
    synchronize(login, false)
}

fn check_image() -> Check<()> {
    ensure(fs::read_to_string("/usr/share/nekoos/profile").as_deref().ok() == Some("personal\n"), "IMAGE")?;
    ensure(!ok("/usr/bin/getent", &["passwd","neko"]), "DEMO_USER")?;
    ensure(output("/usr/bin/passwd", &["-S","root"])?.split_whitespace().nth(1) == Some("L"), "ROOT")?;
    ensure(!Path::new("/etc/profile.d/neko-serial-ready.sh").exists(), "SERIAL_PROFILE")?;
    ensure(fs::read_link("/etc/systemd/system/serial-getty@ttyS0.service").ok().as_deref()
           == Some(Path::new("/dev/null")), "SERIAL")?;
    ensure(output("/usr/bin/findmnt", &["-rn","-o","SOURCE,FSTYPE","/home"])? == "/dev/vdb ext4", "HOME")?;
    let metadata = fs::symlink_metadata("/home").map_err(|_| "HOME")?;
    ensure(metadata.is_dir() && metadata.uid() == 0 && metadata.mode() & 0o022 == 0, "HOME_PERMISSIONS")
}

impl Request<'_> {
    fn identity(&self) -> String {
        format!("{} {} {}", self.login, self.locale, self.role)
    }

    fn create(&self, input: &mut impl Read) -> Check<()> {
        ensure(!Path::new(IDENTITY).exists() && !Path::new(GENERATION).exists(), "ALREADY_CONFIGURED")?;
        ensure(!ok("/usr/bin/getent", &["passwd","1000"]) && !ok("/usr/bin/getent", &["passwd",self.login])
               && !ok("/usr/bin/getent", &["group", self.login])
               && !Path::new("/home").join(self.login).try_exists().map_err(|_| "NAME_TAKEN")?, "NAME_TAKEN")?;
        ensure(fs::read_dir("/sys/class/net").map_err(|_| "ADAPTERS")?
            .all(|p| p.is_ok_and(|entry| entry.file_name() == "lo")), "PROVISION_OFFLINE")?;
        let mut args = vec!["-m", "-u", "1000", "-U", "-s", "/bin/bash"];
        if self.role == "admin" { args.extend(["-G","wheel"]); }
        args.push(self.login);
        ensure(ok("/usr/bin/useradd", &args), "USERADD")?;
        set_password(self.login, input)?;
        let home = Path::new("/home").join(self.login);
        fs::set_permissions(&home, fs::Permissions::from_mode(0o700)).map_err(|_| "PERMISSIONS")?;
        fs::write("/etc/locale.conf", format!("LANG={}\n", self.locale)).map_err(|_| "SET_LOCALE")?;
        fs::set_permissions("/etc/locale.conf", fs::Permissions::from_mode(0o644)).map_err(|_| "LOCALE_MODE")?;
        write_private(IDENTITY, &self.identity())?;
        write_private(GENERATION, self.id)
    }

    fn validate(&self) -> Check<()> {
        let identity = fs::read_to_string(IDENTITY).map_err(|_| "PERSON")?;
        ensure(identity.trim_end() == self.identity(), "PERSON")?;
        if self.job != Job::Stage {
            ensure(fs::read_to_string(GENERATION).map_err(|_| "ROOT_ID")?.trim_end() == self.id, "ROOT_ID")?;
        }
        let account = output("/usr/bin/getent", &["passwd",self.login])?;
        let fields: Vec<_> = account.split(':').collect();
        ensure(fields.len() == 7 && fields[2] == "1000" && fields[5] == format!("/home/{}", self.login)
               && fields[6] == "/bin/bash", "ACCOUNT")?;
        let home = fs::symlink_metadata(fields[5]).map_err(|_| "USER_HOME")?;
        ensure(home.is_dir() && home.uid() == 1000 && home.mode() & 0o077 == 0, "USER_HOME")?;
        let groups = output("/usr/bin/id", &["-Gn", self.login])?;
        ensure(!groups.split_whitespace().any(|g| g == "autologin") &&
            groups.split_whitespace().any(|g| g == "wheel") == (self.role == "admin"), "GROUPS")?;
        ensure(ok("/usr/bin/sudo", &["-n","-U",self.login,"-l","/usr/bin/true"]) == (self.role == "admin"),
               "SUDO")?;
        ensure(output("/usr/bin/passwd", &["-S", self.login])?.split_whitespace().nth(1) == Some("P"), "LOCKED")?;
        ensure(fs::read_to_string("/etc/locale.conf").map_err(|_| "LANG")?.trim_end()
            == format!("LANG={}", self.locale), "LANG")
    }
}


fn greeter_query(binary: &str, args: &[&str]) -> Option<String> {
    let result = cmd(binary)
        .env("DISPLAY",":0").env("XAUTHORITY","/run/lightdm/root/:0")
        .args(args).stdout(Stdio::piped()).output().ok()?;
    if !result.status.success() { return None; }
    String::from_utf8(result.stdout).ok()
}

fn greeter_ancestor(visible: &str, ancestors: &str) -> Option<u32> {
    // GTK sends focus to a 1x1 input window without WM_CLASS. A visible
    // greeter in a different branch of the X11 tree is not sufficient.
    ancestors.lines().filter_map(|s| s.parse::<u32>().ok())
        .find(|&id| id > 1 && visible.lines().any(|s| s.parse::<u32>() == Ok(id)))
}

fn focused_window(greeter: u32, geometry: &str) -> Option<u32> {
    let field = |key| geometry.lines().find_map(|s| s.strip_prefix(key)?.parse::<u32>().ok());
    let id = field("WINDOW=")?;
    if id != greeter || field("X=")? != 0 || field("Y=")? != 0
        || field("WIDTH=")? < 300 || field("HEIGHT=")? < 120 { return None; }
    Some(id)
}

fn focused_greeter() -> Option<u32> {
    if !ok("/usr/bin/systemctl", &["is-active", "--quiet", "lightdm.service"])
        || ok("/usr/bin/pgrep", &["-u", "1000", "-x", "xfce4-session"]) { return None; }
    let tool = "/usr/bin/xdotool";
    let visible = greeter_query(tool, &["search", "--onlyvisible", "--class", "^lightdm-gtk-greeter$"])?;
    let chain = greeter_query("/usr/local/lib/nekoos/greeter-focus", &[])?;
    let id = greeter_ancestor(&visible, &chain)?;
    let geometry = greeter_query(tool, &["getwindowgeometry", "--shell", &id.to_string()])?;
    focused_window(id, &geometry)
}

fn await_greeter() -> Check<()> {
    // The full-screen background is mapped before the login form can take
    // input. Wait for a stable, focused greeter window, not just its class.
    let mut previous: Option<(u32, Instant)> = None;
    wait(150, || {
        let Some(id) = focused_greeter() else {
            previous = None;
            return false;
        };
        if let Some((old, start)) = previous {
            if old == id { return start.elapsed() >= Duration::from_millis(700); }
        }
        previous = Some((id, Instant::now()));
        false
    }, "GREETER")
}

fn session_locale(environment: &[u8], locale: &str) -> bool {
    // LightDM may save the spelling from 'locale -a' after the first login.
    let expected = format!("LANG={locale}");
    let canonical = expected.replace(".UTF-8", ".utf8");
    environment.split(|c| *c == 0).find(|s| s.starts_with(b"LANG="))
        .is_some_and(|s| s == expected.as_bytes() || s == canonical.as_bytes())
}

fn xfce(locale: &str) -> Check<()> {
    let pid = output("/usr/bin/pgrep", &["-u","1000","-x","xfce4-session"]).map_err(|_| "NO_XFCE")?;
    ensure(pid.parse::<u32>().is_ok(), "NO_XFCE")?;
    let env = fs::read(format!("/proc/{pid}/environ")).map_err(|_| "SESSION_ENV")?;
    ensure(session_locale(&env, locale), "SESSION_LOCALE")?;
    ensure(ok("/usr/bin/pgrep", &["-u","1000","-x","xfce4-panel"]), "NO_PANEL")?;
    // LOGIN is only used in disposable QA accounts. A process can exist long
    // before Xfce maps the panel and opens the initial Thunar window.
    let mut list = cmd("/usr/bin/wmctrl");
    list.uid(1000).gid(1000);
    for pair in env.split(|c| *c == 0) {
        let Some((key, value)) = std::str::from_utf8(pair).ok().and_then(|s| s.split_once('=')) else { continue; };
        if matches!(key, "DISPLAY" | "HOME" | "XAUTHORITY") { list.env(key, value); }
    }
    let result = list.arg("-lx").stdout(Stdio::piped()).output().map_err(|_| "NO_DISPLAY")?;
    let windows = String::from_utf8_lossy(&result.stdout).to_ascii_lowercase();
    ensure(result.status.success(), "NO_DISPLAY")?;
    ensure(windows.contains(".xfce4-panel "), "NO_PANEL")?;
    ensure(windows.contains(".thunar "), "NO_THUNAR")
}

fn inventory() -> Check<String> {
    let mut list = cmd("/usr/bin/pacman").arg("-Q").stdout(Stdio::piped()).spawn().map_err(|_| "INVENTORY")?;
    let hash = cmd("/usr/bin/sha256sum").stdin(list.stdout.take().ok_or("PIPE")?)
        .stdout(Stdio::piped()).output().map_err(|_| "DIGEST")?;
    ensure(hash.status.success() && list.wait().is_ok_and(|s| s.success()), "INVENTORY")?;
    let line = String::from_utf8(hash.stdout).map_err(|_| "DIGEST")?;
    let value = line.split_whitespace().next().ok_or("DIGEST")?;
    ensure(hex(value, 64), "DIGEST")?;
    Ok(value.to_string())
}

fn valid_boot_order(success: bool, log: &[u8]) -> bool {
    // systemd-analyze may exit 0 after dropping a job, even the login service.
    success && !String::from_utf8_lossy(log).to_ascii_lowercase().contains("ordering cycle")
}

fn check_boot_order() -> Check<()> {
    let result = cmd("/usr/bin/systemd-analyze").env("SYSTEMD_COLORS", "0")
        .args(["--generators=no", "--man=no", "verify", "graphical.target"])
        .stdout(Stdio::piped()).stderr(Stdio::piped()).output().map_err(|_| "BOOT_ORDER")?;
    ensure(valid_boot_order(result.status.success(), &result.stderr)
           && valid_boot_order(true, &result.stdout), "BOOT_ORDER")
}

fn stage(plan: &Request<'_>, port: &mut File) -> Check<()> {
    wait(90, || output("/usr/bin/ip", &["-4","route","show","default"])
         .is_ok_and(|s| s.starts_with("default via ")), "NETWORK")?;
    let token = revision()?;
    write_private("/run/neko-update-staging", &token)?;
    send(port, "STAGING")?;
    let result = cmd("/usr/local/bin/neko-update").args(["prepare",&token])
        .args(plan.release).status().map_err(|_| "TRANSACTION")?;
    ensure(result.success(), "TRANSACTION")?;
    check_boot_order()?;
    fs::write(GENERATION, format!("{}\n", plan.id)).map_err(|_| "ROOT_ID")?;
    send(port, &format!("STAGED {} {}", plan.id, inventory()?))
}

fn configure(port: &mut File) -> Check<()> {
    check_image()?;
    ensure(ok("/usr/bin/systemctl", &["is-active", "--quiet", "neko-account.path"]), "ACCOUNT_WATCH")?;
    send(port, "NEKO_SEAT_1")?;
    let line = read_line(&mut BufReader::new(&mut *port), 400)?;
    let fields = line.split(' ').collect::<Vec<_>>();
    let plan = request(&fields)?;
    if plan.job == Job::Create {
        send(port, "SECRET")?;
        plan.create(port)?;
    }
    plan.validate()?;
    synchronize(plan.login, plan.job == Job::Create)?;
    write_private(AUTH_READY, "ready")?;
    // Allow LightDM to start. The host still needs an actual mapped greeter.
    ensure(Command::new("/usr/bin/systemd-notify").arg("--ready").status()
           .is_ok_and(|s| s.success()), "NOTIFY")?;
    send(port, "ACCOUNTS_OK")?;
    await_greeter()?;
    if plan.job == Job::Stage { return stage(&plan, port); }
    let kernel = output("/usr/bin/uname", &["-r"])?;
    send(port, &format!("GREETER {} {kernel} {} {}", plan.id, inventory()?, plan.identity()))?;
    if plan.job == Job::CheckLogin {
        let start = Instant::now();
        while let Err(code) = xfce(plan.locale) {
            ensure(start.elapsed().as_secs() < 150, code)?;
            sleep(Duration::from_millis(350));
        }
        send(port, "XFCE")?;
    }
    Ok(())
}

fn session() -> Check<()> {
    wait(45, || Path::new(PORT).exists(), "DEVICE")?;
    let mut port = OpenOptions::new().read(true).write(true).open(PORT).map_err(|_| "DEVICE")?;
    if let Err(code) = configure(&mut port) {
        let _ = send(&mut port, &format!("ERROR {code}"));
        return Err(code);
    }
    Ok(())
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let result = if args.is_empty() { session() }
        else if args == ["--checkpoint"] { checkpoint() }
        else if args == ["--check-boot-order"] { check_boot_order() }
        else { Err("JOB") };
    if let Err(code) = result {
        eprintln!("NEKO_SEAT_FAILED {code}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const ID: &str = "gen-77b0b2762a124a998f13f6c587f6be15";

    #[test]
    fn a_dropped_job_is_a_failure_even_when_verify_reports_success() {
        assert!(valid_boot_order(true, b""));
        assert!(!valid_boot_order(false, b""));
        assert!(!valid_boot_order(true, b"basic.target: Found ordering cycle: paths.target/start"));
        assert!(!valid_boot_order(true, b"Job neko-seat.service/start deleted to break ordering cycle"));
    }

    #[test]
    fn accept_utf8_spelling_from_lightdm_but_never_another_locale() {
        assert!(session_locale(b"LANG=ru_RU.utf8\0HOME=/home/user", "ru_RU.UTF-8"));
        assert!(session_locale(b"DISPLAY=:0\0LANG=en_US.UTF-8\0", "en_US.UTF-8"));
        assert!(!session_locale(b"LANG=ru_RU.utf8\0", "en_US.UTF-8"));
        assert!(!session_locale(b"LANGUAGE=ru_RU.utf8\0", "ru_RU.UTF-8"));
        assert!(!session_locale(b"LANG=ru_RU\0", "ru_RU.UTF-8"));
    }

    #[test]
    fn focus_belongs_to_a_visible_login_window() {
        let geometry = "WINDOW=27\nX=0\nY=0\nWIDTH=1280\nHEIGHT=800\nSCREEN=0\n";
        assert_eq!(greeter_ancestor("10\n27\n", "28\n27\n"), Some(27));
        assert_eq!(greeter_ancestor("27\n", "27\n"), Some(27));
        assert_eq!(greeter_ancestor("270\n", "28\n27\n"), None);
        assert_eq!(greeter_ancestor("27\n", "1\n"), None);
        assert_eq!(greeter_ancestor("27\n", ""), None);
        assert_eq!(focused_window(27, geometry), Some(27));
        assert_eq!(focused_window(270, geometry), None);
        assert_eq!(focused_window(27, &geometry.replace("HEIGHT=800", "HEIGHT=1")), None);
        assert_eq!(focused_window(27, &geometry.replace("X=0", "X=-1")), None);
        assert_eq!(focused_window(27, &geometry.replace("HEIGHT=800", "")), None);
    }

    #[test]
    fn a_changed_password_invalidates_only_stale_generations() {
        let old = "1".repeat(32);
        let new = "2".repeat(32);
        let proof = "3".repeat(64);
        let stable = format!("{old} {proof}");
        let transition = format!("{new} {proof} {old}");
        assert!(compare_revision(&stable, &old).is_ok());
        assert_eq!(compare_revision(&stable, &new), Err("CREDENTIAL_DRIFT"));
        for id in [&old, &new] {
            assert_eq!(compare_revision(&transition, id), Ok((new.as_str(), proof.as_str(), true)));
        }
        assert_eq!(compare_revision(&transition, &"4".repeat(32)), Err("CREDENTIAL_DRIFT"));
        assert_eq!(compare_revision(&stable, ""), Err("REVISION_FILE"));
        assert_eq!(compare_revision("invalid", &old), Err("REVISION_FILE"));
    }

    #[test]
    fn only_dedicated_non_system_names() {
        for name in ["", "root", "lightdm", "neko", "nobody", ".", "1a", "foo:bar", "a/b", "-system",
                     "test\nsudo", "Alice", "a1234567891234567891234567891234"] {
            assert!(!login_name(name), "bad login");
        }
        assert!(login_name("andrei-test_1"));
    }

    #[test]
    fn actions_have_exact_fields() {
        let mut a = ["CREATE",ID,"andrei","ru_RU.UTF-8","admin"];
        assert!(request(&a).is_ok());
        a[4] = "root";
        assert!(request(&a).is_err());
        assert!(request(&["BOOT",ID,"andrei","en_US.UTF-8","standard","extra"]).is_err());
        assert!(request(&["EXEC",ID,"andrei","ru_RU.UTF-8","standard"]).is_err());
        assert!(request(&["BOOT",ID,"andrei","LANG=ru","admin"]).is_err());
        assert!(request(&["STAGE",ID,"andrei","ru_RU.UTF-8","admin"]).is_err());
        let hash = "1".repeat(64);
        let mut m = ["STAGE",ID,"andrei","ru_RU.UTF-8","standard","2026/10/01",&hash,&hash];
        assert!(request(&m).is_ok());
        m[5] = "../arch";
        assert!(request(&m).is_err());
    }

    #[test]
    fn input_is_bounded_and_never_part_of_an_error() {
        assert_eq!(read_line(&mut &b"ABCDE\n"[..], 4), Err("FRAME"));
        assert_eq!(read_line(&mut &b"X\n"[..], 2), Ok("X".into()));
        assert_eq!(set_password("invalid", &mut &b"\x07"[..]), Err("SECRET_LENGTH"));
        assert_eq!(set_password("invalid", &mut &b"\x0cabc\nabc\nabc\n"[..]), Err("SECRET_FORMAT"));
    }
}
