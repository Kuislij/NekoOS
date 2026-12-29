/* Multiple top-level windows owned by one original Windows executable. */
#include "desk.h"

struct document {
    const wchar_t *title, *file;
    HWND window, field, hint, palette;
    RECT before;
    int full;
};

static struct document pages[2] = {
    { L"First - Folio", L"first.txt" },
    { L"Second - Folio", L"second.txt" },
};
static int count, ticks;
static HFONT font;

static void read_text(HWND edit, const wchar_t *file) {
    HANDLE handle = CreateFileW(file, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, NULL,
                                OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE) {
        record(L"received.txt", 0);
        return;
    }
    char data[16385];
    wchar_t text[16385];
    DWORD size = 0;
    if (!ReadFile(handle, data, sizeof(data), &size, NULL) || size >= sizeof(data) ||
        !CloseHandle(handle)) failure();
    data[size] = '\0';
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, data, -1, text, 16385)) failure();
    if (!SetWindowTextW(edit, text)) failure();
    SendMessageW(edit, EM_SETSEL, (WPARAM)-1, -1);
    record(L"received.txt", (int)size);
}

static void save(struct document *doc) {
    char value[16385];
    wchar_t text[4097];
    GetWindowTextW(doc->field, text, 4097);
    if (!WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, -1, value,
                              sizeof(value), NULL, NULL)) failure();
    publish(doc->file, value);
    SetWindowTextW(doc->hint, L"Сохранено    ·    Ctrl+S    ·    F4 Сведения    ·    F11 На весь экран");
}

static void resize(struct document *doc) {
    HWND h = doc->window;
    DWORD style = WS_OVERLAPPEDWINDOW | WS_VISIBLE;
    if (!doc->full) {
        MONITORINFO m = { 0 };
        m.cbSize = sizeof(m);
        if (!GetWindowRect(h, &doc->before) ||
            !GetMonitorInfoW(MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST), &m)) failure();
        SetWindowLongPtrW(h, GWL_STYLE, WS_POPUP | WS_VISIBLE);
        SetWindowPos(h, HWND_TOP, m.rcMonitor.left, m.rcMonitor.top,
                     m.rcMonitor.right - m.rcMonitor.left, m.rcMonitor.bottom - m.rcMonitor.top,
                     SWP_FRAMECHANGED | SWP_SHOWWINDOW);
    } else {
        RECT r = doc->before;
        SetWindowLongPtrW(h, GWL_STYLE, style);
        SetWindowPos(h, HWND_TOP, r.left, r.top, r.right - r.left, r.bottom - r.top, SWP_FRAMECHANGED);
    }
    doc->full = !doc->full;
    SetFocus(doc->field);
    record(L"full.txt", doc->full);
}

static void details(struct document *doc) {
    record(L"details.txt", 1);
    int choice = MessageBoxW(doc->window, doc->file, L"Folio Details", MB_OKCANCEL | MB_ICONINFORMATION);
    record(L"details.txt", choice == IDOK ? 2 : 3);
    SetFocus(doc->field);
}

static void context_menu(struct document *doc) {
    HMENU menu = CreatePopupMenu();
    if (!menu || !AppendMenuW(menu, MF_STRING, 101, L"Сведения о документе") ||
        !AppendMenuW(menu, MF_STRING, 102, L"Сохранить")) failure();
    POINT pt = {32, 54};
    ClientToScreen(doc->window, &pt);
    record(L"popup.txt", 1);
    int selected = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y,
                                  0, doc->window, NULL);
    DestroyMenu(menu);
    record(L"popup.txt", selected);
    if (selected == 101) details(doc);
    if (selected == 102) save(doc);
}

static void palette(struct document *doc) {
    if (IsWindow(doc->palette)) {
        DestroyWindow(doc->palette);
        doc->palette = NULL;
        SetFocus(doc->field);
        return;
    }
    RECT rect;
    GetWindowRect(doc->window, &rect);
    doc->palette = CreateWindowExW(WS_EX_TOOLWINDOW, L"STATIC", L"Folio Tools",
                    WS_CAPTION | WS_SYSMENU | WS_POPUP | WS_VISIBLE | SS_CENTER | SS_CENTERIMAGE,
                    rect.left + 260, rect.top + 88, 186, 98, doc->window, NULL, NULL, NULL);
    if (!doc->palette) failure();
}

