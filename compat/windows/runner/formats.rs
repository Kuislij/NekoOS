//! Bounded identification only. A matching file header never permits execution.
#[cfg(feature = "planner")]
use std::io::Cursor;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Kind {
    pub format: &'static str,
    pub machine: &'static str,
}

fn kind(format: &'static str, machine: &'static str) -> Kind {
    Kind { format, machine }
}

fn word(bytes: &[u8], index: usize) -> Option<u16> {
    Some(u16::from_le_bytes(
        bytes.get(index..index + 2)?.try_into().ok()?,
    ))
}

fn dword(bytes: &[u8], index: usize) -> Option<usize> {
    Some(u32::from_le_bytes(bytes.get(index..index + 4)?.try_into().ok()?) as usize)
}

// Windows/OLE: opening the database reads the summary stream and table metadata.
// No package queries, installer actions, COM objects or temporary files.
#[cfg(feature = "planner")]
fn database(bytes: &[u8]) -> Option<Kind> {
    let package = msi::Package::open(Cursor::new(bytes)).ok()?;
    if package.package_type() != msi::PackageType::Installer || !package.has_table("Property") {
        return None;
    }
    let arch = match package.summary_info().arch().unwrap_or("") {
        "Intel" => "x86",
        "x64" => "x64",
        "Intel64" => "ia64",
        "Arm" => "arm",
        "Arm64" => "arm64",
        _ => "unknown",
    };
    Some(kind("msi", arch))
}

fn executable(bytes: &[u8]) -> Option<Kind> {
    let offset = dword(bytes, 60)?;
    if word(bytes, 24)? < 0x40 && word(bytes, 4)? > 0 {
        let pages = usize::from(word(bytes, 4)?);
        let last = usize::from(word(bytes, 2)?);
        let size = (pages - 1) * 512 + if last == 0 { 512 } else { last };
        return (last <= 511 && size <= bytes.len() && size >= 64)
            .then(|| kind("dos-mz", "x86-16"));
    }
    if offset < 64 || offset > 1024 * 1024 {
        return None;
    }
    let header = bytes.get(offset..)?;
    if header.starts_with(b"NE") && header.len() >= 64 {
        return Some(match header[54] {
            2 | 4 => kind("win16-ne", "x86-16"),
            _ => kind("ne", "unknown"),
        });
    }
    if !header.starts_with(b"PE\0\0") {
        return None;
    }

    let count = usize::from(word(header, 6)?);
    let opt_size = usize::from(word(header, 20)?);
    let flags = word(header, 22)?;
    if !(1..=96).contains(&count) || flags & 2 == 0 {
        return None;
    }
    let optional = header.get(24..24 + opt_size)?;
    let sections = header.get(24 + opt_size..24 + opt_size + count * 40)?;
    let (machine, directory) = match (word(header, 4)?, word(optional, 0)?) {
        (0x14c, 0x10b) => ("x86", 96),
        (0x8664, 0x20b) => ("x64", 112),
        (0xaa64, 0x20b) => ("arm64", 112),
        (0x200, 0x20b) => ("ia64", 112),
        _ => return None,
    };
    let directories = dword(optional, directory - 4)?;
    if directories > (opt_size - directory) / 8 {
        return None;
    }
    let header_size = dword(optional, 60)?;
    if header_size < offset + 24 + opt_size + sections.len() || header_size > bytes.len() {
        return None;
    }
    let mut has_data = false;
    for section in sections.chunks_exact(40) {
        let size = dword(section, 16)?;
        let start = dword(section, 20)?;
        if size > 0 {
            if start < header_size || start.checked_add(size)? > bytes.len() {
                return None;
            }
            has_data = true;
        }
    }
    if !has_data {
        return None;
    }
    let managed = directories > 14 && dword(optional, directory + 14 * 8)? != 0;
    let format = if flags & 0x2000 != 0 {
        "pe-dll"
    } else if managed {
        "pe-clr"
    } else {
        match word(optional, 68)? {
            2 => "pe-gui",
            3 => "pe-console",
            _ => "pe-other",
        }
    };
    Some(kind(format, machine))
}

pub fn identify(bytes: &[u8]) -> Kind {
    let result = if bytes.starts_with(b"MZ") {
        executable(bytes)
    } else if bytes.starts_with(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") {
        #[cfg(feature = "planner")]
        {
            database(bytes)
        }
        #[cfg(not(feature = "planner"))]
        {
            // The console-only experiment must not depend on the MSI parser.
            None
        }
    } else {
        return kind("unknown", "unknown");
    };
    result.unwrap_or(kind("invalid", "unknown"))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub(crate) fn pe() -> Vec<u8> {
        let mut bytes = vec![0u8; 1024];
        bytes[..2].copy_from_slice(b"MZ");
        bytes[24] = 64;
        bytes[60] = 0x80;
        bytes[128..132].copy_from_slice(b"PE\0\0");
        for (off, value) in [
            (132, 0x14cu16),
            (134, 1),
            (148, 224),
            (150, 2),
            (152, 0x10b),
            (212, 512),
            (220, 2),
            (244, 16),
            (392, 512),
            (396, 512),
        ] {
            bytes[off..off + 2].copy_from_slice(&value.to_le_bytes());
        }
        bytes
    }

    #[test]
    fn bounded_section_and_directory_checks() {
        let mut bytes = pe();
        assert_eq!(identify(&bytes), kind("pe-gui", "x86"));
        for n in 2..bytes.len() {
            assert_eq!(identify(&bytes[..n]).format, "invalid");
        }
        bytes[152 + 96 + 14 * 8] = 4;
        assert_eq!(identify(&bytes).format, "pe-clr");
        bytes[151] = 0x20;
        assert_eq!(identify(&bytes).format, "pe-dll");
        for pos in [60, 132, 134, 148, 152, 212, 244, 392, 396] {
            let mut broken = pe();
            broken[pos..pos + 2].fill(0xff);
            assert_eq!(identify(&broken).format, "invalid");
        }
    }

    #[test]
    fn formats_are_never_guessed_from_a_suffix() {
        let mut bytes = vec![0; 128];
        bytes[..2].copy_from_slice(b"MZ");
        bytes[4] = 1;
        bytes[2] = 128;
        assert_eq!(identify(&bytes).format, "dos-mz");
        bytes[24] = 64;
        bytes[60] = 64;
        bytes[64..66].copy_from_slice(b"NE");
        bytes[64 + 54] = 2;
        assert_eq!(identify(&bytes).format, "win16-ne");
        bytes[64 + 54] = 1;
        assert_eq!(identify(&bytes).format, "ne");
        assert_eq!(identify(b"Setup.exe").format, "unknown");
        assert_eq!(
            identify(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1").format,
            "invalid"
        );
    }
}
