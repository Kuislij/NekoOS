/* Original offline test programs. The graphical tests run in a disposable guest. */
#ifndef NEKO_LOCAL_FIXTURE_H
#define NEKO_LOCAL_FIXTURE_H
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <strsafe.h>

#ifdef _WIN64
#define ARCH L"x64"
#else
#define ARCH L"x86"
#endif

static int child(const wchar_t *path, wchar_t *line) {
    STARTUPINFOW start = {0};
    PROCESS_INFORMATION process = {0};
    start.cb = sizeof(start);
    if (!CreateProcessW(path, line, NULL, NULL, FALSE, 0, NULL, NULL, &start, &process))
        return (int)GetLastError();
    CloseHandle(process.hThread);
    DWORD code = ERROR_PROCESS_ABORTED;
    if (WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    return (int)code;
}
#endif
