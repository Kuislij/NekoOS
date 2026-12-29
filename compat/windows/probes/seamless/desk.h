/* Shared file operations for the two NekoOS QA windows. All state belongs to
 * the test working directory. We do not change global settings or registry. */
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <wchar.h>
#include <stdio.h>

static void failure(void) { ExitProcess(32); }

static void publish(const wchar_t *path, const char *value) {
    wchar_t tmp[MAX_PATH];
    if (swprintf_s(tmp, MAX_PATH, L"%ls.new", path) <= 0) failure();
    HANDLE handle = CreateFileW(tmp, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE) failure();
    DWORD size = (DWORD)strlen(value), written = 0;
    if (!WriteFile(handle, value, size, &written, NULL) || size != written || !CloseHandle(handle) ||
        !MoveFileExW(tmp, path, MOVEFILE_REPLACE_EXISTING)) failure();
}

static void record(const wchar_t *path, int value) {
    char text[48];
    if (sprintf_s(text, sizeof(text), "%d", value) <= 0) failure();
    publish(path, text);
}
