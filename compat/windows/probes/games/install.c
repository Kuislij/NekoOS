/* Win32 QA installer. The launcher supplies an empty Install directory.
 * The copy worker uses only the adjacent, uncompressed test payload. */
#include "../fixture.h"

#define GAME L"Payload\\Game.exe"
#define PART L"Payload\\Часть  1.dat"
#define CAPTION L"Lantern 1.0 Setup"

static DWORD ready(void) {
    wchar_t season[32];
    WIN32_FILE_ATTRIBUTE_DATA data;
    if (!fixture() || !folder_ok(L"Install") || !folder_ok(L"Payload")) return ERROR_BAD_PATHNAME;
    if (!GetFileAttributesExW(GAME, GetFileExInfoStandard, &data) || !read_text(PART, season, 32))
        return ERROR_FILE_NOT_FOUND;
    if (wcscmp(season, L"Зима") && wcscmp(season, L"Весна")) return ERROR_INVALID_DATA;
    if (data.nFileSizeHigh || !data.nFileSizeLow || data.nFileSizeLow > 2 * 1024 * 1024 ||
        (data.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)))
        return ERROR_BAD_FORMAT;
    ULARGE_INTEGER available;
    if (!GetDiskFreeSpaceExW(L"Install\\", &available, NULL, NULL) ||
        available.QuadPart < (ULONGLONG)data.nFileSizeLow + 65536) return ERROR_DISK_FULL;
    return ERROR_SUCCESS;
}

static DWORD copy_game(void) {
    if (!CreateDirectoryW(L"Install\\Data", NULL) ||
        !CopyFileW(GAME, L"Install\\Game.exe", TRUE) ||
        !CopyFileW(PART, L"Install\\Data\\Карта  01.txt", TRUE) ||
        !write_text(L"Install\\.neko-test-root", L"NekoOS QA 1", CREATE_NEW) ||
        !write_text(L"Install\\Data\\Build.txt", L"Lantern 1.0 | worker", CREATE_NEW))
        return ERROR_WRITE_FAULT;
    return ERROR_SUCCESS;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE prev, PWSTR args, int show) {
    (void)instance; (void)prev; (void)show;
    DWORD result = ready();
    if (result) {
        if (!*args) MessageBoxW(NULL, result == ERROR_DISK_FULL ? L"Мало места для установки." :
            L"Проверьте папку Payload. Нужны Game.exe и файл «Часть  1.dat».", CAPTION, MB_ICONWARNING | MB_OK);
        return (int)result;
    }
    if (!wcscmp(args, L"--files")) return (int)copy_game();
    if (!wcscmp(args, L"--cancel")) return ERROR_CANCELLED;
    if (*args && wcscmp(args, L"--install")) return 64;
    if (!*args && MessageBoxW(NULL, L"Установить игру «Долина огней» в выбранную папку?\n\n"
            L"Мастер скопирует игру и карту из папки Payload. Подключение к сети не требуется.",
            CAPTION, MB_OKCANCEL | MB_ICONINFORMATION) != IDOK) return ERROR_CANCELLED;
    wchar_t exe[4096], cmd[] = L"Setup.exe --files";
    DWORD length = GetModuleFileNameW(NULL, exe, 4096);
    if (!length || length >= 4096) return ERROR_BAD_PATHNAME;
    STARTUPINFOW startup = {0};
    PROCESS_INFORMATION process = {0};
    startup.cb = sizeof(startup);
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, 0, NULL, NULL, &startup, &process))
        return ERROR_PROCESS_ABORTED;
    CloseHandle(process.hThread);
    if (WaitForSingleObject(process.hProcess, 20000) != WAIT_OBJECT_0 ||
        !GetExitCodeProcess(process.hProcess, &result)) {
        TerminateProcess(process.hProcess, ERROR_TIMEOUT);
        result = ERROR_TIMEOUT;
    }
    CloseHandle(process.hProcess);
    return (int)result;
}
