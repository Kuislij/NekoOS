#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 || ( "${1:-}" != --development && "${1:-}" != --personal ) ]]; then
    printf 'Usage: setup-desktop.sh --development|--personal (inside the new Arch image)\n' >&2
    exit 2
fi
if [[ $(id -u) != 0 || ! -f /etc/arch-release || ! -f /usr/share/xsessions/xfce.desktop || ! -f /usr/share/nekoos/os-release ]]; then
    printf 'NekoOS setup requires the prepared Arch desktop image as root.\n' >&2
    exit 1
fi

locale-gen
ln -sf /usr/share/zoneinfo/Europe/Moscow /etc/localtime

if [[ "$1" == --personal ]]; then
    [[ -x /usr/local/lib/nekoos/neko-seat && "$(cat /usr/share/nekoos/profile)" == personal ]]
    if getent passwd neko >/dev/null || getent passwd 1000 >/dev/null ||
       grep -REq '^[[:space:]]*autologin-' /etc/lightdm/lightdm.conf.d/; then
        printf 'The installed profile requires a clean system without demo accounts.\n' >&2
        exit 1
    fi
    rm -- /etc/systemd/system/serial-getty@ttyS0.service.d/autologin.conf /etc/profile.d/neko-serial-ready.sh
    systemctl mask serial-getty@ttyS0.service
    systemctl enable neko-seat.service neko-account.path
    install -d -m 0755 /etc/nekoos
    account=root
    neko_home=/etc/skel
else
    # These credentials belong only to development and ephemeral Live sessions.
    [[ ! -e /usr/local/lib/nekoos/neko-seat ]]
    getent group autologin >/dev/null || groupadd --system autologin
    if ! id neko >/dev/null 2>&1; then
        useradd --create-home --uid 1000 --user-group --groups wheel,autologin --shell /bin/bash --comment 'NekoOS' neko
    else
        usermod --append --groups wheel,autologin --shell /bin/bash neko
    fi
    printf 'neko:neko\n' | chpasswd
    systemctl enable serial-getty@ttyS0.service
    account=neko
    neko_home=$(getent passwd neko | cut -d: -f6)
fi
passwd --lock root
chown root:root /etc/sudoers.d /etc/sudoers.d/10-nekoos-wheel
chmod 0755 /etc/sudoers.d
chmod 0440 /etc/sudoers.d/10-nekoos-wheel
visudo --check --file /etc/sudoers

for directory in Desktop Documents Downloads Templates Public Music Pictures Videos; do
    install -d -m 0755 -o "$account" -g "$account" "$neko_home/$directory"
done
for directory in .config .config/xfce4 .config/xfce4/xfconf .config/xfce4/xfconf/xfce-perchannel-xml; do
    install -d -m 0755 -o "$account" -g "$account" "$neko_home/$directory"
done
panel_config="$neko_home/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml"
if [[ ! -e "$panel_config" && ! -L "$panel_config" ]]; then
    panel_template=$(mktemp)
    python3 -IB /usr/local/lib/nekoos/apps/panel.py < /etc/xdg/xfce4/panel/default.xml > "$panel_template"
    install -m 0644 -o "$account" -g "$account" "$panel_template" "$panel_config"
    rm -f -- "$panel_template"
fi
chmod 0755 /usr/local/lib/nekoos/setup-desktop.sh /usr/local/lib/nekoos/desktop-first-login.sh
chmod 0755 /usr/local/bin/neko-update /usr/local/bin/neko-graphics /usr/local/lib/nekoos/graphics/probe
bash /usr/local/lib/nekoos/apps/build.sh
(
    cd /usr/local/lib/nekoos
    clean=(/usr/bin/env -i HOME=/ PATH=/usr/bin LC_ALL=C)
    "${clean[@]}" /usr/bin/pkg-config --exists 'libwnck-3.0 >= 43'
    read -r -a flags <<< "$("${clean[@]}" /usr/bin/pkg-config --cflags --libs libwnck-3.0)"
    "${clean[@]}" /usr/bin/cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
        -fstack-protector-strong -D_FORTIFY_SOURCE=3 -o fit-windows fit-windows.c "${flags[@]}"
    chmod 0755 fit-windows
    if [[ "$1" == --personal ]]; then
        "${clean[@]}" /usr/bin/cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
            -fstack-protector-strong -D_FORTIFY_SOURCE=3 -o greeter-focus greeter-focus.c -lX11
        chmod 0755 greeter-focus
    fi
)

# Upstream grub-mkconfig reads /etc/default/grub, not grub.d drop-ins.
# Source our small override explicitly, keeping the packaged defaults.
grub_override='. /etc/default/grub.d/50-nekoos.cfg'
if ! grep -qFx "$grub_override" /etc/default/grub; then
    printf '\n%s\n' "$grub_override" >> /etc/default/grub
fi

# /etc/os-release is a distribution override. Keep Arch's package-owned
# /usr/lib/os-release untouched, including when /etc began as its symlink.
install -m 0644 /usr/share/nekoos/os-release /etc/os-release.neko-new
mv -fT /etc/os-release.neko-new /etc/os-release

systemctl enable NetworkManager.service lightdm.service
systemctl set-default graphical.target
if [[ "$1" == --personal ]]; then
    /usr/local/lib/nekoos/neko-seat --check-boot-order
fi
printf 'NEKO_ARCH_DESKTOP_CONFIGURED\n'
