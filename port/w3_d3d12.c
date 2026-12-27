// Direct3D 12 and DXGI for the recompiled game. Its calls go to Mullion, a Direct3D 12 implementation on Metal, built as
// native libraries (docs/recon/T0.10-mullion-trial.md).
//
// The game gets Mullion's own objects. An object starts with the address of a table of functions, its methods, and the
// game calls a method by the address in the table. In Mullion's tables those are arm64 functions, which are no
// translated code: such a call ends in rt_unknown_call (rt.c), which this file answers. Each time the game is handed
// an object, the bridge "adopts" it: it learns the functions of the object's table, each with a generated function
// (d3d12_thunks.h, by gen_d3d12.py) that takes the arguments from where a Win64 call has them and calls the method.
//
// This way of doing it, and the part up to "Mullion's libraries", come from Recomp-Framework's Direct3D 11 bridge
// (win64/runtime/optional/d3d11_dxmt.c, MIT licence).
//
// What it doesn't do:
// - Objects and functions of the game's that Direct3D would call: refused, and the log says so (bridge_refuse).
// - Interfaces that Mullion's source doesn't declare: the log says which was asked for.
// - Exclusive fullscreen: a swap chain stays in its window, and a display's mode is never changed.
#include <ctype.h>
#include <dlfcn.h>
#include <limits.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
// the Windows headers first: rt.h's short macro names (A0, G, PTR...) must not reach them
#define CINTERFACE
#define COBJMACROS
#include <windows.h>
#include <d3d12.h>
#include <d3d12sdklayers.h>
#include <dxgi1_6.h>
#include <dxgidebug.h>
#undef interface   // the Windows headers' word for struct; here it is a name
#include "mullion_host.h"
#include "host/process.h"
#include "host/time.h"
#include "game.h"
#include "handles.h"
#include "rt.h"

// ---------------- reading a Win64 call ----------------

// Where argument `position` of the call is (This is 0): its register, or its 8 bytes on the game's stack.
static void *argument_slot(CPU *c, int position) {
    switch (position) {
    case 0:
        return &c->rcx;
    case 1:
        return &c->rdx;
    case 2:
        return &c->r8;
    case 3:
        return &c->r9;
    default:
        return PTR(c->rsp + 8 + 8 * (uint64_t)position);
    }
}

// The argument's bytes. Win64 passes a value of 1, 2, 4 or 8 bytes in the slot and any other by a pointer in it.
static void *argument_bytes(CPU *c, int position, size_t size) {
    void *slot = argument_slot(c, position);
    if (size == 1 || size == 2 || size == 4 || size == 8)
        return slot;
    return *(void **)slot;
}

#define ARGUMENT(type, position) (*(type *)argument_bytes(c, position, sizeof(type)))
// a float among the first four arguments is in the xmm register of its position
#define ARGUMENT_IN_XMM(type, position) (*(type *)&c->xmm[position])

#define RETURN(result)                                                                                                 \
    do {                                                                                                               \
        _Static_assert(sizeof(result) <= 8, "a result this large is returned through a pointer");                      \
        c->rax = 0;                                                                                                    \
        memcpy(&c->rax, &(result), sizeof(result));                                                                    \
    } while (0)
#define RETURN_IN_XMM(result) (c->xmm[0].f[0] = (result))

// A method that would have Direct3D call the game's code, which native code can't do.
static void bridge_refuse(CPU *c, const char *method) {
    rt_log("[d3d12] %s: refused, native code can't call the game's (from 0x%llx)\n", method,
           (unsigned long long)rd64(c->rsp));
    RET(0x80004001u);   // E_NOTIMPL
}

// ---------------- the functions the bridge knows ----------------

typedef void (*BridgeShim)(CPU *c, uint64_t target);

typedef struct {
    const char *name;   // "ID3D12Device::CreateCommandQueue"
    BridgeShim shim;
} BridgeMethod;

typedef struct BridgeInterface {
    const char *name;
    GUID iid;
    const BridgeMethod *methods;   // in the table's order
    int method_count;
} BridgeInterface;

// A function of Mullion's and the generated one that calls it. The table is only added to; `address` is written last,
// so one thread can look a function up while another adopts an object.
typedef struct {
    _Atomic uint64_t address;
    BridgeShim shim;
    const char *name;
} KnownFunction;

#define KNOWN_SLOTS 16384   // a power of two
static KnownFunction known[KNOWN_SLOTS];
static int known_count;

