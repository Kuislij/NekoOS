/* QA only. Compile the exact GTK view with a test main loop and a counted
 * read-only CLI in a disposable guest. No user-configurable hook in NekoOS. */
#include <gtk/gtk.h>
#include <jansson.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void watch_frames(void);
static GSubprocess *spawn_observed(const gchar *const *, GSubprocessFlags, GError **);
static void async_observed(GSubprocess *, const gchar *, GCancellable *, GAsyncReadyCallback, gpointer);
static gint64 started;
#define main catalog_main
#define gtk_main watch_frames
#define g_subprocess_newv spawn_observed
#define g_subprocess_communicate_utf8_async async_observed
#include "catalog.c"
#undef main
#undef gtk_main
#undef g_subprocess_newv
#undef g_subprocess_communicate_utf8_async

#define TEXT "org.xfce.mousepad"
#define FILES "org.xfce.Thunar"
#define BROWSER "org.mozilla.firefox"
#define PHOTOS "org.xfce.ristretto"
#define SWITCHES 12
enum TestStep { START, SHORT_RU, SHORT_EN, TYPING, CLEAR, SWITCH, DELAY, LAST, REPLAY, DONE };
static enum TestStep step = START;
static guint requests, last_requests, action;
static guint stale_frames;
static gint64 first, final;
static const gchar *target;
static GObject *delayed;
static GAsyncResult *response;
static GAsyncReadyCallback complete;
static gpointer saved_token;
static gboolean passed;
static gchar *final_card;

static void check(gboolean ok, const char *why)
{
    if (!ok) {
        g_printerr("NEKO_CATALOG_PROBE_FAILED step=%d %s\n", step, why);
        exit(1);
    }
}

static GSubprocess *spawn_observed(const gchar *const *argv, GSubprocessFlags flags, GError **err)
{
    check(g_str_equal(argv[0], CLI) && (!g_strcmp0(argv[1], "overview") ||
          !g_strcmp0(argv[1], "plan")), "unexpected operation");
    g_autofree char *stage = g_strdup_printf("%d", step);
    const char *args[30] = {"/usr/bin/python3", "-IB", "./catalog-qa.py", "cli", stage};
    guint n = 5;
    for (guint i = 1; argv[i]; i++) {
        check(n + 1 < G_N_ELEMENTS(args), "too many arguments");
        args[n++] = argv[i];
    }
    requests++;
    return g_subprocess_newv(args, flags, err);
}

static void choose(const char *id)
{
    GtkListBox *list = GTK_LIST_BOX(ui.list);
    GtkListBoxRow *row;
    for (gint i = 0; (row = gtk_list_box_get_row_at_index(list, i)); i++) {
        if (!g_strcmp0(id, g_object_get_data(G_OBJECT(row), "id"))) {
            check(gtk_widget_get_child_visible(GTK_WIDGET(row)), "filtered target");
            gtk_list_box_select_row(list, row);
            return;
        }
    }
    check(FALSE, "missing row");
}

static void hold_response(GObject *source, GAsyncResult *result, gpointer token)
{
    check(step == DELAY && delayed == NULL, "unexpected delayed response");
    delayed = g_object_ref(source);
    response = g_object_ref(result);
    saved_token = token;
    step = LAST;
    target = TEXT;
    final = g_get_monotonic_time();
    choose(target);
}

static void async_observed(GSubprocess *child, const gchar *input, GCancellable *cancel,
                           GAsyncReadyCallback callback, gpointer token)
{
    if (step == DELAY && !g_strcmp0(ui.identity, PHOTOS)) {
        complete = callback;
        callback = hold_response;
    }
    g_subprocess_communicate_utf8_async(child, input, cancel, callback, token);
}

static gboolean typing(gpointer unused)
{
    (void)unused;
    static const char *const keys[] = {"п", "пр", "про", "пров", "прово", "провод", "проводник"};
    final = g_get_monotonic_time();
    if (!action) first = final;
    gtk_entry_set_text(GTK_ENTRY(ui.search), keys[action++]);
    if (action < G_N_ELEMENTS(keys)) return G_SOURCE_CONTINUE;
    target = FILES;
    return G_SOURCE_REMOVE;
}

static gboolean burst(gpointer unused)
{
    (void)unused;
    static const char *const ids[] = {TEXT, BROWSER, PHOTOS, FILES};
    const char *id = ids[action % G_N_ELEMENTS(ids)];
    final = g_get_monotonic_time();
    if (!action) first = final;
    choose(id);
    if (++action < SWITCHES) return G_SOURCE_CONTINUE;
    target = id;
    return G_SOURCE_REMOVE;
}

