// Windows functions and vendor libraries that The Witcher 3 imports and Recomp-Framework doesn't have.
// Anything not defined here or in the framework is logged once when it is called, and returns 0 (rt.c, unimpl_import).
// Tested by port/tests/test_windows_functions.py.
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <string.h>
#include <sys/sysctl.h>
#include "rt.h"

// functions the framework has under another library's name
#define SAME_AS(dll, name, real)                                                                                       \
    void real(CPU *c);                                                                                                 \
    void I_##dll##_dll_##name(CPU *c) { real(c); }
SAME_AS(ntdll, RtlPcToFileHeader, I_kernel32_dll_RtlPcToFileHeader)
SAME_AS(ntdll, RtlLookupFunctionEntry, I_kernel32_dll_RtlLookupFunctionEntry)
SAME_AS(ntdll, RtlVirtualUnwind, I_kernel32_dll_RtlVirtualUnwind)
SAME_AS(kernel32, K32EnumProcesses, I_psapi_dll_EnumProcesses)
SAME_AS(xaudio2_9redist, _1, I_xaudio2_9_dll_XAudio2Create)   // the copy games bring along has only numbers

// ---- this process, as the game looks at it: it lists the running programs for its log, and sees only itself ----

// K32GetModuleBaseNameA(process, module, name, size): GetModuleFileNameA's without the folder
void I_kernel32_dll_GetModuleFileNameA(CPU *c);
void I_kernel32_dll_K32GetModuleBaseNameA(CPU *c) {
    uint64_t name = A2, size = (uint32_t)A3;
    char path[1024] = "";
    c->rcx = A1;
    c->rdx = G(path);
    c->r8 = sizeof path;
    I_kernel32_dll_GetModuleFileNameA(c);
    const char *slash = strrchr(path, '\\');
    const char *base = slash ? slash + 1 : path;
    uint64_t length = strlen(base);
    if (!name || !size) {
        RET(0);
        return;
    }
    if (length >= size)
        length = size - 1;
    memcpy(PTR(name), base, length);
    wr8(name + length, 0);
    RET(length);
}

// NtQueryInformationProcess(process, class, buffer, length, *returned)
#define STATUS_PENDING 0x103
#define STATUS_INVALID_INFO_CLASS 0xC0000003u
#define STATUS_INFO_LENGTH_MISMATCH 0xC0000004u
#define PROCESS_BASIC_INFORMATION_CLASS 0
#define NORMAL_PRIORITY 8
#define TEB_PEB 0x60
#define PEB_PROCESS_PARAMETERS 0x20
#define PARAMETERS_COMMAND_LINE 0x70   // UNICODE_STRING: length and size in bytes, then the address of the text
void I_kernel32_dll_GetCurrentProcessId(CPU *c);
void I_kernel32_dll_GetCommandLineW(CPU *c);
void I_ntdll_dll_NtQueryInformationProcess(CPU *c) {
    uint64_t returned = AN(4);
    if ((uint32_t)A1 != PROCESS_BASIC_INFORMATION_CLASS) {
        rt_log("[win32] NtQueryInformationProcess: class %u not implemented\n", (uint32_t)A1);
        RET(STATUS_INVALID_INFO_CLASS);
        return;
    }
    struct {
        uint64_t exit_status, peb, affinity, priority, id, parent;
    } info = { STATUS_PENDING, rd64(c->gsbase + TEB_PEB), rt_cpu_mask(), NORMAL_PRIORITY };
    if (returned)
        wr32(returned, sizeof info);
    if ((uint32_t)A3 != sizeof info) {
        RET(STATUS_INFO_LENGTH_MISMATCH);
        return;
    }
    uint64_t buffer = A2;
    I_kernel32_dll_GetCurrentProcessId(c);
    info.id = (uint32_t)c->rax;
    uint64_t line = rd64(info.peb + PEB_PROCESS_PARAMETERS) + PARAMETERS_COMMAND_LINE;
    if (!rd64(line + 8)) {   // the framework leaves it empty
        I_kernel32_dll_GetCommandLineW(c);
        uint16_t bytes = (uint16_t)(2 * w16len(PTR(c->rax)));
        wr16(line, bytes);
        wr16(line + 2, bytes + 2);
        wr64(line + 8, c->rax);
    }
    memcpy(PTR(buffer), &info, sizeof info);
    RET(0);
}

