/* Original Win32 exercise. The sender passes a Unicode path, not its contents. */
#include "pair.h"

static WCHAR config[80], command[64], path[128];
static STARTUPINFOW start;
static PROCESS_INFORMATION proc;
static SECURITY_ATTRIBUTES inherit;
static char text[96];
static HKEY settings;

static void record(const char *step, DWORD result) {
    char *p = text;
    while (*step) *p++ = *step++;
    *p++ = ' ';
    DWORD factor = 1000000000;
    while (factor > 1 && result < factor) factor /= 10;
    for (; factor; factor /= 10) *p++ = (char)('0' + (result / factor) % 10);
    *p++ = '\n';
    send_data(GetStdHandle(STD_OUTPUT_HANDLE), text, (DWORD)(p - text));
}

static DWORD scale(HKEY key) {
    DWORD value = 0, size = sizeof(value), kind = 0;
    LSTATUS result = RegQueryValueExW(key, L"Scale", NULL, &kind, (BYTE *)&value, &size);
    if (result == ERROR_FILE_NOT_FOUND) return 0;
    CHECK(!result && kind == REG_DWORD && size == sizeof(value), 11);
    return value;
}

static void save_scale(DWORD value) {
    CHECK(!RegSetValueExW(settings, L"Scale", 0, REG_DWORD, (const BYTE *)&value, sizeof(value)), 12);
    HKEY check;
    CHECK(!RegOpenKeyExW(HKEY_CURRENT_USER, config, 0, KEY_QUERY_VALUE, &check), 13);
    CHECK(scale(check) == value, 14);
    DWORD zero = 0;
    LSTATUS denied = RegSetValueExW(check, L"Scale", 0, REG_DWORD, (const BYTE *)&zero, sizeof(zero));
    record("readonly", (DWORD)denied);
    CHECK(denied == ERROR_ACCESS_DENIED && !RegCloseKey(check) && scale(settings) == value, 15);
}

static DWORD run_child(DWORD initial) {
    HANDLE started = CreateEventW(NULL, TRUE, FALSE, event_name(L'H'));
    HANDLE finished = CreateEventW(NULL, TRUE, FALSE, event_name(L'F'));
    HANDLE write_end, read_end;
    inherit.nLength = sizeof(inherit);
    inherit.bInheritHandle = TRUE;
    CHECK(started && finished && CreatePipe(&start.hStdInput, &write_end, &inherit, 0), 21);
    CHECK(CreatePipe(&read_end, &start.hStdOutput, &inherit, 0), 22);
    CHECK(SetHandleInformation(write_end, HANDLE_FLAG_INHERIT, 0) &&
          SetHandleInformation(read_end, HANDLE_FLAG_INHERIT, 0), 23);
    CHECK(SetHandleInformation(GetStdHandle(STD_INPUT_HANDLE), HANDLE_FLAG_INHERIT, 0) &&
          SetHandleInformation(GetStdHandle(STD_OUTPUT_HANDLE), HANDLE_FLAG_INHERIT, 0) &&
          SetHandleInformation(GetStdHandle(STD_ERROR_HANDLE), HANDLE_FLAG_INHERIT, 0), 24);
    start.cb = sizeof(start);
    start.dwFlags = STARTF_USESTDHANDLES;
    start.hStdError = start.hStdOutput;
    append(append(append(command, L"Relay.exe "), scope), L"-H");
    CHECK(CreateProcessW(L"Relay.exe", command, NULL, NULL, TRUE, 0, NULL, L"Pages", &start, &proc), 25);
    CHECK(CloseHandle(proc.hThread) && CloseHandle(start.hStdInput) && CloseHandle(start.hStdOutput), 26);
    CHECK(WaitForSingleObject(started, 15000) == WAIT_OBJECT_0, 27);
    DWORD result = WaitForSingleObject(proc.hProcess, 0);
    record("pending", result);
    CHECK(result == WAIT_TIMEOUT, 28);
    if (role == L'P') stop(73); /* Abrupt exit with open handles, before sending a word. */
    send_data(write_end, &initial, sizeof(initial));
    CHECK(CloseHandle(write_end), 29);
    CHECK(WaitForSingleObject(proc.hProcess, 15000) == WAIT_OBJECT_0, 30);
    DWORD code;
    CHECK(GetExitCodeProcess(proc.hProcess, &code), 31);
    record("child", code);
    DWORD signal = WaitForSingleObject(finished, 0);
    record("finished", signal);
    DWORD reply = 0, size = 0;
    if (initial) {
        CHECK(code == 37 && signal == WAIT_OBJECT_0, 32);
        CHECK(ReadFile(read_end, &reply, sizeof(reply), &size, NULL) && size == sizeof(reply), 33);
    } else CHECK(code == 74 && signal == WAIT_TIMEOUT, 34);
    DWORD extra;
    CHECK(!ReadFile(read_end, &extra, sizeof(extra), &size, NULL) && GetLastError() == ERROR_BROKEN_PIPE, 35);
    CHECK(CloseHandle(proc.hProcess) && CloseHandle(read_end) && CloseHandle(started) && CloseHandle(finished), 36);
    return reply;
}

static DWORD receive_path(void) {
    DWORD total = 0, n = 0;
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    do {
        CHECK(total < sizeof(path) && ReadFile(input, (BYTE *)path + total, sizeof(path) - total, &n, NULL) && n, 41);
        total += n;
    } while ((total & 1) || path[total/2-1] != 0);
    return total;
}

