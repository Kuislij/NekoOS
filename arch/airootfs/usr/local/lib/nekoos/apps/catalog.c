/* Native Xfce view of the same plans exposed by neko-apps --json.
 * The UI runs as the user. Authentication belongs to the polkit session agent. */
#include <gtk/gtk.h>
#include <jansson.h>

#define CLI "/usr/local/bin/neko-apps"
#define WINDOW_TITLE "Приложения NekoOS"

typedef struct {
    GtkWidget *window, *layout, *list, *search, *target;
    GtkWidget *title, *subtitle, *icon, *version, *note, *spinner;
    GtkWidget *tabs[3], *updates, *install, *side, *transfer, *sources, *games;
    char *ticket;
    GtkWidget *status, *details, *action, *stack, *open;
    json_t *record;
    const char *identity;
    GStrv terms;
    guint serial, page, pending_plan;
    gint64 last_selection;
    gboolean changing, rebuilding, managed, compact;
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
    if (g_str_equal(app, "com.valvesoftware.Steam")) return "steam";
    if (g_str_equal(app, "com.discordapp.Discord")) return "discord";
    if (g_str_equal(app, "org.xfce.ristretto")) return "image-x-generic";
    if (g_str_equal(app, "io.gitlab.librewolf-community")) return "librewolf";
    if (g_str_equal(app, "org.mozilla.firefox")) return "firefox";
    if (g_str_equal(app, "org.xfce.mousepad")) return "accessories-text-editor";
    return "application-x-executable";
}

static void request(const char *operation);

static void clear_record(void) {
    g_clear_handle_id(&ui.pending_plan, g_source_remove);
    json_decref(ui.record);
    ui.record = NULL;
    gtk_window_set_title(GTK_WINDOW(ui.window), WINDOW_TITLE);
    gtk_widget_set_sensitive(ui.action, FALSE);
    gtk_widget_hide(ui.open);
    gtk_widget_hide(ui.install);
    gtk_widget_hide(ui.sources);
    gtk_widget_hide(ui.games);
    gtk_label_set_text(GTK_LABEL(ui.note), "");
    gtk_label_set_text(GTK_LABEL(ui.version), "");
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

static gboolean filter_matches(GtkListBoxRow *row, gpointer unused) {
    (void)unused;
    if (ui.page == 1 && !g_object_get_data(G_OBJECT(row), "installed")) return FALSE;
    const char *haystack = g_object_get_data(G_OBJECT(row), "terms");
    for (gsize n = 0; ui.terms && ui.terms[n]; n++)
        if (*ui.terms[n] && !g_strstr_len(haystack, -1, ui.terms[n])) return FALSE;
    return TRUE;
}

static void search_changed(void) {
    if (ui.page == 2 || ui.rebuilding || ui.changing) return;
    GtkListBox *list = GTK_LIST_BOX(ui.list);
    gtk_list_box_invalidate_filter(list);
    GtkListBoxRow *row = gtk_list_box_get_selected_row(list);
    if (row && gtk_widget_get_child_visible(GTK_WIDGET(row))) {
        if (!ui.record && !ui.identity) {
            gtk_list_box_unselect_all(list);
            gtk_list_box_select_row(list, row);
        }
        return;
    }
    for (gint i = 0; (row = gtk_list_box_get_row_at_index(list, i)); i++) {
        if (gtk_widget_get_child_visible(GTK_WIDGET(row))) {
            gtk_list_box_select_row(list, row);
            return;
        }
    }
    gtk_list_box_unselect_all(list);
    gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), "empty");
}

static void edited(GtkEditable *entry, gpointer unused) {
    (void)unused;
    /* A delayed search signal leaves the previous card actionable while the
     * new text is already visible. Filter locally in this event, splitting
     * the query once for all rows. Only the read-only plan may wait. */
    g_autofree char *query = g_utf8_casefold(gtk_entry_get_text(GTK_ENTRY(entry)), -1);
    g_strfreev(ui.terms);
    ui.terms = g_strsplit_set(query, " \t\n", -1);
    search_changed();
}

static gboolean plan_after_selection(gpointer token) {
    ui.pending_plan = 0;
    if (GPOINTER_TO_UINT(token) == ui.serial && ui.identity && ui.page != 2 &&
        !ui.changing && !ui.rebuilding)
        request("plan");
    return G_SOURCE_REMOVE;
}