// ReadProcessMemory(process, address, buffer, size, *read): of this process, the only one there is
#define ERROR_PARTIAL_COPY 299
void I_kernel32_dll_ReadProcessMemory(CPU *c) {
    uint64_t read = AN(4);
    mach_vm_size_t copied = 0;
    kern_return_t failed = mach_vm_read_overwrite(mach_task_self(), A1, A3, A2, &copied);
    if (failed)
        copied = 0;
    if (read)
        wr64(read, copied);
    if (failed)
        set_last_error(ERROR_PARTIAL_COPY);
    RET(!failed);
}

// ---- folders ----

// PathRemoveFileSpecA(path): cuts off the last part and its backslash. 1 if it changed the path.
void I_shlwapi_dll_PathRemoveFileSpecA(CPU *c) {
    char *path = PTR(A0);
    if (!path) {
        RET(0);
        return;
    }
    char *end = path[0] && path[1] == ':' ? path + 2 : path;   // the drive stays, and the backslash of its root
    if (*end == '\\')
        end++;
    char *slash = strrchr(end, '\\');
    if (slash)
        end = slash;
    RET(*end != 0);
    *end = 0;
}

// SHCreateDirectoryExW(window, path, security): CreateDirectory for the whole path
#define ERROR_ALREADY_EXISTS 183
#define ERROR_BAD_PATHNAME 161
void I_kernel32_dll_CreateDirectoryW(CPU *c);
void I_shell32_dll_SHCreateDirectoryExW(CPU *c) {
    uint16_t path[1024];
    size_t length = A1 ? w16len(PTR(A1)) : 0;
    if (length < 3 || length >= 1024) {
        RET(ERROR_BAD_PATHNAME);
        return;
    }
    memcpy(path, PTR(A1), (length + 1) * 2);
    if (path[1] != ':' || path[2] != '\\') {
        RET(ERROR_BAD_PATHNAME);
        return;
    }
    uint32_t error = 0;
    for (size_t i = 3; i <= length; i++) {
        if (path[i] != '\\' && path[i])
            continue;
        uint16_t end = path[i];
        path[i] = 0;
        c->rcx = G(path);
        c->rdx = 0;
        I_kernel32_dll_CreateDirectoryW(c);
        error = c->rax ? 0 : get_last_error();
        path[i] = end;
    }
    RET(error);
}

// ---- processors ----

// GetSystemCpuSetInformation(SYSTEM_CPU_SET_INFORMATION *, length, *returned, process, flags): the processors of
// GetLogicalProcessorInformationEx, which knows the fast ones from the economical ones
#define ERROR_INSUFFICIENT_BUFFER 122
#define FIRST_CPU_SET 0x100   // as Windows counts them
#define RELATION_PROCESSOR_CORE 0
void I_kernel32_dll_GetLogicalProcessorInformationEx(CPU *c);
void I_kernel32_dll_GetSystemCpuSetInformation(CPU *c) {
    struct CpuSet {
        uint32_t size, type, id;
        uint16_t group;
        uint8_t processor, core, last_level_cache, numa_node, efficiency_class, flags;
        uint32_t scheduling_class;
        uint64_t tag;
    } *sets = PTR(A0);
    struct Core {
        uint32_t relation, size;
        uint8_t flags, efficiency_class, reserved[20];
        uint16_t group_count;
        uint64_t mask, group;
    } cores[64];
    _Static_assert(sizeof *sets == 32 && sizeof *cores == 48, "the layout of Windows' structures");
    uint32_t length = (uint32_t)A1, needed = rt_ncpu() * sizeof *sets, bytes = sizeof cores;
    if (A2)
        wr32(A2, needed);
    if (!sets || length < needed) {
        set_last_error(ERROR_INSUFFICIENT_BUFFER);
        RET(0);
        return;
    }
    c->rcx = RELATION_PROCESSOR_CORE;
    c->rdx = G(cores);
    c->r8 = G(&bytes);
    I_kernel32_dll_GetLogicalProcessorInformationEx(c);
    memset(sets, 0, needed);
    for (uint32_t i = 0; i < rt_ncpu(); i++) {
        sets[i].size = sizeof *sets;
        sets[i].id = FIRST_CPU_SET + i;
        sets[i].processor = sets[i].core = (uint8_t)i;
        sets[i].efficiency_class = cores[i].efficiency_class;
    }
    RET(1);
}

