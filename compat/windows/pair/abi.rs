//! Synchronous Win64 ABI for the reviewed sources in probes/pair and probes/gauge.
//! The functions below are private import targets for those exact files.
//! All pointers, lengths and structures correspond to their C call sites.
#![allow(non_snake_case)]
use crate::Program;
use crate::handles::*;
use crate::registry::*;
use neko_pair_qa::{Directory, MODIFY, SYNCHRONIZE};
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::fs::File;
use std::io::Write;
use std::mem::size_of;

pub(crate) struct State {
    program: Program,
    command: Vec<u16>,
    scope: String,
    role: char,
    objects: Directory,
    pub(crate) settings: Directory,
    pub(crate) table: Table,
    last: u32,
    calls: BTreeMap<&'static str, u32>,
    report: File,
}
thread_local! {static CONTEXT:RefCell<Option<State>>=const{RefCell::new(None)};}

impl State {
    pub(crate) fn new(
        program: Program,
        wire: &str,
        objects: Directory,
        settings: Directory,
        report: File,
        evidence: serde_json::Value,
        inherited: [i32; 3],
    ) -> Self {
        let mut state = Self {
            program,
            command: format!("{} {wire}", program.name())
                .encode_utf16()
                .chain([0])
                .collect(),
            scope: wire[..16].into(),
            role: wire.as_bytes()[17] as char,
            objects,
            settings,
            table: Table::new(),
            last: 0,
            calls: BTreeMap::new(),
            report,
        };
        state.record(
            serde_json::json!({"kind":"entry","role":state.role,"image":evidence,
            "cwd":program.directory(),"inherited":inherited,"generation":neko_pair_qa::GENERATION}),
        );
        state
    }

    fn record(&mut self, entry: serde_json::Value) {
        let mut bytes = serde_json::to_vec(&entry).unwrap();
        bytes.push(b'\n');
        // One append per record, including the helper's entry before the
        // parent can exit. This channel is never a Win32 handle.
        if bytes.len() > 4096 || self.report.write(&bytes).ok() != Some(bytes.len()) {
            unsafe { libc::_exit(125) }
        }
    }

    fn boolean(&mut self, r: Result<(), u32>) -> i32 {
        if let Err(code) = r {
            self.last = code;
            0
        } else {
            1
        }
    }
    fn event(&mut self, name: *const u16, create: Option<bool>, rights: u32) -> Handle {
        let event =
            wide(name, 64).and_then(|n| self.objects.event(&n, create, rights).map_err(code));
        match event {
            Ok((object, existing)) => {
                self.last = if existing && create.is_some() { 183 } else { 0 };
                self.table.add(Object::Event(object), false)
            }
            Err(n) => {
                self.last = n;
                0
            }
        }
    }
}

pub(crate) fn install(state: State) {
    CONTEXT.with(|cell| assert!(cell.replace(Some(state)).is_none()));
}
pub(crate) fn call<T>(api: &'static str, op: impl FnOnce(&mut State) -> T) -> T {
    CONTEXT.with(|ctx| {
        let mut context = ctx.borrow_mut();
        let state = context.as_mut().expect("single-use QA state");
        *state.calls.entry(api).or_insert(0) += 1;
        op(state)
    })
}

/// Read only through the first terminator. All inputs are static literal
/// strings or bounded WCHAR arrays in the three fixed, single-threaded EXEs.
pub(crate) fn wide(name: *const u16, max: usize) -> Result<String, u32> {
    if name.is_null() {
        return Err(87);
    }
    for n in 0..max {
        // SAFETY: the three reviewed programs supply a terminated literal,
        // a terminated array or a buffer of max units, without concurrent writes.
        if unsafe { *name.add(n) } == 0 {
            return String::from_utf16(unsafe { std::slice::from_raw_parts(name, n) })
                .map_err(|_| 87);
        }
    }
    Err(87)
}

