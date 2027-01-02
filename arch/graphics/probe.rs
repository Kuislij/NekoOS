//! Read-only display inventory. No PCI addresses, subsystem IDs or serials leave this process.
use std::fs;
use std::path::Path;

#[cfg(target_pointer_width = "64")]
#[path = "../video/lighthouse.rs"]
mod lighthouse;
#[cfg(target_pointer_width = "64")]
mod outputs;
mod scene;

const NVIDIA: &str = include_str!("../airootfs/usr/local/lib/nekoos/graphics/nvidia.ids");
const SECURE_BOOT: &str = "efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c";

fn read(path: &Path) -> String {
    fs::read_to_string(path)
        .unwrap_or_default()
        .trim()
        .to_owned()
}

fn number(folder: &Path, field: &str) -> Option<u32> {
    let raw = read(&folder.join(field));
    u32::from_str_radix(raw.strip_prefix("0x")?, 16).ok()
}

fn word(value: &str) -> &str {
    if !value.is_empty()
        && value.len() <= 80
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._+-".contains(&c))
    {
        value
    } else {
        "-"
    }
}

fn leaf(path: &Path) -> String {
    fs::read_link(path)
        .ok()
        .and_then(|target| Some(word(target.file_name()?.to_str()?).to_owned()))
        .unwrap_or_else(|| "-".into())
}

fn driver(path: &Path) -> (String, String) {
    let link = path.join("driver");
    let mut name = leaf(&link);
    let mut module = leaf(&link.join("module"));
    // virtio-pci is the transport. Its virtio child can be driven by virtio_gpu.
    if name == "virtio-pci" {
        for entry in fs::read_dir(path).into_iter().flatten().flatten() {
            if let Some(id) = entry.file_name().to_string_lossy().strip_prefix("virtio") {
                if id.parse::<u32>().is_ok() {
                    let child = entry.path().join("driver");
                    if leaf(&child) == "virtio_gpu" {
                        name = leaf(&child);
                        module = leaf(&child.join("module"));
                        break;
                    }
                }
            }
        }
    }
    (name, module)
}

fn boot(efi: &Path) -> (&'static str, &'static str) {
    match efi.try_exists() {
        Ok(false) => ("bios", "na"),
        Ok(true) => {
            let state = match fs::read(efi.join(SECURE_BOOT)).as_deref() {
                Ok([_, _, _, _, 1]) => "on",
                Ok([_, _, _, _, 0]) => "off",
                _ => "unknown",
            };
            ("uefi", state)
        }
        Err(_) => ("unknown", "unknown"),
    }
}

