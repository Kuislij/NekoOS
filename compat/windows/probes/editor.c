/* A real Unicode EDIT control. The same window procedures serve both the UI and the test. */
#include "fixture.h"
#ifdef SECOND_BUILD
#define PAD_TITLE L"NekoPad 1.1"
#else
#define PAD_TITLE L"NekoPad 1.0"
#endif

enum { OPEN_DOC = 101, SAVE_DOC, EDIT_DOC };
static HWND edit;
static BOOL loaded, saved;

static LRESULT CALLBACK editor_proc(HWND win, UINT message, WPARAM w, LPARAM l) {
    switch (message) {
    case WM_CREATE: {
        edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP |
                 ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL, 16, 18, 580, 186, win, (HMENU)EDIT_DOC, NULL, NULL);
        HWND open = CreateWindowW(L"BUTTON", L"Открыть", WS_CHILD | WS_VISIBLE | WS_TABSTOP,
                                 315, 223, 130, 32, win, (HMENU)OPEN_DOC, NULL, NULL);
        HWND save = CreateWindowW(L"BUTTON", L"Сохранить", WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
                                 465, 223, 130, 32, win, (HMENU)SAVE_DOC, NULL, NULL);
        if (!edit || !open || !save) return -1;
        SendMessageW(edit, EM_SETLIMITTEXT, 1023, 0);
        SendMessageW(edit, WM_SETFONT, (WPARAM)GetStockObject(DEFAULT_GUI_FONT), TRUE);
        return 0;
    }
    case WM_COMMAND: {
        wchar_t value[1024] = {0};
        if (LOWORD(w) == OPEN_DOC) {
            loaded = read_text(DOCUMENT, value, 1024) && SetWindowTextW(edit, value);
            SetWindowTextW(win, loaded ? PAD_TITLE L" · Тест 01.txt" : PAD_TITLE L" · Ошибка открытия");
        } else if (LOWORD(w) == SAVE_DOC) {
            GetWindowTextW(edit, value, 1024);
            saved = loaded && write_text(DOCUMENT, value, TRUNCATE_EXISTING);
            SetWindowTextW(win, saved ? PAD_TITLE L" · Сохранено" : PAD_TITLE L" · Ошибка записи");
        }
        return 0;
    }
    case WM_DESTROY: PostQuitMessage(0); return 0;
    default: return DefWindowProcW(win, message, w, l);
    }
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show) {
    (void)prev; (void)show;
    if (!fixture() || !folder_ok(L"Мои проекты")) return 70;
    BOOL writing = wcscmp(args, L"--save") == 0;
    BOOL reading = wcscmp(args, L"--verify") == 0;
    if (*args && !writing && !reading) return 64;
    WNDCLASSW cls = {0};
    cls.lpfnWndProc = editor_proc;
    cls.hInstance = inst;
    cls.hCursor = LoadCursorW(NULL, IDC_ARROW);
    cls.hbrBackground = (HBRUSH)(COLOR_BTNFACE + 1);
    cls.lpszClassName = L"NekoQaEditor";
    if (!RegisterClassW(&cls)) return 80;
    HWND win = CreateWindowW(cls.lpszClassName, PAD_TITLE, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU,
                             CW_USEDEFAULT, CW_USEDEFAULT, 636, 310, NULL, NULL, inst, NULL);
    if (!win) return 81;
    SendMessageW(win, WM_COMMAND, OPEN_DOC, 0);
    if (!loaded) return 82;
    if (reading || writing) {
        wchar_t text[1024] = {0};
        if (!GetWindowTextW(edit, text, 1024) || wcscmp(text, writing ? ORIGINAL : EDITED)) return 83;
        if (writing) {
            if (!SendMessageW(edit, WM_SETTEXT, 0, (LPARAM)EDITED)) return 84;
            SendMessageW(win, WM_COMMAND, SAVE_DOC, 0);
            if (!saved) return 85;
        }
        DestroyWindow(win);
        return 0;
    }
    ShowWindow(win, SW_SHOW);
    UpdateWindow(win);
    MSG message;
    while (GetMessageW(&message, NULL, 0, 0) > 0) {
        if (!IsDialogMessageW(win, &message)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    return 0;
}
