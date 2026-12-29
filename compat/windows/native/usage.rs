//! Measure one foreground QA invocation without inheriting the Python
//! observer's resident high-water mark in the measured child.
use std::fs::OpenOptions;
use std::io::{self, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::process::{Command, ExitCode};

fn main() -> io::Result<ExitCode> {
    let mut args = std::env::args().skip(1);
    let Some(program) = args.next() else {
        return Ok(ExitCode::from(125));
    };
    if !matches!(
        program.as_str(),
        "/usr/bin/bwrap" | "/usr/bin/wine" | "/usr/local/bin/neko"
    ) || unsafe { libc::geteuid() } == 0
    {
        return Ok(ExitCode::from(125));
    }
    let mut out = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open("usage-kib")?;
    let status = Command::new(program).args(args).status()?;
    let mut usage = std::mem::MaybeUninit::uninit();
    // SAFETY: the kernel fills the complete rusage on success.
    if unsafe { libc::getrusage(libc::RUSAGE_CHILDREN, usage.as_mut_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    writeln!(out, "{}", unsafe { usage.assume_init() }.ru_maxrss)?;
    Ok(ExitCode::from(status.code().unwrap_or(125) as u8))
}
