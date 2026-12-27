/* Orbit Tiles 1.0. Arrow keys move the marker. Reach the gold square and press S. */
#include "fixture.h"
#define SAVE L"Мои проекты\\Orbit.sav"
#define GOAL L"Orbit Tiles 1.0\n2 1\n"
#define TITLE L"Orbit Tiles 1.0"
enum { COLS = 6, ROWS = 4, TILE = 54, MARGIN = 20 };
static int x, y;
static BOOL saved, rendered, previous;
static const COLORREF marker = RGB(96, 238, 195);

static BOOL board(HDC dc) {
    for (int j = 0; j < ROWS; ++j) {
        for (int i = 0; i < COLS; ++i) {
            int left = MARGIN + i * TILE, top = MARGIN + j * TILE;
            RECT r = {left, top, left + TILE - 4, top + TILE - 4};
            COLORREF color = i == 2 && j == 1 ? RGB(244, 179, 71) : RGB(43, 62, 95);
            if (i == x && j == y) color = marker;
            HBRUSH b = CreateSolidBrush(color);
            if (!b) return FALSE;
            int ok = FillRect(dc, &r, b);
            DeleteObject(b);
            if (!ok) return FALSE;
        }
    }
    SetTextColor(dc, RGB(228, 238, 255));
    SetBkMode(dc, TRANSPARENT);
    const wchar_t *legend = saved ? L"Сохранено · R — начать заново" : L"Стрелки — ход · S — сохранить";
    return TextOutW(dc, MARGIN, 247, legend, (int)wcslen(legend));
}

static LRESULT CALLBACK game_proc(HWND win, UINT msg, WPARAM w, LPARAM l) {
    switch (msg) {
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC dc = BeginPaint(win, &ps);
        rendered = board(dc) && GetPixel(dc, MARGIN + x * TILE + 12, MARGIN + y * TILE + 12) == marker;
        EndPaint(win, &ps);
        return 0;
    }
    case WM_KEYDOWN:
        switch (w) {
        case VK_RIGHT: if (x + 1 < COLS) ++x; break;
        case VK_LEFT: if (x) --x; break;
        case VK_DOWN: if (y + 1 < ROWS) ++y; break;
        case VK_UP: if (y) --y; break;
        case 'R': x = y = 0; saved = FALSE; break;
        case 'S':
            if (x == 2 && y == 1) {
                saved = write_text(SAVE, GOAL, previous ? TRUNCATE_EXISTING : CREATE_NEW);
                if (saved) previous = TRUE;
                SetWindowTextW(win, saved ? TITLE L" · Сохранено" : TITLE L" · Ошибка записи");
            }
            break;
        default: return DefWindowProcW(win, msg, w, l);
        }
        InvalidateRect(win, NULL, TRUE);
        return 0;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    default: return DefWindowProcW(win, msg, w, l);
    }
}

static BOOL render_test(void) {
    HDC dc = CreateCompatibleDC(NULL);
    if (!dc) return FALSE;
    HBITMAP image = CreateBitmap(364, 290, 1, 32, NULL);
    HGDIOBJ old = image ? SelectObject(dc, image) : NULL;
    BOOL ok = old && board(dc) && GetPixel(dc, MARGIN + 2 * TILE + 12, MARGIN + TILE + 12) == marker;
    if (old) SelectObject(dc, old);
    if (image) DeleteObject(image);
    DeleteDC(dc);
    return ok;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show) {
    (void)prev; (void)show;
    if (!fixture()) return 70;
    if (!CreateDirectoryW(L"Мои проекты", NULL) && !folder_ok(L"Мои проекты")) return 71;
    BOOL writing = wcscmp(args, L"--save") == 0;
    BOOL reading = wcscmp(args, L"--verify") == 0;
    if (*args && !writing && !reading) return 64;
    wchar_t result[80];
    if (read_text(SAVE, result, 80)) {
        if (wcscmp(result, GOAL) || writing) return 90;
        x = 2; y = 1; saved = previous = TRUE;
    } else if (reading) return 91;

    WNDCLASSW cls = {0};
    cls.lpfnWndProc = game_proc;
    cls.hInstance = inst;
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.hbrBackground = (HBRUSH)GetStockObject(BLACK_BRUSH);
    cls.lpszClassName = L"NekoQaGame";
    if (!RegisterClassW(&cls)) return 80;
    HWND win = CreateWindowW(cls.lpszClassName, TITLE, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU,
                             CW_USEDEFAULT, CW_USEDEFAULT, 390, 330, NULL, NULL, inst, NULL);
    if (!win) return 81;
    if (writing || reading) {
        if (writing) {
            SendMessageW(win, WM_KEYDOWN, VK_RIGHT, 0);
            SendMessageW(win, WM_KEYDOWN, VK_RIGHT, 0);
            SendMessageW(win, WM_KEYDOWN, VK_DOWN, 0);
            SendMessageW(win, WM_KEYDOWN, 'S', 0);
        }
        BOOL ok = saved && render_test();
        DestroyWindow(win);
        return ok ? 0 : 92;
    }
    ShowWindow(win, SW_SHOW);
    UpdateWindow(win);
    MSG message;
    while (GetMessageW(&message, NULL, 0, 0) > 0) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    return rendered ? 0 : 93;
}
