//! QA only. The trusted desktop owns the pipes. The PE and all its
//! children only see a work directory, never these pipes or the source fd.
mod anchor;

use anchor::{Folder, Snapshot, name_ok};
use std::io::{self, BufRead, Write};
use std::path::Path;

#[derive(Debug)]
enum Error {
    Busy,
    Changed,
    Denied,
    Io(io::Error),
}
impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Self::Io(e)
    }
}
impl Error {
    fn status(&self) -> &'static str {
        match self {
            Self::Busy => "busy",
            Self::Changed => "conflict",
            Self::Denied => "denied",
            Self::Io(e) => match e.raw_os_error() {
                Some(libc::ENOSPC | libc::EDQUOT | libc::EFBIG) => "no-space",
                Some(libc::EEXIST | libc::ENOENT | libc::ENOTDIR | libc::ELOOP) => "conflict",
                _ => "io-error",
            },
        }
    }
}
type Result<T> = std::result::Result<T, Error>;
fn ensure(ok: bool) -> Result<()> {
    if ok { Ok(()) } else { Err(Error::Denied) }
}

struct Selection {
    folder: Folder,
    name: String,
    original: Snapshot,
    work: Folder,
}

impl Selection {
    fn new(path: &Path, work: &Path) -> Result<Self> {
        let folder = Folder::new(path.parent().ok_or(Error::Denied)?)?;
        let name = path
            .file_name()
            .and_then(|v| v.to_str())
            .ok_or(Error::Denied)?
            .to_owned();
        let original = folder.read(&name, false)?;
        let work = Folder::new(work)?;
        ensure(!folder.same(&work)?)?;
        work.empty_private()?;
        Ok(Self {
            folder,
            name,
            original,
            work,
        })
    }

    fn grant(self, mode: &str) -> Result<Session> {
        ensure(matches!(mode, "read" | "edit" | "project"))?;
        self.folder.check()?;
        self.work.check()?;
        self.work.empty_private()?;
        let edit = mode == "edit";
        if mode == "project" {
            let entries = self.folder.project()?;
            ensure(
                entries
                    .iter()
                    .any(|(name, s)| *name == self.name && self.original.matches(s)),
            )?;
            for (name, row) in entries {
                self.work.stage(&name, &row.bytes, false)?;
            }
        } else {
            self.folder.entries()?;
            let current = self.folder.read(&self.name, edit)?;
            if !self.original.matches(&current) {
                return Err(Error::Changed);
            }
            self.work.stage(&self.name, &self.original.bytes, edit)?;
        }
        Ok(Session {
            selection: self,
            edit,
            revoked: false,
            pending: None,
        })
    }
}

struct Session {
    selection: Selection,
    edit: bool,
    revoked: bool,
    pending: Option<Vec<u8>>,
}
impl Session {
    fn draft(&self) -> Result<Vec<u8>> {
        let s = &self.selection;
        s.work.check()?;
        ensure(s.work.entries()? == [s.name.as_str()])?;
        Ok(s.work.read(&s.name, true)?.bytes)
    }
    fn request(&mut self, command: &str) -> Result<&'static str> {
        if command == "revoke" {
            self.revoked = true;
            self.pending = None;
            return Ok("revoked");
        }
        ensure(self.edit && !self.revoked)?;
        let copy_to = command.strip_prefix("copy ");
        if let Some(name) = copy_to {
            ensure(name_ok(name))?;
        } else {
            ensure(matches!(command, "save" | "retry"))?;
            if self.pending.is_some() && command == "save" {
                return Err(Error::Changed);
            }
            if self.pending.is_none() {
                ensure(command == "save")?;
            }
        }
        if self.pending.is_none() {
            self.pending = Some(self.draft()?);
        }
        let bytes = self.pending.as_deref().ok_or(Error::Denied)?;
        let s = &mut self.selection;
        if let Some(name) = copy_to {
            s.folder.publish(name, bytes, None)?;
            self.pending = None;
            // Do not redirect later auto-saves to either path.
            self.revoked = true;
            return Ok("copied");
        }
        s.original = s.folder.publish(&s.name, bytes, Some(&s.original))?;
        self.pending = None;
        Ok("saved")
    }
}

fn line(input: &mut impl BufRead) -> Result<Option<String>> {
    let mut command = String::new();
    if std::io::Read::take(input, 256).read_line(&mut command)? == 0 {
        return Ok(None);
    }
    ensure(command.ends_with('\n'))?;
    command.pop();
    Ok(Some(command))
}
fn reply(s: &str) -> Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{s}")?;
    out.flush()?;
    Ok(())
}
fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    ensure(
        args.len() == 3 && unsafe { libc::getuid() == libc::geteuid() && libc::geteuid() != 0 },
    )?;
    let selection = Selection::new(Path::new(&args[1]), Path::new(&args[2]))?;
    let mut input = io::stdin().lock();
    reply("selected")?;
    let Some(mode) = line(&mut input)? else {
        return Ok(());
    };
    if mode == "cancel" {
        return reply("cancelled");
    }
    let mut session = selection.grant(&mode)?;
    reply("ready")?;
    while let Some(command) = line(&mut input)? {
        let status = session.request(&command).unwrap_or_else(|e| e.status());
        reply(status)?;
        if session.revoked {
            break;
        }
    }
    Ok(())
}

fn main() {
    if let Err(e) = run() {
        let _ = reply(e.status());
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests;
