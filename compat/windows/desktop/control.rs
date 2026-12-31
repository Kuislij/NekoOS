//! Fixed, offline pacman transaction for the disposable Xfce preview.
//! No caller-supplied paths, URLs, packages, accounts or environment settings.
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::Path;
use std::process::{Command, ExitCode, Stdio};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const AUTHORITY: &str = "/usr/local/share/nekoos/windows-preview/authority.gpg";
const RELEASE: &str = "/usr/local/share/nekoos/windows-preview/release.tsv";
const MEDIA: &str = "/var/cache/nekoos/windows-preview";
const SERVICE: &str = "/usr/local/lib/nekoos/apps/windows-control";
const LOCK: &str = "/run/nekoos-apps.lock";
const OWNED: &str = "/var/lib/nekoos-windows-preview.receipt";
const MARKER: &str = "/usr/local/share/nekoos/windows/local-enabled";
const BASE: &str = "f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4";
const KEY: &str = env!("NEKO_PREVIEW_KEY");
const RELEASE_SHA: &str = env!("NEKO_PREVIEW_RELEASE");
const SIGNER: &str = env!("NEKO_PREVIEW_SIGNER");
const VERSION: &str = match option_env!("NEKO_PREVIEW_VERSION") {
    Some(value) => value,
    None => "0.1.0-2",
};
// Only the controller provisioned on a candidate copy has a predecessor.
const PREVIOUS: &str = match option_env!("NEKO_PREVIEW_PREVIOUS") {
    Some(value) => value,
    None => "",
};
const MIB: u64 = 1024 * 1024;
const EXPECTED: [(&str, &str); 8] = [
    ("neko-windows", VERSION),
    ("ntsync-autoload", "1-1"),
    ("wine", "11.18-1"),
    ("xcb-util-image", "0.4.1-3"),
    ("xcb-util-keysyms", "0.4.1-5"),
    ("xcb-util-renderutil", "0.3.10-2"),
    ("xcb-util-wm", "0.4.2-2"),
    ("xorg-server-xephyr", "21.1.24-1"),
];
const WRONG: &str = "Состав системы изменился. Проверьте копию NekoOS.";
const INVALID: &str = "Проверьте подписанный комплект приложений Windows.";
const BUSY: &str = "Идёт другая операция с пакетами.";
const RUNNING: &str = "Закройте приложения Windows во всех сеансах.";
const STALE: &str = "План изменился. Обновите сведения и повторите выбор.";
const SPACE: &str = "Недостаточно места для пакетов и рабочего запаса.";
const PREVIEW: &str = "Доступно только в отдельной проверочной копии NekoOS.";

unsafe extern "C" {
    fn getuid() -> u32;
    fn geteuid() -> u32;
}

fn require(condition: bool, message: &'static str) -> Result<()> {
    if !condition {
        return Err(message.into());
    }
    Ok(())
}

fn command(program: &str) -> Command {
    let mut command = Command::new(format!("/usr/bin/{program}"));
    command
        .env_clear()
        .env("PATH", "/usr/bin")
        .env("LC_ALL", "C")
        .env("HOME", "/")
        .current_dir("/")
        .stdin(Stdio::null());
    command
}

fn read(program: &str, args: &[&str]) -> Result<String> {
    let out = command(program).args(args).output()?;
    require(out.status.success(), INVALID)?;
    Ok(String::from_utf8(out.stdout)?)
}

fn digest(bytes: &[u8]) -> Result<String> {
    let mut child = command("sha256sum")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let wrote = child.stdin.take().ok_or(INVALID)?.write_all(bytes);
    let output = child.wait_with_output()?;
    wrote?;
    require(output.status.success(), INVALID)?;
    let checksum = String::from_utf8(output.stdout)?;
    Ok(checksum
        .split_whitespace()
        .next()
        .ok_or(INVALID)?
        .to_owned())
}

fn directory(path: &Path) -> Result<()> {
    for parent in path.ancestors() {
        let stat = parent.symlink_metadata()?;
        require(
            stat.is_dir() && stat.uid() == 0 && stat.mode() & 0o022 == 0,
            INVALID,
        )?;
    }
    Ok(())
}

