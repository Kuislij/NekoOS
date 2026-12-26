#!/usr/bin/env bash
# Inside the Arch image, with the packaged GTK headers and toolchain.
set -euo pipefail
cd /usr/local/lib/nekoos/apps
pkg-config --exists gtk+-3.0 jansson
read -r -a flags <<< "$(pkg-config --cflags --libs gtk+-3.0 jansson)"
cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
    -fstack-protector-strong -D_FORTIFY_SOURCE=3 -o neko-apps-gtk catalog.c "${flags[@]}"
chmod 0755 /usr/local/bin/neko-apps neko-apps-gtk
/usr/local/bin/neko-apps search --json >/dev/null
