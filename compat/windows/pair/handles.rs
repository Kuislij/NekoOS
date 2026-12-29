//! Per-instance handles. A Windows handle never denotes a Linux fd.
use neko_pair_qa::{Event, Key};
use std::collections::BTreeMap;
use std::fs::{File, OpenOptions};
use std::io::{self, PipeReader, PipeWriter, Read, Write};
use std::os::unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt};
use std::process::{Child, Command, ExitStatus};
use std::time::{Duration, Instant};

pub(crate) type Handle = usize;
pub(crate) const INPUT: Handle = 0x40;
pub(crate) const OUTPUT: Handle = 0x44;
pub(crate) const ERROR: Handle = 0x48;
pub(crate) const INVALID: Handle = usize::MAX;
pub(crate) const ACCESS: u32 = 5;
pub(crate) const BAD_HANDLE: u32 = 6;
pub(crate) const BROKEN_PIPE: u32 = 109;
pub(crate) const TIMEOUT: u32 = 258;

pub(crate) fn code(e: io::Error) -> u32 {
    match e.kind() {
        io::ErrorKind::NotFound => 2,
        io::ErrorKind::BrokenPipe => BROKEN_PIPE,
        io::ErrorKind::InvalidData => 13,
        io::ErrorKind::InvalidInput => 87,
        _ => ACCESS,
    }
}

/// Check the actual descriptors before opening any sample or status file.
/// The transient descriptor used by read_dir is gone before fcntl.
pub(crate) fn streams(child: bool) -> Result<[i32; 3], String> {
    let fds: Vec<i32> = std::fs::read_dir("/proc/self/fd")
        .map_err(|_| "missing fds")?
        .filter_map(|f| f.ok()?.file_name().to_str()?.parse().ok())
        .collect();
    if fds
        .iter()
        .any(|&n| n > 2 && unsafe { libc::fcntl(n, libc::F_GETFD) } >= 0)
    {
        return Err("unexpected inherited descriptor".into());
    }
    let mut ids = [0; 3];
    for fd in 0..3 {
        let meta = std::fs::metadata(format!("/proc/self/fd/{fd}")).map_err(|_| "missing stdio")?;
        if !meta.file_type().is_fifo() {
            return Err("only QA pipes are supported".into());
        }
        ids[fd] = meta.ino();
    }
    if ids[0] == ids[1] || ids[0] == ids[2] || (ids[1] == ids[2]) != child {
        return Err("unexpected pipe identity".into());
    }
    Ok([0, 1, 2])
}

pub(crate) enum Object {
    Input,
    Output,
    Error,
    Reader(PipeReader),
    Writer(PipeWriter),
    Document(File),
    Process(Child),
    PrimaryThread,
    Event(Event),
    Key(Key),
}
struct Entry {
    object: Object,
    inherit: bool,
}
pub(crate) struct Table {
    map: BTreeMap<Handle, Entry>,
    next: Handle,
}

impl Table {
    pub(crate) fn new() -> Self {
        let mut table = Self {
            map: BTreeMap::new(),
            next: 0x100,
        };
        for (id, object) in [
            (INPUT, Object::Input),
            (OUTPUT, Object::Output),
            (ERROR, Object::Error),
        ] {
            table.map.insert(
                id,
                Entry {
                    object,
                    inherit: false,
                },
            );
        }
        table
    }

    pub(crate) fn add(&mut self, object: Object, inherit: bool) -> Handle {
        let n = self.next;
        self.next += 4;
        self.map.insert(n, Entry { object, inherit });
        n
    }

    pub(crate) fn release_events(&mut self) {
        self.map
            .retain(|_, entry| !matches!(entry.object, Object::Event(_)));
    }

    pub(crate) fn close(&mut self, id: Handle, registry: bool) -> bool {
        if self
            .map
            .get(&id)
            .is_some_and(|entry| matches!(entry.object, Object::Key(_)) == registry)
        {
            self.map.remove(&id);
            true
        } else {
            false
        }
    }

    pub(crate) fn get(&self, id: Handle) -> Result<&Object, u32> {
        self.map.get(&id).map(|h| &h.object).ok_or(BAD_HANDLE)
    }

