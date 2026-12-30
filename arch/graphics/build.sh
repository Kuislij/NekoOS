#!/usr/bin/env bash
# Compile the guest probe without running a compiler as root or adding it to the guest.
set -euo pipefail
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"
[[ $# == 0 && $EUID != 0 && "$root" != /mnt/* && "$(uname -sm)" == "Linux x86_64" ]] ||
    die 'Compile the graphics probe as an ordinary Linux user in the Linux workspace.'
command -v rustc >/dev/null || die 'The graphics probe needs rustc in Linux (1.70 or later).'
for path in build build/arch; do
    [[ -d "$path" && ! -L "$path" ]] || die 'Run the Arch bootstrap before building the probe.'
done
lock=build/arch/.build.lock
[[ -f "$lock" && ! -L "$lock" ]] || die 'Missing or unsafe build lock.'
exec 9>>"$lock"
flock -n 9 || die 'The build directory is in use.'
output=build/arch/graphics-probe
[[ ! -L "$output" && ( ! -e "$output" || -f "$output" ) ]] || die 'Unsafe graphics probe path.'
work="$(mktemp -d build/arch/.graphics.XXXXXXXX)"
trap 'rm -f -- "$work/probe"; rmdir -- "$work"' EXIT
rustc --edition 2021 -D warnings -C opt-level=s -C strip=symbols -C panic=abort \
    --remap-path-prefix="$root"=. arch/graphics/probe.rs -o "$work/probe"
chmod 0755 "$work/probe"
if [[ ! -f "$output" ]] || ! cmp -s "$work/probe" "$output"; then
    mv -T -- "$work/probe" "$output"
fi
