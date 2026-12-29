//! File-backed execution of two audited, page-aligned test programs only.
//! No path to arbitrary PE files, relocation, code generation, DLL loading
//! or globally registered handler. See docs/windows-native.md for limits.
use crate::{formats, win32};
use sha2::{Digest, Sha256};
use std::fs::File;
use std::os::fd::AsRawFd;

const PAGE: usize = 4096;
const UPPER: &str = "5915e6dae2db36156bd6d2fdc70117a0355611dc0b698593f2593897b7342529";
const APPEND: &str = "90a30bf784981ccad9c40f189fd415df9b51e5ede681439932d69590b67ef2f5";

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Fixture {
    Stream,
    Document,
}

impl Fixture {
    pub fn sha256(self) -> &'static str {
        match self {
            Self::Stream => UPPER,
            Self::Document => APPEND,
        }
    }

    fn entry(self) -> usize {
        match self {
            Self::Stream => 0x1040,
            Self::Document => 0x1210,
        }
    }
}

fn word(bytes: &[u8], offset: usize) -> Option<usize> {
    Some(u32::from_le_bytes(bytes.get(offset..offset + 4)?.try_into().ok()?) as usize)
}

// Both MSVC fixtures have identical offsets for the PE32+ optional header,
// page-aligned .text, .rdata and .data. Look only at their fixed layouts.
// For a rejected fixture report a changed import, even if its hash is wrong.
fn imports(bytes: &[u8]) -> Result<Vec<usize>, String> {
    let (library, count) = match word(bytes, 0xe8 + 120) {
        Some(0x21e0) => (0x227e, 5),
        Some(0x2250) => (0x2350, 9),
        _ => return Err("unsupported QA import directory".into()),
    };
    let page = bytes.get(0x2000..0x3000).ok_or("missing .rdata")?;
    let name = |offset: usize| -> Result<&str, String> {
        let start = offset.checked_sub(0x2000).ok_or("invalid name")?;
        let data = page.get(start..).ok_or("invalid name")?;
        let end = data
            .iter()
            .take(64)
            .position(|b| *b == 0)
            .ok_or("invalid name")?;
        if end == 0
            || !data[..end]
                .iter()
                .all(|c| c.is_ascii_alphanumeric() || *c == b'.')
        {
            return Err("invalid import name".into());
        }
        std::str::from_utf8(&data[..end]).map_err(|_| "invalid import".into())
    };
    let dll = name(library)?;
    if dll != "KERNEL32.dll" {
        return Err(format!("unsupported DLL: {dll}"));
    }
    let mut pointers = Vec::new();
    for index in 0..count {
        let symbol = name(word(page, index * 8).ok_or("missing import")? + 2)?;
        let addr = win32::address(symbol)
            .ok_or_else(|| format!("unsupported KERNEL32 function: {symbol}"))?;
        pointers.push(addr);
    }
    Ok(pointers)
}

fn check(bytes: &[u8]) -> Result<(Fixture, Vec<usize>), String> {
    if !bytes.starts_with(b"MZ") || bytes.len() > 256 * 1024 {
        return Err("expected a small QA executable".into());
    }
    let kind = formats::identify(bytes);
    if kind.machine != "x64" {
        return Err(format!("unsupported machine: {}", kind.machine));
    }
    if kind.format != "pe-console" {
        return Err("only x64 console programs were tested".into());
    }
    let table = imports(bytes)?;
    let fixture = match format!("{:x}", Sha256::digest(bytes)).as_str() {
        UPPER if bytes.len() == 4 * PAGE && table.len() == 5 => Fixture::Stream,
        APPEND if bytes.len() == 5 * PAGE && table.len() == 9 => Fixture::Document,
        _ => return Err("unapproved fixture SHA-256".into()),
    };
    if word(bytes, 0xe8 + 16) != Some(fixture.entry()) {
        return Err("unexpected entry point".into());
    }
    Ok((fixture, table))
}

pub struct Image {
    pub fixture: Fixture,
    base: *mut u8,
    size: usize,
}

impl Drop for Image {
    fn drop(&mut self) {
        // SAFETY: this object exclusively owns the complete file view.
        unsafe {
            libc::munmap(self.base.cast(), self.size);
        }
    }
}

