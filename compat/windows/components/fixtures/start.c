/* The x86 bootstrap and x64 editor are distinct PE files. No command
 * interpreter and no input arguments. The test only runs on offline copies. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <strsafe.h>

int wmain(void) {
    wchar_t file[MAX_PATH], line[MAX_PATH + 16];
    DWORD n = GetModuleFileNameW(NULL, file, ARRAYSIZE(file));
    if (!n || n >= ARRAYSIZE(file)) return ERROR_INVALID_NAME;
    wchar_t *part = wcsrchr(file, L'\\');
    if (!part || FAILED(StringCchCopyW(part + 1, ARRAYSIZE(file) - (size_t)(part + 1 - file), L"Editor.exe")) ||
        FAILED(StringCchPrintfW(line, ARRAYSIZE(line), L"\"%s\" --open", file))) return ERROR_INVALID_NAME;
    STARTUPINFOW start = {0};
    PROCESS_INFORMATION process = {0};
    start.cb = sizeof(start);
    printf("START %u\n", (unsigned)sizeof(void *) * 8);
    fflush(stdout);
    if (!CreateProcessW(file, line, NULL, NULL, TRUE, 0, NULL, NULL, &start, &process))
        return (int)GetLastError();
    CloseHandle(process.hThread);
    DWORD code = ERROR_PROCESS_ABORTED;
    if (WaitForSingleObject(process.hProcess, 20000) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    return (int)code;
}
