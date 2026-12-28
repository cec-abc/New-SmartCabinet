// DirectShow 常驻graph分时服务：每路开机建一次graph，Run->等首帧->Stop让出带宽。
// 协议(stdin命令 -> stdout帧)：
//   "F <idx>\n" : Run idx, 等首帧, Stop, 输出 "OK <len>\n" + <len字节MJPG>
//   "Q\n"       : 退出
// 所有诊断日志走 stderr，stdout 仅供帧协议。
#include <windows.h>
#include <dshow.h>
#include <stdio.h>
#include <stdlib.h>
#include <fcntl.h>
#include <io.h>

static const CLSID CLSID_SampleGrabber = {0xc1f400a0,0x3f08,0x11d3,{0x9f,0x0b,0x00,0x60,0x08,0x03,0x9e,0x37}};
static const IID   IID_ISampleGrabber  = {0x6b652fff,0x11fe,0x4fce,{0x92,0xad,0x02,0x66,0xb5,0xd7,0xc7,0x8f}};
static const IID   IID_ISampleGrabberCB= {0x1c1a9c00,0x0f92,0x11d3,{0x9e,0x44,0x00,0x00,0xf8,0x03,0x9e,0x10}};
static const CLSID CLSID_NullRenderer  = {0xc1f400a4,0x3f08,0x11d3,{0x9f,0x0b,0x00,0x60,0x08,0x03,0x9e,0x37}};

MIDL_INTERFACE("1C1A9C00-0F92-11D3-9E44-0000F8039E10")
ISampleGrabberCB : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE SampleCB(double, IMediaSample*) = 0;
    virtual HRESULT STDMETHODCALLTYPE BufferCB(double, BYTE*, long) = 0;
};
MIDL_INTERFACE("6b652fff-11fe-4fce-92ad-0266b5d7c78f")
ISampleGrabber : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE SetOneShot(BOOL) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetMediaType(const AM_MEDIA_TYPE*) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetConnectedMediaType(AM_MEDIA_TYPE*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetBufferSamples(BOOL) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetCurrentBuffer(long*, long*) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetSample(double*, IMediaSample**) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetCallback(ISampleGrabberCB*, long) = 0;
};

static const int MAX_BYTES = 2 * 1024 * 1024;
static CRITICAL_SECTION g_cs;

struct CamGraph;
class GrabCB : public ISampleGrabberCB {
public:
    CamGraph* g;
    GrabCB(CamGraph* owner): g(owner) {}
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) {
        if (riid == IID_IUnknown || riid == IID_ISampleGrabberCB) { *ppv=(ISampleGrabberCB*)this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return 1; }
    STDMETHODIMP_(ULONG) Release() { return 1; }
    STDMETHODIMP SampleCB(double, IMediaSample*) { return S_OK; }
    STDMETHODIMP BufferCB(double, BYTE* p, long len);
};

struct CamGraph {
    IGraphBuilder* graph;
    IMediaControl* mc;
    GrabCB* cb;
    int idx;
    BYTE* buf;          // 本路独立帧缓冲
    long frameLen;      // 本路帧长
    HANDLE frameEvent;  // 本路独立事件
    CamGraph(): graph(NULL), mc(NULL), cb(NULL), idx(0),
               buf(NULL), frameLen(0), frameEvent(NULL) {}
};

STDMETHODIMP GrabCB::BufferCB(double, BYTE* p, long len) {
    if (len <= 0 || len > MAX_BYTES || g == NULL) return S_OK;
    EnterCriticalSection(&g_cs);
    memcpy(g->buf, p, len);
    g->frameLen = len;
    SetEvent(g->frameEvent);
    LeaveCriticalSection(&g_cs);
    return S_OK;
}

static IPin* getPin(IBaseFilter* f, PIN_DIRECTION dir) {
    IEnumPins* ep = NULL;
    if (FAILED(f->EnumPins(&ep))) return NULL;
    IPin* pin = NULL;
    while (SUCCEEDED(ep->Next(1, &pin, NULL))) {
        PIN_INFO pi;
        if (SUCCEEDED(pin->QueryPinInfo(&pi))) {
            if (pi.pFilter) pi.pFilter->Release();
            if (pi.dir == dir) { ep->Release(); return pin; }
        }
        pin->Release();
    }
    ep->Release();
    return NULL;
}

