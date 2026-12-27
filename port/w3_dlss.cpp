// DLSS for the recompiled game, done by Apple's MetalFX.
//
// The Witcher 3 reaches DLSS through NVIDIA's Streamline (sl.interposer.dll). For each frame it gives the camera's jitter
// and the scale of the motion vectors, names four pictures (color, depth, motion and the one to fill) and asks for the
// upscaled picture. Mullion's command lists offer the same from MetalFX's temporal scaler (IMTLD3D12CommandListExt).
// This file is the part between the two. How the values belong together: Streamline's source/plugins/sl.dlss/dlssEntry.cpp
// and Mullion's src/nvngx/nvngx_d3d12.cpp.
//
// Reflex, NVIDIA's way to shorten the time from a movement of the mouse to the picture, is here too ("the pause before a
// frame"). The game also numbers its frames with Reflex's markers, and without numbers it never gives the values above.
// Streamline's other features (frame generation, ray reconstruction) are answered as on a graphics card without them.
// Interface: port/streamline, NVIDIA's own header files. The Direct3D 12 and DXGI functions of the same library are in
// w3_d3d12.c.
#include <algorithm>
#include <math.h>
#include <pthread.h>
#include <sys/event.h>
#define WIDL_EXPLICIT_AGGREGATE_RETURNS   // as Mullion is built: a method fills the structure it returns
// the Windows headers first: rt.h's short macro names (A0, G, PTR...) must not reach them
#include <windows.h>
#include <d3d12.h>
#include "d3d12/d3d12_interfaces.hpp"
#define HRESULT StreamlineHRESULT   // sl_core_types.h defines it anew, with a Mac's long; nothing here uses that
#include "sl.h"
#include "sl_dlss.h"
#include "sl_reflex.h"
#undef HRESULT
extern "C" {
#include "host/time.h"
#include "rt.h"
}

using sl::Result;

#define SL(name) extern "C" void I_sl_interposer_dll_##name(CPU *c)

