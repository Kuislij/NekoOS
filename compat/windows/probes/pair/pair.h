/* NekoOS QA. A private, random scope is required even in the Windows reference. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static WCHAR scope[17];
static WCHAR object[64];
static WCHAR folder[128];
static WCHAR role;

__declspec(noreturn) static void stop(DWORD n) { ExitProcess(n); }
#define CHECK(condition, code) do { if (!(condition)) stop(code); } while (0)

static void parse_role(void) {
    const WCHAR *arg = GetCommandLineW(), *last = arg;
    for (; *arg; ++arg) if (*arg == L' ') last = arg + 1;
    CHECK(last != arg && arg - last == 18 && last[16] == L'-', 91);
    for (unsigned i = 0; i < 16; ++i) {
        WCHAR c = last[i];
        CHECK((c >= L'a' && c <= L'f') || (c >= L'0' && c <= L'9'), 92);
        scope[i] = c;
    }
    role = last[17];
}

static WCHAR *append(WCHAR *dest, const WCHAR *p) {
    while (*p) *dest++ = *p++;
    *dest = 0;
    return dest;
}

static WCHAR *event_name(WCHAR slot) {
    WCHAR *p = append(append(object, L"Local\\NekoDesk."), scope);
    p[0] = L'.'; p[1] = slot; p[2] = 0;
    return object;
}

static void check_directory(const WCHAR *leaf) {
    DWORD n = GetCurrentDirectoryW(128, folder);
    CHECK(n && n < 128, 93);
    while (n && folder[n-1] != L'\\') --n;
    for (; *leaf; ++n, ++leaf) CHECK(folder[n] == *leaf, 94);
    CHECK(!folder[n], 95);
}

static void send_data(HANDLE to, const void *buf, DWORD bytes) {
    DWORD done = 0;
    CHECK(WriteFile(to, buf, bytes, &done, NULL) && done == bytes, 96);
}
