// The game's calls as a tree, to find out why it does something. For a build with tracing (port/build.py compile
// --trace), in which the compiler calls the two functions at the end of this file at the start and end of every
// translated function.
//   W3R_TRACE=ADDRESS[,DEPTH[,THREAD]]   the calls made under the function at ADDRESS (hex), DEPTH levels deep (default 2),
//                                        with their arguments and results; only on that thread, if its id is given
//   W3R_BACKTRACE=ADDRESS                who called the function at ADDRESS: the return addresses on the stack, each time
#include <dlfcn.h>
#include <stdlib.h>
#include "game.h"
#include "rt.h"

static void *root, *backtrace_at;
static int depth_limit = 2;
static uint32_t only_thread;
static __thread int depth;      // calls below the root on this thread, counting the root; 0 outside
static __thread int hidden;     // calls below the depth limit that haven't returned yet

// is there a call instruction before this address?
static int follows_call(uint64_t a) {
    if (rd8(a - 5) == 0xE8 || (rd8(a - 6) == 0xFF && (rd8(a - 5) & 0x38) == 0x10))   // call address, call [address]
        return 1;
    for (int length = 2; length <= 4; length++)                                       // call register, call [register+n]
        if (rd8(a - length) == 0xFF && (rd8(a - length + 1) & 0x38) == 0x10)
            return 1;
    return 0;
}

// The return addresses on the stack, the latest first, each with the function it is in. Old values that are still on the
// stack show up as well.
static void show_callers(CPU *c) {
    char line[4096];
    size_t used = 0;
    for (uint64_t slot = c->rsp; slot < c->stack_hi && used < sizeof line - 64; slot += 8) {
        uint64_t value = rd64(slot);
        if (value < gfuncs[0].addr + 8 || value > gfuncs[ngfuncs - 1].addr || !follows_call(value))
            continue;
        int low = 0, high = ngfuncs - 1;
        while (low < high) {
            int middle = (low + high + 1) / 2;
            if (gfuncs[middle].addr <= value)
                low = middle;
            else
                high = middle - 1;
        }
        used += (size_t)snprintf(line + used, sizeof line - used, " F_%llx+%llx", (unsigned long long)gfuncs[low].addr,
                                 (unsigned long long)(value - gfuncs[low].addr));
    }
    rt_log("[trace] callers:%s\n", line);
}

static void *code_of(uint64_t address) {
    for (int i = 0; i < ngfuncs; i++)
        if (gfuncs[i].addr == address)
            return (void *)gfuncs[i].fn;
    fprintf(stderr, "[trace] no function starts at %llx\n", (unsigned long long)address);
    return NULL;
}

__attribute__((constructor)) static void trace_start(void) {
    const char *text = rt_game_env("BACKTRACE");
    if (text)
        backtrace_at = code_of(strtoull(text, NULL, 16));
    text = rt_game_env("TRACE");
    if (!text)
        return;
    char *rest;
    uint64_t address = strtoull(text, &rest, 16);
    if (*rest == ',')
        depth_limit = (int)strtol(rest + 1, &rest, 10);
    if (*rest == ',')
        only_thread = (uint32_t)strtoul(rest + 1, &rest, 10);
    root = code_of(address);
}

// F_<address> or I_<dll>_dll_<name>; NULL for the small helpers of the translated code (cpu.h), which are left out
static const char *name_of(void *function) {
    Dl_info info;
    if (!dladdr(function, &info) || !info.dli_sname || (info.dli_sname[0] != 'F' && info.dli_sname[0] != 'I'))
        return NULL;
    return info.dli_sname;
}

__attribute__((no_instrument_function)) void __cyg_profile_func_enter(void *function, void *caller) {
    if (backtrace_at && function == backtrace_at && rt_cur())
        show_callers(rt_cur());
    if (!root || (!depth && function != root) || (only_thread && rt_thread_id() != only_thread))
        return;
    if (depth == depth_limit) {
        hidden++;
        return;
    }
    const char *name = name_of(function);
    if (!name)
        return;
    depth++;
    CPU *c = rt_cur();
    if (c)
        rt_log("[trace] %*s%s(%llx, %llx, %llx, %llx)\n", 2 * depth, "", name, (unsigned long long)c->rcx,
               (unsigned long long)c->rdx, (unsigned long long)c->r8, (unsigned long long)c->r9);
}

__attribute__((no_instrument_function)) void __cyg_profile_func_exit(void *function, void *caller) {
    if (!depth)
        return;
    if (hidden) {
        hidden--;
        return;
    }
    const char *name = name_of(function);
    if (!name)
        return;
    CPU *c = rt_cur();
    if (c)
        rt_log("[trace] %*s%s = %llx\n", 2 * depth, "", name, (unsigned long long)c->rax);
    depth--;
}