static void validate_path(DWORD bytes) {
    CHECK(bytes >= 22 && bytes <= sizeof(path) && !(bytes & 1), 42);
    const WCHAR *prefix = L"Docs\\";
    for (unsigned i = 0; i < 5; ++i) CHECK(path[i] == prefix[i], 43);
    unsigned count = bytes / 2;
    for (unsigned i = 5; i < count - 5; ++i) {
        WCHAR c = path[i];
        CHECK((c >= L'a' && c <= L'z') || (c >= 0x400 && c <= 0x4ff) || c == L' ', 44);
    }
    for (unsigned i = 0; i < 5; ++i) CHECK(path[count-5+i] == L".txt"[i], 45);
}

static void send_request(void) {
    HANDLE request = OpenEventW(EVENT_MODIFY_STATE, FALSE, event_name(L'R'));
    if (!request) {
        DWORD why = GetLastError();
        record("absent", why);
        stop(why == ERROR_FILE_NOT_FOUND ? 0 : 46);
    }
    HANDLE done = OpenEventW(SYNCHRONIZE, FALSE, event_name(L'D'));
    CHECK(done && !RegOpenKeyExW(HKEY_CURRENT_USER, config, 0, KEY_QUERY_VALUE | KEY_SET_VALUE, &settings), 47);
    record("scale", scale(settings));
    DWORD bytes = receive_path();
    validate_path(bytes);
    CHECK(!RegSetValueExW(settings, L"Incoming", 0, REG_SZ, (const BYTE *)path, bytes), 48);
    CHECK(!RegCloseKey(settings) && SetEvent(request), 49);
    record("ack", WaitForSingleObject(done, 30000));
    CHECK(CloseHandle(request) && CloseHandle(done), 50);
}

static void open_document(void) {
    DWORD bytes = sizeof(path), kind = 0;
    CHECK(!RegQueryValueExW(settings, L"Incoming", NULL, &kind, (BYTE *)path, &bytes) && kind == REG_SZ, 51);
    validate_path(bytes);
    CHECK(!RegDeleteValueW(settings, L"Incoming"), 52);
    HANDLE doc = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    CHECK(doc != INVALID_HANDLE_VALUE, 53);
    DWORD value = 0, got = 0;
    CHECK(ReadFile(doc, &value, sizeof(value), &got, NULL) && got == sizeof(value) && CloseHandle(doc), 54);
    record("document", value);
}

void probe_main(void) {
    parse_role();
    check_directory(L"Workspace");
    append(append(config, L"Software\\NekoDesk-QA-"), scope);
    if (role == L'I') {
        for (const WCHAR *p = L"HFRD"; *p; ++p) {
            HANDLE h = OpenEventW(SYNCHRONIZE, FALSE, event_name(*p));
            if (h) {
                CHECK(CloseHandle(h), 72);
                record("held", 1);
                stop(0);
            }
            CHECK(GetLastError() == ERROR_FILE_NOT_FOUND, 75);
        }
        record("released", 4);
        stop(0);
    }
    if (role == L'S') {
        send_request();
        stop(0);
    }
    if (role == L'R') {
        LSTATUS result = RegOpenKeyExW(HKEY_CURRENT_USER, config, 0, KEY_QUERY_VALUE, &settings);
        if (result == ERROR_FILE_NOT_FOUND) {
            record("absent", (DWORD)result);
            stop(0);
        }
        CHECK(!result, 61);
        record("scale", scale(settings));
        CHECK(!RegCloseKey(settings), 62);
        stop(0);
    }
    CHECK(role == L'A' || role == L'U' || role == L'P' || role == L'K' || role == L'T', 63);
    HANDLE request = CreateEventW(NULL, TRUE, FALSE, event_name(L'R'));
    DWORD existing = GetLastError();
    CHECK(request, 64);
    if (existing == ERROR_ALREADY_EXISTS) {
        record("existing", existing);
        CHECK(CloseHandle(request), 65);
        stop(0);
    }
    HANDLE done = CreateEventW(NULL, TRUE, FALSE, event_name(L'D'));
    CHECK(done && !RegCreateKeyExW(HKEY_CURRENT_USER, config, 0, NULL, REG_OPTION_NON_VOLATILE,
                                KEY_QUERY_VALUE | KEY_SET_VALUE, NULL, &settings, NULL), 66);
    DWORD missing = 0;
    LSTATUS absent = RegQueryValueExW(settings, L"Missing", NULL, NULL, NULL, &missing);
    record("missing", (DWORD)absent);
    CHECK(absent == ERROR_FILE_NOT_FOUND, 67);
    DWORD previous = scale(settings);
    record("before", previous);
    DWORD amount = role == L'U' ? 149 : (previous ? previous - 1 : 124);
    DWORD value = run_child(role == L'K' ? 0 : amount);
    if (role != L'K') {
        save_scale(value);
        record("ready", value);
        DWORD wait = WaitForSingleObject(request, role == L'T' ? 25 : 30000);
        record("wait", wait);
        if (role == L'T') CHECK(wait == WAIT_TIMEOUT, 68);
        else {
            CHECK(wait == WAIT_OBJECT_0, 69);
            open_document();
            CHECK(SetEvent(done), 70);
        }
    }
    CHECK(!RegCloseKey(settings) && CloseHandle(request) && CloseHandle(done), 71);
    stop(0);
}