static void selected(GtkListBox *list, GtkListBoxRow *row, gpointer unused) {
    (void)list;
    (void)unused;
    if (ui.rebuilding || ui.changing || ui.page == 2) return;
    ui.serial++;
    clear_record();
    ui.identity = row ? g_object_get_data(G_OBJECT(row), "id") : NULL;
    gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), row ? "detail" : "empty");
    if (!row) return;
    gtk_label_set_text(GTK_LABEL(ui.title), g_object_get_data(G_OBJECT(row), "name"));
    gtk_label_set_text(GTK_LABEL(ui.subtitle), g_object_get_data(G_OBJECT(row), "summary"));
    gtk_image_set_from_icon_name(GTK_IMAGE(ui.icon), icon_name(ui.identity), GTK_ICON_SIZE_DIALOG);
    /* Ordinary clicks start immediately. During rapid navigation, invalidate
     * the previous card now and ask for the last row once movement stops.
     * Never delay a mutation or reuse a previous user's plan. */
    gint64 now = g_get_monotonic_time();
    gboolean rapid = ui.last_selection && now - ui.last_selection < 150 * G_TIME_SPAN_MILLISECOND;
    ui.last_selection = now;
    if (rapid)
        ui.pending_plan = g_timeout_add(90, plan_after_selection, GUINT_TO_POINTER(ui.serial));
    else
        request("plan");
}

static void append_row(json_t *app) {
    const char *id = field(app, "id");
    const char *name = field(app, "name");
    const char *publisher = field(app, "publisher");
    gboolean present = json_is_true(json_object_get(app, "installed"));
    const char *summary = field(app, "summary");
    GtkWidget *row = gtk_list_box_row_new();
    GtkWidget *line = box(GTK_ORIENTATION_HORIZONTAL, 10, 9);
    GtkWidget *labels = box(GTK_ORIENTATION_VERTICAL, 2, 0);
    pack(line, gtk_image_new_from_icon_name(icon_name(id), GTK_ICON_SIZE_LARGE_TOOLBAR), FALSE);
    pack(labels, label(name, "app-name"), FALSE);
    gboolean client = json_is_true(json_object_get(app, "bootstrap"));
    const char *state = present ? (client ? "Загрузчик Linux" : "Установлено") : "Доступно";
    pack(labels, label(state, "dim-label"), FALSE);
    pack(line, labels, TRUE);
    gtk_container_add(GTK_CONTAINER(row), line);
    g_object_set_data_full(G_OBJECT(row), "id", g_strdup(id), g_free);
    g_object_set_data_full(G_OBJECT(row), "name", g_strdup(name), g_free);
    g_object_set_data_full(G_OBJECT(row), "summary", g_strdup(summary), g_free);
    g_object_set_data(G_OBJECT(row), "installed", GINT_TO_POINTER(present));
    GString *terms = g_string_new(NULL);
    g_string_append_printf(terms, "%s %s %s %s", name, publisher, summary, id);
    size_t i;
    json_t *item;
    json_array_foreach(json_object_get(app, "packages"), i, item) {
        if (json_is_string(item)) g_string_append_printf(terms, " %s", json_string_value(item));
    }
    json_array_foreach(json_object_get(app, "aliases"), i, item) {
        if (json_is_string(item)) g_string_append_printf(terms, " %s", json_string_value(item));
    }
    g_object_set_data_full(G_OBJECT(row), "terms", g_utf8_casefold(terms->str, -1), g_free);
    g_string_free(terms, TRUE);
    gtk_widget_show_all(row);
    gtk_list_box_insert(GTK_LIST_BOX(ui.list), row, -1);
}

static void display_overview(json_t *response) {
    g_autofree char *prior = g_strdup(ui.identity);
    ui.identity = NULL;
    ui.rebuilding = TRUE;
    GList *rows = gtk_container_get_children(GTK_CONTAINER(ui.list));
    for (GList *p = rows; p; p = p->next) gtk_widget_destroy(GTK_WIDGET(p->data));
    g_list_free(rows);
    gtk_label_set_text(GTK_LABEL(ui.target), field(response, "target"));
    size_t index;
    json_t *entry;
    GtkListBoxRow *wanted = NULL;
    json_array_foreach(json_object_get(response, "results"), index, entry) {
        append_row(entry);
        if (prior && g_str_equal(prior, field(entry, "id")))
            wanted = gtk_list_box_get_row_at_index(GTK_LIST_BOX(ui.list), (gint)index);
    }
    json_t *updates = json_object_get(response, "updates");
    ui.managed = g_str_equal(field(response, "mode"), "managed");
    g_free(ui.ticket);
    ui.ticket = g_strdup(field(updates, "ticket"));
    gtk_widget_set_visible(ui.transfer, ui.managed && *ui.ticket);
    GString *text = g_string_new(field(updates, "summary"));
    g_string_append(text, "\n\nВерсии в этом сеансе\n");
    json_array_foreach(json_object_get(updates, "installed"), index, entry) {
        g_string_append_printf(text, "\n%s   ·   %s", field(entry, "name"), field(entry, "version"));
    }
    g_string_append(text, "\n\nСведения получены из локальной базы. Внешние серверы не опрашивались.");
    gtk_label_set_text(GTK_LABEL(ui.updates), text->str);
    g_string_free(text, TRUE);
    ui.rebuilding = FALSE;
    if (ui.page == 2) {
        gtk_window_set_title(GTK_WINDOW(ui.window), "Обновления — " WINDOW_TITLE);
        gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), "updates");
    } else if (wanted && filter_matches(wanted, NULL)) {
        gtk_list_box_select_row(GTK_LIST_BOX(ui.list), wanted);
        if (!ui.identity) selected(GTK_LIST_BOX(ui.list), wanted, NULL);
    } else search_changed();
}