extern "win64" fn GetCommandLineW() -> *const u16 {
    call("GetCommandLineW", |s| s.command.as_ptr())
}
extern "win64" fn GetCurrentDirectoryW(limit: u32, dst: *mut u16) -> u32 {
    call("GetCurrentDirectoryW", |s| {
        let cwd = format!("Z:{}", s.program.directory().replace('/', "\\"));
        let units: Vec<_> = cwd.encode_utf16().chain([0]).collect();
        if units.len() > limit as usize || dst.is_null() {
            return units.len() as u32;
        }
        // SAFETY: static folder[128], actual cwd verified at entry.
        unsafe { std::ptr::copy_nonoverlapping(units.as_ptr(), dst, units.len()) };
        units.len() as u32 - 1
    })
}
extern "win64" fn GetLastError() -> u32 {
    call("GetLastError", |s| s.last)
}
extern "win64" fn GetStdHandle(which: u32) -> Handle {
    call("GetStdHandle", |s| match which as i32 {
        -10 => INPUT,
        -11 => OUTPUT,
        -12 => ERROR,
        _ => {
            s.last = 87;
            INVALID
        }
    })
}
extern "win64" fn CloseHandle(h: Handle) -> i32 {
    call("CloseHandle", |s| {
        if s.table.close(h, false) {
            1
        } else {
            s.last = BAD_HANDLE;
            0
        }
    })
}
extern "win64" fn ReadFile(
    h: Handle,
    dst: *mut u8,
    len: u32,
    got: *mut u32,
    async_io: usize,
) -> i32 {
    call("ReadFile", |s| {
        if async_io != 0 || dst.is_null() || got.is_null() || len > 256 {
            return s.boolean(Err(87));
        }
        // A C out parameter may be uninitialised. Read into a Rust
        // buffer first, then copy only the bytes actually received.
        let mut bytes = [0u8; 256];
        let result = s.table.read(h, &mut bytes[..len as usize]);
        if let Ok(n) = result {
            // SAFETY: DWORD or the remaining portion of path[128]. In
            // both programs the count has its own distinct stack slot.
            unsafe {
                std::ptr::copy_nonoverlapping(bytes.as_ptr(), dst, n);
            }
        }
        unsafe {
            *got = result.as_ref().copied().unwrap_or(0) as u32;
        }
        s.boolean(result.map(|_| ()))
    })
}
extern "win64" fn WriteFile(
    h: Handle,
    src: *const u8,
    len: u32,
    done: *mut u32,
    async_io: usize,
) -> i32 {
    call("WriteFile", |s| {
        if async_io != 0 || src.is_null() || done.is_null() || len > 96 {
            return s.boolean(Err(87));
        }
        // SAFETY: send_data supplies exactly these initialised bytes.
        let slice = unsafe { std::slice::from_raw_parts(src, len as usize) };
        let result = s.table.write(h, slice);
        unsafe {
            *done = result.as_ref().copied().unwrap_or(0) as u32;
        }
        s.boolean(result.map(|_| ()))
    })
}
extern "win64" fn CreateFileW(
    name: *const u16,
    access: u32,
    share: u32,
    security: usize,
    creation: u32,
    flags: u32,
    template: Handle,
) -> Handle {
    call("CreateFileW", |s| {
        if (access, share, security, creation, flags, template)
            != (0x80000000, 1, 0, 3, 0x00200000, 0)
        {
            s.last = ACCESS;
            return INVALID;
        }
        wide(name, 128)
            .and_then(|leaf| s.table.document(&leaf))
            .unwrap_or_else(|n| {
                s.last = n;
                INVALID
            })
    })
}

extern "win64" fn CreateEventW(attr: usize, manual: i32, initial: i32, name: *const u16) -> Handle {
    call("CreateEventW", |s| {
        if attr != 0 || manual != 1 || initial != 0 {
            s.last = 87;
            return 0;
        }
        s.event(name, Some(false), MODIFY | SYNCHRONIZE)
    })
}
extern "win64" fn OpenEventW(access: u32, inherit: i32, name: *const u16) -> Handle {
    call("OpenEventW", |s| {
        if inherit != 0 {
            s.last = ACCESS;
            return 0;
        }
        s.event(name, None, access)
    })
}
extern "win64" fn SetEvent(h: Handle) -> i32 {
    call("SetEvent", |s| {
        let result = match s.table.get(h) {
            Ok(Object::Event(event)) => event.signal().map_err(code),
            _ => Err(BAD_HANDLE),
        };
        s.boolean(result)
    })
}
extern "win64" fn WaitForSingleObject(h: Handle, timeout: u32) -> u32 {
    call("WaitForSingleObject", |s| {
        s.table.wait(h, timeout).unwrap_or_else(|e| {
            s.last = e;
            u32::MAX
        })
    })
}

#[repr(C)]
struct Security {
    size: u32,
    descriptor: usize,
    inherit: i32,
}
#[repr(C)]
struct Startup {
    size: u32,
    strings: [usize; 3],
    position: [u32; 7],
    flags: u32,
    show: u16,
    reserved_size: u16,
    reserved: usize,
    input: Handle,
    output: Handle,
    error: Handle,
}
#[repr(C)]
struct ProcessInfo {
    process: Handle,
    thread: Handle,
    pid: u32,
    tid: u32,
}
const _: () = assert!(
    size_of::<Startup>() == 104
        && std::mem::offset_of!(Startup, input) == 80
        && size_of::<Security>() == 24
        && size_of::<ProcessInfo>() == 24
);

