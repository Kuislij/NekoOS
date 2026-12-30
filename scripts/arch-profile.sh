#!/usr/bin/env bash
# Produce the same snapshot.txt for the root builder and the unprivileged cache check.
set -euo pipefail
export LC_ALL=C
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
source "$root/arch/sources.sh"
flavor="${1:-development}"
[[ $# -le 1 && ( "$flavor" == development || "$flavor" == personal || "$flavor" == games ) ]] || exit 2
overlay_inputs() {
    # Match the builder's exclusions. Cached Python code contains host paths
    # and must neither reach the guest nor invalidate a verified template.
    find "$1" \( -name __pycache__ -o -name '*.py[co]' \) -prune -o -type f -print0 | sort -z | xargs -0 sha256sum
    find "$1" \( -name __pycache__ -o -name '*.py[co]' \) -prune -o -type l -printf '%P -> %l\n' | sort
}
profile_hash="$(
    cd "$root"
    { printf '%s\n%s\n' "$ARCH_BOOTSTRAP_SHA256" "$ARCH_REPOSITORY_SNAPSHOT";
      sha256sum scripts/arch-build-root.sh scripts/arch-profile.sh tools/arch_snapshot.py;
      overlay_inputs arch
      probe=build/arch/graphics-probe
      if [[ -L "$probe" || ( -e "$probe" && ! -f "$probe" ) ]]; then
          echo 'Unsafe graphics probe.' >&2
          exit 1
      elif [[ -f "$probe" ]]; then
          sha256sum "$probe"
      else
          printf 'graphics-probe=absent\n'
      fi
      if [[ "$flavor" != development ]]; then
          printf 'profile=%s\n' "$flavor"
          sha256sum "build/arch/$flavor/seat" personal/seat.rs
          overlay_inputs personal/airootfs
          if [[ "$flavor" == games ]]; then
              sha256sum live/packages.gpu.x86_64 build/arch/graphics-probe32
              sha256sum build/arch/games/frame-log
              overlay_inputs games
          fi
      fi; } | sha256sum | cut -d' ' -f1
)"
printf 'bootstrap=%s\nrepository_snapshot=%s\nprofile_sha256=%s\nruntime_mirror=%s\n' \
    "$ARCH_BOOTSTRAP_VERSION" "$ARCH_REPOSITORY_SNAPSHOT" "$profile_hash" "$ARCH_RUNTIME_MIRROR"
if [[ "$flavor" != development ]]; then printf 'profile=%s\n' "$flavor"; fi
