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

static json_t *apply(json_t *plan, const char *progress) {
    const char *cmd[] = {TOOL, "play", "apply", field(plan,"action"), field(plan,"target"), "--accept",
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
    GtkWidget *dialog = dialog_new("Открыть игру", &box);
    gboolean installed = yes(plan, "installed");
    g_autofree char *size = amount(plan, "bytes");
    g_autofree char *summary = g_strdup_printf("Windows %s   ·   %s   ·   %s", field(plan, "machine"),
                                               installed ? "Установлена" : "Из папки", size);
    heading(box, "applications-games", game_name(plan), summary);
    line(box, "Запускайте только знакомые программы. Издатель не проверен.", 56);
    detail(box, "Файл", field(plan, "file"));
    line(box, "Игра получит копию всей своей папки, включая скрытые файлы, и свой прогресс. Сеть и общая домашняя папка недоступны.", 56);
    if (!installed)
        line(box, "Для мастера установки выберите «Установить…».", 56);
    if (!yes(plan, "enough")) space(box, plan);

    GtkWidget *more = gtk_expander_new("Среда, файлы и сохранения");
    GtkWidget *details = gtk_box_new(GTK_ORIENTATION_VERTICAL, 6);
    gtk_container_set_border_width(GTK_CONTAINER(details), 8);
    detail(details, "Среда", field(plan, "runtime"));
    detail(details, "SHA-256 программы", field(plan, "sha256"));
    detail(details, "SHA-256 папки", field(plan, "tree"));
    detail(details, "Профиль", field(plan, "profile"));
    g_autofree char *saved = amount(plan, "saved_bytes");
    detail(details, "Прогресс", saved);
    space(details, plan);
    gtk_container_add(GTK_CONTAINER(more), details);
    gtk_box_pack_start(GTK_BOX(box), more, FALSE, FALSE, 0);
    if (installed)
        extra(dialog, "Удалить…   Ctrl+D", REMOVE_GAME, GDK_KEY_d);
    else if (yes(plan,"enough"))
        extra(dialog, "Установить…   Ctrl+I", INSTALL_GAME, GDK_KEY_i);
    return respond(dialog, "Отмена", yes(plan,"enough") ? "Играть   Ctrl+Enter" : NULL, FALSE);
}

static char *destination(const char *suggestion) {
    GtkWidget *box;
    GtkWidget *dialog = dialog_new("Папка игры", &box);
    heading(box, "folder-new", "Где установить игру?", "Новая папка внутри ~/Games");
    GtkWidget *entry = gtk_entry_new();
    gtk_entry_set_max_length(GTK_ENTRY(entry), 48);
    gtk_entry_set_text(GTK_ENTRY(entry), suggestion);
    gtk_entry_set_activates_default(GTK_ENTRY(entry), TRUE);
    gtk_box_pack_start(GTK_BOX(box), entry, FALSE, FALSE, 0);
    line(box, "Имя папки появится в меню «Игры». Если оно занято, выберите другое. Установка начнётся только после проверки.", 56);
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
    g_autofree char *target = remove ? g_strdup("") : destination(field(original, "name"));
    if (!target) return 0;
    const char *cmd[] = {TOOL, "play", "plan", remove ? "remove" : "install", target,
                         "--", field(original, "file"), NULL};
    json_auto_t *plan = run(cmd, NULL, FALSE);
    if (!plan) return 1;
    if (strcmp(field(original, "tree"), field(plan, "tree")) ||
        strcmp(field(original, "folder_id"), field(plan, "folder_id")))
        return message("Папка изменилась. Заново откройте файл.");
    GtkWidget *box;
    GtkWidget *dialog = dialog_new(remove ? "Удаление игры" : "Мастер игры", &box);
    const char *caption = remove ? "Удалить   Ctrl+Enter" : "Продолжить   Ctrl+Enter";
    if (remove) {
        heading(box, "edit-delete", game_name(plan), "Удалить игру и её ярлык?");
        line(box, "Файлы игры будут удалены. Сохранения останутся в личном профиле и будут доступны после установки той же сборки в ту же папку.", 56);
    } else {
        heading(box, "system-software-install", target, "Разрешить запуск мастера?");
        line(box, "Проверьте источник. Мастер увидит все файлы своей папки и сможет записывать в отдельный каталог Install. Сеть отключена.", 56);
        detail(box, "Установщик", field(plan, "file"));
        space(box, plan);
    }
    detail(box, "Папка игры", field(plan, "destination"));
    if (respond(dialog,"Отмена",yes(plan,"enough") ? caption : NULL,remove) != GTK_RESPONSE_ACCEPT) return 0;

    json_auto_t *done = apply(plan, remove ? NULL : "Мастер установки");
    if (!done) return 1;
    if (!strcmp(field(done,"result"), "cancelled")) return 0;
    if (strcmp(field(done,"result"), remove ? "removed" : "installed")) return message("Операция не завершена.");
    dialog = dialog_new(remove ? "Игра удалена" : "Игра установлена", &box);
    heading(box, "emblem-ok", remove ? game_name(plan) : target,
            remove ? "Сохранения оставлены в профиле" : "Доступна в меню «Игры»");
    if (!remove) detail(box, "Программа", field(done, "file"));
    if (respond(dialog, "Закрыть", remove ? NULL : "Открыть папку   Ctrl+Enter", FALSE) == GTK_RESPONSE_ACCEPT && !remove) {
        g_autofree char *uri = g_filename_to_uri(field(plan, "destination"), NULL, NULL);
        if (!uri || !gtk_show_uri_on_window(NULL, uri, GDK_CURRENT_TIME, NULL))
            return message("Не удалось открыть папку. Игра доступна из меню.");
    }
    return 0;
}

int neko_game(const char *path, const char *id) {
    g_autofree char *pending = g_build_filename(g_get_home_dir(), ".local/share/nekoos/qa-games/pending.json", NULL);
    if (g_file_test(pending, G_FILE_TEST_EXISTS)) {
        GtkWidget *box;
        GtkWidget *dialog = dialog_new("Восстановление игры", &box);
        heading(box, "document-revert", "Завершить прерванную операцию?", "Проверка папки и ярлыка");
        line(box, "Осталась подтверждённая установка или удаление. NekoOS проверит файлы. Повторного запуска EXE не будет.", 56);
        if (respond(dialog,"Отмена","Завершить   Ctrl+Enter",FALSE) != GTK_RESPONSE_ACCEPT) return 0;
        const char *resume[] = {TOOL, "play", "recover", NULL};
        json_auto_t *done = run(resume, NULL, FALSE);
        if (!done) return 1;
        dialog = dialog_new("Операция завершена", &box);
        heading(box, "emblem-ok", !strcmp(field(done,"result"),"removed") ? "Игра удалена" : "Игра установлена",
                "Изменения сохранены");
        respond(dialog, "Закрыть", NULL, FALSE);
        return 0;
    }
    const char *direct[] = {TOOL, "play", "plan", "launch", "", "--", path, NULL};
    const char *shortcut[] = {TOOL, "play", "menu", id, NULL};
    json_auto_t *plan = run(id ? shortcut : direct, NULL, FALSE);
    if (!plan) return 1;
    if (strcmp(field(plan, "action"), "launch") || (id && !yes(plan, "installed")))
        return message("Не удалось проверить запуск игры.");
    int response = choose(plan);
    if (response == INSTALL_GAME || response == REMOVE_GAME) return change(plan, response == REMOVE_GAME);
    if (response != GTK_RESPONSE_ACCEPT) return 0;
    json_auto_t *result = apply(plan, "Игра Windows");
    return result && !strcmp(field(result, "result"), "played") ? 0 : 1;
}
