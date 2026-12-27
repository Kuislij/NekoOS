/* Per-user QA installer. Only replace and remove byte-identical test binaries. */
#include "fixture.h"
#define PAD L"Installed\\NekoPad.exe"
#define GAME L"Installed\\Game.exe"
#define NEXT L"Installed\\NekoPad.new"
#define ONE L"kit\\NekoPad.exe"
#define TWO L"kit\\NekoPad2.exe"
#define PLAY L"kit\\Game.exe"

static HANDLE input(const wchar_t *path) {
    DWORD attrs = GetFileAttributesW(path);
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)))
        return INVALID_HANDLE_VALUE;
    return CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                       FILE_FLAG_OPEN_REPARSE_POINT, NULL);
}

static BOOL same(const wchar_t *a, const wchar_t *b) {
    HANDLE source = input(a), target = input(b);
    BOOL ok = FALSE;
    if (source != INVALID_HANDLE_VALUE && target != INVALID_HANDLE_VALUE) {
        char left[4096], right[4096];
        DWORD n, m;
        while (ReadFile(source, left, (DWORD)sizeof(left), &n, NULL)
                && ReadFile(target, right, (DWORD)sizeof(right), &m, NULL)
                && n == m && !memcmp(left, right, n)) {
            if (!n) { ok = TRUE; break; }
        }
    }
    if (source != INVALID_HANDLE_VALUE) CloseHandle(source);
    if (target != INVALID_HANDLE_VALUE) CloseHandle(target);
    return ok;
}

int wmain(int argc, wchar_t **argv) {
    if (argc != 2) return 64;
    if (!fixture() || !folder_ok(L"kit")) return 70;
    if (wcscmp(argv[1], L"--install") == 0) {
        if (!CreateDirectoryW(L"Installed", NULL)) return 101;
        if (!CopyFileW(ONE, PAD, TRUE) || !same(ONE, PAD)) return 102;
        if (!CopyFileW(PLAY, GAME, TRUE) || !same(PLAY, GAME)) return 103;
        return 0;
    }
    if (!folder_ok(L"Installed") || !same(PLAY, GAME)) return 104;
    if (wcscmp(argv[1], L"--update") == 0) {
        if (!same(ONE, PAD) || !CopyFileW(TWO, NEXT, TRUE) || !same(TWO, NEXT)) return 105;
        if (!MoveFileExW(NEXT, PAD, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) return 106;
        return same(TWO, PAD) ? 0 : 107;
    }
    if (wcscmp(argv[1], L"--remove") == 0) {
        if (!same(TWO, PAD) && !same(ONE, PAD)) return 108;
        if (!DeleteFileW(PAD) || !DeleteFileW(GAME)) return 109;
        if (!RemoveDirectoryW(L"Installed") && GetLastError() != ERROR_DIR_NOT_EMPTY) return 110;
        return 0;
    }
    return 64;
}