    pub(crate) fn key(&self, id: Handle) -> Result<&Key, u32> {
        match self.get(id)? {
            Object::Key(key) => Ok(key),
            _ => Err(BAD_HANDLE),
        }
    }

    pub(crate) fn uninherit(&mut self, id: Handle) -> Result<(), u32> {
        self.map.get_mut(&id).ok_or(BAD_HANDLE)?.inherit = false;
        Ok(())
    }

    pub(crate) fn pipe(&mut self) -> Result<(Handle, Handle), u32> {
        let (reader, writer) = io::pipe().map_err(code)?;
        Ok((
            self.add(Object::Reader(reader), true),
            self.add(Object::Writer(writer), true),
        ))
    }

    pub(crate) fn read(&mut self, id: Handle, dst: &mut [u8]) -> Result<usize, u32> {
        let object = &mut self.map.get_mut(&id).ok_or(BAD_HANDLE)?.object;
        let n = match object {
            Object::Reader(pipe) => pipe.read(dst),
            Object::Document(file) => return file.read(dst).map_err(code),
            Object::Input => io::stdin().read(dst),
            _ => return Err(BAD_HANDLE),
        }
        .map_err(code)?;
        if n == 0 && !dst.is_empty() {
            Err(BROKEN_PIPE)
        } else {
            Ok(n)
        }
    }

    pub(crate) fn write(&mut self, id: Handle, src: &[u8]) -> Result<usize, u32> {
        let object = &mut self.map.get_mut(&id).ok_or(BAD_HANDLE)?.object;
        match object {
            Object::Writer(pipe) => pipe.write_all(src),
            Object::Output => io::stdout()
                .write_all(src)
                .and_then(|_| io::stdout().flush()),
            _ => return Err(BAD_HANDLE),
        }
        .map_err(code)?;
        Ok(src.len())
    }

    pub(crate) fn document(&mut self, name: &str) -> Result<Handle, u32> {
        let leaf = match name {
            "Docs\\Первая заметка.txt" => "Первая заметка.txt",
            "Docs\\Другой проект.txt" => "Другой проект.txt",
            _ => return Err(ACCESS),
        };
        let f = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(std::path::Path::new("/Workspace/Docs").join(leaf))
            .map_err(code)?;
        let meta = f.metadata().map_err(code)?;
        if !meta.is_file() || meta.len() != 4 || meta.nlink() != 1 {
            return Err(ACCESS);
        }
        Ok(self.add(Object::Document(f), false))
    }

    fn child_pipes(&self, input: Handle, output: Handle) -> Result<(PipeReader, PipeWriter), u32> {
        if self.map.values().filter(|h| h.inherit).count() != 2
            || !self.map.get(&input).is_some_and(|h| h.inherit)
            || !self.map.get(&output).is_some_and(|h| h.inherit)
        {
            return Err(ACCESS);
        }
        match (self.get(input)?, self.get(output)?) {
            (Object::Reader(r), Object::Writer(w)) => {
                Ok((r.try_clone().map_err(code)?, w.try_clone().map_err(code)?))
            }
            _ => Err(BAD_HANDLE),
        }
    }

    pub(crate) fn relay(
        &mut self,
        scope: &str,
        input: Handle,
        output: Handle,
    ) -> Result<(Handle, Handle, u32), u32> {
        let (reader, writer) = self.child_pipes(input, output)?;
        // Command launches only this immutable worker, with the fixed
        // companion. No command line from Windows reaches a shell.
        let child = Command::new("/neko-pair-qa")
            .env_clear()
            .env("LD_LIBRARY_PATH", "/usr/lib")
            .args(["Relay.exe", &format!("{scope}-H")])
            .current_dir("/Workspace/Pages")
            .stdin(reader)
            .stderr(writer.try_clone().map_err(code)?)
            .stdout(writer)
            .spawn()
            .map_err(code)?;
        let pid = child.id();
        let process = self.add(Object::Process(child), false);
        let thread = self.add(Object::PrimaryThread, false);
        Ok((process, thread, pid))
    }