// A method table whose functions are all known for an interface, so adopting another object like it is one lookup.
typedef struct {
    _Atomic(void *) vtable;
    const BridgeInterface *interface;
} AdoptedTable;

#define ADOPTED_SLOTS 4096
static AdoptedTable adopted[ADOPTED_SLOTS];
static int adopted_count;

static pthread_mutex_t adopt_lock = PTHREAD_MUTEX_INITIALIZER;

static size_t slot_of(uint64_t value, size_t slots) {
    return (size_t)((value >> 2) * 0x9E3779B97F4A7C15ull >> 40) & (slots - 1);
}

static KnownFunction *find_known(uint64_t address) {
    for (size_t slot = slot_of(address, KNOWN_SLOTS);; slot = (slot + 1) & (KNOWN_SLOTS - 1)) {
        uint64_t there = atomic_load_explicit(&known[slot].address, memory_order_acquire);
        if (there == address)
            return &known[slot];
        if (!there)
            return NULL;
    }
}

// With adopt_lock held.
static void learn_function(uint64_t address, const BridgeMethod *method) {
    KnownFunction *function = find_known(address);
    if (function) {
        // One function in two tables is normal (an interface and the one it extends). With two different shims it
        // isn't: the second would read the call's arguments the wrong way.
        if (function->shim != method->shim)
            rt_log("[d3d12] one function is both %s and %s; calls to it are made as %s\n", function->name, method->name,
                   function->name);
        return;
    }
    if (known_count == KNOWN_SLOTS / 2) {
        rt_log("[d3d12] too many Direct3D functions (raise KNOWN_SLOTS)\n");
        abort();
    }
    size_t slot = slot_of(address, KNOWN_SLOTS);
    while (atomic_load(&known[slot].address))
        slot = (slot + 1) & (KNOWN_SLOTS - 1);
    known[slot].shim = method->shim;
    known[slot].name = method->name;
    atomic_store(&known[slot].address, address);
    known_count++;
}

static int is_adopted(void *vtable, const BridgeInterface *interface) {
    size_t slot = slot_of((uint64_t)(uintptr_t)vtable ^ (uint64_t)(uintptr_t)interface, ADOPTED_SLOTS);
    for (;; slot = (slot + 1) & (ADOPTED_SLOTS - 1)) {
        void *there = atomic_load_explicit(&adopted[slot].vtable, memory_order_acquire);
        if (!there)
            return 0;
        if (there == vtable && adopted[slot].interface == interface)
            return 1;
    }
}

static const BridgeInterface *newest_interface(IUnknown *object, const BridgeInterface *interface);

// Makes the functions of the object's table callable by the game, as the methods of `interface` and of the newer
// interfaces the object has at the same address. Games call those without asking: on Windows it works.
static void adopt_object(void *object, const BridgeInterface *interface) {
    void **vtable = *(void ***)object;
    if (is_adopted(vtable, interface))
        return;
    const BridgeInterface *newest = newest_interface(object, interface);
    pthread_mutex_lock(&adopt_lock);
    if (!is_adopted(vtable, interface)) {
        for (int k = 0; k < newest->method_count; k++)
            learn_function((uint64_t)(uintptr_t)vtable[k], &newest->methods[k]);
        if (adopted_count == ADOPTED_SLOTS / 2) {
            rt_log("[d3d12] too many kinds of Direct3D object (raise ADOPTED_SLOTS)\n");
            abort();
        }
        size_t slot = slot_of((uint64_t)(uintptr_t)vtable ^ (uint64_t)(uintptr_t)interface, ADOPTED_SLOTS);
        while (atomic_load(&adopted[slot].vtable))
            slot = (slot + 1) & (ADOPTED_SLOTS - 1);
        adopted[slot].interface = interface;
        atomic_store(&adopted[slot].vtable, vtable);
        adopted_count++;
    }
    pthread_mutex_unlock(&adopt_lock);
}

// The objects a call handed back in objects[0..count), each NULL or an `interface`.
static void bridge_adopt(void **objects, unsigned count, const BridgeInterface *interface) {
    if (!objects)
        return;
    for (unsigned k = 0; k < count; k++)
        if (objects[k])
            adopt_object(objects[k], interface);
}

static void bridge_adopt_by_iid(const GUID *iid, void **object);