fn trusted(path: &str, limit: u64) -> Result<u64> {
    let p = Path::new(path);
    directory(p.parent().ok_or(INVALID)?)?;
    let stat = p.symlink_metadata()?;
    require(
        stat.is_file()
            && stat.nlink() == 1
            && stat.uid() == 0
            && stat.mode() & 0o022 == 0
            && (1..=limit).contains(&stat.len()),
        INVALID,
    )?;
    Ok(stat.len())
}

fn checked(path: &str, limit: u64, hash: &str) -> Result<u64> {
    let len = trusted(path, limit)?;
    let result = read("sha256sum", &["--", path])?;
    require(result.split_whitespace().next() == Some(hash), INVALID)?;
    Ok(len)
}

fn verify(path: &str) -> Result<()> {
    let sig = format!("{path}.sig");
    trusted(&sig, 65536)?;
    let out = read(
        "gpgv",
        &["--status-fd=1", "--keyring", AUTHORITY, &sig, path],
    )?;
    let mut valid = 0;
    for line in out.lines() {
        let fields = line.strip_prefix("[GNUPG:] ").ok_or(INVALID)?;
        let mut words = fields.split_whitespace();
        match words.next() {
            Some("VALIDSIG") => {
                valid += 1;
                require(words.next() == Some(SIGNER), INVALID)?;
            }
            Some(
                "EXPKEYSIG" | "EXPSIG" | "REVKEYSIG" | "BADSIG" | "ERRSIG" | "KEYREVOKED"
                | "KEYEXPIRED",
            ) => return Err(INVALID.into()),
            _ => {}
        }
    }
    require(valid == 1, INVALID)
}

struct Package {
    path: String,
    bytes: u64,
    installed: u64,
    hash: String,
    signature: String,
}

fn sha(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn parse(data: &str) -> Result<Vec<Package>> {
    require(
        matches!(
            VERSION,
            "0.1.0-1" | "0.1.0-2" | "0.1.0-3" | "0.1.0-4" | "0.1.0-5" | "0.1.0-6"
        ),
        INVALID,
    )?;
    let mut packages = Vec::new();
    require(
        data.ends_with('\n') && data.lines().count() == EXPECTED.len(),
        INVALID,
    )?;
    for (row, (name, version)) in data.lines().zip(EXPECTED) {
        let fields: Vec<&str> = row.split('\t').collect();
        let arch = if name == "ntsync-autoload" {
            "any"
        } else {
            "x86_64"
        };
        let file = format!("{name}-{version}-{arch}.pkg.tar.zst");
        require(
            fields.len() == 7
                && fields[0] == name
                && fields[1] == version
                && fields[2] == file
                && sha(fields[5])
                && sha(fields[6]),
            INVALID,
        )?;
        let bytes = fields[3].parse()?;
        let installed = fields[4].parse()?;
        require(
            (1..=128 * MIB).contains(&bytes) && (1..=2048 * MIB).contains(&installed),
            INVALID,
        )?;
        packages.push(Package {
            path: format!("{MEDIA}/{file}"),
            bytes,
            installed,
            hash: fields[5].into(),
            signature: fields[6].into(),
        });
    }
    Ok(packages)
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum State {
    Empty,
    Ready,
    Previous,
}

impl State {
    fn label(self) -> &'static str {
        match self {
            Self::Empty => "disabled",
            Self::Ready => "enabled",
            Self::Previous => "upgrade",
        }
    }

    fn action(self) -> &'static str {
        match self {
            Self::Empty => "enable",
            Self::Ready => "disable",
            Self::Previous => "upgrade",
        }
    }

    fn receipt(self, receipt: Option<&str>, previous: &str) -> Result<()> {
        let expected = match self {
            Self::Empty if receipt.is_none() => return Ok(()),
            Self::Empty | Self::Ready => RELEASE_SHA,
            Self::Previous => {
                require(sha(previous) && previous != RELEASE_SHA, WRONG)?;
                previous
            }
        };
        require(receipt == Some(&format!("{expected}\n")), WRONG)
    }
}

