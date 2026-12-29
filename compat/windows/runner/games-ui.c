/* This route exists only on the explicit offline test image. Both actions
 * start with the same inert inspection; a file name cannot grant execution. */
#include "viewer.h"

enum { INSTALL_GAME = 1, REMOVE_GAME };

static void space(GtkWidget *box, json_t *plan) {
    g_autofree char *free = amount(plan, "free");
    g_autofree char *needed = amount(plan, "required");
    g_autofree char *hint = g_strdup_printf("Нужно %s с учётом временной копии. Свободно %s.", needed, free);
    line(box, hint, 56);
}

static const char *game_name(json_t *plan) {
    return yes(plan, "installed") ? field(plan, "name") : field(plan, "exe");
}

static const char *route(json_t *plan) {
    return yes(plan, "unverified") ? "local" : "play";
}

/* Show the actual set bound to the consent token. Plain text, never markup.
 * A single scrollable buffer keeps a large directory from creating thousands
 * of GTK widgets. Large paths wrap and can be copied without elision. */
static void inventory(GtkWidget *box, json_t *plan) {
    json_t *files = json_object_get(plan, "files");
    json_t *saved = json_object_get(plan, "saved_files");
    g_autofree char *caption = g_strdup_printf("Показать состав   ·   %zu в комплекте   ·   %zu в профиле",
                                               json_array_size(files), json_array_size(saved));
    GtkWidget *more = gtk_expander_new(caption);
    GtkWidget *scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_widget_set_size_request(scroll, -1, 142);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(scroll), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    GtkWidget *view = gtk_text_view_new();
    gtk_text_view_set_editable(GTK_TEXT_VIEW(view), FALSE);
    gtk_text_view_set_wrap_mode(GTK_TEXT_VIEW(view), GTK_WRAP_WORD_CHAR);
    gtk_text_view_set_left_margin(GTK_TEXT_VIEW(view), 8);
    gtk_text_view_set_right_margin(GTK_TEXT_VIEW(view), 8);
    gtk_text_view_set_pixels_above_lines(GTK_TEXT_VIEW(view), 3);
    GString *text = g_string_new("");
    for (int part = 0; part < 2; part++) {
        json_t *entries = part ? saved : files;
        if (!json_array_size(entries)) continue;
        g_string_append(text, part ? "\nЛичные данные этой программы\n" : "Выбранные файлы\n");
        size_t i;
        json_t *entry;
        json_array_foreach(entries, i, entry) {
            g_autofree char *size = yes(entry, "directory") ? g_strdup("Папка") : amount(entry, "size");
            g_string_append_printf(text, "%s   ·   %s\n", field(entry, "path"), size);
        }
    }
    gtk_text_buffer_set_text(gtk_text_view_get_buffer(GTK_TEXT_VIEW(view)), text->str, -1);
    g_string_free(text, TRUE);
    gtk_container_add(GTK_CONTAINER(scroll), view);
    gtk_container_add(GTK_CONTAINER(more), scroll);
    gtk_box_pack_start(GTK_BOX(box), more, FALSE, FALSE, 0);
}

static void permissions(GtkWidget *box, json_t *plan, gboolean install) {
    line(box, !strcmp(field(plan, "scope"), "selection")
         ? "Доступна копия одного файла. Остальные загрузки останутся закрыты."
         : "Доступна копия всей выбранной папки, включая скрытые файлы.", 56);
    line(box, install
         ? "Мастер получит отдельное окно и временную папку Install для записи."
         : "Программа получит отдельное окно и сможет менять данные своего профиля.", 56);
    line(box, "Закрыты домашняя папка, другие окна, буфер обмена, сеть и устройства. Прав администратора нет.", 56);
    inventory(box, plan);
}

static json_t *apply(json_t *plan, const char *progress) {
    const char *cmd[] = {TOOL, route(plan), "apply", field(plan,"action"), field(plan,"target"), "--accept",
                         field(plan,"confirmation"), "--", field(plan,"file"), NULL};
    if (!yes(plan, "enough") || strlen(cmd[6]) != 64 || !g_path_is_absolute(cmd[8])) {
        message("Проверьте свободное место и заново откройте файл.");
        return NULL;
    }
    return run(cmd, progress, FALSE);
}

