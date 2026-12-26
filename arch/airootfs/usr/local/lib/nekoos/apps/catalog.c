/* Native Xfce view of the same offline plans exposed by neko-apps --json.
 * No repository access, build permissions or package transactions in this process. */
#include <gtk/gtk.h>
#include <jansson.h>

#define CLI "/usr/local/bin/neko-apps"
#define WINDOW_TITLE "Приложения NekoOS"

typedef struct {
    GtkWidget *window, *layout, *list, *search, *target;
    GtkWidget *title, *subtitle, *icon, *providers, *aur;
    GtkWidget *status, *details, *action, *stack, *open;
    json_t *record;
    const char *identity;
    guint serial;
    gboolean changing;
} Catalog;

static Catalog ui;

static const char *field(json_t *item, const char *key) {
    const char *value = json_string_value(json_object_get(item, key));
    return value ? value : "";
}

static GtkWidget *label(const char *text, const char *style) {
    GtkWidget *w = gtk_label_new(text);
    gtk_label_set_xalign(GTK_LABEL(w), 0);
    gtk_label_set_line_wrap(GTK_LABEL(w), TRUE);
    gtk_label_set_line_wrap_mode(GTK_LABEL(w), PANGO_WRAP_WORD_CHAR);
    gtk_label_set_max_width_chars(GTK_LABEL(w), 54);
    if (style) gtk_style_context_add_class(gtk_widget_get_style_context(w), style);
    return w;
}

static GtkWidget *box(GtkOrientation orientation, gint gap, guint margin) {
    GtkWidget *w = gtk_box_new(orientation, gap);
    gtk_container_set_border_width(GTK_CONTAINER(w), margin);
    return w;
}

static void pack(GtkWidget *parent, GtkWidget *child, gboolean expand) {
    gtk_box_pack_start(GTK_BOX(parent), child, expand, TRUE, 0);
}

static GtkWidget *scroll(GtkWidget *child) {
    GtkWidget *w = gtk_scrolled_window_new(NULL, NULL);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(w), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_container_add(GTK_CONTAINER(w), child);
    return w;
}

static const char *icon_name(const char *app) {
    if (g_str_equal(app, "org.xfce.Thunar")) return "system-file-manager";
    if (g_str_equal(app, "org.xfce.ristretto")) return "org.xfce.ristretto";
    if (g_str_equal(app, "org.mozilla.firefox")) return "firefox";
    if (g_str_equal(app, "org.xfce.mousepad")) return "accessories-text-editor";
    return "application-x-executable";
}

static void request(const char *operation);

static void clear_record(void) {
    json_decref(ui.record);
    ui.record = NULL;
    gtk_window_set_title(GTK_WINDOW(ui.window), WINDOW_TITLE);
    gtk_widget_set_sensitive(ui.action, FALSE);
    gtk_widget_hide(ui.open);
    gtk_button_set_label(GTK_BUTTON(ui.action), "Закрепить сборку");
    gtk_label_set_text(GTK_LABEL(ui.status), "Проверяю варианты…");
    gtk_label_set_text(GTK_LABEL(ui.details), "");
}

static void show_error(const char *message) {
    clear_record();
    if (!ui.identity) {
        gtk_label_set_text(GTK_LABEL(ui.target), "Ошибка чтения каталога");
        gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), "error");
    }
    gtk_label_set_text(GTK_LABEL(ui.status), "Не удалось получить сведения");
    gtk_label_set_text(GTK_LABEL(ui.details), message);
    g_printerr("%s\n", message);
}

static gboolean filter_matches(GtkListBoxRow *row, gpointer data) {
    const char *haystack = g_object_get_data(G_OBJECT(row), "terms");
    const char *query = gtk_entry_get_text(GTK_ENTRY(data));
    g_autofree char *normalized = g_utf8_casefold(query, -1);
    g_auto(GStrv) words = g_strsplit_set(normalized, " \t\n", -1);
    for (gsize n = 0; words[n]; n++)
        if (*words[n] && !g_strstr_len(haystack, -1, words[n])) return FALSE;
    return TRUE;
}

