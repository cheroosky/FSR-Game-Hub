/* A tiny Windows game: turning boxes over a floor in DirectX 11, with a depth buffer. For testing the layer through Proton.
 * Build: x86_64-w64-mingw32-gcc -O2 -o wintest.exe wintest.c -ld3d11 -ldxgi -ld3dcompiler_47 -luuid -lgdi32
 * Run:   wintest.exe SECONDS COST LAYERS    COST is how hard each pixel is to work out, LAYERS how often everything is drawn.
 *        Real games draw a lot of cheap things, so prefer many layers to a high cost. */
#define COBJMACROS
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <stdio.h>
#include <stdlib.h>

static const char code[] =
    "cbuffer C : register(b0) { float t; float cost; float2 pad; };"
    "struct V { float4 p : SV_Position; float3 c : COLOR; float2 u : TEXCOORD; };"
    "V vs(uint i : SV_VertexID, uint n : SV_InstanceID) {"
    "  static const float2 q[6] = { float2(-1,-1), float2(-1,1), float2(1,-1), float2(1,-1), float2(-1,1), float2(1,1) };"
    "  uint f = i / 6; float2 a = q[i % 6]; float3 p = f == 0 ? float3(a, 1) : f == 1 ? float3(a.x, a.y, -1) : f == 2 ? float3(1, a) : f == 3 ? float3(-1, a) : f == 4 ? float3(a.x, 1, a.y) : float3(a.x, -1, a.y);"
    "  p = p * 0.7 + float3((n % 5) * 3.0 - 6.0, 0, (n / 5) * 3.0 + 3.0);"
    "  float s = sin(t), c = cos(t); p.z -= 9; p.xz = float2(p.x * c - p.z * s, p.x * s + p.z * c); p.z += 12;"
    "  V o; o.p = float4(p.x, p.y * 1.6, (p.z - 0.1) * 1.01, p.z); o.c = frac(float3(n * 0.37, f * 0.31, n * 0.11)) * 0.7 + 0.3; o.u = a; return o; }"
    "float4 ps(V v) : SV_Target { float4 x = float4(v.u, v.u.yx); [loop] for (int i = 0; i < (int)cost; i++) x = sin(x.yzwx * 1.7 + x * 0.3);"
    "  float s = (frac(v.u.x * 2) > 0.5) != (frac(v.u.y * 2) > 0.5) ? 1.0 : 0.6; return float4(v.c * s + x.xyz * 0.01, 1); }";

static LRESULT CALLBACK on(HWND w, UINT m, WPARAM a, LPARAM b)
{
    if (m == WM_DESTROY)
        PostQuitMessage(0);
    return DefWindowProcA(w, m, a, b);
}