// RT_FPS=SECONDS: a line in the log every so often, with the frames shown since the last one and the program's memory.
static void count_frame(void) {
    static double interval = -1;
    static uint64_t since, last, slowest;
    static unsigned frames;
    if (interval < 0) {
        const char *seconds = getenv("RT_FPS");
        interval = seconds ? atof(seconds) * 1e9 : 0;
    }
    if (!interval)
        return;
    uint64_t now = host_uptime_ns();
    if (!since)
        since = last = now;
    else
        frames++;
    if (now - last > slowest)
        slowest = now - last;
    last = now;
    if (now - since < interval)
        return;
    task_vm_info_data_t memory = { 0 };
    mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
    task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&memory, &count);
    rt_log("[fps] %.1f per second, slowest %.1f ms, memory %.2f GB\n", frames * 1e9 / (now - since), slowest / 1e6,
           memory.phys_footprint / 1e9);
    since = now;
    slowest = frames = 0;
}

static void T_IDXGISwapChain_Present(CPU *c, uint64_t target) {
    HRESULT result = ((HRESULT (*)(void *, UINT, UINT))target)(ARGUMENT(void *, 0), ARGUMENT(UINT, 1), ARGUMENT(UINT, 2));
    static int shown;
    if (!(ARGUMENT(UINT, 2) & DXGI_PRESENT_TEST)) {
        if (!shown++)
            rt_log("[d3d12] first frame\n");
        count_frame();
    }
    RETURN(result);
}

// In every frame the game's drawing thread waits with an event until the graphics chip has finished the frame before. When
// that is, the pause before a frame has to know (w3_dlss.cpp). Mullion sets the event with mullion_host_set_event.
int w3_is_drawing_thread(void);
void w3_drawing_goes_on(void);
static _Atomic uint64_t event_of_drawing;

static void T_ID3D12Fence_SetEventOnCompletion(CPU *c, uint64_t target) {
    HANDLE event = ARGUMENT(HANDLE, 2), own_event = NULL;
    // Without an event the method itself waits, and nothing else runs on this thread meanwhile. If it is the Mac's main
    // thread, that may be for ever: Mullion's threads need that one to show a picture. The runtime's waits let them have it.
    if (!event && pthread_main_np())
        event = own_event = mullion_host_create_event(0, 0);
    else if (event && w3_is_drawing_thread())
        atomic_store(&event_of_drawing, G(event));
    HRESULT result = ((HRESULT (*)(void *, UINT64, HANDLE))target)(ARGUMENT(void *, 0), ARGUMENT(UINT64, 1), event);
    if (own_event) {
        if (SUCCEEDED(result))
            mullion_host_wait(own_event, INFINITE);
        mullion_host_close_handle(own_event);
    }
    RETURN(result);
}

// The game called `target`, an address that is no translated function. Answers whether it was one of Mullion's.
static int call_known_function(CPU *c, uint64_t target) {
    KnownFunction *function = find_known(target);
    if (!function) {
        Dl_info info;
        if (dladdr(PTR(target), &info) && info.dli_sname)
            rt_log("[d3d12] the game called %s, of an object the bridge has not adopted for that interface\n", info.dli_sname);
        return 0;
    }
    function->shim(c, target);
    c->rsp += 8;   // the return address the game's call pushed
    return 1;
}

#include "d3d12_thunks.h"

#define INTERFACE_COUNT (sizeof bridge_interfaces / sizeof bridge_interfaces[0])

// Are these versions of one interface, such as ID3D12Device and ID3D12Device12?
static int same_but_version(const char *a, const char *b) {
    size_t length_a = strlen(a), length_b = strlen(b);
    while (isdigit((unsigned char)a[length_a - 1]))
        length_a--;
    while (isdigit((unsigned char)b[length_b - 1]))
        length_b--;
    return length_a == length_b && !memcmp(a, b, length_a);
}

// The version of `interface` with the most methods that starts with those of `interface` and that the object answers for
// with this same address, so that its table has them all.
static const BridgeInterface *newest_interface(IUnknown *object, const BridgeInterface *interface) {
    const BridgeInterface *newest = interface;
    for (size_t k = 0; k < INTERFACE_COUNT; k++) {
        const BridgeInterface *candidate = bridge_interfaces[k];
        if (candidate->method_count <= newest->method_count || !same_but_version(candidate->name, interface->name))
            continue;
        int same = 0;
        while (same < interface->method_count && candidate->methods[same].shim == interface->methods[same].shim)
            same++;
        IUnknown *found = NULL;
        if (same < interface->method_count ||
            FAILED(object->lpVtbl->QueryInterface(object, &candidate->iid, (void **)&found)))
            continue;
        if (found == object)
            newest = candidate;
        found->lpVtbl->Release(found);
    }
    return newest;
}

