//! Read only bounded metadata for the focused local X11 client. Never
//! return command lines, environment data, PIDs, file names or X11 IDs.
use super::super::{usage::Sample, Checked};
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

extern "C" {
    fn getuid() -> u32;
    fn geteuid() -> u32;
}

const LIMIT: u64 = 512 * 1024;
const SELECTORS: [(&[u8], &[u8]); 3] = [
    (b"__NV_PRIME_RENDER_OFFLOAD", b"1"),
    (b"__GLX_VENDOR_LIBRARY_NAME", b"nvidia"),
    (b"__VK_LAYER_NV_optimus", b"NVIDIA_only"),
];

/// SteamAppId is a hint provided by the launcher, never an identity or permission check.
fn selectors(file: impl Read, requested: Option<&str>) -> Checked<&'static str> {
    let mut hints = [None; 3];
    let mut matched = false;
    let mut input = BufReader::new(file.take(LIMIT + 1));
    let mut entry = Vec::new();
    let mut remaining = LIMIT as usize;
    loop {
        entry.clear();
        let n = input.read_until(0, &mut entry).map_err(|_| "process")?;
        if n == 0 {
            break;
        }
        if n > remaining || entry.pop() != Some(0) {
            return Err("process");
        }
        remaining -= n;
        let Some(index) = entry.iter().position(|b| *b == b'=') else {
            continue;
        };
        let (key, value) = (&entry[..index], &entry[index + 1..]);
        if key == b"SteamAppId" {
            if let Some(expected) = requested {
                if matched || value != expected.as_bytes() {
                    return Err("appid");
                }
                matched = true;
            }
        }
        for (i, (field, want)) in SELECTORS.iter().enumerate() {
            if key == *field && hints[i].replace(value == *want).is_some() {
                return Err("process");
            }
        }
    }
    if requested.is_some() && !matched {
        return Err("appid");
    }
    Ok(match hints {
        [None, None, None] => "unset",
        [Some(true), Some(true), Some(true)] => "nvidia",
        _ => "custom",
    })
}

#[derive(PartialEq, Eq)]
pub(super) struct Client {
    path: PathBuf,
    inode: u64,
    executable: (u64, u64),
    pub request: &'static str,
}

impl Client {
    pub fn from_pid(pid: u32, requested: Option<&str>) -> Checked<Self> {
        let uid = unsafe { getuid() };
        let path = Path::new("/proc").join(pid.to_string());
        let meta = fs::metadata(&path).map_err(|_| "process")?;
        if uid == 0 || uid != unsafe { geteuid() } || uid != meta.uid() {
            return Err("owner");
        }
        let exe = fs::metadata(path.join("exe")).map_err(|_| "process")?;
        let file = File::open(path.join("environ")).map_err(|_| "process")?;
        let request = selectors(file, requested)?;
        Ok(Self {
            path,
            inode: meta.ino(),
            executable: (exe.dev(), exe.ino()),
            request,
        })
    }

    pub fn gpu(&self) -> Checked<(Sample, bool)> {
        let mut sample = Sample::default();
        let mut nvidia = false;
        let mut count = 0;
        for (i, entry) in fs::read_dir(self.path.join("fd"))
            .map_err(|_| "process")?
            .enumerate()
        {
            if i >= 8192 {
                return Err("overflow");
            }
            let entry = entry.map_err(|_| "process")?;
            let Ok(path) = fs::read_link(entry.path()) else {
                continue;
            };
            let Some(name) = path.to_str() else { continue };
            let device = |prefix| {
                name.strip_prefix(prefix)
                    .is_some_and(|id| !id.is_empty() && id.bytes().all(|n| n.is_ascii_digit()))
            };
            if device("/dev/nvidia") {
                nvidia = true;
            }
            if !device("/dev/dri/renderD") && !device("/dev/dri/card") {
                continue;
            }
            count += 1;
            if count > 256 {
                return Err("overflow");
            }
            let mut raw = String::new();
            if let Ok(file) = File::open(self.path.join("fdinfo").join(entry.file_name())) {
                if file.take(65537).read_to_string(&mut raw).is_ok() && raw.len() <= 65536 {
                    sample.add(&raw);
                }
            }
        }
        Ok((sample, nvidia))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_selectors_do_not_turn_into_card_evidence() {
        let all=b"other=do-not-export\0SteamAppId=620\0__NV_PRIME_RENDER_OFFLOAD=1\0__GLX_VENDOR_LIBRARY_NAME=nvidia\0__VK_LAYER_NV_optimus=NVIDIA_only\0";
        assert_eq!(selectors(&all[..], Some("620")), Ok("nvidia"));
        assert_eq!(selectors(&all[..], Some("621")), Err("appid"));
        assert_eq!(
            selectors(&b"SteamAppId=620\0"[..], Some("620")),
            Ok("unset")
        );
        assert_eq!(
            selectors(&b"__NV_PRIME_RENDER_OFFLOAD=1\0"[..], None),
            Ok("custom")
        );
        assert_eq!(
            selectors(&b"SteamGameId=620\0"[..], Some("620")),
            Err("appid")
        );
        assert_eq!(
            selectors(&b"SteamAppId=620\0SteamAppId=620\0"[..], Some("620")),
            Err("appid")
        );
        assert_eq!(selectors(&b"SteamAppId=620"[..], None), Err("process"));
        let mut too_big = vec![b'B'; LIMIT as usize];
        too_big.push(0);
        assert!(selectors(&too_big[..], None).is_err());
    }
}