namespace {

template <class T> T *argument(uint64_t address) {
    return static_cast<T *>(PTR(address));
}

// ---------------- frames ----------------

// sl::FrameToken as the game's code sees it: a class with one virtual function, which gives the frame's number.
struct Token {
    uint64_t functions = 0;
    sl::BaseStructure head{sl::FrameToken::s_structType, sl::kStructVersion1};
    uint32_t number = 0;
};
static_assert(offsetof(Token, number) == sizeof(sl::FrameToken));

Token tokens[64];
uint32_t last_token;
uint64_t token_functions[1];

void token_number(CPU *c) {
    RET(argument<Token>(A0)->number);
}

// ---------------- views ----------------

// What the game has said about one of its views.
struct View {
    bool used = false;
    uint32_t id = 0;
    sl::DLSSOptions options;
    // the constants of the last frames: the game's main thread gives them ahead of the thread that draws
    struct {
        bool known = false;
        uint32_t frame = 0;
        sl::Constants constants;
    } frames[8];
    // by sl::BufferType; the four that DLSS needs are the first ones
    struct Picture {
        ID3D12Resource *resource = nullptr;
        sl::Extent part;
    } pictures[sl::kBufferTypeScalingOutputColor + 1];
    IMTLD3D12Upscaler *scaler = nullptr;
    uint32_t width = 0, height = 0;   // the sizes the log knows
};

View views[16];
pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;

// With the lock held.
View *find_view(const sl::ViewportHandle &viewport) {
    for (View &view : views) {
        if (!view.used) {
            view.used = true;
            view.id = viewport;
        }
        if (view.id == viewport)
            return &view;
    }
    static bool told;
    if (!told)
        rt_log("[vendor] DLSS: more than %zu views\n", sizeof(views) / sizeof(views[0]));
    told = true;
    return nullptr;
}

struct Locked {
    pthread_mutex_t &mutex;
    explicit Locked(pthread_mutex_t &mutex = lock) : mutex(mutex) { pthread_mutex_lock(&mutex); }
    ~Locked() { pthread_mutex_unlock(&mutex); }
};

Result refuse(uint32_t frame, Result result, const char *reason) {
    static int told;
    if (told++ < 5)
        rt_log("[vendor] DLSS: frame %u is not upscaled: %s\n", frame, reason);
    return result;
}

Result upscale(const sl::ViewportHandle &viewport, uint32_t frame, ID3D12GraphicsCommandList *list) {
    MTL_TEMPORAL_UPSCALE_D3D12_DESC desc{};
    View *view;
    {
        Locked locked;
        view = find_view(viewport);
        if (!view)
            return Result::eErrorInvalidParameter;
        const auto &known = view->frames[frame % (sizeof(view->frames) / sizeof(view->frames[0]))];
        if (!known.known || known.frame != frame)
            return refuse(frame, Result::eErrorMissingConstants, "the game gave no constants for it");
        const sl::Constants &constants = known.constants;

        desc.Color = view->pictures[sl::kBufferTypeScalingInputColor].resource;
        desc.Output = view->pictures[sl::kBufferTypeScalingOutputColor].resource;
        desc.Depth = view->pictures[sl::kBufferTypeDepth].resource;
        desc.MotionVector = view->pictures[sl::kBufferTypeMotionVectors].resource;
        if (!desc.Color || !desc.Output || !desc.Depth || !desc.MotionVector)
            return refuse(frame, Result::eErrorMissingInputParameter, "a picture is missing");

        // where the frame is in each of its textures
        D3D12_RESOURCE_DESC size;
        sl::Extent color = view->pictures[sl::kBufferTypeScalingInputColor].part;
        const sl::Extent depth = view->pictures[sl::kBufferTypeDepth].part;
        const sl::Extent motion = view->pictures[sl::kBufferTypeMotionVectors].part;
        if (!color) {
            desc.Color->GetDesc(&size);
            color = {0, 0, uint32_t(size.Width), size.Height};
        }
        desc.InputContentWidth = color.width;
        desc.InputContentHeight = color.height;
        desc.ColorOffsetX = color.left;
        desc.ColorOffsetY = color.top;
        desc.DepthOffsetX = depth.left;
        desc.DepthOffsetY = depth.top;
        desc.MotionVectorOffsetX = motion.left;
        desc.MotionVectorOffsetY = motion.top;
        desc.MotionVectorInDisplayRes = motion.width > color.width || motion.height > color.height;

        desc.AutoExposure = TRUE;   // the game names no exposure picture
        desc.PreExposure = view->options.preExposure > 0 ? view->options.preExposure : 1;
        desc.DepthReversed = constants.depthInverted == sl::eTrue;
        desc.InReset = constants.reset == sl::eTrue;
        desc.MotionVectorJittered = constants.motionVectorsJittered == sl::eTrue;
        desc.MotionVectorScaleX = constants.mvecScale.x * color.width;   // from parts of the picture to pixels
        desc.MotionVectorScaleY = constants.mvecScale.y * color.height;
        desc.JitterOffsetX = constants.jitterOffset.x;
        desc.JitterOffsetY = constants.jitterOffset.y;

        if (view->width != color.width || view->height != color.height) {
            view->width = color.width;
            view->height = color.height;
            desc.Output->GetDesc(&size);
            rt_log("[vendor] DLSS: %ux%u to %ux%u, by MetalFX\n", color.width, color.height, uint32_t(size.Width), size.Height);
        }
        for (View::Picture &picture : view->pictures)
            picture = {};   // each frame names its own
    }
    IMTLD3D12CommandListExt *extension = nullptr;
    if (FAILED(list->QueryInterface(IID_IMTLD3D12CommandListExt, (void **)&extension)))
        return refuse(frame, Result::eErrorInvalidIntegration, "not one of Mullion's command lists");
    HRESULT result = extension->TemporalUpscale(&desc, &view->scaler);   // only the thread that draws comes here
    extension->Release();
    return FAILED(result) ? refuse(frame, Result::eErrorNGXFailed, "Mullion or MetalFX refused it") : Result::eOk;
}

// ---------------- the features' own functions, which the game asks for by name ----------------

// The size to draw at for the size wanted: DLSS's, rounded up so that MetalFX's largest scale, 3, is never passed.
Result optimal_settings(const sl::DLSSOptions &options, sl::DLSSOptimalSettings &settings) {
    double scale;
    switch (options.mode) {
    case sl::DLSSMode::eMaxPerformance:
        scale = 2;
        break;
    case sl::DLSSMode::eBalanced:
        scale = 1 / .58;
        break;
    case sl::DLSSMode::eMaxQuality:
        scale = 1.5;
        break;
    case sl::DLSSMode::eUltraPerformance:
        scale = 3;
        break;
    case sl::DLSSMode::eUltraQuality:
        scale = 1.3;
        break;
    case sl::DLSSMode::eDLAA:
        scale = 1;
        break;
    default:
        return Result::eErrorInvalidParameter;
    }
    auto scaled = [](uint32_t size, double by) { return uint32_t(ceil(size / by - 1e-6)); };
    settings.optimalRenderWidth = scaled(options.outputWidth, scale);
    settings.optimalRenderHeight = scaled(options.outputHeight, scale);
    settings.optimalSharpness = 0;
    settings.renderWidthMin = scaled(options.outputWidth, 3);
    settings.renderHeightMin = scaled(options.outputHeight, 3);
    settings.renderWidthMax = options.outputWidth;
    settings.renderHeightMax = options.outputHeight;
    return Result::eOk;
}

void slDLSSGetOptimalSettings(CPU *c) {
    RET(optimal_settings(*argument<sl::DLSSOptions>(A0), *argument<sl::DLSSOptimalSettings>(A1)));
}

void slDLSSSetOptions(CPU *c) {
    Locked locked;
    View *view = find_view(*argument<sl::ViewportHandle>(A0));
    if (view)
        view->options = *argument<sl::DLSSOptions>(A1);
    RET(view ? Result::eOk : Result::eErrorInvalidParameter);
}

// slReflexGetState(ReflexState &state). As there is low latency, the game takes the player's choice from its menu, and
// leaves its frame limit to the pause below.
void slReflexGetState(CPU *c) {
    auto *state = argument<sl::ReflexState>(A0);
    state->lowLatencyAvailable = true;
    state->latencyReportAvailable = false;
    state->statsWindowMessage = 0;
    RET(Result::eOk);
}

// When the game reaches the steps of a frame, beside a recording of Mullion's (port/build.py run --profile) and with the
// same clock. tools/graphics/gpu_time.py finds out with it how old a picture is when it is finished.
FILE *steps_file;

void open_steps_file() {
    const char *mode = getenv("MULLION_DIAG"), *folder = getenv("MULLION_DIAG_PATH");
    char path[1024];
    if (!mode || strcmp(mode, "profile") || !folder || snprintf(path, sizeof(path), "%s/frames.tsv", folder) >= int(sizeof(path)))
        return;
    steps_file = fopen(path, "w");
    if (steps_file)
        setvbuf(steps_file, nullptr, _IOLBF, 4096);   // a run ends by being stopped
}

void note_step(uint32_t frame, const char *step) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, open_steps_file);
    if (steps_file)
        fprintf(steps_file, "%u\t%s\t%u\t%llu\n", frame, step, rt_thread_id(), host_uptime_ns());
}

