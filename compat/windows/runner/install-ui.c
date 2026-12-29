/* Xfce front end for the per-user transaction protocol. Never use a shell
 * here. The Rust client rechecks bytes and approval after taking its lock. */
#include "viewer.h"
#include <gdk/gdkx.h>
#include <X11/Xutil.h>

#ifndef NEKO_DESKTOP
static gboolean digest(const char *text) {
    return strlen(text) == 64 && strspn(text, "0123456789abcdef") == 64;
}

static const char *architecture(const char *id) {
    if (!strcmp(id, "neko-pad-x64")) return "x64";
    if (!strcmp(id, "neko-pad-x86")) return "x86";
    return NULL;
}

#endif

char *amount(json_t *data, const char *name) {
    json_int_t bytes = json_integer_value(json_object_get(data, name));
    if (bytes < 0) return g_strdup("—");
    return g_format_size_full((guint64)bytes, G_FORMAT_SIZE_IEC_UNITS);
}

GtkWidget *dialog_new(const char *title, GtkWidget **body) {
    GtkWidget *dialog = gtk_dialog_new();
    gtk_window_set_title(GTK_WINDOW(dialog), title);
    gtk_window_set_position(GTK_WINDOW(dialog), GTK_WIN_POS_CENTER);
    gtk_window_set_icon_name(GTK_WINDOW(dialog), "application-x-executable");
    gtk_window_set_default_size(GTK_WINDOW(dialog), 538, -1);
    gtk_container_set_border_width(GTK_CONTAINER(dialog), 8);
    GtkWidget *content = gtk_dialog_get_content_area(GTK_DIALOG(dialog));
    GtkWidget *scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(scroll), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_scrolled_window_set_propagate_natural_height(GTK_SCROLLED_WINDOW(scroll), TRUE);
    gtk_scrolled_window_set_max_content_height(GTK_SCROLLED_WINDOW(scroll), 350);
    *body = gtk_box_new(GTK_ORIENTATION_VERTICAL, 10);
    gtk_container_set_border_width(GTK_CONTAINER(*body), 14);
    gtk_container_add(GTK_CONTAINER(scroll), *body);
    gtk_box_pack_start(GTK_BOX(content), scroll, TRUE, TRUE, 0);
    return dialog;
}

void heading(GtkWidget *box, const char *icon, const char *title, const char *description) {
    GtkWidget *row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 14);
    gtk_box_pack_start(GTK_BOX(box), row, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(row), gtk_image_new_from_icon_name(icon, GTK_ICON_SIZE_DIALOG), FALSE, FALSE, 0);
    GtkWidget *labels = gtk_box_new(GTK_ORIENTATION_VERTICAL, 5);
    gtk_box_pack_start(GTK_BOX(row), labels, TRUE, TRUE, 0);
    g_autofree char *markup = g_markup_printf_escaped("<span size=\"x-large\" weight=\"bold\">%s</span>", title);
    gtk_label_set_markup(GTK_LABEL(line(labels, "", 42)), markup);
    GtkWidget *desc = line(labels, description, 42);
    gtk_style_context_add_class(gtk_widget_get_style_context(desc), GTK_STYLE_CLASS_DIM_LABEL);
    gtk_box_pack_start(GTK_BOX(box), gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), FALSE, FALSE, 0);
}

int respond(GtkWidget *dialog, const char *cancel, const char *action, gboolean destructive) {
    GtkWidget *safe = gtk_dialog_add_button(GTK_DIALOG(dialog), cancel, GTK_RESPONSE_CANCEL);
    if (action) {
        GtkWidget *accept = gtk_dialog_add_button(GTK_DIALOG(dialog), action, GTK_RESPONSE_ACCEPT);
        gtk_style_context_add_class(gtk_widget_get_style_context(accept), destructive ?
                                    GTK_STYLE_CLASS_DESTRUCTIVE_ACTION : GTK_STYLE_CLASS_SUGGESTED_ACTION);
        g_signal_connect(dialog, "key-press-event", G_CALLBACK(key), NULL);
    }
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_CANCEL);
    gtk_widget_show_all(dialog);
    gtk_widget_grab_focus(safe);
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    gtk_widget_destroy(dialog);
    while (gtk_events_pending()) gtk_main_iteration();
    return response;
}