fn classify(listing: &str, expected_base: &str) -> Result<State> {
    let mut base = String::new();
    let mut seen = [false; EXPECTED.len()];
    let mut previous = false;
    for line in listing.split_inclusive('\n') {
        let (name, version) = line
            .strip_suffix('\n')
            .and_then(|row| row.split_once(' '))
            .ok_or(WRONG)?;
        if let Some(i) = EXPECTED.iter().position(|(id, _)| name == *id) {
            require(!seen[i], WRONG)?;
            if version != EXPECTED[i].1 {
                require(
                    i == 0
                        && match (version, VERSION) {
                            ("0.1.0-1", "0.1.0-2") => true,
                            ("0.1.0-5", "0.1.0-6") => sha(PREVIOUS) && PREVIOUS != RELEASE_SHA,
                            _ => false,
                        },
                    WRONG,
                )?;
                previous = true;
            }
            seen[i] = true;
        } else {
            base.push_str(line);
        }
    }
    require(
        seen.iter().all(|&value| value == seen[0]) && digest(base.as_bytes())? == expected_base,
        WRONG,
    )?;
    Ok(if previous {
        State::Previous
    } else if seen[0] {
        State::Ready
    } else {
        State::Empty
    })
}

fn exists(name: &str) -> Result<bool> {
    match fs::symlink_metadata(name) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(err) => Err(err.into()),
        Ok(_) => Ok(true),
    }
}

fn environment() -> Result<()> {
    require(env::current_exe()? == Path::new(SERVICE), PREVIEW)?;
    trusted(SERVICE, 8 * MIB)?;
    let os = fs::read_to_string("/etc/os-release")?;
    require(
        os.lines().any(|s| s == "ID=nekoos")
            && os.lines().any(|s| s == "BUILD_ID=arch-desktop-dev")
            && matches!(
                read("systemd-detect-virt", &["--vm"])?.trim(),
                "kvm" | "qemu"
            )
            && read("findmnt", &["-n", "-o", "SOURCE,FSTYPE", "/"])?
                .split_whitespace()
                .eq(["/dev/vda3", "ext4"])
            && read("findmnt", &["-n", "-o", "TARGET", "--target", "/home"])?.trim() == "/"
            && !exists("/run/archiso")?,
        PREVIEW,
    )
}

fn state() -> Result<State> {
    require(!exists("/var/lib/pacman/db.lck")?, BUSY)?;
    let installed = classify(&read("pacman", &["-Q"])?, BASE)?;
    let receipt = if exists(OWNED)? {
        trusted(OWNED, 128)?;
        Some(fs::read_to_string(OWNED)?)
    } else {
        None
    };
    installed.receipt(receipt.as_deref(), PREVIOUS)?;
    if installed != State::Empty {
        trusted(MARKER, 64)?;
        require(fs::read(MARKER)? == b"NekoOS Windows desktop 1\n", WRONG)?;
    } else {
        require(!exists(MARKER)?, WRONG)?;
    }
    Ok(installed)
}

fn available() -> Result<u64> {
    let stats = read("stat", &["-f", "-c", "%S %a", "/"])?;
    let mut fields = stats.split_whitespace();
    let block: u64 = fields.next().ok_or(SPACE)?.parse()?;
    let count: u64 = fields.next().ok_or(SPACE)?.parse()?;
    Ok(block.checked_mul(count).ok_or(SPACE)?)
}

struct Plan {
    packages: Vec<Package>,
    installed: State,
    bytes: u64,
    footprint: u64,
    needed: u64,
    token: String,
}