int main(int n, char **v)
{
    int seconds = n > 1 ? atoi(v[1]) : 5;
    float cost = n > 2 ? (float)atof(v[2]) : 1;
    int layers = n > 3 ? atoi(v[3]) : 1;
    const UINT w = 1280, h = 720;
    WNDCLASSA wc = { .lpfnWndProc = on, .hInstance = GetModuleHandleA(NULL), .lpszClassName = "wintest" };
    RegisterClassA(&wc);
    HWND win = CreateWindowA("wintest", "wintest", WS_OVERLAPPEDWINDOW | WS_VISIBLE, 50, 50, w, h, NULL, NULL, wc.hInstance, NULL);
    DXGI_SWAP_CHAIN_DESC sd = { .BufferDesc = { .Width = w, .Height = h, .Format = DXGI_FORMAT_R8G8B8A8_UNORM }, .SampleDesc = { 1, 0 }, .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
        .BufferCount = 3, .OutputWindow = win, .Windowed = TRUE, .SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD, .Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING };
    ID3D11Device *d;
    ID3D11DeviceContext *c;
    IDXGISwapChain *s;
    if (FAILED(D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, NULL, 0, D3D11_SDK_VERSION, &sd, &s, &d, NULL, &c)))
        return puts("no device"), 1;
    ID3D11Texture2D *back, *depth;
    ID3D11RenderTargetView *rt;
    ID3D11DepthStencilView *dv;
    IDXGISwapChain_GetBuffer(s, 0, &IID_ID3D11Texture2D, (void **)&back);
    ID3D11Device_CreateRenderTargetView(d, (ID3D11Resource *)back, NULL, &rt);
    D3D11_TEXTURE2D_DESC td = { w, h, 1, 1, DXGI_FORMAT_D32_FLOAT, { 1, 0 }, D3D11_USAGE_DEFAULT, D3D11_BIND_DEPTH_STENCIL, 0, 0 };
    ID3D11Device_CreateTexture2D(d, &td, NULL, &depth);
    ID3D11Device_CreateDepthStencilView(d, (ID3D11Resource *)depth, NULL, &dv);
    ID3DBlob *vb, *pb, *err = NULL;
    if (FAILED(D3DCompile(code, sizeof code - 1, NULL, NULL, NULL, "vs", "vs_5_0", 0, 0, &vb, &err)) || FAILED(D3DCompile(code, sizeof code - 1, NULL, NULL, NULL, "ps", "ps_5_0", 0, 0, &pb, &err)))
        return puts(err ? (char *)ID3D10Blob_GetBufferPointer(err) : "shader"), 1;
    ID3D11VertexShader *vs;
    ID3D11PixelShader *ps;
    ID3D11Device_CreateVertexShader(d, ID3D10Blob_GetBufferPointer(vb), ID3D10Blob_GetBufferSize(vb), NULL, &vs);
    ID3D11Device_CreatePixelShader(d, ID3D10Blob_GetBufferPointer(pb), ID3D10Blob_GetBufferSize(pb), NULL, &ps);
    D3D11_BUFFER_DESC bd = { 16, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0 };
    ID3D11Buffer *cb;
    ID3D11Device_CreateBuffer(d, &bd, NULL, &cb);
    D3D11_RASTERIZER_DESC rd = { .FillMode = D3D11_FILL_SOLID, .CullMode = D3D11_CULL_NONE, .DepthClipEnable = TRUE };
    ID3D11RasterizerState *rs;
    ID3D11Device_CreateRasterizerState(d, &rd, &rs);
    D3D11_DEPTH_STENCIL_DESC dd = { .DepthEnable = TRUE, .DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL, .DepthFunc = D3D11_COMPARISON_LESS_EQUAL };
    ID3D11DepthStencilState *ds;
    ID3D11Device_CreateDepthStencilState(d, &dd, &ds);
    ID3D11DeviceContext_OMSetDepthStencilState(c, ds, 0);
    LARGE_INTEGER f, a, b;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&a);
    int frames = 0;
    ID3D11Query *marks[16];         /* tell when the card is done with a frame, so we can count how many are waiting */
    D3D11_QUERY_DESC qd = { D3D11_QUERY_EVENT, 0 };
    for (int i = 0; i < 16; i++)
        ID3D11Device_CreateQuery(d, &qd, &marks[i]);
    double waiting = 0;
    double t = 0;
    while (t < seconds) {
        MSG m;
        while (PeekMessageA(&m, NULL, 0, 0, PM_REMOVE)) {
            if (m.message == WM_QUIT)
                return 0;
            DispatchMessageA(&m);
        }
        float k[4] = { (float)t * 1.2f, cost, 0, 0 }, blue[4] = { 0.3f, 0.5f, 0.8f, 1 };
        D3D11_VIEWPORT vp = { 0, 0, (float)w, (float)h, 0, 1 };
        ID3D11DeviceContext_UpdateSubresource(c, (ID3D11Resource *)cb, 0, NULL, k, 0, 0);
        ID3D11DeviceContext_OMSetRenderTargets(c, 1, &rt, dv);
        ID3D11DeviceContext_ClearRenderTargetView(c, rt, blue);
        ID3D11DeviceContext_ClearDepthStencilView(c, dv, D3D11_CLEAR_DEPTH, 1, 0);
        ID3D11DeviceContext_RSSetViewports(c, 1, &vp);
        ID3D11DeviceContext_RSSetState(c, rs);
        ID3D11DeviceContext_IASetPrimitiveTopology(c, D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ID3D11DeviceContext_VSSetShader(c, vs, NULL, 0);
        ID3D11DeviceContext_PSSetShader(c, ps, NULL, 0);
        ID3D11DeviceContext_VSSetConstantBuffers(c, 0, 1, &cb);
        ID3D11DeviceContext_PSSetConstantBuffers(c, 0, 1, &cb);
        for (int i = 0; i < layers; i++)
            ID3D11DeviceContext_DrawInstanced(c, 36, 25, 0, 0);
        ID3D11DeviceContext_End(c, (ID3D11Asynchronous *)marks[frames % 16]);
        IDXGISwapChain_Present(s, 0, DXGI_PRESENT_ALLOW_TEARING);
        frames++;
        for (int i = 1; i <= 16 && i <= frames; i++) {
            BOOL done = FALSE;
            if (ID3D11DeviceContext_GetData(c, (ID3D11Asynchronous *)marks[(frames - i) % 16], &done, sizeof done, D3D11_ASYNC_GETDATA_DONOTFLUSH) == S_OK)
                break;
            waiting += 1;
        }
        QueryPerformanceCounter(&b);
        t = (double)(b.QuadPart - a.QuadPart) / (double)f.QuadPart;
    }
    FILE *out = fopen("wintest.txt", "w");       /* Proton swallows what is printed */
    if (out) {
        fprintf(out, "wintest: %.1f fps, %.2f frames waiting\n", frames / t, waiting / frames);
        fclose(out);
    }
    return 0;
}