    pub(crate) fn status(&mut self, id: Handle) -> Result<Option<ExitStatus>, u32> {
        match &mut self.map.get_mut(&id).ok_or(BAD_HANDLE)?.object {
            Object::Process(child) => child.try_wait().map_err(code),
            _ => Err(BAD_HANDLE),
        }
    }

    pub(crate) fn wait(&mut self, id: Handle, timeout: u32) -> Result<u32, u32> {
        if timeout > 30_000 {
            return Err(87);
        }
        let ready = match self.get(id)? {
            Object::Event(e) => e.wait(timeout).map_err(code)?,
            Object::Process(_) => {
                let end = Instant::now() + Duration::from_millis(timeout.into());
                loop {
                    if self.status(id)?.is_some() {
                        break true;
                    }
                    let now = Instant::now();
                    if now >= end {
                        break false;
                    }
                    std::thread::sleep((end - now).min(Duration::from_millis(2)));
                }
            }
            _ => return Err(BAD_HANDLE),
        };
        Ok(if ready { 0 } else { TIMEOUT })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exit_releases_only_this_process_named_events_before_closing_pipes() {
        use neko_pair_qa::{Directory, SYNCHRONIZE};
        use std::fs;
        use std::os::unix::fs::DirBuilderExt;
        let path = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("neko-handle-exit-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        let dir = Directory::private(&path).unwrap();
        let key = "Local\\Exit";
        let (first, _) = dir.event(key, Some(false), SYNCHRONIZE).unwrap();
        let (second, _) = dir.event(key, None, SYNCHRONIZE).unwrap();
        let mut table = Table::new();
        let id = table.add(Object::Event(first), false);
        let (read, write) = table.pipe().unwrap();
        table.release_events();
        assert!(table.get(id).is_err());
        assert!(table.get(read).is_ok() && table.get(write).is_ok());
        assert!(dir.event(key, None, SYNCHRONIZE).is_ok());
        drop(second);
        let (last, _) = dir.event(key, Some(false), SYNCHRONIZE).unwrap();
        table.add(Object::Event(last), false);
        table.release_events();
        fs::remove_file(path.join("gate")).unwrap();
        fs::remove_dir(path).unwrap();
    }

    #[test]
    fn only_a_selected_reader_and_writer_may_cross_into_relay() {
        let mut h = Table::new();
        let (reader, tx) = h.pipe().unwrap();
        let (rx, writer) = h.pipe().unwrap();
        assert!(h.child_pipes(reader, writer).is_err());
        h.uninherit(tx).unwrap();
        assert!(h.child_pipes(reader, writer).is_err());
        h.uninherit(rx).unwrap();
        assert!(h.child_pipes(writer, reader).is_err());
        assert!(h.child_pipes(INPUT, writer).is_err());
        let (mut child_in, mut child_out) = h.child_pipes(reader, writer).unwrap();
        assert!(h.close(reader, false) && h.close(writer, false));
        h.write(tx, b"ping").unwrap();
        assert!(h.close(tx, false));
        let mut data = Vec::new();
        child_in.read_to_end(&mut data).unwrap();
        assert_eq!(data, b"ping");
        child_out.write_all(b"pong").unwrap();
        drop(child_out);
        let mut b = [0u8; 4];
        assert_eq!(h.read(rx, &mut b), Ok(4));
        assert_eq!(&b, b"pong");
        assert_eq!(h.read(rx, &mut b), Err(BROKEN_PIPE));
        assert!(!h.close(rx, true));
        assert!(h.close(rx, false) && !h.close(rx, false));
        assert_eq!(h.read(rx, &mut b), Err(BAD_HANDLE));
    }
    #[test]
    fn no_descriptor_or_arbitrary_path_is_a_handle() {
        let mut h = Table::new();
        for n in [0, 1, 2, 3, INPUT - 4, INVALID] {
            assert!(h.get(n).is_err());
        }
        for name in ["Docs\\..\\foo.txt", "/status", "Docs\\Random.txt"] {
            assert_eq!(h.document(name), Err(ACCESS));
        }
    }
}
