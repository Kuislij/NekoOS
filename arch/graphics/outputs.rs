//! A DRM connector's owner can differ from both boot_vga and the render device.
//! Read cached connector state only. No modeset, detection request, EDID or serial.
use super::{driver, id, number, read};
use std::fs;
use std::path::Path;

const LIMIT: usize = 64;

fn family(port: &str) -> &'static str {
    match port.split('-').next() {
        Some("eDP" | "LVDS" | "DSI") => "panel",
        Some("HDMI") => "hdmi",
        Some("DP") => "dp",
        Some("DVI") => "dvi",
        Some("VGA") => "vga",
        Some("Virtual") => "virtual",
        _ => "other",
    }
}

fn row(root: &Path, path: &Path, card: &str, port: &str) -> Option<String> {
    let node = path.canonicalize().ok()?;
    let drm = root.join("sys/class/drm").join(card).canonicalize().ok()?;
    if node.parent()? != drm || node.file_name()? != path.file_name()? {
        return None;
    }
    // A virtio card may expose the PCI transport itself (Linux 7.2.7)
    // or the virtio child. Never infer ownership from a parent PCI bridge.
    let device = drm.join("device").canonicalize().ok()?;
    if drm.parent()?.parent()? != device {
        return None;
    }
    let pci = if device.file_name()?.to_str()?.starts_with("virtio") {
        device.parent()?
    } else {
        &device
    };
    let bus = root.join("sys/bus/pci/devices").join(pci.file_name()?);
    if bus.canonicalize().ok()? != pci || number(pci, "class")? >> 16 != 3 {
        return None;
    }
    let vendor = id(pci, "vendor")?;
    let model = id(pci, "device")?;
    let (owner, _) = driver(pci);
    if owner == "-" || (device != pci && owner != super::leaf(&device.join("driver"))) {
        return None;
    }
    let state = match (
        read(&node.join("enabled")).as_str(),
        read(&node.join("dpms")).as_str(),
    ) {
        ("enabled", "On") => "active",
        ("disabled", _) | ("enabled", "Off" | "Standby" | "Suspend") => "off",
        _ => return None,
    };
    Some(format!(
        "port\t{vendor:04x}:{model:04x}\t{owner}\t{}\t{state}",
        family(port)
    ))
}

fn scan(root: &Path) -> Option<Vec<String>> {
    let mut ports = Vec::new();
    let mut seen = 0;
    for entry in fs::read_dir(root.join("sys/class/drm")).ok()? {
        let entry = entry.ok()?;
        let name = entry.file_name();
        let Some((card, port)) = name.to_str()?.split_once('-') else {
            continue;
        };
        if !card
            .strip_prefix("card")
            .is_some_and(|n| n.parse::<u32>().is_ok())
        {
            continue;
        }
        seen += 1;
        if seen > LIMIT {
            return None;
        }
        let path = entry.path();
        match read(&path.join("status")).as_str() {
            "connected" => ports.push(row(root, &path, card, port)?),
            "disconnected" if read(&path.join("enabled")) == "disabled" => (),
            _ => return None,
        }
    }
    ports.sort();
    (seen != 0).then_some(ports)
}

pub(super) fn inventory(root: &Path) -> Vec<String> {
    match scan(root) {
        Some(mut rows) => {
            rows.insert(0, "outputs1\ttrue".into());
            rows
        }
        None => vec!["outputs1\tfalse".into()],
    }
}