fn has_route(routes: &str, routes6: &str) -> bool {
    fn up(flags: &str) -> bool {
        u32::from_str_radix(flags, 16).is_ok_and(|value| value & 0x201 == 1)
    }
    routes.lines().any(|line| {
        let v: Vec<_> = line.split_whitespace().collect();
        v.len() >= 8 && v[0] != "lo" && v[1] == "00000000" && v[7] == "00000000" && up(v[3])
    }) || routes6.lines().any(|line| {
        let v: Vec<_> = line.split_whitespace().collect();
        v.len() == 10
            && v[9] != "lo"
            && v[0] == "00000000000000000000000000000000"
            && v[1] == "00"
            && up(v[8])
    })
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Match(&'static str, &'static str);

fn kind(vendor: u16, device: u16, subsystem: Option<(u16, u16)>) -> Match {
    match (vendor, device) {
        (0x1af4, 0x1050) => Match("virtio", "virtual"),
        (0x1234, 0x1111) => Match("qemu", "virtual"),
        (0x15ad, 0x0405) => Match("vmware", "virtual"),
        (0x80ee, 0xbeef) => Match("vbox", "virtual"),
        (0x1414, 0x5353) => Match("hyperv", "virtual"),
        (0x1414, 0x008e) => Match("dxg", "virtual"),
        (0x1b36, 0x0100) => Match("qxl", "virtual"),
        (0x8086, 0x9a68 | 0x9a60) => Match("Tiger Lake", "intel"),
        (0x8086, 0x46a6 | 0x4680) => Match("Alder Lake", "intel"),
        (0x8086, 0x5917) => Match("Kaby Lake", "intel"),
        (0x1002, 0x1636) => Match("Renoir", "amd"),
        (0x1002, 0x1681) => Match("Rembrandt", "amd"),
        (0x1002, 0x164e) => Match("Raphael", "amd"),
        (0x1002, 0x73bf) => Match("Navi 21", "amd"),
        (0x1002, 0x744c) => Match("Navi 31", "amd"),
        (0x10de, _) => nvidia(device, subsystem),
        _ => Match("unknown", "unknown"),
    }
}

fn nvidia(device: u16, subsystem: Option<(u16, u16)>) -> Match {
    let query = format!("{device:04x}");
    for line in NVIDIA.lines() {
        if !line.starts_with(&query) {
            continue;
        }
        let fields: Vec<_> = line.split_ascii_whitespace().collect();
        if fields.len() != 4 || fields[0] != query {
            break;
        }
        if fields[3] != "*"
            && !subsystem.is_some_and(|(v, d)| {
                let pair = format!("{v:04x}{d:04x}");
                fields[3].split(',').any(|allowed| allowed == pair)
            })
        {
            break;
        }
        let family = match fields[1] {
            "GK" => "Kepler",
            "GM" => "Maxwell",
            "GP" => "Pascal",
            "GV" => "Volta",
            "TU" => "Turing",
            "GA" => "Ampere",
            "AD" => "Ada Lovelace",
            "GB" => "Blackwell",
            _ => break,
        };
        return Match(family, fields[2]);
    }
    Match("unknown", "unknown")
}

fn model(pci: &str, vendor: u16, device: u16) -> String {
    let v = format!("{vendor:04x}  ");
    let d = format!("\t{device:04x}  ");
    let mut matched = false;
    for line in pci.lines() {
        if line.starts_with(&v) {
            matched = true;
        } else if matched {
            if let Some(name) = line.strip_prefix(&d) {
                let clean: String = name
                    .chars()
                    .filter(|c| c.is_ascii_graphic() || *c == ' ')
                    .take(110)
                    .collect();
                if !clean.trim().is_empty() {
                    return clean;
                }
            }
            if !line.starts_with(['#', '\t']) && !line.is_empty() {
                break;
            }
        }
    }
    "-".into()
}

fn id(path: &Path, field: &str) -> Option<u16> {
    u16::try_from(number(path, field)?).ok()
}

fn card(path: &Path, pci: &str) -> (String, &'static str) {
    let vendor = id(path, "vendor").unwrap_or(0xffff);
    let device = id(path, "device").unwrap_or(0xffff);
    let subsystem = id(path, "subsystem_vendor").zip(id(path, "subsystem_device"));
    let Match(family, branch) = kind(vendor, device, subsystem);
    let (driver, module) = driver(path);
    let primary = match read(&path.join("boot_vga")).as_str() {
        "1" => "yes",
        "0" => "no",
        _ => "unknown",
    };
    let label = match (vendor, device, subsystem) {
        (0x10de, 0x25a2, Some((0x1028, 0x0baf))) => "GeForce RTX 3050 Ti Laptop GPU".into(),
        (0x10de, 0x25a2, Some((0x1d05, 0x1195))) => "GeForce RTX 3060 Laptop GPU".into(),
        _ => model(pci, vendor, device),
    };
    (format!("card\t{vendor:04x}:{device:04x}\t{family}\t{branch}\t{label}\t{driver}\t{module}\t{primary}"), branch)
}

fn options(branches: &[&str]) -> Vec<String> {
    // A single incompatible or unidentified board can change the safe choice
    // for the whole X server. Never propose a partial stack in that case.
    if branches.is_empty()
        || branches
            .iter()
            .any(|b| !matches!(*b, "intel" | "amd" | "615"))
    {
        return vec![];
    }
    let mut mesa = Vec::new();
    if branches.contains(&"intel") {
        mesa.extend(["linux-firmware-intel", "vulkan-intel"]);
    }
    if branches.contains(&"amd") {
        mesa.extend(["linux-firmware-amdgpu", "vulkan-radeon"]);
    }
    if !branches.contains(&"615") {
        return vec![format!("option\tmesa\t{}", mesa.join(" "))];
    }
    let mut vendor = mesa.clone();
    vendor.extend(["nvidia-open", "nvidia-utils"]);
    if !mesa.is_empty() {
        vendor.push("nvidia-prime");
    }
    mesa.extend(["linux-firmware-nvidia", "vulkan-nouveau"]);
    vec![
        format!("option\tnvidia\t{}", vendor.join(" ")),
        format!("option\tnouveau\t{}", mesa.join(" ")),
    ]
}

fn probe(root: &Path) -> Vec<String> {
    let pci = read(&root.join("usr/share/hwdata/pci.ids"));
    let mut lines = Vec::new();
    let mut branches = Vec::new();
    let mut complete = true;
    match fs::read_dir(root.join("sys/bus/pci/devices")) {
        Err(_) => complete = false,
        Ok(entries) => {
            for entry in entries {
                match entry {
                    Ok(e) => {
                        let path = e.path();
                        match number(&path, "class") {
                            Some(value) if value >> 16 == 3 => {
                                let (row, branch) = card(&path, &pci);
                                lines.push(row);
                                branches.push(branch);
                            }
                            Some(_) => (),
                            None => complete = false,
                        }
                    }
                    Err(_) => complete = false,
                }
            }
        }
    }
    // Sort only by public fields. Do not lose identical cards.
    lines.sort();
    if complete {
        lines.extend(options(&branches));
    }
    let version = read(&root.join("sys/module/nvidia/version"));
    let kernel = read(&root.join("proc/sys/kernel/osrelease"));
    let (firmware, secure) = if kernel
        .to_ascii_lowercase()
        .contains("microsoft-standard-wsl")
    {
        ("wsl", "na")
    } else {
        boot(&root.join("sys/firmware/efi"))
    };
    let route = has_route(
        &read(&root.join("proc/net/route")),
        &read(&root.join("proc/net/ipv6_route")),
    );
    lines.insert(
        0,
        format!(
            "system\t{}\t{firmware}\t{secure}\t{route}\t{}\t{complete}",
            word(&kernel),
            word(&version)
        ),
    );
    lines
}

fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.first().is_some_and(|s| s == "--render") {
        std::process::exit(scene::main(&args));
    }
    #[cfg(target_pointer_width = "64")]
    if args.first().is_some_and(|s| s == "--window-gpu") {
        std::process::exit(scene::window::main(&args));
    }
    #[cfg(target_pointer_width = "64")]
    if args.len() == 1 && args[0] == "--outputs" {
        for line in outputs::inventory(Path::new("/")) {
            println!("{line}");
        }
        return;
    }
    #[cfg(target_pointer_width = "64")]
    if args.len() == 1 && (args[0] == "--clip-rgb" || args[0] == "--clip-pcm") {
        std::process::exit(i32::from(lighthouse::write(args[0] == "--clip-pcm").is_err()));
    }
    if !args.is_empty() {
        std::process::exit(2);
    }
    for line in probe(Path::new("/")) {
        println!("{line}");
    }
}

#[cfg(test)]
mod tests;
