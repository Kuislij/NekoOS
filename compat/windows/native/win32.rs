//! Single-threaded, synchronous Win32 subset for the two NekoOS fixtures.
//! Public signatures follow the Windows SDK. No host paths or Linux file
//! descriptors are accepted as Windows handles.
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};

type Handle = usize;
const INVALID: Handle = usize::MAX;
const STDIN: Handle = 1;
const STDOUT: Handle = 2;
const STDERR: Handle = 3;
const DOCUMENT: Handle = 4;
const READ: u32 = 0x80000000;
const WRITE: u32 = 0x40000000;
const OPEN_EXISTING: u32 = 3;
const OPEN_REPARSE_POINT: u32 = 0x00200000;
const SHARE_READ: u32 = 1;

pub struct State {
    command: Vec<u16>,
    document: Option<String>,
    opened: Option<File>,
    last_error: u32,
    calls: BTreeMap<&'static str, u32>,
    report: File,
    evidence: serde_json::Value,
}

thread_local! {
    static STATE: RefCell<Option<State>> = const { RefCell::new(None) };
}

pub fn install(
    command: Vec<u16>,
    document: Option<String>,
    report: File,
    evidence: serde_json::Value,
) {
    STATE.with(|slot| {
        let state = State {
            command,
            document,
            opened: None,
            last_error: 0,
            calls: BTreeMap::new(),
            report,
            evidence,
        };
        assert!(slot.replace(Some(state)).is_none());
    });
}

fn call<T>(name: &'static str, f: impl FnOnce(&mut State) -> T) -> T {
    STATE.with(|slot| {
        let mut current = slot.borrow_mut();
        let state = current.as_mut().expect("single-use QA state");
        *state.calls.entry(name).or_insert(0) += 1;
        f(state)
    })
}

fn error(e: io::Error) -> u32 {
    match e.raw_os_error() {
        Some(libc::ENOENT) => 2,
        Some(libc::EACCES | libc::EPERM | libc::EROFS | libc::ELOOP | libc::EISDIR) => 5,
        Some(libc::EBADF) => 6,
        Some(libc::EPIPE) => 109,
        Some(libc::ENOSPC) => 112,
        _ => 31, // ERROR_GEN_FAILURE
    }
}

fn result(state: &mut State, action: Result<(), u32>) -> i32 {
    match action {
        Ok(()) => 1,
        Err(code) => {
            state.last_error = code;
            0
        }
    }
}

extern "win64" fn get_std_handle(value: u32) -> Handle {
    call("GetStdHandle", |s| match value as i32 {
        -10 => STDIN,
        -11 => STDOUT,
        -12 => STDERR,
        _ => {
            s.last_error = 87;
            INVALID
        }
    })
}

extern "win64" fn get_command_line() -> *const u16 {
    call("GetCommandLineW", |s| s.command.as_ptr())
}

extern "win64" fn get_last_error() -> u32 {
    call("GetLastError", |s| s.last_error)
}

// Only the selected document is bind-mounted. Its single, fixed leaf in
// this namespace is independent of the string supplied by the program.
fn open(state: &State, name: *const u16, access: u32) -> Result<File, u32> {
    let title = state.document.as_ref().ok_or(5u32)?;
    let allowed: Vec<u16> = format!("Docs\\{title}").encode_utf16().chain([0]).collect();
    if name.is_null() || allowed.len() > 128 {
        return Err(123);
    }
    // SAFETY: Append.exe passes the static 128-element name array.
    if unsafe { std::slice::from_raw_parts(name, allowed.len()) } != allowed {
        return Err(5);
    }
    if state.opened.is_some() {
        return Err(32);
    }
    if access != READ && access != (READ | WRITE) {
        return Err(5);
    }
    let file = OpenOptions::new()
        .read(true)
        .write(access & WRITE != 0)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open("/grant/document")
        .map_err(error)?;
    let m = file.metadata().map_err(error)?;
    if !m.is_file() || m.nlink() != 1 || m.len() > 4096 {
        return Err(5);
    }
    Ok(file)
}

extern "win64" fn create_file(
    name: *const u16,
    access: u32,
    sharing: u32,
    security: usize,
    disposition: u32,
    flags: u32,
    template: Handle,
) -> Handle {
    call("CreateFileW", |s| {
        if sharing != SHARE_READ
            || security != 0
            || disposition != OPEN_EXISTING
            || flags != OPEN_REPARSE_POINT
            || template != 0
        {
            s.last_error = 87;
            return INVALID;
        }
        match open(s, name, access) {
            Ok(f) => {
                s.opened = Some(f);
                DOCUMENT
            }
            Err(code) => {
                s.last_error = code;
                INVALID
            }
        }
    })
}

