// Stand-ins for the graphics vendors' libraries that The Witcher 3 imports and a Mac doesn't have: FSR's loader, XeSS,
// XeLL, AMD's and NVIDIA's driver extras. Each answers as the real library does on a PC with another vendor's hardware, so
// the game takes its normal way without them. DLSS is in w3_dlss.cpp.
// Result codes from the public headers: amd_ags.h, ffx_api.h, xess.h, xell.h, xefg_swapchain.h.
#include "rt.h"

#define AGS_NO_AMD_DRIVER 6            // AGS_NO_AMD_DRIVER_INSTALLED
#define FFX_NO_PROVIDER 4              // FFX_API_RETURN_NO_PROVIDER
#define XE_UNSUPPORTED_DEVICE (-1)     // XESS_, XELL_ and XEFG_SWAPCHAIN_RESULT_ERROR_UNSUPPORTED_DEVICE
#define AFTERMATH_FAIL 0xBAD00000u     // GFSDK_Aftermath_Result_FAIL
#define SSAO_FAIL 1                    // any GFSDK_SSAO_Status but GFSDK_SSAO_OK
#define CLASS_NOT_AVAILABLE 0x80040111u   // CLASS_E_CLASSNOTAVAILABLE

#define NOT_SUPPORTED(import, name, code)                                                                              \
    void I_##import##_##name(CPU *c) {                                                                                 \
        static int told;                                                                                               \
        if (!told++)                                                                                                   \
            rt_log("[vendor] " #name ": not supported here\n");                                                        \
        RET((int64_t)(int32_t)(code));                                                                                 \
    }

#define FFX(name) NOT_SUPPORTED(amd_fidelityfx_loader_dx12_dll, name, FFX_NO_PROVIDER)
FFX(ffxCreateContext)
FFX(ffxDestroyContext)
FFX(ffxConfigure)
FFX(ffxDispatch)
// ffxQuery(context, question). The game asks which versions of the upscaler there are and always uses the first, because it
// brings one along. With a version older than 4 it takes the FSR 2 of its own shaders (0x141cde280).
#define FFX_QUERY_GET_VERSIONS 4
void I_amd_fidelityfx_loader_dx12_dll_ffxQuery(CPU *c) {
    struct GetVersions {   // ffxQueryDescGetVersions
        uint64_t type, next, effect, device, count, ids, names;
    } *question = PTR(A1);
    if (question->type != FFX_QUERY_GET_VERSIONS) {
        rt_log("[vendor] ffxQuery %llu: not supported here\n", (unsigned long long)question->type);
        RET(FFX_NO_PROVIDER);
        return;
    }
    wr64(question->count, 1);
    if (question->ids)
        wr64(question->ids, 1);
    if (question->names)
        wr64(question->names, G("0"));
    RET(0);
}

#define AGS(name) NOT_SUPPORTED(amd_ags_x64_dll, name, AGS_NO_AMD_DRIVER)
AGS(agsInitialize)
AGS(agsDeInitialize)
AGS(agsDriverExtensionsDX12_CreateDevice)
AGS(agsDriverExtensionsDX12_DestroyDevice)
AGS(agsDriverExtensionsDX12_PushMarker)
AGS(agsDriverExtensionsDX12_PopMarker)
void I_amd_ags_x64_dll_agsGetVersionNumber(CPU *c) {
    RET(6u << 22 | 2u << 12);   // AGS_MAKE_VERSION(6, 2, 0)
}

#define XESS(name) NOT_SUPPORTED(libxess_dll, name, XE_UNSUPPORTED_DEVICE)
XESS(xessD3D12CreateContext)
XESS(xessD3D12Init)
XESS(xessD3D12Execute)
XESS(xessDestroyContext)
XESS(xessGetInputResolution)
XESS(xessSetVelocityScale)
XESS(xessGetVersion)
#define XELL(name) NOT_SUPPORTED(libxell_dll, name, XE_UNSUPPORTED_DEVICE)
XELL(xellD3D12CreateContext)
XELL(xellDestroyContext)
XELL(xellSetSleepMode)
XELL(xellSleep)
XELL(xellAddMarkerData)
XELL(xellGetVersion)
#define XEFG(name) NOT_SUPPORTED(libxess_fg_dll, xefgSwapChain##name, XE_UNSUPPORTED_DEVICE)
XEFG(D3D12CreateContext)
XEFG(D3D12InitFromSwapChain)
XEFG(D3D12GetSwapChainPtr)
XEFG(D3D12TagFrameResource)
XEFG(TagFrameConstants)
XEFG(SetEnabled)
XEFG(SetPresentId)
XEFG(SetLatencyReduction)
XEFG(GetLastPresentStatus)
XEFG(GetVersion)
XEFG(Destroy)

#define AFTERMATH(name) NOT_SUPPORTED(gfsdk_aftermath_lib_x64_dll, GFSDK_Aftermath_##name, AFTERMATH_FAIL)
AFTERMATH(DX12_Initialize)
AFTERMATH(DX12_CreateContextHandle)
AFTERMATH(DX12_RegisterResource)
AFTERMATH(DX12_UnregisterResource)
AFTERMATH(ReleaseContextHandle)
AFTERMATH(SetEventMarker)
AFTERMATH(GetData)
AFTERMATH(GetDeviceStatus)
AFTERMATH(GetPageFaultInformation)
AFTERMATH(EnableGpuCrashDumps)
AFTERMATH(DisableGpuCrashDumps)
AFTERMATH(GetCrashDumpStatus)
AFTERMATH(GetShaderDebugInfoIdentifier)
AFTERMATH(GpuCrashDump_CreateDecoder)
AFTERMATH(GpuCrashDump_DestroyDecoder)
AFTERMATH(GpuCrashDump_GenerateJSON)
AFTERMATH(GpuCrashDump_GetJSON)

NOT_SUPPORTED(gfsdk_ssao_d3d12_win64_dll, GFSDK_SSAO_CreateContext_D3D12, SSAO_FAIL)   // HBAO+
NOT_SUPPORTED(dxcompiler_dll, DxcCreateInstance, CLASS_NOT_AVAILABLE)                  // compiling HLSL at runtime
