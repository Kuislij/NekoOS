/* Append a line to a small marked QA document, close it and verify it anew. */
#include "io.h"

static wchar_t name[128] = L"Docs\\";
static char before[512], after[544];
static const char marker[] = "NekoOS\n", note[] = "saved by Win32\n";

static void argument(void) {
    const wchar_t *cmd = GetCommandLineW();
    BOOL quoted = *cmd == L'"';
    if (quoted) ++cmd;
    while (*cmd && *cmd != (quoted ? L'"' : L' ')) ++cmd;
    if (quoted && *cmd == L'"') ++cmd;
    while (*cmd == L' ') ++cmd;
    quoted = *cmd == L'"';
    if (quoted) ++cmd;
    for (DWORD k = 0; k < 5; ++k)
        if (*cmd++ != name[k]) fail(ERROR_INVALID_NAME);
    DWORD i = 5;
    for (; *cmd && *cmd != L'"'; ++cmd) {
        wchar_t c = *cmd;
        if (i >= 127 || (c == L'.' && cmd[1] == L'.') || !(c == L' ' || c == L'.' || c == L'-' ||
                (c >= L'0' && c <= L'9') || (c >= L'a' && c <= L'z') || (c >= L'A' && c <= L'Z') ||
                (c >= 0x0400 && c <= 0x04ff))) fail(ERROR_INVALID_NAME);
        name[i++] = c;
    }
    if (i == 5 || (quoted ? (*cmd != L'"' || cmd[1]) : *cmd)) fail(ERROR_INVALID_NAME);
    /* This single-use static buffer always retains a trailing zero. */
}

static HANDLE open_document(DWORD rights) {
    HANDLE h = CreateFileW(name, rights, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                           FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (h == INVALID_HANDLE_VALUE) fail(GetLastError());
    return h;
}

void probe_main(void) {
    argument();
    HANDLE file = open_document(GENERIC_READ | GENERIC_WRITE);
    DWORD size = 0;
    if (!ReadFile(file, before, sizeof(before), &size, NULL)) fail(GetLastError());
    if (size >= sizeof(before) || size < sizeof(marker) - 1) fail(ERROR_INVALID_DATA);
    for (DWORD i = 0; i < sizeof(marker) - 1; ++i)
        if (before[i] != marker[i]) fail(ERROR_INVALID_DATA);
    if (!send_bytes(file, note, sizeof(note) - 1) || !FlushFileBuffers(file) || !CloseHandle(file))
        fail(GetLastError());
    file = open_document(GENERIC_READ);
    DWORD actual = 0;
    if (!ReadFile(file, after, sizeof(after), &actual, NULL) || !CloseHandle(file)) fail(GetLastError());
    if (actual != size + sizeof(note) - 1) fail(ERROR_INVALID_DATA);
    for (DWORD i = 0; i < actual; ++i)
        if (after[i] != (i < size ? before[i] : note[i-size])) fail(ERROR_INVALID_DATA);
    if (!send_bytes(GetStdHandle(STD_OUTPUT_HANDLE), "verified\n", 9)) fail(GetLastError());
    ExitProcess(0x23000000u | actual);
}
