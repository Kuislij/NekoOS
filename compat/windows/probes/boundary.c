/* Synthetic input and selections on the two private displays of the QA VM.
 * This helper accepts only the fixed test strings. It never logs any input. */
#include <gtk/gtk.h>
#include <stdio.h>
#include <string.h>

static gboolean valid;

static void changed(GtkEntry *entry, const char *expected)
{
    if (!strcmp(gtk_entry_get_text(entry), expected)) {
        puts("READY");
        fflush(stdout);
    }
}

static void finish(GtkEntry *entry, const char *expected)
{
    GtkClipboard *cb = gtk_clipboard_get(GDK_SELECTION_CLIPBOARD);
    g_autofree char *data = gtk_clipboard_wait_for_text(cb);
    valid = !strcmp(gtk_entry_get_text(entry), expected) && data && !strcmp(data, expected);
    gtk_clipboard_clear(cb);
    gtk_main_quit();
}

static int consent(gboolean update)
{
    GtkWidget *dialog = gtk_message_dialog_new(NULL, GTK_DIALOG_MODAL, GTK_MESSAGE_QUESTION,
        GTK_BUTTONS_NONE, "%s", update ? "Разрешить новой версии доступ к сети?"
                                        : "Открыть папку «Проект» для чтения?");
    gtk_window_set_title(GTK_WINDOW(dialog), "NekoOS QA Access");
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dialog), "%s",
        update ? "NekoTest 2 просит дополнительное право. Можно оставить прежние ограничения."
               : "Установщик и его дочерние процессы увидят копии файлов до выхода. "
                 "Ссылки, сеть, устройства и остальные папки недоступны.");
    gtk_dialog_add_button(GTK_DIALOG(dialog), update ? "Оставить ограничения" : "Отменить", GTK_RESPONSE_CANCEL);
    if (!update)
        gtk_dialog_add_button(GTK_DIALOG(dialog), "Разрешить чтение", GTK_RESPONSE_OK);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    return response == GTK_RESPONSE_OK && !update ? 0 : 1;
}

int main(int argc, char **argv)
{
    if (argc != 2)
        return 2;
    if (!gtk_init_check(NULL, NULL))
        return 77;
    if (!strcmp(argv[1], "grant") || !strcmp(argv[1], "upgrade"))
        return consent(!strcmp(argv[1], "upgrade"));
    gboolean inside = !strcmp(argv[1], "inside");
    if (!inside && strcmp(argv[1], "outside"))
        return 2;
    GtkClipboard *cb = gtk_clipboard_get(GDK_SELECTION_CLIPBOARD);
    if (inside && gtk_clipboard_wait_is_text_available(cb))
        return 3;
    GtkWidget *window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(window), inside ? "NekoOS QA Inside" : "NekoOS QA Outside");
    gtk_container_set_border_width(GTK_CONTAINER(window), 16);
    GtkWidget *entry = gtk_entry_new();
    gtk_container_add(GTK_CONTAINER(window), entry);
    g_signal_connect(entry, "changed", G_CALLBACK(changed), argv[1]);
    g_signal_connect(entry, "activate", G_CALLBACK(finish), argv[1]);
    g_signal_connect_swapped(window, "destroy", G_CALLBACK(gtk_main_quit), NULL);
    gtk_widget_show_all(window);
    gtk_widget_grab_focus(entry);
    gtk_clipboard_set_text(cb, argv[1], -1);
    gtk_main();
    return valid ? 0 : 4;
}
