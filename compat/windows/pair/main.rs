//! Three original QA executables only. Not a system handler or a shell.
#[cfg(not(all(target_os = "linux", target_arch = "x86_64")))]
compile_error!("neko-pair-qa requires Linux on x86-64");
mod abi;
mod handles;
mod registry;
#[path = "../native/sealed.rs"]
mod sealed;
use neko_pair_qa::Directory;
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

const WORKER: &str = "neko-pair-qa";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Program {
    Desk,
    Relay,
    Gauge,
}

impl Program {
    fn name(self) -> &'static str {
        match self {
            Self::Desk => "Desk.exe",
            Self::Relay => "Relay.exe",
            Self::Gauge => "Gauge.exe",
        }
    }
    fn directory(self) -> &'static str {
        match self {
            Self::Desk | Self::Gauge => "/Workspace",
            Self::Relay => "/Workspace/Pages",
        }
    }
    fn expected(self) -> &'static str {
        match self {
            Self::Desk => sealed::DESK,
            Self::Relay => sealed::RELAY,
            Self::Gauge => sealed::GAUGE,
        }
    }
    fn parse(name: &str, wire: &str) -> Result<Self, String> {
        let bytes = wire.as_bytes();
        if bytes.len() != 18
            || bytes[16] != b'-'
            || !bytes[..16]
                .iter()
                .all(|n| n.is_ascii_digit() || matches!(n, b'a'..=b'f'))
        {
            return Err("invalid experiment scope".into());
        }
        match name {
            "Desk.exe" if b"ASRKPTUI".contains(&bytes[17]) => Ok(Self::Desk),
            "Relay.exe" if bytes[17] == b'H' => Ok(Self::Relay),
            "Gauge.exe" if b"MN".contains(&bytes[17]) => Ok(Self::Gauge),
            _ => Err("invalid QA invocation".into()),
        }
    }

    fn imports(self, bytes: &[u8]) -> Result<Vec<usize>, String> {
        if format!("{:x}", Sha256::digest(bytes)) != self.expected() {
            return Err("changed QA program".into());
        }
        let symbols = abi::symbols(self);
        let start = match self {
            Self::Desk => 0x3000,
            Self::Relay | Self::Gauge => 0x2000,
        };
        let page = &bytes[start..start + sealed::PAGE];
        let mut table = Vec::new();
        // These are the fixed import lists for the three programs, in link
        // order. There is one terminator between ADVAPI32 and KERNEL32.
        for (i, (name, address)) in symbols.into_iter().enumerate() {
            let slot = u64::from_le_bytes(page[i * 8..(i + 1) * 8].try_into().unwrap()) as usize;
            if name.is_empty() {
                if slot != 0 || address != 0 {
                    return Err("unexpected table gap".into());
                }
            } else {
                let offset = slot.checked_sub(start).ok_or("bad QA import")? + 2;
                if page.get(offset..offset + name.len()) != Some(name.as_bytes())
                    || page.get(offset + name.len()) != Some(&0)
                    || address == 0
                {
                    return Err(format!("expected {name} at QA slot {i}"));
                }
            }
            table.push(address);
        }
        Ok(table)
    }
}

