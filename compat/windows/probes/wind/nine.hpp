#pragma once
#include <d3d9.h>

namespace wind {
class Device {
    ComPtr<IDirect3D9> api;
    ComPtr<IDirect3DDevice9> gpu;
    ComPtr<IDirect3DTexture9> texture;
    D3DPRESENT_PARAMETERS setup{};

    void configure() {
        check(gpu->SetFVF(D3DFVF_XYZRHW | D3DFVF_DIFFUSE | D3DFVF_TEX1), "SetFVF");
        check(gpu->SetRenderState(D3DRS_ZENABLE, D3DZB_TRUE), "ZENABLE");
        check(gpu->SetRenderState(D3DRS_ZWRITEENABLE, TRUE), "ZWRITEENABLE");
        check(gpu->SetRenderState(D3DRS_ZFUNC, D3DCMP_LESSEQUAL), "ZFUNC");
        check(gpu->SetRenderState(D3DRS_CULLMODE, D3DCULL_NONE), "CULLMODE");
        check(gpu->SetRenderState(D3DRS_LIGHTING, FALSE), "LIGHTING");
        check(gpu->SetRenderState(D3DRS_ALPHABLENDENABLE, TRUE), "ALPHABLENDENABLE");
        check(gpu->SetRenderState(D3DRS_SRCBLEND, D3DBLEND_SRCALPHA), "SRCBLEND");
        check(gpu->SetRenderState(D3DRS_DESTBLEND, D3DBLEND_INVSRCALPHA), "DESTBLEND");
        check(gpu->SetTextureStageState(0, D3DTSS_COLOROP, D3DTOP_MODULATE), "COLOROP");
        check(gpu->SetTextureStageState(0, D3DTSS_COLORARG1, D3DTA_TEXTURE), "COLORARG1");
        check(gpu->SetTextureStageState(0, D3DTSS_COLORARG2, D3DTA_DIFFUSE), "COLORARG2");
        check(gpu->SetTextureStageState(0, D3DTSS_ALPHAOP, D3DTOP_MODULATE), "ALPHAOP");
        check(gpu->SetTextureStageState(0, D3DTSS_ALPHAARG1, D3DTA_TEXTURE), "ALPHAARG1");
        check(gpu->SetTextureStageState(0, D3DTSS_ALPHAARG2, D3DTA_DIFFUSE), "ALPHAARG2");
        check(gpu->SetSamplerState(0, D3DSAMP_MINFILTER, D3DTEXF_POINT), "MINFILTER");
        check(gpu->SetSamplerState(0, D3DSAMP_MAGFILTER, D3DTEXF_POINT), "MAGFILTER");
        check(gpu->SetTexture(0, texture.Get()), "SetTexture");
    }

public:
    Adapter info;

    Device(HWND window, unsigned w, unsigned h, Target requested) {
        if (requested != Target::system) throw std::runtime_error("D3D9 reference requires default HAL");
        api.Attach(Direct3DCreate9(D3D_SDK_VERSION));
        if (!api) throw std::runtime_error("Direct3DCreate9");
        D3DCAPS9 caps{};
        check(api->GetDeviceCaps(D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, &caps), "D3D9 HAL unavailable");
        if (!(caps.DevCaps & D3DDEVCAPS_HWTRANSFORMANDLIGHT))
            throw std::runtime_error("D3D9 vertex processing unavailable");
        D3DADAPTER_IDENTIFIER9 id{};
        check(api->GetAdapterIdentifier(D3DADAPTER_DEFAULT, 0, &id), "GetAdapterIdentifier");
        wchar_t name[512]{};
        if (!MultiByteToWideChar(CP_ACP, 0, id.Description, -1, name, 512))
            throw std::runtime_error("GetAdapterIdentifier encoding");
        info = {name, id.VendorId, id.DeviceId, 0, false, id.DriverVersion};
        setup.Windowed = TRUE;
        setup.hDeviceWindow = window;
        setup.SwapEffect = D3DSWAPEFFECT_DISCARD;
        setup.BackBufferFormat = D3DFMT_X8R8G8B8;
        setup.BackBufferWidth = w;
        setup.BackBufferHeight = h;
        setup.BackBufferCount = 1;
        setup.EnableAutoDepthStencil = TRUE;
        setup.AutoDepthStencilFormat = D3DFMT_D16;
        setup.PresentationInterval = D3DPRESENT_INTERVAL_IMMEDIATE;
        check(api->CreateDevice(D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, window,
                                D3DCREATE_HARDWARE_VERTEXPROCESSING | D3DCREATE_FPU_PRESERVE,
                                &setup, &gpu), "CreateDevice HAL");
        check(gpu->CreateTexture(4, 4, 1, 0, D3DFMT_A8R8G8B8, D3DPOOL_MANAGED,
                                 &texture, nullptr), "CreateTexture");
        D3DLOCKED_RECT lock{};
        check(texture->LockRect(0, &lock, nullptr, 0), "Lock texture");
        for (int y = 0; y < 4; ++y)
            std::memcpy(static_cast<char*>(lock.pBits) + y * lock.Pitch, atlas.data() + y * 4, 16);
        check(texture->UnlockRect(0), "Unlock texture");
        configure();
    }

    void resize(unsigned w, unsigned h) {
        setup.BackBufferWidth = w;
        setup.BackBufferHeight = h;
        check(gpu->Reset(&setup), "Reset");
        configure();
    }

    HRESULT render(std::span<const Vertex> vertices, Frame* capture) {
        bytes(vertices);
        check(gpu->Clear(0, nullptr, D3DCLEAR_TARGET | D3DCLEAR_ZBUFFER, 0xff080c20, 1, 0), "Clear");
        check(gpu->BeginScene(), "BeginScene");
        const auto hr = gpu->DrawPrimitiveUP(D3DPT_TRIANGLELIST, static_cast<UINT>(vertices.size() / 3),
                                              vertices.data(), sizeof(Vertex));
        check(gpu->EndScene(), "EndScene");
        check(hr, "DrawPrimitiveUP");
        if (capture) {
            ComPtr<IDirect3DSurface9> target, copy;
            check(gpu->GetRenderTarget(0, &target), "GetRenderTarget");
            check(gpu->CreateOffscreenPlainSurface(capture->width, capture->height, setup.BackBufferFormat,
                                                    D3DPOOL_SYSTEMMEM, &copy, nullptr), "CreateOffscreenPlainSurface");
            check(gpu->GetRenderTargetData(target.Get(), copy.Get()), "GetRenderTargetData");
            D3DLOCKED_RECT read{};
            check(copy->LockRect(&read, nullptr, D3DLOCK_READONLY), "Lock frame");
            if (read.Pitch <= 0) throw std::runtime_error("invalid D3D9 stride");
            capture->unpack(read.pBits, static_cast<size_t>(read.Pitch));
            check(copy->UnlockRect(), "Unlock frame");
        }
        const auto status = gpu->Present(nullptr, nullptr, nullptr, nullptr);
        check(status, "Present");
        return status;
    }
};
} // namespace wind
