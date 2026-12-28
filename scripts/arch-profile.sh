#!/usr/bin/env bash
# Produce the same snapshot.txt for the root builder and the unprivileged cache check.
set -euo pipefail
export LC_ALL=C
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
source "$root/arch/sources.sh"
profile_hash="$(
    cd "$root"
    { printf '%s\n%s\n' "$ARCH_BOOTSTRAP_SHA256" "$ARCH_REPOSITORY_SNAPSHOT";
      sha256sum scripts/arch-build-root.sh scripts/arch-profile.sh tools/arch_snapshot.py;
      find arch -type f -print0 | sort -z | xargs -0 sha256sum;
      find arch -type l -printf '%P -> %l\n' | sort; } | sha256sum | cut -d' ' -f1
)"
printf 'bootstrap=%s\nrepository_snapshot=%s\nprofile_sha256=%s\nruntime_mirror=%s\n' \
    "$ARCH_BOOTSTRAP_VERSION" "$ARCH_REPOSITORY_SNAPSHOT" "$profile_hash" "$ARCH_RUNTIME_MIRROR"