static void extra(GtkWidget *dialog, const char *text, int action, guint symbol) {
    GtkWidget *button = gtk_dialog_add_button(GTK_DIALOG(dialog), text, action);
    GtkAccelGroup *group = gtk_accel_group_new();
    gtk_window_add_accel_group(GTK_WINDOW(dialog), group);
    gtk_widget_add_accelerator(button, "clicked", group, symbol, GDK_CONTROL_MASK, GTK_ACCEL_VISIBLE);
    g_object_unref(group);
}

static int choose(json_t *plan) {
    GtkWidget *box;
    gboolean local = yes(plan, "unverified");
    gboolean msi = local && !strcmp(field(plan, "format"), "msi");
    GtkWidget *dialog = dialog_new(local ? "Открыть программу" : "Открыть игру", &box);
    gboolean installed = yes(plan, "installed");
    g_autofree char *size = amount(plan, "bytes");
    g_autofree char *summary = g_strdup_printf("Windows %s   ·   %s   ·   %s", field(plan, "machine"),
                                               installed ? "Установлена" : "Из папки", size);
    if (local) {
        GtkWidget *scroll = gtk_widget_get_ancestor(box, GTK_TYPE_SCROLLED_WINDOW);
        if (scroll) gtk_scrolled_window_set_max_content_height(GTK_SCROLLED_WINDOW(scroll), 418);
        g_autofree char *format = g_strdup_printf("%s %s   ·   %s   ·   Локальный файл",
                                                   msi ? "MSI" : "EXE", field(plan, "machine"), size);
        heading(box, "dialog-warning", "Не проверено", format);
        detail(box, "Файл", field(plan, "file"));
        line(box, "Формат и разрядность прочитаны из файла. Издатель и источник загрузки неизвестны.", 56);
        permissions(box, plan, msi);
    } else {
        heading(box, "applications-games", game_name(plan), summary);
        line(box, "Запускайте только знакомые программы. Издатель не проверен.", 56);
        detail(box, "Файл", field(plan, "file"));
        line(box, "Игра получит копию всей своей папки, включая скрытые файлы, и свой прогресс. Сеть и общая домашняя папка недоступны.", 56);
        if (!installed)
            line(box, "Для мастера установки выберите «Установить…».", 56);
    }
    if (!yes(plan, "enough")) space(box, plan);

    GtkWidget *more = gtk_expander_new("Среда, файлы и сохранения");
    GtkWidget *details = gtk_box_new(GTK_ORIENTATION_VERTICAL, 6);
    gtk_container_set_border_width(GTK_CONTAINER(details), 8);
    detail(details, "Среда", field(plan, "runtime"));
    detail(details, "SHA-256 программы", field(plan, "sha256"));
    detail(details, "SHA-256 папки", field(plan, "tree"));
    detail(details, "Профиль", field(plan, "profile"));
    g_autofree char *saved = amount(plan, "saved_bytes");
    detail(details, local ? "Данные" : "Прогресс", saved);
    space(details, plan);
    gtk_container_add(GTK_CONTAINER(more), details);
    gtk_box_pack_start(GTK_BOX(box), more, FALSE, FALSE, 0);
    if (installed)
        extra(dialog, "Удалить…   Ctrl+D", REMOVE_GAME, GDK_KEY_d);
    else if (yes(plan,"enough"))
        extra(dialog, "Установить…   Ctrl+I", INSTALL_GAME, GDK_KEY_i);
    const char *action = local ? "Открыть   Ctrl+Enter" : "Играть   Ctrl+Enter";
    return respond(dialog, "Отмена", yes(plan,"enough") && !msi ? action : NULL, FALSE);
}

