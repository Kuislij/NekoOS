#pragma once
#include <d3d12.h>

namespace wind {
class Device {
    using Memory = ComPtr<ID3D12Resource>;
    using Heap = ComPtr<ID3D12DescriptorHeap>;
    ComPtr<ID3D12Device> gpu;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<IDXGISwapChain3> chain;
    ComPtr<ID3D12CommandAllocator> commands;
    ComPtr<ID3D12GraphicsCommandList> list;
    ComPtr<ID3D12Fence> fence;
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pipeline;
    Heap targets, depthView, image;
    Memory back[2], depth, tile, buffer;
    UINT64 serial = 0;
    UINT stride = 0;
    D3D12_VIEWPORT viewport{};
    D3D12_RECT rect{};

    Heap descriptors(D3D12_DESCRIPTOR_HEAP_TYPE type, UINT count) {
        D3D12_DESCRIPTOR_HEAP_DESC desc{};
        desc.Type = type;
        desc.NumDescriptors = count;
        if (type == D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV)
            desc.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        Heap result;
        check(gpu->CreateDescriptorHeap(&desc, IID_PPV_ARGS(&result)), "CreateDescriptorHeap");
        return result;
    }

    Memory allocate(const D3D12_RESOURCE_DESC& desc, D3D12_HEAP_TYPE heap, D3D12_RESOURCE_STATES state,
                    const D3D12_CLEAR_VALUE* clear = nullptr) {
        D3D12_HEAP_PROPERTIES properties{};
        properties.Type = heap;
        properties.CreationNodeMask = properties.VisibleNodeMask = 1;
        Memory result;
        check(gpu->CreateCommittedResource(&properties, D3D12_HEAP_FLAG_NONE, &desc, state, clear,
                                           IID_PPV_ARGS(&result)), "CreateCommittedResource");
        return result;
    }

