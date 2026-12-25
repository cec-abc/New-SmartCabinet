/**
 * @file edge/tools/dshow_enum/enum_dshow.cpp
 * @brief 枚举 Windows DirectShow 视频输入设备，输出"索引 -> FriendlyName -> DevicePath"真实对应
 * @author 袁燕
 *
 * 与 OpenCV CAP_DSHOW 同为 CLSID_VideoInputDeviceCategory 枚举链，
 * 供 camera_identity.buildUsbLocationIndexMap 建立 USB 物理口到索引的真实绑定，
 * 取代按位置码字典序与索引升序排序 zip 的猜测式绑定。
 * 输出每行格式：DSHOW=<index>|<FriendlyName>|<DevicePath>
 */
#include <windows.h>
#include <dshow.h>
#include <stdio.h>

int main() {
    HRESULT hr = CoInitialize(NULL);
    if (FAILED(hr)) return 1;
    ICreateDevEnum* pDevEnum = NULL;
    hr = CoCreateInstance(CLSID_SystemDeviceEnum, NULL, CLSCTX_INPROC_SERVER,
                          IID_PPV_ARGS(&pDevEnum));
    if (FAILED(hr)) { CoUninitialize(); return 2; }
    IEnumMoniker* pEnum = NULL;
    hr = pDevEnum->CreateClassEnumerator(CLSID_VideoInputDeviceCategory, &pEnum, 0);
    if (hr != S_OK) { pDevEnum->Release(); CoUninitialize(); return 3; }
    IMoniker* pMoniker = NULL;
    ULONG fetched = 0;
    int idx = 0;
    while (pEnum->Next(1, &pMoniker, &fetched) == S_OK) {
        IPropertyBag* pBag = NULL;
        hr = pMoniker->BindToStorage(0, 0, IID_PPV_ARGS(&pBag));
        if (SUCCEEDED(hr) && pBag) {
            VARIANT fn, dp;
            VariantInit(&fn);
            VariantInit(&dp);
            HRESULT hrFn = pBag->Read(L"FriendlyName", &fn, 0);
            HRESULT hrDp = pBag->Read(L"DevicePath", &dp, 0);
            wprintf(L"DSHOW=%d|%s|%s\n", idx,
                    (SUCCEEDED(hrFn) && fn.bstrVal) ? fn.bstrVal : L"",
                    (SUCCEEDED(hrDp) && dp.bstrVal) ? dp.bstrVal : L"");
            VariantClear(&fn);
            VariantClear(&dp);
            pBag->Release();
        }
        pMoniker->Release();
        idx++;
    }
    if (pEnum) pEnum->Release();
    if (pDevEnum) pDevEnum->Release();
    CoUninitialize();
    return 0;
}