impl Plan {
    fn current() -> Result<Self> {
        let installed = state()?;
        checked(RELEASE, 16384, RELEASE_SHA)?;
        let packages = parse(&fs::read_to_string(RELEASE)?)?;
        // Never block removal of our own packages on missing/expired installation media.
        if installed != State::Ready {
            checked(AUTHORITY, 65536, KEY)?;
            verify(RELEASE)?;
        }
        let footprint = packages.iter().map(|p| p.installed).sum::<u64>();
        let total = packages.iter().map(|p| p.bytes).sum::<u64>();
        let (bytes, needed) = match installed {
            State::Empty => (total, footprint + 1536 * MIB),
            State::Ready => (total, 32 * MIB),
            State::Previous => (packages[0].bytes, packages[0].installed + 1536 * MIB),
        };
        let action = installed.action();
        let token = digest(
            format!("neko-windows/2 {BASE} {PREVIOUS} {RELEASE_SHA} {action} {needed}\n")
                .as_bytes(),
        )?;
        Ok(Self {
            packages,
            installed,
            bytes,
            footprint,
            needed,
            token,
        })
    }

    fn print(&self) -> Result<()> {
        println!("state={}\nversion={VERSION}", self.installed.label());
        if self.installed == State::Previous && VERSION == "0.1.0-6" {
            println!("source=0.1.0-5");
        }
        println!(
            "bytes={}\ninstalled={}\nneeded={}\navailable={}",
            self.bytes,
            self.footprint,
            self.needed,
            available()?
        );
        println!("release={RELEASE_SHA}\nticket={}", self.token);
        Ok(())
    }

    fn validate(&self, verb: &str, ticket: &str, free: u64) -> Result<()> {
        require(
            verb == self.installed.action() && ticket == self.token,
            STALE,
        )?;
        require(free >= self.needed, SPACE)
    }

    fn payloads(&self) -> Result<()> {
        for p in &self.packages {
            require(checked(&p.path, p.bytes, &p.hash)? == p.bytes, INVALID)?;
            checked(&format!("{}.sig", p.path), 65536, &p.signature)?;
        }
        verify(&self.packages[0].path)
    }
}

// The regular system keyring is never written to. Only keys shipped in the
// approved Arch image and this component's one key enter this transaction.
struct Work(String);

impl Work {
    fn new() -> Result<Self> {
        directory(Path::new("/run"))?;
        let path = format!("/run/neko-win-{}", std::process::id());
        fs::DirBuilder::new().mode(0o700).create(&path)?;
        Ok(Self(path))
    }

    fn ring(&self) -> String {
        format!("{}/keys", self.0)
    }

    fn keyring(&self) -> Result<()> {
        let home = self.ring();
        fs::DirBuilder::new().mode(0o700).create(&home)?;
        for args in [
            &["--init"][..],
            &["--populate", "archlinux"],
            &["--add", AUTHORITY],
            &["--lsign-key", SIGNER],
        ] {
            let status = command("pacman-key")
                .args(["--gpgdir", &home])
                .args(args)
                .stdout(Stdio::null())
                .status()?;
            require(
                status.success(),
                "Не удалось подготовить отдельное хранилище ключей.",
            )?;
        }
        Ok(())
    }

