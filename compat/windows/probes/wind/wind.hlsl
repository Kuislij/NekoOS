// Compiled once for both D3D11 and D3D12. No external shaders or runtime compiler.
struct Input {
    float3 pos : POSITION;
    float4 color : COLOR0;
    float2 uv : TEXCOORD0;
};
struct Output {
    float4 pos : SV_POSITION;
    float4 color : COLOR0;
    float2 uv : TEXCOORD0;
};
Output vertex(Input v) {
    Output o;
    o.pos = float4(v.pos, 1);
    // Vertex memory uses the byte order of D3DCOLOR on little-endian Windows.
    o.color = v.color.bgra;
    o.uv = v.uv;
    return o;
}

Texture2D atlas : register(t0);
SamplerState nearest : register(s0);
float4 pixel(Output v) : SV_TARGET {
    return v.color * atlas.Sample(nearest, v.uv);
}