// ---------------- Reflex: the pause before a frame ----------------

// The game's main thread takes the messages of its window, collects from them what the mouse and the keys did, asks for a
// pause (slReflexSleep), simulates a frame, and waits for the thread that draws. That one waits until the graphics chip has
// finished the frame before, takes the new one and hands its work over. As the chip is the slowest, the main thread waits
// long, with movements of the mouse that get old. "Low latency" turns this around: the main thread waits first, and has a
// frame ready just when the drawing thread can take it. The place for that is before the messages, not slReflexSleep.
// The same pause keeps the game's frame limit.
constexpr uint64_t MARGIN = 3000000;      // nanoseconds: a frame is to be ready so much earlier
constexpr uint64_t LONGEST = 100000000;   // no pause is longer

struct Frame {
    uint32_t number = 0;
    uint64_t begun = 0, simulated = 0;
    uint64_t used = 0;       // the main thread's processor time when it was simulated
    uint64_t work = 0;       // how long the main thread worked for it, without its waits
    uint64_t released = 0;   // when the graphics chip let the drawing thread go on to it
} frames[16];
bool low_latency;
uint64_t frame_limit;   // nanoseconds from the beginning of a frame to the next one's, at least
uint32_t main_thread, next_frame;   // it has asked for this one's pause (0: not yet)
uint32_t drawing_thread, drawn_frame;
int timers;
pthread_mutex_t pace = PTHREAD_MUTEX_INITIALIZER;   // for all these; Mullion's threads mustn't wait for the views' lock

Frame &frame_of(uint32_t number) {
    Frame &frame = frames[number % (sizeof(frames) / sizeof(frames[0]))];
    if (frame.number != number) {
        frame = {};
        frame.number = number;
    }
    return frame;
}

// When the main thread has to begin with a frame; 0 if that isn't known, for instance because the chip isn't the slowest.
uint64_t begin_at(uint32_t number) {
    uint64_t between = LONGEST, work = 0;
    for (uint32_t i = number - 1; i != number - 4; i--) {
        const uint64_t released = frame_of(i).released, before = frame_of(i - 1).released;
        if (!released || !before || !frame_of(i).work)
            return 0;
        between = std::min(between, released - before);
        work = std::max(work, frame_of(i).work);
    }
    return frame_of(number - 1).released + between - work - MARGIN;
}

