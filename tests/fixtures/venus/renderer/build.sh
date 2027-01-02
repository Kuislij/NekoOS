#!/bin/bash
# Called only by arch_venus_build.py in a private, offline build directory.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin LC_ALL=C HOME=/tmp
export SOURCE_DATE_EPOCH=1775000000 PYTHONDONTWRITEBYTECODE=1
test "$PWD" = /work
test "$(id -u)" != 0
test ! -e /dev/dxg
test ! -e /dev/dri

dpkg-source -x /inputs/virglrenderer_1.2.0-2ubuntu2.dsc src
patch --directory=src --batch --forward --fuzz=0 -p1 < /inputs/virglrenderer-1.2.0-staging.patch

mkdir dev
for deb in /inputs/*.deb; do
    dpkg-deb -x "$deb" dev
done
lib=/work/dev/usr/lib/x86_64-linux-gnu
for soname in libepoxy.so.0 libvulkan.so.1 libdrm.so.2; do
    test -f "/usr/lib/x86_64-linux-gnu/$soname"
    ln -s "/usr/lib/x86_64-linux-gnu/$soname" "$lib/$soname"
done
export PKG_CONFIG_SYSROOT_DIR=/work/dev
export PKG_CONFIG_LIBDIR="$lib/pkgconfig:/work/dev/usr/share/pkgconfig"
export LDFLAGS="-L$lib"
export CPPFLAGS='-I/work/dev/usr/include -ffile-prefix-map=/work=.'
export PYTHONPATH=/work/dev/usr/lib/python3/dist-packages
python3 -Bs /work/dev/usr/bin/meson setup --wrap-mode=nodownload --buildtype=release \
    --prefix=/usr -Dplatforms=[] -Dvenus=true -Dvideo=false -Drender-server=true \
    -Drender-server-worker=process -Dtests=false src obj
ninja -C obj -j2 server/virgl_render_server
readelf -d obj/server/virgl_render_server > dynamic