static void bridge_adopt_by_iid(const GUID *iid, void **object) {
    if (!object || !*object)
        return;
    for (size_t k = 0; k < INTERFACE_COUNT; k++)
        if (!memcmp(iid, &bridge_interfaces[k]->iid, sizeof *iid)) {
            adopt_object(*object, bridge_interfaces[k]);
            return;
        }
    rt_log("[d3d12] the game was given an interface the bridge has no functions for: "
           "{%08x-%04x-%04x-%02x%02x-%02x%02x%02x%02x%02x%02x}\n",
           (unsigned)iid->Data1, iid->Data2, iid->Data3, iid->Data4[0], iid->Data4[1], iid->Data4[2], iid->Data4[3],
           iid->Data4[4], iid->Data4[5], iid->Data4[6], iid->Data4[7]);
}

// ---------------- Mullion's libraries ----------------

#define HOST_FUNCTIONS(X)                                                                                              \
    X(dxgi, CreateDXGIFactory)                                                                                         \
    X(dxgi, CreateDXGIFactory1)                                                                                        \
    X(dxgi, CreateDXGIFactory2)                                                                                        \
    X(d3d12, D3D12CreateDevice)                                                                                        \
    X(d3d12, D3D12GetDebugInterface)                                                                                   \
    X(d3d12, D3D12SerializeRootSignature)                                                                              \
    X(d3d12, D3D12SerializeVersionedRootSignature)                                                                     \
    X(d3d12, D3D12CreateRootSignatureDeserializer)                                                                     \
    X(d3d12, D3D12CreateVersionedRootSignatureDeserializer)
#define DECLARE(library, name) static __typeof__(&name) host_##name;
HOST_FUNCTIONS(DECLARE)
static pthread_once_t libraries_once = PTHREAD_ONCE_INIT;

// The folder with Mullion's libraries: RT_MULLION_DIR, the app's Contents/Frameworks/mullion, or mullion/ next to the
// executable (a build folder).
static int find_libraries(char *folder, size_t size) {
    const char *named = getenv("RT_MULLION_DIR");
    if (named && *named) {
        snprintf(folder, size, "%s", named);
        return 1;
    }
    char executable[PATH_MAX];
    if (!host_executable_path(executable, sizeof executable))
        return 0;
    char *slash = strrchr(executable, '/');
    if (!slash)
        return 0;
    *slash = 0;
    const char *places[] = { "/../Frameworks/mullion", "/mullion" };
    for (size_t k = 0; k < sizeof places / sizeof places[0]; k++) {
        char library[PATH_MAX];
        snprintf(library, sizeof library, "%s%s/d3d12core.dylib", executable, places[k]);
        if (!access(library, R_OK)) {
            snprintf(folder, size, "%s%s", executable, places[k]);
            return 1;
        }
    }
    return 0;
}

static void *open_library(const char *folder, const char *name) {
    char path[PATH_MAX];
    snprintf(path, sizeof path, "%s/%s", folder, name);
    void *library = dlopen(path, RTLD_NOW | RTLD_GLOBAL);
    if (!library)
        rt_log("[d3d12] %s\n", dlerror());
    return library;
}

// Mullion's logs and its cache of converted shaders go to the port's own folders. By default they would go to the
// current folder and to the user's cache folder.
static void set_folder(const char *variable, const char *below_home) {
    char folder[PATH_MAX];
    const char *home = getenv("HOME");
    if (getenv(variable) || !home)
        return;
    snprintf(folder, sizeof folder, "%s/Library/%s/%s", home, below_home, rt_game.data_name);
    char *slash = strrchr(folder, '/');
    *slash = 0;
    mkdir(folder, 0755);
    *slash = '/';
    mkdir(folder, 0755);
    setenv(variable, folder, 1);
}

