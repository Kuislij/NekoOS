/* A small independent calculator. It has no access to the editor profile. */
#include "desk.h"

static HWND a, b, sum;

static void calculate(void) {
    wchar_t first[10], second[10], result[32];
    GetWindowTextW(a, first, 10);
    GetWindowTextW(b, second, 10);
    int value = _wtoi(first) + _wtoi(second);
    if (swprintf_s(result, 32, L"=  %d", value) < 0) failure();
    SetWindowTextW(sum, result);
    record(L"sum.txt", value);
}

static HWND control(HWND parent, LPCWSTR cls, LPCWSTR text, DWORD style, int x, int w) {
    HWND h = CreateWindowExW(0, cls, text, WS_CHILD | WS_VISIBLE | style, x, 26, w, 32,
                             parent, NULL, (HINSTANCE)GetWindowLongPtrW(parent, GWLP_HINSTANCE), NULL);
    if (!h) failure();
    SendMessageW(h, WM_SETFONT, (WPARAM)GetStockObject(DEFAULT_GUI_FONT), TRUE);
    return h;
}

static LRESULT CALLBACK handle(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
    switch (msg) {
    case WM_CREATE:
        a = control(hwnd, L"EDIT", L"", WS_BORDER | ES_NUMBER | WS_TABSTOP, 16, 86);
        SendMessageW(a, EM_SETLIMITTEXT, 8, 0);
        control(hwnd, L"STATIC", L"+", SS_CENTER | SS_CENTERIMAGE, 108, 24);
        b = control(hwnd, L"EDIT", L"", WS_BORDER | ES_NUMBER | WS_TABSTOP, 138, 86);
        SendMessageW(b, EM_SETLIMITTEXT, 8, 0);
        sum = control(hwnd, L"BUTTON", L"=  (F2)", BS_PUSHBUTTON, 240, 100);
        return 0;
    case WM_SETFOCUS:
        SetFocus(a); return 0;
    case WM_COMMAND:
        if ((HWND)l == sum && HIWORD(w) == BN_CLICKED) calculate();
        break;
    case WM_DESTROY:
        PostQuitMessage(0); return 0;
    }
    return DefWindowProcW(hwnd, msg, w, l);
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)previous; (void)args; (void)show;
    WNDCLASSW cls = {0};
    cls.hInstance = instance;
    cls.lpszClassName = L"NekoTally";
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.hbrBackground = (HBRUSH)(COLOR_BTNFACE + 1);
    cls.lpfnWndProc = handle;
    if (!RegisterClassW(&cls)) failure();
    HWND hwnd = CreateWindowExW(WS_EX_APPWINDOW, cls.lpszClassName, L"Tally",
                                WS_OVERLAPPEDWINDOW | WS_VISIBLE, 704, 360, 378, 128,
                                NULL, NULL, instance, NULL);
    if (!hwnd) failure();
    SetFocus(a);
    record(L"ready.txt", (int)GetCurrentProcessId());
    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (msg.message == WM_KEYDOWN) {
            switch (msg.wParam) {
            case VK_TAB: SetFocus(GetFocus() == a ? b : a); continue;
            case VK_F2: case VK_RETURN: calculate(); continue;
            case VK_F3: DestroyWindow(hwnd); continue;
            case VK_F8: {
                int file = GetFileAttributesW(L"Z:\\inbox\\selected.txt") != INVALID_FILE_ATTRIBUTES;
                int other = GetFileAttributesW(L"first.txt") != INVALID_FILE_ATTRIBUTES;
                int window = FindWindowW(NULL, L"First - Folio") != NULL;
                int clip = IsClipboardFormatAvailable(CF_UNICODETEXT) != 0;
                record(L"access.txt", file + 2 * other + 4 * window + 8 * clip);
                continue;
            }
            }
        }
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    return 0;
}