static void search_changed(void) {
    GtkListBox *list = GTK_LIST_BOX(ui.list);
    gtk_list_box_invalidate_filter(list);
    GtkListBoxRow *row = gtk_list_box_get_selected_row(list);
    if (row && gtk_widget_get_child_visible(GTK_WIDGET(row))) return;
    for (gint i = 0; (row = gtk_list_box_get_row_at_index(list, i)); i++) {
        if (gtk_widget_get_child_visible(GTK_WIDGET(row))) {
            gtk_list_box_select_row(list, row);
            return;
        }
    }
    gtk_list_box_unselect_all(list);
}

static void selected(GtkListBox *list, GtkListBoxRow *row, gpointer unused) {
    (void)list;
    (void)unused;
    ui.serial++;
    clear_record();
    ui.identity = row ? g_object_get_data(G_OBJECT(row), "id") : NULL;
    gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), row ? "detail" : "empty");
    if (!row) return;
    gtk_label_set_text(GTK_LABEL(ui.title), g_object_get_data(G_OBJECT(row), "name"));
    gtk_label_set_text(GTK_LABEL(ui.subtitle), g_object_get_data(G_OBJECT(row), "summary"));
    gtk_image_set_from_icon_name(GTK_IMAGE(ui.icon), icon_name(ui.identity), GTK_ICON_SIZE_DIALOG);
    request("plan");
}

static void append_row(json_t *app) {
    const char *id = field(app, "id");
    const char *name = field(app, "name");
    const char *publisher = field(app, "publisher");
    const char *summary = field(app, "summary");
    GtkWidget *row = gtk_list_box_row_new();
    GtkWidget *line = box(GTK_ORIENTATION_HORIZONTAL, 12, 12);
    GtkWidget *labels = box(GTK_ORIENTATION_VERTICAL, 2, 0);
    pack(line, gtk_image_new_from_icon_name(icon_name(id), GTK_ICON_SIZE_LARGE_TOOLBAR), FALSE);
    pack(labels, label(name, "app-name"), FALSE);
    pack(labels, label(publisher, "dim-label"), FALSE);
    pack(line, labels, TRUE);
    gtk_container_add(GTK_CONTAINER(row), line);
    g_object_set_data_full(G_OBJECT(row), "id", g_strdup(id), g_free);
    g_object_set_data_full(G_OBJECT(row), "name", g_strdup(name), g_free);
    g_object_set_data_full(G_OBJECT(row), "summary", g_strdup(summary), g_free);
    GString *terms = g_string_new(NULL);
    g_string_append_printf(terms, "%s %s %s %s", name, publisher, summary, id);
    size_t i;
    json_t *item;
    json_array_foreach(json_object_get(app, "packages"), i, item) {
        if (json_is_string(item)) g_string_append_printf(terms, " %s", json_string_value(item));
    }
    g_object_set_data_full(G_OBJECT(row), "terms", g_utf8_casefold(terms->str, -1), g_free);
    g_string_free(terms, TRUE);
    gtk_widget_show_all(row);
    gtk_list_box_insert(GTK_LIST_BOX(ui.list), row, -1);
}

static void display(json_t *response) {
    if (json_is_array(json_object_get(response, "results"))) {
        gtk_label_set_text(GTK_LABEL(ui.target), field(response, "target"));
        size_t index;
        json_t *entry;
        json_array_foreach(json_object_get(response, "results"), index, entry) append_row(entry);
        search_changed();
        return;
    }
    if (!ui.identity || !g_str_equal(field(response, "id"), ui.identity)) {
        show_error("Получен ответ для другого приложения.");
        return;
    }
    if (g_str_equal(field(response, "status"), "unpinned")) {
        request("plan");
        return;
    }
    json_decref(ui.record);
    ui.record = json_incref(response);
    g_autofree char *title = g_strdup_printf("%s — %s", field(response, "name"), WINDOW_TITLE);
    gtk_window_set_title(GTK_WINDOW(ui.window), title);
    json_t *pin = json_object_get(response, "pin");
    json_t *choice = json_object_get(response, "selected");
    gboolean saved = json_is_object(pin);
    gtk_label_set_text(GTK_LABEL(ui.status), field(response, "heading"));
    gtk_label_set_text(GTK_LABEL(ui.details), field(response, "details"));
    gtk_button_set_label(GTK_BUTTON(ui.action), saved ? "Снять закрепление" : "Закрепить сборку");
    gtk_widget_set_sensitive(ui.action, saved || json_is_object(choice));
    gtk_widget_set_visible(ui.open, json_is_true(json_object_get(response, "can_open")));
}