static void open_libraries(void) {
    char folder[PATH_MAX];
    if (!find_libraries(folder, sizeof folder)) {
        rt_log("[d3d12] no Mullion libraries next to the program; Direct3D 12 calls will fail\n");
        return;
    }
    set_folder("MULLION_LOG_PATH", "Logs");
    set_folder("MULLION_SHADER_CACHE_PATH", "Caches");
    // In this order: d3d12core needs dxgi and both need winemetal, which the loader finds by name once it is loaded.
    void *winemetal = open_library(folder, "winemetal.dylib");
    void *dxgi = open_library(folder, "dxgi.dylib");
    void *d3d12 = open_library(folder, "d3d12core.dylib");
    if (!winemetal || !dxgi || !d3d12)
        return;
#define FIND(library, name) host_##name = (__typeof__(host_##name))dlsym(library, #name);
    HOST_FUNCTIONS(FIND)
    rt_unknown_call = call_known_function;
    rt_log("[d3d12] Direct3D 12 on Mullion, from %s\n", folder);
}

// ---------------- the libraries' functions, called by the game ----------------
// The game takes them from Streamline's sl.interposer.dll, which on Windows passes them on to d3d12.dll and dxgi.dll.

#define E_FAIL_GUEST 0x80004005u
#define EXPORT(dll, name)                                                                                              \
    void I_##dll##_dll_##name(CPU *c) {                                                                                \
        pthread_once(&libraries_once, open_libraries);                                                                 \
        if (host_##name)                                                                                               \
            call_##name(c);                                                                                            \
        else                                                                                                           \
            RET(E_FAIL_GUEST);                                                                                         \
    }

// Functions of the form (first arguments..., IID, object out)
#define CALL_WITH_IID(name, iid_position, ...)                                                                         \
    static void call_##name(CPU *c) {                                                                                  \
        HRESULT result = host_##name(__VA_ARGS__ ARGUMENT(REFIID, iid_position), ARGUMENT(void **, iid_position + 1)); \
        if (SUCCEEDED(result))                                                                                         \
            bridge_adopt_by_iid(ARGUMENT(const GUID *, iid_position), ARGUMENT(void **, iid_position + 1));            \
        rt_log("[d3d12] %s -> 0x%x\n", #name, (unsigned)result);                                                       \
        RETURN(result);                                                                                                \
    }
#define COMMA ,

CALL_WITH_IID(CreateDXGIFactory, 0)
CALL_WITH_IID(CreateDXGIFactory1, 0)
CALL_WITH_IID(CreateDXGIFactory2, 1, ARGUMENT(UINT, 0) COMMA)
CALL_WITH_IID(D3D12GetDebugInterface, 0)
CALL_WITH_IID(D3D12CreateRootSignatureDeserializer, 2, ARGUMENT(const void *, 0) COMMA ARGUMENT(SIZE_T, 1) COMMA)
CALL_WITH_IID(D3D12CreateVersionedRootSignatureDeserializer, 2, ARGUMENT(const void *, 0) COMMA ARGUMENT(SIZE_T, 1) COMMA)

static void call_D3D12CreateDevice(CPU *c) {
    D3D_FEATURE_LEVEL level = ARGUMENT(D3D_FEATURE_LEVEL, 1);
    void **device = ARGUMENT(void **, 3);
    HRESULT result = host_D3D12CreateDevice(ARGUMENT(IUnknown *, 0), level, ARGUMENT(REFIID, 2), device);
    if (device && SUCCEEDED(result))
        bridge_adopt_by_iid(ARGUMENT(const GUID *, 2), device);
    rt_log("[d3d12] D3D12CreateDevice(level 0x%x%s) -> 0x%x\n", level, device ? "" : ", only a check", (unsigned)result);
    RETURN(result);
}

static void call_D3D12SerializeRootSignature(CPU *c) {
    ID3D10Blob **blob = ARGUMENT(ID3D10Blob **, 2), **error = ARGUMENT(ID3D10Blob **, 3);
    HRESULT result = host_D3D12SerializeRootSignature(ARGUMENT(const D3D12_ROOT_SIGNATURE_DESC *, 0),
                                                      ARGUMENT(D3D_ROOT_SIGNATURE_VERSION, 1), blob, error);
    bridge_adopt((void **)(SUCCEEDED(result) ? blob : error), 1, &I_ID3D10Blob);
    RETURN(result);
}

