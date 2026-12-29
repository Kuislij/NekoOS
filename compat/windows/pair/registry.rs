//! Current-user settings only. No handle or path refers to the host registry.
#![allow(non_snake_case)]
use crate::abi::{State, call, wide};
use crate::handles::{ACCESS, BAD_HANDLE, Handle, Object, code};
const HKCU: Handle = 0x80000001u32 as i32 as isize as usize;
const MORE_DATA: u32 = 234;

fn open(
    s: &mut State,
    parent: Handle,
    path: *const u16,
    create: bool,
    access: u32,
    out: *mut Handle,
) -> u32 {
    if parent != HKCU || out.is_null() {
        return ACCESS;
    }
    match wide(path, 80).and_then(|name| s.settings.key(&name, create, access).map_err(code)) {
        Ok(key) => {
            let handle = s.table.add(Object::Key(key), false);
            // SAFETY: Desk and Gauge pass the address of a live HKEY slot.
            unsafe {
                *out = handle;
            }
            0
        }
        Err(status) => status,
    }
}
pub(crate) extern "win64" fn RegOpenKeyExW(
    root: Handle,
    path: *const u16,
    options: u32,
    access: u32,
    out: *mut Handle,
) -> u32 {
    call("RegOpenKeyExW", |s| {
        if options != 0 {
            return ACCESS;
        }
        open(s, root, path, false, access, out)
    })
}
pub(crate) extern "win64" fn RegCreateKeyExW(
    root: Handle,
    path: *const u16,
    reserved: u32,
    class: usize,
    options: u32,
    access: u32,
    attrs: usize,
    out: *mut Handle,
    disposition: usize,
) -> u32 {
    call("RegCreateKeyExW", |s| {
        if (reserved, class, options, attrs, disposition) != (0, 0, 0, 0, 0) {
            return ACCESS;
        }
        open(s, root, path, true, access, out)
    })
}
pub(crate) extern "win64" fn RegCloseKey(key: Handle) -> u32 {
    call("RegCloseKey", |s| {
        if s.table.close(key, true) {
            0
        } else {
            BAD_HANDLE
        }
    })
}
fn operation(action: impl FnOnce() -> Result<(), u32>) -> u32 {
    action().err().unwrap_or(0)
}
pub(crate) extern "win64" fn RegDeleteValueW(key: Handle, name: *const u16) -> u32 {
    call("RegDeleteValueW", |s| {
        operation(|| s.table.key(key)?.delete(&wide(name, 16)?).map_err(code))
    })
}
pub(crate) extern "win64" fn RegSetValueExW(
    key: Handle,
    name: *const u16,
    reserved: u32,
    kind: u32,
    data: *const u8,
    len: u32,
) -> u32 {
    call("RegSetValueExW", |s| {
        operation(|| {
            if reserved != 0 || len > 256 || data.is_null() {
                return Err(87);
            }
            // SAFETY: len is either sizeof(DWORD) or the validated number of
            // bytes received in Desk's static WCHAR path[128].
            let bytes = unsafe { std::slice::from_raw_parts(data, len as usize) };
            s.table
                .key(key)?
                .set(&wide(name, 16)?, kind, bytes)
                .map_err(code)
        })
    })
}
pub(crate) extern "win64" fn RegQueryValueExW(
    key: Handle,
    name: *const u16,
    reserved: usize,
    kind: *mut u32,
    data: *mut u8,
    len: *mut u32,
) -> u32 {
    call("RegQueryValueExW", |s| {
        operation(|| {
            if reserved != 0 || len.is_null() {
                return Err(87);
            }
            let (ty, bytes) = s.table.key(key)?.query(&wide(name, 16)?).map_err(code)?;
            // SAFETY: size and type use separate DWORD slots. Data, if
            // present, is a DWORD or Desk's WCHAR array. Respect its capacity.
            let capacity = unsafe { *len } as usize;
            unsafe {
                *len = bytes.len() as u32;
                if !kind.is_null() {
                    *kind = ty;
                }
            }
            if data.is_null() {
                return Ok(());
            }
            if bytes.len() > capacity {
                return Err(MORE_DATA);
            }
            unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), data, bytes.len()) };
            Ok(())
        })
    })
}