// SetThreadSelectedCpuSets(thread, ids, count): macOS has no such choice, but the framework gives a thread that may
// only use economical processors a lower priority
void h_thread_affinity(uint64_t handle, uint64_t mask);
void I_kernel32_dll_SetThreadSelectedCpuSets(CPU *c) {
    uint32_t count = (uint32_t)A2;
    uint64_t mask = count ? 0 : rt_cpu_mask();
    for (uint32_t i = 0; i < count; i++)
        mask |= 1ull << ((rd32(A1 + 4 * i) - FIRST_CPU_SET) & 63);
    h_thread_affinity(A0, mask);
    RET(1);
}

// SetProcessAffinityMask(process, mask): no such thing on macOS
void I_kernel32_dll_SetProcessAffinityMask(CPU *c) {
    RET(1);
}

// ---- facts about the computer ----

// SystemFunction036 is RtlGenRandom. The C runtime looks for it in an api-ms-win library, which the framework takes for
// kernel32.
SAME_AS(kernel32, SystemFunction036, I_advapi32_dll_SystemFunction036)

// CallNtPowerInformation(level, in, in size, out, out size)
#define PROCESSOR_INFORMATION 11
#define STATUS_NOT_IMPLEMENTED 0xC0000002u
#define STATUS_BUFFER_TOO_SMALL 0xC0000023u
#define CLOCK_MHZ 4000   // macOS doesn't tell; a plausible number
void I_powrprof_dll_CallNtPowerInformation(CPU *c) {
    struct Power {
        uint32_t number, max_mhz, current_mhz, mhz_limit, max_idle_state, idle_state;
    } *power = PTR(A3);
    if ((uint32_t)A0 != PROCESSOR_INFORMATION) {
        rt_log("[win32] CallNtPowerInformation: level %u not implemented\n", (uint32_t)A0);
        RET(STATUS_NOT_IMPLEMENTED);
        return;
    }
    if (!power || (uint32_t)AN(4) < rt_ncpu() * sizeof *power) {
        RET(STATUS_BUFFER_TOO_SMALL);
        return;
    }
    for (uint32_t i = 0; i < rt_ncpu(); i++)
        power[i] = (struct Power){ i, CLOCK_MHZ, CLOCK_MHZ, CLOCK_MHZ };
    RET(0);
}

// GetPhysicallyInstalledSystemMemory(*kilobytes)
void I_kernel32_dll_GetPhysicallyInstalledSystemMemory(CPU *c) {
    uint64_t bytes = 0;
    size_t size = sizeof bytes;
    sysctlbyname("hw.memsize", &bytes, &size, NULL, 0);
    wr64(A0, bytes / 1024);
    RET(1);
}

// GetKeyboardLayoutNameA(name): the layout of GetKeyboardLayout, as 8 hexadecimal digits
void I_user32_dll_GetKeyboardLayout(CPU *c);
void I_user32_dll_GetKeyboardLayoutNameA(CPU *c) {
    char *name = PTR(A0);
    I_user32_dll_GetKeyboardLayout(c);
    snprintf(name, 9, "%08X", (unsigned)(c->rax & 0xFFFF));
    RET(1);
}

// The framework gives sizes in the display's real pixels, so there is nothing to scale: 100 %.
void I_user32_dll_SetProcessDPIAware(CPU *c) {
    RET(1);
}
void I_user32_dll_IsProcessDPIAware(CPU *c) {
    RET(1);
}
// GetScaleFactorForMonitor(monitor, *percent)
void I_api_ms_win_shcore_scaling_l1_1_1_dll_GetScaleFactorForMonitor(CPU *c) {
    wr32(A1, 100);
    RET(0);
}

// SetThreadInformation(thread, class, information, size): memory priority and power throttling, which macOS decides
void I_kernel32_dll_SetThreadInformation(CPU *c) {
    RET(1);
}
