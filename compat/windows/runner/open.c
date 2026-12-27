/* A local viewer for the exact same plan printed by "neko plan --json".
 * GTK handles consent. Trust, path checks and execution live in the Rust tool. */
#include <gtk/gtk.h>
#include <jansson.h>
#include <string.h>
#include <unistd.h>

#define TOOL "/usr/local/bin/neko"

static const char *field(json_t *data, const char *key) {
    const char *value = json_string_value(json_object_get(data, key));
    return value ? value : "";
}

static gboolean yes(json_t *data, const char *key) {
    return json_is_true(json_object_get(data, key));
}

static int message(const char *text) {
    GtkWidget *dialog = gtk_message_dialog_new(NULL, GTK_DIALOG_MODAL, GTK_MESSAGE_ERROR,
                                               GTK_BUTTONS_CLOSE, "%s", text);
    gtk_window_set_title(GTK_WINDOW(dialog), "NekoOS");
    gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    return 1;
}

static GtkWidget *line(GtkWidget *box, const char *text, int width) {
    GtkWidget *label = gtk_label_new(text);
    gtk_label_set_line_wrap(GTK_LABEL(label), TRUE);
    gtk_label_set_line_wrap_mode(GTK_LABEL(label), PANGO_WRAP_WORD_CHAR);
    gtk_label_set_max_width_chars(GTK_LABEL(label), width);
    gtk_label_set_xalign(GTK_LABEL(label), 0);
    gtk_widget_set_halign(label, GTK_ALIGN_FILL);
    gtk_box_pack_start(GTK_BOX(box), label, FALSE, TRUE, 0);
    return label;
}

static void detail(GtkWidget *box, const char *title, const char *value) {
    if (!value || !*value) return;
    g_autofree char *text = g_strdup_printf("%s   %s", title, value);
    GtkWidget *label = line(box, text, 64);
    gtk_label_set_selectable(GTK_LABEL(label), TRUE);
    gtk_label_set_lines(GTK_LABEL(label), 2);
    gtk_label_set_ellipsize(GTK_LABEL(label), PANGO_ELLIPSIZE_MIDDLE);
    gtk_widget_set_tooltip_text(label, value);
}

static gboolean key(GtkWidget *window, GdkEventKey *event, gpointer unused) {
    (void)unused;
    if (event->keyval == GDK_KEY_Return &&
        (event->state & gtk_accelerator_get_default_mod_mask()) == GDK_CONTROL_MASK) {
        gtk_dialog_response(GTK_DIALOG(window), GTK_RESPONSE_ACCEPT);
        return TRUE;
    }
    return FALSE;
}

