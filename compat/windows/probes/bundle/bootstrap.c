/* Offline NekoOS QA. This installer can only start the fixture MSI supplied
 * at the fixed Z:\media path in the private namespace. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

#if FIXTURE_VERSION == 1
#define VERSION L"1.0"
#elif FIXTURE_VERSION == 2
#define VERSION L"1.1"
#else
#error Expected test release
#endif

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show)
{
    (void)instance;
    (void)previous;
    (void)show;
    const wchar_t *package = L"Z:\\media\\Program.msi";
    if (*args || GetFileAttributesW(package) == INVALID_FILE_ATTRIBUTES ||
        GetFileAttributesW(L"Z:\\media\\NekoTest.id") == INVALID_FILE_ATTRIBUTES)
        return 2;
#ifndef DIRECT_MSI
    int answer = MessageBoxW(NULL, L"Установить NekoPad " VERSION L"?\n\n"
                             L"Мастер запустит Windows Installer для этой программы.",
                             L"NekoPad " VERSION L" Setup", MB_OKCANCEL | MB_ICONINFORMATION | MB_SETFOREGROUND);
    if (answer != IDOK)
        return answer == IDCANCEL ? ERROR_CANCELLED : 3;
#endif

    wchar_t cmd[] = L"msiexec.exe /i Z:\\media\\Program.msi /qn /norestart APP=Z:\\output";
    STARTUPINFOW start;
    PROCESS_INFORMATION process;
    ZeroMemory(&start, sizeof(start));
    start.cb = sizeof(start);
    if (!CreateProcessW(L"C:\\windows\\system32\\msiexec.exe", cmd, NULL, NULL, FALSE,
                        0, NULL, NULL, &start, &process))
        return 4;
    CloseHandle(process.hThread);
    DWORD code = 1;
    int ok = WaitForSingleObject(process.hProcess, 90000) == WAIT_OBJECT_0 &&
             GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    if (!ok || (code != ERROR_SUCCESS && code != ERROR_SUCCESS_REBOOT_REQUIRED))
        return ok ? (int)code : 5;
    if (GetFileAttributesW(L"Z:\\output\\NekoPad.exe") == INVALID_FILE_ATTRIBUTES)
        return 6;
    /* The second package exercises the real Win32 restart-request status.
     * It must never reboot the Linux guest. */
    return FIXTURE_VERSION == 2 ? ERROR_SUCCESS_REBOOT_REQUIRED : (int)code;
}