    fn change(&self, plan: &Plan) -> Result<()> {
        let config = format!("{}/pacman.conf", self.0);
        fs::write(
            &config,
            "[options]\nArchitecture = auto\nCheckSpace\nSigLevel = Required TrustedOnly\nLocalFileSigLevel = Required TrustedOnly\n",
        )?;
        let mut pacman = command("pacman");
        pacman
            .args(["--config", &config, "--noconfirm"])
            .stdout(Stdio::null());
        if plan.installed == State::Ready {
            pacman
                .args(["-R", "--"])
                .args(EXPECTED.iter().map(|(name, _)| name));
        } else {
            plan.payloads()?;
            self.keyring()?;
            require(state()? == plan.installed, STALE)?;
            require(available()? >= plan.needed, SPACE)?;
            if plan.installed == State::Empty && !exists(OWNED)? {
                // A failed transaction on a still clean base may be retried
                // only with the same, separately provisioned release.
                directory(Path::new("/var/lib"))?;
                let mut receipt = File::create_new(OWNED)?;
                writeln!(receipt, "{RELEASE_SHA}")?;
                receipt.sync_all()?;
                receipt.set_permissions(std::os::unix::fs::PermissionsExt::from_mode(0o644))?;
            }
            pacman.args(["--gpgdir", &self.ring(), "-U", "--"]);
            if plan.installed == State::Previous {
                // The seven Arch dependencies stay at their exact versions.
                // Only replace the expected, intact component on this copy.
                let check = command("pacman")
                    .args(["-Qkk", EXPECTED[0].0])
                    .stdout(Stdio::null())
                    .status()?;
                require(check.success(), WRONG)?;
                pacman.arg(&plan.packages[0].path);
            } else {
                pacman.args(plan.packages.iter().map(|p| &p.path));
            }
        }
        let status = pacman.status()?;
        require(
            status.success(),
            "Pacman отклонил изменение. Проверьте подписи и журнал установки.",
        )?;
        if plan.installed == State::Ready {
            require(state()? == State::Empty, WRONG)?;
            fs::remove_file(OWNED)?;
        } else {
            let status = command("pacman")
                .arg("-Qk")
                .args(EXPECTED.iter().map(|(name, _)| name))
                .stdout(Stdio::null())
                .status()?;
            require(status.success(), WRONG)?;
            if plan.installed == State::Previous {
                // The caller can discard this copy even across a power loss.
                // Never accept a partially updated copy as the previous root.
                require(
                    classify(&read("pacman", &["-Q"])?, BASE)? == State::Ready,
                    WRONG,
                )?;
                plan.installed
                    .receipt(Some(&fs::read_to_string(OWNED)?), PREVIOUS)?;
                directory(Path::new("/var/lib"))?;
                let next = format!("{OWNED}.next");
                let mut receipt = File::create_new(&next)?;
                receipt.set_permissions(std::os::unix::fs::PermissionsExt::from_mode(0o644))?;
                writeln!(receipt, "{RELEASE_SHA}")?;
                receipt.sync_all()?;
                fs::rename(&next, OWNED)?;
                File::open("/var/lib")?.sync_all()?;
            }
            require(state()? == State::Ready, WRONG)?;
        }
        Ok(())
    }
}