// macOS ends an ordinary wait up to 10 ms late, to save power, and this one 0.05 ms at most.
void wait_until(uint64_t time) {
    const int64_t pause = int64_t(time - host_uptime_ns());
    if (pause <= 0)
        return;
    if (!timers)
        timers = kqueue();
    struct kevent64_s event;
    EV_SET64(&event, 1, EVFILT_TIMER, EV_ADD | EV_ONESHOT, NOTE_NSECONDS | NOTE_CRITICAL, pause, 0, 0, 0);
    kevent64(timers, &event, 1, &event, 1, 0, nullptr);
}

// slReflexSetOptions(options)
void slReflexSetOptions(CPU *c) {
    const auto &options = *argument<sl::ReflexOptions>(A0);
    const bool wanted = options.mode != sl::ReflexMode::eOff;
    const uint64_t limit = options.frameLimitUs * 1000ull;
    Locked locked(pace);
    if (wanted != low_latency || limit != frame_limit)
        rt_log("[vendor] Reflex: low latency %s, a frame takes %.1f ms at least\n", wanted ? "on" : "off", limit / 1e6);
    low_latency = wanted;
    frame_limit = limit;
    RET(Result::eOk);
}

// slReflexSleep(frame): the pause for this one is over already, and the next one's may come.
void slReflexSleep(CPU *c) {
    Locked locked(pace);
    main_thread = rt_thread_id();
    next_frame = argument<Token>(A0)->number + 1;
    RET(Result::eOk);
}

// slPCLSetMarker(marker, frame)
void slPCLSetMarker(CPU *c) {
    static const char *const steps[] = {"begun", "simulated", "drawing", "drawn", "handing-over", "handed-over"};
    const uint32_t number = argument<Token>(A1)->number;
    if (A0 < sizeof(steps) / sizeof(steps[0]))
        note_step(number, steps[A0]);
    Locked locked(pace);
    Frame &frame = frame_of(number);
    if (A0 == uint64_t(sl::PCLMarker::eSimulationEnd)) {
        frame.simulated = host_uptime_ns();
        frame.used = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID);
    } else if (A0 == uint64_t(sl::PCLMarker::eRenderSubmitStart)) {
        drawing_thread = rt_thread_id();
        drawn_frame = number;
    }
    RET(Result::eOk);
}

const struct {
    sl::Feature feature;
    const char *name;
    void (*function)(CPU *c);
} feature_functions[] = {
    {sl::kFeatureDLSS, "slDLSSGetOptimalSettings", slDLSSGetOptimalSettings},
    {sl::kFeatureDLSS, "slDLSSSetOptions", slDLSSSetOptions},
    {sl::kFeatureReflex, "slReflexGetState", slReflexGetState},
    {sl::kFeatureReflex, "slReflexSetOptions", slReflexSetOptions},
    {sl::kFeatureReflex, "slReflexSleep", slReflexSleep},
    {sl::kFeaturePCL, "slPCLSetMarker", slPCLSetMarker},
};

bool is_there(sl::Feature feature) {
    return feature == sl::kFeatureDLSS || feature == sl::kFeatureReflex || feature == sl::kFeaturePCL;
}

} // namespace

// From the framework: a thread of the game is about to look for new messages. If it is the main thread and the last frame is
// simulated, a frame begins. (Now and then the main thread also takes messages in the middle of a simulation.)
extern "C" void rt_before_messages(void) {
    uint32_t number;
    uint64_t begin = 0;
    {
        Locked locked(pace);
        number = next_frame;
        if (!number || rt_thread_id() != main_thread)
            return;
        Frame &last = frame_of(number - 1);
        if (!last.simulated)
            return;
        next_frame = 0;
        if (last.begun)
            last.work = last.simulated - last.begun + clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - last.used;
        if (low_latency)
            begin = begin_at(number);
        if (last.begun)
            begin = std::max(begin, last.begun + frame_limit);
    }
    note_step(number, "waiting");
    wait_until(begin);
    note_step(number, "waited");
    Locked locked(pace);
    frame_of(number).begun = host_uptime_ns();
}

// From w3_d3d12.c: a thread of the game is about to wait for the graphics chip. Is it the one that draws?
extern "C" int w3_is_drawing_thread(void) {
    Locked locked(pace);
    return drawing_thread && rt_thread_id() == drawing_thread;
}

// And now the chip has finished the frame before.
extern "C" void w3_drawing_goes_on(void) {
    Locked locked(pace);
    frame_of(drawn_frame + 1).released = host_uptime_ns();
}