static void display(json_t *response) {
    if (json_is_array(json_object_get(response, "results"))) {
        display_overview(response);
        return;
    }
    if (json_is_string(json_object_get(response, "operation"))) {
        if (*field(response, "error")) {
            GtkWidget *warning = gtk_message_dialog_new(GTK_WINDOW(ui.window), GTK_DIALOG_MODAL,
                GTK_MESSAGE_WARNING, GTK_BUTTONS_CLOSE, "%s", field(response, "error"));
            gtk_window_set_title(GTK_WINDOW(warning), "Действие не завершено");
            gtk_dialog_run(GTK_DIALOG(warning));
            gtk_widget_destroy(warning);
        }
        request("overview");
        return;
    }
    if (!ui.identity || !g_str_equal(field(response, "id"), ui.identity)) {
        show_error("Получен ответ для другого приложения.");
        return;
    }
    if (g_str_equal(field(response, "status"), "unpinned") || g_str_equal(field(response, "status"), "pinned")) {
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
    json_t *desktop = json_object_get(response, "desktop");
    json_t *plan = json_object_get(desktop, "transaction");
    gboolean present = json_is_true(json_object_get(response, "can_open"));
    json_t *client = json_object_get(desktop, "bootstrap");
    gtk_widget_set_visible(ui.games, json_is_true(json_object_get(client, "game_choice")));
    gboolean first = json_is_object(client) && !json_is_true(json_object_get(client, "client"));
    g_autofree char *download = g_strdup_printf("Загрузить %s", field(response, "name"));
    gtk_button_set_label(GTK_BUTTON(ui.open), first ? download : "Открыть");
    gtk_widget_set_tooltip_text(ui.open, first ? "Загрузить клиент для Linux  (Ctrl+O)" :
                                                "Открыть установленное приложение  (Ctrl+O)");
    g_autofree char *free_space = g_format_size(json_integer_value(json_object_get(desktop, "free_bytes")));
    gboolean sources = json_is_true(json_object_get(desktop, "sources"));
    gtk_widget_set_visible(ui.sources, sources);
    g_autofree char *version = g_strdup_printf("%s   ·   %s   ·   Свободно %s",
        present ? (json_is_object(client) ? "Загрузчик Linux" : "Установлено") :
        (sources || json_is_object(plan)) ? "Можно установить" : "Запуск недоступен",
        json_is_object(choice) ? field(choice, "package_version") : "Сборка не выбрана", free_space);
    gtk_label_set_text(GTK_LABEL(ui.version), version);
    gtk_label_set_text(GTK_LABEL(ui.note), field(desktop, "note"));
    if (json_is_object(plan)) {
        gboolean remove = g_str_equal(field(plan, "operation"), "remove");
        gboolean retry = json_is_true(json_object_get(plan, "recovery"));
        gtk_button_set_label(GTK_BUTTON(ui.install), remove ? "Удалить" : retry ? "Восстановить" : "Установить");
        GtkStyleContext *style = gtk_widget_get_style_context(ui.install);
        gtk_style_context_remove_class(style, remove ? GTK_STYLE_CLASS_SUGGESTED_ACTION : GTK_STYLE_CLASS_DESTRUCTIVE_ACTION);
        gtk_style_context_add_class(style, remove ? GTK_STYLE_CLASS_DESTRUCTIVE_ACTION : GTK_STYLE_CLASS_SUGGESTED_ACTION);
        gtk_widget_show(ui.install);
    }
    gtk_button_set_label(GTK_BUTTON(ui.action), saved ? "Снять закрепление" :
                         json_is_object(client) ? "Закрепить загрузчик" : "Закрепить сборку");
    gtk_widget_set_sensitive(ui.action, saved || json_is_object(choice));
    gtk_widget_set_visible(ui.open, present && (!client || json_is_true(json_object_get(client, "ready"))));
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
        !gtk_widget_get_visible(ui.open) || !gtk_widget_is_sensitive(ui.open)) return;
    json_t *desktop = json_object_get(ui.record, "desktop");
    json_t *client = json_object_get(desktop, "bootstrap");
    if (json_is_object(client) && !json_is_true(json_object_get(client, "client"))) {
        guint serial = ui.serial;
        const char *name = field(ui.record, "name");
        g_autofree char *title = g_strdup_printf("%s — Загрузка клиента", name);
        GtkWidget *dialog = gtk_message_dialog_new(GTK_WINDOW(ui.window), GTK_DIALOG_MODAL,
            GTK_MESSAGE_QUESTION, GTK_BUTTONS_NONE, "Загрузить %s для Linux?", name);
        gtk_window_set_title(GTK_WINDOW(dialog), title);
        gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dialog), "%s", field(client, "disclosure"));
        gtk_dialog_add_buttons(GTK_DIALOG(dialog), "_Отмена", GTK_RESPONSE_CANCEL,
                               "_Загрузить и открыть", GTK_RESPONSE_ACCEPT, NULL);
        gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
        gtk_widget_grab_focus(gtk_dialog_get_widget_for_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL));
        gint response = gtk_dialog_run(GTK_DIALOG(dialog));
        gtk_widget_destroy(dialog);
        if (response != GTK_RESPONSE_ACCEPT || serial != ui.serial || !ui.record) return;
    }
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) child = g_subprocess_new(G_SUBPROCESS_FLAGS_NONE, &error, CLI, "open", ui.identity, NULL);
    if (!child) {
        show_error(error->message);
        return;
    }
    gtk_widget_set_sensitive(ui.open, FALSE);
    g_subprocess_wait_check_async(child, NULL, opened, GUINT_TO_POINTER(ui.serial));
}

