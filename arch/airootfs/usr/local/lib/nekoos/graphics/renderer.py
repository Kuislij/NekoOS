"""Short-lived GL probe. The desktop process stays usable if a driver hangs or fails."""
import ctypes as c
import json
import os
import re
import resource


def name(raw):
    # A model is useful. PCI bus coordinates, UUIDs and control sequences are not.
    display = re.sub(r'\b[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]\b', '', raw, flags=re.I)
    display = re.sub(r'(?:GPU-)?[0-9a-f-]{20,}', '', display, flags=re.I)
    return ' '.join(''.join(i for i in display if i.isprintable()).split())[:128]


def function(lib, symbol, result, *args):
    method = getattr(lib, symbol)
    method.argtypes = args
    method.restype = result
    return method


def mesa(gl, screen):
    """Ask the current context, never the first device or the X server's default renderer."""
    display = function(gl, 'glXGetCurrentDisplay', c.c_void_p)()
    if not display:
        return None, None
    extensions = function(gl, 'glXQueryExtensionsString', c.c_char_p, c.c_void_p, c.c_int)
    if b'GLX_MESA_query_renderer' not in (extensions(display, screen) or b'').split():
        return None, None
    proc = function(gl, 'glXGetProcAddressARB', c.c_void_p, c.c_char_p)
    address = proc(b'glXQueryCurrentRendererIntegerMESA')
    if not address:
        return None, None
    query = c.CFUNCTYPE(c.c_int, c.c_int, c.POINTER(c.c_uint))(address)

    def number(attribute):
        value = c.c_uint()
        return value.value if query(attribute, c.byref(value)) else None

    accelerated = number(0x8186)
    vendor, device = number(0x8183), number(0x8184)
    if accelerated not in (0, 1):
        return None, None
    if accelerated and all(v is not None and 0 < v < 0xffff for v in (vendor, device)):
        return True, f'{vendor:04x}:{device:04x}'
    return bool(accelerated), None


def current():
    # Keep driver caches, Gtk preferences and crash dumps out of the user's profile.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ.update(GSETTINGS_BACKEND='memory', MESA_SHADER_CACHE_DISABLE='true',
                      __GL_SHADER_DISK_CACHE='0', GTK_A11Y='none')
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    gi.require_version('GdkX11', '3.0')
    from gi.repository import Gdk, GdkX11, Gtk
    if not Gtk.init_check()[0]:
        raise RuntimeError('No display')
    window = Gtk.Window(type=Gtk.WindowType.POPUP)
    window.set_default_size(4, 4)
    window.realize()
    try:
        context = window.get_window().create_gl_context()
        context.realize()
        context.make_current()
        gl = c.CDLL('libGL.so.1')
        get = function(gl, 'glGetString', c.c_char_p, c.c_uint)
        raw = get(0x1F01)
        if not raw:
            raise RuntimeError('No current OpenGL renderer')
        label = name(raw.decode('utf-8', 'replace'))
        if not label:
            raise RuntimeError('No renderer name')
        screen = window.get_screen()
        enabled, pci = mesa(gl, screen.get_screen_number()) if isinstance(screen, GdkX11.X11Screen) else (None, None)
        if re.search(r'llvmpipe|softpipe|swrast|software rasterizer|swiftshader', label, re.I):
            return dict(renderer=label, mode='software', pci=None)
        return dict(renderer=label, mode={True: 'accelerated', False: 'software', None: 'unknown'}[enabled],
                    pci=pci)
    finally:
        Gdk.GLContext.clear_current()
        window.destroy()


if __name__ == '__main__':
    print(json.dumps(current(), ensure_ascii=False))