impl Drop for Work {
    fn drop(&mut self) {
        let home = self.ring();
        if Path::new(&home).is_dir() {
            let _ = command("gpgconf")
                .args(["--homedir", &home, "--kill", "all"])
                .status();
        }
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn apply(verb: &str, ticket: &str) -> Result<()> {
    // Match the flock held by the other transactions in this centre.
    directory(Path::new("/run"))?;
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .truncate(false)
        .create(true)
        .mode(0o600)
        .custom_flags(0x20000 | 0x800)
        .open(LOCK)?;
    require(
        lock.metadata()?.is_file() && lock.metadata()?.uid() == 0,
        BUSY,
    )?;
    lock.try_lock().map_err(|_| BUSY)?;
    let plan = Plan::current()?;
    plan.validate(verb, ticket, available()?)?;
    let _session = if plan.installed != State::Empty {
        let marker = File::open(MARKER)?;
        marker.try_lock().map_err(|_| RUNNING)?;
        Some(marker)
    } else {
        None
    };
    Work::new()?.change(&plan)
}

fn run() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    // SAFETY: Linux uid accessors are pure observations.
    let (uid, effective) = unsafe { (getuid(), geteuid()) };
    require(uid == effective, PREVIEW)?;
    environment()?;
    if args == ["status"] {
        return Plan::current()?.print();
    }
    let [verb, ticket] = &args[..] else {
        return Err(STALE.into());
    };
    require(uid == 0 && sha(ticket), STALE)?;
    apply(verb, ticket)
}

fn main() -> ExitCode {
    if let Err(problem) = run() {
        eprintln!("windows-control: {problem}");
        ExitCode::FAILURE
    } else {
        ExitCode::SUCCESS
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn catalog() -> String {
        EXPECTED
            .iter()
            .map(|(name, version)| {
                let arch = if *name == "ntsync-autoload" {
                    "any"
                } else {
                    "x86_64"
                };
                format!(
                    "{name}\t{version}\t{name}-{version}-{arch}.pkg.tar.zst\t1\t2\t{}\t{}\n",
                    "a".repeat(64),
                    "b".repeat(64)
                )
            })
            .collect()
    }

    #[test]
    fn exact_filenames_and_members_only() {
        let valid = catalog();
        let data = parse(&valid).unwrap();
        assert_eq!(data.len(), 8);
        assert!(
            data.iter()
                .all(|p| p.path.starts_with(&format!("{MEDIA}/")))
        );
        for other in [
            valid.replacen("11.18", "11.17", 1),
            valid.replace("wine-11", "../wine-11"),
            valid.replace("ntsync-autoload", "wine"),
            valid.replace("-any.pkg", "-x86_64.pkg"),
            valid.replace("\t1\t2", "\t1\t0"),
            valid.replace("\t1\t2", "\t18446744073709551615\t2"),
            valid.replace("aaaa", "aabz"),
            valid.lines().skip(1).map(|s| format!("{s}\n")).collect(),
            valid.clone() + &valid,
        ] {
            assert!(parse(&other).is_err());
        }
    }

    #[test]
    fn only_a_complete_and_known_set_can_be_removed() {
        let base = "example 10-1\n";
        let hash = digest(base.as_bytes()).unwrap();
        let full = String::from(base)
            + &EXPECTED
                .iter()
                .map(|(name, version)| format!("{name} {version}\n"))
                .collect::<String>();
        assert_eq!(classify(base, &hash).unwrap(), State::Empty);
        assert_eq!(classify(&full, &hash).unwrap(), State::Ready);
        for previous in [
            "0.1.0-1", "0.1.0-2", "0.1.0-3", "0.1.0-4", "0.1.0-5", "0.1.0-6",
        ] {
            let state = classify(&full.replace(VERSION, previous), &hash);
            if previous == VERSION {
                assert_eq!(state.unwrap(), State::Ready);
            } else if (VERSION == "0.1.0-2" && previous == "0.1.0-1")
                || (VERSION == "0.1.0-6"
                    && previous == "0.1.0-5"
                    && sha(PREVIOUS)
                    && PREVIOUS != RELEASE_SHA)
            {
                assert_eq!(state.unwrap(), State::Previous);
                assert!(State::Previous.receipt(None, "").is_err());
            } else {
                assert!(state.is_err());
            }
        }
        for other in [
            full.replace("10-1", "9-1"),
            full.replace(VERSION, "0.1.0-7"),
            full.replace("wine 11.18", "wine 11.17"),
            full.replace("wine 11.18-1\n", ""),
            full.clone() + "wine 11.18-1\n",
            full.clone() + "other 11.18-1\n",
            base.to_owned() + "wine 11.18-1\n",
        ] {
            assert!(classify(&other, &hash).is_err());
        }
    }

    #[test]
    fn upgrade_requires_the_receipt_of_the_pinned_predecessor() {
        let previous = "f".repeat(64);
        let receipt = format!("{previous}\n");
        assert!(State::Previous.receipt(Some(&receipt), &previous).is_ok());
        for invalid in ["", "other", RELEASE_SHA] {
            assert!(State::Previous.receipt(Some(&receipt), invalid).is_err());
        }
        assert!(State::Previous.receipt(None, &previous).is_err());
        assert!(State::Previous.receipt(Some(&previous), &previous).is_err());
        assert!(State::Ready.receipt(Some(&receipt), &previous).is_err());
        assert!(State::Empty.receipt(Some(&receipt), &previous).is_err());
    }

    #[test]
    fn approval_depends_on_direction_space_and_exact_release() {
        let mut plan = Plan {
            packages: vec![],
            installed: State::Empty,
            bytes: 42,
            footprint: 900,
            needed: 1337,
            token: "c".repeat(64),
        };
        for (state, verb) in [
            (State::Empty, "enable"),
            (State::Previous, "upgrade"),
            (State::Ready, "disable"),
        ] {
            plan.installed = state;
            for attempt in ["enable", "disable", "upgrade", ""] {
                assert_eq!(
                    plan.validate(attempt, &plan.token, 1337).is_ok(),
                    verb == attempt
                );
            }
            assert!(plan.validate(verb, &plan.token, 1336).is_err());
            assert!(plan.validate(verb, &"d".repeat(64), 1337).is_err());
            assert!(plan.validate(verb, "", 1337).is_err());
        }
    }
}
