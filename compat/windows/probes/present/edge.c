/* DXGI resize diagnostic for a private 1280x800 test display. No game assets.
 * Check the output of the presentation path, not just the back buffer. */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#define INITGUID
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <d3d11.h>

#define CHECK(expr) do { HRESULT hr = (expr); if (FAILED(hr)) { \
    fprintf(stderr, "line=%u hr=%08lx\n", __LINE__, (unsigned long)hr); goto cleanup; \
} } while (0)

static void pump(void) {
    MSG msg;
    while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
}

static int sample(HWND window, const RECT *client, COLORREF expected, int round) {
    int matched = 0;
    POINT pos = {0, 0};
    if (!ClientToScreen(window, &pos) || GetForegroundWindow() != window) return -1;
    HDC screen = GetDC(NULL);
    if (!screen) return -1;
    printf("round=%d size=%ldx%ld bands=", round, client->right, client->bottom);
    for (int y = 0; y < 8; ++y) {
        int hits = 0;
        for (int x = 0; x < 5; ++x) {
            COLORREF pixel = GetPixel(screen, pos.x + client->right * (2 * x + 1) / 10,
                                     pos.y + client->bottom * (2 * y + 1) / 16);
            hits += pixel == expected;
        }
        printf("%d", hits);
        matched += hits;
    }
    puts("");
    ReleaseDC(NULL, screen);
    return matched;
}

int main(int argc, char **argv) {
    if (argc != 2 || strcmp(argv[1], "--private-display") || GetSystemMetrics(SM_CXSCREEN) != 1280 ||
        GetSystemMetrics(SM_CYSCREEN) != 800 || GetSystemMetrics(SM_CMONITORS) != 1) return 2;

    static const float colors[][4] = {{1,0,0,1},{0,1,0,1},{0,0,1,1},{0,1,1,1}};
    const DWORD style = WS_OVERLAPPEDWINDOW;
    WNDCLASSA wc = {.hInstance = GetModuleHandleA(NULL), .lpszClassName = "NekoEdge", .lpfnWndProc = DefWindowProcA};
    RECT r = {0, 0, 960, 600};
    if (!RegisterClassA(&wc) || !AdjustWindowRect(&r, style, FALSE)) return 3;
    HWND w = CreateWindowA(wc.lpszClassName, "NekoOS DXGI resize", style | WS_VISIBLE,
                           160 + r.left, 113 + r.top, r.right - r.left, r.bottom - r.top,
                           NULL, NULL, wc.hInstance, NULL);
    if (!w) return 4;
    ShowWindow(w, SW_NORMAL);
    SetForegroundWindow(w);
    SetFocus(w);
    UpdateWindow(w);
    pump();

    int result = 5, misses = 0;
    DXGI_SWAP_CHAIN_DESC desc = {0};
    desc.BufferDesc.Width = 960;
    desc.BufferDesc.Height = 600;
    desc.BufferDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.SampleDesc.Count = 1;
    desc.BufferCount = 2;
    desc.OutputWindow = w;
    desc.Windowed = TRUE;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
    ID3D11Device *gpu = NULL;
    ID3D11DeviceContext *ctx = NULL;
    IDXGISwapChain *chain = NULL;
    ID3D11RenderTargetView *target = NULL;
    ID3D11Texture2D *buffer = NULL;
    CHECK(D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, NULL, 0, D3D11_SDK_VERSION,
                                        &desc, &chain, &gpu, NULL, &ctx));
    for (int k = 0; k < 4; ++k) {
        const float *color = colors[k];
        if (k) CHECK(IDXGISwapChain_SetFullscreenState(chain, k % 2, NULL));
        pump();
        if (!GetClientRect(w, &r) || r.right != (k % 2 ? 1280 : 960) ||
            r.bottom != (k % 2 ? 800 : 600)) goto cleanup;
        if (k) CHECK(IDXGISwapChain_ResizeBuffers(chain, 2, r.right, r.bottom, desc.BufferDesc.Format, 0));
        CHECK(IDXGISwapChain_GetBuffer(chain, 0, &IID_ID3D11Texture2D, (void **)&buffer));
        CHECK(ID3D11Device_CreateRenderTargetView(gpu, (ID3D11Resource *)buffer, NULL, &target));
        ID3D11Texture2D_Release(buffer);
        buffer = NULL;
        for (int i = 0; i < 18; ++i) {
            pump();
            ID3D11DeviceContext_OMSetRenderTargets(ctx, 1, &target, NULL);
            ID3D11DeviceContext_ClearRenderTargetView(ctx, target, color);
            CHECK(IDXGISwapChain_Present(chain, 0, 0));
            Sleep(32);
        }
        int count = sample(w, &r, RGB(color[0] * 255, color[1] * 255, color[2] * 255), k);
        if (count < 0) goto cleanup;
        misses += 40 - count;
        ID3D11DeviceContext_OMSetRenderTargets(ctx, 0, NULL, NULL);
        ID3D11RenderTargetView_Release(target);
        target = NULL;
        ID3D11DeviceContext_Flush(ctx);
    }
    result = misses ? 9 : 0;
cleanup:
    if (buffer) ID3D11Texture2D_Release(buffer);
    if (target) ID3D11RenderTargetView_Release(target);
    if (chain) {
        if (FAILED(IDXGISwapChain_SetFullscreenState(chain, FALSE, NULL))) result = 6;
        IDXGISwapChain_Release(chain);
    }
    if (ctx) ID3D11DeviceContext_Release(ctx);
    if (gpu) ID3D11Device_Release(gpu);
    DestroyWindow(w);
    return result;
}