struct job {
    GtkWidget *dialog;
    char *output, *reason;
    gboolean done, ok, stopped;
    guint watcher;
};

/* Keep the stop button available from the taskbar without covering the
 * application. The WM_CLASS belongs to our outer frame, not the PE. */
static gboolean minimize_when_ready(gpointer arg) {
    struct job *task = arg;
    GdkDisplay *screen = gtk_widget_get_display(task->dialog);
    if (!GDK_IS_X11_DISPLAY(screen)) {
        task->watcher = 0;
        return G_SOURCE_REMOVE;
    }
    GList *windows = gdk_screen_get_window_stack(gtk_widget_get_screen(task->dialog));
    gboolean found = FALSE;
    gdk_x11_display_error_trap_push(screen);
    for (GList *item = windows; item && !found; item = item->next) {
        XClassHint hint = {0};
        if (XGetClassHint(GDK_DISPLAY_XDISPLAY(screen), GDK_WINDOW_XID(item->data), &hint)) {
            found = !g_strcmp0(hint.res_class, "NekoWindow") &&
                    (!g_strcmp0(hint.res_name, "neko-play") || !g_strcmp0(hint.res_name, "neko-local"));
            if (hint.res_class) XFree(hint.res_class);
            if (hint.res_name) XFree(hint.res_name);
        }
    }
    gdk_x11_display_error_trap_pop_ignored(screen);
    g_list_free_full(windows, g_object_unref);
    if (!found) return G_SOURCE_CONTINUE;
    gtk_window_iconify(GTK_WINDOW(task->dialog));
    task->watcher = 0;
    return G_SOURCE_REMOVE;
}

static void completed(GObject *source, GAsyncResult *result, gpointer arg) {
    struct job *task = arg;
    GSubprocess *proc = G_SUBPROCESS(source);
    task->ok = g_subprocess_communicate_utf8_finish(proc, result, &task->output, &task->reason, NULL) &&
               g_subprocess_get_successful(proc);
    task->done = TRUE;
    gtk_dialog_response(GTK_DIALOG(task->dialog), GTK_RESPONSE_CLOSE);
}

json_t *run(const char *const *cmd, const char *progress, gboolean silent) {
    g_autoptr(GSubprocess) proc = g_subprocess_newv(cmd, G_SUBPROCESS_FLAGS_STDOUT_PIPE |
                                                   G_SUBPROCESS_FLAGS_STDERR_PIPE, NULL);
    struct job job = {0};
    if (progress && proc) {
        GtkWidget *box;
        job.dialog = dialog_new("Подготовка приложения", &box);
        heading(box, "system-run", progress, "NekoOS  ·  Локальный сеанс");
        GtkWidget *spinner = gtk_spinner_new();
        gtk_widget_set_size_request(spinner, 28, 28);
        gtk_box_pack_start(GTK_BOX(box), spinner, FALSE, FALSE, 0);
        gtk_spinner_start(GTK_SPINNER(spinner));
        if (!strcmp(cmd[1], "local"))
            line(box, "Дождитесь окна программы. Для сохранения данных закройте её обычным способом. «Остановить» прерывает сеанс и отменяет изменения.", 50);
        else if (!strcmp(cmd[1], "play"))
            line(box, "Дождитесь окна программы. Для сохранения прогресса выйдите через меню игры. Кнопка «Остановить» прерывает сеанс без записи изменений.", 50);
        else
            line(box, "Если появится мастер установки, следуйте его подсказкам. Прерванную подготовку можно отменить в меню «Программы Windows».", 56);
        gtk_dialog_add_button(GTK_DIALOG(job.dialog), "Остановить", GTK_RESPONSE_CANCEL);
        gtk_dialog_set_default_response(GTK_DIALOG(job.dialog), GTK_RESPONSE_NONE);
        gtk_widget_show_all(job.dialog);
        g_subprocess_communicate_utf8_async(proc, NULL, NULL, completed, &job);
        if (!strcmp(cmd[1], "play") || !strcmp(cmd[1], "local"))
            job.watcher = g_timeout_add(275, minimize_when_ready, &job);
        gtk_dialog_run(GTK_DIALOG(job.dialog));
        if (job.watcher) g_source_remove(job.watcher);
        if (!job.done) {
            job.stopped = TRUE;
            g_subprocess_force_exit(proc);
            while (!job.done) g_main_context_iteration(NULL, TRUE);
        }
        gtk_widget_destroy(job.dialog);
        while (gtk_events_pending()) gtk_main_iteration();
    } else if (proc) {
        job.ok = g_subprocess_communicate_utf8(proc, NULL, NULL, &job.output, &job.reason, NULL) &&
                 g_subprocess_get_successful(proc);
    }
    json_t *record = job.ok && job.output ? json_loads(job.output, JSON_REJECT_DUPLICATES, NULL) : NULL;
    if (!json_is_object(record)) {
        json_decref(record);
        record = NULL;
        if (!silent && !job.stopped) {
            const char *p = job.reason ? g_strrstr(job.reason, "neko: ") : NULL;
            message(p ? p + 6 : "Не удалось выполнить действие. Проверьте состояние в меню «Программы Windows».");
        }
    }
    g_free(job.output);
    g_free(job.reason);
    return record;
}

