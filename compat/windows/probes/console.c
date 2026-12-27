#include "fixture.h"

int wmain(int argc, wchar_t **argv) {
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    if (argc < 2) return 64;
    if (wcscmp(argv[1], L"--args") == 0) {
        for (int i = 2; i < argc; ++i) {
            char prefix[20], data[32768];
            int len = utf8(argv[i], data, sizeof(data));
            if (len <= 0) return 65;
            int n = sprintf_s(prefix, sizeof(prefix), "%d:", len - 1);
            if (n < 0 || !bytes_out(out, prefix, (DWORD)n)
                    || !bytes_out(out, data, (DWORD)(len - 1)) || !bytes_out(out, "\n", 1)) return 66;
        }
        return 0;
    }
    if (wcscmp(argv[1], L"--echo") == 0) {
        unsigned char buf[4096];
        HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
        for (;;) {
            DWORD n = 0;
            if (!ReadFile(in, buf, (DWORD)sizeof(buf), &n, NULL)) {
                if (GetLastError() == ERROR_BROKEN_PIPE) break;
                return 67;
            }
            if (!n) break;
            if (!bytes_out(out, buf, n)) return 68;
        }
        return bytes_out(GetStdHandle(STD_ERROR_HANDLE), "neko-stderr\n", 12) ? 37 : 69;
    }
    if (wcscmp(argv[1], L"--wide-exit") == 0) return 0x1234;
    if (wcscmp(argv[1], L"--wait") == 0) { Sleep(15000); return 0; }
    if (!fixture()) return 70;
    if (wcscmp(argv[1], L"--write") == 0) {
        if (!CreateDirectoryW(L"Мои проекты", NULL) && !folder_ok(L"Мои проекты")) return 71;
        return write_text(DOCUMENT, ORIGINAL, CREATE_NEW) ? 0 : 72;
    }
    if (wcscmp(argv[1], L"--read") == 0 && folder_ok(L"Мои проекты")) {
        wchar_t text[1024];
        char data[4096];
        if (!read_text(DOCUMENT, text, 1024)) return 73;
        int n = utf8(text, data, sizeof(data));
        return n > 0 && bytes_out(out, data, (DWORD)(n - 1)) ? 0 : 74;
    }
    return 64;
}