extern "win64" fn CreatePipe(
    reader: *mut Handle,
    writer: *mut Handle,
    attributes: *const Security,
    size: u32,
) -> i32 {
    call("CreatePipe", |s| {
        if reader.is_null() || writer.is_null() || attributes.is_null() || size != 0 {
            return s.boolean(Err(87));
        }
        // SAFETY: Desk passes a static SECURITY_ATTRIBUTES, and distinct
        // live slots for the resulting handles.
        let a = unsafe { &*attributes };
        if a.size != 24 || a.descriptor != 0 || a.inherit != 1 {
            return s.boolean(Err(ACCESS));
        }
        let result = s.table.pipe().map(|(r, w)| unsafe {
            *reader = r;
            *writer = w;
        });
        s.boolean(result)
    })
}
extern "win64" fn SetHandleInformation(h: Handle, mask: u32, flags: u32) -> i32 {
    call("SetHandleInformation", |s| {
        if mask != 1 || flags != 0 {
            return s.boolean(Err(87));
        }
        let result = s.table.uninherit(h);
        s.boolean(result)
    })
}
extern "win64" fn CreateProcessW(
    exe: *const u16,
    cmd: *mut u16,
    process_attrs: usize,
    thread_attrs: usize,
    inherit: i32,
    flags: u32,
    environment: usize,
    cwd: *const u16,
    start: *const Startup,
    info: *mut ProcessInfo,
) -> i32 {
    call("CreateProcessW", |s| {
        if s.program != Program::Desk
            || start.is_null()
            || info.is_null()
            || (process_attrs, thread_attrs, inherit, flags, environment) != (0, 0, 1, 0, 0)
            || wide(exe, 10).as_deref() != Ok("Relay.exe")
            || wide(cmd, 64) != Ok(format!("Relay.exe {}-H", s.scope))
            || wide(cwd, 6).as_deref() != Ok("Pages")
        {
            return s.boolean(Err(ACCESS));
        }
        // SAFETY: fixed static STARTUPINFOW and PROCESS_INFORMATION in Desk.
        let args = unsafe { &*start };
        if args.size != 104
            || args.flags != 0x100
            || args.error != args.output
            || args.strings != [0; 3]
            || args.position != [0; 7]
            || args.show != 0
            || args.reserved_size != 0
            || args.reserved != 0
        {
            return s.boolean(Err(87));
        }
        let status =
            s.table
                .relay(&s.scope, args.input, args.output)
                .map(|(process, thread, pid)| unsafe {
                    *info = ProcessInfo {
                        process,
                        thread,
                        pid,
                        tid: pid,
                    };
                });
        s.boolean(status)
    })
}
extern "win64" fn GetExitCodeProcess(h: Handle, code: *mut u32) -> i32 {
    call("GetExitCodeProcess", |s| {
        if code.is_null() {
            return s.boolean(Err(87));
        }
        // SAFETY: Desk's DWORD out parameter. No truncated status is
        // accepted: Relay has only single-byte exit codes.
        let result = s.table.status(h).and_then(|status| {
            let value = match status {
                Some(v) => v.code().ok_or(31u32)? as u32,
                None => 259,
            };
            unsafe {
                *code = value;
            }
            Ok(())
        });
        s.boolean(result)
    })
}
extern "win64" fn ExitProcess(value: u32) -> ! {
    call("ExitProcess", |s| {
        s.record(serde_json::json!({"kind":"exit","role":s.role,"exit":value,"calls":s.calls}));
        // _exit skips Rust destructors. Drop our named references now,
        // even on an early error, leaving other processes' live events alone.
        // Keep pipes open until the namespace exits with its parent. After
        // an uncatchable kill, Directory::event still recovers stale names.
        s.table.release_events();
        unsafe { libc::_exit(if value <= 255 { value as i32 } else { 125 }) }
    })
}

pub(crate) fn symbols(program: Program) -> Vec<(&'static str, usize)> {
    macro_rules! list{
        ($($function:ident),*)=>{vec![$((stringify!($function),$function as *const () as usize)),*]}
    }
    match program {
        Program::Desk => {
            let mut rows = list!(
                RegOpenKeyExW,
                RegDeleteValueW,
                RegCreateKeyExW,
                RegCloseKey,
                RegSetValueExW,
                RegQueryValueExW
            );
            rows.push(("", 0));
            rows.extend(list!(
                SetHandleInformation,
                GetLastError,
                CreatePipe,
                SetEvent,
                CloseHandle,
                CreateEventW,
                OpenEventW,
                ExitProcess,
                GetExitCodeProcess,
                CreateProcessW,
                WriteFile,
                ReadFile,
                CreateFileW,
                GetCurrentDirectoryW,
                GetCommandLineW,
                WaitForSingleObject,
                GetStdHandle
            ));
            rows
        }
        Program::Relay => list!(
            GetStdHandle,
            GetCommandLineW,
            GetCurrentDirectoryW,
            ReadFile,
            WriteFile,
            CloseHandle,
            GetLastError,
            SetEvent,
            OpenEventW,
            ExitProcess
        ),
        Program::Gauge => {
            let mut rows = list!(
                RegCreateKeyExW,
                RegCloseKey,
                RegSetValueExW,
                RegQueryValueExW
            );
            rows.push(("", 0));
            rows.extend(list!(
                WaitForSingleObject,
                ExitProcess,
                SetEvent,
                GetLastError,
                CloseHandle,
                OpenEventW,
                CreateEventW,
                GetCommandLineW
            ));
            rows
        }
    }
}