static IBaseFilter* sourceAtDshowIndex(int targetIdx) {
    ICreateDevEnum* de = NULL;
    CoCreateInstance(CLSID_SystemDeviceEnum, NULL, CLSCTX_INPROC_SERVER, IID_ICreateDevEnum, (void**)&de);
    IEnumMoniker* em = NULL;
    de->CreateClassEnumerator(CLSID_VideoInputDeviceCategory, &em, 0);
    de->Release();
    if (!em) return NULL;
    IMoniker* mk = NULL;
    int idx = 0;
    IBaseFilter* result = NULL;
    while (SUCCEEDED(em->Next(1, &mk, NULL))) {
        if (idx == targetIdx) {
            IPropertyBag* bag = NULL;
            if (SUCCEEDED(mk->BindToStorage(0, 0, IID_PPV_ARGS(&bag))) && bag) {
                VARIANT dp; VariantInit(&dp);
                if (SUCCEEDED(bag->Read(L"DevicePath", &dp, 0)) && dp.bstrVal) {
                    fprintf(stderr, "  sourceAtDshowIndex(%d) path=%ls\n", targetIdx, dp.bstrVal);
                    VariantClear(&dp);
                }
                bag->Release();
            }
            mk->BindToObject(NULL, NULL, IID_IBaseFilter, (void**)&result);
            mk->Release();
            break;
        }
        mk->Release();
        idx++;
    }
    em->Release();
    return result;
}

static int g_width = 1920, g_height = 1080;

static bool buildGraph(int idx, CamGraph& g) {
    g.idx = idx;
    HRESULT hr = CoCreateInstance(CLSID_FilterGraph, NULL, CLSCTX_INPROC_SERVER, IID_IGraphBuilder, (void**)&g.graph);
    if (FAILED(hr)) { fprintf(stderr, "  CoCreateInstance failed 0x%08x\n", hr); return false; }
    IBaseFilter* src = sourceAtDshowIndex(idx);
    if (!src) { fprintf(stderr, "  sourceAtDshowIndex(%d) failed\n", idx); return false; }
    g.graph->AddFilter(src, L"src");

    IPin* srcOut = getPin(src, PINDIR_OUTPUT);
    if (srcOut) {
        IAMStreamConfig* sc = NULL;
        if (SUCCEEDED(srcOut->QueryInterface(IID_IAMStreamConfig, (void**)&sc))) {
            AM_MEDIA_TYPE* pmt = NULL;
            if (SUCCEEDED(sc->GetFormat(&pmt)) && pmt) {
                BITMAPINFOHEADER* bih = (BITMAPINFOHEADER*)pmt->pbFormat;
                bih->biWidth = g_width; bih->biHeight = g_height;
                pmt->subtype = MEDIASUBTYPE_MJPG;
                hr = sc->SetFormat(pmt);
                fprintf(stderr, "  idx=%d SetFormat %dx%d/MJPG hr=0x%08x\n", idx, g_width, g_height, hr);
                if (pmt->cbFormat && pmt->pbFormat) CoTaskMemFree(pmt->pbFormat);
                CoTaskMemFree(pmt);
            }
            sc->Release();
        }
    }

    ISampleGrabber* grab = NULL;
    CoCreateInstance(CLSID_SampleGrabber, NULL, CLSCTX_INPROC_SERVER, IID_ISampleGrabber, (void**)&grab);
    AM_MEDIA_TYPE mt; ZeroMemory(&mt, sizeof(mt));
    mt.majortype = MEDIATYPE_Video;
    mt.subtype = MEDIASUBTYPE_MJPG;
    mt.formattype = FORMAT_VideoInfo;
    grab->SetMediaType(&mt);
    IBaseFilter* grabF = NULL; grab->QueryInterface(IID_IBaseFilter, (void**)&grabF);
    g.graph->AddFilter(grabF, L"grab");

    IBaseFilter* nullF = NULL;
    CoCreateInstance(CLSID_NullRenderer, NULL, CLSCTX_INPROC_SERVER, IID_IBaseFilter, (void**)&nullF);
    g.graph->AddFilter(nullF, L"null");

    g.buf = new BYTE[MAX_BYTES];
    g.frameEvent = CreateEvent(NULL, FALSE, FALSE, NULL);
    g.cb = new GrabCB(&g);
    grab->SetCallback(g.cb, 1);

    IPin* grabIn = getPin(grabF, PINDIR_INPUT);
    IPin* grabOut = getPin(grabF, PINDIR_OUTPUT);
    IPin* nullIn = getPin(nullF, PINDIR_INPUT);
    hr = g.graph->Connect(srcOut, grabIn);
    if (FAILED(hr)) { fprintf(stderr, "  idx=%d Connect(src->grab) failed hr=0x%08x\n", idx, hr); return false; }
    hr = g.graph->Connect(grabOut, nullIn);
    if (FAILED(hr)) { fprintf(stderr, "  idx=%d Connect(grab->null) failed hr=0x%08x\n", idx, hr); return false; }
    g.graph->QueryInterface(IID_IMediaControl, (void**)&g.mc);
    grab->Release(); grabF->Release(); nullF->Release(); src->Release();
    if (srcOut) srcOut->Release();
    if (grabIn) grabIn->Release();
    if (grabOut) grabOut->Release();
    if (nullIn) nullIn->Release();
    fprintf(stderr, "  idx=%d graph ready connect hr=0x%08x\n", idx, hr);
    return S_OK == hr;
}

