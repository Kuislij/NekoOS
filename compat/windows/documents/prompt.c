/* Trusted side of the offline text editor trial. All decisions are made
 * outside the private X server. No data from a PE becomes shell input. */
#include <gtk/gtk.h>
#include <stdio.h>
#include <string.h>

enum { READ = 1, EDIT, PROJECT, COPY, RETRY };
static GtkWidget *options[4];

static gboolean shortcuts(GtkWidget *dialog, GdkEventKey *key, gpointer combo) {
    (void)dialog;
    if (key->state & (GDK_CONTROL_MASK | GDK_MOD1_MASK | GDK_SUPER_MASK)) return FALSE;
    if (combo && key->keyval == GDK_KEY_5) {
        GtkComboBox *pick = GTK_COMBO_BOX(combo);
        gtk_combo_box_set_active(pick, (gtk_combo_box_get_active(pick) + 1) % 4);
        return TRUE;
    }
    if (combo && key->keyval >= GDK_KEY_1 && key->keyval <= GDK_KEY_4) {
        gtk_widget_grab_focus(options[key->keyval - GDK_KEY_1]);
        return TRUE;
    }
    return FALSE;
}

static GtkWidget *label(GtkWidget *box, const char *s, gboolean heading) {
    GtkWidget *item = gtk_label_new(s);
    gtk_label_set_xalign(GTK_LABEL(item), 0);
    gtk_label_set_line_wrap(GTK_LABEL(item), TRUE);
    gtk_label_set_line_wrap_mode(GTK_LABEL(item), PANGO_WRAP_WORD_CHAR);
    gtk_label_set_max_width_chars(GTK_LABEL(item), 56);
    if (heading) {
        PangoAttrList *font = pango_attr_list_new();
        pango_attr_list_insert(font, pango_attr_weight_new(PANGO_WEIGHT_BOLD));
        pango_attr_list_insert(font, pango_attr_scale_new(1.25));
        gtk_label_set_attributes(GTK_LABEL(item), font);
        pango_attr_list_unref(font);
    }
    gtk_box_pack_start(GTK_BOX(box), item, FALSE, FALSE, 0);
    return item;
}

static int choose(void) {
    GtkWidget *dialog = gtk_file_chooser_dialog_new("Открыть текст в Windows-редакторе", NULL,
        GTK_FILE_CHOOSER_ACTION_OPEN, "Отмена", GTK_RESPONSE_CANCEL, "Открыть", GTK_RESPONSE_ACCEPT, NULL);
    gtk_file_chooser_set_local_only(GTK_FILE_CHOOSER(dialog), TRUE);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_ACCEPT);
    if (gtk_dialog_run(GTK_DIALOG(dialog)) == GTK_RESPONSE_ACCEPT) {
        char *name = gtk_file_chooser_get_filename(GTK_FILE_CHOOSER(dialog));
        if (name && !strpbrk(name, "\r\n")) puts(name);
        g_free(name);
    }
    gtk_widget_destroy(dialog);
    return 0;
}

static void clicked(GtkButton *button, gpointer dialog) {
    gtk_dialog_response(GTK_DIALOG(dialog),
                        GPOINTER_TO_INT(g_object_get_data(G_OBJECT(button), "decision")));
}

