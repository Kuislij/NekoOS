/* Single-line QA editor. The command-line comparison and the Ctrl+S
 * handler call exactly the same save and reopen code. */
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <wchar.h>

#define TEMPORARY L".neko-document-new.tmp"
#define NEIGHBOR L"Личное.txt"
#define NCHARS 240
static const wchar_t *document, *report;
static HWND field;
static wchar_t initial[NCHARS + 1];
static int parent_view, child_view, status = 19;
static DWORD failure;
static int opened, written, flushed, closed, replaced, reopened;
static wchar_t title[] =
#if SWAP_DOCUMENT
    L"Neko Notes · замена";
#else
    L"Neko Notes · запись";
#endif

static int view(const wchar_t *name) {
    WIN32_FIND_DATAW entry;
    HANDLE scan = FindFirstFileW(name, &entry);
    if (scan == INVALID_HANDLE_VALUE) return 4;
    int exact = !wcscmp(entry.cFileName, name);
    FindClose(scan);
    if (!exact) return 5;
    HANDLE file = CreateFileW(NEIGHBOR, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) return 0;
    CloseHandle(file);
    return 1;
}

static int child(const wchar_t *name) {
    wchar_t image[1024], command[1536];
    DWORD length = GetModuleFileNameW(NULL, image, ARRAYSIZE(image));
    if (length == 0 || length >= ARRAYSIZE(image)
        || swprintf_s(command, ARRAYSIZE(command), L"\"%ls\" --observe \"%ls\"", image, name) < 0) return 6;
    STARTUPINFOW start = {0};
    PROCESS_INFORMATION process = {0};
    start.cb = sizeof(start);
    if (!CreateProcessW(image, command, NULL, NULL, FALSE, 0, NULL, NULL, &start, &process)) return 7;
    CloseHandle(process.hThread);
    DWORD code = 8;
    if (WaitForSingleObject(process.hProcess, 20000) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    return (int)code;
}

static int read_text(wchar_t *target) {
    char raw[1024];
    DWORD count = 0;
    HANDLE file = CreateFileW(document, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) { failure = GetLastError(); return 0; }
    BOOL ok = ReadFile(file, raw, sizeof(raw), &count, NULL);
    if (!ok) failure = GetLastError();
    CloseHandle(file);
    if (!ok || count >= sizeof(raw)) return 0;
    raw[count] = 0;
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, raw, -1, target, NCHARS + 1)) {
        failure = GetLastError();
        return 0;
    }
    return 1;
}

