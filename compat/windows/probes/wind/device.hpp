#pragma once
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <span>
#include <stdexcept>
#include <string>
#include "scene.hpp"

namespace wind {
using Microsoft::WRL::ComPtr;
enum class Target { system, warp, nvidia };

inline void check(HRESULT result, const char* operation) {
    if (FAILED(result)) {
        char code[20]{};
        std::snprintf(code, sizeof(code), " 0x%08lx", static_cast<ULONG>(result));
        throw std::runtime_error(std::string(operation) + code);
    }
}

struct Adapter {
    std::wstring name;
    unsigned vendor = 0, device = 0, feature = 0;
    bool software = false;
    LARGE_INTEGER driver{};
};

struct Frame {
    unsigned width, height;
    std::vector<unsigned char> rgb;

    Frame(unsigned w, unsigned h) : width(w), height(h), rgb(static_cast<size_t>(w) * h * 3) {}

    void unpack(const void* bgra, size_t pitch) {
        const auto* src = static_cast<const unsigned char*>(bgra);
        auto* dst = rgb.data();
        if (!src || pitch < 4ULL * width) throw std::runtime_error("invalid pixel buffer");
        for (unsigned y = 0; y < height; ++y) {
            for (unsigned x = 0; x < width; ++x) {
                const auto* pixel = src + y * pitch + 4ULL * x;
                *dst++ = pixel[2];
                *dst++ = pixel[1];
                *dst++ = pixel[0];
            }
        }
    }
};

inline constexpr unsigned vertexBytes = 8192 * sizeof(Vertex);
inline unsigned bytes(std::span<const Vertex> vertices) {
    if (vertices.empty() || vertices.size() % 3 || vertices.size_bytes() > vertexBytes)
        throw std::runtime_error("invalid triangle count");
    return static_cast<unsigned>(vertices.size_bytes());
}
} // namespace wind

#if WIND_API == 9
#include "nine.hpp"
#elif WIND_API == 11 || WIND_API == 12
#include <dxgi1_4.h>
#include <vertex.inc>
#include <pixel.inc>

namespace wind {
constexpr auto colorFormat = DXGI_FORMAT_B8G8R8A8_UNORM;
constexpr auto depthFormat = DXGI_FORMAT_D16_UNORM;
inline DXGI_SWAP_CHAIN_DESC1 descriptor(unsigned w, unsigned h) {
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width = w;
    desc.Height = h;
    desc.Format = colorFormat;
    desc.SampleDesc.Count = 1;
    desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.BufferCount = 2;
    desc.Scaling = DXGI_SCALING_STRETCH;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
    desc.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
    return desc;
}

inline Adapter identify(IDXGIAdapter1* adapter, unsigned feature) {
    DXGI_ADAPTER_DESC1 desc{};
    check(adapter->GetDesc1(&desc), "GetDesc1");
    Adapter out{desc.Description, desc.VendorId, desc.DeviceId, feature,
                (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) != 0};
    LARGE_INTEGER v{};
    if (SUCCEEDED(adapter->CheckInterfaceSupport(__uuidof(IDXGIDevice), &v))) out.driver = v;
    return out;
}

inline ComPtr<IDXGIFactory4> factory() {
    ComPtr<IDXGIFactory4> result;
    check(CreateDXGIFactory1(IID_PPV_ARGS(&result)), "CreateDXGIFactory1");
    return result;
}

inline ComPtr<IDXGIAdapter1> choose(IDXGIFactory4* dx, Target requested) {
    ComPtr<IDXGIAdapter1> candidate;
    if (requested == Target::warp) check(dx->EnumWarpAdapter(IID_PPV_ARGS(&candidate)), "EnumWarpAdapter");
    else if (requested == Target::nvidia) {
        for (UINT i = 0; ; ++i) {
            const auto result = dx->EnumAdapters1(i, candidate.ReleaseAndGetAddressOf());
            if (result == DXGI_ERROR_NOT_FOUND) throw std::runtime_error("NVIDIA adapter unavailable");
            check(result, "EnumAdapters1");
            const auto id = identify(candidate.Get(), 0);
            if (!id.software && id.vendor == 0x10de) break;
        }
    } else check(dx->EnumAdapters1(0, &candidate), "EnumAdapters1");
    return candidate;
}
} // namespace wind

#if WIND_API == 11
#include "eleven.hpp"
#else
#include "twelve.hpp"
#endif
#else
#error Missing Direct3D API
#endif
