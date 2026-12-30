//! Match per-client DRM engine time before and after the same frame sequence.
//! Never emit bus coordinates, descriptor numbers, process IDs or client IDs.
use super::super::{number, read};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd)]
struct Engine {
    bus: String,
    driver: String,
    client: u64,
    name: String,
}

pub(super) fn valid_bus(s: &str) -> bool {
    s.len() == 12
        && s.bytes().enumerate().all(|(i, c)| match i {
            4 | 7 => c == b':',
            10 => c == b'.',
            11 => (b'0'..=b'7').contains(&c),
            _ => c.is_ascii_hexdigit(),
        })
}

fn parse(data: &str) -> Option<(Engine, u64)> {
    let mut fields = BTreeMap::new();
    for line in data.lines() {
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        if key.starts_with("drm-") && fields.insert(key, value.trim()).is_some() {
            return None;
        }
    }
    let bus = fields.get("drm-pdev")?.to_string();
    let driver = fields.get("drm-driver")?.to_string();
    if !valid_bus(&bus)
        || driver.is_empty()
        || driver.len() > 48
        || !driver
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c))
    {
        return None;
    }
    let client = fields.get("drm-client-id")?.parse().ok()?;
    // Ignore copy, video, compute, capacity and memory counters.
    for name in ["render", "gfx", "3d", "graphics", "rcs0"] {
        if let Some(value) = fields.get(format!("drm-engine-{name}").as_str()) {
            let time = value.strip_suffix(" ns")?.trim().parse().ok()?;
            return Some((
                Engine {
                    bus,
                    driver,
                    client,
                    name: name.into(),
                },
                time,
            ));
        }
    }
    None
}

#[derive(Default)]
pub struct Sample(BTreeMap<Engine, u64>);

impl Sample {
    fn add(&mut self, data: &str) {
        if let Some((key, time)) = parse(data) {
            // A duplicated fd for one DRM client must count once.
            self.0
                .entry(key)
                .and_modify(|t| *t = time.max(*t))
                .or_insert(time);
        }
    }
    pub fn take() -> Self {
        let mut sample = Self::default();
        if let Ok(files) = fs::read_dir("/proc/self/fdinfo") {
            for file in files.flatten() {
                sample.add(&read(&file.path()));
            }
        }
        sample
    }
    pub fn matched(&self, after: &Self, pci: Option<(u16, u16)>) -> Option<(String, u64)> {
        self.match_at(after, pci, Path::new("/sys/bus/pci/devices"))
    }
    fn match_at(
        &self,
        after: &Self,
        pci: Option<(u16, u16)>,
        root: &Path,
    ) -> Option<(String, u64)> {
        let (vendor, device) = pci?;
        let mut activity = 0u64;
        let mut cards = BTreeSet::new();
        for (engine, first) in &self.0 {
            let Some(last) = after.0.get(engine) else {
                continue;
            };
            if last <= first {
                continue;
            }
            let path = root.join(&engine.bus);
            if number(&path, "vendor") == Some(vendor.into())
                && number(&path, "device") == Some(device.into())
                && number(&path, "class").is_some_and(|class| class >> 16 == 3)
            {
                activity = activity.checked_add(last - first)?;
                cards.insert((&engine.bus, &engine.driver));
            }
        }
        if cards.len() != 1 || activity == 0 {
            return None;
        }
        Some((cards.first()?.1.clone(), activity))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    const EXAMPLE:&str="drm-driver:\ti915\ndrm-pdev:\t0000:01:00.0\ndrm-client-id:\t4\ndrm-engine-render:\t10500 ns\ndrm-engine-copy:\t700 ns\n";
    #[test]
    fn ignore_other_counters_and_untrusted_coordinates() {
        assert_eq!(parse(EXAMPLE).unwrap().1, 10500);
        for bad in [
            EXAMPLE.replace("0000:01:00.0", "../../../../"),
            EXAMPLE.replace("render", "video"),
            EXAMPLE.replace("10500 ns", "10 us"),
            EXAMPLE.replace("drm-client-id:", "client:"),
            EXAMPLE.to_owned() + "drm-client-id: 5\n",
        ] {
            assert!(parse(&bad).is_none())
        }
    }
    #[test]
    fn require_same_client_device_and_graphics_counter() {
        let path = std::env::temp_dir().join(format!(
            "neko-render-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::create_dir(&path).unwrap();
        let card = path.join("0000:01:00.0");
        fs::create_dir(&card).unwrap();
        for (field, val) in [
            ("class", "0x030000"),
            ("device", "0x9a68"),
            ("vendor", "0x8086"),
        ] {
            fs::write(card.join(field), val).unwrap()
        }
        let mut first = Sample::default();
        first.add(EXAMPLE);
        let id = Some((0x8086, 0x9a68));
        for (change, result) in [
            (
                EXAMPLE.replace("10500", "11500"),
                Some(("i915".into(), 1000)),
            ),
            (EXAMPLE.replace("10500", "1050"), None),
            (EXAMPLE.replace("700", "900"), None),
            (
                EXAMPLE
                    .replace("10500", "11500")
                    .replace("id:\t4", "id:\t9"),
                None,
            ),
        ] {
            let mut last = Sample::default();
            last.add(&change);
            last.add(&change);
            assert_eq!(first.match_at(&last, id, &path), result);
            assert_eq!(first.match_at(&last, Some((0x10de, 0x25a2)), &path), None);
        }
        for f in ["class", "device", "vendor"] {
            fs::remove_file(card.join(f)).unwrap()
        }
        fs::remove_dir(card).unwrap();
        fs::remove_dir(path).unwrap()
    }
}
