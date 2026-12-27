/* This probe is only used on a new guest display with no host clipboard. */
#include <gtk/gtk.h>
#include <string.h>

int main(int argc, char **argv)
{
    if (argc != 2 || (strcmp(argv[1], "control") && strcmp(argv[1], "blocked")))
        return 2;
    if (!gtk_init_check(NULL, NULL))
        return 77;
    if (!strcmp(argv[1], "blocked"))
        return 1; /* A shared X server is already a failure. Never read its selections. */
    const char *test = "Temporary NekoOS selection";
    GtkClipboard *cb = gtk_clipboard_get(GDK_SELECTION_CLIPBOARD);
    gtk_clipboard_set_text(cb, test, -1);
    g_autofree char *data = gtk_clipboard_wait_for_text(cb);
    gtk_clipboard_clear(cb);
    return data && !strcmp(data, test) ? 0 : 1;
}
