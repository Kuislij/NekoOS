/* Original, small Win32 programs for the NekoOS compatibility lab.
   The test uses public kernel32 APIs directly, without a C runtime. */
#pragma once
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static BOOL send_bytes(HANDLE to, const char *data, DWORD size) {
    while (size) {
        DWORD written = 0;
        if (!WriteFile(to, data, size, &written, NULL) || !written) return FALSE;
        data += written;
        size -= written;
    }
    return TRUE;
}

__declspec(noreturn) static void fail(DWORD code) {
    static const char text[] = "operation failed\n";
    send_bytes(GetStdHandle(STD_ERROR_HANDLE), text, sizeof(text) - 1);
    ExitProcess(0x41000000u | (code & 0x00ffffffu));
}
