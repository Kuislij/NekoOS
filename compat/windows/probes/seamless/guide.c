/* A short interactive wizard which waits for a different Windows program. */
#include "desk.h"

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)instance; (void)previous; (void)args; (void)show;
    if (MessageBoxW(NULL, L"Открыть калькулятор Tally в отдельном окне?", L"Tally Setup",
                    MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2) != IDYES) {
        publish(L"wizard.txt", "cancelled");
        return 0;
    }
    wchar_t path[MAX_PATH], cmd[] = L"Tally.exe";
    DWORD size = GetModuleFileNameW(NULL, path, MAX_PATH);
    if (!size || size >= MAX_PATH || !wcsrchr(path, L'\\')) return 12;
    wchar_t *tail = wcsrchr(path, L'\\') + 1;
    if (wcscpy_s(tail, MAX_PATH - (size_t)(tail - path), cmd)) return 13;
    STARTUPINFOW startup = { 0 };
    PROCESS_INFORMATION process = { 0 };
    startup.cb = sizeof(startup);
    if (!CreateProcessW(path, cmd, NULL, NULL, FALSE, 0, NULL, NULL, &startup, &process)) return 14;
    CloseHandle(process.hThread);
    record(L"wizard.txt", (int)process.dwProcessId);
    DWORD code = 15;
    if (WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    return (int)code;
}
