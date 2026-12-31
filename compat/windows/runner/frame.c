/* X11 presentation for the GTK viewer. Xephyr renders into our child
 * window. Only the rectangle containing the application's mapped windows
 * is visible in Xfce. No pixel capture, clipboard bridge, or host X cookie
 * is sent to the program. The controller supplies a fixed, trusted title. */
#define _POSIX_C_SOURCE 200809L
#include <X11/Xlib.h>
#include <X11/Xatom.h>
#include <X11/Xutil.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

struct bounds { int x, y, w, h; };

struct frame {
    Display *outer, *inner;
    Window top, canvas, active;
    Atom close, extents;
    Window fitted;
    struct bounds target;
    long long unmap_at;
    int x, y, width, height, mapped, game, fullscreen;
};

/* Windows can disappear while handling the notification that mapped them. */
static int gone;
static int xerror(Display *d, XErrorEvent *event) {
    (void)d;
    if (event->error_code != BadWindow && event->error_code != BadMatch)
        gone = 1;
    return 0;
}

static Window last_child(Display *d, Window parent) {
    Window root, owner, *children = NULL, last = None;
    unsigned count = 0;
    if (XQueryTree(d, parent, &root, &owner, &children, &count) && count)
        last = children[count - 1];
    if (children) XFree(children);
    return last;
}

static void focus_canvas(struct frame *f) {
    /* A window manager may restore focus while its keyboard grab is
     * active (Alt+Tab or closing the previous window). Only route focus
     * if it actually belongs to our frame now. */
    Window current;
    int revert;
    XGetInputFocus(f->outer, &current, &revert);
    if (!f->mapped || current != f->top) return;
    Window child = last_child(f->outer, f->canvas);
    if (child) XSetInputFocus(f->outer, child, RevertToParent, CurrentTime);
    if (f->active) XSetInputFocus(f->inner, f->active, RevertToPointerRoot, CurrentTime);
    XFlush(f->outer);
    XFlush(f->inner);
}

static void request_close(struct frame *f) {
    if (!f->active) return;
    XEvent msg = {0};
    msg.xclient.type = ClientMessage;
    msg.xclient.window = f->active;
    msg.xclient.message_type = XInternAtom(f->inner, "WM_PROTOCOLS", False);
    msg.xclient.format = 32;
    msg.xclient.data.l[0] = (long)XInternAtom(f->inner, "WM_DELETE_WINDOW", False);
    msg.xclient.data.l[1] = CurrentTime;
    XSendEvent(f->inner, f->active, False, NoEventMask, &msg);
    XFlush(f->inner);
}

static void request_screen(struct frame *f, int full) {
    Display *d = f->outer;
    XEvent msg = {0};
    msg.xclient.type = ClientMessage;
    msg.xclient.window = f->top;
    msg.xclient.message_type = XInternAtom(d, "_NET_WM_STATE", False);
    msg.xclient.format = 32;
    msg.xclient.data.l[0] = full ? 1 : 0;
    msg.xclient.data.l[1] = (long)XInternAtom(d, "_NET_WM_STATE_FULLSCREEN", False);
    msg.xclient.data.l[3] = 1;
    XSendEvent(d, DefaultRootWindow(d), False, SubstructureRedirectMask | SubstructureNotifyMask, &msg);
    f->fullscreen = full;
}

#ifdef NEKO_DESKTOP
/* Only read work area and decoration sizes on the outer display. The client
 * gets a ConfigureNotify on its own X server, never a host ID or window. */
static int cardinals(Display *d, Window w, Atom property, long offset, unsigned n, unsigned long *out) {
    Atom type;
    int bits;
    unsigned long count, left;
    unsigned char *data = NULL;
    int ok = XGetWindowProperty(d, w, property, offset, n, False, XA_CARDINAL,
                                &type, &bits, &count, &left, &data) == Success
          && type == XA_CARDINAL && bits == 32 && count == n && data;
    if (ok) memcpy(out, data, n * sizeof(*out));
    if (data) XFree(data);
    return ok;
}

