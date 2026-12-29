//! Internal worker for the disposable, offline compatibility test. This is
//! deliberately a separate binary with no production entry point.
#[cfg(not(all(target_os = "linux", target_arch = "x86_64")))]
compile_error!("native-qa requires Linux on x86-64");

#[path = "../runner/formats.rs"]
mod formats;
mod image;
mod sealed;
const WORKER: &str = "neko-native-qa";
mod win32;

use image::{Fixture, Image};
use std::fs::OpenOptions;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};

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

fn run() -> Result<(), String> {
    sealed::confined(false)?;
    let args: Vec<_> = std::env::args().skip(1).collect();
    let (name, title) = arguments(&args)?;
    let (file, bytes) = sealed::source(name)?;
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
        image.view.evidence(&file)?,
    );
    drop(file);
    drop(bytes);
    image.view.run()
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