#ifndef NEKO_DESKTOP
static int launch(const char *id) {
    if (!architecture(id)) return message("Неизвестный профиль.");
    const char *cmd[] = {TOOL, "app", "open", id, NULL};
    json_auto_t *result = run(cmd, NULL, FALSE);
    return result ? 0 : 1;
}

static const char *description(const char *action) {
    if (!strcmp(action, "update")) return "Обновление";
    if (!strcmp(action, "downgrade")) return "Переход на более раннюю версию";
    if (!strcmp(action, "reinstall")) return "Переустановка";
    return "Установка";
}

static void details(GtkWidget *box, const char *path, json_t *plan, json_t *req) {
    GtkWidget *expand = gtk_expander_new("Файлы, источник и контрольные суммы");
    GtkWidget *info = gtk_box_new(GTK_ORIENTATION_VERTICAL, 6);
    gtk_container_set_border_width(GTK_CONTAINER(info), 8);
    detail(info, "Файл", path);
    detail(info, "SHA-256", field(plan,"sha256"));
    detail(info, "Профиль", field(plan,"id"));
    detail(info, "Источник", field(req,"origin"));
    size_t i;
    json_t *part;
    json_array_foreach(json_object_get(req,"components"), i, part) {
        g_autofree char *size = amount(part, "size");
        g_autofree char *row = g_strdup_printf("%s   ·   %s   ·   %s", field(part,"name"), size,
                                               yes(part,"cached") ? "проверен в кэше" : "будет загружен");
        line(info, row, 52);
        detail(info, "SHA-256", field(part,"sha256"));
    }
    gtk_container_add(GTK_CONTAINER(expand), info);
    gtk_box_pack_start(GTK_BOX(box), expand, FALSE, FALSE, 0);
}

