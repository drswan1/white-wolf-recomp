// Stand-ins for the game's online libraries: REDGalaxy64.dll (GOG's Galaxy SDK for CD PROJEKT RED: signing in, friends,
// saves in the cloud, telemetry) and libcurl.dll. The port is offline (docs/recon/T0.3-runtime-surface.md): nobody is
// signed in, nothing is sent, and every request fails the way it does on a PC without a network.
// Tested by port/tests/windows/online.cpp.
#include <pthread.h>
#include <string.h>
#include "rt.h"

// ---- REDGalaxy ----
// The library hands out one object for each area. The game calls their methods through their tables, and after a request
// it asks GetError() whether the last call on this thread failed. The slots below are those that the exe calls; what
// they are for is clear from the public Galaxy SDK and from how the exe uses the result.
#define SLOTS 48

typedef struct {
    uint64_t table;   // what a C++ object starts with
    uint64_t slots[SLOTS];
} Area;

static _Thread_local int failed;

static void fails(CPU *c) {
    failed = 1;
    RET(0);
}
static void says_no(CPU *c) {
    failed = 0;
    RET(0);
}
static void no_id(CPU *c) {   // returns an 8-byte GalaxyID, for which the caller gives the place
    failed = 1;
    wr64(A1, 0);
    RET(A1);
}
static void no_text(CPU *c) {   // (buffer, size)
    failed = 1;
    if (A1 && (uint32_t)A2)
        wr8(A1, 0);
    RET(0);
}
static void no_text_for_key(CPU *c) {   // (key, buffer, size)
    failed = 1;
    if (A2 && (uint32_t)A3)
        wr8(A2, 0);
    RET(0);
}

static Area error, listener_registrar, user, friends, telemetry, cloud_storage, utils;

static void set_up(Area *area, const char *name, gfn other_methods) {
    area->table = G(area->slots);
    uint64_t address = rt_host_fn(other_methods, name);
    for (int i = 0; i < SLOTS; i++)
        area->slots[i] = address;
}

static void set_up_all(void) {
    set_up(&error, "redgalaxy IError", says_no);
    set_up(&listener_registrar, "redgalaxy IListenerRegistrar", says_no);   // there is never anything to tell
    set_up(&user, "redgalaxy IUser", fails);
    user.slots[1] = rt_host_fn(says_no, "redgalaxy IUser::SignedIn");
    user.slots[2] = rt_host_fn(no_id, "redgalaxy IUser::GetGalaxyID");
    user.slots[19] = user.slots[21] = rt_host_fn(no_text, "redgalaxy IUser: a text");
    set_up(&friends, "redgalaxy IFriends", fails);
    friends.slots[2] = rt_host_fn(no_text, "redgalaxy IFriends: the own name");
    set_up(&telemetry, "redgalaxy ITelemetry", fails);
    telemetry.slots[2] = rt_host_fn(says_no, "redgalaxy ITelemetry: is it on");
    telemetry.slots[17] = rt_host_fn(no_text, "redgalaxy ITelemetry: the visit's ID");
    telemetry.slots[19] = rt_host_fn(no_text_for_key, "redgalaxy ITelemetry: a setting");
    set_up(&cloud_storage, "redgalaxy ICloudStorage", fails);
    set_up(&utils, "redgalaxy IUtils", fails);
}

#define GALAXY(name) void I_redgalaxy64_dll__##name(CPU *c)
#define HANDS_OUT(name, area)                                                                                          \
    GALAXY(name) { hand_out(c, &area); }

static void hand_out(CPU *c, Area *area) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, set_up_all);
    failed = 0;
    RET(G(area));
}

HANDS_OUT(ListenerRegistrar_api_redgalaxy__YAPEAVIListenerRegistrar_12_XZ, listener_registrar)
HANDS_OUT(User_api_redgalaxy__YAPEAVIUser_12_XZ, user)
HANDS_OUT(Friends_api_redgalaxy__YAPEAVIFriends_12_XZ, friends)
HANDS_OUT(Telemetry_api_redgalaxy__YAPEAVITelemetry_12_XZ, telemetry)
HANDS_OUT(CloudStorage_api_redgalaxy__YAPEAVICloudStorage_12_XZ, cloud_storage)
HANDS_OUT(Utils_api_redgalaxy__YAPEAVIUtils_12_XZ, utils)
GALAXY(GetError_api_redgalaxy__YAPEBVIError_12_XZ) {
    if (!failed) {
        RET(0);
        return;
    }
    hand_out(c, &error);
}
GALAXY(Init_api_redgalaxy__YAXAEBUInitOptions_12__Z) {
    rt_log("[online] REDGalaxy: offline, nobody is signed in and nothing is sent\n");
    failed = 0;
}
GALAXY(ProcessData_api_redgalaxy__YAXXZ) {
    failed = 0;
}
GALAXY(Shutdown_api_redgalaxy__YAXXZ) {
    failed = 0;
}

// ---- WinINet ----