static void games_dialog(void) {
    if (ui.changing || !ui.record || !gtk_widget_get_visible(ui.games) ||
        !g_str_equal(field(ui.record, "id"), "com.valvesoftware.Steam")) return;
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) child = g_subprocess_new(G_SUBPROCESS_FLAGS_NONE, &error, CLI, "games", NULL);
    if (!child) show_error("Не удалось открыть выбор версии игры.");
}

static void sources_closed(GObject *child, GAsyncResult *result, gpointer unused) {
    (void)unused;
    g_autoptr(GError) error = NULL;
    gboolean ok = g_subprocess_wait_check_finish(G_SUBPROCESS(child), result, &error);
    ui.changing = FALSE;
    gtk_widget_set_sensitive(ui.window, TRUE);
    if (ok) request("overview");
    else show_error("Не удалось открыть источники. Проверьте поддержку Flatpak в этом поколении.");
}

static void sources_dialog(void) {
    if (ui.changing || !ui.record || !ui.identity || !gtk_widget_get_visible(ui.sources)) return;
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) child = g_subprocess_new(G_SUBPROCESS_FLAGS_NONE, &error, CLI,
                                                   "flatpak", "window", ui.identity, NULL);
    if (!child) {
        show_error(error->message);
        return;
    }
    ui.changing = TRUE;
    gtk_widget_set_sensitive(ui.window, FALSE);
    g_subprocess_wait_check_async(child, NULL, sources_closed, NULL);
}

static void finished(GObject *child, GAsyncResult *result, gpointer token) {
    g_autofree char *output = NULL;
    g_autofree char *diagnostic = NULL;
    g_autoptr(GError) error = NULL;
    gboolean done = g_subprocess_communicate_utf8_finish(G_SUBPROCESS(child), result,
                                                        &output, &diagnostic, &error);
    if (GPOINTER_TO_UINT(token) != ui.serial) return;
    ui.changing = FALSE;
    gtk_widget_set_sensitive(ui.side, TRUE);
    gtk_spinner_stop(GTK_SPINNER(ui.spinner));
    gtk_widget_hide(ui.spinner);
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
    gboolean transaction = g_str_equal(operation, "install") || g_str_equal(operation, "remove");
    gboolean transfer = g_str_equal(operation, "request-update");
    gboolean updating = pinning || g_str_equal(operation, "unpin") || transaction || transfer;
    if (transfer) {
        argv[n++] = "--ticket";
        argv[n++] = ui.ticket;
    } else if (ui.identity && !g_str_equal(operation, "overview")) argv[n++] = ui.identity;
    if (planning) argv[n++] = "--desktop";
    if (transaction) {
        argv[n++] = "--confirm";
        argv[n++] = "--graphical";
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
    argv[n] = NULL;
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) child = g_subprocess_newv(argv, G_SUBPROCESS_FLAGS_STDOUT_PIPE |
                                                   G_SUBPROCESS_FLAGS_STDERR_PIPE, &error);
    ui.serial++;
    gtk_widget_hide(ui.transfer);
    clear_record();
    if (!child) {
        show_error(error->message);
        return;
    }
    ui.changing = updating;
    gtk_widget_set_sensitive(ui.side, !updating);
    if (transaction) {
        gtk_widget_show(ui.spinner);
        gtk_spinner_start(GTK_SPINNER(ui.spinner));
        gtk_label_set_text(GTK_LABEL(ui.status), g_str_equal(operation, "install")
                            ? "Получение и проверка Ristretto…" : "Подготовка удаления Ristretto…");
        gtk_label_set_text(GTK_LABEL(ui.note), "Операцию можно отменить в системном окне подтверждения.");
        gtk_label_set_text(GTK_LABEL(ui.details), "После подтверждения дождитесь завершения операции.");
    }
    g_subprocess_communicate_utf8_async(child, NULL, NULL, finished, GUINT_TO_POINTER(ui.serial));
}

