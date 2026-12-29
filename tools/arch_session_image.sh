#!/usr/bin/env bash
# QA-only, staged in /run on an offline overlay by arch_benchmark.py.
# Rebuild both variants on the same guest kernel. Never autodetect modules
# from WSL, which is not the machine that will boot from the virtual disk.

session_module_count() {
    # mkinitcpio can store compressed .ko files in the early CPIO and
    # executables in the main CPIO. The default listing includes both.
    local image=$1 kernel=$2 builtin=$3
    local required='virtio_pci virtio_blk virtio_net virtio_gpu virtio_input usbhid xhci_pci ext4 virtio_scsi sd_mod vfat nvme ahci ata_piix usb_storage uas'
    lsinitcpio -n -l "$image" | awk -v prefix="usr/lib/modules/$kernel/" -v required="$required" '
        FILENAME == "-" {
            sub(/^\.\//, "")
            if ($0 == "usr/bin/e2fsck") fsck = 1
            if ($0 == "usr/lib/systemd/systemd") init = 1
            if (index($0, prefix) != 1) next
        }
        /\.ko(\.(zst|gz|xz))?$/ {
            sub(/^.*\//, "")
            sub(/\.ko(\.(zst|gz|xz))?$/, "")
            gsub(/-/, "_")
            if (FILENAME == "-" && !packed[$0]++) total++
            available[$0] = 1
        }
        END {
            if (!fsck || !init || !total) {
                print "Incomplete initramfs: expected systemd, e2fsck and kernel modules" > "/dev/stderr"
                exit 1
            }
            count = split(required, names, " ")
            for (i = 1; i <= count; i++) if (!(names[i] in available)) {
                print "Missing initramfs or built-in module: " names[i] > "/dev/stderr"
                exit 1
            }
            print total
        }
    ' - "$builtin"
}

# Tests source only the read-only inventory above.
if [[ "$0" != "${BASH_SOURCE[0]}" ]]; then return; fi
set -euo pipefail
export LC_ALL=C
test "$0" = /run/neko-session-image.sh
test "$#" = 1
test "$(id -u)" = 0
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
test "$(findmnt -rn -o FSTYPE /)" = ext4
test "$(systemctl is-active lightdm.service || true)" = inactive
test "$(ls -1 /sys/class/net)" = lo
test -f /etc/sysctl.d/91-neko-benchmark.conf
test -f /usr/local/lib/nekoos/session.py
image=/boot/initramfs-linux.img
test -f "$image" && test ! -L "$image"
grep -Eq '^[[:space:]]*initrd[[:space:]].*/initramfs-linux\.img[[:space:]]*$' /boot/grub/grub.cfg
kernel=$(uname -r)
test -f "/usr/lib/modules/$kernel/vmlinuz"
cmp /boot/vmlinuz-linux "/usr/lib/modules/$kernel/vmlinuz"
work=$(mktemp -d /boot/.neko-session.XXXXXXXX)
trap 'rm -f -- "$work/settings" "$work/image"; rmdir "$work"' EXIT
base=$(sha256sum "$image" | cut -d' ' -f1)
cat > "$work/settings" <<'CONFIG'
MODULES=(virtio_pci virtio_blk virtio_net virtio_gpu virtio_input usbhid xhci_pci ext4)
BINARIES=()
FILES=()
HOOKS=(base systemd modconf block filesystems keyboard fsck)
COMPRESSION="zstd"
CONFIG
cmp /etc/mkinitcpio.conf "$work/settings"
test -z "$(find /etc/mkinitcpio.conf.d/ -type f -print -quit)"
case "$1" in
    baseline) ;;
    vm-initrd)
        sed -i -e '/^MODULES=/s/ ext4)/ ext4 virtio_scsi sd_mod vfat nls_cp437 nls_iso8859_1 nvme ahci ata_piix usb_storage uas)/' \
               -e '/^HOOKS=/s/ block filesystems / /' "$work/settings"
        grep -Fxq 'HOOKS=(base systemd modconf keyboard fsck)' "$work/settings"
        ;;
    *) exit 1 ;;
esac
began=$(date +%s%N)
mkinitcpio -n -c "$work/settings" -k "$kernel" -g "$work/image" --nopost
ended=$(date +%s%N)
modules=$(session_module_count "$work/image" "$kernel" "/usr/lib/modules/$kernel/modules.builtin")
chmod 0600 "$work/image"
mv -T -- "$work/image" "$image"
printf 'NEKO_SESSION_IMAGE %s %s %s %s %d %d %d\n' "$1" "$kernel" "$base" \
    "$(sha256sum "$image" | cut -d' ' -f1)" "$(stat -c %s "$image")" "$modules" "$(((ended-began)/1000000))"
