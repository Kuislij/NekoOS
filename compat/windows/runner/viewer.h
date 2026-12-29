/* Shared interface for the Xfce Windows file viewer. */
#pragma once
#include <gtk/gtk.h>
#include <jansson.h>
#include <string.h>
#include <unistd.h>

#ifdef NEKO_DESKTOP
#define TOOL "/usr/local/lib/nekoos/windows/neko"
#else
#define TOOL "/usr/local/bin/neko"
#endif
int neko_frame(const char *display, const char *auth, const char *role);
int neko_manager(void);
int neko_install(const char *path);
int neko_inspect(const char *path);
int neko_folder(const char *path, const char *id, gboolean local);
char *amount(json_t *data, const char *name);
GtkWidget *dialog_new(const char *title, GtkWidget **body);
void heading(GtkWidget *box, const char *icon, const char *title, const char *description);
int respond(GtkWidget *dialog, const char *cancel, const char *action, gboolean destructive);
json_t *run(const char *const *cmd, const char *progress, gboolean silent);
const char *field(json_t *data, const char *key);
gboolean yes(json_t *data, const char *key);
int message(const char *text);
GtkWidget *line(GtkWidget *box, const char *text, int width);
void detail(GtkWidget *box, const char *title, const char *value);
gboolean key(GtkWidget *window, GdkEventKey *event, gpointer unused);
