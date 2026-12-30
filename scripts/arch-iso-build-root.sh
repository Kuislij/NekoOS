#!/usr/bin/env bash
# Build with the signed Arch bootstrap inside a private mount namespace.
set -euo pipefail
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[[ $# == 4 || ($# == 5 && "$5" == --private-namespace) ]] || die 'Internal ISO helper usage.'
(( EUID == 0 )) || die 'ISO helper requires root.'
root="$(realpath -e -- "$1")"
script_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
[[ "$root" == "$script_root" && "$root" != / && "$root" != /mnt/* ]] || die 'Unsafe repository.'
[[ "$2" =~ ^[1-9][0-9]*$ && "$3" =~ ^[0-9]+$ ]] || die 'Invalid output owner.'
owner="$2:$3"
flavor=$4
case "$flavor" in
    live) destination="$root/out/arch/iso" ;;
    live-gpu) destination="$root/out/arch/iso-gpu" ;;
    *) die 'Invalid ISO profile.' ;;
esac
if [[ $# == 4 ]]; then
    exec unshare --mount --propagation private -- bash "$root/scripts/arch-iso-build-root.sh" \
        "$root" "$2" "$3" "$flavor" --private-namespace
fi
[[ "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ]] || die 'Missing private mount namespace.'
source "$root/arch/sources.sh"
export LC_ALL=C TZ=UTC SYSTEMD_OFFLINE=1
export SOURCE_DATE_EPOCH=1790812800
umask 022
for directory in build build/arch build/archiso cache cache/arch cache/arch/packages out out/arch; do
    [[ ! -L "$root/$directory" ]] || die "Unsafe directory: $directory"
    mkdir -p "$root/$directory"
done
chown "$owner" "$root/build/archiso"
# Shared package cache must not race the disk builder; test/user disks are never attached here.
[[ ! -L "$root/build/arch/.build.lock" ]] || die 'Unsafe build lock.'
exec 9>>"$root/build/arch/.build.lock"
flock -n 9 || die 'Another Arch build or VM is using the build inputs.'
[[ ! -L "$destination" ]] || die 'Unsafe ISO output directory.'
lists=("$root/arch/packages.x86_64" "$root/live/packages.x86_64")
repos=()
if [[ $flavor == live-gpu ]]; then
    lists+=("$root/live/packages.gpu.x86_64")
    repos=(--multilib "$ARCH_MULTILIB_SHA256")
    probe32="$root/build/arch/graphics-probe32"
    [[ -f "$probe32" && ! -L "$probe32" ]] || die 'Missing or unsafe i686 graphics probe.'
fi
profile_hash() {
    (
        cd "$root"
        echo "$flavor"
        if [[ $flavor == live-gpu ]]; then sha256sum build/arch/graphics-probe32; fi
        find live arch/airootfs arch/graphics arch/video \( -name __pycache__ -o -name '*.py[co]' \) -prune -o -type f -print0 |
            sort -z | xargs -0 sha256sum
        sha256sum arch/packages.x86_64 scripts/arch-iso-build-root.sh arch/sources.sh tools/arch_snapshot.py build/arch/graphics-probe
    ) | sha256sum | cut -d' ' -f1
}
revision() { git -c safe.directory="$root" -C "$root" rev-parse --verify HEAD; }
dirty_count() { git -c safe.directory="$root" -C "$root" status --porcelain --untracked-files=normal | wc -l; }
git_commit=$(revision)
git_dirty=$(dirty_count)
profile_sha=$(profile_hash)
available=$(df --output=avail -B1 "$root/build/archiso" | tail -n 1)
(( available >= 12 * 1024 * 1024 * 1024 )) || die 'At least 12 GiB of free Linux filesystem space is required.'
bootstrap="$root/cache/arch/bootstrap-$ARCH_BOOTSTRAP_VERSION.tar.zst"
[[ -f "$bootstrap" && ! -L "$bootstrap" ]] || die 'Missing verified bootstrap.'
printf '%s  %s\n' "$ARCH_BOOTSTRAP_SHA256" "$bootstrap" | sha256sum -c -
runner="$(mktemp -d "$root/build/archiso/runner.XXXXXXXX")"
output="$(mktemp -d "$root/out/arch/.iso-new.XXXXXXXX")"
previous=''
mounted() { findmnt -rn -o TARGET | awk -v p="$runner" '$0==p || index($0,p"/")==1 {f=1} END {exit !f}'; }
cleanup() {
    local status=$?
    trap - EXIT INT TERM
    set +e
    chroot "$runner" /usr/bin/gpgconf --homedir /etc/pacman.d/gnupg --kill all >/dev/null 2>&1
    for attempt in {1..40}; do
        mounted || break
        umount -R -- "$runner" 2>/dev/null && break
        sleep 0.25
    done
    if ! mounted; then rm -rf -- "$runner"; else echo "Build mounts retained for inspection: $runner" >&2; fi
    if [[ -n "$previous" && -d "$previous" && ! -e "$destination" ]]; then
        mv -T -- "$previous" "$destination"
    fi
    [[ ! -d "$output" ]] || rm -rf -- "$output"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Only the six public output files will go here. Let the builder's group
# count their blocks before the atomic rename, without write access or
# access to the private runner, its mounts or the pacman keyring.
(
    cd -- "$output"
    [[ "$(pwd -P)" == "$output" && "$(stat -c '%u:%a' .)" =~ ^0:2?700$ ]] || die 'Unsafe ISO stage.'
    chgrp -- "$3" .
    chmod 0750 .
)
tar --zstd --numeric-owner --same-owner --strip-components=1 -xpf "$bootstrap" -C "$runner"
rm -f -- "$runner/etc/resolv.conf"
cp -L -- /etc/resolv.conf "$runner/etc/resolv.conf"
mount --bind "$runner" "$runner"
mount --make-private "$runner"
mount -t proc -o nosuid,noexec,nodev proc "$runner/proc"
mount -t sysfs -o nosuid,noexec,nodev,ro sysfs "$runner/sys"
mount --rbind /dev "$runner/dev"
mount --make-rslave "$runner/dev"
mount -t tmpfs -o mode=0755,nosuid,nodev tmpfs "$runner/run"
mount -t tmpfs -o mode=1777,nosuid,nodev tmpfs "$runner/tmp"
mount --bind "$root/cache/arch/packages" "$runner/var/cache/pacman/pkg"
chroot "$runner" /usr/bin/pacman-key --init
chroot "$runner" /usr/bin/pacman-key --populate archlinux
mapfile -t packages < <(sed 's/#.*//; /^[[:space:]]*$/d' "${lists[@]}")
python3 -I -B "$root/tools/arch_snapshot.py" "$ARCH_PRIMARY" "$ARCH_SECONDARY" \
    prepare "${repos[@]}" "$runner" "$ARCH_REPOSITORY_SNAPSHOT" "$ARCH_CORE_SHA256" "$ARCH_EXTRA_SHA256" \
    "$flavor" "${packages[@]}"
chroot "$runner" /usr/bin/pacman --config /run/neko-archive/pacman.conf -Syyu --needed --noconfirm archiso rsync python
chroot "$runner" /usr/bin/pacman -Q archiso > "$output/archiso-version.txt"
[[ "$(cat "$output/archiso-version.txt")" == 'archiso 90-1' ]] || die 'Unexpected archiso version in pinned snapshot.'
profile="$runner/profile"
mkdir -p "$profile"
# Reuse only upstream boot/initramfs templates, without releng's root login or network services.
for directory in syslinux efiboot; do cp -a -- "$runner/usr/share/archiso/configs/baseline/$directory" "$profile/"; done
mkdir -p "$profile/airootfs/etc/mkinitcpio.conf.d" "$profile/airootfs/etc/mkinitcpio.d"
cp -a -- "$runner/usr/share/archiso/configs/releng/airootfs/etc/mkinitcpio.conf.d/archiso.conf" "$profile/airootfs/etc/mkinitcpio.conf.d/"
cp -a -- "$runner/usr/share/archiso/configs/releng/airootfs/etc/mkinitcpio.d/linux.preset" "$profile/airootfs/etc/mkinitcpio.d/"
sed -i -e 's/^COMPRESSION=.*/COMPRESSION="zstd"/' -e 's/^COMPRESSION_OPTIONS=.*/COMPRESSION_OPTIONS=(-T2 -3)/' \
    "$profile/airootfs/etc/mkinitcpio.conf.d/archiso.conf"
# The archiso preset selects this file directly. Its generic kms hook
# discovers in-tree drivers but misses NVIDIA modules under extramodules.
if [[ $flavor == live-gpu ]]; then
    printf '\nMODULES+=(i915 nvidia nvidia_modeset nvidia_uvm nvidia_drm)\n' >> \
        "$profile/airootfs/etc/mkinitcpio.conf.d/archiso.conf"
fi
overlay=(-aH --chown=0:0 --chmod=D755,F644 --exclude=__pycache__ --exclude='*.py[co]')
rsync "${overlay[@]}" -- "$root/arch/airootfs/" "$profile/airootfs/"
rsync "${overlay[@]}" -- "$root/live/airootfs/" "$profile/airootfs/"
probe="$root/build/arch/graphics-probe"
[[ -f "$probe" && ! -L "$probe" ]] || die 'Missing or unsafe graphics probe.'
install -m 0755 "$probe" "$profile/airootfs/usr/local/lib/nekoos/graphics/probe"
if [[ $flavor == live-gpu ]]; then
    install -m 0755 "$probe32" "$profile/airootfs/usr/local/lib/nekoos/graphics/probe32"
fi
attribution="$profile/airootfs/usr/share/licenses/nekoos-archiso-templates"
install -d -m 0755 "$attribution"
install -m 0644 "$runner/usr/share/doc/archiso/AUTHORS.rst" "$attribution/AUTHORS.rst"
install -m 0644 "$runner/usr/share/licenses/spdx/GPL-3.0-or-later.txt" "$attribution/LICENSE"
install -m 0644 "$root/live/UPSTREAM.md" "$attribution/UPSTREAM.md"
cp -- "$root/live/profiledef.sh" "$profile/profiledef.sh"
if [[ $flavor == live-gpu ]]; then
    # mkarchiso resets overlay files to 0644 unless listed in file_permissions.
    printf '\nfile_permissions["/usr/local/lib/nekoos/graphics/probe32"]="0:0:755"\n' >> "$profile/profiledef.sh"
fi
cp -- "$runner/run/neko-archive/pacman.conf" "$profile/pacman.conf"
cat "${lists[@]}" > "$profile/packages.x86_64"
# Set boot timeout/serial console in copied templates; keep upstream licensing and structure.
find "$profile/syslinux" "$profile/efiboot" -type f \( -name '*.cfg' -o -name '*.conf' \) -print0 |
    xargs -0 sed -i -e 's/Arch Linux install medium/NekoOS Live/g' -e 's/Arch Linux/NekoOS Live/g' \
        -e 's/console=tty1/console=tty0 console=ttyS0,115200/g' \
        -e 's/archisosearchuuid=%ARCHISO_UUID%/& console=tty0 console=ttyS0,115200 systemd.show_status=false cow_spacesize=50%/g' \
        -e 's/^TIMEOUT .*/TIMEOUT 20/' -e 's/^timeout .*/timeout 2/'
if [[ $flavor == live-gpu ]]; then
    # Keep one kernel and one RAM overlay. The second entry is for hybrid
    # laptops whose internal display is wired to the integrated GPU.
    bios="$profile/syslinux/syslinux-linux.cfg"
    efi="$profile/efiboot/loader/entries/01-archiso-linux.conf"
    fallback='module_blacklist=nvidia,nvidia_modeset,nvidia_drm,nvidia_uvm,nouveau'
    grep -q '^APPEND .*archisosearchuuid=' "$bios" && grep -q '^options .*archisosearchuuid=' "$efi" ||
        die 'Unrecognized archiso boot entry.'
    sed -i 's/NekoOS Live (/NekoOS Live GPU (/' "$bios" "$efi"
    sed -e 's/^LABEL arch$/LABEL integrated/' -e 's/Live GPU (/Live GPU - no NVIDIA (/' \
        -e "/^APPEND /s/\$/ $fallback/" "$bios" > "$profile/integrated.cfg"
    cat "$profile/integrated.cfg" >> "$bios"
    rm -- "$profile/integrated.cfg"
    sed -e 's/Live GPU (/Live GPU - no NVIDIA (/' -e "/^options /s/\$/ $fallback/" \
        "$efi" > "$profile/efiboot/loader/entries/02-integrated.conf"
    # systemd-boot sorts filenames in descending order without explicit keys.
    printf '\nsort-key nekoos-01\n' >> "$efi"
    printf '\nsort-key nekoos-02\n' >> "$profile/efiboot/loader/entries/02-integrated.conf"
    sed -i 's/^TIMEOUT .*/TIMEOUT 50/' "$profile/syslinux/syslinux.cfg"
    sed -i 's/^timeout .*/timeout 5/' "$profile/efiboot/loader/loader.conf"
fi
# One description travels inside the guest and next to the ISO.
python3 -IB - "$output/build-info.json" "$ARCH_REPOSITORY_SNAPSHOT" "$profile_sha" "$git_commit" "$git_dirty" "$flavor" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({'format': 1, 'profile': sys.argv[6], 'snapshot': sys.argv[2], 'profile_sha256': sys.argv[3],
    'git_commit': sys.argv[4], 'source_dirty': int(sys.argv[5]) != 0, 'archiso': '90-1',
    'source_date_epoch': 1790812800, 'live_persistence': False, 'secure_boot': False}, indent=2) + '\n')
PY
install -Dm0644 "$output/build-info.json" "$profile/airootfs/usr/share/nekoos/live-build.json"
chroot "$runner" /usr/bin/mkarchiso -v -w /work -o /result /profile
[[ "$(revision)" == "$git_commit" && "$(dirty_count)" == "$git_dirty" &&
   "$(profile_hash)" == "$profile_sha" ]] || die 'Source version changed during Live build.'
mapfile -t generated < <(find "$runner/result" -maxdepth 1 -type f -name '*.iso')
[[ ${#generated[@]} == 1 ]] || die 'Expected exactly one built ISO.'
mv -- "${generated[0]}" "$output/nekoos-live-x86_64.iso"
cp -- "$runner/work/iso/neko/pkglist.x86_64.txt" "$output/packages.lock"
printf 'bios-cd\nuefi-cd\nbios-usb\nuefi-usb\n' > "$output/boot-modes.txt"
(cd "$output" && sha256sum nekoos-live-x86_64.iso packages.lock build-info.json archiso-version.txt boot-modes.txt > SHA256SUMS)
chmod 0755 "$output"
chmod 0644 "$output"/*
chown "$owner" "$output" "$output"/*
if [[ -e "$destination" ]]; then
    [[ -d "$destination" && ! -L "$destination" ]] || die 'ISO output is not a directory.'
    previous="$(mktemp -d "$root/out/arch/.iso-previous.XXXXXXXX")"
    rmdir "$previous"
    mv -T -- "$destination" "$previous"
fi
mv -T -- "$output" "$destination"
output=''
[[ -z "$previous" ]] || rm -rf -- "$previous"
previous=''
echo 'ARCHISO_BUILD_PASSED'
