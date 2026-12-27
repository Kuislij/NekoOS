/* Test-only process hierarchy for cancellation, path mapping and environment checks. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

static int read_document(const wchar_t *path) {
    if (wcsncmp(path, L"Z:\\", 3)) return 51;
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) return 52;
    char data[4096];
    DWORD size, written;
    BOOL ok = ReadFile(file, data, sizeof(data), &size, NULL) && size < sizeof(data)
           && WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), data, size, &written, NULL) && size == written;
    CloseHandle(file);
    return ok ? 0 : 53;
}

static int child(BOOL check) {
    HANDLE handle = CreateFileW(L"child.lock", GENERIC_WRITE, 0, NULL, check ? OPEN_EXISTING : CREATE_NEW, 0, NULL);
    if (handle == INVALID_HANDLE_VALUE) return 61;
    if (!check) {
        DWORD written;
        if (!WriteFile(handle, "ready", 5, &written, NULL) || written != 5 || !FlushFileBuffers(handle)) return 62;
        Sleep(60000);
    }
    CloseHandle(handle);
    return 0;
}

static int parent(void) {
    wchar_t path[32768], cmd[] = L"Lifecycle.exe --child";
    DWORD count = GetModuleFileNameW(NULL, path, 32768);
    if (count == 0 || count == 32768) return 63;
    STARTUPINFOW start = {0};
    PROCESS_INFORMATION process = {0};
    start.cb = sizeof(start);
    if (!CreateProcessW(path, cmd, NULL, NULL, FALSE, 0, NULL, NULL, &start, &process)) return 64;
    CloseHandle(process.hThread);
    WaitForSingleObject(process.hProcess, INFINITE);
    CloseHandle(process.hProcess);
    return 65;
}

int wmain(int argc, wchar_t **argv) {
    if (argc < 2) return 50;
    if (GetEnvironmentVariableW(L"NEKO_TEST_PRIVATE", NULL, 0)
        || GetEnvironmentVariableW(L"SSH_AUTH_SOCK", NULL, 0)) return 54;
    if (argc == 3 && !wcscmp(argv[1], L"--read")) return read_document(argv[2]);
    if (!wcscmp(argv[1], L"--large")) ExitProcess(0x80000007u);
    if (!wcscmp(argv[1], L"--reserved")) return 125;
    if (!wcscmp(argv[1], L"--tree")) return parent();
    if (!wcscmp(argv[1], L"--child")) return child(FALSE);
    if (!wcscmp(argv[1], L"--check")) return child(TRUE);
    return 55;
}
