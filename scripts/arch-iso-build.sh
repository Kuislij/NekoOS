#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
usage() { echo 'Usage: bash os arch iso build [--gpu [--toolchain32 DIR]]' >&2; exit 2; }
profile=live
name=iso
compiler=()
verify=()
if (( $# )); then
    [[ $1 == --gpu ]] || usage
    profile=live-gpu
    name=iso-gpu
    compiler=(--with-i686)
    verify=(--gpu)
    shift
    if (( $# )); then
        [[ $# == 2 && $1 == --toolchain32 && -n "$2" ]] || usage
        compiler+=("$(realpath -e -- "$2")")
    fi
fi
bash "$root/scripts/arch-build.sh" --bootstrap-only
bash "$root/arch/graphics/build.sh" "${compiler[@]}"
log="build/logs/arch-$name-build.log"
echo "Собираю NekoOS $profile. Подробный журнал в $log"
python3 - "$root" "$(id -u)" "$(id -g)" "${WSL_DISTRO_NAME:-}" "$profile" "$log" <<'PY'
from pathlib import Path
import shutil, subprocess, sys
root = Path(sys.argv[1])
sys.path.insert(0, str(root / 'tools'))
from arch_vm import open_guarded_log
helper = ['bash', str(root / 'scripts/arch-iso-build-root.sh'), str(root), sys.argv[2], sys.argv[3], sys.argv[5]]
command = (['wsl.exe', '-d', sys.argv[4], '-u', 'root', '--'] + helper
           if sys.argv[4] and shutil.which('wsl.exe') else ['sudo', '--'] + helper)
with open_guarded_log(root / sys.argv[6]) as output:
    subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, check=True)
PY
python3 "$root/tools/arch_iso.py" verify "${verify[@]}"
echo "NEKO_LIVE_ISO_BUILT: out/arch/$name/nekoos-live-x86_64.iso"