static void option(GtkWidget *box, GtkWidget *dialog, int id, const char *text) {
    GtkWidget *button = gtk_button_new_with_label(text);
    options[id - READ] = button;
    g_object_set_data(G_OBJECT(button), "decision", GINT_TO_POINTER(id));
    gtk_box_pack_start(GTK_BOX(box), button, FALSE, FALSE, 0);
    g_signal_connect(button, "clicked", G_CALLBACK(clicked), dialog);
}

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    if (argc == 2 && !strcmp(argv[1], "choose")) return choose();
    if (argc != 3 || !g_utf8_validate(argv[2], -1, NULL)) return 2;
    gboolean access = !strcmp(argv[1], "access");
    gboolean copy = !strcmp(argv[1], "copy");
    gboolean conflict = !strcmp(argv[1], "conflict");
    if (!access && !copy && !conflict && strcmp(argv[1], "notice")) return 2;
    const char *title = access ? "Доступ к документу" : copy ? "Сохранить как" :
                        conflict ? "Две версии документа" : "Редактор NekoOS";
    GtkWidget *dialog = gtk_dialog_new();
    GtkWidget *box = gtk_dialog_get_content_area(GTK_DIALOG(dialog));
    gtk_window_set_title(GTK_WINDOW(dialog), title);
    gtk_window_set_position(GTK_WINDOW(dialog), GTK_WIN_POS_CENTER);
    gtk_window_set_resizable(GTK_WINDOW(dialog), FALSE);
    gtk_container_set_border_width(GTK_CONTAINER(box), 20);
    gtk_box_set_spacing(GTK_BOX(box), 10);
    GtkWidget *picker = NULL;
    GtkWidget *entry = NULL;
    if (access) {
        label(box, "Открыть в Windows-редакторе", TRUE);
        label(box, argv[2], FALSE);
        picker = gtk_combo_box_text_new();
        const char *editors[] = {"Прямая запись  ·  x86", "Замена через файл  ·  x64",
                                  "Прямая запись  ·  x64", "Замена через файл  ·  x86"};
        for (int i = 0; i < 4; ++i) gtk_combo_box_text_append_text(GTK_COMBO_BOX_TEXT(picker), editors[i]);
        gtk_combo_box_set_active(GTK_COMBO_BOX(picker), 0);
        gtk_box_pack_start(GTK_BOX(box), picker, FALSE, FALSE, 0);
        label(box, "Клавиша 5 меняет редактор. Выберите доступ мышью\n"
                   "или нажмите цифру и подтвердите пробелом.", FALSE);
        option(box, dialog, READ, "1    Читать только этот файл");
        option(box, dialog, EDIT, "2    Изменять этот файл по Ctrl+S");
        option(box, dialog, PROJECT, "3    Читать все документы папки");
        option(box, dialog, COPY, "4    Сохранить правки под другим именем");
        g_signal_connect(dialog, "key-press-event", G_CALLBACK(shortcuts), picker);
    } else if (conflict || copy) {
        label(box, conflict ? "Автосохранение остановлено" : "Сохранить отдельную копию", TRUE);
        label(box, argv[2], FALSE);
        label(box, "Введите новое имя с расширением .txt в той же папке.\n"
                   "Существующие файлы останутся на месте.", FALSE);
        entry = gtk_entry_new();
        gtk_entry_set_max_length(GTK_ENTRY(entry), 150);
        gtk_entry_set_placeholder_text(GTK_ENTRY(entry), "Моя копия.txt");
        gtk_box_pack_start(GTK_BOX(box), entry, FALSE, FALSE, 0);
    } else {
        label(box, argv[2], FALSE);
    }
    gtk_dialog_add_button(GTK_DIALOG(dialog), access ? "Отмена" :
                          entry ? "Оставить черновик" : "Закрыть", GTK_RESPONSE_CANCEL);
    if (entry) {
        if (conflict) gtk_dialog_add_button(GTK_DIALOG(dialog), "Повторить", RETRY);
        gtk_dialog_add_button(GTK_DIALOG(dialog), "Сохранить копию", COPY);
        gtk_entry_set_activates_default(GTK_ENTRY(entry), TRUE);
    }
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), entry ? COPY : GTK_RESPONSE_CANCEL);
    gtk_widget_show_all(dialog);
    gtk_widget_grab_focus(entry ? entry : gtk_dialog_get_widget_for_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL));
    int answer = gtk_dialog_run(GTK_DIALOG(dialog));
    if (access && answer >= READ && answer <= COPY)
        printf("%d %d\n", answer, gtk_combo_box_get_active(GTK_COMBO_BOX(picker)));
    else if (entry && answer == COPY) printf("copy %s\n", gtk_entry_get_text(GTK_ENTRY(entry)));
    else if (entry && answer == RETRY) puts("retry");
    gtk_widget_destroy(dialog);
    return 0;
}