static char *destination(const char *suggestion, gboolean local) {
    GtkWidget *box;
    GtkWidget *dialog = dialog_new(local ? "Папка программы" : "Папка игры", &box);
    heading(box, "folder-new", local ? "Где установить программу?" : "Где установить игру?",
            local ? "Новая папка внутри ~/Windows Apps" : "Новая папка внутри ~/Games");
    GtkWidget *entry = gtk_entry_new();
    gtk_entry_set_max_length(GTK_ENTRY(entry), 48);
    gtk_entry_set_text(GTK_ENTRY(entry), suggestion);
    gtk_entry_set_activates_default(GTK_ENTRY(entry), TRUE);
    gtk_box_pack_start(GTK_BOX(box), entry, FALSE, FALSE, 0);
    line(box, local ? "Это имя появится в меню приложений. После выбора папки нужно подтвердить установку."
         : "Имя папки появится в меню «Игры». Если оно занято, выберите другое. Установка начнётся только после проверки.", 56);
    gtk_dialog_add_button(GTK_DIALOG(dialog), "Отмена", GTK_RESPONSE_CANCEL);
    gtk_dialog_add_button(GTK_DIALOG(dialog), "Далее", GTK_RESPONSE_ACCEPT);
    gtk_dialog_set_default_response(GTK_DIALOG(dialog), GTK_RESPONSE_ACCEPT);
    gtk_widget_show_all(dialog);
    gtk_widget_grab_focus(entry);
    gtk_editable_select_region(GTK_EDITABLE(entry), 0, -1);
    int response = gtk_dialog_run(GTK_DIALOG(dialog));
    char *result = response == GTK_RESPONSE_ACCEPT ? g_strdup(gtk_entry_get_text(GTK_ENTRY(entry))) : NULL;
    gtk_widget_destroy(dialog);
    return result;
}

static int change(json_t *original, gboolean remove) {
    gboolean local = yes(original, "unverified");
    g_autofree char *name = g_strdup(field(original, "name"));
    if (local && !strcmp(field(original, "scope"), "selection")) {
        g_free(name);
        name = g_strdup(field(original, "exe"));
        char *dot = strrchr(name, '.');
        if (dot) *dot = '\0';
    }
    g_autofree char *target = remove ? g_strdup("") : destination(name, local);
    if (!target) return 0;
    const char *cmd[] = {TOOL, route(original), "plan", remove ? "remove" : "install", target,
                         "--", field(original, "file"), NULL};
    json_auto_t *plan = run(cmd, NULL, FALSE);
    if (!plan) return 1;
    if (yes(plan, "unverified") != local || strcmp(field(original, "tree"), field(plan, "tree")) ||
        strcmp(field(original, "folder_id"), field(plan, "folder_id")))
        return message("Папка изменилась. Заново откройте файл.");
    GtkWidget *box;
    GtkWidget *dialog = dialog_new(local ? (remove ? "Удаление программы" : "Мастер программы") :
                                    (remove ? "Удаление игры" : "Мастер игры"), &box);
    const char *caption = remove ? "Удалить   Ctrl+Enter" : "Продолжить   Ctrl+Enter";
    if (local && remove) {
        heading(box, "edit-delete", game_name(plan), "Удалить программу и её ярлык?");
        line(box, "Ваши данные останутся в личном профиле. Установка той же сборки в ту же папку вернёт к ним доступ.", 56);
    } else if (local) {
        heading(box, "dialog-warning", "Не проверено", "Разрешить установку программы?");
        detail(box, "Установщик", field(plan, "file"));
        permissions(box, plan, TRUE);
        space(box, plan);
    } else if (remove) {
        heading(box, "edit-delete", game_name(plan), "Удалить игру и её ярлык?");
        line(box, "Файлы игры будут удалены. Сохранения останутся в личном профиле и будут доступны после установки той же сборки в ту же папку.", 56);
    } else {
        heading(box, "system-software-install", target, "Разрешить запуск мастера?");
        line(box, "Проверьте источник. Мастер увидит все файлы своей папки и сможет записывать в отдельный каталог Install. Сеть отключена.", 56);
        detail(box, "Установщик", field(plan, "file"));
        space(box, plan);
    }
    detail(box, local ? "Папка программы" : "Папка игры", field(plan, "destination"));
    if (respond(dialog,"Отмена",yes(plan,"enough") ? caption : NULL,remove) != GTK_RESPONSE_ACCEPT) return 0;

    json_auto_t *done = apply(plan, remove ? NULL : "Мастер установки");
    if (!done) return 1;
    if (!strcmp(field(done,"result"), "cancelled")) return 0;
    if (strcmp(field(done,"result"), remove ? "removed" : "installed")) return message("Операция не завершена.");
    dialog = dialog_new(local ? (remove ? "Программа удалена" : "Программа установлена") :
                        (remove ? "Игра удалена" : "Игра установлена"), &box);
    heading(box, "emblem-ok", remove ? game_name(plan) : target,
            remove ? "Сохранения оставлены в профиле" :
            local ? "Доступна в меню приложений" : "Доступна в меню «Игры»");
    if (!remove) detail(box, "Программа", field(done, "file"));
    if (respond(dialog, "Закрыть", remove ? NULL : "Открыть папку   Ctrl+Enter", FALSE) == GTK_RESPONSE_ACCEPT && !remove) {
        g_autofree char *uri = g_filename_to_uri(field(plan, "destination"), NULL, NULL);
        if (!uri || !gtk_show_uri_on_window(NULL, uri, GDK_CURRENT_TIME, NULL))
            return message("Не удалось открыть папку. Программа доступна из меню.");
    }
    return 0;
}

