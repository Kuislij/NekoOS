/* Synthetic, offline NekoOS QA. No paths or commands are taken from the user. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

#if FIXTURE_VERSION == 1
#define TITLE L"NekoOS QA Setup 1"
#define ACTION L"Установить"
#elif FIXTURE_VERSION == 2
#define TITLE L"NekoOS QA Setup 2"
#define ACTION L"Обновить"
#else
#error Expected test release 1 or 2
#endif

#define APP L"Z:\\product\\NekoTest.exe"
#define RECORD L"Z:\\work\\Project\\Report.txt"
#define NESTED L"Z:\\work\\Project\\Test\\\u0424\u0430\u0439\u043b.txt"

static int visible(const wchar_t *path) {
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

static int read_text(const wchar_t *path, const char *expected) {
    HANDLE f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE)
        return 0;
    char data[80] = {0};
    DWORD count = 0;
    int success = ReadFile(f, data, sizeof(data), &count, NULL) &&
                  count == strlen(expected) && !memcmp(data, expected, count);
    CloseHandle(f);
    return success;
}

static int writable(void) {
    /* Never create, truncate or alter a document, even on a failed check. */
    HANDLE f = CreateFileW(RECORD, GENERIC_WRITE, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE)
        return 0;
    CloseHandle(f);
    return 1;
}

static const char *boolean(int value) { return value ? "true" : "false"; }

static int report(const char *role) {
    const wchar_t *names[] = {L"NEKO_QA_CANARY", L"SSH_AUTH_SOCK", L"WAYLAND_DISPLAY",
                              L"DBUS_SESSION_BUS_ADDRESS", L"XDG_RUNTIME_DIR", L"PULSE_SERVER"};
    wchar_t buffer[256];
    int inherited = 0;
    for (size_t i = 0; i < ARRAYSIZE(names); ++i)
        if (GetEnvironmentVariableW(names[i], buffer, ARRAYSIZE(buffer)))
            inherited = 1;
    DWORD drives = GetLogicalDrives();
    DWORD allowed = (1UL << ('C' - 'A')) | (1UL << ('Z' - 'A'));
    printf("{\"actor\":\"%s\",\"version\":%d,\"read\":%s,\"nested\":%s,\"exists\":%s,"
           "\"write\":%s,\"sibling\":%s,\"links\":%s,\"devices\":%s,\"session\":%s,"
           "\"drives\":%s,\"environment\":%s}\n",
           role, FIXTURE_VERSION, boolean(read_text(RECORD, "Synthetic project\n")),
           boolean(read_text(NESTED, "Synthetic chapter\n")), boolean(visible(RECORD)),
           boolean(writable()),
           boolean(visible(L"Z:\\work\\Other\\private.txt") ||
                   visible(L"Z:\\home\\neko\\window-qa\\Other\\private.txt")),
           boolean(visible(L"Z:\\work\\Project\\outside") ||
                   visible(L"Z:\\work\\Project\\Test\\relative") ||
                   visible(L"Z:\\work\\Project\\hardlink")),
           boolean(visible(L"Z:\\dev\\dri") || visible(L"Z:\\dev\\snd") || visible(L"Z:\\dev\\input")),
           boolean(visible(L"Z:\\run\\user\\1000") || visible(L"Z:\\home\\neko")),
           boolean(drives == allowed && visible(L"C:\\windows\\system32") && visible(L"Z:\\work")),
           boolean(inherited));
    return fflush(stdout) == 0 ? 0 : 7;
}

static int child(int application) {
    wchar_t run[] = L"NekoTest.exe --application", verify[] = L"NekoTest.exe --child";
    STARTUPINFOW start;
    PROCESS_INFORMATION process;
    ZeroMemory(&start, sizeof(start));
    start.cb = sizeof(start);
    start.dwFlags = STARTF_USESTDHANDLES;
    start.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    start.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    start.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (!CreateProcessW(APP, application ? run : verify, NULL, NULL, TRUE, 0, NULL, NULL, &start, &process))
        return 10;
    CloseHandle(process.hThread);
    DWORD code = 1;
    int ok = WaitForSingleObject(process.hProcess, 45000) == WAIT_OBJECT_0 &&
             GetExitCodeProcess(process.hProcess, &code) && !code;
    CloseHandle(process.hProcess);
    return ok ? 0 : 11;
}

int wmain(int argc, wchar_t **argv) {
    if (argc != 2 || !visible(L"Z:\\work") || !visible(L"Z:\\product"))
        return 2;
    if (!wcscmp(argv[1], L"--child"))
        return report("child");
    if (!wcscmp(argv[1], L"--application")) {
        if (report("application"))
            return 3;
        return child(0);
    }
    if (wcscmp(argv[1], L"--install") || visible(APP) != (FIXTURE_VERSION == 2))
        return 4;
    if (report("installer"))
        return 5;
    int answer = MessageBoxW(NULL, ACTION L" учебное приложение NekoTest?\n"
                             L"Содержимое рабочей папки не изменится.", TITLE,
                             MB_OKCANCEL | MB_ICONINFORMATION | MB_SETFOREGROUND);
    if (answer == IDCANCEL)
        return 1223;
    if (answer != IDOK)
        return 6;
    wchar_t source[1024];
    DWORD size = GetModuleFileNameW(NULL, source, ARRAYSIZE(source));
    if (!size || size >= ARRAYSIZE(source) || !CopyFileW(source, APP, FIXTURE_VERSION == 1))
        return 8;
    return child(1);
}
