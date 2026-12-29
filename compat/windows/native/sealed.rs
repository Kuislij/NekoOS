//! Shared by two separate, closed QA workers. Each accepts only its own
//! reviewed MSVC binaries. Layout and entry point are fixed by their
//! full digests. Nothing here resolves a DLL or chooses a file to run.
use crate::WORKER;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs::{self, File, OpenOptions};
use std::io::Read;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

pub(super) const PAGE: usize = 4096;
pub(super) const UPPER: &str = "5915e6dae2db36156bd6d2fdc70117a0355611dc0b698593f2593897b7342529";
pub(super) const APPEND: &str = "90a30bf784981ccad9c40f189fd415df9b51e5ede681439932d69590b67ef2f5";

pub(super) const DESK: &str = "86f85f1765cce3845316e8a0bf68e3a4cef0c91079f395968b4393ed52a4d271";
pub(super) const RELAY: &str = "01b836cd4b7e5a05ab3fa684539d270ced9901b2f884d42d14f7bf811a129068";
pub(super) const GAUGE: &str = "b6e3a403a527ec0c890b4a001e161951deebdbdd2a99b0d0413f1231eebef849";

pub(super) fn confined(child: bool) -> Result<(), String> {
    let status = fs::read_to_string("/proc/self/status").map_err(|_| "missing procfs")?;
    let field = |key: &str| {
        status
            .lines()
            .find_map(|s| s.strip_prefix(key))
            .map(str::trim)
    };
    let links = fs::read_to_string("/proc/net/dev").map_err(|_| "missing network namespace")?;
    let role_ok = if child {
        WORKER == "neko-pair-qa" && std::process::id() != 1 && unsafe { libc::getppid() } == 1
    } else {
        std::process::id() == 1
    };
    if !role_ok
        || unsafe { libc::geteuid() } == 0
        || field("NoNewPrivs:") != Some("1")
        || field("CapEff:") != Some("0000000000000000")
        || field("Threads:") != Some("1")
        || !links
            .lines()
            .skip(2)
            .all(|s| s.trim_start().starts_with("lo:"))
        || Path::new("/home").exists()
        || Path::new("/usr/bin").exists()
        || Path::new("/run").exists()
    {
        return Err("requires the isolated NekoOS QA namespace".into());
    }
    Ok(())
}

pub(super) fn source(name: &str) -> Result<(File, Vec<u8>), String> {
    if !name.ends_with(".exe") || name.contains('/') || name.starts_with('.') {
        return Err("invalid sample name".into());
    }
    let mut file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(Path::new("/program").join(name))
        .map_err(|_| "missing fixture")?;
    let info = file.metadata().map_err(|_| "fixture metadata")?;
    // SAFETY: fstatvfs receives a live descriptor and writable output.
    let mut stat = std::mem::MaybeUninit::uninit();
    if unsafe { libc::fstatvfs(file.as_raw_fd(), stat.as_mut_ptr()) } != 0
        || unsafe { stat.assume_init() }.f_flag & libc::ST_RDONLY == 0
        || !info.is_file()
        || info.nlink() != 1
        || info.uid() == unsafe { libc::geteuid() }
        || info.mode() & 0o133 != 0
        || info.len() > 256 * 1024
    {
        return Err("expected a sealed foreign-owned non-executable QA file".into());
    }
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes).map_err(|_| "fixture read")?;
    if bytes.len() as u64 != info.len() {
        return Err("fixture size changed".into());
    }
    Ok((file, bytes))
}

// (file pages, .rdata page, IAT slots including internal padding,
// entry RVA, uninitialised data). The text occupies the full pages
// between the header and .rdata. No offsets come from untrusted input.
type Layout = (usize, usize, usize, usize, bool);

fn layout(worker: &str, hash: &str) -> Result<Layout, String> {
    match (worker, hash) {
        ("neko-native-qa", UPPER) => Ok((4, 2, 5, 0x1040, true)),
        ("neko-native-qa", APPEND) => Ok((5, 2, 9, 0x1210, false)),
        ("neko-pair-qa", DESK) => Ok((5, 3, 24, 0x1080, true)),
        ("neko-pair-qa", RELAY) => Ok((4, 2, 10, 0x1080, true)),
        ("neko-pair-qa", GAUGE) => Ok((4, 2, 13, 0x1000, true)),
        _ => Err("unapproved fixture SHA-256".into()),
    }
}

pub(super) struct View {
    sha256: String,
    entry: usize,
    text_len: usize,
    base: *mut u8,
    size: usize,
}
impl Drop for View {
    fn drop(&mut self) {
        // SAFETY: this object exclusively owns the complete file view.
        unsafe {
            libc::munmap(self.base.cast(), self.size);
        }
    }
}

