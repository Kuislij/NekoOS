#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
case "${1:-help}" in
    update) exec bash "$root/scripts/arch-update.sh" "${@:2}" ;;
    personal) exec python3 -B "$root/tools/arch_personal.py" "${@:2}" ;;
    apps)
        if [[ ${2:-} == --managed ]]; then
            exec python3 -IB "$root/tools/arch_managed_apps.py" "${@:3}"
        fi
        exec python3 -IB "$root/arch/airootfs/usr/local/lib/nekoos/apps/neko_apps.py" "${@:2}" ;;
    iso) exec bash "$root/scripts/arch-iso.sh" "${@:2}" ;;
    build) exec bash "$root/scripts/arch-build.sh" "${@:2}" ;;
    run|test) exec python3 "$root/tools/arch_vm.py" "$@" ;;
    measure) exec python3 -B "$root/tools/arch_measure.py" "${@:2}" ;;
    backup|check-backup|restore) exec python3 "$root/tools/arch_backup.py" "$@" ;;
    test-persistence) exec python3 "$root/tools/arch_persistence_test.py" "${@:2}" ;;
    test-apps) exec python3 -B "$root/tools/arch_apps_test.py" "${@:2}" ;;
    test-center) exec python3 -B "$root/tools/arch_center_test.py" "${@:2}" ;;
    test-archives) exec python3 -B "$root/tools/arch_archives.py" "${@:2}" ;;
    test-input) exec python3 -B "$root/tools/arch_input.py" "${@:2}" ;;
    test-settings) exec python3 -B "$root/tools/arch_workstation.py" "${@:2}" ;;
    test-graphics) exec python3 -IB "$root/tools/arch_graphics_test.py" "${@:2}" ;;
    test-drivers) exec python3 -IB "$root/tools/arch_driver_test.py" "${@:2}" ;;
    test-render)
        if [[ ${2:-} == --wsl-runtime || ${2:-} == --wsl-proton ]]; then
            exec python3 -IB "$root/tools/arch_runtime_test.py" "${@:2}"
        fi
        if [[ ${2:-} == --wsl-game ]]; then
            exec python3 -IB "$root/tools/arch_virgl_game.py" "${@:3}"
        fi
        if [[ ${2:-} == --wsl-vm ]]; then
            exec python3 -IB "$root/tools/arch_virgl_test.py" "${@:3}"
        fi
        if [[ ${2:-} == --wsl-venus-window || ${2:-} == --wsl-venus-cube ]]; then
            exec python3 -IB "$root/tools/arch_venus_window.py" "${2#--wsl-venus-}" "${@:3}"
        fi
        if [[ ${2:-} == --wsl-venus ]]; then
            exec python3 -IB "$root/tools/arch_venus.py" "${@:3}"
        fi
        if [[ ${2:-} == --wsl-vulkan ]]; then
            exec python3 -IB "$root/tools/arch_wsl_vulkan.py" "${@:3}"
        fi
        if [[ ${2:-} == --wsl-gpu ]]; then
            exec python3 -IB "$root/tools/arch_wsl_frames.py" "${@:3}"
        fi
        exec python3 -IB "$root/tools/arch_render_test.py" "${@:2}" ;;
    test-video) exec python3 -IB "$root/tools/arch_video_test.py" "${@:2}" ;;
    test-wind) exec python3 -IB "$root/tools/arch_wind.py" "${@:2}" ;;
    test-intro) exec python3 -IB "$root/tools/arch_harbor.py" "${@:2}" ;;
    test-windows) exec python3 -B "$root/tools/arch_windows_test.py" "${@:2}" ;;
    test-windows-preview) exec python3 -IB "$root/tools/arch_windows_preview.py" "${@:2}" ;;
    test-windows-update) exec python3 -B "$root/tools/arch_windows_update.py" "${@:2}" ;;
    help|--help|-h) printf 'NekoOS on Arch\nUsage: bash os arch build [--reuse]\n       bash os arch personal {build|window|create|run|verify|status|plan|prepare|activate|rollback|discard|test|test-window|test-lock} [OPTIONS]\n       bash os arch apps {search|show|plan|pin|unpin|open|list|install|remove|access|preview} [OPTIONS]\n       bash os arch apps --managed {search|show|plan|list|install|update|remove} [ID] [--confirm] [--json]\n       bash os arch test-apps [--installed-client] [--timeout SECONDS]\n       bash os arch test-center [--timeout SECONDS]\n       bash os arch test-archives [--timeout SECONDS]\n       bash os arch test-windows --kit DIRECTORY [--runner|--profiles|--desktop|--access|--window-access|--packages|--setup-desktop|--games|--local-files|--components|--providers|--documents|--seamless|--trace|--native|--pair|--collisions|--history DIRECTORY] [--legacy-archive 7za920.zip] [--rebuild] [--timeout SECONDS]\n       bash os arch test-windows-preview --package DIRECTORY [--games DIRECTORY [--upgrade-from DIRECTORY]|--local DIRECTORY] [--timeout SECONDS]\n       bash os arch test-windows-update --kit DIRECTORY --games DIRECTORY [--require-kvm|--check-current REPORT] [--timeout SECONDS]\n       bash os arch test-input [--profile plain|managed|both] [--timeout SECONDS]\n       bash os arch test-settings [--timeout SECONDS]\n       bash os arch test-drivers [--video [--cpus 2|4]] (--download | --packages DIR) [--toolchain32 DIR] [--timeout SECONDS]\n       bash os arch test-drivers [--video] --verify REPORT [--commit SHA]\n       bash os arch test-video (--desktop [--quick-replay] [--cpus 2|4] | --cpu | --wsl-rtx3050 | --wsl-rtx3050-window) [--timeout SECONDS]\n       bash os arch test-video --verify REPORT [--commit SHA]\n       bash os arch test-intro (--clip | --reference KIT)\n       bash os arch test-intro --build-modules NEW_DIR --cache CACHE [--download]\n       bash os arch test-intro --guest KIT --tide TIDE --modules MODULES --cache CACHE [--download] [--timeout SECONDS]\n       bash os arch test-intro --verify REPORT [--commit SHA]\n       bash os arch test-wind --reference KIT\n       bash os arch test-wind --guest KIT --packages PRIVATE_CACHE [--download] [--timeout SECONDS]\n       bash os arch test-wind --verify REPORT [--commit SHA] [--measurements]\n       bash os arch test-render [--wsl-vm] (--download | --packages DIR) [--toolchain32 DIR] [--timeout SECONDS]\n       bash os arch test-render [--wsl-vm] --verify REPORT [--commit SHA]\n       bash os arch test-render --wsl-game (--download | --packages DIR | --verify REPORT [--commit SHA])\n       bash os arch test-render --wsl-runtime (--download | --packages DIR | --verify REPORT [--commit SHA]) [--timeout SECONDS]\n       bash os arch test-render --wsl-proton (--download | --packages DIR | --verify REPORT [--commit SHA]) [--timeout SECONDS]\n       bash os arch test-render --wsl-vulkan (--download | --packages DIR | --verify REPORT [--commit SHA])\n       bash os arch test-render --wsl-venus-window (--download | --packages DIR) [--toolchain32 DIR] [--timeout SECONDS]\n       bash os arch test-render --wsl-venus-cube (--download | --packages DIR) [--timeout SECONDS]\n       bash os arch test-render --wsl-venus (--download | --packages DIR) [--toolchain32 DIR] [--timeout SECONDS]\n       bash os arch test-render --wsl-venus --verify REPORT [--commit SHA]\n       bash os arch test-render --wsl-gpu (--measure | --verify REPORT [--commit SHA])\n       bash os arch test-graphics [--timeout SECONDS | --verify REPORT [--commit HASH]]\n       bash os arch run [--cpus 2|4] [--headless] [--no-build] [--uefi] [--offline] [--profile NAME|--new-profile NAME]\n       bash os arch test [--headless] [--no-build] [--uefi] [--timeout SECONDS] [--offline|--require-https]\n       bash os arch test --no-build --network-cases\n       bash os arch test --no-build --boot-menu\n       bash os arch measure storage [--json]\n       bash os arch measure desktop --tag NAME [--pairs N] [--profile both|nekoos|arch-xfce]\n       bash os arch measure countdown --tag NAME [--pairs N]\n       bash os arch measure latency --tag NAME [--boots N]\n       bash os arch measure limits BASE.json [--component boot|applications|idle|latency|all] [--json]\n       bash os arch measure compare BASE.json CANDIDATE.json [--component boot|applications|idle|latency|all] [--json]\n       bash os arch measure peak JOB [--timeline TAG]\n       bash os arch measure session --tag NAME [--pairs N] [--network both|online|offline] [--experiment baseline|immediate|vm-initrd]\n       bash os arch measure catalog --tag NAME [--pairs N] [--compare|--compare-owner]\n       bash os arch measure session-report FILE [--check-sources] [--require-gain] [--json]\n       bash os arch test-persistence\n       bash os arch backup DIRECTORY [--profile NAME]\n       bash os arch check-backup DIRECTORY [--sha256 DIGEST]\n       bash os arch restore DIRECTORY --profile NAME [--sha256 DIGEST]\n       bash os arch iso {build|run|test|verify}\n       bash os arch update {init|center|status|plan|check-release|prepare|activate|rollback|discard|run|verify|test|test-boot|test-disks|test-space|test-chain|test-packages|test-apps|test-center|test-window|test-flatpak|cache-plan|clean-cache|test-cache|test-cache-window}\n       bash os arch update activate --replace-previous\n' ;;
    *) printf 'Unknown Arch command: %s\n' "$1" >&2; exit 2 ;;
esac