static void call_D3D12SerializeVersionedRootSignature(CPU *c) {
    ID3D10Blob **blob = ARGUMENT(ID3D10Blob **, 1), **error = ARGUMENT(ID3D10Blob **, 2);
    HRESULT result =
        host_D3D12SerializeVersionedRootSignature(ARGUMENT(const D3D12_VERSIONED_ROOT_SIGNATURE_DESC *, 0), blob, error);
    bridge_adopt((void **)(SUCCEEDED(result) ? blob : error), 1, &I_ID3D10Blob);
    RETURN(result);
}

EXPORT(sl_interposer, CreateDXGIFactory)
EXPORT(sl_interposer, CreateDXGIFactory1)
EXPORT(sl_interposer, CreateDXGIFactory2)
EXPORT(sl_interposer, D3D12CreateDevice)
EXPORT(sl_interposer, D3D12SerializeRootSignature)
EXPORT(sl_interposer, D3D12SerializeVersionedRootSignature)
EXPORT(dxgi, CreateDXGIFactory)
EXPORT(dxgi, CreateDXGIFactory1)
EXPORT(dxgi, CreateDXGIFactory2)
EXPORT(d3d12, D3D12CreateDevice)
EXPORT(d3d12, D3D12GetDebugInterface)
EXPORT(d3d12, D3D12SerializeRootSignature)
EXPORT(d3d12, D3D12SerializeVersionedRootSignature)
EXPORT(d3d12, D3D12CreateRootSignatureDeserializer)
EXPORT(d3d12, D3D12CreateVersionedRootSignatureDeserializer)

// ---------------- what Mullion asks the program (mullion_host.h) ----------------

void I_kernel32_dll_CreateEventW(CPU *c);
void I_kernel32_dll_SetEvent(CPU *c);
void I_kernel32_dll_CreateSemaphoreW(CPU *c);
void I_kernel32_dll_ReleaseSemaphore(CPU *c);
void I_kernel32_dll_DuplicateHandle(CPU *c);
void I_kernel32_dll_CloseHandle(CPU *c);
void I_user32_dll_IsIconic(CPU *c);
int rt_window_client_size(uint64_t hwnd, int *width, int *height);   // window.c
void *rt_window_metal_layer(uint64_t hwnd);
extern uint64_t rt_last_surface_hwnd;   // vulkan.c: the window that gets scripted keys and news about controllers
uint64_t rt_monitor_handle(int index);   // display.c
int rt_monitor_rect(uint64_t monitor, int32_t rect[4]);
int rt_monitor_mode(uint64_t monitor, int number, uint32_t *width, uint32_t *height, uint32_t *hertz);
void display_set_mode(uint32_t width, uint32_t height);

// Calls one of the runtime's Windows functions, which find their arguments in a CPU's registers.
static uint64_t call_windows(void (*function)(CPU *c), uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3) {
    CPU cpu;
    cpu.rcx = a0;
    cpu.rdx = a1;
    cpu.r8 = a2;
    cpu.r9 = a3;
    cpu.rax = 0;
    function(&cpu);
    return cpu.rax;
}

void *mullion_host_create_event(int manual_reset, int signaled) {
    return PTR(call_windows(I_kernel32_dll_CreateEventW, 0, (uint64_t)manual_reset, (uint64_t)signaled, 0));
}

int mullion_host_set_event(void *handle) {
    uint64_t event = G(handle);
    if (event && atomic_compare_exchange_strong(&event_of_drawing, &event, 0))
        w3_drawing_goes_on();
    return (int)call_windows(I_kernel32_dll_SetEvent, G(handle), 0, 0, 0);
}

void *mullion_host_create_semaphore(int32_t count, int32_t maximum) {
    return PTR(call_windows(I_kernel32_dll_CreateSemaphoreW, 0, (uint64_t)count, (uint64_t)maximum, 0));
}

int mullion_host_release_semaphore(void *handle, int32_t count, int32_t *previous) {
    return (int)call_windows(I_kernel32_dll_ReleaseSemaphore, G(handle), (uint64_t)count, G(previous), 0);
}

uint32_t mullion_host_wait(void *handle, uint32_t milliseconds) {
    uint64_t number = G(handle);
    return h_wait(1, &number, 0, milliseconds);
}

void *mullion_host_duplicate_handle(void *handle) {
    uint64_t copy = 0;
    call_windows(I_kernel32_dll_DuplicateHandle, ~0ull, G(handle), ~0ull, G(&copy));
    return PTR(copy);
}

int mullion_host_close_handle(void *handle) {
    return (int)call_windows(I_kernel32_dll_CloseHandle, G(handle), 0, 0, 0);
}

