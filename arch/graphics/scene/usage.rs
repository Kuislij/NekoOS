//! Match per-client DRM engine time before and after the same frame sequence.
//! Never emit bus coordinates, descriptor numbers, process IDs or client IDs.
use super::super::{leaf, number, read};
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

/// Nanoseconds and GPU-clock ticks have different units. An Xe sample
/// always keeps busy, timestamp and capacity from a single fdinfo read.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub(super) enum Counter {
    Time(u64),
    Xe {
        total: u64,
        busy: u64,
        capacity: u32,
    },
}

impl Counter {
    fn delta(self, previous: Self) -> Option<Self> {
        match (self, previous) {
            (Self::Time(end), Self::Time(start)) if end > start => Some(Self::Time(end - start)),
            (
                Self::Xe {
                    total,
                    busy,
                    capacity,
                },
                Self::Xe {
                    total: t,
                    busy: b,
                    capacity: c,
                },
            ) if capacity == c && total > t && busy > b => {
                let elapsed = total - t;
                let active = busy - b;
                (u128::from(active) <= u128::from(elapsed) * u128::from(capacity)).then_some(
                    Self::Xe {
                        total: elapsed,
                        busy: active,
                        capacity,
                    },
                )
            }
            _ => None,
        }
    }
}

fn parse(data: &str) -> Option<(Engine, Counter)> {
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
    // Linux xe_drm_client.c accounts the RCS class in GPU cycles. Ignore
    // CCS, BCS and video classes even when they are the only active engines.
    if driver == "xe"
        && (fields.contains_key("drm-cycles-rcs") || fields.contains_key("drm-total-cycles-rcs"))
    {
        if ["render", "gfx", "3d", "graphics", "rcs", "rcs0"]
            .iter()
            .any(|name| fields.contains_key(format!("drm-engine-{name}").as_str()))
        {
            return None;
        }
        let busy = fields.get("drm-cycles-rcs")?.parse().ok()?;
        let total = fields.get("drm-total-cycles-rcs")?.parse().ok()?;
        let capacity = fields
            .get("drm-engine-capacity-rcs")
            .unwrap_or(&"1")
            .parse()
            .ok()?;
        if capacity == 0 {
            return None;
        }
        return Some((
            Engine {
                bus,
                driver,
                client,
                name: "rcs".into(),
            },
            Counter::Xe {
                total,
                busy,
                capacity,
            },
        ));
    }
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
                Counter::Time(time),
            ));
        }
    }
    None
}

#[derive(Default)]
pub struct Sample(BTreeMap<Engine, Counter>);