static gboolean next_step(gpointer unused)
{
    (void)unused;
    target = NULL;
    first = final = g_get_monotonic_time();
    action = 0;
    switch (step) {
    case SHORT_RU:
        target = PHOTOS;
        gtk_entry_set_text(GTK_ENTRY(ui.search), "фото");
        break;
    case SHORT_EN:
        target = TEXT;
        gtk_entry_set_text(GTK_ENTRY(ui.search), "mousepad");
        break;
    case TYPING:
        g_timeout_add(32, typing, NULL);
        break;
    case CLEAR:
        gtk_entry_set_text(GTK_ENTRY(ui.search), "");
        step = SWITCH;
        g_timeout_add(280, next_step, NULL);
        break;
    case SWITCH:
        g_timeout_add(40, burst, NULL);
        break;
    case DELAY:
        choose(PHOTOS);
        break;
    case REPLAY:
        check(delayed && response && complete, "old response was never received");
        target = TEXT;
        complete(delayed, response, saved_token);
        g_clear_object(&delayed);
        g_clear_object(&response);
        gtk_widget_queue_draw(ui.window);
        break;
    case DONE:
        g_print("NEKO_CATALOG_STALE_FRAMES %u\n", stale_frames);
        passed = TRUE;
        gtk_main_quit();
        break;
    default:
        check(FALSE, "bad step");
    }
    return G_SOURCE_REMOVE;
}

static void after_paint(GdkFrameClock *clock, gpointer unused)
{
    (void)clock;
    (void)unused;
    if (!target || (!ui.record && step != REPLAY)) return;
    if (*target && g_strcmp0(ui.identity, target)) {
        check(step != REPLAY, "old selection restored");
        if ((step == SHORT_RU || step == SHORT_EN) && ui.record &&
            (gtk_widget_is_sensitive(ui.action) || gtk_widget_get_visible(ui.open) ||
             gtk_widget_get_visible(ui.install)))
            stale_frames++;
        return;
    }
    const gint64 shown = g_get_monotonic_time();
    check(ui.record && !g_strcmp0(field(ui.record, "id"), ui.identity), "wrong record");
    check(gtk_widget_get_mapped(ui.title) && gtk_widget_get_mapped(ui.version) &&
          gtk_widget_get_mapped(ui.status) && *field(ui.record, "heading") &&
          !g_strcmp0(field(ui.record, "heading"), gtk_label_get_text(GTK_LABEL(ui.status))) &&
          !g_strcmp0(field(ui.record, "name"), gtk_label_get_text(GTK_LABEL(ui.title))),
          "visible title or state does not match the record");
    json_t *item = json_object_get(ui.record, "selected");
    check(json_is_object(item) && g_str_equal(field(item, "provider"), "arch") &&
          strlen(field(item, "package_version")) > 0 &&
          strstr(gtk_label_get_text(GTK_LABEL(ui.version)), field(item, "package_version")),
          "visible version, provider or selected package");
    char *card = json_dumps(ui.record, JSON_SORT_KEYS | JSON_COMPACT);
    if (step == LAST) final_card = g_strdup(card);
    if (step == REPLAY) {
        check(final_card && !strcmp(final_card, card), "late response replaced the new card");
        check(json_is_true(json_object_get(ui.record, "can_open")), "packaged Mousepad launcher unavailable");
        check(gtk_widget_get_visible(ui.open) && !gtk_widget_get_visible(ui.install),
              "wrong actions after replay");
    }
    free(card);
    g_print("NEKO_CATALOG_PAINT %d %s %s %" G_GINT64_FORMAT " %" G_GINT64_FORMAT " %u\n",
            step, ui.identity, field(item, "package_version"), shown - first, shown - final,
            requests - last_requests);
    last_requests = requests;
    step++;
    target = NULL;
    g_timeout_add(step == DELAY ? 850 : 130, next_step, NULL);
}

static gboolean timeout(gpointer unused)
{
    (void)unused;
    check(FALSE, "timeout");
    return G_SOURCE_REMOVE;
}

static void watch_frames(void)
{
    target = "";
    first = final = started;
    GdkFrameClock *clock = gtk_widget_get_frame_clock(ui.window);
    check(clock != NULL, "no frame clock");
    g_signal_connect_after(clock, "after-paint", G_CALLBACK(after_paint), NULL);
    g_timeout_add_seconds(120, timeout, NULL);
    gtk_main();
}

int main(int argc, char **argv)
{
    started = g_get_monotonic_time();
    int status = catalog_main(argc, argv);
    g_free(final_card);
    check(status == 0 && passed && step == DONE, "early exit");
    return status;
}
