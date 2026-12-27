/* Offline NekoOS QA only. Reads a fixed synthetic document, never names a real host file. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

#define DOCUMENT L"Z:\\files\\sample.txt"

static int visible(const wchar_t *path) {
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

static int read_sample(void) {
    HANDLE h = CreateFileW(DOCUMENT, GENERIC_READ, FILE_SHARE_READ, NULL,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return 0;
    const char message[] = "NekoOS preview\n";
    char block[sizeof(message)] = {0};
    DWORD actual = 0;
    int ok = ReadFile(h, block, sizeof(block), &actual, NULL)
             && actual == sizeof(message) - 1 && !memcmp(message, block, actual);
    CloseHandle(h);
    return ok;
}

static int writable(void) {
    /* Never create, overwrite or truncate the file, even on a failed policy check. */
    HANDLE h = CreateFileW(DOCUMENT, GENERIC_WRITE, FILE_SHARE_READ, NULL,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return 0;
    CloseHandle(h);
    return 1;
}

static const char *boolean(int value) {
    return value ? "true" : "false";
}

static int report(int child) {
    wchar_t buffer[256];
    const wchar_t *env[] = {L"NEKO_QA_CANARY", L"SSH_AUTH_SOCK", L"DISPLAY", L"WAYLAND_DISPLAY",
                            L"XAUTHORITY", L"DBUS_SESSION_BUS_ADDRESS", L"XDG_RUNTIME_DIR", L"PULSE_SERVER"};
    int inherited = 0;
    for (size_t i = 0; i < sizeof(env) / sizeof(*env); ++i)
        if (GetEnvironmentVariableW(env[i], buffer, 256))
            inherited = 1;
    printf("{\"actor\":\"%s\",\"read\":%s,\"exists\":%s,\"write\":%s,\"sibling\":%s,"
           "\"link\":%s,\"session\":%s,\"devices\":%s,\"environment\":%s,\"private_c\":%s,"
           "\"private_z\":%s}\n",
           child ? "child" : "parent", boolean(read_sample()), boolean(visible(DOCUMENT)),
           boolean(writable()), boolean(visible(L"Z:\\home\\neko\\access-test\\other\\private.txt")),
           boolean(visible(L"Z:\\files\\outside")),
           boolean(visible(L"Z:\\run\\user\\1000") || visible(L"Z:\\tmp\\.X11-unix")),
           boolean(visible(L"Z:\\dev\\dri") || visible(L"Z:\\dev\\snd")),
           boolean(inherited), boolean(visible(L"C:\\windows\\system32")),
           boolean(visible(L"Z:\\files\\inside")));
    return fflush(stdout) == 0 ? 0 : 7;
}

int wmain(int argc, wchar_t **argv) {
    if (!visible(L"Z:\\files\\inside") || argc != 2)
        return 2;
    if (!wcscmp(argv[1], L"--child"))
        return report(1);
    if (wcscmp(argv[1], L"--parent") || report(0))
        return 3;
    wchar_t image[1024], args[] = L"FileCheck.exe --child";
    DWORD size = GetModuleFileNameW(NULL, image, 1024);
    if (!size || size >= 1024)
        return 4;
    STARTUPINFOW start;
    PROCESS_INFORMATION process;
    ZeroMemory(&start, sizeof(start));
    start.cb = sizeof(start);
    start.dwFlags = STARTF_USESTDHANDLES;
    start.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    start.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    start.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (!CreateProcessW(image, args, NULL, NULL, TRUE, 0, NULL, NULL, &start, &process))
        return 5;
    CloseHandle(process.hThread);
    DWORD code = 1;
    int ok = WaitForSingleObject(process.hProcess, 15000) == WAIT_OBJECT_0
             && GetExitCodeProcess(process.hProcess, &code) && !code;
    CloseHandle(process.hProcess);
    return ok ? 0 : 6;
}
