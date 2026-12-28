/* Shared interface for the Xfce Windows file viewer. */
#pragma once
#include <gtk/gtk.h>
#include <jansson.h>
#include <string.h>
#include <unistd.h>

#define TOOL "/usr/local/bin/neko"
int neko_frame(const char *display, const char *auth, const char *role);
int neko_manager(void);
int neko_install(const char *path);
int neko_inspect(const char *path);
const char *field(json_t *data, const char *key);
gboolean yes(json_t *data, const char *key);
int message(const char *text);
GtkWidget *line(GtkWidget *box, const char *text, int width);
void detail(GtkWidget *box, const char *title, const char *value);
gboolean key(GtkWidget *window, GdkEventKey *event, gpointer unused);
