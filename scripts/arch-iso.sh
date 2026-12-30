#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
case "${1:-help}" in
  build) exec bash "$root/scripts/arch-iso-build.sh" "${@:2}" ;;
  report) exec python3 -B "$root/tools/arch_live_report.py" "${@:2}" ;;
  ventoy) exec python3 -IB "$root/tools/arch_ventoy.py" "${@:2}" ;;
  test-secure-boot) exec python3 -IB "$root/tools/arch_ovmf.py" "${@:2}" ;;
  run|test|verify) exec python3 "$root/tools/arch_iso.py" "$@" ;;
  help|--help|-h) printf 'NekoOS Live ISO\nUsage: bash os arch iso build\n       bash os arch iso run [--no-build] [--headless] [--uefi] [--usb]\n       bash os arch iso test [--no-build] [--headless] [--apps] [--archives] [--disks] [--graphics] [--build-info] [--timeout SECONDS]\n       bash os arch iso ventoy --archive TAR_GZ --recovery DIR --testing DIR --replacement DIR\n       bash os arch iso ventoy --verify REPORT [--commit FULL_SHA]\n       bash os arch iso test-secure-boot --previous DIR --candidate DIR [--timeout SECONDS]\n       bash os arch iso test-secure-boot --verify REPORT [--commit FULL_SHA]\n       bash os arch iso report SUMMARY [--commit FULL_SHA [--check-artifact]] [--require-graphics] [--require-build-info] [--json]\n' ;;
  *) echo "Unknown ISO action: $1" >&2; exit 2 ;;
esac