static gboolean approve_file(const char *path, json_t *plan) {
    json_t *req = json_object_get(plan, "requirements");
    const char *arch = architecture(field(plan, "id"));
    gboolean enabled = digest(field(plan,"confirmation")) && yes(req,"runtime_available") && yes(req,"space_ok");
    GtkWidget *box;
    GtkWidget *dialog = dialog_new(enabled ? "Установка Windows-программы" : "Установка недоступна", &box);
    const char *action = field(plan, "action");
    g_autofree char *title = g_strdup_printf("NekoPad %s   ·   %s", field(plan, "version"), arch);
    g_autofree char *desc = g_strdup_printf("%s   ·   %s   ·   %s", description(action), field(plan, "publisher"),
                                            !strcmp(field(plan, "kind"), "msi") ? "MSI" : "EXE");
    heading(box, "accessories-text-editor", title, desc);
    g_autofree char *basename = g_path_get_basename(path);
    detail(box, "Проверено по каталогу NekoOS QA", basename);
    if (enabled) {
        g_autofree char *download = amount(req, "download_bytes");
        g_autofree char *need = amount(req, "required_bytes");
        g_autofree char *space = amount(req, "free_bytes");
        g_autofree char *size = g_strdup_printf("Загрузка   %s       Нужно   %s       Свободно   %s", download, need, space);
        line(box, size, 60);
        line(box, "Локально в Wine 11.18. Установщику доступны его файлы и временная папка. Редактор сможет менять документы своего профиля. У приложений нет внешней сети.", 56);
        if (!strcmp(action, "update") || !strcmp(action, "downgrade"))
            line(box, "После проверки вы сможете вернуть предыдущую версию через меню «Программы Windows».", 56);
    } else {
        line(box, field(plan, "reason"), 54);
        if (!yes(req, "runtime_available"))
            line(box, "Откройте оригинал на компьютере с Windows либо вернитесь к установке после добавления Wine 11.18 в NekoOS. Удалённый запуск отключён.", 54);
    }
    details(box, path, plan, req);
    const char *button = !strcmp(action, "update") ? "Обновить   Ctrl+Enter" :
                         !strcmp(action, "reinstall") ? "Переустановить   Ctrl+Enter" : "Установить   Ctrl+Enter";
    return respond(dialog, enabled ? "Отмена" : "Закрыть", enabled ? button : NULL, FALSE) == GTK_RESPONSE_ACCEPT && enabled;
}

static gboolean approve_download(json_t *consent, json_t *req) {
    if (!digest(field(consent, "sha256")) || !*field(consent, "notice")) return FALSE;
    GtkWidget *box;
    GtkWidget *dialog = dialog_new("Загрузка компонента", &box);
    heading(box, "folder-download", field(consent, "name"), field(req, "origin"));
    line(box, field(consent, "notice"), 54);
    detail(box, "SHA-256", field(consent, "sha256"));
    return respond(dialog, "Отмена", "Разрешить   Ctrl+Enter", FALSE) == GTK_RESPONSE_ACCEPT;
}

static int installed(json_t *record) {
    const char *id = field(record, "id");
    if (!architecture(id)) return message("Не удалось определить установленное приложение.");
    GtkWidget *box;
    GtkWidget *dialog = dialog_new("Программа установлена", &box);
    g_autofree char *title = g_strdup_printf("NekoPad %s   ·   %s", field(record,"version"), architecture(id));
    heading(box, "emblem-default", title, "Проверка запуска пройдена");
    line(box, "Ярлык добавлен в меню Xfce. Для обновления откройте новый установщик. Управление доступно в разделе «Программы Windows».", 56);
    if (respond(dialog, "Готово", "Открыть   Ctrl+Enter", FALSE) == GTK_RESPONSE_ACCEPT) return launch(id);
    return 0;
}

