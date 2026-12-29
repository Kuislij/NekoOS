/* Original Win32/GDI fixture for portable and installed games. Both worlds
 * use the same binary. A missing resource or a foreign save is an error. */
#include "../fixture.h"

#define SCENE L"Data\\Карта  01.txt"
#define SAVE L"Save\\slot.txt"
#define NAME L"Lantern 1.0"
enum { W = 548, H = 336 };
static int room = 1, step = 0;
static BOOL winter, saved, borderless, painted;
static RECT normal;
static wchar_t season[32];
static HFONT heading, body;

static void box(HDC dc, int x, int y, int w, int h, COLORREF rgb) {
    RECT bounds = {x, y, x + w, y + h};
    SetDCBrushColor(dc, rgb);
    FillRect(dc, &bounds, (HBRUSH)GetStockObject(DC_BRUSH));
}

static BOOL label(HDC dc, int x, int y, const wchar_t *s, HFONT font, COLORREF color) {
    HGDIOBJ old = SelectObject(dc, font);
    SetTextColor(dc, color);
    SetBkMode(dc, TRANSPARENT);
    BOOL ok = TextOutW(dc, x, y, s, (int)wcslen(s));
    SelectObject(dc, old);
    return ok;
}

static BOOL draw(HDC dc) {
    COLORREF snow = RGB(246, 249, 242);
    COLORREF gold = RGB(255, 207, 103);
    COLORREF deep = RGB(12, 27, 46);
    COLORREF sky = winter ? RGB(45, 68, 107) : RGB(35, 83, 91);
    COLORREF mountain = winter ? RGB(82, 110, 150) : RGB(64, 124, 120);
    COLORREF forest = winter ? RGB(34, 57, 91) : RGB(19, 62, 70);
    COLORREF trail = room == 1 ? RGB(114, 91, 77) : RGB(80, 83, 107);
    box(dc, 0, 0, W, H, deep);
    box(dc, 0, 66, W, 196, sky);
    for (int i = 0; i < 53; ++i)
        box(dc, 8 + (i * 73 % 532), 72 + (i * 19 % 91), i % 3 ? 2 : 3, 2, i % 4 ? snow : gold);
    box(dc, 376, 89, 39, 49, snow);
    box(dc, 371, 94, 49, 39, snow);
    box(dc, 380, 84, 31, 59, snow);
    for (int x = 0; x < W; x += 4) {
        int d = abs(x % 208 - 104);
        int y = 124 + (d * 3 / 5) + (room == 1 ? 12 : 0);
        box(dc, x, y, 4, 225 - y, mountain);
        if (d < 21) box(dc, x, y, 4, 12 - (d % 7), snow);
    }
    for (int i = 0; i < 22; ++i) {
        int x = i * 27 - 16;
        int y = 155 + (i * 41 % 38);
        box(dc, x + 12, y, 5, 245 - y, forest);
        for (int n = 0; n < 7; ++n)
            box(dc, x + 12 - n * 3, y + n * 6, 5 + n * 6, 6, forest);
    }
    box(dc, 0, 216, W, 49, forest);
    box(dc, 0, 233, W, 12, trail);
    box(dc, 0, 230, W, 4, winter ? snow : RGB(137, 210, 146));
    for (int i = 0; i < 7; ++i) {
        int x = 46 + i * 76;
        box(dc, x - 9, 248, 18, 3, i <= step ? gold : mountain);
    }
    int lamp = room == 1 ? 198 : 502;
    box(dc, lamp - 3, 163, 6, 67, deep);
    box(dc, lamp - 12, 148, 24, 25, deep);
    box(dc, lamp - 8, 151, 16, 17, gold);
    box(dc, lamp - 16, 144, 32, 5, deep);
    box(dc, lamp - 7, 138, 14, 6, deep);
    box(dc, lamp + 5, 180, 39, 16, trail);
    box(dc, lamp + 37, 185, 12, 6, gold);
    /* A travelling red fox, drawn on the same grid in both scenes. */
    int p = 46 + step * 76;
    COLORREF fur = RGB(246, 122, 59);
    box(dc, p - 13, 210, 26, 17, fur);
    box(dc, p - 11, 225, 7, 5, deep);
    box(dc, p + 5, 225, 7, 5, deep);
    box(dc, p - 27, 210, 18, 10, fur);
    box(dc, p - 30, 205, 8, 12, snow);
    box(dc, p - 12, 186, 8, 17, fur);
    box(dc, p + 7, 186, 8, 17, fur);
    box(dc, p - 12, 194, 27, 17, fur);
    box(dc, p + 3, 204, 17, 7, snow);
    box(dc, p + 17, 203, 5, 4, deep);
    box(dc, p + 7, 197, 4, 5, deep);
    box(dc, p - 13, 211, 27, 4, RGB(90, 222, 203));
    const wchar_t *title = room == 1 ? L"Лесная тропа" : L"Долина огней";
    const wchar_t *hint = saved ? L"Путь сохранён" : room == 1 ?
        (step == 2 ? L"Enter — зажечь фонарь и перейти в долину" : L"Подойди к фонарю на тропе") :
        (step == 6 ? L"Оба фонаря горят!" : L"Иди к дальнему фонарю");
    return GetPixel(dc, p, 201) == fur &&
           label(dc, 24, 16, title, heading, snow) && label(dc, 445, 24, season, body, gold) &&
           label(dc, 24, 274, hint, body, gold) &&
           label(dc, 24, 301, L"←  →   идти      S   сохранить      F11   экран      Esc   выход", body, snow);
}

