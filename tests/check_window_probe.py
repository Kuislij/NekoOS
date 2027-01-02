"""Active XRes, Damage and Present trial on a private Xvfb screen, without a desktop."""
import ctypes as c
import os
import re
import select
import subprocess as sp
import sys
import time

ptr, xid, u32, i16, u64 = c.c_void_p, c.c_ulong, c.c_uint32, c.c_int16, c.c_uint64
x = c.CDLL('libX11.so.6')
bridge = c.CDLL('libX11-xcb.so.1')
present = c.CDLL('libxcb-present.so.0')
xcb = c.CDLL('libxcb.so.1')


def api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def draw_window():
    dpy = api(x, 'XOpenDisplay', ptr, ptr)(None)
    assert dpy
    try:
        connection = api(bridge, 'XGetXCBConnection', ptr, ptr)(dpy)
        root = api(x, 'XDefaultRootWindow', xid, ptr)(dpy)
        depth = api(x, 'XDefaultDepth', c.c_int, ptr, c.c_int)(dpy, 0)
        window = api(x, 'XCreateSimpleWindow', xid, ptr, xid, c.c_int, c.c_int, u32, u32,
                     u32, xid, xid)(dpy, root, 40, 50, 320, 220, 0, 0, 0)
        api(x, 'XStoreName', c.c_int, ptr, xid, c.c_char_p)(dpy, window, b'Neko fixture')
        api(x, 'XMapWindow', c.c_int, ptr, xid)(dpy, window)
        sync = api(x, 'XSync', c.c_int, ptr, c.c_int)
        sync(dpy, 0)
        api(x, 'XSetInputFocus', c.c_int, ptr, xid, c.c_int, xid)(dpy, window, 2, 0)
        gc = api(x, 'XCreateGC', ptr, ptr, xid, xid, ptr)(dpy, window, 0, None)
        pixmaps = []
        for color in (0x246CB5, 0x17AB95):
            pix = api(x, 'XCreatePixmap', xid, ptr, xid, u32, u32, u32)(dpy, window, 320, 220, depth)
            api(x, 'XSetForeground', c.c_int, ptr, ptr, xid)(dpy, gc, color)
            api(x, 'XFillRectangle', c.c_int, ptr, xid, ptr, c.c_int, c.c_int, u32, u32)(
                dpy, pix, gc, 0, 0, 320, 220)
            pixmaps.append(pix)
        sync(dpy, 0)
        draw = api(present, 'xcb_present_pixmap_checked', u32, ptr, u32, u32, u32, u32, u32,
                   i16, i16, u32, u32, u32, u32, u64, u64, u64, u32, ptr)
        check = api(xcb, 'xcb_request_check', ptr, ptr, u32)
        for index in range(600):
            serial = draw(connection, window, pixmaps[index % 2], index, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, None)
            assert not check(connection, serial)
            if index == 2:
                print('READY', flush=True)
            if select.select([sys.stdin.buffer], [], [], .032)[0]:
                if sys.stdin.buffer.read(1) != b'x':
                    break
                x.XSetInputFocus(dpy, 1, 2, 0)  # PointerRoot has no client.
                sync(dpy, 0)
    finally:
        api(x, 'XCloseDisplay', c.c_int, ptr)(dpy)


def check(probe):
    with sp.Popen([sys.executable, '-IB', __file__, '--draw'], stdin=sp.PIPE, stdout=sp.PIPE,
                  env=dict(os.environ, SteamAppId='620', NEKO_TEST_PRIVATE='not-for-logs')) as child:
        try:
            assert select.select([child.stdout], [], [], 5)[0] and child.stdout.readline() == b'READY\n'
            args = [probe, '--window-gpu']
            wrong = sp.run([*args, '621'], timeout=10, capture_output=True)
            assert wrong.returncode == 1 and wrong.stdout == b'UNAVAILABLE appid\n' and not wrong.stderr
            row = sp.run([*args, '620'], timeout=10, capture_output=True, check=True)
            match = re.fullmatch(rb'WINDOW1 steam unset ([0-9]+) ([0-9]+) none - - 0\n', row.stdout)
            assert not row.stderr and match and 1 < int(match[1]) <= 100 and 1 < int(match[2]) <= 100
            print('X11 pixmaps and coalesced updates', int(match[1]), int(match[2]))
            with sp.Popen(args, stdout=sp.PIPE, stderr=sp.PIPE) as read:
                time.sleep(.5)
                child.stdin.write(b'x')
                child.stdin.flush()
                assert read.communicate(timeout=10) == (b'UNAVAILABLE focus\n', b'') and read.returncode == 1
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=3)
            except sp.TimeoutExpired:
                child.kill()
                raise
        assert child.returncode == 0


if __name__ == '__main__':
    if len(sys.argv) != 2 or not __debug__ or os.getuid() == 0:
        raise SystemExit('Run as an ordinary user through xvfb-run')
    if sys.argv[1] == '--draw':
        draw_window()
    else:
        check(sys.argv[1])
