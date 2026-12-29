/* Convert ASCII lowercase to uppercase while preserving every other byte. */
#include "io.h"

static char buffer[256];

void probe_main(void) {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE output = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD total = 0;
    for (;;) {
        DWORD count = 0;
        if (!ReadFile(input, buffer, sizeof(buffer), &count, NULL)) {
            DWORD error = GetLastError();
            if (error == ERROR_BROKEN_PIPE) break;
            fail(error);
        }
        if (!count) break;
        for (DWORD i = 0; i < count; ++i)
            if (buffer[i] >= 'a' && buffer[i] <= 'z') buffer[i] -= 'a' - 'A';
        if (!send_bytes(output, buffer, count)) fail(GetLastError());
        total += count;
    }
    if (!total) fail(ERROR_HANDLE_EOF);
    ExitProcess(0x12000000u | (total & 0x00ffffffu));
}