int main(int argc, char** argv) {
    _setmode(_fileno(stdout), _O_BINARY);
    CoInitialize(NULL);
    InitializeCriticalSection(&g_cs);
    // argv[1]: 逗号分隔的DSHOW索引列表(如 "1,2")；仅给实际在线的索引建图
    const char* idxArg = (argc >= 2) ? argv[1] : "1,2";
    if (argc >= 4) { g_width = atoi(argv[2]); g_height = atoi(argv[3]); }

    int idxList[10]; int nIdx = 0;
    const char* p = idxArg;
    while (*p && nIdx < 10) {
        int v = atoi(p);
        if (v >= 1 && v <= 10) idxList[nIdx++] = v;
        while (*p && *p != ',') p++;
        if (*p == ',') p++;
    }
    if (nIdx == 0) { idxList[0] = 1; idxList[1] = 2; nIdx = 2; }

    CamGraph graphs[11];
    int maxIdx = 0;
    for (int k = 0; k < nIdx; k++) {
        int i = idxList[k];
        if (i > maxIdx) maxIdx = i;
        if (!buildGraph(i, graphs[i])) { fprintf(stderr, "BUILD_FAIL %d\n", i); return 2; }
    }
    fprintf(stderr, "READY n=%d max=%d %dx%d\n", nIdx, maxIdx, g_width, g_height);
    fflush(stderr);

    bool verbose = (getenv("DS_TIMESHARE_VERBOSE") != NULL);
    char line[64];
    while (fgets(line, sizeof(line), stdin)) {
        if (line[0] == 'Q') break;
        if (line[0] != 'F') continue;
        int idx = atoi(line + 1);
        if (idx < 1 || idx > maxIdx || graphs[idx].graph == NULL) { printf("ERR bad_idx\n"); fflush(stdout); continue; }
        CamGraph& g = graphs[idx];
        EnterCriticalSection(&g_cs);
        g.frameLen = 0;
        ResetEvent(g.frameEvent);
        LeaveCriticalSection(&g_cs);
        DWORD t0 = GetTickCount64();
        HRESULT hr = g.mc->Run();
        DWORD runMs = GetTickCount64() - t0;
        DWORD wait = WaitForSingleObject(g.frameEvent, 2000);
        DWORD runToFrame = GetTickCount64() - t0;
        // 首帧到手立即Stop释放USB等时带宽给下一路（Pause无法释放带宽，已实测）
        DWORD tStop = GetTickCount64();
        g.mc->Stop();
        DWORD stopMs = GetTickCount64() - tStop;
        DWORD total = GetTickCount64() - t0;
        // 只拷本路缓冲，出锁再写stdout，避免持锁做管道IO
        static BYTE outBuf[MAX_BYTES];
        long flen = 0;
        if (wait == WAIT_OBJECT_0) {
            EnterCriticalSection(&g_cs);
            flen = g.frameLen;
            if (flen > 0 && flen <= MAX_BYTES) memcpy(outBuf, g.buf, flen);
            LeaveCriticalSection(&g_cs);
        }
        if (wait != WAIT_OBJECT_0 || flen <= 0) {
            printf("ERR no_frame hr=0x%08x wait=%lu\n", hr, wait);
            fflush(stdout);
            continue;
        }
        printf("OK %ld\n", flen);
        fwrite(outBuf, 1, flen, stdout);
        fflush(stdout);
        if (verbose) fprintf(stderr, "F%d run=%lu first=%lu stop=%lu total=%lu\n",
                             idx, runMs, runToFrame, stopMs, total);
    }

    for (int i = 1; i <= maxIdx; i++) {
        if (graphs[i].mc) graphs[i].mc->Release();
        if (graphs[i].graph) graphs[i].graph->Release();
        if (graphs[i].cb) delete graphs[i].cb;
        if (graphs[i].buf) delete[] graphs[i].buf;
        if (graphs[i].frameEvent) CloseHandle(graphs[i].frameEvent);
    }
    DeleteCriticalSection(&g_cs);
    CoUninitialize();
    return 0;
}
