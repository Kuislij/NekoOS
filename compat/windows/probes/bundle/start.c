/* Launch the original editor with one required library and a Unicode path.
 * Both binaries are in the read-only, verified application directory. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

__declspec(dllimport) unsigned NekoSupportVersion(void);

int wmain(int argc, wchar_t **argv)
{
    if (NekoSupportVersion() != 17 || argc != 2)
        return 3;
    int checking = !wcscmp(argv[1], L"--check");
    if (!checking && wcscmp(argv[1], L"--open"))
        return 5;
    wchar_t verify[] = L"NekoPad.exe --verify";
    wchar_t open[] = L"NekoPad.exe";
    STARTUPINFOW start;
    PROCESS_INFORMATION process;
    ZeroMemory(&start, sizeof(start));
    start.cb = sizeof(start);
    if (!CreateProcessW(L"Z:\\program\\NekoPad.exe", checking ? verify : open, NULL, NULL, FALSE, 0,
                        NULL, NULL, &start, &process))
        return 6;
    CloseHandle(process.hThread);
    DWORD code = 1;
    int ok = WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0 &&
             GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    return ok ? (int)code : 7;
}