// InternetGetConnectedState(*kind, 0)
#define INTERNET_CONNECTION_OFFLINE 0x20
void I_wininet_dll_InternetGetConnectedState(CPU *c) {
    if (A0)
        wr32(A0, INTERNET_CONNECTION_OFFLINE);
    RET(0);
}

// ---- libcurl ----
// Requests are accepted and end at once: the server's name can't be found. The numbers are those of curl.h.
#define CURLE_COULDNT_RESOLVE_HOST 6
#define CURLOPT_PRIVATE 10103
#define CURLINFO_PRIVATE 0x100015
#define CURLINFO_TYPE_MASK 0xF00000
#define CURLINFO_LONG 0x200000   // 32 bits on Windows; every other kind takes 64
#define CURLMSG_DONE 1

typedef struct Request {
    struct Request *next;   // in the list of requests that were sent
    uint64_t private_data;
    int told;               // the game knows that it ended
    struct {
        int32_t kind;
        uint64_t request;
        uint64_t result;
    } message;
} Request;
typedef struct {
    pthread_mutex_t lock;
    Request *sent;
} Requests;

#define CURL(name) void I_libcurl_dll_curl_##name(CPU *c)

CURL(global_init_mem) {
    RET(0);
}
CURL(global_cleanup) {
}
CURL(easy_init) {
    RET(G(calloc(1, sizeof(Request))));
}
CURL(easy_cleanup) {
    free(PTR(A0));
}
CURL(easy_setopt) {
    if ((int32_t)A1 == CURLOPT_PRIVATE)
        ((Request *)PTR(A0))->private_data = A2;
    RET(0);
}
CURL(easy_getinfo) {
    uint32_t info = (uint32_t)A1;
    if ((info & CURLINFO_TYPE_MASK) == CURLINFO_LONG)
        wr32(A2, 0);
    else
        wr64(A2, info == CURLINFO_PRIVATE ? ((Request *)PTR(A0))->private_data : 0);
    RET(0);
}
CURL(easy_strerror) {
    RET(G((uint32_t)A0 ? "Couldn't resolve host name" : "No error"));
}
CURL(multi_init) {
    Requests *requests = calloc(1, sizeof *requests);
    pthread_mutex_init(&requests->lock, NULL);
    RET(G(requests));
}
CURL(multi_cleanup) {
    free(PTR(A0));
    RET(0);
}
static void take_out(Requests *requests, Request *request) {
    for (Request **link = &requests->sent; *link; link = &(*link)->next)
        if (*link == request) {
            *link = request->next;
            return;
        }
}
CURL(multi_add_handle) {
    Requests *requests = PTR(A0);
    Request *request = PTR(A1);
    pthread_mutex_lock(&requests->lock);
    take_out(requests, request);
    request->told = 0;
    request->next = requests->sent;
    requests->sent = request;
    pthread_mutex_unlock(&requests->lock);
    RET(0);
}
CURL(multi_remove_handle) {
    Requests *requests = PTR(A0);
    pthread_mutex_lock(&requests->lock);
    take_out(requests, PTR(A1));
    pthread_mutex_unlock(&requests->lock);
    RET(0);
}
CURL(multi_perform) {
    if (A1)
        wr32(A1, 0);
    RET(0);
}
CURL(multi_info_read) {
    Requests *requests = PTR(A0);
    Request *ended = NULL;
    uint32_t left = 0;
    pthread_mutex_lock(&requests->lock);
    for (Request *request = requests->sent; request; request = request->next) {
        if (request->told)
            continue;
        if (ended)
            left++;
        else
            ended = request;
    }
    if (ended) {
        ended->told = 1;
        ended->message.kind = CURLMSG_DONE;
        ended->message.request = G(ended);
        ended->message.result = CURLE_COULDNT_RESOLVE_HOST;
    }
    pthread_mutex_unlock(&requests->lock);
    if (A1)
        wr32(A1, left);
    RET(ended ? G(&ended->message) : 0);
}

// curl_easy_escape(request, text, length): %XX for everything but letters, digits and -._~
CURL(easy_escape) {
    const uint8_t *text = PTR(A1);
    size_t length = (uint32_t)A2 ? (uint32_t)A2 : strlen((const char *)text);
    char *out = malloc(3 * length + 1), *end = out;
    for (size_t i = 0; i < length; i++) {
        uint8_t b = text[i];
        if ((b >= '0' && b <= '9') || (b >= 'A' && b <= 'Z') || (b >= 'a' && b <= 'z') || (b && strchr("-._~", b)))
            *end++ = (char)b;
        else
            end += snprintf(end, 4, "%%%02X", b);
    }
    *end = 0;
    RET(G(out));
}
CURL(free) {
    free(PTR(A0));
}

typedef struct List {
    char *text;
    struct List *next;
} List;
CURL(slist_append) {
    List *added = calloc(1, sizeof *added), *first = PTR(A0), **link = &first;
    added->text = strdup(PTR(A1));
    while (*link)
        link = &(*link)->next;
    *link = added;
    RET(G(first));
}
CURL(slist_free_all) {
    for (List *list = PTR(A0), *next; list; list = next) {
        next = list->next;
        free(list->text);
        free(list);
    }
}
