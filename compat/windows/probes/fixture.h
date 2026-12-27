/* NekoOS Win32 compatibility fixtures. Only operate in a fresh test directory. */
#pragma once
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#define DOCUMENT L"Мои проекты\\Тест 01.txt"
#define ORIGINAL L"NekoOS • Привет, мир!"
#define EDITED ORIGINAL L" — изменено в NekoPad"
#define FLAG "NekoOS QA 1"

static inline BOOL bytes_out(HANDLE stream, const void *buf, DWORD size) {
    DWORD written = 0;
    return WriteFile(stream, buf, size, &written, NULL) && written == size;
}

static inline int utf8(const wchar_t *text, char *out, int size) {
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, -1, out, size, NULL, NULL);
}

static inline BOOL read_text(const wchar_t *name, wchar_t *out, int capacity) {
    char buf[4096];
    DWORD size = 0;
    HANDLE file = CreateFileW(name, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                              FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (file == INVALID_HANDLE_VALUE) return FALSE;
    BOOL ok = ReadFile(file, buf, (DWORD)sizeof(buf), &size, NULL);
    CloseHandle(file);
    if (!ok || size >= sizeof(buf) || memchr(buf, 0, size)) return FALSE;
    buf[size] = '\0';
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, buf, -1, out, capacity) > 0;
}

static inline BOOL write_text(const wchar_t *name, const wchar_t *value, DWORD mode) {
    char buf[4096];
    int size = utf8(value, buf, sizeof(buf));
    if (size <= 0) return FALSE;
    HANDLE file = CreateFileW(name, GENERIC_WRITE, 0, NULL, mode, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (file == INVALID_HANDLE_VALUE) return FALSE;
    BOOL ok = bytes_out(file, buf, (DWORD)(size - 1)) && FlushFileBuffers(file);
    return CloseHandle(file) && ok;
}

static inline BOOL folder_ok(const wchar_t *path) {
    DWORD attributes = GetFileAttributesW(path);
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY)
        && !(attributes & FILE_ATTRIBUTE_REPARSE_POINT);
}

static inline BOOL fixture(void) {
    wchar_t flag[64];
    return read_text(L".neko-test-root", flag, 64) && wcscmp(flag, L"NekoOS QA 1") == 0;
}
