/* The delay-loaded dependency is first requested after a document opens.
 * Test only, private directory in the isolated QA profile. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <delayimp.h>
#include <stdio.h>
#include <wchar.h>

#pragma comment(linker,"/manifestdependency:\"type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='*' publicKeyToken='6595b64144ccf1df' language='*'\"")

__declspec(dllimport) unsigned __cdecl CountWords(const unsigned char *, unsigned, unsigned *);

int wmain(int argc, wchar_t **argv) {
    if (argc == 1) {
        puts("READY");
        return 0;
    }
    if (argc != 2 || wcscmp(argv[1], L"--open")) return ERROR_BAD_ARGUMENTS;
    HANDLE file = CreateFileW(L"note.txt", GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                              FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return (int)GetLastError();
    unsigned char data[4096];
    DWORD size = 0;
    BOOL ok = ReadFile(file, data, sizeof(data), &size, NULL);
    CloseHandle(file);
    if (!ok || size == sizeof(data)) return ERROR_INVALID_DATA;
    puts("OPENED");
    fflush(stdout);
    unsigned version = 0;
    unsigned words;
    __try {
        words = CountWords(data, size, &version);
    } __except (GetExceptionCode() == VcppException(ERROR_SEVERITY_ERROR, ERROR_MOD_NOT_FOUND)
                      ? EXCEPTION_EXECUTE_HANDLER : EXCEPTION_CONTINUE_SEARCH) {
        puts("MISSING");
        return ERROR_MOD_NOT_FOUND;
    }
    printf("WORDS %u COMPONENT %u BITS %u\n", words, version, (unsigned)sizeof(void *) * 8);
    return 0;
}