// The game's threads have ids that are multiples of 4; Mullion's own get odd ones.
uint32_t mullion_host_thread_id(void) {
    uint32_t id = rt_thread_id();
    if (id)
        return id;
    uint64_t of_macos = 0;
    pthread_threadid_np(NULL, &of_macos);
    return (uint32_t)of_macos << 1 | 1;
}

uint64_t mullion_host_nanoseconds(void) {
    return host_uptime_ns();   // as QueryPerformanceCounter (kernel32.c)
}

int mullion_host_window_size(void *window, uint32_t *width, uint32_t *height) {
    int client_width, client_height;
    if (!rt_window_client_size(G(window), &client_width, &client_height))
        return 0;
    *width = (uint32_t)client_width;
    *height = (uint32_t)client_height;
    return 1;
}

int mullion_host_window_minimized(void *window) {
    return (int)call_windows(I_user32_dll_IsIconic, G(window), 0, 0, 0);
}

// As MonitorFromWindow answers the game: every window is on the primary monitor.
void *mullion_host_window_monitor(void *window) {
    (void)window;
    return PTR(rt_monitor_handle(0));
}

void *mullion_host_monitor(uint32_t index) {
    return PTR(rt_monitor_handle((int)index));
}

int mullion_host_monitor_rect(void *monitor, int32_t rect[4]) {
    return rt_monitor_rect(G(monitor), rect);
}

int mullion_host_monitor_mode(void *monitor, uint32_t number, uint32_t *width, uint32_t *height, uint32_t *hertz) {
    return rt_monitor_mode(G(monitor), number == 0xFFFFFFFFu ? -1 : (int)number, width, height, hertz);
}

// "Full Screen" in the game's menu. The Mac's screen keeps its mode; the runtime makes the picture as large as the screen.
int mullion_host_set_monitor_mode(void *monitor, uint32_t width, uint32_t height, uint32_t hertz) {
    (void)hertz;
    if (G(monitor) != rt_monitor_handle(0))
        return 0;
    display_set_mode(width, height);
    return 1;
}

// ---------------- the game's window ----------------
// Mullion gets a window's Metal layer as from Wine's Mac driver, by these functions. The layer is the window's own,
// which the runtime made with it. The "metal view" they speak of is the NSView it belongs to: Mullion follows that
// view's window.

struct macdrv_win_data {
    void *hwnd;
    void *cocoa_window;
    void *cocoa_view;
    void *client_cocoa_view;   // the only member Mullion reads: here, the window's handle
};

// The Objective-C runtime, declared here: its own headers define BOOL differently from the Windows headers.
void objc_msgSend(void);
void *sel_registerName(const char *name);
void objc_setAssociatedObject(void *object, const void *key, void *value, uintptr_t policy);
void *objc_getAssociatedObject(void *object, const void *key);
static const char layer_key;

static void *ask(void *object, const char *property) {
    return ((void *(*)(void *, void *))objc_msgSend)(object, sel_registerName(property));
}

struct macdrv_win_data *get_win_data(void *hwnd) {
    struct macdrv_win_data *data = calloc(1, sizeof *data);
    data->hwnd = hwnd;
    data->client_cocoa_view = hwnd;
    return data;
}

void release_win_data(struct macdrv_win_data *data) {
    free(data);
}

void *macdrv_view_create_metal_view(void *hwnd, void *metal_device) {
    void *layer = rt_window_metal_layer(G(hwnd));
    if (!layer) {
        rt_log("[d3d12] no Metal layer for the window 0x%llx of a swap chain\n", (unsigned long long)G(hwnd));
        return NULL;
    }
    rt_last_surface_hwnd = G(hwnd);
    ((void (*)(void *, void *, void *))objc_msgSend)(layer, sel_registerName("setDevice:"), metal_device);
    // a view is the delegate of its layer; the runtime may draw to a layer inside that one
    void *view = ask(layer, "delegate");
    if (!view)
        view = ask(ask(layer, "superlayer"), "delegate");
    if (view)
        objc_setAssociatedObject(view, &layer_key, layer, 0);   // not kept: the layer lives as long as the view
    return view;
}

void *macdrv_view_get_metal_layer(void *view) {
    return objc_getAssociatedObject(view, &layer_key);
}

void macdrv_view_release_metal_view(void *view) {
    (void)view;   // it stays the window's
}