static int manage_action(const char *id, const char *action) {
    const char *cmd[] = {TOOL, "app", "plan", action, id, NULL};
    json_auto_t *plan = run(cmd, NULL, FALSE);
    if (!plan) return 1;
    const char *token = field(plan, "confirmation");
    if (!architecture(id) || strcmp(field(plan,"id"), id) || strcmp(field(plan,"action"), action) ||
        !yes(plan, "keep_documents") || !digest(token)) return message("Проверьте план ещё раз.");
    json_t *state = json_object_get(plan, "installed");
    const char *title, *prompt, *button, *progress;
    gboolean deleting = !strcmp(action, "remove");
    if (!strcmp(action, "rollback")) {
        title = "Возврат предыдущей версии";
        prompt = "Документы сохранятся. Текущая версия останется в резерве.";
        button = "Вернуть   Ctrl+Enter";
        progress = "Возврат версии";
    } else if (deleting) {
        title = "Удаление приложения";
        prompt = "Убрать все установленные версии этой программы, её кэш и ярлык? Ваши документы останутся в папке профиля.";
        button = "Удалить   Ctrl+Enter";
        progress = "Удаление";
    } else if (!strcmp(action, "recover")) {
        title = "Восстановление приложения";
        prompt = "Убрать незавершённую подготовку и восстановить ярлык последней подтверждённой версии? Документы сохранятся.";
        button = "Восстановить   Ctrl+Enter";
        progress = "Восстановление";
    } else if (!strcmp(action, "resume")) {
        title = "Перезапуск среды Windows";
        prompt = "Мастер запросил перезапуск. NekoOS заново откроет среду этой программы и проверит её. Сеанс Linux продолжит работать.";
        button = "Продолжить   Ctrl+Enter";
        progress = "Проверка после перезапуска";
    } else {
        return message("Неизвестное действие.");
    }
    GtkWidget *box;
    GtkWidget *dialog = dialog_new(title, &box);
    g_autofree char *summary = g_strdup_printf("NekoPad  ·  %s", architecture(id));
    heading(box, deleting ? "edit-delete" : "view-refresh", title, summary);
    line(box, prompt, 55);
    detail(box, "Текущая версия", field(state, "current"));
    detail(box, "Резерв", field(state, "previous"));
    detail(box, "Подготовлена", field(json_object_get(state, "pending"), "version"));
    if (deleting) {
        json_t *inventory = json_object_get(state, "inventory");
        g_autofree char *size = amount(inventory, "program_bytes");
        g_autofree char *cache = amount(inventory, "cache_bytes");
        g_autofree char *size_line = g_strdup_printf("Файлы программы   %s       Кэш   %s", size, cache);
        line(box, size_line, 55);
    }
    if (respond(dialog, !strcmp(action, "resume") ? "Позже" : "Отмена", button, deleting) != GTK_RESPONSE_ACCEPT) return 0;
    const char *apply[] = {TOOL, "app", action, "--accept", token, id, NULL};
    json_auto_t *updated = run(apply, progress, FALSE);
    if (!updated) return 1;
    if (!strcmp(action, "resume") && !strcmp(field(updated, "result"), "installed")) return installed(updated);
    return strcmp(field(updated, "result"), action) ? message("Откройте список и проверьте состояние программы.") : 0;
}

int neko_install(const char *path) {
    const char *preview[] = {TOOL, "setup", "plan", "--", path, NULL};
    json_auto_t *plan = run(preview, NULL, TRUE);
    if (!plan) return -1; /* Unknown files still have a read-only viewer. */
    const char *arch = architecture(field(plan, "id"));
    json_t *req = json_object_get(plan, "requirements");
    if (json_integer_value(json_object_get(plan, "schema")) != 1 || !arch || strcmp(field(plan, "architecture"), arch) ||
        !json_is_object(req) || !digest(field(plan, "sha256")) || strcmp(field(plan, "publisher"), "NekoOS QA") ||
        !json_is_false(json_object_get(req, "network_for_application")) || !json_is_false(json_object_get(req, "remote")) ||
        !json_is_false(json_object_get(req, "windows_guest"))) return message("Не удалось проверить план установки.");
    if (!approve_file(path, plan)) return 0;
    json_t *consent = json_object_get(req, "consent");
    if (!json_is_null(consent) && !approve_download(consent, req)) return 0;
    const char *token = field(plan, "confirmation");
    const char *simple[] = {TOOL, "setup", "apply", "--accept", token, "--", path, NULL};
    const char *download[] = {TOOL, "setup", "apply", "--accept", token, "--allow-component",
                              field(consent, "sha256"), "--", path, NULL};
    json_auto_t *out = run(json_is_null(consent) ? simple : download, "Подготовка NekoPad", FALSE);
    if (!out) return 1;
    const char *result = field(out, "result");
    if (!strcmp(result, "cancelled")) return 0;
    if (strcmp(field(out,"id"), field(plan,"id"))) return message("Получен другой профиль приложения.");
    if (!strcmp(result, "restart")) return manage_action(field(plan,"id"), "resume");
    if (!strcmp(result, "installed")) return installed(out);
    return message("Неизвестный результат установки.");
}