static void opened(GObject *child, GAsyncResult *result, gpointer token) {
    g_autoptr(GError) error = NULL;
    gboolean ok = g_subprocess_wait_check_finish(G_SUBPROCESS(child), result, &error);
    gtk_widget_set_sensitive(ui.open, TRUE);
    if (!ok && GPOINTER_TO_UINT(token) == ui.serial) {
        gtk_label_set_text(GTK_LABEL(ui.status), "Проверьте установленную версию");
        gtk_label_set_text(GTK_LABEL(ui.details), "Не удалось открыть приложение с выбранным источником.");
        gtk_widget_hide(ui.open);
    }
}

static void open_app(void) {
    if (ui.changing || !ui.record || !json_is_true(json_object_get(ui.record, "can_open")) ||
        !gtk_widget_is_sensitive(ui.open)) return;
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) child = g_subprocess_new(G_SUBPROCESS_FLAGS_NONE, &error, CLI, "open", ui.identity, NULL);
    if (!child) {
        show_error(error->message);
        return;
    }
    gtk_widget_set_sensitive(ui.open, FALSE);
    g_subprocess_wait_check_async(child, NULL, opened, GUINT_TO_POINTER(ui.serial));
}

static void finished(GObject *child, GAsyncResult *result, gpointer token) {
    g_autofree char *output = NULL;
    g_autofree char *diagnostic = NULL;
    g_autoptr(GError) error = NULL;
    gboolean done = g_subprocess_communicate_utf8_finish(G_SUBPROCESS(child), result,
                                                        &output, &diagnostic, &error);
    if (GPOINTER_TO_UINT(token) != ui.serial) return;
    ui.changing = FALSE;
    gtk_widget_set_sensitive(ui.layout, TRUE);
    json_t *response = done && output ? json_loads(output, JSON_REJECT_DUPLICATES, NULL) : NULL;
    if (json_is_object(response))
        display(response);
    else
        show_error(error ? error->message : diagnostic && diagnostic[0] ? diagnostic :
                   "Каталог вернул некорректный ответ.");
    json_decref(response);
}

static void request(const char *operation) {
    if (ui.changing) return;
    const char *argv[20] = {CLI, operation, "--json"};
    int n = 3;
    gboolean pinning = g_str_equal(operation, "pin");
    gboolean planning = g_str_equal(operation, "plan");
    gboolean updating = pinning || g_str_equal(operation, "unpin");
    if (ui.identity) argv[n++] = ui.identity;
    if (planning) {
        const char *source = gtk_combo_box_get_active_id(GTK_COMBO_BOX(ui.providers));
        if (source && !g_str_equal(source, "auto")) {
            argv[n++] = "--source";
            argv[n++] = source;
        }
    }
    if (pinning) {
        json_t *choice = json_object_get(ui.record, "selected");
        if (!json_is_object(choice)) return;
        argv[n++] = "--source";
        argv[n++] = field(choice, "provider");
        argv[n++] = "--channel";
        argv[n++] = field(choice, "channel");
        argv[n++] = "--package";
        argv[n++] = field(choice, "package");
        argv[n++] = "--package-version";
        argv[n++] = field(choice, "package_version");
    }
    if ((planning || pinning) && gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(ui.aur)))
        argv[n++] = "--allow-aur";
    argv[n] = NULL;
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) child = g_subprocess_newv(argv, G_SUBPROCESS_FLAGS_STDOUT_PIPE |
                                                   G_SUBPROCESS_FLAGS_STDERR_PIPE, &error);
    ui.serial++;
    clear_record();
    if (!child) {
        show_error(error->message);
        return;
    }
    ui.changing = updating;
    gtk_widget_set_sensitive(ui.layout, !updating);
    g_subprocess_communicate_utf8_async(child, NULL, NULL, finished, GUINT_TO_POINTER(ui.serial));
}

static void refresh(void) {
    if (ui.identity) request("plan");
}