static void package_dialog(void) {
    if (!ui.record || ui.changing || ui.page == 2) return;
    json_t *plan = json_object_get(json_object_get(ui.record, "desktop"), "transaction");
    if (!json_is_object(plan) || !g_str_equal(field(plan, "id"), ui.identity)) return;
    gboolean removing = g_str_equal(field(plan, "operation"), "remove");
    g_autofree char *download = g_format_size(json_integer_value(json_object_get(plan, "download_bytes")));
    gint64 delta = json_integer_value(json_object_get(plan, "installed_delta_bytes"));
    g_autofree char *size = g_format_size(delta < 0 ? -delta : delta);
    const char *action = gtk_button_get_label(GTK_BUTTON(ui.install));
    GtkWidget *dialog = gtk_message_dialog_new(GTK_WINDOW(ui.window), GTK_DIALOG_MODAL,
        GTK_MESSAGE_QUESTION, GTK_BUTTONS_NONE, "%s %s?", action, field(ui.record, "name"));
    gtk_window_set_title(GTK_WINDOW(dialog), "Подтверждение — " WINDOW_TITLE);
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dialog),
        "Arch extra   ·   %s   ·   %s\n\nЗагрузка %s\n%s %s\n\n%s\n%s",
        field(plan, "version"), field(plan, "snapshot"), download,
        removing ? "Освободится" : "На диске", size,
        removing ? "Ваши изображения и настройки останутся на месте." :
                   "Будут проверены подпись и контрольная сумма пакета.",
        "Другие пакеты не изменятся.");
    gtk_dialog_add_buttons(GTK_DIALOG(dialog), "_Отмена", GTK_RESPONSE_CANCEL,
                           action, GTK_RESPONSE_ACCEPT, NULL);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    gtk_widget_grab_focus(gtk_dialog_get_widget_for_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL));
    guint token = ui.serial;
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    if (token == ui.serial && response == GTK_RESPONSE_ACCEPT) request(removing ? "remove" : "install");
}

static void confirm(void) {
    if (!ui.record || !ui.identity || ui.page == 2 || ui.changing) return;
    json_t *pin = json_object_get(ui.record, "pin");
    gboolean saved = json_is_object(pin);
    json_t *choice = saved ? pin : json_object_get(ui.record, "selected");
    if (!json_is_object(choice)) return;
    GtkWidget *dialog = gtk_message_dialog_new(GTK_WINDOW(ui.window), GTK_DIALOG_MODAL,
        GTK_MESSAGE_QUESTION, GTK_BUTTONS_NONE, "%s %s?", saved ? "Снять закрепление" : "Закрепить",
        field(ui.record, "name"));
    gtk_window_set_title(GTK_WINDOW(dialog), saved ? "Снять закрепление — " WINDOW_TITLE
                                                  : "Закрепить сборку — " WINDOW_TITLE);
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dialog),
        "%s / %s %s\n\nИзменится только ваш выбор источника и версии. Установленные программы и файлы сохранятся.",
        field(choice, "provider"), field(choice, "package"), field(choice, "package_version"));
    gtk_dialog_add_buttons(GTK_DIALOG(dialog), "Отмена", GTK_RESPONSE_CANCEL,
                           saved ? "Снять" : "Закрепить", GTK_RESPONSE_ACCEPT, NULL);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    gtk_widget_grab_focus(gtk_dialog_get_widget_for_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL));
    guint token = ui.serial;
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    if (token == ui.serial && response == GTK_RESPONSE_ACCEPT) request(saved ? "unpin" : "pin");
}

static void switch_page(GtkToggleButton *button, gpointer data) {
    if (!gtk_toggle_button_get_active(button) || !ui.stack || ui.changing) return;
    ui.page = GPOINTER_TO_UINT(data);
    gtk_widget_set_sensitive(ui.list, ui.page != 2);
    gtk_widget_set_sensitive(ui.search, ui.page != 2);
    if (ui.page == 2) {
        ui.serial++;
        clear_record();
        ui.identity = NULL;
        gtk_window_set_title(GTK_WINDOW(ui.window), "Обновления — " WINDOW_TITLE);
        gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), "updates");
        /* Newly pinned versions can block the managed upgrade. */
        /* Until the very first overview arrives, we do not even know the
         * VM type. Switching pages must not drop that request forever. */
        if (ui.managed || !ui.ticket) {
            gtk_label_set_text(GTK_LABEL(ui.updates), "Проверяю установленные и закреплённые версии…");
            request("overview");
        }
    } else {
        if (!ui.identity) gtk_window_set_title(GTK_WINDOW(ui.window), WINDOW_TITLE);
        search_changed();
    }
}

