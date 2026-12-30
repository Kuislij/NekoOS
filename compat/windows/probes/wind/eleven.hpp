#pragma once
#include <d3d11.h>

namespace wind {
class Device {
    ComPtr<ID3D11Device> gpu;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<IDXGISwapChain1> chain;
    ComPtr<ID3D11Texture2D> back;
    ComPtr<ID3D11RenderTargetView> target;
    ComPtr<ID3D11DepthStencilView> depth;
    ComPtr<ID3D11Buffer> buffer;
    ComPtr<ID3D11VertexShader> vs;
    ComPtr<ID3D11PixelShader> ps;
    ComPtr<ID3D11InputLayout> layout;
    ComPtr<ID3D11SamplerState> sampler;
    ComPtr<ID3D11ShaderResourceView> tile;
    ComPtr<ID3D11RasterizerState> raster;
    ComPtr<ID3D11DepthStencilState> test;
    ComPtr<ID3D11BlendState> blend;

    void targets(unsigned w, unsigned h) {
        check(chain->GetBuffer(0, IID_PPV_ARGS(&back)), "GetBuffer");
        check(gpu->CreateRenderTargetView(back.Get(), nullptr, &target), "CreateRenderTargetView");
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width = w;
        desc.Height = h;
        desc.ArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
        desc.Format = depthFormat;
        desc.BindFlags = D3D11_BIND_DEPTH_STENCIL;
        ComPtr<ID3D11Texture2D> z;
        check(gpu->CreateTexture2D(&desc, nullptr, &z), "CreateDepth");
        check(gpu->CreateDepthStencilView(z.Get(), nullptr, &depth), "CreateDepthStencilView");
        const D3D11_VIEWPORT viewport{0, 0, static_cast<float>(w), static_cast<float>(h), 0, 1};
        context->RSSetViewports(1, &viewport);
    }