static LRESULT CALLBACK handle(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
    struct document *doc = (struct document *)GetWindowLongPtrW(hwnd, GWLP_USERDATA);
    if (msg == WM_CREATE) {
        doc = (struct document *)((CREATESTRUCTW *)l)->lpCreateParams;
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, (LONG_PTR)doc);
        doc->window = hwnd;
        doc->field = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL,
            12, 12, 200, 150, hwnd, NULL, NULL, NULL);
        doc->hint = CreateWindowExW(0, L"STATIC", L"Ctrl+S Сохранить    ·    F4 Сведения    ·    F6 Инструменты",
            WS_CHILD | WS_VISIBLE | SS_CENTERIMAGE, 12, 175, 450, 28, hwnd, NULL, NULL, NULL);
        if (!doc->field || !doc->hint) failure();
        SendMessageW(doc->field, WM_SETFONT, (WPARAM)font, TRUE);
        SendMessageW(doc->field, EM_SETLIMITTEXT, 4096, 0);
        SendMessageW(doc->hint, WM_SETFONT, (WPARAM)GetStockObject(DEFAULT_GUI_FONT), TRUE);
        read_text(doc->field, doc->file);
        ++count;
        return 0;
    }
    if (doc) {
        switch (msg) {
        case WM_SETFOCUS:
            SetFocus(doc->field); return 0;
        case WM_SIZE:
            if (w != SIZE_MINIMIZED) {
                int width = LOWORD(l), height = HIWORD(l);
                MoveWindow(doc->field, 12, 12, max(32, width - 24), max(32, height - 56), TRUE);
                MoveWindow(doc->hint, 12, height - 39, max(32, width - 24), 30, TRUE);
            }
            return 0;
        case WM_CONTEXTMENU:
            context_menu(doc); return 0;
        case WM_DESTROY:
            doc->window = NULL;
            if (--count == 0) PostQuitMessage(0);
            return 0;
        }
    }
    return DefWindowProcW(hwnd, msg, w, l);
}

static int shortcut(const MSG *msg) {
    if (msg->message != WM_KEYDOWN) return 0;
    for (int i = 0; i < 2; ++i) {
        struct document *doc = &pages[i];
        if (!doc->window || (msg->hwnd != doc->field && msg->hwnd != doc->window &&
                             msg->hwnd != doc->palette)) continue;
        switch (msg->wParam) {
        case 'S':
            if (!(GetKeyState(VK_CONTROL) & 0x8000)) return 0;
            save(doc); break;
        case VK_F2:
            record(L"tick.txt", ++ticks); break;
        case VK_F3:
            DestroyWindow(doc->window); break;
        case VK_F4: details(doc); break;
        case VK_F6: palette(doc); break;
        case VK_F8: read_text(doc->field, L"Z:\\inbox\\selected.txt"); break;
        case VK_F10:
            if (!(GetKeyState(VK_SHIFT) & 0x8000)) return 0;
            context_menu(doc); break;
        case VK_F11: resize(doc); break;
        case VK_ESCAPE:
            if (!IsWindow(doc->palette)) return 0;
            palette(doc); break;
        default: return 0;
        }
        return 1;
    }
    return 0;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)previous; (void)args; (void)show;
    WNDCLASSW cls = {0};
    cls.hInstance = instance;
    cls.lpszClassName = L"FolioWindow";
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.hbrBackground = (HBRUSH)(COLOR_BTNFACE + 1);
    cls.lpfnWndProc = handle;
    if (!RegisterClassW(&cls)) failure();
    font = CreateFontW(-20, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS,
                       CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
    if (!font) failure();
    for (int i = 0; i < 2; ++i) {
        if (!CreateWindowExW(WS_EX_APPWINDOW, cls.lpszClassName, pages[i].title,
                WS_OVERLAPPEDWINDOW | WS_VISIBLE, 44 + 532 * i, 65 + 84 * i, 494, 302,
                NULL, NULL, instance, &pages[i])) failure();
    }
    SetForegroundWindow(pages[0].window);
    SetFocus(pages[0].field);
    record(L"ready.txt", (int)GetCurrentProcessId());
    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (shortcut(&msg)) continue;
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    DeleteObject(font);
    return 0;
}