#ifdef NEKO_WINDOWS_PREVIEW
static void windows_panel(void) {
    if (ui.changing) return;
    GError *error = NULL;
    GSubprocess *child = g_subprocess_new(G_SUBPROCESS_FLAGS_NONE, &error,
        "/usr/bin/python3", "-IB", "/usr/local/lib/nekoos/apps/windows-panel.py", NULL);
    if (!child) {
        gtk_label_set_text(GTK_LABEL(ui.status), "Не удалось открыть «Программы Windows».");
        g_clear_error(&error);
        return;
    }
    g_object_unref(child);
}
#endif

static GtkWidget *sidebar(void) {
    GtkWidget *bar = box(GTK_ORIENTATION_VERTICAL, ui.compact ? 7 : 12, ui.compact ? 7 : 12);
    gtk_widget_set_size_request(bar, ui.compact ? 182 : 228, -1);
    const char *modes[] = {"Все приложения", "Установленные", "Обновления"};
    GtkWidget *pages = box(GTK_ORIENTATION_VERTICAL, 0, 0);
    gtk_style_context_add_class(gtk_widget_get_style_context(pages), GTK_STYLE_CLASS_LINKED);
    for (guint i = 0; i < G_N_ELEMENTS(modes); i++) {
        ui.tabs[i] = gtk_radio_button_new_with_label_from_widget(i ? GTK_RADIO_BUTTON(ui.tabs[0]) : NULL, modes[i]);
        gtk_toggle_button_set_mode(GTK_TOGGLE_BUTTON(ui.tabs[i]), FALSE);
        pack(pages, ui.tabs[i], FALSE);
        g_signal_connect(ui.tabs[i], "toggled", G_CALLBACK(switch_page), GUINT_TO_POINTER(i));
    }
    pack(bar, pages, FALSE);
    ui.search = gtk_search_entry_new();
    if (ui.compact) gtk_entry_set_width_chars(GTK_ENTRY(ui.search), 12);
    gtk_entry_set_placeholder_text(GTK_ENTRY(ui.search), "Найти   Ctrl+F");
    pack(bar, ui.search, FALSE);
    ui.list = gtk_list_box_new();
    gtk_list_box_set_selection_mode(GTK_LIST_BOX(ui.list), GTK_SELECTION_SINGLE);
    gtk_list_box_set_filter_func(GTK_LIST_BOX(ui.list), filter_matches, NULL, NULL);
    pack(bar, scroll(ui.list), TRUE);
#ifdef NEKO_WINDOWS_PREVIEW
    GtkWidget *windows = gtk_button_new_with_label(ui.compact ? "Windows   Ctrl+4" : "Программы Windows");
    gtk_widget_set_tooltip_text(windows, "Запуск EXE и MSI   Ctrl+4");
    g_signal_connect_swapped(windows, "clicked", G_CALLBACK(windows_panel), NULL);
    pack(bar, windows, FALSE);
#endif
    if (!ui.compact) pack(bar, label("NekoOS   /   Arch", "app-name"), FALSE);
    ui.target = label("Загрузка…", "dim-label");
    if (ui.compact) gtk_label_set_max_width_chars(GTK_LABEL(ui.target), 19);
    if (ui.compact) gtk_widget_set_no_show_all(ui.target, TRUE);
    pack(bar, ui.target, FALSE);
    g_signal_connect(ui.search, "changed", G_CALLBACK(edited), NULL);
    g_signal_connect(ui.list, "row-selected", G_CALLBACK(selected), NULL);
    return bar;
}