    void pipeline() {
        check(gpu->CreateVertexShader(vShader, sizeof(vShader), nullptr, &vs), "Vertex shader");
        check(gpu->CreatePixelShader(pShader, sizeof(pShader), nullptr, &ps), "Pixel shader");
        const D3D11_INPUT_ELEMENT_DESC attributes[] = {
            {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
            {"COLOR", 0, DXGI_FORMAT_R8G8B8A8_UNORM, 0, 16, D3D11_INPUT_PER_VERTEX_DATA, 0},
            {"TEXCOORD", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 20, D3D11_INPUT_PER_VERTEX_DATA, 0}
        };
        check(gpu->CreateInputLayout(attributes, 3, vShader, sizeof(vShader), &layout), "Input layout");
        D3D11_BUFFER_DESC b{};
        b.ByteWidth = vertexBytes;
        b.Usage = D3D11_USAGE_DYNAMIC;
        b.BindFlags = D3D11_BIND_VERTEX_BUFFER;
        b.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
        check(gpu->CreateBuffer(&b, nullptr, &buffer), "Vertex buffer");

        D3D11_TEXTURE2D_DESC image{};
        image.Width = image.Height = 4;
        image.ArraySize = image.MipLevels = image.SampleDesc.Count = 1;
        image.Format = colorFormat;
        image.Usage = D3D11_USAGE_IMMUTABLE;
        image.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        const D3D11_SUBRESOURCE_DATA data{atlas.data(), 16, 64};
        ComPtr<ID3D11Texture2D> texture;
        check(gpu->CreateTexture2D(&image, &data, &texture), "CreateTexture2D");
        check(gpu->CreateShaderResourceView(texture.Get(), nullptr, &tile), "CreateShaderResourceView");
        D3D11_SAMPLER_DESC s{};
        s.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
        s.AddressU = s.AddressV = s.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
        s.ComparisonFunc = D3D11_COMPARISON_NEVER;
        s.MaxAnisotropy = 1;
        check(gpu->CreateSamplerState(&s, &sampler), "CreateSamplerState");

        D3D11_RASTERIZER_DESC r{};
        r.FillMode = D3D11_FILL_SOLID;
        r.CullMode = D3D11_CULL_NONE;
        r.DepthClipEnable = TRUE;
        check(gpu->CreateRasterizerState(&r, &raster), "CreateRasterizerState");
        CD3D11_DEPTH_STENCIL_DESC d(D3D11_DEFAULT);
        d.DepthFunc = D3D11_COMPARISON_LESS_EQUAL;
        check(gpu->CreateDepthStencilState(&d, &test), "CreateDepthStencilState");
        CD3D11_BLEND_DESC blendDesc(D3D11_DEFAULT);
        auto& rt = blendDesc.RenderTarget[0];
        rt.BlendEnable = TRUE;
        rt.SrcBlend = D3D11_BLEND_SRC_ALPHA;
        rt.DestBlend = D3D11_BLEND_INV_SRC_ALPHA;
        check(gpu->CreateBlendState(&blendDesc, &blend), "CreateBlendState");
        const UINT stride = sizeof(Vertex), offset = 0;
        context->IASetVertexBuffers(0, 1, buffer.GetAddressOf(), &stride, &offset);
        context->IASetInputLayout(layout.Get());
        context->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        context->VSSetShader(vs.Get(), nullptr, 0);
        context->PSSetShader(ps.Get(), nullptr, 0);
        context->PSSetShaderResources(0, 1, tile.GetAddressOf());
        context->PSSetSamplers(0, 1, sampler.GetAddressOf());
        context->RSSetState(raster.Get());
        context->OMSetDepthStencilState(test.Get(), 0);
        context->OMSetBlendState(blend.Get(), nullptr, UINT_MAX);
    }

public:
    Adapter info;

    Device(HWND window, unsigned w, unsigned h, Target requested) {
        const auto dx = factory();
        const auto adapter = choose(dx.Get(), requested);
        constexpr D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
        D3D_FEATURE_LEVEL actual{};
        check(D3D11CreateDevice(adapter.Get(), D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0, &level, 1, D3D11_SDK_VERSION,
                                &gpu, &actual, &context), "D3D11CreateDevice");
        info = identify(adapter.Get(), actual);
        const auto desc = descriptor(w, h);
        check(dx->CreateSwapChainForHwnd(gpu.Get(), window, &desc, nullptr, nullptr, &chain), "CreateSwapChainForHwnd");
        check(dx->MakeWindowAssociation(window, DXGI_MWA_NO_ALT_ENTER), "MakeWindowAssociation");
        pipeline();
        targets(w, h);
    }

    void resize(unsigned w, unsigned h) {
        context->OMSetRenderTargets(0, nullptr, nullptr);
        depth.Reset();
        target.Reset();
        back.Reset();
        context->Flush();
        check(chain->ResizeBuffers(2, w, h, colorFormat, 0), "ResizeBuffers");
        targets(w, h);
    }

    HRESULT render(std::span<const Vertex> vertices, Frame* capture) {
        const unsigned length = bytes(vertices);
        D3D11_MAPPED_SUBRESOURCE map{};
        check(context->Map(buffer.Get(), 0, D3D11_MAP_WRITE_DISCARD, 0, &map), "Map vertices");
        std::memcpy(map.pData, vertices.data(), length);
        context->Unmap(buffer.Get(), 0);
        context->OMSetRenderTargets(1, target.GetAddressOf(), depth.Get());
        constexpr float night[] = {8.f / 255, 12.f / 255, 32.f / 255, 1};
        context->ClearRenderTargetView(target.Get(), night);
        context->ClearDepthStencilView(depth.Get(), D3D11_CLEAR_DEPTH, 1, 0);
        context->Draw(static_cast<UINT>(vertices.size()), 0);
        if (capture) {
            D3D11_TEXTURE2D_DESC desc{};
            back->GetDesc(&desc);
            desc.BindFlags = desc.MiscFlags = 0;
            desc.Usage = D3D11_USAGE_STAGING;
            desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            ComPtr<ID3D11Texture2D> copy;
            check(gpu->CreateTexture2D(&desc, nullptr, &copy), "Readback texture");
            context->CopyResource(copy.Get(), back.Get());
            check(context->Map(copy.Get(), 0, D3D11_MAP_READ, 0, &map), "Map frame");
            capture->unpack(map.pData, map.RowPitch);
            context->Unmap(copy.Get(), 0);
        }
        const auto status = chain->Present(0, 0);
        check(status, "Present");
        return status;
    }
};
} // namespace wind