static gboolean ask(json_t *plan) {
    const char *name = field(plan, "name");
    const char *kind = field(plan, "kind");
    const char *token = field(plan, "confirmation");
    gboolean enabled = yes(plan, "can_launch") && strlen(token) == 64 &&
                       yes(plan, "verified_build") && yes(plan, "runtime_available");
    GtkWidget *dialog = gtk_dialog_new();
    gtk_window_set_title(GTK_WINDOW(dialog), enabled ? "Запуск Windows-программы" : "Сведения о файле Windows");
    gtk_window_set_position(GTK_WINDOW(dialog), GTK_WIN_POS_CENTER);
    gtk_window_set_icon_name(GTK_WINDOW(dialog), "application-x-executable");
    gtk_window_set_default_size(GTK_WINDOW(dialog), 540, -1);
    gtk_container_set_border_width(GTK_CONTAINER(dialog), 12);
    GtkWidget *content = gtk_dialog_get_content_area(GTK_DIALOG(dialog));
    GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 12);
    gtk_container_set_border_width(GTK_CONTAINER(box), 12);
    gtk_box_pack_start(GTK_BOX(content), box, TRUE, TRUE, 0);
    GtkWidget *header = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 16);
    gtk_box_pack_start(GTK_BOX(box), header, FALSE, FALSE, 0);
    GtkWidget *icon = gtk_image_new_from_icon_name(enabled ? "applications-games" : "dialog-information",
                                                    GTK_ICON_SIZE_DIALOG);
    gtk_box_pack_start(GTK_BOX(header), icon, FALSE, FALSE, 0);
    GtkWidget *heading = gtk_box_new(GTK_ORIENTATION_VERTICAL, 4);
    gtk_box_pack_start(GTK_BOX(header), heading, TRUE, TRUE, 0);
    const char *category = !strcmp(kind,"portable") ? "Переносимая программа" :
                           !strcmp(kind,"installer") ? "Установщик" :
                           !strcmp(kind,"console") ? "Командная строка" : "Назначение неизвестно";
    g_autofree char *title = g_strdup_printf("%s%s%s", *name ? name : "Не проверено",
                                               *name ? "  " : "", field(plan,"version"));
    g_autofree char *markup = g_markup_printf_escaped("<span size=\"x-large\" weight=\"bold\">%s</span>", title);
    gtk_label_set_markup(GTK_LABEL(line(heading, "", 42)), markup);
    g_autofree char *subtitle = g_strdup_printf("%s  ·  %s  ·  %s", category, field(plan,"format"),
                                                 field(plan,"machine"));
    line(heading, subtitle, 50);
    gtk_box_pack_start(GTK_BOX(box), gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), FALSE, FALSE, 0);
    line(box, field(plan,"reason"), 56);
    detail(box, "Файл", field(plan,"path"));
    detail(box, "Среда", field(plan,"runtime"));
    if (enabled) {
        GtkWidget *frame = gtk_frame_new("  Доступ при запуске  ");
        GtkWidget *inside = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
        gtk_container_set_border_width(GTK_CONTAINER(inside), 12);
        line(inside, field(plan,"permission"), 53);
        gtk_container_add(GTK_CONTAINER(frame), inside);
        gtk_box_pack_start(GTK_BOX(box), frame, FALSE, FALSE, 0);
    }
    GtkWidget *expand = gtk_expander_new("Подробности проверки");
    GtkWidget *info = gtk_box_new(GTK_ORIENTATION_VERTICAL, 6);
    gtk_container_set_border_width(GTK_CONTAINER(info), 8);
    detail(info, "Рабочая папка", field(plan,"cwd"));
    detail(info, "Правила", field(plan,"rules"));
    detail(info, "Профиль", field(plan,"profile"));
    detail(info, "SHA-256", field(plan,"sha256"));
    line(info, "Проверка проходит локально. Файл не отправляется в сеть.", 54);
    gtk_container_add(GTK_CONTAINER(expand), info);
    gtk_box_pack_start(GTK_BOX(box), expand, FALSE, FALSE, 0);
    GtkWidget *cancel = gtk_dialog_add_button(GTK_DIALOG(dialog), enabled ? "Отмена" : "Закрыть", GTK_RESPONSE_CANCEL);
    if (enabled) {
        GtkWidget *open = gtk_dialog_add_button(GTK_DIALOG(dialog), "Запустить   Ctrl+Enter", GTK_RESPONSE_ACCEPT);
        gtk_style_context_add_class(gtk_widget_get_style_context(open), GTK_STYLE_CLASS_SUGGESTED_ACTION);
        g_signal_connect(dialog, "key-press-event", G_CALLBACK(key), NULL);
    }
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    gtk_widget_show_all(dialog);
    gtk_widget_grab_focus(cancel);
    gint response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    while (gtk_events_pending()) gtk_main_iteration();
    return enabled && response == GTK_RESPONSE_ACCEPT;
}

int main(int argc, char **argv) {
    gtk_init(NULL, NULL);
    if (argc != 2 || !g_path_is_absolute(argv[1]) || getuid() == 0 || getuid() != geteuid())
        return message("Откройте один локальный файл от обычного пользователя.");
    g_autoptr(GSubprocess) inspect = g_subprocess_new(G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_SILENCE,
                                                       NULL, TOOL, "plan", "--json", "--", argv[1], NULL);
    g_autofree char *output = NULL;
    if (!inspect || !g_subprocess_communicate_utf8(inspect, NULL, NULL, &output, NULL, NULL) ||
        !g_subprocess_get_successful(inspect)) return message("Не удалось прочитать файл. Запуск отменён.");
    json_auto_t *plan = json_loads(output, JSON_REJECT_DUPLICATES, NULL);
    if (!json_is_object(plan) || json_integer_value(json_object_get(plan, "schema")) != 1 ||
        !*field(plan, "path") || !*field(plan, "reason") || !*field(plan, "permission"))
        return message("Нет подходящего плана. Файл не запускался.");
    if (!ask(plan)) return 0;
    g_autoptr(GSubprocess) process = g_subprocess_new(G_SUBPROCESS_FLAGS_STDERR_PIPE,
            NULL, TOOL, "launch", "--accept", field(plan, "confirmation"), "--", argv[1], NULL);
    g_autofree char *reason = NULL;
    if (!process || !g_subprocess_communicate_utf8(process, NULL, NULL, NULL, &reason, NULL) ||
        !g_subprocess_get_successful(process))
        return message(reason && *reason ? reason : "Не удалось открыть приложение. Заново проверьте файл.");
    return 0;
}