static int choose_installer(void) {
    GtkWidget *picker = gtk_file_chooser_dialog_new("Открыть установщик", NULL, GTK_FILE_CHOOSER_ACTION_OPEN,
                       "Отмена", GTK_RESPONSE_CANCEL, "Проверить", GTK_RESPONSE_ACCEPT, NULL);
    GtkFileChooser *chooser = GTK_FILE_CHOOSER(picker);
    gtk_file_chooser_set_local_only(chooser, TRUE);
    GtkFileFilter *filter = gtk_file_filter_new();
    gtk_file_filter_set_name(filter, "Программы Windows (.exe, .msi)");
    gtk_file_filter_add_pattern(filter, "*.[eE][xX][eE]");
    gtk_file_filter_add_pattern(filter, "*.[mM][sS][iI]");
    gtk_file_chooser_add_filter(chooser, filter);
    const char *start = g_get_user_special_dir(G_USER_DIRECTORY_DOWNLOAD);
    if (start) gtk_file_chooser_set_current_folder(chooser, start);
    g_autofree char *path = gtk_dialog_run(GTK_DIALOG(picker)) == GTK_RESPONSE_ACCEPT ?
                          gtk_file_chooser_get_filename(chooser) : NULL;
    gtk_widget_destroy(picker);
    return path ? neko_inspect(path) : 0;
}

enum { CHOOSE = 1, PREVIOUS, REMOVE, CHECK, RECOVER, OPEN, SELECTED };

static void selected(GtkButton *button, gpointer owner) {
    int response = GPOINTER_TO_INT(g_object_get_data(G_OBJECT(button), "response"));
    gtk_dialog_response(GTK_DIALOG(owner), response);
}

static void operation(GtkWidget *box, GtkWidget *dialog, GtkAccelGroup *keys,
                      const char *title, guint code, gint response) {
    GtkWidget *button = gtk_button_new_with_label(title);
    if (response == OPEN || response == CHECK)
        gtk_style_context_add_class(gtk_widget_get_style_context(button), GTK_STYLE_CLASS_SUGGESTED_ACTION);
    if (code) gtk_widget_add_accelerator(button, "clicked", keys, code, GDK_CONTROL_MASK, GTK_ACCEL_VISIBLE);
    gtk_box_pack_start(GTK_BOX(box), button, FALSE, TRUE, 0);
    g_object_set_data(G_OBJECT(button), "response", GINT_TO_POINTER(response));
    g_signal_connect(button, "clicked", G_CALLBACK(selected), dialog);
}

static void choice(GtkComboBox *combo, gpointer owner) {
    if (gtk_combo_box_get_active(combo) >= 0)
        gtk_dialog_response(GTK_DIALOG(owner), SELECTED);
}