    Memory linear(UINT64 size, bool read = false) {
        D3D12_RESOURCE_DESC desc{};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        desc.Width = size;
        desc.Height = desc.SampleDesc.Count = 1;
        desc.DepthOrArraySize = desc.MipLevels = 1;
        desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        return read ? allocate(desc, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST)
                    : allocate(desc, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    }

    static D3D12_RESOURCE_DESC surface(unsigned w, unsigned h, DXGI_FORMAT format) {
        D3D12_RESOURCE_DESC d{};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        d.Width = w;
        d.Height = h;
        d.SampleDesc.Count = 1;
        d.DepthOrArraySize = d.MipLevels = 1;
        d.Format = format;
        return d;
    }

    void transition(ID3D12Resource* resource, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition = {resource, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
        list->ResourceBarrier(1, &b);
    }

    // One submission at a time for deterministic reuse of the allocator and upload buffer.
    void submit() {
        check(list->Close(), "Close command list");
        ID3D12CommandList* batch[] = {list.Get()};
        queue->ExecuteCommandLists(1, batch);
        check(queue->Signal(fence.Get(), ++serial), "Signal fence");
        if (fence->GetCompletedValue() < serial) {
            HANDLE done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
            if (!done) throw std::runtime_error("CreateEvent");
            const auto hr = fence->SetEventOnCompletion(serial, done);
            const auto result = SUCCEEDED(hr) ? WaitForSingleObject(done, 20000) : WAIT_FAILED;
            CloseHandle(done);
            check(hr, "SetEventOnCompletion");
            if (result != WAIT_OBJECT_0) throw std::runtime_error("D3D12 fence timeout");
        }
        check(gpu->GetDeviceRemovedReason(), "D3D12 queue");
    }

    static D3D12_TEXTURE_COPY_LOCATION textureAt(ID3D12Resource* texture) {
        D3D12_TEXTURE_COPY_LOCATION loc{};
        loc.pResource = texture;
        loc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        loc.SubresourceIndex = 0;
        return loc;
    }

    static D3D12_TEXTURE_COPY_LOCATION bufferAt(ID3D12Resource* buf,
                                                const D3D12_PLACED_SUBRESOURCE_FOOTPRINT& fp) {
        D3D12_TEXTURE_COPY_LOCATION loc{};
        loc.pResource = buf;
        loc.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        loc.PlacedFootprint = fp;
        return loc;
    }

    void upload() {
        const auto desc = surface(4, 4, colorFormat);
        tile = allocate(desc, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_COPY_DEST);
        D3D12_PLACED_SUBRESOURCE_FOOTPRINT fp{};
        UINT64 size{};
        gpu->GetCopyableFootprints(&desc, 0, 1, 0, &fp, nullptr, nullptr, &size);
        const auto temp = linear(size);
        void* ptr{};
        const D3D12_RANGE empty{};
        check(temp->Map(0, &empty, &ptr), "Map texture");
        for (UINT y = 0; y < 4; ++y)
            std::memcpy(static_cast<char*>(ptr) + fp.Offset + y * fp.Footprint.RowPitch, atlas.data() + 4 * y, 16);
        temp->Unmap(0, nullptr);
        auto dst = textureAt(tile.Get());
        auto src = bufferAt(temp.Get(), fp);
        list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        transition(tile.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        submit();
        image = descriptors(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 1);
        gpu->CreateShaderResourceView(tile.Get(), nullptr, image->GetCPUDescriptorHandleForHeapStart());
    }

    D3D12_CPU_DESCRIPTOR_HANDLE view(UINT index) const {
        auto handle = targets->GetCPUDescriptorHandleForHeapStart();
        handle.ptr += static_cast<SIZE_T>(index) * stride;
        return handle;
    }

    void buffers(unsigned w, unsigned h) {
        viewport = {0, 0, static_cast<float>(w), static_cast<float>(h), 0, 1};
        rect = {0, 0, static_cast<LONG>(w), static_cast<LONG>(h)};
        for (UINT i = 0; i < 2; ++i) {
            check(chain->GetBuffer(i, IID_PPV_ARGS(&back[i])), "GetBuffer");
            gpu->CreateRenderTargetView(back[i].Get(), nullptr, view(i));
        }
        auto desc = surface(w, h, depthFormat);
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
        D3D12_CLEAR_VALUE clear{};
        clear.Format = depthFormat;
        clear.DepthStencil = {1, 0};
        depth = allocate(desc, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_DEPTH_WRITE, &clear);
        gpu->CreateDepthStencilView(depth.Get(), nullptr, depthView->GetCPUDescriptorHandleForHeapStart());
    }

    void setupPipeline() {
        D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
        D3D12_ROOT_PARAMETER param{};
        param.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        param.DescriptorTable = {1, &range};
        param.ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
        D3D12_STATIC_SAMPLER_DESC sampler{};
        sampler.Filter = D3D12_FILTER_MIN_MAG_MIP_POINT;
        sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
        sampler.MaxAnisotropy = 1;
        sampler.ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER;
        sampler.ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
        D3D12_ROOT_SIGNATURE_DESC signature{1, &param, 1, &sampler,
                                              D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT};
        ComPtr<ID3DBlob> binary, error;
        check(D3D12SerializeRootSignature(&signature, D3D_ROOT_SIGNATURE_VERSION_1, &binary, &error),
              "Serialize root signature");
        check(gpu->CreateRootSignature(0, binary->GetBufferPointer(), binary->GetBufferSize(), IID_PPV_ARGS(&root)),
              "CreateRootSignature");
        const D3D12_INPUT_ELEMENT_DESC attributes[] = {
            {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, 0},
            {"COLOR", 0, DXGI_FORMAT_R8G8B8A8_UNORM, 0, 16, D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, 0},
            {"TEXCOORD", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 20, D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, 0}
        };
        D3D12_GRAPHICS_PIPELINE_STATE_DESC state{};
        state.pRootSignature = root.Get();
        state.InputLayout = {attributes, 3};
        state.VS = {vShader, sizeof(vShader)};
        state.PS = {pShader, sizeof(pShader)};
        state.SampleMask = UINT_MAX;
        state.SampleDesc.Count = 1;
        state.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
        state.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
        state.RasterizerState.DepthClipEnable = TRUE;
        auto& rt = state.BlendState.RenderTarget[0];
        rt.BlendEnable = TRUE;
        rt.SrcBlend = D3D12_BLEND_SRC_ALPHA;
        rt.DestBlend = D3D12_BLEND_INV_SRC_ALPHA;
        rt.BlendOp = rt.BlendOpAlpha = D3D12_BLEND_OP_ADD;
        rt.SrcBlendAlpha = D3D12_BLEND_ONE;
        rt.DestBlendAlpha = D3D12_BLEND_ZERO;
        rt.LogicOp = D3D12_LOGIC_OP_NOOP;
        rt.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
        auto& z = state.DepthStencilState;
        z.DepthEnable = TRUE;
        z.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL;
        z.DepthFunc = D3D12_COMPARISON_FUNC_LESS_EQUAL;
        z.FrontFace = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP,
                       D3D12_STENCIL_OP_KEEP, D3D12_COMPARISON_FUNC_ALWAYS};
        z.BackFace = z.FrontFace;
        state.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
        state.NumRenderTargets = 1;
        state.RTVFormats[0] = colorFormat;
        state.DSVFormat = depthFormat;
        check(gpu->CreateGraphicsPipelineState(&state, IID_PPV_ARGS(&pipeline)), "CreateGraphicsPipelineState");
    }

    void readFrame(ID3D12Resource* target, Frame& capture) {
        const auto desc = target->GetDesc();
        D3D12_PLACED_SUBRESOURCE_FOOTPRINT fp{};
        UINT64 size{};
        gpu->GetCopyableFootprints(&desc, 0, 1, 0, &fp, nullptr, nullptr, &size);
        if (!size || size > SIZE_MAX || fp.Footprint.Width != capture.width ||
            fp.Footprint.Height != capture.height) throw std::runtime_error("invalid D3D12 footprint");
        auto copy = linear(size, true);
        transition(target, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
        const auto dst = bufferAt(copy.Get(), fp);
        const auto src = textureAt(target);
        list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        transition(target, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_PRESENT);
        submit();
        void* ptr{};
        const D3D12_RANGE read{static_cast<SIZE_T>(fp.Offset), static_cast<SIZE_T>(size)};
        check(copy->Map(0, &read, &ptr), "Map readback");
        capture.unpack(static_cast<char*>(ptr) + fp.Offset, fp.Footprint.RowPitch);
        const D3D12_RANGE empty{};
        copy->Unmap(0, &empty);
    }

public:
    Adapter info;

    Device(HWND window, unsigned w, unsigned h, Target requested) {
        const auto dx = factory();
        const auto adapter = choose(dx.Get(), requested);
        constexpr auto level = D3D_FEATURE_LEVEL_11_0;
        check(D3D12CreateDevice(adapter.Get(), level, IID_PPV_ARGS(&gpu)), "D3D12CreateDevice");
        info = identify(adapter.Get(), level);
        D3D12_COMMAND_QUEUE_DESC q{};
        q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        check(gpu->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)), "CreateCommandQueue");
        check(gpu->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)), "CreateFence");
        check(gpu->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&commands)), "CreateCommandAllocator");
        check(gpu->CreateCommandList(0, q.Type, commands.Get(), nullptr, IID_PPV_ARGS(&list)), "CreateCommandList");
        const auto desc = descriptor(w, h);
        ComPtr<IDXGISwapChain1> swap;
        check(dx->CreateSwapChainForHwnd(queue.Get(), window, &desc, nullptr, nullptr, &swap), "CreateSwapChainForHwnd");
        check(swap.As(&chain), "IDXGISwapChain3");
        check(dx->MakeWindowAssociation(window, DXGI_MWA_NO_ALT_ENTER), "MakeWindowAssociation");
        targets = descriptors(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 2);
        depthView = descriptors(D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 1);
        stride = gpu->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
        buffer = linear(vertexBytes);
        setupPipeline();
        upload();
        buffers(w, h);
    }

    void resize(unsigned w, unsigned h) {
        for (auto& b : back) b.Reset();
        depth.Reset();
        check(chain->ResizeBuffers(2, w, h, colorFormat, 0), "ResizeBuffers");
        buffers(w, h);
    }

    HRESULT render(std::span<const Vertex> vertices, Frame* capture) {
        const unsigned length = bytes(vertices);
        void* ptr{};
        const D3D12_RANGE empty{};
        check(buffer->Map(0, &empty, &ptr), "Map vertices");
        std::memcpy(ptr, vertices.data(), length);
        const D3D12_RANGE written{0, length};
        buffer->Unmap(0, &written);
        const UINT index = chain->GetCurrentBackBufferIndex();
        if (index >= 2) throw std::runtime_error("unexpected frame index");
        auto* frame = back[index].Get();
        check(commands->Reset(), "Reset commands");
        check(list->Reset(commands.Get(), pipeline.Get()), "Reset list");
        list->SetGraphicsRootSignature(root.Get());
        list->SetDescriptorHeaps(1, image.GetAddressOf());
        list->SetGraphicsRootDescriptorTable(0, image->GetGPUDescriptorHandleForHeapStart());
        list->RSSetViewports(1, &viewport);
        list->RSSetScissorRects(1, &rect);
        transition(frame, D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET);
        const auto color = view(index);
        const auto z = depthView->GetCPUDescriptorHandleForHeapStart();
        list->OMSetRenderTargets(1, &color, FALSE, &z);
        constexpr float night[] = {8.f / 255, 12.f / 255, 32.f / 255, 1};
        list->ClearRenderTargetView(color, night, 0, nullptr);
        list->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH, 1, 0, 0, nullptr);
        list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        const D3D12_VERTEX_BUFFER_VIEW vb{buffer->GetGPUVirtualAddress(), length, sizeof(Vertex)};
        list->IASetVertexBuffers(0, 1, &vb);
        list->DrawInstanced(static_cast<UINT>(vertices.size()), 1, 0, 0);
        if (capture) readFrame(frame, *capture);
        else {
            transition(frame, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_PRESENT);
            submit();
        }
        const auto status = chain->Present(0, 0);
        check(status, "Present");
        return status;
    }
};
} // namespace wind
