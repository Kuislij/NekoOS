use super::*;
use std::os::unix::fs::symlink;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        static N: AtomicUsize = AtomicUsize::new(0);
        let id = N.fetch_add(1, Ordering::Relaxed);
        let p =
            std::env::temp_dir().join(format!("neko-graphics-test-{}-{id}", std::process::id()));
        fs::create_dir(&p).unwrap();
        Self(p)
    }

    fn file(&self, path: &str, data: impl AsRef<[u8]>) {
        let p = self.0.join(path);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, data).unwrap();
    }

    fn gpu(&self, name: &str, vendor: &str, device: &str, driver: &str, module: &str) -> PathBuf {
        let card = self.0.join("sys/bus/pci/devices").join(name);
        fs::create_dir_all(&card).unwrap();
        fs::write(card.join("class"), "0x030000\n").unwrap();
        fs::write(card.join("vendor"), vendor).unwrap();
        fs::write(card.join("device"), device).unwrap();
        if !driver.is_empty() {
            let path = self.0.join("drivers").join(driver);
            fs::create_dir_all(&path).unwrap();
            symlink(&path, card.join("driver")).unwrap();
            symlink(self.0.join("modules").join(module), path.join("module")).unwrap();
        }
        card
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[cfg(target_pointer_width = "64")]
impl Fixture {
    fn connector(&self, device: &Path, card: &str, port: &str) -> PathBuf {
        let class = self.0.join("sys/class/drm");
        let drm = device.join("drm").join(card);
        let name = format!("{card}-{port}");
        let node = drm.join(&name);
        fs::create_dir_all(&class).unwrap();
        fs::create_dir_all(&node).unwrap();
        if !class.join(card).exists() {
            symlink(&drm, class.join(card)).unwrap();
            symlink(device, drm.join("device")).unwrap();
        }
        symlink(&node, class.join(name)).unwrap();
        for (attr, text) in [
            ("status", "connected"),
            ("enabled", "enabled"),
            ("dpms", "On"),
        ] {
            fs::write(node.join(attr), text).unwrap();
        }
        node
    }
}

#[cfg(target_pointer_width = "64")]
#[test]
fn panel_owner_ignores_boot_vga_and_does_not_export_connector_identifiers() {
    let f = Fixture::new();
    let intel = f.gpu("0000:00:02.0", "0x8086", "0x9a68", "i915", "i915");
    let nvidia = f.gpu("0000:01:00.0", "0x10de", "0x25a2", "nvidia", "nvidia");
    fs::write(nvidia.join("boot_vga"), "1").unwrap();
    let panel = f.connector(&intel, "card7", "eDP-1");
    fs::write(panel.join("edid"), "PRIVATE").unwrap();
    let hdmi = f.connector(&nvidia, "card1", "HDMI-A-1");
    fs::write(hdmi.join("dpms"), "Off").unwrap();
    let cable = f.connector(&intel, "card7", "DP-2");
    fs::write(cable.join("status"), "disconnected").unwrap();
    fs::write(cable.join("enabled"), "disabled").unwrap();
    assert_eq!(
        outputs::inventory(&f.0),
        [
            "outputs1\ttrue",
            "port\t10de:25a2\tnvidia\thdmi\toff",
            "port\t8086:9a68\ti915\tpanel\tactive"
        ]
    );
    fs::write(panel.join("status"), "unknown").unwrap();
    assert_eq!(outputs::inventory(&f.0), ["outputs1\tfalse"]);
    fs::write(panel.join("status"), "connected").unwrap();
    fs::remove_file(panel.join("dpms")).unwrap();
    assert_eq!(outputs::inventory(&f.0), ["outputs1\tfalse"]);
}

#[cfg(target_pointer_width = "64")]
#[test]
fn output_uses_virtio_child_and_rejects_mismatched_paths() {
    let f = Fixture::new();
    assert_eq!(outputs::inventory(&f.0), ["outputs1\tfalse"]);
    let pci = f.gpu("pci1", "0x1af4", "0x1050", "virtio-pci", "virtio_pci");
    let device = pci.join("virtio0");
    fs::create_dir_all(&device).unwrap();
    symlink(f.0.join("drivers/virtio_gpu"), device.join("driver")).unwrap();
    f.connector(&device, "card0", "Virtual-1");
    assert_eq!(
        outputs::inventory(&f.0),
        [
            "outputs1\ttrue",
            "port\t1af4:1050\tvirtio_gpu\tvirtual\tactive"
        ]
    );
    let link = f.0.join("sys/class/drm/card0");
    fs::remove_file(&link).unwrap();
    symlink(&pci, &link).unwrap();
    assert_eq!(outputs::inventory(&f.0), ["outputs1\tfalse"]);
}

#[cfg(target_pointer_width = "64")]
#[test]
fn virtio_card_on_the_pci_transport_uses_its_graphics_child() {
    let f = Fixture::new();
    let pci = f.gpu(
        "0000:00:01.0",
        "0x1af4",
        "0x1050",
        "virtio-pci",
        "virtio_pci",
    );
    let device = pci.join("virtio0");
    fs::create_dir_all(&device).unwrap();
    symlink(f.0.join("drivers/virtio_gpu"), device.join("driver")).unwrap();
    f.connector(&pci, "card1", "Virtual-1");
    assert_eq!(
        outputs::inventory(&f.0),
        [
            "outputs1\ttrue",
            "port\t1af4:1050\tvirtio_gpu\tvirtual\tactive"
        ]
    );
}

#[test]
fn firmware_states_are_not_guessed() {
    let f = Fixture::new();
    let path = f.0.join("sys/firmware/efi");
    let file = format!("sys/firmware/efi/{SECURE_BOOT}");
    assert_eq!(boot(&path), ("bios", "na"));
    fs::create_dir_all(&path).unwrap();
    assert_eq!(boot(&path), ("uefi", "unknown"));
    for (flag, state) in [(0, "off"), (1, "on"), (3, "unknown")] {
        f.file(&file, [7, 0, 0, 0, flag]);
        assert_eq!(boot(&path), ("uefi", state));
    }
    f.file(&file, [1]);
    assert_eq!(boot(&path), ("uefi", "unknown"));
}

#[test]
fn dual_gpu_physically_present_but_unbound_is_not_an_active_driver() {
    let f = Fixture::new();
    f.file(
        "usr/share/hwdata/pci.ids",
        "# catalog\n8086  Intel\n\t9a68  UHD\n10de  NVIDIA\n\t25a2  RTX 3050 Mobile\n",
    );
    f.file("proc/sys/kernel/osrelease", "7.2.7-arch1-1\n");
    f.file("sys/module/nvidia/version", "615.71.09\n");
    let intel = f.gpu("0000:00:02.0", "0x8086", "0x9a68", "i915", "i915");
    fs::write(intel.join("boot_vga"), "1").unwrap();
    let discrete = f.gpu("0000:01:00.0", "0x10de", "0x25a2", "", "");
    fs::write(discrete.join("serial"), "NEVER-EXPOSE").unwrap();
    fs::write(discrete.join("subsystem_vendor"), "0x1028").unwrap();
    fs::write(discrete.join("subsystem_device"), "0x0baf").unwrap();
    let data = probe(&f.0);
    assert_eq!(data.len(), 5);
    assert_eq!(
        data[3],
        "option\tnvidia\tlinux-firmware-intel vulkan-intel nvidia-open nvidia-utils nvidia-prime"
    );
    assert_eq!(
        data[4],
        "option\tnouveau\tlinux-firmware-intel vulkan-intel linux-firmware-nvidia vulkan-nouveau"
    );
    assert_eq!(
        data[0],
        "system\t7.2.7-arch1-1\tbios\tna\tfalse\t615.71.09\ttrue"
    );
    assert_eq!(
        data[1],
        "card\t10de:25a2\tAmpere\t615\tGeForce RTX 3050 Ti Laptop GPU\t-\t-\tunknown"
    );
    assert_eq!(
        data[2],
        "card\t8086:9a68\tTiger Lake\tintel\tUHD\ti915\ti915\tyes"
    );
    assert_eq!(data, probe(&f.0));
    fs::write(discrete.join("device"), "0xeeee").unwrap();
    assert!(probe(&f.0)[1].contains("unknown\tunknown\t-"));
    fs::write(discrete.join("class"), "0x040300").unwrap();
    assert_eq!(
        probe(&f.0)[2],
        "option\tmesa\tlinux-firmware-intel vulkan-intel"
    );
}

#[test]
fn check_all_generations_and_keep_oem_restrictions() {
    for (id, name, branch) in [
        (0x0fd2, "Kepler", "470"),
        (0x1b80, "Pascal", "580"),
        (0x1f02, "Turing", "615"),
        (0x25a2, "Ampere", "615"),
        (0x2684, "Ada Lovelace", "615"),
        (0x2b85, "Blackwell", "615"),
    ] {
        assert_eq!(kind(0x10de, id, None), Match(name, branch));
    }
    assert_eq!(nvidia(0x1eb8, None).1, "unknown");
    assert_eq!(nvidia(0x1eb8, Some((0x10de, 0x12a1))).1, "unknown");
    assert_eq!(nvidia(0x1eb8, Some((0x10de, 0x12a2))).1, "615");
    assert_eq!(kind(0x1234, 0x25a2, None).1, "unknown");
    assert_eq!(kind(0x1002, 0x1636, None), Match("Renoir", "amd"));
    assert_eq!(kind(0x1002, 0x73bf, None), Match("Navi 21", "amd"));
}

#[test]
fn no_graphics_changes_for_unknown_mixed_or_unsupported_devices() {
    assert!(options(&[]).is_empty());
    for kind in ["virtual", "unknown", "470", "580"] {
        assert!(options(&[kind]).is_empty());
        assert!(options(&["615", kind]).is_empty());
    }
    assert_eq!(
        options(&["amd", "amd"]),
        ["option\tmesa\tlinux-firmware-amdgpu vulkan-radeon"]
    );
    assert_eq!(
        options(&["615"])[0],
        "option\tnvidia\tnvidia-open nvidia-utils"
    );
    assert_eq!(
        options(&["amd", "615"])[0],
        "option\tnvidia\tlinux-firmware-amdgpu vulkan-radeon nvidia-open nvidia-utils nvidia-prime"
    );
}

#[test]
fn distinguish_virtual_transport_and_unknown_state() {
    let f = Fixture::new();
    assert!(probe(&f.0)[0].ends_with("\tfalse"));
    let card = f.gpu("virtual", "0x1af4", "0x1050", "virtio-pci", "virtio_pci");
    assert!(probe(&f.0)[1].contains("virtio-pci\tvirtio_pci"));
    let path = f.0.join("drivers/virtio_gpu");
    fs::create_dir(&path).unwrap();
    fs::create_dir(card.join("virtio7")).unwrap();
    symlink(&path, card.join("virtio7/driver")).unwrap();
    symlink("/sys/module/virtio_gpu", path.join("module")).unwrap();
    assert!(probe(&f.0)[1].contains("virtual\t-\tvirtio_gpu\tvirtio_gpu"));
    for (v, d) in [(0x80ee, 0xbeef), (0x15ad, 0x0405), (0x1234, 0x1111)] {
        assert_eq!(kind(v, d, None).1, "virtual");
    }
}

#[test]
fn paravirtual_device_cannot_identify_host_graphics_or_boot_mode() {
    let f = Fixture::new();
    f.file(
        "proc/sys/kernel/osrelease",
        "6.18.33.2-microsoft-standard-WSL2\n",
    );
    f.gpu("unnamed", "0x1414", "0x008e", "dxgkrnl", "dxgkrnl");
    let state = probe(&f.0);
    assert!(state[0].contains("\twsl\tna\t"));
    assert!(state[1].contains("\tdxg\tvirtual\t"));
}

#[test]
fn route_is_not_an_internet_check() {
    assert!(!has_route("lo 00000000 0 0001 0 0 0 00000000", ""));
    assert!(!has_route("eth0 00000000 0 0201 0 0 0 00000000", ""));
    assert!(has_route("eth0 00000000 0 0003 0 0 0 00000000", ""));
    assert!(has_route(
        "",
        "00000000000000000000000000000000 00 0 00 a 0 0 0 00000003 eth0"
    ));
    assert_eq!(word("a\nb"), "-");
}
