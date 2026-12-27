/* Keep normal Xfce windows reachable when the single VirtualBox monitor shrinks. */
#include <errno.h>
#include <stdlib.h>
#include <gtk/gtk.h>
#define WNCK_I_KNOW_THIS_IS_UNSTABLE
#include <libwnck/libwnck.h>

static int dimension(const char *text)
{
    char *end;
    errno = 0;
    long n = strtol(text, &end, 10);
    return !errno && !*end && n > 0 && n <= 65535 ? (int)n : 0;
}

static void fit(WnckWindow *window, WnckWorkspace *workspace, GdkRectangle area,
                int old_w, int old_h)
{
    WnckWindowType type = wnck_window_get_window_type(window);
    if ((type != WNCK_WINDOW_NORMAL && type != WNCK_WINDOW_DIALOG) ||
        !wnck_window_is_visible_on_workspace(window, workspace) ||
        wnck_window_is_pinned(window) || wnck_window_is_sticky(window) ||
        wnck_window_is_fullscreen(window) || wnck_window_is_shaded(window) ||
        wnck_window_is_maximized_horizontally(window) ||
        wnck_window_is_maximized_vertically(window))
        return;

    WnckWindowActions actions = wnck_window_get_actions(window);
    if (!(actions & WNCK_WINDOW_ACTION_MOVE))
        return;
    int x, y, w, h;
    wnck_window_get_geometry(window, &x, &y, &w, &h);
    /* Preserve deliberately off-screen windows. All coordinates include the frame. */
    if (x < 0 || y < 0 || w < 1 || h < 1 || x > old_w - w || y > old_h - h)
        return;

    int nw = (actions & WNCK_WINDOW_ACTION_RESIZE) ? MIN(w, area.width) : w;
    int nh = (actions & WNCK_WINDOW_ACTION_RESIZE) ? MIN(h, area.height) : h;
    int nx = CLAMP(x, area.x, area.x + MAX(0, area.width - nw));
    int ny = CLAMP(y, area.y, area.y + MAX(0, area.height - nh));
    WnckWindowMoveResizeMask mask = 0;
    if (nx != x) mask |= WNCK_WINDOW_CHANGE_X;
    if (ny != y) mask |= WNCK_WINDOW_CHANGE_Y;
    if (nw != w) mask |= WNCK_WINDOW_CHANGE_WIDTH;
    if (nh != h) mask |= WNCK_WINDOW_CHANGE_HEIGHT;
    /* Wnck translates frame coordinates into client coordinates. Static
       gravity avoids a second decoration offset in xfwm4. */
    if (mask)
        wnck_window_set_geometry(window, WNCK_WINDOW_GRAVITY_STATIC, mask, nx, ny, nw, nh);
}

int main(int argc, char **argv)
{
    if (argc != 5)
        return 2;
    int old_w = dimension(argv[1]), old_h = dimension(argv[2]);
    int new_w = dimension(argv[3]), new_h = dimension(argv[4]);
    if (!old_w || !old_h || !new_w || !new_h)
        return 2;
    if (old_w <= new_w && old_h <= new_h)
        return 0;
    if (!gtk_init_check(NULL, NULL))
        return 1;

    GdkDisplay *display = gdk_display_get_default();
    if (gdk_display_get_n_monitors(display) != 1)
        return 0;
    GdkMonitor *monitor = gdk_display_get_monitor(display, 0);
    if (!monitor || gdk_monitor_get_scale_factor(monitor) != 1)
        return 0;
    GdkRectangle geometry, area;
    gdk_monitor_get_geometry(monitor, &geometry);
    gdk_monitor_get_workarea(monitor, &area);
    /* Discard stale resize events and inconsistent panel reservations. */
    if (geometry.x || geometry.y || geometry.width != new_w || geometry.height != new_h ||
        area.width < 1 || area.height < 1 || area.x < 0 || area.y < 0 ||
        area.x > new_w - area.width || area.y > new_h - area.height)
        return 0;

    WnckHandle *handle = wnck_handle_new(WNCK_CLIENT_TYPE_PAGER);
    WnckScreen *screen = wnck_handle_get_default_screen(handle);
    if (screen) {
        wnck_screen_force_update(screen);
        WnckWorkspace *workspace = wnck_screen_get_active_workspace(screen);
        if (workspace)
            for (GList *p = wnck_screen_get_windows(screen); p; p = p->next)
                fit(p->data, workspace, area, old_w, old_h);
        gdk_display_sync(display);
    }
    g_object_unref(handle);
    return 0;
}