static GtkWidget *detail(void) {
    GtkWidget *view = box(GTK_ORIENTATION_VERTICAL, ui.compact ? 7 : 13, ui.compact ? 10 : 22);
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
    ui.version = label("", "dim-label");
    if (ui.compact) gtk_label_set_width_chars(GTK_LABEL(ui.version), 39);
    pack(view, ui.version, FALSE);
    ui.status = label("", "app-status");
    GtkWidget *line = box(GTK_ORIENTATION_HORIZONTAL, 10, 0);
    ui.spinner = gtk_spinner_new();
    gtk_widget_set_no_show_all(ui.spinner, TRUE);
    pack(line, ui.spinner, FALSE);
    pack(line, ui.status, TRUE);
    pack(view, line, FALSE);
    ui.details = label("", NULL);
    gtk_label_set_selectable(GTK_LABEL(ui.details), TRUE);
    gtk_label_set_yalign(GTK_LABEL(ui.details), 0);
    ui.note = label("", "dim-label");
    if (ui.compact) {
        /* Reserve room for the controls even with a long Live or access notice. */
        GtkWidget *body = box(GTK_ORIENTATION_VERTICAL, 7, 0);
        pack(body, ui.details, FALSE);
        pack(body, ui.note, FALSE);
        pack(view, scroll(body), TRUE);
    } else {
        pack(view, scroll(ui.details), TRUE);
        gtk_label_set_width_chars(GTK_LABEL(ui.note), 36);
        pack(view, ui.note, FALSE);
    }
    pack(view, gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), FALSE);
    GtkWidget *actions = box(GTK_ORIENTATION_HORIZONTAL, 14, 0);
    ui.action = gtk_button_new_with_label("Закрепить сборку");
    gtk_widget_set_tooltip_text(ui.action, "Сохраняет выбор версии без установки   Ctrl+P");
    gtk_widget_set_sensitive(ui.action, FALSE);
    pack(actions, ui.action, FALSE);
    pack(actions, label("", NULL), TRUE);
    ui.games = gtk_button_new_with_label("Версия игры");
    gtk_widget_set_tooltip_text(ui.games, "Сравнить Linux и Windows через Proton   Ctrl+G");
    gtk_widget_set_no_show_all(ui.games, TRUE);
    pack(actions, ui.games, FALSE);
    ui.sources = gtk_button_new_with_label("Источники");
    gtk_widget_set_tooltip_text(ui.sources, "Arch и Flatpak   Ctrl+S");
    gtk_widget_set_no_show_all(ui.sources, TRUE);
    pack(actions, ui.sources, FALSE);
    ui.install = gtk_button_new_with_label("Установить");
    gtk_widget_set_tooltip_text(ui.install, "Показать план операции   Ctrl+I");
    gtk_widget_set_no_show_all(ui.install, TRUE);
    pack(actions, ui.install, FALSE);
    pack(view, actions, FALSE);
    g_signal_connect(ui.install, "clicked", G_CALLBACK(package_dialog), NULL);
    g_signal_connect(ui.sources, "clicked", G_CALLBACK(sources_dialog), NULL);
    g_signal_connect(ui.games, "clicked", G_CALLBACK(games_dialog), NULL);
    g_signal_connect(ui.action, "clicked", G_CALLBACK(confirm), NULL);
    g_signal_connect(ui.open, "clicked", G_CALLBACK(open_app), NULL);
    return view;
}

static void request_update(void) {
    if (ui.page != 2 || ui.changing || !gtk_widget_get_visible(ui.transfer)) return;
    GtkWidget *dialog = gtk_message_dialog_new(GTK_WINDOW(ui.window), GTK_DIALOG_MODAL,
        GTK_MESSAGE_QUESTION, GTK_BUTTONS_NONE, "Передать план обновления LibreWolf и системы?");
    gtk_window_set_title(GTK_WINDOW(dialog), "Передача плана — " WINDOW_TITLE);
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dialog),
        "Менеджер получит только контрольную сумму плана. Сохраните работу и выключите "
        "NekoOS через меню Xfce. Подготовку и включение новой системы вы подтвердите отдельно на хосте.");
    gtk_dialog_add_buttons(GTK_DIALOG(dialog), "Отмена", GTK_RESPONSE_CANCEL,
                           "Передать план", GTK_RESPONSE_ACCEPT, NULL);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    guint token = ui.serial;
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    if (token == ui.serial && response == GTK_RESPONSE_ACCEPT) request("request-update");
}

static gboolean key_pressed(GtkWidget *widget, GdkEventKey *event, gpointer unused) {
    (void)unused;
    if (ui.changing) return FALSE;
    /* NekoOS ships us,ru. Keep shortcuts on the same keys in the second
     * group, without translating ordinary text sent to the search field. */
    guint key = event->keyval;
    if (event->state & GDK_CONTROL_MASK) {
        GdkKeymap *map = gdk_keymap_get_for_display(gtk_widget_get_display(widget));
        guint translated;
        if (event->group && gdk_keymap_translate_keyboard_state(map, event->hardware_keycode,
                event->state, 0, &translated, NULL, NULL, NULL))
            key = translated;
        key = gdk_keyval_to_lower(key);
    }
    if (event->keyval == GDK_KEY_F5) {
        request("overview");
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key >= GDK_KEY_1 && key <= GDK_KEY_3) {
        gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(ui.tabs[key - GDK_KEY_1]), TRUE);
        return TRUE;
    }
#ifdef NEKO_WINDOWS_PREVIEW
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_4) {
        windows_panel();
        return TRUE;
    }
