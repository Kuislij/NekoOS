#!/usr/bin/env bash
# Inside the Arch image, with the packaged GTK headers and toolchain.
set -euo pipefail
cd /usr/local/lib/nekoos/apps
clean=(/usr/bin/env -i HOME=/ PATH=/usr/bin LC_ALL=C)
"${clean[@]}" /usr/bin/pkg-config --exists gtk+-3.0 jansson
read -r -a flags <<< "$("${clean[@]}" /usr/bin/pkg-config --cflags --libs gtk+-3.0 jansson)"
"${clean[@]}" /usr/bin/cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
    -fstack-protector-strong -D_FORTIFY_SOURCE=3 -o neko-apps-gtk catalog.c "${flags[@]}"
chmod 0755 /usr/local/bin/neko-apps neko-apps-gtk arch_app.py
/usr/local/bin/neko-apps search --json >/dev/null
