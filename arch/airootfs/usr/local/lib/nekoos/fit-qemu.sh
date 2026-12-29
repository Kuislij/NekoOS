#!/usr/bin/env bash
# Xfwm publishes a new geometry on XRandR changes. Wait for events rather
# than polling, and leave the resolution and panel settings to the user.
set -u
export LC_ALL=C
[[ -n ${DISPLAY:-} && ${XDG_SESSION_TYPE:-x11} == x11 ]] || exit 0
case "$(systemd-detect-virt --vm)" in
    kvm|qemu) ;;
    *) exit 0 ;;
esac

single_output() {
    xrandr --query | awk -v mode="$1"x"$2" '
        $2 == "connected" {
            n++
            geometry = ($3 == "primary" ? $4 : $3)
            if ($1 ~ /^Virtual-?[0-9]+$/ && geometry == mode "+0+0") active++
        }
        END { exit !(n == 1 && active == 1) }'
}

previous_w=0
previous_h=0
# Keep the last stable size across a burst so that a window that no longer
# fits the intermediate size still qualifies for the final correction.
{
    while IFS= read -r event; do
        if (( previous_w )); then
            while IFS= read -r -t 0.22 newer; do event=$newer; done
        fi
        if [[ $event =~ ^_NET_DESKTOP_GEOMETRY\ =\ ([1-9][0-9]{0,4}),\ ([1-9][0-9]{0,4})$ ]]; then
            w=${BASH_REMATCH[1]}
            h=${BASH_REMATCH[2]}
            if (( w <= 65535 && h <= 65535 )) && single_output "$w" "$h"; then
                if (( previous_w > w || previous_h > h )); then
                    "${BASH_SOURCE[0]%/*}/fit-windows" "$previous_w" "$previous_h" "$w" "$h"
                fi
                previous_w=$w
                previous_h=$h
                continue
            fi
        fi
        previous_w=0
        previous_h=0
    done
} < <(stdbuf -oL xprop -spy -root -notype _NET_DESKTOP_GEOMETRY)
