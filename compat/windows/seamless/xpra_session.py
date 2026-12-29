"""Local Xpra 6.4.4 X11 integration. Embedded by transport.rs, never loaded from HOME.

The upstream components are xpra/scripts/{main,server}.py, xpra/client/gtk3/client_base.py
and xpra/x11/models/core.py (Xpra project, GPL-2.0-or-later). Changes apply only
to the lifetime of the two private processes. See docs/windows-seamless.md.
"""
import ctypes
import os
import runpy
import sys


def label_groups(client, title):
    # Xfce uses the hidden group's title for collapsed task buttons.
    # A real parent (e.g. the document owning a dialog) keeps its own title.
    owner = client.get_group_leader

    def group(*args, **kw):
        window = owner(*args, **kw)
        if window is not None and window in client._group_leader_wids:
            window.set_title(title)
        return window

    client.get_group_leader = group
    return client


def active_window(model, root_set):
    # EWMH 3.8. Wine queries XA_WINDOW and ignores an equal CARDINAL.
    root_set('_NET_ACTIVE_WINDOW', 'window', model.xid)


def stale_window_size(model, proposed, counter, screen):
    """A late windowed configure can undo the completed fullscreen transition."""
    return (not counter and model.get_property('shown') and model.get_property('fullscreen')
            and tuple(model.get_property('geometry')) == (0, 0, *screen)
            and tuple(proposed[2:]) != tuple(screen))


def window_server(app):
    init_wm = app.init_wm
    configure = app.client_configure_window

    def local_configure(win, geometry, resize_counter=0):
        from xpra.x11.bindings.window import X11WindowBindings
        if win.get_property('fullscreen') and stale_window_size(
                win, geometry, resize_counter, X11WindowBindings().get_root_size()):
            return
        return configure(win, geometry, resize_counter)

    def start_wm():
        # Import X11 bindings only after Xpra has opened the private display.
        from xpra.x11.models import core

        def set_active(model):
            active_window(model, core.root_set)

        core.CoreX11WindowModel.set_active = set_active
        return init_wm()

    app.init_wm = start_wm
    app.client_configure_window = local_configure
    return app


def install(role, version):
    if version != '6.4.4':
        raise RuntimeError('Review window integration for this Xpra version')
    if role == 'attach':
        from xpra.scripts import main
        make_client = main.make_client
        title = os.environ['NEKO_TASK_TITLE']

        def local_client(opts):
            return label_groups(make_client(opts), title)

        main.make_client = local_client
    elif role == 'seamless':
        from xpra.scripts import server
        make_server = server.make_seamless_server

        def local_server(*args, **kw):
            return window_server(make_server(*args, **kw))

        server.make_seamless_server = local_server
    else:
        raise RuntimeError('Unexpected Xpra role')


if __name__ == '__main__':
    ctypes.CDLL('/usr/lib/libX11.so.6', mode=ctypes.RTLD_GLOBAL)
    import xpra
    install(sys.argv[1], xpra.__version__)
    runpy.run_path('/usr/bin/xpra', run_name='__main__')