impl View {
    pub(super) fn open(file: &File, contents: &[u8], table: &[usize]) -> Result<Self, String> {
        let sha256 = format!("{:x}", Sha256::digest(contents));
        let (pages, rdata, slots, entry, zero) = layout(WORKER, &sha256)?;
        if contents.len() != pages * PAGE || slots != table.len() {
            return Err("unexpected file or import count".into());
        }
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
            sha256,
            entry,
            text_len: (rdata - 1) * PAGE,
            base: ptr.cast(),
            size,
        };
        if unsafe { std::slice::from_raw_parts(image.base, size) } != contents {
            return Err("QA file changed".into());
        }

        // Only private non-executable pages are ever writable. These four
        // samples never raise exceptions or use .pdata. Where the linker
        // reserved .data without a file extent, zero its entire page.
        image.protect(rdata, libc::PROT_READ | libc::PROT_WRITE)?;
        image.protect(rdata + 1, libc::PROT_READ | libc::PROT_WRITE)?;
        // SAFETY: each pinned table fits in a single non-executable page.
        unsafe {
            std::ptr::copy_nonoverlapping(
                table.as_ptr(),
                image.base.add(rdata * PAGE).cast(),
                table.len(),
            );
            if zero {
                image.base.add((rdata + 1) * PAGE).write_bytes(0, PAGE);
            }
        }
        image.protect(rdata, libc::PROT_READ)?;
        for page in 1..rdata {
            image.protect(page, libc::PROT_READ | libc::PROT_EXEC)?;
        }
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

    pub(super) fn evidence(&self, file: &File) -> Result<serde_json::Value, String> {
        let maps = fs::read_to_string("/proc/self/maps").map_err(|_| "missing mapping evidence")?;
        let inode = file
            .metadata()
            .map_err(|_| "fixture metadata")?
            .ino()
            .to_string();
        let mut modules = BTreeSet::new();
        let mut found = false;
        for line in maps.lines() {
            let mut fields = line.split_whitespace();
            let range = fields.next().ok_or("missing address range")?;
            let flags = fields.next().ok_or("missing flags")?;
            if !flags.contains('x') {
                continue;
            }
            if flags.contains('w') {
                return Err("writable executable page".into());
            }
            let (from, to) = range.split_once('-').ok_or("invalid range")?;
            let start = usize::from_str_radix(from, 16).map_err(|_| "invalid mapping")?;
            let end = usize::from_str_radix(to, 16).map_err(|_| "invalid mapping")?;
            let offset = fields.next().ok_or("missing offset")?;
            let mapped_inode = fields.nth(1).ok_or("missing inode")?;
            let path = fields.next().ok_or("anonymous executable mapping")?;
            if (start..end).contains(&(self.base as usize + self.entry)) {
                if flags != "r-xp"
                    || offset != "00001000"
                    || mapped_inode != inode
                    || end - start != self.text_len
                    || start != self.base as usize + PAGE
                {
                    return Err("entry point is not in the unchanged file page".into());
                }
                modules.insert("fixture");
                found = true;
            } else {
                let module = path.rsplit('/').next().ok_or("unknown file")?;
                if !matches!(
                    module,
                    "libc.so.6"
                        | "libgcc_s.so.1"
                        | "ld-linux-x86-64.so.2"
                        | WORKER
                        | "[vdso]"
                        | "[vsyscall]"
                ) {
                    return Err("unexpected executable module".into());
                }
                modules.insert(module);
            }
        }
        if !found || !modules.contains(WORKER) {
            return Err("unconfirmed entry mapping".into());
        }
        Ok(serde_json::json!({"sha256":self.sha256,"text_offset":4096,
        "text_permissions":"r-xp","entry_in_file":true,"modules":modules,
        "pid":std::process::id(),"no_new_privs":true,"interfaces":"loopback-only"}))
    }

    pub(super) fn run(self) -> ! {
        // SAFETY: exact allowlisted .text, Win64 signatures checked against
        // the two C sources. Both probe_main(void) paths call ExitProcess.
        // The image stays mapped until the single-use worker exits.
        let entry: unsafe extern "win64" fn() -> ! =
            unsafe { std::mem::transmute(self.base.add(self.entry)) };
        unsafe { entry() }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn workers_cannot_substitute_each_others_programs() {
        for hash in [UPPER, APPEND, DESK, RELAY] {
            let original = matches!(hash, UPPER | APPEND);
            assert_eq!(layout("neko-native-qa", hash).is_ok(), original);
            assert_eq!(layout("neko-pair-qa", hash).is_ok(), !original);
            assert!(layout("other", hash).is_err());
            let (n, r, slots, entry, _) = layout(
                if original {
                    "neko-native-qa"
                } else {
                    "neko-pair-qa"
                },
                hash,
            )
            .unwrap();
            assert!(n > r + 1 && slots * 8 < PAGE && (PAGE..r * PAGE).contains(&entry));
        }
        assert!(layout(WORKER, &"0".repeat(64)).is_err());
    }
}
