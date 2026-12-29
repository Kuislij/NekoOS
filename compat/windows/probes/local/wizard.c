/* Per-user installation wizard for the offline QA copy. A private target
 * directory must already exist. Never run this fixture on the host. */
#include "common.h"

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)instance;
    (void)previous;
    (void)show;
    wchar_t cwd[64];
    DWORD length = GetCurrentDirectoryW(ARRAYSIZE(cwd), cwd);
    if (*args || !length || length >= ARRAYSIZE(cwd) || lstrcmpiW(cwd, L"Z:\\work") ||
        GetFileAttributesW(L"Install") == INVALID_FILE_ATTRIBUTES) return ERROR_INVALID_PARAMETER;
    int reply = MessageBoxW(NULL, L"Установить блокнот и файл с названием записной книжки?\n\n"
                             L"Программа будет доступна в личной папке и меню приложений.",
                             L"Leaf Setup " ARCH, MB_OKCANCEL | MB_ICONINFORMATION | MB_DEFBUTTON2);
    if (reply != IDOK) return ERROR_CANCELLED;
    if (GetFileAttributesW(L"Notebook.msi") == INVALID_FILE_ATTRIBUTES) return ERROR_FILE_NOT_FOUND;
    wchar_t program[MAX_PATH], line[768];
    UINT n = GetSystemDirectoryW(program, ARRAYSIZE(program));
    if (!n || n >= ARRAYSIZE(program) ||
        FAILED(StringCchCatW(program, ARRAYSIZE(program), L"\\msiexec.exe")) ||
        FAILED(StringCchPrintfW(line, ARRAYSIZE(line),
                               L"\"%s\" /i \"Z:\\work\\Notebook.msi\" /qn /norestart "
                               L"INSTALLDIR=Z:\\work\\Install TARGETDIR=Z:\\work\\Install", program)))
        return ERROR_INVALID_NAME;
    int rc = child(program, line);
    if (rc) return rc;
    if (GetFileAttributesW(L"Install\\Leaf.exe") == INVALID_FILE_ATTRIBUTES ||
        GetFileAttributesW(L"Install\\book.txt") == INVALID_FILE_ATTRIBUTES) return ERROR_INSTALL_FAILURE;
    return 0;
}