int neko_folder(const char *path, const char *id, gboolean local) {
    const char *command = local ? "local" : "play";
#ifdef NEKO_DESKTOP
    if (!local) return message("Неизвестный режим открытия программы.");
    g_autofree char *pending = g_build_filename(g_get_home_dir(),
            ".local/share/nekoos/windows/pending.json", NULL);
#else
    g_autofree char *pending = g_build_filename(g_get_home_dir(), local ?
            ".local/share/nekoos/qa-local/pending.json" : ".local/share/nekoos/qa-games/pending.json", NULL);
#endif
    if (g_file_test(pending, G_FILE_TEST_EXISTS)) {
        GtkWidget *box;
        GtkWidget *dialog = dialog_new(local ? "Восстановление программы" : "Восстановление игры", &box);
        heading(box, "document-revert", "Завершить прерванную операцию?", "Проверка папки и ярлыка");
        line(box, "Осталась подтверждённая установка или удаление. NekoOS проверит файлы. Повторного запуска EXE не будет.", 56);
        if (respond(dialog,"Отмена","Завершить   Ctrl+Enter",FALSE) != GTK_RESPONSE_ACCEPT) return 0;
        const char *resume[] = {TOOL, command, "recover", NULL};
        json_auto_t *done = run(resume, NULL, FALSE);
        if (!done) return 1;
        dialog = dialog_new("Операция завершена", &box);
        const gboolean removed = !strcmp(field(done,"result"),"removed");
        heading(box, "emblem-ok", local ? (removed ? "Программа удалена" : "Программа установлена") :
                (removed ? "Игра удалена" : "Игра установлена"),
                "Изменения сохранены");
        respond(dialog, "Закрыть", NULL, FALSE);
        return 0;
    }
    const char *direct[] = {TOOL, command, "plan", "launch", "", "--", path, NULL};
    const char *shortcut[] = {TOOL, command, "menu", id, NULL};
    json_auto_t *plan = run(id ? shortcut : direct, NULL, FALSE);
    if (!plan) return 1;
    if (yes(plan, "unverified") != local || strcmp(field(plan, "action"), "launch") ||
        (id && !yes(plan, "installed")) || (local && (!json_is_array(json_object_get(plan, "files")) ||
        !json_is_array(json_object_get(plan, "saved_files")) || strcmp(field(plan, "origin"), "local"))))
        return message("Не удалось проверить запуск программы.");
    int response = choose(plan);
    if (response == INSTALL_GAME || response == REMOVE_GAME) return change(plan, response == REMOVE_GAME);
    if (response != GTK_RESPONSE_ACCEPT) return 0;
    json_auto_t *result = apply(plan, local ? "Программа Windows" : "Игра Windows");
    return result && !strcmp(field(result, "result"), local ? "opened" : "played") ? 0 : 1;
}