impl Sample {
    pub(super) fn add(&mut self, data: &str) {
        if let Some((key, count)) = parse(data) {
            // A duplicated fd for one DRM client must count once.
            self.0
                .entry(key)
                .and_modify(|t| *t = count.max(*t))
                .or_insert(count);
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
    /// A window has no in-process renderer query. Attribute activity only
    /// if every advancing graphics counter points to one known device.
    #[cfg(target_pointer_width = "64")]
    pub(super) fn active_device(
        &self,
        after: &Self,
        root: &Path,
    ) -> Result<Option<((u16, u16), String, Counter)>, ()> {
        let mut active = BTreeSet::new();
        for (engine, first) in &self.0 {
            if after
                .0
                .get(engine)
                .and_then(|last| last.delta(*first))
                .is_some()
            {
                active.insert((&engine.bus, &engine.driver));
            }
        }
        if active.is_empty() {
            return Ok(None);
        }
        if active.len() != 1 {
            return Err(());
        }
        let (bus, driver) = *active.first().ok_or(())?;
        let path = root.join(bus);
        let id = |name| {
            number(&path, name)
                .and_then(|raw| u16::try_from(raw).ok())
                .filter(|value| *value != 0 && *value != u16::MAX)
                .ok_or(())
        };
        let pci = (id("vendor")?, id("device")?);
        let kernel = leaf(&path.join("driver"));
        if !matches!(
            (pci.0, kernel.as_str(), driver.as_str()),
            (0x8086, "i915", "i915")
                | (0x8086, "xe", "xe")
                | (0x1002, "amdgpu", "amdgpu")
                | (0x10de, "nouveau", "nouveau")
                | (0x10de, "nvidia", "nvidia" | "nvidia-drm")
        ) {
            return Err(());
        }
        let (_, counter) = self.match_at(after, Some(pci), root).ok_or(())?;
        Ok(Some((pci, kernel, counter)))
    }
    pub(super) fn matched(
        &self,
        after: &Self,
        pci: Option<(u16, u16)>,
    ) -> Option<(String, Counter)> {
        self.match_at(after, pci, Path::new("/sys/bus/pci/devices"))
    }
    fn match_at(
        &self,
        after: &Self,
        pci: Option<(u16, u16)>,
        root: &Path,
    ) -> Option<(String, Counter)> {
        let (vendor, device) = pci?;
        let mut activity = 0u64;
        let mut cycles = None;
        let mut most = 0;
        let mut cards = BTreeSet::new();
        for (engine, first) in &self.0 {
            let Some(last) = after.0.get(engine) else {
                continue;
            };
            let Some(delta) = last.delta(*first) else {
                continue;
            };
            let path = root.join(&engine.bus);
            if number(&path, "vendor") == Some(vendor.into())
                && number(&path, "device") == Some(device.into())
                && number(&path, "class").is_some_and(|class| class >> 16 == 3)
            {
                match delta {
                    Counter::Time(time) => activity = activity.checked_add(time)?,
                    Counter::Xe { busy, .. } => {
                        if vendor != 0x8086 || leaf(&path.join("driver")) != "xe" {
                            return None;
                        }
                        // Different clients need not share an interval. Keep the
                        // most active one and its own denominator, never their sum.
                        if busy > most {
                            cycles = Some(delta);
                            most = busy;
                        }
                    }
                }
                cards.insert((&engine.bus, &engine.driver));
            }
        }
        if cards.len() != 1 || (cycles.is_some() && activity != 0) {
            return None;
        }
        Some((
            cards.first()?.1.clone(),
            cycles.unwrap_or(Counter::Time(activity)),
        ))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    const EXAMPLE:&str="drm-driver:\ti915\ndrm-pdev:\t0000:01:00.0\ndrm-client-id:\t4\ndrm-engine-render:\t10500 ns\ndrm-engine-copy:\t700 ns\n";
    #[test]
    fn ignore_other_counters_and_untrusted_coordinates() {
        assert_eq!(parse(EXAMPLE).unwrap().1, Counter::Time(10500));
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
                Some(("i915".into(), Counter::Time(1000))),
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

    fn xe(busy: u64, total: u64) -> String {
        format!(
            "drm-driver:\txe\ndrm-pdev:\t0000:01:00.0\ndrm-client-id:\t4\n\
                 drm-cycles-rcs:\t{busy}\ndrm-total-cycles-rcs:\t{total}\n"
        )
    }

    #[test]
    fn xe_only_accepts_a_pair_of_render_counters() {
        let good = xe(28257900, 7655183225);
        assert_eq!(
            parse(&good).unwrap().1,
            Counter::Xe {
                total: 7655183225,
                busy: 28257900,
                capacity: 1
            }
        );
        for bad in [
            good.replace("-rcs", "-ccs"),
            good.replace("-rcs", "-vcs"),
            good.replace("-rcs", "-bcs"),
            good.replace("xe", "i915"),
            good.replace("drm-total-cycles-rcs", "drm-total-cycles-ccs"),
            good.replace("drm-cycles-rcs", "drm-cycles-bcs"),
            good.replace("28257900", "28257900 ns"),
            good.replace("28257900", "-1"),
            good.replace("28257900", "18446744073709551616"),
            good.clone() + "drm-cycles-rcs: 1\n",
            good.clone() + "drm-engine-render: 100 ns\n",
            good.clone() + "drm-engine-capacity-rcs: 0\n",
            good.clone() + "drm-engine-capacity-rcs: 1.5\n",
        ] {
            assert!(parse(&bad).is_none());
        }
    }

    #[test]
    fn xe_consistent_active_client_and_bound_device() {
        use std::os::unix::fs::symlink;
        let root = std::env::temp_dir().join(format!(
            "neko-xe-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::create_dir(&root).unwrap();
        let card = root.join("0000:01:00.0");
        fs::create_dir(&card).unwrap();
        for (field, val) in [
            ("class", "0x030000"),
            ("vendor", "0x8086"),
            ("device", "0x56a0"),
        ] {
            fs::write(card.join(field), val).unwrap();
        }
        let id = Some((0x8086, 0x56a0));
        let one = xe(100, 800);
        let two = xe(108, 815);
        let mut first = Sample::default();
        first.add(&one);
        let mut last = Sample::default();
        last.add(&two);
        assert_eq!(first.match_at(&last, id, &root), None);
        #[cfg(target_pointer_width = "64")]
        assert!(first.active_device(&last, &root).is_err());
        symlink("../../drivers/xe", card.join("driver")).unwrap();
        let expected = Some((
            "xe".to_string(),
            Counter::Xe {
                busy: 8,
                total: 15,
                capacity: 1,
            },
        ));
        assert_eq!(first.match_at(&last, id, &root), expected);
        #[cfg(target_pointer_width = "64")]
        {
            assert_eq!(
                first.active_device(&last, &root),
                Ok(Some((
                    id.unwrap(),
                    String::from("xe"),
                    Counter::Xe {
                        busy: 8,
                        total: 15,
                        capacity: 1
                    }
                )))
            );
            assert_eq!(first.active_device(&first, &root), Ok(None));
            let (mut a, mut b) = (Sample::default(), Sample::default());
            for bus in ["02:00.0", "01:00.0"] {
                a.add(&one.replace("01:00.0", bus));
                b.add(&two.replace("01:00.0", bus));
            }
            assert!(a.active_device(&b, &root).is_err());
        }
        last.add(&two);
        last.add(&xe(102, 804));
        assert_eq!(first.match_at(&last, id, &root), expected);
        assert_eq!(first.match_at(&last, Some((0x8086, 0x9a68)), &root), None);
        assert_eq!(first.match_at(&last, None, &root), None);
        let capacity = "drm-engine-capacity-rcs: 2\n";
        for bad in [
            xe(100, 900) + "drm-cycles-bcs: 300\n",
            xe(110, 800),
            xe(99, 900),
            xe(101, 799),
            xe(116, 815),
            two.replace("id:\t4", "id:\t5"),
            two.replace("01:00.0", "02:00.0"),
            two.clone() + capacity,
        ] {
            let mut end = Sample::default();
            end.add(&bad);
            assert_eq!(first.match_at(&end, id, &root), None);
        }
        // Never combine busy and total taken from different clients.
        first.add(&xe(20, 200).replace("id:\t4", "id:\t5"));
        last.add(&xe(23, 400).replace("id:\t4", "id:\t5"));
        assert_eq!(first.match_at(&last, id, &root), expected);
        let mut a = Sample::default();
        a.add(&(one + capacity));
        let mut b = Sample::default();
        b.add(&(xe(130, 815) + capacity));
        assert_eq!(
            a.match_at(&b, id, &root),
            Some((
                "xe".into(),
                Counter::Xe {
                    busy: 30,
                    total: 15,
                    capacity: 2
                }
            ))
        );
        for f in ["driver", "class", "device", "vendor"] {
            fs::remove_file(card.join(f)).unwrap();
        }
        fs::remove_dir(card).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