static void caption(HWND win) {
    wchar_t text[120];
    swprintf(text, 120, NAME L" | %ls | %d.%d%ls", season, room, step, saved ? L" | OK" : L"");
    SetWindowTextW(win, text);
}

static BOOL store(void) {
    if (!CreateDirectoryW(L"Save", NULL) && !folder_ok(L"Save")) return FALSE;
    wchar_t value[90];
    swprintf(value, 90, NAME L"\n%ls\n%d %d\n", season, room, step);
    if (!write_text(L"Save\\slot.tmp", value, CREATE_NEW)) return FALSE;
    return MoveFileExW(L"Save\\slot.tmp", SAVE, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
}

static BOOL load(void) {
    wchar_t text[90];
    if (!read_text(SAVE, text, 90)) return GetFileAttributesW(SAVE) == INVALID_FILE_ATTRIBUTES;
    for (int r = 1; r <= 2; ++r) {
        for (int i = 0; i <= 6; ++i) {
            wchar_t valid[90];
            swprintf(valid, 90, NAME L"\n%ls\n%d %d\n", season, r, i);
            if (!wcscmp(valid, text)) {
                room = r; step = i; saved = TRUE;
                return TRUE;
            }
        }
    }
    return FALSE;
}

static LRESULT CALLBACK play(HWND win, UINT message, WPARAM w, LPARAM l) {
    switch (message) {
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC output = BeginPaint(win, &ps);
        HDC buffer = CreateCompatibleDC(output);
        HBITMAP image = CreateCompatibleBitmap(output, W, H);
        HGDIOBJ old = SelectObject(buffer, image);
        RECT client;
        GetClientRect(win, &client);
        painted = draw(buffer) && StretchBlt(output, 0, 0, client.right, client.bottom, buffer, 0, 0, W, H, SRCCOPY);
        SelectObject(buffer, old);
        DeleteObject(image);
        DeleteDC(buffer);
        EndPaint(win, &ps);
        return 0;
    }
    case WM_KEYDOWN:
        switch (w) {
        case VK_ESCAPE: DestroyWindow(win); return 0;
        case VK_LEFT: if (step) --step; saved = FALSE; break;
        case VK_RIGHT: if (step < 6) ++step; saved = FALSE; break;
        case VK_RETURN: if (room == 1 && step == 2) { room = 2; step = 0; saved = FALSE; } break;
        case 'S': saved = store(); break;
        case VK_F11:
            if (l & (1L << 30)) return 0;
            if (!borderless) GetWindowRect(win, &normal);
            borderless = !borderless;
            SetWindowLongPtrW(win, GWL_STYLE, (LONG_PTR)(borderless ? WS_POPUP | WS_VISIBLE :
                               WS_CAPTION | WS_SYSMENU | WS_VISIBLE));
            SetWindowPos(win, NULL, borderless ? 0 : normal.left, borderless ? 0 : normal.top,
                         borderless ? GetSystemMetrics(SM_CXSCREEN) : normal.right - normal.left,
                         borderless ? GetSystemMetrics(SM_CYSCREEN) : normal.bottom - normal.top,
                         SWP_NOZORDER | SWP_FRAMECHANGED);
            break;
        default: return DefWindowProcW(win, message, w, l);
        }
        caption(win);
        InvalidateRect(win, NULL, FALSE);
        return 0;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    default: return DefWindowProcW(win, message, w, l);
    }
}