int neko_manager(void) {
    int index = 0;
    for (;;) {
        const char *cmd[] = {TOOL, "app", "list", NULL};
        json_auto_t *data = run(cmd, NULL, FALSE);
        if (!data) return 1;
        json_t *rows = json_object_get(data, "applications");
        if (!json_is_array(rows) || json_array_size(rows) > 2) return message("Не удалось прочитать список программ.");
        json_t *apps[2] = {NULL, NULL};
        int count = 0;
        size_t i;
        json_t *record;
        json_array_foreach(rows, i, record) {
            if (!architecture(field(record, "id"))) return message("Неизвестный профиль.");
            if (*field(record, "current") || json_is_object(json_object_get(record, "pending")))
                apps[count++] = record;
        }
        if (index >= count || index < 0) index = 0;
        GtkWidget *box;
        GtkWidget *dialog = dialog_new("Программы Windows", &box);
        heading(box, "application-x-executable", "Программы Windows", "Локальные приложения NekoOS  ·  Тестовый сеанс");
        g_autoptr(GtkAccelGroup) keys = gtk_accel_group_new();
        gtk_window_add_accel_group(GTK_WINDOW(dialog), keys);
        GtkWidget *combo = gtk_combo_box_text_new();
        GtkWidget *actions = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
        gtk_box_pack_start(GTK_BOX(box), combo, FALSE, FALSE, 0);
        const char *id = NULL;
        if (count) {
            for (int j = 0; j < count; ++j) {
                const char *version = field(apps[j], "current");
                g_autofree char *name = g_strdup_printf("NekoPad   ·   %s   ·   %s", architecture(field(apps[j],"id")),
                                                        *version ? version : "Подготовка");
                gtk_combo_box_text_append_text(GTK_COMBO_BOX_TEXT(combo), name);
            }
            gtk_combo_box_set_active(GTK_COMBO_BOX(combo), index);
            g_signal_connect(combo, "changed", G_CALLBACK(choice), dialog);
            json_t *app = apps[index];
            json_t *p = json_object_get(app, "pending");
            id = field(app, "id");
            if (*field(app,"current")) {
                detail(box, "Установлено", field(app, "current"));
                operation(actions, dialog, keys, "Открыть", GDK_KEY_Return, OPEN);
            }
            if (json_is_object(p)) {
                if (!strcmp(field(p, "phase"), "restart")) {
                    line(box, "Осталось перезапустить среду программы. Ваш сеанс Linux останется открытым.", 53);
                    operation(actions, dialog, keys, "Продолжить", GDK_KEY_p, CHECK);
                } else {
                    line(box, "Подготовка не завершена. Восстановите последний сохранённый выбор.", 53);
                }
                operation(actions, dialog, keys, "Восстановить", GDK_KEY_b, RECOVER);
            } else {
                if (*field(app,"previous")) {
                    g_autofree char *restore = g_strdup_printf("Вернуть %s", field(app, "previous"));
                    operation(actions, dialog, keys, restore, GDK_KEY_r, PREVIOUS);
                }
                if (!yes(app, "menu")) operation(actions, dialog, keys, "Вернуть ярлык", GDK_KEY_b, RECOVER);
                operation(actions, dialog, keys, "Удалить…", GDK_KEY_d, REMOVE);
            }
            if (yes(app, "document_present")) line(box, "У программы есть сохранённые документы.", 54);
        } else {
            gtk_widget_set_no_show_all(combo, TRUE);
            line(box, "Установленных программ пока нет. Откройте файл EXE или MSI в «Загрузках» либо выберите его здесь.", 53);
        }
        gtk_box_pack_start(GTK_BOX(box), actions, FALSE, FALSE, 0);
        line(box, "Для установки и обновления выберите файл. Сначала вы увидите источник, объём загрузки и доступ к файлам.", 56);
        GtkWidget *pick = gtk_dialog_add_button(GTK_DIALOG(dialog), "Выбрать файл…", CHOOSE);
        gtk_widget_add_accelerator(pick, "clicked", keys, GDK_KEY_o, GDK_CONTROL_MASK, GTK_ACCEL_VISIBLE);
        GtkWidget *close = gtk_dialog_add_button(GTK_DIALOG(dialog), "Закрыть", GTK_RESPONSE_CLOSE);
        gtk_widget_show_all(dialog);
        gtk_widget_grab_focus(close);
        int response = gtk_dialog_run(GTK_DIALOG(dialog));
        index = gtk_combo_box_get_active(GTK_COMBO_BOX(combo));
        gtk_widget_destroy(dialog);
        while (gtk_events_pending()) gtk_main_iteration();
        if (response == SELECTED) continue;
        if (response == CHOOSE) { choose_installer(); continue; }
        if (response <= 0 || !id) return 0;
        if (response == OPEN) return launch(id);
        const char *action = response == CHECK ? "resume" : response == PREVIOUS ? "rollback" :
                             response == RECOVER ? "recover" : response == REMOVE ? "remove" : NULL;
        if (!action) return 0;
        manage_action(id, action);
    }
}
#endif
