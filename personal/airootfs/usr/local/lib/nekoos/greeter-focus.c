/* X11 adapter for neko-seat. A GTK focus proxy often has no WM_CLASS.
 * Return only the focused window and its ancestors. Neither keyboard nor
 * framebuffer data is read. An X error must not terminate the seat agent. */
#include <stdio.h>
#include <X11/Xlib.h>

int main(void)
{
    Display *display = XOpenDisplay(NULL);
    if (!display)
        return 1;

    Window focused = None;
    int revert;
    XGetInputFocus(display, &focused, &revert);
    int status = 1;
    for (unsigned depth = 0; depth < 32 && focused != None && focused != PointerRoot; ++depth) {
        Window root, parent, *children = NULL;
        unsigned n;
        if (!XQueryTree(display, focused, &root, &parent, &children, &n))
            break;
        if (children)
            XFree(children);
        if (focused == root) {
            status = depth ? 0 : 1;
            break;
        }
        printf("%lu\n", focused);
        focused = parent;
    }
    XCloseDisplay(display);
    return status;
}
