//! Internal worker for the disposable, offline compatibility test. This is
//! deliberately a separate binary with no production entry point.
#[cfg(not(all(target_os = "linux", target_arch = "x86_64")))]
compile_error!("native-qa requires Linux on x86-64");

#[path = "../runner/formats.rs"]
mod formats;
mod image;
mod win32;

use image::{Fixture, Image};
use std::collections::BTreeSet;
use std::fs::{self, File, OpenOptions};
use std::io::Read;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

fn name_ok(name: &str, suffix: &str) -> bool {
    name.len() <= 110
        && name.ends_with(suffix)
        && name.len() > suffix.len()
        && !name.starts_with(['.', ' ', '-'])
        && !name.contains("..")
        && name.chars().all(|c| {
            c.is_ascii_alphanumeric() || matches!(c, ' ' | '.' | '-' | '\u{0400}'..='\u{04ff}')
        })
}

fn arguments(args: &[String]) -> Result<(&str, Option<String>), String> {
    let Some(exe) = args.first() else {
        return Err("missing fixture name".into());
    };
    if !name_ok(exe, ".exe") || !exe.is_ascii() || args.len() > 2 {
        return Err("invalid QA invocation".into());
    }
    let title = if let Some(value) = args.get(1) {
        let leaf = value
            .strip_prefix("Docs\\")
            .filter(|s| name_ok(s, ".txt"))
            .ok_or("invalid document")?;
        Some(leaf.to_string())
    } else {
        None
    };
    Ok((exe, title))
}

fn confined() -> Result<(), String> {
    let status = fs::read_to_string("/proc/self/status").map_err(|_| "missing procfs")?;
    let field = |key: &str| {
        status
            .lines()
            .find_map(|s| s.strip_prefix(key))
            .map(str::trim)
    };
    let links = fs::read_to_string("/proc/net/dev").map_err(|_| "missing network namespace")?;
    if std::process::id() != 1
        || unsafe { libc::geteuid() } == 0
        || field("NoNewPrivs:") != Some("1")
        || field("CapEff:") != Some("0000000000000000")
        || field("Threads:") != Some("1")
        || !links
            .lines()
            .skip(2)
            .all(|s| s.trim_start().starts_with("lo:"))
        || Path::new("/home").exists()
        || Path::new("/usr/bin").exists()
        || Path::new("/run").exists()
    {
        return Err("requires the isolated NekoOS QA namespace".into());
    }
    Ok(())
}

fn source(name: &str) -> Result<(File, Vec<u8>), String> {
    let mut file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(Path::new("/program").join(name))
        .map_err(|_| "missing fixture")?;
    let info = file.metadata().map_err(|_| "fixture metadata")?;
    // SAFETY: fstatvfs receives a live descriptor and writable output.
    let mut stat = std::mem::MaybeUninit::uninit();
    if unsafe { libc::fstatvfs(file.as_raw_fd(), stat.as_mut_ptr()) } != 0
        || unsafe { stat.assume_init() }.f_flag & libc::ST_RDONLY == 0
        || !info.is_file()
        || info.nlink() != 1
        || info.uid() == unsafe { libc::geteuid() }
        || info.mode() & 0o133 != 0
        || info.len() > 256 * 1024
    {
        return Err("expected a sealed foreign-owned non-executable QA file".into());
    }
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes).map_err(|_| "fixture read")?;
    if bytes.len() as u64 != info.len() {
        return Err("fixture size changed".into());
    }
    Ok((file, bytes))
}