static int fit_geometry(struct bounds *out, int width, int height, const unsigned long area[4],
                        const unsigned long edge[4], int w, int h, const XSizeHints *hints) {
    for (int i = 0; i < 4; ++i)
        if (area[i] > 65535 || edge[i] > 65535) return 0;
    if (area[0] + area[2] > (unsigned)width || area[1] + area[3] > (unsigned)height ||
        edge[0] + edge[1] >= area[2] || edge[2] + edge[3] >= area[3] ||
        !(edge[0] | edge[1] | edge[2] | edge[3])) return 0;
    int avail_w = (int)(area[2] - edge[0] - edge[1]);
    int avail_h = (int)(area[3] - edge[2] - edge[3]);
    if (w <= avail_w && h <= avail_h) return 0;
    if (w > avail_w) {
        /* Choose an eight-pixel boundary for a new width. Some software
         * Direct3D clients round the stride of 32-bit surfaces down to it. */
        int aligned = avail_w & ~7;
        w = (hints->flags & PMinSize) && aligned < hints->min_width ? avail_w : aligned;
    }
    if (h > avail_h) h = avail_h;
    if (w < 64 || h < 64 || (hints->flags & PAspect) ||
        ((hints->flags & PResizeInc) && (hints->width_inc > 1 || hints->height_inc > 1)) ||
        ((hints->flags & PMinSize) && (w < hints->min_width || h < hints->min_height)) ||
        ((hints->flags & PMaxSize) && (w > hints->max_width || h > hints->max_height))) return 0;
    *out = (struct bounds){(int)area[0] + (avail_w - w) / 2, (int)area[1] + (avail_h - h) / 2, w, h};
    return 1;
}

static void fit_application(struct frame *f, int width, int height, const XWindowAttributes *a) {
    Display *outer = f->outer, *inner = f->inner;
    Window root = DefaultRootWindow(outer), owner;
    unsigned long desktop, area[4], edge[4];
    XSizeHints hints = {0};
    long supplied;
    if (!f->game || !f->mapped || a->override_redirect || f->fitted == f->active ||
        width != DisplayWidth(outer, DefaultScreen(outer)) ||
        height != DisplayHeight(outer, DefaultScreen(outer))) return;
    if (!cardinals(outer, root, XInternAtom(outer, "_NET_CURRENT_DESKTOP", False), 0, 1, &desktop) ||
        desktop >= 256 || !cardinals(outer, root, XInternAtom(outer, "_NET_WORKAREA", False),
                                    (long)desktop * 4, 4, area) ||
        !cardinals(outer, f->top, f->extents, 0, 4, edge) ||
        XGetTransientForHint(inner, f->active, &owner) ||
        !XGetWMNormalHints(inner, f->active, &hints, &supplied)) return;
    if (!fit_geometry(&f->target, width, height, area, edge, a->width, a->height, &hints)) return;

    /* Wine defers a resize until its managed window has entered NormalState.
     * Make at most one adjustment per return from fullscreen. A client can
     * refuse the requested size without starting a resize loop. */
    f->fitted = f->active;
    Atom state = XInternAtom(inner, "WM_STATE", False);
    unsigned long normal[] = {NormalState, None};
    XChangeProperty(inner, f->active, state, state, 32, PropModeReplace,
                    (unsigned char *)normal, 2);
    XMoveResizeWindow(inner, f->active, (width - f->target.w) / 2, (height - f->target.h) / 2,
                      (unsigned)f->target.w, (unsigned)f->target.h);
    XFlush(inner);
}
#endif

static void resize_frame(struct frame *f, int x, int y, int w, int h) {
    if (f->mapped && f->width == w && f->height == h && f->x == x && f->y == y) return;
    Display *d = f->outer;
    int width = DisplayWidth(d, DefaultScreen(d));
    int height = DisplayHeight(d, DefaultScreen(d));
    int full = f->game && !x && !y && w == width && h == height;
    int left = width > w ? (width - w) / 2 : 0;
    int top = height > h ? (height - h) / 2 : 0;
    if (full) f->fitted = None;
    if (f->fitted && f->fitted == f->active && w == f->target.w && h == f->target.h) {
        left = f->target.x;
        top = f->target.y;
    }
    XSizeHints hints = {0};
    hints.flags = PMinSize | PMaxSize;
    if (f->game) {
        hints.flags |= PPosition;
        hints.x = left;
        hints.y = top;
    }
    hints.min_width = hints.max_width = w;
    hints.min_height = hints.max_height = h;
    XSetWMNormalHints(d, f->top, &hints);
    XMoveWindow(d, f->canvas, -x, -y);
    if (f->mapped && !f->game) {
        XResizeWindow(d, f->top, (unsigned)w, (unsigned)h);
    } else {
        if (f->fullscreen && !full) request_screen(f, 0);
        XMoveResizeWindow(d, f->top, left, top, (unsigned)w, (unsigned)h);
        if (!f->mapped) XMapWindow(d, f->top);
        if (!f->fullscreen && full) request_screen(f, 1);
        f->mapped = 1;
    }
    f->x = x;
    f->y = y;
    f->width = w;
    f->height = h;
    XFlush(d);
}

