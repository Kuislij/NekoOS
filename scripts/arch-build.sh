#!/usr/bin/env bash
# Fetch/verify as the ordinary user; elevate only the isolated image helper.
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[[ $# == 0 || ($# == 1 && ("$1" == --bootstrap-only || "$1" == --reuse || "$1" == --personal || "$1" == --games)) ||
   ($# == 3 && "$1" == --games && "$2" == --toolchain32 && -n "$3") ]] ||
    die 'Usage: bash os arch build [--reuse|--personal|--games [--toolchain32 SYSROOT]]'
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 && "$root" != /mnt/* ]] ||
    die 'Use the Linux filesystem of x86_64 Linux / WSL2.'
(( EUID != 0 )) || die 'Run the frontend as a regular user; it elevates only its root helper.'
source "$root/arch/sources.sh"
for command in curl sha256sum gpg tar zstd flock python3; do
    command -v "$command" >/dev/null || die "Missing host tool: $command"
done
for directory in build build/arch cache cache/arch out out/arch; do
    [[ ! -L "$root/$directory" ]] || die "Unsafe directory: $directory"
    mkdir -p "$root/$directory"
done
for file in "$root/build/arch/.fetch.lock" "$root/build/arch/.build.lock"; do
    [[ ! -L "$file" && (! -e "$file" || -f "$file") ]] || die "Unsafe lock: $file"
    touch "$file"
done
exec 8>>"$root/build/arch/.fetch.lock"
flock -n 8 || die 'Another Arch image preparation is running.'
cache="$root/cache/arch"
bootstrap="$cache/bootstrap-$ARCH_BOOTSTRAP_VERSION.tar.zst"
signature="$bootstrap.sig"
echo 'Подготавливаю проверенную основу Arch Linux для NekoOS.'
python3 -I -B "$root/tools/arch_snapshot.py" "$ARCH_PRIMARY" "$ARCH_SECONDARY" \
    bootstrap "$bootstrap" "$ARCH_BOOTSTRAP_VERSION" "$ARCH_BOOTSTRAP_SHA256"
printf '%s  %s\n' "$ARCH_BOOTSTRAP_SHA256" "$bootstrap" | sha256sum -c -
keyring="$root/build/arch/gnupg"
[[ ! -L "$keyring" ]] || die 'Release keyring must not be a symlink.'
mkdir -p "$keyring"
chmod 700 "$keyring"
if ! gpg --homedir "$keyring" --list-keys "$ARCH_RELEASE_KEY_FINGERPRINT" >/dev/null 2>&1; then
    gpg --homedir "$keyring" --auto-key-locate clear,wkd \
        --locate-external-key "$ARCH_RELEASE_KEY_EMAIL"
fi
status="$(gpg --homedir "$keyring" --status-fd 1 --verify "$signature" "$bootstrap")" ||
    die 'Arch bootstrap PGP signature verification failed.'
awk -v key="$ARCH_RELEASE_KEY_FINGERPRINT" \
    '$2 == "VALIDSIG" && ($3 == key || $NF == key) { found=1 } END { exit !found }' <<< "$status" ||
    die 'Arch bootstrap was not signed by the pinned release key.'
[[ -f "$root/arch/packages.x86_64" && ! -L "$root/arch/packages.x86_64" &&
   -f "$root/arch/airootfs/usr/local/lib/nekoos/setup-desktop.sh" ]] ||
    die 'The Arch package list or NekoOS desktop profile is missing.'
uid="$(id -u)"
gid="$(id -g)"
if [[ "${1:-}" == --bootstrap-only ]]; then
    echo 'ARCH_BOOTSTRAP_READY'
    exit 0
fi
if [[ "${1:-}" == --reuse ]]; then
    # Never turn a busy lock, unreadable directory or checksum failure into a rebuild.
    reuse="$(python3 -IB "$root/tools/arch_reuse.py")"
    case "$reuse" in
        verified)
            echo 'ARCH_TEMPLATE_REUSED: verified current GRUB image and all companion files'
            echo 'ARCH_BUILD_READY: out/arch/images/system-template.img'
            exit 0 ;;
        missing|stale|direct) echo "ARCH_TEMPLATE_REBUILD: $reuse" ;;
        *) die 'Unexpected template check result.' ;;
    esac
fi
if [[ "${1:-}" == --games ]]; then
    bash "$root/arch/graphics/build.sh" --with-i686 "${3:-}"
else
    bash "$root/arch/graphics/build.sh"
fi
flavor=development
images="$root/out/arch/images"
if [[ "${1:-}" == --personal || "${1:-}" == --games ]]; then
    flavor="${1#--}"
    images="$root/out/arch/$flavor-base/images"
    command -v rustc >/dev/null || die 'The personal profile needs rustc in Linux (1.70 or later).'
    stage="$root/build/arch/$flavor"
    [[ ! -L "$stage" && ! -L "$root/out/arch/$flavor-base" ]] || die 'Unsafe personal build directory.'
    mkdir -p "$stage" "$root/out/arch/$flavor-base"
    temp="$(mktemp "$stage/.seat.XXXXXXXX")"
    trap 'rm -f -- "$temp"' EXIT
    rustc --edition 2021 -D warnings -C opt-level=s -C strip=symbols -C panic=abort \
        --remap-path-prefix="$root"=. "$root/personal/seat.rs" -o "$temp"
    [[ ! -L "$stage/seat" && ( ! -e "$stage/seat" || -f "$stage/seat" ) ]] || die 'Unsafe helper path.'
    mv -T -- "$temp" "$stage/seat"
    if [[ "$flavor" == games ]]; then
        temp="$(mktemp "$stage/.frame-log.XXXXXXXX")"
        rustc --edition 2021 -D warnings -C opt-level=s -C strip=symbols -C panic=abort \
            --remap-path-prefix="$root"=. "$root/games/frame_log.rs" -o "$temp"
        [[ ! -L "$stage/frame-log" && ( ! -e "$stage/frame-log" || -f "$stage/frame-log" ) ]] ||
            die 'Unsafe frame-log helper path.'
        mv -T -- "$temp" "$stage/frame-log"
    fi
    trap - EXIT
fi
echo 'Собираю отдельный диск NekoOS с готовыми пакетами Arch и рабочим столом Xfce.'
if [[ -n "${WSL_DISTRO_NAME:-}" ]] && command -v wsl.exe >/dev/null; then
    wsl.exe -d "$WSL_DISTRO_NAME" -u root -- \
        bash "$root/scripts/arch-build-root.sh" "$root" "$uid" "$gid" "$flavor"
else
    command -v sudo >/dev/null || die 'sudo is required for the isolated image helper outside WSL.'
    sudo -- bash "$root/scripts/arch-build-root.sh" "$root" "$uid" "$gid" "$flavor"
fi
[[ -d "$images" && ! -L "$images" && -f "$images/SHA256SUMS" && ! -L "$images/SHA256SUMS" ]] ||
    die 'The Arch image helper did not publish safe image outputs.'
(cd "$images" && sha256sum --strict -c SHA256SUMS)
echo "ARCH_BUILD_READY: ${images#"$root"/}/system-template.img"