impl Image {
    pub fn open(file: &File, contents: &[u8]) -> Result<Self, String> {
        let (fixture, table) = check(contents)?;
        // The guest supplies an immutable, root-owned file on a read-only
        // bind mount. Check the same bytes via the same descriptor twice.
        let size = contents.len();
        if unsafe { libc::sysconf(libc::_SC_PAGESIZE) } != PAGE as libc::c_long {
            return Err("requires 4 KiB pages".into());
        }
        // SAFETY: file length and immutability were checked by the caller.
        let ptr = unsafe {
            libc::mmap(
                std::ptr::null_mut(),
                size,
                libc::PROT_READ,
                libc::MAP_PRIVATE,
                file.as_raw_fd(),
                0,
            )
        };
        if ptr == libc::MAP_FAILED {
            return Err("could not map read-only QA file".into());
        }
        let image = Self {
            fixture,
            base: ptr.cast(),
            size,
        };
        if unsafe { std::slice::from_raw_parts(image.base, size) } != contents {
            return Err("QA file changed".into());
        }

        // SAFETY: only non-executable private data is writable. The third
        // page holds the exact 5 or 9 IAT slots. The fourth holds static
        // program data. Upper has an uninitialised buffer at RVA 0x3000,
        // so discard the file padding/unused unwind data in that page.
        // Neither fixture raises exceptions or refers to .pdata.
        image.protect(2, libc::PROT_READ | libc::PROT_WRITE)?;
        image.protect(3, libc::PROT_READ | libc::PROT_WRITE)?;
        unsafe {
            std::ptr::copy_nonoverlapping(
                table.as_ptr(),
                image.base.add(2 * PAGE).cast(),
                table.len(),
            );
            if fixture == Fixture::Stream {
                image.base.add(3 * PAGE).write_bytes(0, PAGE);
            }
        }
        image.protect(2, libc::PROT_READ)?;
        image.protect(1, libc::PROT_READ | libc::PROT_EXEC)?;
        Ok(image)
    }

    fn protect(&self, page: usize, flags: i32) -> Result<(), String> {
        if page >= self.size / PAGE || flags & libc::PROT_EXEC != 0 && flags & libc::PROT_WRITE != 0
        {
            return Err("invalid page permission".into());
        }
        // SAFETY: aligned, inside our own file mapping.
        if unsafe { libc::mprotect(self.base.add(page * PAGE).cast(), PAGE, flags) } != 0 {
            return Err("QA file permission change refused".into());
        }
        Ok(())
    }

    pub fn entry_address(&self) -> usize {
        self.base as usize + self.fixture.entry()
    }

    pub fn run(self) -> ! {
        // SAFETY: exact allowlisted .text, Win64 signatures checked against
        // the two C sources. Both probe_main(void) paths call ExitProcess.
        // The image stays mapped until the single-use worker exits.
        let entry: unsafe extern "win64" fn() -> ! =
            unsafe { std::mem::transmute(self.base.add(self.fixture.entry())) };
        unsafe { entry() }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_qa_imports_cannot_authorize_execution() {
        let mut bytes = vec![0u8; 0x3000];
        bytes[0x160..0x164].copy_from_slice(&0x21e0_u32.to_le_bytes());
        bytes[0x227e..0x228a].copy_from_slice(b"KERNEL32.dll");
        for i in 0..5 {
            bytes[0x2000 + i * 8..0x2004 + i * 8].copy_from_slice(&0x2300u32.to_le_bytes());
        }
        bytes[0x2302..0x230a].copy_from_slice(b"ReadFile");
        assert_eq!(imports(&bytes).unwrap().len(), 5);
        assert!(check(&bytes).is_err());
        bytes[0x2302..0x230a].copy_from_slice(b"WaitFile");
        assert!(imports(&bytes).unwrap_err().contains("WaitFile"));
        bytes[0x2000..0x2004].fill(0xff);
        assert!(imports(&bytes).is_err());
        for len in 0..bytes.len() {
            assert!(imports(&bytes[..len]).is_err());
        }
        let pe = formats::tests::pe();
        assert_eq!(check(&pe).unwrap_err(), "unsupported machine: x86");
    }
}