static long long now_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return -1;
    return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int layout(struct frame *f) {
    Display *d = f->inner;
    Window root = DefaultRootWindow(d), ancestor, parent, *children = NULL;
    unsigned count = 0;
    if (!XQueryTree(d, root, &ancestor, &parent, &children, &count)) return 0;
    int width = DisplayWidth(d, DefaultScreen(d)), height = DisplayHeight(d, DefaultScreen(d));
    int left = width, top = height, right = 0, bottom = 0;
    Window active = None;
#ifdef NEKO_DESKTOP
    XWindowAttributes single = {0};
    unsigned visible = 0;
#endif
    for (unsigned i = 0; i < count && i < 256; ++i) {
        XWindowAttributes attr;
        if (!XGetWindowAttributes(d, children[i], &attr) || attr.map_state != IsViewable ||
            attr.class != InputOutput || attr.width < 8 || attr.height < 8 ||
            attr.x >= width || attr.y >= height || attr.x + attr.width <= 0 || attr.y + attr.height <= 0)
            continue;
#ifdef NEKO_DESKTOP
        if (!visible++) single = attr;
#endif
        if (attr.x < left) left = attr.x;
        if (attr.y < top) top = attr.y;
        if (attr.x + attr.width > right) right = attr.x + attr.width;
        if (attr.y + attr.height > bottom) bottom = attr.y + attr.height;
        if (!attr.override_redirect || !active) active = children[i];
    }
    if (children) XFree(children);
    if (count > 256) return 0;
    if (!active) {
        f->fitted = None;
#ifdef NEKO_DESKTOP
        /* Some Win32 drivers replace the only HWND during Alt+Enter.
         * Briefly retain the outer focus while that window is absent. */
        if (f->game && f->mapped) {
            long long now = now_ms();
            if (now < 0) return 0;
            if (!f->unmap_at) f->unmap_at = now + 250;
            f->active = None;
            if (now < f->unmap_at) return 1;
        }
#endif
        f->unmap_at = 0;
        if (f->mapped) XUnmapWindow(f->outer, f->top);
        f->mapped = 0;
        f->active = None;
        XFlush(f->outer);
        return 1;
    }
    f->unmap_at = 0;
    if (left < 0) left = 0;
    if (top < 0) top = 0;
    if (right > width) right = width;
    if (bottom > height) bottom = height;
    if (right <= left || bottom <= top) return 0;
    if (active != f->active) {
        f->active = active;
        XSetInputFocus(d, active, RevertToPointerRoot, CurrentTime);
        XFlush(d);
    }
    resize_frame(f, left, top, right - left, bottom - top);
#ifdef NEKO_DESKTOP
    if (visible == 1 && !f->fullscreen)
        fit_application(f, width, height, &single);
#endif
    return 1;
}

static int pump(struct frame *f) {
    struct pollfd fds[] = {{STDIN_FILENO, POLLIN, 0}, {ConnectionNumber(f->outer), POLLIN, 0},
                          {ConnectionNumber(f->inner), POLLIN, 0}};
    while (!gone) {
        int changed = 0;
        XEvent ev;
        while (XPending(f->outer)) {
            XNextEvent(f->outer, &ev);
            if (ev.type == PropertyNotify && ev.xproperty.atom == f->extents) changed = 1;
            if (ev.type == FocusIn && ev.xfocus.detail != NotifyInferior && ev.xfocus.mode != NotifyGrab)
                focus_canvas(f);
            if (ev.type == ClientMessage && ev.xclient.format == 32 &&
                ev.xclient.window == f->top && (Atom)ev.xclient.data.l[0] == f->close)
                request_close(f);
        }
        while (XPending(f->inner)) {
            XNextEvent(f->inner, &ev);
            if (ev.type == MapNotify || ev.type == UnmapNotify || ev.type == ConfigureNotify ||
                ev.type == ReparentNotify || ev.type == DestroyNotify)
                changed = 1;
        }
        long long now = f->unmap_at ? now_ms() : 0;
        if (now < 0) return 1;
        if ((changed || (f->unmap_at && now >= f->unmap_at)) && !layout(f)) return 1;
        if (XPending(f->outer) || XPending(f->inner)) continue;
        int delay = -1;
        if (f->unmap_at) {
            now = now_ms();
            if (now < 0) return 1;
            delay = now < f->unmap_at ? (int)(f->unmap_at - now) : 0;
        }
        int n = poll(fds, 3, delay);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return 1;
        if (fds[0].revents) return 0;
    }
    return 1;
}

