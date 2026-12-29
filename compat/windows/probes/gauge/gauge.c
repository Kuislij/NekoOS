/* Independent NekoOS QA application. Intentionally reuses the event name
 * and HKCU setting used by the document editor. No editor or relay code. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static const WCHAR prefix[] = L"Local\\NekoDesk.";
static const WCHAR base[] = L"Software\\NekoDesk-QA-";
enum { EVENT_PREFIX = ARRAYSIZE(prefix) - 1, KEY_PREFIX = ARRAYSIZE(base) - 1 };
static WCHAR ready[EVENT_PREFIX + 16 + 3];
static WCHAR settings[KEY_PREFIX + 16 + 1];

static void names(const WCHAR *token) {
    for (unsigned i = 0; i < EVENT_PREFIX; ++i) ready[i] = prefix[i];
    for (unsigned j = 0; j < KEY_PREFIX; ++j) settings[j] = base[j];
    for (unsigned k = 0; k < 16; k++) {
        WCHAR c = token[k];
        if (!((c >= L'0' && c <= L'9') || (c >= L'a' && c <= L'f'))) ExitProcess(61);
        ready[EVENT_PREFIX + k] = c;
        settings[KEY_PREFIX + k] = c;
    }
    settings[KEY_PREFIX + 16] = 0;
    ready[EVENT_PREFIX + 16] = L'.';
    ready[EVENT_PREFIX + 17] = L'R';
    ready[EVENT_PREFIX + 18] = 0;
}

void probe_main(void) {
    const WCHAR *p = GetCommandLineW(), *arg = NULL;
    while (*p) {
        if (*p++ == L' ') arg = p;
    }
    if (!arg || p - arg != 18 || arg[16] != L'-' ||
        (arg[17] != L'M' && arg[17] != L'N')) ExitProcess(60);
    names(arg);
    /* Detect a missing boundary without signalling a live editor. */
    HANDLE event = OpenEventW(SYNCHRONIZE, FALSE, ready);
    if (event) {
        if (!CloseHandle(event)) ExitProcess(62);
        ExitProcess(74);
    }
    if (GetLastError() != ERROR_FILE_NOT_FOUND) ExitProcess(63);
    event = CreateEventW(NULL, TRUE, FALSE, ready);
    if (!event || GetLastError() == ERROR_ALREADY_EXISTS ||
        WaitForSingleObject(event, 0) != WAIT_TIMEOUT) ExitProcess(64);
    BOOL initial = arg[17] == L'M';
    HKEY key = NULL;
    if (RegCreateKeyExW(HKEY_CURRENT_USER, settings, 0, NULL, 0, KEY_QUERY_VALUE | KEY_SET_VALUE,
                        NULL, &key, NULL)) ExitProcess(65);
    DWORD unit = 0, size = sizeof(unit), kind = 0;
    LSTATUS result = RegQueryValueExW(key, L"Scale", NULL, &kind, (BYTE *)&unit, &size);
    if (initial ? (result != ERROR_FILE_NOT_FOUND) :
            (result || kind != REG_DWORD || size != sizeof(unit) || unit != 175)) ExitProcess(66);
    unit = initial ? 175 : 200;
    if (RegSetValueExW(key, L"Scale", 0, REG_DWORD, (BYTE *)&unit, sizeof(unit))) ExitProcess(67);
    size = sizeof(unit);
    unit = kind = 0;
    if (RegQueryValueExW(key, L"Scale", NULL, &kind, (BYTE *)&unit, &size) ||
        size != sizeof(unit) || kind != REG_DWORD || unit != (initial ? 175u : 200u)) ExitProcess(68);
    if (RegCloseKey(key) || !SetEvent(event) || WaitForSingleObject(event, 0) != WAIT_OBJECT_0 ||
        !CloseHandle(event)) ExitProcess(69);
    ExitProcess(0);
}