#endif
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_i) {
        package_dialog();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_p) {
        if (gtk_widget_is_sensitive(ui.action)) confirm();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_g) {
        games_dialog();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_s) {
        sources_dialog();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_u) {
        request_update();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_o) {
        open_app();
        return TRUE;
    }
    if ((event->state & GDK_CONTROL_MASK) && key == GDK_KEY_f) {
        if (ui.page == 2) gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(ui.tabs[0]), TRUE);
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

static gboolean prevent_close(GtkWidget *widget, GdkEvent *event, gpointer unused) {
    (void)widget;
    (void)event;
    (void)unused;
    return ui.changing;
}

static void reload(void) {
    request("overview");
}

static GtkWidget *updates_page(void) {
    GtkWidget *view = box(GTK_ORIENTATION_VERTICAL, ui.compact ? 9 : 18, ui.compact ? 12 : 24);
    pack(view, label("Обновления", "app-title"), FALSE);
    if (!ui.compact) pack(view, label("Система и приложения", "app-status"), FALSE);
    ui.updates = label("Читаю сведения о системе…", NULL);
    gtk_label_set_selectable(GTK_LABEL(ui.updates), TRUE);
    gtk_label_set_yalign(GTK_LABEL(ui.updates), 0);
    GtkWidget *button = gtk_button_new_with_label(ui.compact ? "Обновить  F5" : "Обновить сведения   F5");
    gtk_widget_set_halign(button, GTK_ALIGN_START);
    g_signal_connect(button, "clicked", G_CALLBACK(reload), NULL);
    GtkWidget *actions = box(GTK_ORIENTATION_HORIZONTAL, 12, 0);
    pack(actions, button, FALSE);
    pack(actions, label("", NULL), TRUE);
    ui.transfer = gtk_button_new_with_label("Передать план   Ctrl+U");
    gtk_widget_set_no_show_all(ui.transfer, TRUE);
    gtk_style_context_add_class(gtk_widget_get_style_context(ui.transfer), GTK_STYLE_CLASS_SUGGESTED_ACTION);
    g_signal_connect(ui.transfer, "clicked", G_CALLBACK(request_update), NULL);
    pack(actions, ui.transfer, FALSE);
    if (ui.compact) pack(view, actions, FALSE);
    pack(view, scroll(ui.updates), TRUE);
    if (!ui.compact) pack(view, actions, FALSE);
    return view;
}

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    g_set_application_name(WINDOW_TITLE);
    ui.window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(ui.window), WINDOW_TITLE);
    GdkDisplay *display = gtk_widget_get_display(ui.window);
    GdkMonitor *monitor = gdk_display_get_primary_monitor(display);
    if (!monitor && gdk_display_get_n_monitors(display) == 1)
        monitor = gdk_display_get_monitor(display, 0);
    GdkRectangle area = {.width = 1024, .height = 768};
    if (monitor) gdk_monitor_get_workarea(monitor, &area);
    ui.compact = area.width < 800 || area.height < 545;
    gtk_window_set_default_size(GTK_WINDOW(ui.window), CLAMP(area.width - 32, 1, 911),
                                CLAMP(area.height - 64, 1, 602));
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
    ui.side = sidebar();
    pack(ui.layout, ui.side, FALSE);
    pack(ui.layout, gtk_separator_new(GTK_ORIENTATION_VERTICAL), FALSE);
    ui.stack = gtk_stack_new();
    if (ui.compact) {
        gtk_stack_set_homogeneous(GTK_STACK(ui.stack), FALSE);
        gtk_window_maximize(GTK_WINDOW(ui.window));
    }
    gtk_stack_add_named(GTK_STACK(ui.stack), label("По запросу ничего не найдено.", "dim-label"), "empty");
    gtk_stack_add_named(GTK_STACK(ui.stack), label("Не удалось открыть каталог.", NULL), "error");
    gtk_stack_add_named(GTK_STACK(ui.stack), detail(), "detail");
    gtk_stack_add_named(GTK_STACK(ui.stack), updates_page(), "updates");
    gtk_stack_set_visible_child_name(GTK_STACK(ui.stack), "empty");
    pack(ui.layout, ui.stack, TRUE);
    g_signal_connect(ui.window, "destroy", G_CALLBACK(gtk_main_quit), NULL);
    g_signal_connect(ui.window, "delete-event", G_CALLBACK(prevent_close), NULL);
    g_signal_connect(ui.window, "key-press-event", G_CALLBACK(key_pressed), NULL);
    gtk_widget_show_all(ui.window);
    gtk_widget_grab_focus(ui.search);
    request("overview");
    gtk_main();
    g_clear_handle_id(&ui.pending_plan, g_source_remove);
    g_strfreev(ui.terms);
    g_free(ui.ticket);
    json_decref(ui.record);
    return 0;
}