fn evidence(image: &Image, file: &File) -> Result<serde_json::Value, String> {
    let maps = fs::read_to_string("/proc/self/maps").map_err(|_| "missing mapping evidence")?;
    let inode = file
        .metadata()
        .map_err(|_| "fixture metadata")?
        .ino()
        .to_string();
    let mut modules = BTreeSet::new();
    let mut found = false;
    for line in maps.lines() {
        let mut fields = line.split_whitespace();
        let range = fields.next().ok_or("missing address range")?;
        let flags = fields.next().ok_or("missing flags")?;
        if !flags.contains('x') {
            continue;
        }
        if flags.contains('w') {
            return Err("writable executable page".into());
        }
        let (from, to) = range.split_once('-').ok_or("invalid range")?;
        let start = usize::from_str_radix(from, 16).map_err(|_| "invalid mapping")?;
        let end = usize::from_str_radix(to, 16).map_err(|_| "invalid mapping")?;
        let offset = fields.next().ok_or("missing offset")?;
        let mapped_inode = fields.nth(1).ok_or("missing inode")?;
        let path = fields.next().ok_or("anonymous executable mapping")?;
        if (start..end).contains(&image.entry_address()) {
            if flags != "r-xp"
                || offset != "00001000"
                || mapped_inode != inode
                || end - start != 4096
            {
                return Err("entry point is not in the unchanged file page".into());
            }
            modules.insert("fixture");
            found = true;
        } else {
            let module = path.rsplit('/').next().ok_or("unknown file")?;
            if !matches!(
                module,
                "libc.so.6"
                    | "libgcc_s.so.1"
                    | "ld-linux-x86-64.so.2"
                    | "neko-native-qa"
                    | "[vdso]"
                    | "[vsyscall]"
            ) {
                return Err("unexpected executable module".into());
            }
            modules.insert(module);
        }
    }
    if !found || !modules.contains("neko-native-qa") {
        return Err("unconfirmed entry mapping".into());
    }
    Ok(
        serde_json::json!({"sha256":image.fixture.sha256(),"text_offset":4096,
        "text_permissions":"r-xp","entry_in_file":true,"modules":modules,
        "pid":std::process::id(),"no_new_privs":true,"interfaces":"loopback-only"}),
    )
}

fn run() -> Result<(), String> {
    confined()?;
    let args: Vec<_> = std::env::args().skip(1).collect();
    let (name, title) = arguments(&args)?;
    let (file, bytes) = source(name)?;
    let image = Image::open(&file, &bytes)?;
    if (image.fixture == Fixture::Document) != title.is_some() {
        return Err("incorrect QA arguments".into());
    }
    let mut command = format!("\"{name}\"");
    if let Some(leaf) = &title {
        command.push_str(&format!(" \"Docs\\{leaf}\""))
    }
    let status = OpenOptions::new()
        .write(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open("/status")
        .map_err(|_| "missing status channel")?;
    let out = status.metadata().map_err(|_| "status metadata")?;
    if !out.is_file()
        || out.nlink() != 1
        || out.len() != 0
        || out.uid() != unsafe { libc::geteuid() }
    {
        return Err("expected a new private status channel".into());
    }
    win32::install(
        command.encode_utf16().chain([0]).collect(),
        title,
        status,
        evidence(&image, &file)?,
    );
    drop(file);
    drop(bytes);
    image.run()
}

fn main() {
    if let Err(message) = run() {
        eprintln!("neko-native-qa: {message}");
        std::process::exit(126)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_single_unicode_leaf_is_accepted() {
        let ok = vec!["Editor 02.exe".into(), "Docs\\Запись 02.txt".into()];
        assert_eq!(arguments(&ok).unwrap().1.as_deref(), Some("Запись 02.txt"));
        for bad in [
            "..\\x.txt",
            "Docs\\..\\x.txt",
            "Docs\\a/b.txt",
            "Docs\\.txt",
            "Docs\\x:ads.txt",
            "Docs\\x\"\n.txt",
            "Docs\\..txt",
            "Docs\\x.txt ",
            "/tmp/doc.txt",
        ] {
            assert!(arguments(&[ok[0].clone(), bad.into()]).is_err());
        }
        assert!(arguments(&["../run.exe".into()]).is_err());
    }
}
