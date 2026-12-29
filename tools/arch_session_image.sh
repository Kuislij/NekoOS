#!/usr/bin/env bash
# QA-only, staged in /run on an offline overlay by arch_benchmark.py.
# Rebuild both variants on the same guest kernel. Never autodetect modules
# from WSL, which is not the machine that will boot from the virtual disk.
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
trap 'rm -f -- "$work/settings" "$work/image" "$work/files"; rmdir "$work"' EXIT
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
lsinitcpio -n --cpio -l "$work/image" > "$work/files"
grep -Eq '(^|/)usr/bin/e2fsck$' "$work/files"
grep -Eq '(^|/)usr/lib/systemd/systemd$' "$work/files"
for module in virtio_pci virtio_blk virtio_net virtio_gpu virtio_input usbhid xhci_pci ext4 virtio_scsi sd_mod \
              vfat nvme ahci ata_piix usb_storage uas; do
    pattern=$(printf '%s' "$module" | tr '_' '-')
    cat "$work/files" "/usr/lib/modules/$kernel/modules.builtin" | tr '_' '-' |
        grep -E "/$pattern\.ko(\.(zst|gz|xz))?$" >/dev/null
done
modules=$(grep -Ec '\.ko(\.(zst|gz|xz))?$' "$work/files")
test "$modules" -gt 0
chmod 0600 "$work/image"
mv -T -- "$work/image" "$image"
printf 'NEKO_SESSION_IMAGE %s %s %s %s %d %d %d\n' "$1" "$kernel" "$base" \
    "$(sha256sum "$image" | cut -d' ' -f1)" "$(stat -c %s "$image")" "$modules" "$(((ended-began)/1000000))"