// SAFETY for both transfer calls: the two allowlisted programs supply
// valid, non-overlapping static buffers and stack DWORDs. Reject sizes
// outside their actual bounds and asynchronous requests.
extern "win64" fn read_file(
    h: Handle,
    buf: *mut u8,
    size: u32,
    count: *mut u32,
    overlapped: usize,
) -> i32 {
    call("ReadFile", |s| {
        if buf.is_null() || count.is_null() || size > 544 || overlapped != 0 {
            return result(s, Err(87));
        }
        unsafe {
            *count = 0;
        }
        let bytes = unsafe { std::slice::from_raw_parts_mut(buf, size as usize) };
        let res = match (h, s.opened.as_mut()) {
            (STDIN, _) => io::stdin().read(bytes).map_err(error),
            (DOCUMENT, Some(file)) => file.read(bytes).map_err(error),
            _ => Err(6),
        };
        let done = res.and_then(|n| {
            if n == 0 && size != 0 && h == STDIN {
                return Err(109);
            }
            unsafe {
                *count = n as u32;
            }
            Ok(())
        });
        result(s, done)
    })
}

// A synchronous WriteFile to a pipe must make even a partial binary
// record visible while the producer waits for more input.
fn write_stream(mut stream: impl Write, bytes: &[u8]) -> Result<usize, u32> {
    let written = stream.write(bytes).map_err(error)?;
    stream.flush().map_err(error)?;
    Ok(written)
}

extern "win64" fn write_file(
    h: Handle,
    buf: *const u8,
    size: u32,
    count: *mut u32,
    overlapped: usize,
) -> i32 {
    call("WriteFile", |s| {
        if buf.is_null() || count.is_null() || size > 256 || overlapped != 0 {
            return result(s, Err(87));
        }
        unsafe {
            *count = 0;
        }
        let bytes = unsafe { std::slice::from_raw_parts(buf, size as usize) };
        let res = match (h, s.opened.as_mut()) {
            (STDOUT, _) => write_stream(io::stdout().lock(), bytes),
            (STDERR, _) => write_stream(io::stderr().lock(), bytes),
            (DOCUMENT, Some(file)) => file.write(bytes).map_err(error),
            _ => Err(6),
        };
        result(s, res.map(|n| unsafe { *count = n as u32 }))
    })
}

extern "win64" fn flush_file(h: Handle) -> i32 {
    call("FlushFileBuffers", |s| {
        let status = match (h, s.opened.as_ref()) {
            (DOCUMENT, Some(file)) => file.sync_all().map_err(error),
            _ => Err(6),
        };
        result(s, status)
    })
}

extern "win64" fn close_handle(h: Handle) -> i32 {
    call("CloseHandle", |s| {
        if h == DOCUMENT && s.opened.take().is_some() {
            1
        } else {
            result(s, Err(6))
        }
    })
}

extern "win64" fn exit_process(code: u32) -> ! {
    call("ExitProcess", |s| {
        let status = serde_json::json!({"schema":1,"win32":code,"shell":code & 255,
            "calls":s.calls,"execution":s.evidence});
        if io::stdout().flush().is_err()
            || io::stderr().flush().is_err()
            || serde_json::to_writer(&mut s.report, &status).is_err()
            || s.report.flush().is_err()
        {
            std::process::exit(125);
        }
        std::process::exit((code & 255) as i32)
    })
}

pub fn address(symbol: &str) -> Option<usize> {
    let ptr = match symbol {
        "ReadFile" => read_file as *const (),
        "WriteFile" => write_file as *const (),
        "CreateFileW" => create_file as *const (),
        "FlushFileBuffers" => flush_file as *const (),
        "CloseHandle" => close_handle as *const (),
        "GetStdHandle" => get_std_handle as *const (),
        "GetCommandLineW" => get_command_line as *const (),
        "GetLastError" => get_last_error as *const (),
        "ExitProcess" => exit_process as *const (),
        _ => return None,
    };
    Some(ptr as usize)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn synchronous_stream_does_not_wait_for_newline_or_exit() {
        let mut channel = io::LineWriter::new(Vec::new());
        assert_eq!(write_stream(&mut channel, b"a\0"), Ok(2));
        assert_eq!(channel.get_ref(), b"a\0");
    }

    #[test]
    fn separate_error_domains() {
        for (errno, code) in [
            (libc::ENOENT, 2),
            (libc::EROFS, 5),
            (libc::EACCES, 5),
            (libc::EPIPE, 109),
            (libc::ENOSPC, 112),
        ] {
            assert_eq!(error(io::Error::from_raw_os_error(errno)), code);
        }
        assert!(address("CreateProcessW").is_none());
    }
}