static void confirm(void) {
    if (!ui.record || ui.changing) return;
    json_t *pin = json_object_get(ui.record, "pin");
    gboolean saved = json_is_object(pin);
    json_t *choice = saved ? pin : json_object_get(ui.record, "selected");
    if (!json_is_object(choice)) return;
    GtkWidget *dialog = gtk_message_dialog_new(GTK_WINDOW(ui.window), GTK_DIALOG_MODAL,
        GTK_MESSAGE_QUESTION, GTK_BUTTONS_NONE, "%s %s?", saved ? "Снять закрепление" : "Закрепить",
        field(ui.record, "name"));
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dialog),
        "%s / %s %s\n\nИзменится только ваш выбор источника и версии. Установленные программы и файлы сохранятся.",
        field(choice, "provider"), field(choice, "package"), field(choice, "package_version"));
    gtk_dialog_add_buttons(GTK_DIALOG(dialog), "Отмена", GTK_RESPONSE_CANCEL,
                           saved ? "Снять" : "Закрепить", GTK_RESPONSE_ACCEPT, NULL);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    guint token = ui.serial;
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    if (token == ui.serial && response == GTK_RESPONSE_ACCEPT) request(saved ? "unpin" : "pin");
}

static GtkWidget *sidebar(void) {
    GtkWidget *bar = box(GTK_ORIENTATION_VERTICAL, 12, 12);
    gtk_widget_set_size_request(bar, 214, -1);
    ui.search = gtk_search_entry_new();
    gtk_entry_set_placeholder_text(GTK_ENTRY(ui.search), "Найти приложение");
    pack(bar, ui.search, FALSE);
    ui.list = gtk_list_box_new();
    gtk_list_box_set_selection_mode(GTK_LIST_BOX(ui.list), GTK_SELECTION_SINGLE);
    gtk_list_box_set_filter_func(GTK_LIST_BOX(ui.list), filter_matches, ui.search, NULL);
    pack(bar, scroll(ui.list), TRUE);
    pack(bar, label("Локальный каталог", "app-name"), FALSE);
    ui.target = label("Загрузка…", "dim-label");
    pack(bar, ui.target, FALSE);
    g_signal_connect(ui.search, "search-changed", G_CALLBACK(search_changed), NULL);
    g_signal_connect(ui.list, "row-selected", G_CALLBACK(selected), NULL);
    return bar;
}

static GtkWidget *detail(void) {
    GtkWidget *view = box(GTK_ORIENTATION_VERTICAL, 13, 22);
    GtkWidget *top = box(GTK_ORIENTATION_HORIZONTAL, 16, 0);
    GtkWidget *headings = box(GTK_ORIENTATION_VERTICAL, 3, 0);
    ui.icon = gtk_image_new();
    ui.title = label("", "app-title");
    ui.subtitle = label("", "dim-label");
    pack(headings, ui.title, FALSE);
    pack(headings, ui.subtitle, FALSE);
    pack(top, ui.icon, FALSE);
    pack(top, headings, TRUE);
    ui.open = gtk_button_new_with_label("Открыть");
    gtk_widget_set_tooltip_text(ui.open, "Открыть установленное приложение  (Ctrl+O)");
    gtk_widget_set_no_show_all(ui.open, TRUE);
    gtk_widget_set_valign(ui.open, GTK_ALIGN_CENTER);
    gtk_style_context_add_class(gtk_widget_get_style_context(ui.open), GTK_STYLE_CLASS_SUGGESTED_ACTION);
    pack(top, ui.open, FALSE);
    pack(view, top, FALSE);
    pack(view, gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), FALSE);
    GtkWidget *line = box(GTK_ORIENTATION_HORIZONTAL, 10, 0);
    ui.providers = gtk_combo_box_text_new();
    const char *ids[] = {"auto", "arch", "aur", "ubuntu", "debian", "flatpak"};
    const char *names[] = {"Автовыбор", "Arch", "AUR", "Ubuntu", "Debian", "Flatpak"};
    for (gsize n = 0; n < G_N_ELEMENTS(ids); n++)
        gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(ui.providers), ids[n], names[n]);
    gtk_combo_box_set_active(GTK_COMBO_BOX(ui.providers), 0);
    ui.aur = gtk_check_button_new_with_label("Учитывать рецепты AUR");
    gtk_widget_set_tooltip_text(ui.aur, "Рецепты не запускаются. Меняется только подбор вариантов.");
    pack(line, ui.providers, TRUE);
    pack(line, ui.aur, FALSE);
    pack(view, line, FALSE);
    ui.status = label("", "app-status");
    pack(view, ui.status, FALSE);
    ui.details = label("", NULL);
    gtk_label_set_selectable(GTK_LABEL(ui.details), TRUE);
    gtk_label_set_yalign(GTK_LABEL(ui.details), 0);
    pack(view, scroll(ui.details), TRUE);
    pack(view, gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), FALSE);
    GtkWidget *actions = box(GTK_ORIENTATION_HORIZONTAL, 14, 0);
    pack(actions, label("Выбор сохранится для вашего профиля. Пакеты не устанавливаются.", "dim-label"), TRUE);
    ui.action = gtk_button_new_with_label("Закрепить сборку");
    gtk_widget_set_sensitive(ui.action, FALSE);
    pack(actions, ui.action, FALSE);
    pack(view, actions, FALSE);
    g_signal_connect(ui.providers, "changed", G_CALLBACK(refresh), NULL);
    g_signal_connect(ui.aur, "toggled", G_CALLBACK(refresh), NULL);
    g_signal_connect(ui.action, "clicked", G_CALLBACK(confirm), NULL);
    g_signal_connect(ui.open, "clicked", G_CALLBACK(open_app), NULL);
    return view;
}

