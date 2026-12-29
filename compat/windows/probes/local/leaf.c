/* A portable, single-line UTF-8 notebook. The editor runs in a child
 * process. Its only persistent document is a file in its working directory. */
#include "common.h"

enum { SAVE = 100, CLOSE_NOTE = 101 };
static HWND input;
static wchar_t initial[161], group[64];
static HFONT heading, body;

static int load(const wchar_t *name, wchar_t *dest, int capacity, const wchar_t *fallback) {
    HANDLE f = CreateFileW(name, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (f == INVALID_HANDLE_VALUE)
        return GetLastError() == ERROR_FILE_NOT_FOUND && SUCCEEDED(StringCchCopyW(dest, (size_t)capacity, fallback));
    char data[768];
    DWORD size = 0;
    BOOL ok = ReadFile(f, data, sizeof(data), &size, NULL);
    CloseHandle(f);
    if (!ok || size >= sizeof(data) || !size) return 0;
    data[size] = '\0';
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, data, -1, dest, capacity) > 0;
}

static int save(void) {
    wchar_t text[161], result[161];
    char data[768];
    int count = GetWindowTextW(input, text, ARRAYSIZE(text));
    if (count < 1) return 0;
    int length = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, count, data, sizeof(data), NULL, NULL);
    if (length < 1) return 0;
    HANDLE f = CreateFileW(L"note.txt", GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (f == INVALID_HANDLE_VALUE) return 0;
    DWORD size = 0;
    BOOL ok = WriteFile(f, data, (DWORD)length, &size, NULL) && size == (DWORD)length && FlushFileBuffers(f);
    CloseHandle(f);
    return ok && load(L"note.txt", result, ARRAYSIZE(result), L"") && !lstrcmpW(text, result);
}

static HWND control(HWND parent, const wchar_t *cls, const wchar_t *label, DWORD flags,
                    int x, int y, int width, int height, int id, HFONT font) {
    HWND h = CreateWindowExW(0, cls, label, WS_CHILD | WS_VISIBLE | flags, x, y, width, height,
                             parent, (HMENU)(INT_PTR)id, GetModuleHandleW(NULL), NULL);
    if (h) SendMessageW(h, WM_SETFONT, (WPARAM)font, TRUE);
    return h;
}

static LRESULT CALLBACK page(HWND w, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_CREATE:
        if (!control(w, L"STATIC", group, SS_LEFT, 24, 21, 470, 34, 0, heading) ||
            !control(w, L"STATIC", L"Моя заметка", SS_LEFT, 24, 68, 465, 22, 0, body)) return -1;
        input = control(w, L"EDIT", initial, WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL,
                        24, 96, 470, 32, 1, body);
        if (!input || !control(w, L"BUTTON", L"Закрыть", BS_PUSHBUTTON | WS_TABSTOP,
                               188, 156, 110, 36, CLOSE_NOTE, body) ||
            !control(w, L"BUTTON", L"Сохранить    Ctrl+S", BS_DEFPUSHBUTTON | WS_TABSTOP,
                     308, 156, 186, 36, SAVE, body)) return -1;
        SendMessageW(input, EM_SETLIMITTEXT, 160, 0);
        return 0;
    case WM_SETFOCUS:
        SetFocus(input);
        return 0;
    case WM_COMMAND:
        if (LOWORD(wp) == SAVE) {
            if (save()) DestroyWindow(w);
            else MessageBoxW(w, L"Не удалось сохранить заметку.", L"Leaf", MB_OK | MB_ICONERROR);
            return 0;
        }
        if (LOWORD(wp) == CLOSE_NOTE) {
            DestroyWindow(w);
            return 0;
        }
        break;
    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(w, msg, wp, lp);
}

static HFONT font(int size, int weight) {
    return CreateFontW(size, 0, 0, 0, weight, FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS,
                       CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)previous;
    (void)show;
    if (!*args) {
        wchar_t self[1024], line[1100];
        DWORD n = GetModuleFileNameW(NULL, self, ARRAYSIZE(self));
        if (!n || n >= ARRAYSIZE(self) || FAILED(StringCchPrintfW(line, ARRAYSIZE(line), L"\"%s\" --page", self)))
            return ERROR_INVALID_NAME;
        return child(self, line);
    }
    if (lstrcmpW(args, L"--page")) return ERROR_BAD_ARGUMENTS;
    if (!load(L"book.txt", group, ARRAYSIZE(group), L"Personal") ||
        !load(L"note.txt", initial, ARRAYSIZE(initial), L"")) return ERROR_INVALID_DATA;
    wchar_t title[272];
    if (FAILED(StringCchPrintfW(title, ARRAYSIZE(title), L"Leaf " ARCH L" | %s | %s",
                                group, initial[0] ? initial : L"empty"))) return ERROR_INVALID_DATA;
    WNDCLASSW cls = {0};
    cls.lpfnWndProc = page;
    cls.hInstance = instance;
    cls.hbrBackground = (HBRUSH)(COLOR_BTNFACE + 1);
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.lpszClassName = L"LeafPage";
    heading = font(-26, FW_BOLD);
    body = font(-17, FW_NORMAL);
    if (!heading || !body || !RegisterClassW(&cls)) return ERROR_INVALID_FUNCTION;
    HWND w = CreateWindowW(cls.lpszClassName, title, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
                           108, 108, 530, 262, NULL, NULL, instance, NULL);
    if (!w) return ERROR_INVALID_WINDOW_HANDLE;
    ShowWindow(w, SW_SHOW);
    UpdateWindow(w);
    SetFocus(input);
    SendMessageW(input, EM_SETSEL, 0, -1);
    MSG msg = {0};
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (msg.message == WM_KEYDOWN && msg.wParam == VK_ESCAPE) SendMessageW(w, WM_CLOSE, 0, 0);
        else if (msg.message == WM_KEYDOWN && msg.wParam == 'A' && (GetKeyState(VK_CONTROL) & 0x8000))
            SendMessageW(input, EM_SETSEL, 0, -1);
        else if (msg.message == WM_KEYDOWN && msg.wParam == 'S' && (GetKeyState(VK_CONTROL) & 0x8000))
            SendMessageW(w, WM_COMMAND, SAVE, 0);
        else {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    DeleteObject(body);
    DeleteObject(heading);
    return (int)msg.wParam;
}
