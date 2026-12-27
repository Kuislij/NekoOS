/* Win32 half of neko run. Read one UTF-16 request without a shell.
 * The selected process inherits only the standard streams we received.
 * No host-side protocol is written to the application's stdout/stderr. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

enum { COMPLETED = 0, LAUNCH_ERROR = 1, INTERNAL_ERROR = 2 };
static wchar_t request[65536];

static int answer(const wchar_t *path, DWORD kind, DWORD value) {
    DWORD data[3] = {0x31524b4e, kind, value}; /* NKR1, little endian */
    HANDLE out = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (out == INVALID_HANDLE_VALUE) return 125;
    DWORD size = 0;
    BOOL ok = WriteFile(out, data, sizeof(data), &size, NULL) && size == sizeof(data);
    return CloseHandle(out) && ok ? 0 : 125;
}

static BOOL input(const wchar_t *path, wchar_t **command) {
    HANDLE in = CreateFileW(path, GENERIC_READ, 0, NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (in == INVALID_HANDLE_VALUE) return FALSE;
    DWORD size = GetFileSize(in, NULL), n = 0;
    BOOL ok = size >= 8 && size < sizeof(request) && !(size % sizeof(wchar_t))
        && ReadFile(in, request, size, &n, NULL) && n == size;
    CloseHandle(in);
    if (!ok) return FALSE;
    size_t units = n / sizeof(wchar_t);
    wchar_t *separator = wmemchr(request, L'\0', units);
    if (!separator || separator == request || separator + 2 >= request + units) return FALSE;
    *command = separator + 1;
    return **command && units - (size_t)(*command - request) <= 32767 &&
        wmemchr(*command, L'\0', units - (size_t)(*command - request)) == request + units - 1;
}

int wmain(int argc, wchar_t **argv) {
    if (argc != 3) return 125;
    wchar_t *command;
    if (!input(argv[1], &command)) return answer(argv[2], INTERNAL_ERROR, ERROR_INVALID_DATA);

    /* Bind the helper itself before creating the child. Descendants inherit
     * the job even if their parent exits immediately. The handle is private. */
    HANDLE job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job || !SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))
            || !AssignProcessToJobObject(job, GetCurrentProcess()))
        return answer(argv[2], INTERNAL_ERROR, GetLastError());

    STARTUPINFOW start = {0};
    PROCESS_INFORMATION process = {0};
    start.cb = sizeof(start);
    start.dwFlags = STARTF_USESTDHANDLES;
    start.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    start.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    start.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (!CreateProcessW(request, command, NULL, NULL, TRUE, 0, NULL, NULL, &start, &process))
        return answer(argv[2], LAUNCH_ERROR, GetLastError());
    CloseHandle(process.hThread);
    DWORD code;
    BOOL exited = WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0
        && GetExitCodeProcess(process.hProcess, &code);
    DWORD error = exited ? 0 : GetLastError();
    CloseHandle(process.hProcess);
    /* Leave the job handle open until process exit, after the record is closed. */
    return answer(argv[2], exited ? COMPLETED : INTERNAL_ERROR, exited ? code : error);
}
