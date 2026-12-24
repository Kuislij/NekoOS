#!/usr/bin/env bash
# VBoxDRMClient advertises a preferred mode when the host window changes.
# Xfce can retain the old X11 mode, leaving borders or a clipped desktop.
set -u
export LC_ALL=C
[[ -n ${DISPLAY:-} && ${XDG_SESSION_TYPE:-x11} == x11 ]] || exit 0
[[ $(systemd-detect-virt --vm) == oracle ]] || exit 0

fit_window() {
    local output
    # Leave disabled outputs, multiple monitors and already fitted modes alone.
    output=$(xrandr --query | awk '
        /^[^[:space:]]/ {
            connected = ($2 == "connected")
            if (connected) {
                count++
                name = $1
                # The current mode can disappear from the list on hotplug.
                geometry = ($3 == "primary" ? $4 : $3)
                if (sub(/[+-][0-9]+[+-][0-9]+$/, "", geometry)) active = geometry
            }
            next
        }
        connected && $1 ~ /^[0-9]+x[0-9]+$/ {
            if (index($0, "+")) preferred = $1
        }
        END {
            if (count == 1 && name ~ /^Virtual-?[0-9]+$/ &&
                active && preferred && active != preferred) print name
        }')
    if [[ -n $output ]]; then
        xrandr --output "$output" --preferred
    fi
}

# Subscribe before the first query. Coalesce bursts while dragging the window.
{
    fit_window
    while IFS= read -r line; do
        [[ $line == HOTPLUG=1 ]] || continue
        while IFS= read -r -t 0.20 line; do :; done
        fit_window
    done
} < <(stdbuf -oL udevadm monitor --kernel --subsystem-match=drm --property)