int neko_frame(const char *display, const char *auth, const char *role) {
    int play = !strcmp(role, "game") || !strcmp(role, "installer");
    int local = !strcmp(role, "local-app") || !strcmp(role, "local-setup") || !strcmp(role, "local-msi");
    if (getuid() == 0 || geteuid() != getuid() || *auth != '/') return 1;
#ifdef NEKO_DESKTOP
    if (!local || strlen(display) != 4 || display[0] != ':' || display[1] != '2' ||
        strspn(display + 2, "0123456789") != 2) return 1;
#else
    if (local) {
        if (strcmp(display, ":104")) return 1;
    } else if (play) {
        if (strcmp(display, ":103")) return 1;
    } else if ((strcmp(display, ":101") && strcmp(display, ":102")) ||
               (strcmp(role, "exe") && strcmp(role, "open") && strcmp(role,"msi") && strcmp(role,"verify")))
        return 1;
#endif
    struct frame f = {0};
#ifdef NEKO_DESKTOP
    /* Reuse the bounded game canvas for local EXEs. Installers keep the small desktop. */
    f.game = !strcmp(role, "local-app");
#else
    f.game = !strcmp(role, "game");
#endif
    f.outer = XOpenDisplay(NULL);
    if (!f.outer) return 1;
    Display *d = f.outer;
    XSetErrorHandler(xerror);
    f.top = XCreateSimpleWindow(d, DefaultRootWindow(d), 0, 0, 800, 520, 0, 0, 0);
    int width = DisplayWidth(d, DefaultScreen(d)), height = DisplayHeight(d, DefaultScreen(d));
    if (!f.game || width < 800 || height < 520 || width > 1920 || height > 1200) {
        width = 800;
        height = 520;
    }
    f.canvas = XCreateSimpleWindow(d, f.top, 0, 0, (unsigned)width, (unsigned)height, 0, 0, 0);
#ifdef NEKO_DESKTOP
    if (f.game) f.extents = XInternAtom(d, "_NET_FRAME_EXTENTS", False);
#endif
    XSelectInput(d, f.top, FocusChangeMask | StructureNotifyMask | (f.extents ? PropertyChangeMask : 0));
    XClassHint cls = {local ? "neko-local" : play ? "neko-play" : "neko-window", "NekoWindow"};
    XSetClassHint(d, f.top, &cls);
    f.close = XInternAtom(d, "WM_DELETE_WINDOW", False);
    XSetWMProtocols(d, f.top, &f.close, 1);
    const char *title = !strcmp(role, "local-app") ? "Программа Windows" :
                        local ? "Установка программы" :
                        !strcmp(role, "game") ? "Игра Windows" :
                        !strcmp(role, "installer") ? "Установка игры" :
                        !strcmp(role, "open") ? "NekoPad" : "Установка NekoPad";
    XStoreName(d, f.top, local ? "NekoOS Local" : play ? "NekoOS Games" : "NekoPad");
    XChangeProperty(d, f.top, XInternAtom(d, "_NET_WM_NAME", False), XInternAtom(d, "UTF8_STRING", False),
                    8, PropModeReplace, (const unsigned char *)title, (int)strlen(title));
    XMapWindow(d, f.canvas);
    XSync(d, False);
    if (f.game) printf("%lu %d %d\n", f.canvas, width, height);
    else printf("%lu\n", f.canvas);
    fflush(stdout);
    char c = 0;
    if (read(STDIN_FILENO, &c, 1) != 1 || c != 'Y' || setenv("XAUTHORITY", auth, 1)) return 1;
    f.inner = XOpenDisplay(display);
    if (!f.inner) return 1;
    XSelectInput(f.inner, DefaultRootWindow(f.inner), SubstructureNotifyMask);
    if (!layout(&f)) return 1;
    puts("READY");
    fflush(stdout);
    int status = pump(&f);
    XCloseDisplay(f.inner);
    XCloseDisplay(f.outer);
    return status;
}

#ifdef FRAME_TEST
int main(int argc, char **argv) {
    return argc == 4 ? neko_frame(argv[1], argv[2], argv[3]) : 1;
}
#endif
