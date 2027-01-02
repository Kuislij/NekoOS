//! Optional Linux NVML telemetry for the process drawing the scene. The
//! application never opens a control device, changes a power limit or exports
//! another process's readings, the bus address, PID or GPU UUID.
use super::super::{leaf, number};
use super::gpu::Adapter;
use super::sdl::{Handle, Library, Text};
use super::usage::valid_bus;
use std::ffi::CString;
use std::fs;
use std::mem::transmute;
use std::path::Path;
use std::ptr;
use std::time::{SystemTime, UNIX_EPOCH};

const VENDOR: u16 = 0x10de;
const NOT_FOUND: i32 = 6;
#[cfg(target_pointer_width = "64")]
const LIB: &[u8] = b"/usr/lib/libnvidia-ml.so.1\0";
#[cfg(target_pointer_width = "32")]
const LIB: &[u8] = b"/usr/lib32/libnvidia-ml.so.1\0";

// Public nvmlProcessUtilizationSample_t ABI. Keep the platform's C alignment
// for the 64-bit timestamp, including on i686.
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Sample {
    process: u32,
    time: u64,
    sm: u32,
    memory: u32,
    encoder: u32,
    decoder: u32,
}

fn positive(samples: &[Sample], process: u32, start: u64, end: u64) -> Option<u32> {
    if process == 0 || end.checked_sub(start)? > 5_000_000 {
        return None;
    }
    samples
        .iter()
        .filter(|s| {
            s.process == process && start < s.time && s.time <= end && (1..=100).contains(&s.sm)
        })
        .map(|s| s.sm)
        .max()
}

fn clock() -> Option<u64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .ok()?
        .as_micros()
        .try_into()
        .ok()
}

// Only accept a single unambiguous display device with a bound NVIDIA driver.
// PCI addresses originate in sysfs, never in the JSON report or environment.
fn card(root: &Path, requested: Option<u16>) -> Option<(CString, u16)> {
    let mut found = None;
    for entry in fs::read_dir(root).ok()? {
        let path = entry.ok()?.path();
        if number(&path, "vendor") != Some(VENDOR.into())
            || !number(&path, "class").is_some_and(|c| c >> 16 == 3)
            || leaf(&path.join("driver")) != "nvidia"
        {
            continue;
        }
        let device = u16::try_from(number(&path, "device")?).ok()?;
        if requested.is_some_and(|id| id != device) {
            continue;
        }
        let bus = path.file_name()?.to_str()?;
        if !valid_bus(bus) || device == 0 || device == u16::MAX || found.is_some() {
            return None;
        }
        found = Some((CString::new(bus).ok()?, device));
    }
    found
}

// Match the current GL context's only device, not the first visible GPU.
// No fallback to a renderer name if either API omits this information.
fn same_device(raw: &[u8], id: &[u8; 16]) -> bool {
    if raw.len() < 41 || raw.get(..4) != Some(b"GPU-") || raw[40] != 0 || *id == [0; 16] {
        return false;
    }
    let mut pos = 4;
    for (index, byte) in id.iter().enumerate() {
        if matches!(index, 4 | 6 | 8 | 10) {
            if raw[pos] != b'-' {
                return false;
            }
            pos += 1;
        }
        let digit = |n: usize| char::from(raw[pos + n]).to_digit(16);
        if digit(0).zip(digit(1)).map(|(a, b)| (a * 16 + b) as u8) != Some(*byte) {
            return false;
        }
        pos += 2;
    }
    true
}

type Utilization = unsafe extern "C" fn(Handle, *mut Sample, *mut u32, u64) -> i32;

pub struct Monitor {
    _lib: Library,
    shutdown: unsafe extern "C" fn() -> i32,
    utilization: Utilization,
    device: Handle,
    pub pci: (u16, u16),
    start: u64,
}

impl Drop for Monitor {
    fn drop(&mut self) {
        unsafe {
            (self.shutdown)();
        }
    }
}

