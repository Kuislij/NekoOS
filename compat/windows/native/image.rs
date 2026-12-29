//! File-backed execution of two audited, page-aligned test programs only.
//! No path to arbitrary PE files, relocation, code generation, DLL loading
//! or globally registered handler. See docs/windows-native.md for limits.
use crate::sealed::{APPEND, PAGE, UPPER, View};
use crate::{formats, win32};
use sha2::{Digest, Sha256};
use std::fs::File;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Fixture {
    Stream,
    Document,
}

impl Fixture {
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
    pub view: View,
}

impl Image {
    pub fn open(file: &File, contents: &[u8]) -> Result<Self, String> {
        let (fixture, table) = check(contents)?;
        Ok(Self {
            fixture,
            view: View::open(file, contents, &table)?,
        })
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