static int record(int code) {
    char msg[256];
    int length = sprintf_s(msg, sizeof(msg), "DOC1 %d %d %d %d %d %d %d %d %d %lu\n",
                           code, parent_view, child_view, opened, written, flushed, closed, replaced, reopened, failure);
    if (length <= 0) return 22;
    HANDLE out = CreateFileW(report, GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (out == INVALID_HANDLE_VALUE) return 23;
    DWORD size = 0;
    BOOL ok = WriteFile(out, msg, (DWORD)length, &size, NULL) && size == (DWORD)length && FlushFileBuffers(out);
    CloseHandle(out);
    return ok ? code : 24;
}

static int save(const wchar_t *text) {
    char bytes[1024];
    wchar_t again[NCHARS + 1];
    int n = (int)wcslen(text);
    if (n < 1 || n > NCHARS) return record(16);
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, n, bytes, sizeof(bytes), NULL, NULL);
    if (size <= 0) { failure = GetLastError(); return record(16); }
#if SWAP_DOCUMENT
    HANDLE file = CreateFileW(TEMPORARY, GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
#else
    HANDLE file = CreateFileW(document, GENERIC_WRITE, 0, NULL, TRUNCATE_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
#endif
    if (file == INVALID_HANDLE_VALUE) { failure = GetLastError(); return record(17); }
    opened = 1;
    DWORD count = 0;
    written = !!WriteFile(file, bytes, (DWORD)size, &count, NULL);
    if (!written) failure = GetLastError();
    if (count != (DWORD)size) written = 0;
    if (written) {
        flushed = !!FlushFileBuffers(file);
        if (!flushed) failure = GetLastError();
    }
    closed = !!CloseHandle(file);
    if (!closed && !failure) failure = GetLastError();
    if (!written || !flushed || !closed) return record(17);
#if SWAP_DOCUMENT
    replaced = !!ReplaceFileW(document, TEMPORARY, NULL, 0, NULL, NULL);
    if (!replaced) { failure = GetLastError(); return record(17); }
#endif
    reopened = read_text(again) && !wcscmp(text, again);
    if (!reopened || view(document) != parent_view) return record(18);
    return record(0);
}

static LRESULT CALLBACK page(HWND w, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_CREATE: {
        HWND label = CreateWindowW(L"STATIC", document, WS_CHILD | WS_VISIBLE | SS_NOPREFIX,
                                  22, 18, 476, 32, w, NULL, NULL, NULL);
        field = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", initial,
            WS_VISIBLE | WS_CHILD | ES_AUTOHSCROLL | WS_TABSTOP, 22, 56, 476, 36, w, NULL, NULL, NULL);
        HWND button = CreateWindowW(L"BUTTON", L"Сохранить    Ctrl+S", WS_VISIBLE | WS_CHILD | BS_DEFPUSHBUTTON,
                                    278, 117, 220, 38, w, (HMENU)(INT_PTR)101, NULL, NULL);
        if (!field || !button || !label) return -1;
        HFONT font = (HFONT)GetStockObject(DEFAULT_GUI_FONT);
        SendMessageW(label, WM_SETFONT, (WPARAM)font, TRUE);
        SendMessageW(field, WM_SETFONT, (WPARAM)font, TRUE);
        SendMessageW(button, WM_SETFONT, (WPARAM)font, TRUE);
        SendMessageW(field, EM_SETLIMITTEXT, NCHARS, 0);
        return 0;
    }
    case WM_SETFOCUS: SetFocus(field); return 0;
    case WM_COMMAND:
        if (LOWORD(wp) == 101) {
            wchar_t value[NCHARS + 1] = {0};
            GetWindowTextW(field, value, ARRAYSIZE(value));
            status = save(value);
            DestroyWindow(w);
            return 0;
        }
        break;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    }
    return DefWindowProcW(w, msg, wp, lp);
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR command, int show) {
    (void)previous; (void)command; (void)show;
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv || argc < 3 || !argv[2][0] || wcspbrk(argv[2], L"\"\\/:?*<>|") ||
        argv[2][0] == L'.' || wcslen(argv[2]) > 180) return 10;
    document = argv[2];
    if (argc == 3 && !wcscmp(argv[1], L"--observe")) return view(document);
    int batch = argc == 5 && !wcscmp(argv[1], L"--batch");
    if (!batch && !(argc == 4 && !wcscmp(argv[1], L"--edit"))) return 11;
    report = argv[3];
    parent_view = view(document);
    child_view = child(document);
    if (parent_view > 1 || parent_view != child_view || !read_text(initial)) return record(15);
    if (batch) return save(argv[4]);
    WNDCLASSW cls = {0};
    cls.hInstance = instance;
    cls.lpszClassName = L"NekoNotes";
    cls.lpfnWndProc = page;
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
    if (!RegisterClassW(&cls)) return 12;
    HWND w = CreateWindowW(cls.lpszClassName, title, WS_CAPTION | WS_SYSMENU,
                           93, 82, 530, 210, NULL, NULL, instance, NULL);
    if (!w) return 13;
    ShowWindow(w, SW_SHOW);
    SetFocus(field);
    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (msg.message == WM_KEYDOWN && msg.wParam == 'S' && (GetKeyState(VK_CONTROL) & 0x8000))
            SendMessageW(w, WM_COMMAND, 101, 0);
        else { TranslateMessage(&msg); DispatchMessageW(&msg); }
    }
    return status;
}