static gboolean key_pressed(GtkWidget *widget, GdkEventKey *event, gpointer unused) {
    (void)widget;
    (void)unused;
    if (ui.changing) return FALSE;
    if ((event->state & GDK_CONTROL_MASK) && event->keyval == GDK_KEY_o) {
        open_app();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && event->keyval == GDK_KEY_f) {
        gtk_widget_grab_focus(ui.search);
        gtk_editable_select_region(GTK_EDITABLE(ui.search), 0, -1);
        return TRUE;
    }
    if (event->keyval == GDK_KEY_Escape) {
        gtk_entry_set_text(GTK_ENTRY(ui.search), "");
        return TRUE;
    }
    return FALSE;
}

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    g_set_application_name(WINDOW_TITLE);
    ui.window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(ui.window), WINDOW_TITLE);
    gtk_window_set_default_size(GTK_WINDOW(ui.window), 880, 556);
    gtk_window_set_icon_name(GTK_WINDOW(ui.window), "system-software-install");
    gtk_window_set_position(GTK_WINDOW(ui.window), GTK_WIN_POS_CENTER);
    g_autoptr(GtkCssProvider) css = gtk_css_provider_new();
    gtk_css_provider_load_from_data(css,
        ".app-title { font-size: 1.65em; font-weight: bold; } "
        ".app-name, .app-status { font-weight: bold; } "
        ".app-status { font-size: 1.08em; } "
        "list row { border-radius: 6px; margin: 2px; }", -1, NULL);
    gtk_style_context_add_provider_for_screen(gtk_widget_get_screen(ui.window),
        GTK_STYLE_PROVIDER(css), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
    ui.layout = box(GTK_ORIENTATION_HORIZONTAL, 0, 0);
    gtk_container_add(GTK_CONTAINER(ui.window), ui.layout);
    pack(ui.layout, sidebar(), FALSE);
    pack(ui.layout, gtk_separator_new(GTK_ORIENTATION_VERTICAL), FALSE);
    ui.stack = gtk_stack_new();
    gtk_stack_add_named(GTK_STACK(ui.stack), label("По запросу ничего не найдено.", "dim-label"), "empty");
    gtk_stack_add_named(GTK_STACK(ui.stack), label("Не удалось открыть каталог.", NULL), "error");
    gtk_stack_add_named(GTK_STACK(ui.stack), detail(), "detail");
    gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), "empty");
    pack(ui.layout, ui.stack, TRUE);
    g_signal_connect(ui.window, "destroy", G_CALLBACK(gtk_main_quit), NULL);
    g_signal_connect(ui.window, "key-press-event", G_CALLBACK(key_pressed), NULL);
    gtk_widget_show_all(ui.window);
    gtk_widget_grab_focus(ui.search);
    request("search");
    gtk_main();
    json_decref(ui.record);
    return 0;
}