fn status(child: bool) -> Result<File, String> {
    let out = OpenOptions::new()
        .append(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
        .open("/status")
        .map_err(|_| "missing status channel")?;
    let meta = out.metadata().map_err(|_| "status metadata")?;
    if !meta.is_file()
        || meta.nlink() != 1
        || meta.mode() & 0o077 != 0
        || meta.uid() != unsafe { libc::geteuid() }
        || meta.len() > 16384
        || !child && meta.len() != 0
    {
        return Err("expected private status channel".into());
    }
    Ok(out)
}

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [name, wire] = args.as_slice() else {
        return Err("expected fixture and scope".into());
    };
    #[cfg(feature = "next-profile")]
    if matches!(name.as_str(), "--to-v1" | "--to-v2") {
        sealed::confined(false)?;
        Program::parse("Desk.exe", wire)?;
        if !wire.ends_with("-R") {
            return Err("invalid conversion scope".into());
        }
        let source = Directory::private(Path::new("/profile")).map_err(|_| "source profile")?;
        let target =
            Directory::private(Path::new("/candidate")).map_err(|_| "candidate profile")?;
        let key = format!("Software\\NekoDesk-QA-{}", &wire[..16]);
        return source
            .convert(&key, &target, if name == "--to-v2" { 2 } else { 1 })
            .map_err(|_| "conversion refused".into());
    }
    let program = Program::parse(name, wire)?;
    let child = program == Program::Relay;
    sealed::confined(child)?;
    if std::env::current_dir().map_err(|_| "cwd")? != Path::new(program.directory()) {
        return Err("unexpected working directory".into());
    }
    // Before opening this worker's own descriptors. Relay must only
    // receive stdin, stdout and stderr, with no inherited event handles.
    let inherited = handles::streams(child)?;
    let (source, bytes) = sealed::source(program.name())?;
    let imports = program.imports(&bytes)?;
    let image = sealed::View::open(&source, &bytes, &imports)?;
    let evidence = image.evidence(&source)?;
    drop(source);
    drop(bytes);
    let objects = Directory::private(Path::new("/objects")).map_err(|_| "event directory")?;
    let settings = Directory::private(Path::new("/profile")).map_err(|_| "settings directory")?;
    let _session = settings.session().map_err(|_| "profile in use")?;
    let channel = status(child)?;
    abi::install(abi::State::new(
        program, wire, objects, settings, channel, evidence, inherited,
    ));
    image.run()
}

fn main() {
    if let Err(message) = run() {
        eprintln!("{WORKER}: {message}");
        std::process::exit(126);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn roles_are_bound_to_one_exact_binary_and_scope() {
        const TOKEN: &str = "abcdef0123456789-";
        for byte in b"ASRKPTUIHMN" {
            let arg = format!("{TOKEN}{}", *byte as char);
            assert_eq!(
                Program::parse("Desk.exe", &arg).is_ok(),
                b"ASRKPTUI".contains(byte)
            );
            assert_eq!(Program::parse("Relay.exe", &arg).is_ok(), *byte == b'H');
            assert_eq!(
                Program::parse("Gauge.exe", &arg).is_ok(),
                b"MN".contains(byte)
            );
            assert!(Program::parse("../Desk.exe", &arg).is_err());
        }
        for arg in [
            "",
            "ABCDEF0123456789-A",
            "0123456789abcdef-H A",
            "0123456789abcde/-A",
            "0123456789abcdef-Ж",
        ] {
            assert!(Program::parse("Desk.exe", arg).is_err());
        }
    }
    #[test]
    fn wrong_inputs_are_rejected_before_binding() {
        for program in [Program::Desk, Program::Relay, Program::Gauge] {
            assert!(program.imports(b"MZ").is_err());
        }
    }
    #[test]
    #[ignore = "requires both approved programs from the Windows run"]
    fn check_imports_without_execution() {
        let folder = std::env::var_os("NEKO_PAIR_KIT").unwrap();
        let mut programs = vec![(Program::Desk, 24), (Program::Relay, 10)];
        if Path::new(&folder).join("x64/kit/Gauge.exe").exists() {
            programs.push((Program::Gauge, 13));
        }
        for (program, slots) in programs {
            let path = Path::new(&folder).join("x64/kit").join(program.name());
            let mut data = std::fs::read(path).unwrap();
            let table = program.imports(&data).unwrap();
            assert_eq!(table.len(), slots);
            assert_eq!(
                Program::Gauge.imports(&data).is_ok(),
                program == Program::Gauge
            );
            data[0x1000] ^= 1;
            assert!(program.imports(&data).is_err());
        }
    }
}