impl Monitor {
    pub fn open(adapter: &Adapter) -> Option<Self> {
        let target = match (adapter.class, adapter.pci, adapter.gl_device.as_ref()) {
            ("accelerated" | "discrete", Some((VENDOR, device)), None) => Some(device),
            ("unknown", None, Some(_)) => None,
            _ => return None,
        };
        let (bus, device) = card(Path::new("/sys/bus/pci/devices"), target)?;
        let lib = Library::load(LIB)?;
        // Load all required entry points before init. Every successful init,
        // including a later lookup failure, is paired with shutdown on drop.
        unsafe {
            let init =
                transmute::<Handle, unsafe extern "C" fn() -> i32>(lib.symbol(b"nvmlInit_v2\0")?);
            let shutdown =
                transmute::<Handle, unsafe extern "C" fn() -> i32>(lib.symbol(b"nvmlShutdown\0")?);
            let by_pci = transmute::<Handle, unsafe extern "C" fn(Text, *mut Handle) -> i32>(
                lib.symbol(b"nvmlDeviceGetHandleByPciBusId_v2\0")?,
            );
            let uuid = transmute::<Handle, unsafe extern "C" fn(Handle, *mut u8, u32) -> i32>(
                lib.symbol(b"nvmlDeviceGetUUID\0")?,
            );
            let utilization =
                transmute::<Handle, Utilization>(lib.symbol(b"nvmlDeviceGetProcessUtilization\0")?);
            if init() != 0 {
                return None;
            }
            let mut monitor = Self {
                _lib: lib,
                device: ptr::null_mut(),
                shutdown,
                utilization,
                pci: (VENDOR, device),
                start: 0,
            };
            if by_pci(bus.as_ptr(), &mut monitor.device) != 0 || monitor.device.is_null() {
                return None;
            }
            if let Some(id) = adapter.gl_device.as_ref() {
                let mut value = [0u8; 96];
                if uuid(monitor.device, value.as_mut_ptr(), value.len() as u32) != 0
                    || !same_device(&value, id)
                {
                    return None;
                }
            }
            monitor.start = clock()?;
            Some(monitor)
        }
    }

    /// An error or unsupported counters end the optional observation. A missing
    /// sample can be retried while the same process keeps drawing.
    pub fn read(&self) -> Result<Option<u32>, ()> {
        self.read_pid(std::process::id())
    }

    /// The caller checks that the same local X11 client owns the focused
    /// window at both samples. Never wake an unused card just to query it.
    #[cfg(target_pointer_width = "64")]
    pub(super) fn for_window() -> Option<Self> {
        let (_, id) = card(Path::new("/sys/bus/pci/devices"), None)?;
        Self::open(&Adapter {
            class: "discrete",
            pci: Some((VENDOR, id)),
            gl_device: None,
            name: String::new(),
            version: String::new(),
        })
    }

    pub(super) fn read_pid(&self, pid: u32) -> Result<Option<u32>, ()> {
        let mut rows = vec![Sample::default(); 512];
        let mut count = rows.len() as u32;
        let status =
            unsafe { (self.utilization)(self.device, rows.as_mut_ptr(), &mut count, self.start) };
        match status {
            NOT_FOUND => Ok(None),
            0 if count as usize <= rows.len() => Ok(positive(
                &rows[..count as usize],
                pid,
                self.start,
                clock().ok_or(())?,
            )),
            _ => Err(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_recent_graphics_or_compute_for_this_pid() {
        let valid = Sample {
            process: 8,
            time: 70,
            sm: 3,
            ..Sample::default()
        };
        let others = [
            Sample {
                process: 11,
                sm: 98,
                ..valid
            },
            Sample { time: 60, ..valid },
            Sample { time: 81, ..valid },
            Sample {
                sm: 0,
                encoder: 90,
                decoder: 90,
                memory: 90,
                ..valid
            },
            Sample {
                sm: u32::MAX,
                ..valid
            },
            Sample { sm: 101, ..valid },
        ];
        assert_eq!(positive(&others, 8, 60, 80), None);
        assert_eq!(positive(&[valid, others[0]], 8, 60, 80), Some(3));
        assert_eq!(positive(&[valid], 8, 60, 9_000_000), None);
        assert_eq!(positive(&[valid], 8, 80, 60), None);
        assert_eq!(
            std::mem::size_of::<Sample>(),
            if usize::BITS == 64 { 32 } else { 28 }
        );
    }

    #[test]
    fn gl_uuid_must_match_the_bound_device_byte_for_byte() {
        let id = [1u8, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16];
        let mut value = *b"GPU-01020304-0506-0708-090A-0b0c0d0e0f10\0";
        assert!(same_device(&value, &id));
        assert!(!same_device(&value[..40], &id));
        for n in 0..value.len() {
            let old = value[n];
            value[n] = b'?';
            assert!(!same_device(&value, &id));
            value[n] = old;
        }
        assert!(!same_device(
            b"GPU-00000000-0000-0000-0000-000000000000\0",
            &[0; 16]
        ));
    }

    #[test]
    fn never_guess_device_zero_or_choose_a_duplicate() {
        let root = std::env::temp_dir().join(format!("neko-sample-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let create = |name: &str, driver: &str| {
            let p = root.join(name);
            fs::create_dir(&p).unwrap();
            fs::write(p.join("vendor"), "0x10de").unwrap();
            fs::write(p.join("device"), "0x25a2").unwrap();
            fs::write(p.join("class"), "0x030200").unwrap();
            std::os::unix::fs::symlink(driver, p.join("driver")).unwrap();
        };
        create("0000:01:00.0", "nouveau");
        assert!(card(&root, None).is_none());
        create("0000:02:00.0", "nvidia");
        assert_eq!(card(&root, None).unwrap().1, 0x25a2);
        assert!(card(&root, Some(0x24ab)).is_none());
        create("0000:03:00.0", "nvidia");
        assert!(card(&root, Some(0x25a2)).is_none());
        fs::remove_dir_all(&root).unwrap();
    }
}