// ---------------- Streamline ----------------

SL(slInit) {
    token_functions[0] = rt_host_fn(token_number, "sl::FrameToken::operator uint32_t");
    for (Token &token : tokens)
        token.functions = G(token_functions);
    RET(Result::eOk);
}

SL(slSetD3DDevice) {
    rt_log("[vendor] slSetD3DDevice: DLSS, Reflex and PCL are here, the rest of Streamline isn't\n");
    RET(Result::eOk);
}

SL(slShutdown) {
    Locked locked;
    for (View &view : views)
        if (view.scaler) {
            view.scaler->Destroy();
            view.scaler = nullptr;
        }
    RET(Result::eOk);
}

// slIsFeatureSupported(feature, adapter)
SL(slIsFeatureSupported) {
    RET(is_there(uint32_t(A0)) ? Result::eOk : Result::eErrorFeatureNotSupported);
}

// slIsFeatureLoaded(feature, bool &loaded)
SL(slIsFeatureLoaded) {
    *argument<bool>(A1) = is_there(uint32_t(A0));
    RET(Result::eOk);
}

// slSetFeatureLoaded(feature, loaded)
SL(slSetFeatureLoaded) {
    RET(is_there(uint32_t(A0)) ? Result::eOk : Result::eErrorFeatureNotSupported);
}

// slGetFeatureFunction(feature, name, void *&function)
SL(slGetFeatureFunction) {
    const char *name = argument<const char>(A1);
    uint64_t function = 0;
    for (const auto &f : feature_functions)
        if (f.feature == uint32_t(A0) && !strcmp(f.name, name))
            function = rt_host_fn(f.function, f.name);
    static int told;
    if (!function && told++ < 5)
        rt_log("[vendor] Streamline: no function %s\n", name);
    wr64(A2, function);
    RET(function ? Result::eOk : Result::eErrorFeatureMissing);
}

// slUpgradeInterface(void **object): the original puts its own object around the game's
SL(slUpgradeInterface) {
    RET(Result::eOk);
}

// slGetNewFrameToken(FrameToken *&token, const uint32_t *number)
SL(slGetNewFrameToken) {
    Locked locked;
    uint32_t number = A1 ? rd32(A1) : last_token + 1;
    Token &token = tokens[number % (sizeof(tokens) / sizeof(tokens[0]))];
    token.number = last_token = number;
    wr64(A0, G(&token));
    RET(Result::eOk);
}

// slSetConstants(const Constants &values, const FrameToken &frame, const ViewportHandle &viewport)
SL(slSetConstants) {
    Locked locked;
    View *view = find_view(*argument<sl::ViewportHandle>(A2));
    if (view) {
        uint32_t frame = argument<Token>(A1)->number;
        auto &known = view->frames[frame % (sizeof(view->frames) / sizeof(view->frames[0]))];
        known.known = true;
        known.frame = frame;
        known.constants = *argument<sl::Constants>(A0);
    }
    RET(view ? Result::eOk : Result::eErrorInvalidParameter);
}

// slSetTagForFrame(const FrameToken &frame, const ViewportHandle &viewport, const ResourceTag *tags, uint32_t count, list)
SL(slSetTagForFrame) {
    Locked locked;
    View *view = find_view(*argument<sl::ViewportHandle>(A1));
    const auto *tags = argument<const sl::ResourceTag>(A2);
    if (view)
        for (uint32_t i = 0; i < uint32_t(A3); i++)
            if (tags[i].type <= sl::kBufferTypeScalingOutputColor)
                view->pictures[tags[i].type] = {
                    tags[i].resource ? static_cast<ID3D12Resource *>(tags[i].resource->native) : nullptr, tags[i].extent};
    RET(view ? Result::eOk : Result::eErrorInvalidParameter);
}

// slEvaluateFeature(feature, const FrameToken &frame, const BaseStructure **inputs, uint32_t count, list)
SL(slEvaluateFeature) {
    const auto *const *inputs = argument<const sl::BaseStructure *const>(A2);
    if (uint32_t(A0) == sl::kFeatureDLSS)
        for (uint32_t i = 0; i < uint32_t(A3); i++)
            if (inputs[i]->structType == sl::ViewportHandle::s_structType) {
                RET(upscale(*static_cast<const sl::ViewportHandle *>(inputs[i]), argument<Token>(A1)->number,
                            argument<ID3D12GraphicsCommandList>(AN(4))));
                return;
            }
    RET(uint32_t(A0) == sl::kFeatureDLSS ? Result::eErrorMissingInputParameter : Result::eErrorFeatureNotSupported);
}