static HFONT font(int size, int weight) {
    return CreateFontW(-size, 0, 0, 0, weight, FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS,
                       CLIP_DEFAULT_PRECIS, ANTIALIASED_QUALITY, DEFAULT_PITCH, L"Arial");
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show) {
    (void)prev; (void)show;
    if (!fixture() || !folder_ok(L"Data") || !read_text(SCENE, season, 32)) return 70;
    winter = !wcscmp(season, L"Зима");
    if (!winter && wcscmp(season, L"Весна")) return 71;
    if (!load()) return 72;
    if (*args && wcscmp(args, L"--first") && wcscmp(args, L"--second") && wcscmp(args, L"--verify")) return 64;
    WNDCLASSW cls = {0};
    cls.lpfnWndProc = play;
    cls.hInstance = inst;
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.lpszClassName = L"NekoLantern";
    if (!RegisterClassW(&cls)) return 80;
    heading = font(26, FW_BOLD);
    body = font(16, FW_NORMAL);
    RECT bounds = {0, 0, W, H};
    DWORD style = WS_CAPTION | WS_SYSMENU;
    AdjustWindowRect(&bounds, style, FALSE);
    HWND win = CreateWindowW(cls.lpszClassName, NAME, style, 100, 54, bounds.right - bounds.left,
                             bounds.bottom - bounds.top, NULL, NULL, inst, NULL);
    if (!win || !heading || !body) return 81;
    caption(win);
    if (*args) {
        if (!wcscmp(args, L"--first")) {
            if (saved) return 91;
            SendMessageW(win, WM_KEYDOWN, VK_RIGHT, 0);
            SendMessageW(win, WM_KEYDOWN, VK_RIGHT, 0);
            SendMessageW(win, WM_KEYDOWN, 'S', 0);
        } else if (!wcscmp(args, L"--second")) {
            if (!saved || room != 1 || step != 2) return 92;
            SendMessageW(win, WM_KEYDOWN, VK_RETURN, 0);
            for (int i = 0; i < 3; ++i) SendMessageW(win, WM_KEYDOWN, VK_RIGHT, 0);
            SendMessageW(win, WM_KEYDOWN, 'S', 0);
        }
        HDC dc = CreateCompatibleDC(NULL);
        HBITMAP image = CreateBitmap(W, H, 1, 32, NULL);
        HGDIOBJ old = SelectObject(dc, image);
        BOOL ok = saved && old && draw(dc);
        SelectObject(dc, old);
        DeleteObject(image);
        DeleteDC(dc);
        DestroyWindow(win);
        return ok ? 0 : 93;
    }
    ShowWindow(win, SW_SHOW);
    UpdateWindow(win);
    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    DeleteObject(heading);
    DeleteObject(body);
    return painted ? 0 : 94;
}
