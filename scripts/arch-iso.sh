#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
case "${1:-help}" in
  build) exec bash "$root/scripts/arch-iso-build.sh" "${@:2}" ;;
  gpu-report) exec python3 -IB "$root/tools/arch_gpu_report.py" "${@:2}" ;;
  report) exec python3 -B "$root/tools/arch_live_report.py" "${@:2}" ;;
  ventoy) exec python3 -IB "$root/tools/arch_ventoy.py" "${@:2}" ;;
  test-secure-boot) exec python3 -IB "$root/tools/arch_ovmf.py" "${@:2}" ;;
  run|test|verify) exec python3 "$root/tools/arch_iso.py" "$@" ;;
  help|--help|-h) cat <<'HELP'
NekoOS Live ISO
Usage: bash os arch iso build [--gpu [--toolchain32 DIR]]
       bash os arch iso verify [--gpu]
       bash os arch iso run [--gpu] [--no-build] [--headless] [--uefi] [--usb]
       bash os arch iso test [--gpu] [--no-build] [--headless] [--apps] [--archives] [--disks] [--graphics] [--build-info] [--timeout SECONDS]
       bash os arch iso ventoy --archive TAR_GZ --recovery DIR --testing DIR --replacement DIR
       bash os arch iso ventoy --verify REPORT [--commit FULL_SHA]
       bash os arch iso test-secure-boot --previous DIR --candidate DIR [--timeout SECONDS]
       bash os arch iso test-secure-boot --verify REPORT [--commit FULL_SHA]
       bash os arch iso gpu-report FILE [--reference SUMMARY] [--json]
       bash os arch iso report SUMMARY [--commit FULL_SHA [--check-artifact]] [--require-graphics] [--require-build-info] [--require-gpu] [--json]
HELP
    ;;
  *) echo "Unknown ISO action: $1" >&2; exit 2 ;;
esac
