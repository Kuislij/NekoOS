/* Only for the disposable, marked QA directory. No paths or handle values in the trace. */
#include "fixture.h"

#define SHARE_ALL (FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE)
#define LIMIT 15000

static void record(const char *scenario, const char *step, DWORD result, DWORD error) {
    printf("%s %s %lu %lu\n", scenario, step, result, error);
}

static BOOL flag(const char *scenario, const char *step, BOOL ok) {
    /* GetLastError is not meaningful on a successful call here. */
    DWORD error = ok ? 0 : GetLastError();
    record(scenario, step, ok ? 1 : 0, error);
    return ok;
}

static void observe(const char *scenario, const char *step, HANDLE file) {
    char data[5];
    DWORD n = 0;
    if (file == INVALID_HANDLE_VALUE || !ReadFile(file, data, sizeof(data), &n, NULL)) {
        record(scenario, step, 0, GetLastError());
        return;
    }
    /* Codes 1 and 2 identify exactly four known bytes. Never emit arbitrary data. */
    DWORD kind = n == 4 && !memcmp(data, "old!", 4) ? 1 : n == 4 && !memcmp(data, "new!", 4) ? 2 : 3;
    record(scenario, step, kind, 0);
}

static void by_name(const char *scenario, const char *step, const wchar_t *path) {
    HANDLE file = CreateFileW(path, GENERIC_READ, SHARE_ALL, NULL, OPEN_EXISTING,
                              FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    observe(scenario, step, file);
    if (file != INVALID_HANDLE_VALUE) CloseHandle(file);
}

static BOOL replace(const char *scenario, int number, DWORD share) {
    wchar_t doc[32], tmp[32];
    swprintf_s(doc, 32, L"doc%d.bin", number);
    swprintf_s(tmp, 32, L"new%d.tmp", number);
    if (!write_text(doc, L"old!", CREATE_NEW) || !write_text(tmp, L"new!", CREATE_NEW)) return FALSE;
    HANDLE held = CreateFileW(doc, GENERIC_READ, share, NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (!flag(scenario, "hold", held != INVALID_HANDLE_VALUE)) return FALSE;
    HANDLE test = CreateFileW(doc, DELETE, SHARE_ALL, NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (flag(scenario, "open_delete", test != INVALID_HANDLE_VALUE)) CloseHandle(test);
    BOOL changed = flag(scenario, "replace", ReplaceFileW(doc, tmp, NULL, 0, NULL, NULL));
    DWORD flags = 0;
    flag(scenario, "valid", GetHandleInformation(held, &flags));
    observe(scenario, "held_bytes", held);
    by_name(scenario, "path_bytes", doc);
    by_name(scenario, "temp_bytes", tmp);
    if (!flag(scenario, "close", CloseHandle(held))) return FALSE;
    if (changed) record(scenario, "retry", 2, 0); /* no second replacement needed */
    else flag(scenario, "retry", ReplaceFileW(doc, tmp, NULL, 0, NULL, NULL));
    by_name(scenario, "final_bytes", doc);
    by_name(scenario, "final_temp", tmp);
    return TRUE;
}

enum Channel { READY, START, RIGHT, RELEASE, WRITER, CHANNELS };
typedef struct { DWORD before, ready, start, signal, release; } Observation;

static int worker(wchar_t **args) {
    HANDLE h[CHANNELS];
    for (int i = 0; i < CHANNELS; ++i) {
        wchar_t *end = NULL;
        unsigned long long value = wcstoull(args[i], &end, 10);
        DWORD flags = 0;
        h[i] = (HANDLE)(ULONG_PTR)value;
        if (!value || *end || !GetHandleInformation(h[i], &flags) || !(flags & HANDLE_FLAG_INHERIT)) return 21;
    }
    Observation o;
    o.before = WaitForSingleObject(h[START], 0);
    o.ready = SetEvent(h[READY]) ? 1 : 0;
    o.start = WaitForSingleObject(h[START], LIMIT);
    if (o.start != WAIT_OBJECT_0) return 22;
    o.signal = SetEvent(h[RIGHT]) ? 1 : 0;
    if (!bytes_out(h[WRITER], "R", 1)) return 23;
    o.release = WaitForSingleObject(h[RELEASE], LIMIT);
    if (!bytes_out(h[WRITER], &o, sizeof(o))) return 24;
    return 37;
}

static HANDLE spawn(HANDLE *channels) {
    wchar_t path[1024], cmd[1280];
    DWORD n = GetModuleFileNameW(NULL, path, 1024);
    if (!n || n >= 1024) return NULL;
    if (swprintf_s(cmd, 1280, L"\"%ls\" --worker %llu %llu %llu %llu %llu", path,
                   (unsigned long long)(ULONG_PTR)channels[READY], (unsigned long long)(ULONG_PTR)channels[START],
                   (unsigned long long)(ULONG_PTR)channels[RIGHT], (unsigned long long)(ULONG_PTR)channels[RELEASE],
                   (unsigned long long)(ULONG_PTR)channels[WRITER]) < 0) return NULL;
    STARTUPINFOEXW si = {0};
    PROCESS_INFORMATION process = {0};
    si.StartupInfo.cb = sizeof(si);
    SIZE_T size = 0;
    InitializeProcThreadAttributeList(NULL, 1, 0, &size);
    si.lpAttributeList = HeapAlloc(GetProcessHeap(), 0, size);
    if (!si.lpAttributeList || !InitializeProcThreadAttributeList(si.lpAttributeList, 1, 0, &size)) return NULL;
    BOOL ok = UpdateProcThreadAttribute(si.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                        channels, CHANNELS * sizeof(HANDLE), NULL, NULL)
              && CreateProcessW(path, cmd, NULL, NULL, TRUE, EXTENDED_STARTUPINFO_PRESENT,
                                NULL, NULL, &si.StartupInfo, &process);
    flag("sync", "spawn", ok);
    DeleteProcThreadAttributeList(si.lpAttributeList);
    HeapFree(GetProcessHeap(), 0, si.lpAttributeList);
    if (!ok) return NULL;
    CloseHandle(process.hThread);
    return process.hProcess;
}

static DWORD wait_step(const char *step, DWORD result) {
    record("sync", step, result, result == WAIT_FAILED ? GetLastError() : 0);
    return result;
}

static BOOL signals(void) {
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE h[CHANNELS], reader;
    for (int i = 0; i < WRITER; ++i) {
        h[i] = CreateEventW(&sa, TRUE, FALSE, NULL);
        if (!h[i]) return FALSE;
    }
    HANDLE left = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!left || !CreatePipe(&reader, &h[WRITER], &sa, 4096)
            || !SetHandleInformation(reader, HANDLE_FLAG_INHERIT, 0)) return FALSE;
    HANDLE child = spawn(h);
    if (!child) return FALSE;
    DWORD code = 0, flags = 0;
    flag("sync", "valid", GetHandleInformation(child, &flags));
    HANDLE pending[2] = {h[RIGHT], child};
    HANDLE pair[2] = {h[RIGHT], left};
    if (wait_step("ready", WaitForSingleObject(h[READY], LIMIT)) != WAIT_OBJECT_0) return FALSE;
    wait_step("timeout", WaitForMultipleObjects(2, pending, FALSE, 10));
    if (!GetExitCodeProcess(child, &code)) return FALSE;
    record("sync", "alive", code, 0);
    if (!flag("sync", "start", SetEvent(h[START]))) return FALSE;
    BOOL notified = SetEvent(left);
    if (!bytes_out(h[WRITER], "L", 1)) return FALSE;
    wait_step("first", WaitForMultipleObjects(2, pair, FALSE, LIMIT));
    if (wait_step("both", WaitForMultipleObjects(2, pair, TRUE, LIMIT)) != WAIT_OBJECT_0) return FALSE;
    wait_step("priority", WaitForMultipleObjects(2, pair, FALSE, 0));
    flag("sync", "reset", ResetEvent(h[RIGHT]));
    wait_step("after_reset", WaitForMultipleObjects(2, pair, FALSE, 0));
    wait_step("pending", WaitForSingleObject(child, 0));
    if (!flag("sync", "release", SetEvent(h[RELEASE]))) return FALSE;
    if (wait_step("joined", WaitForSingleObject(child, LIMIT)) != WAIT_OBJECT_0) return FALSE;
    wait_step("process", WaitForMultipleObjects(2, pending, FALSE, 0));
    if (!GetExitCodeProcess(child, &code)) return FALSE;
    record("sync", "exit", code, 0);
    CloseHandle(h[WRITER]);
    /* The two single-byte writes may arrive in either order. The worker's
       observations follow both of them because RELEASE follows the L write. */
    char order[2];
    Observation o;
    DWORD got = 0;
    if (!ReadFile(reader, order, 2, &got, NULL) || got != 2 || order[0] == order[1] ||
        !ReadFile(reader, &o, sizeof(o), &got, NULL) || got != sizeof(o)) return FALSE;
    record("sync", "child_timeout", o.before, 0);
    record("sync", "child_ready", o.ready, 0);
    record("sync", "child_start", o.start, 0);
    for (int i = 0; i < 2; ++i) {
        if (order[i] == 'L') record("sync", "left", notified ? 1 : 0, 0);
        else if (order[i] == 'R') record("sync", "right", o.signal, 0);
        else return FALSE;
    }
    record("sync", "child_release", o.release, 0);
    flag("sync", "close", CloseHandle(child));
    CloseHandle(reader);
    CloseHandle(left);
    for (int i = 0; i < WRITER; ++i) CloseHandle(h[i]);
    return TRUE;
}

int wmain(int argc, wchar_t **argv) {
    if (!fixture()) return 10;
    if (argc == 2 + CHANNELS && !wcscmp(argv[1], L"--worker")) return worker(argv + 2);
    if (argc != 2 || wcscmp(argv[1], L"--qa")) return 11;
    if (!replace("exclusive", 0, 0) || !replace("read", 1, FILE_SHARE_READ) ||
        !replace("read_write", 2, FILE_SHARE_READ | FILE_SHARE_WRITE) ||
        !replace("delete", 3, FILE_SHARE_READ | FILE_SHARE_DELETE) ||
        !replace("all", 4, SHARE_ALL)) return 12;
    if (!signals()) return 13;
    return fflush(stdout) == 0 ? 0 : 14;
}
