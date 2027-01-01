/* Original synthetic fixture for the actual AudioOut adapter. SDL consumes
 * manually chosen input-byte counts; no device, game or firmware is opened.
 * This checks component protocol/ownership, not OS scheduling or DAC latency. */
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void fixture_check(int ok, int line, const char *what) {
    if (!ok) { fprintf(stderr, "fixture assertion at %d: %s\n", line, what); exit(1); }
}
#define TASSERT(x) fixture_check(!!(x), __LINE__, #x)

#include "../../runtime/audout.c"

enum { FH_SESSION = 1, FH_EVENT_W, FH_EVENT_R, FH_MAX = 512 };
typedef struct { unsigned refs, signals; int set; } FixtureEvent;
typedef struct { int kind; void *ptr; } FixtureHandle;
typedef struct { uintptr_t begin; size_t size; } FixtureRange;
struct PlatThread { PlatThreadFn fn; void *arg; };
struct SDL_AudioStream {
    int queued, paused, writes;
    float gain;
    SDL_AudioSpec spec;
    unsigned char first_write[4096];
    int first_write_size;
};
static FixtureHandle handles[FH_MAX];
static FixtureRange ranges[256];
static unsigned nranges;
static unsigned sessions, events, threads, streams, event_signals;
static uint64_t clock_ns = UINT64_C(1000000000);
static const char *audio_mode = "none";
static int device_period = 480;   /* SDL device sample frames the mock reports */
static int device_rate = 48000;
static int device_channels = 2;  /* the default output's channels the mock reports */
static int device_missing;       /* no audio device: opening one fails */
static int opens;
static const char *audio_device = "";   /* TOTK_AUDIO_DEVICE */
static struct { SDL_AudioDeviceID id; const char *name; } outputs[8];   /* the outputs connected, as SDL lists them */
static int noutputs;
static SDL_AudioDeviceID opened, refuses;   /* the last one opened; one that does not open */
static char period_hint[16];
static jmp_buf fatal_jump;
static int catch_fatal;
static char fatal_text[256];

unsigned rt_trace;
static char last_log[256];
void rt_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(last_log, sizeof last_log, fmt, ap);
    va_end(ap);
    TASSERT(!strstr(last_log, "Headset") && !strstr(last_log, "Speakers"));   /* audio_device.h: no output's name in a log */
}
void rt_logf(const char *fmt, ...) { (void)fmt; }
void ipc_backtrace(void) {}
void rt_fatal(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(fatal_text, sizeof fatal_text, fmt, ap);
    va_end(ap);
    if (catch_fatal) longjmp(fatal_jump, 1);
    fprintf(stderr, "unexpected fatal: %s\n", fatal_text);
    exit(70);
}
void ipc_unimplemented(const IpcSession *s, const IpcRequest *q) {
    rt_fatal("unimplemented %s command %u", s->name, q->cmd);
}
const char *cfg_get(const char *name) {
    TASSERT(!strcmp(name, "TOTK_AUDIO") || !strcmp(name, "TOTK_AUDIO_OFF"));
    return !strcmp(name, "TOTK_AUDIO") ? audio_mode : NULL;
}
/* The player's settings and the window focus the gain follows. */
static unsigned cfg_ver = 1;
static double host_volume_pct = 100;
static int mute_unfocused, window_focused = 1;
static const char *audio_latency = "low", *audio_channels = "auto";
unsigned cfg_version(void) { return cfg_ver; }
double cfg_double(const char *name) { TASSERT(!strcmp(name, "TOTK_VOLUME")); return host_volume_pct; }
int cfg_bool(const char *name) { TASSERT(!strcmp(name, "TOTK_MUTE_UNFOCUSED")); return mute_unfocused; }
const char *cfg_value(const char *name) {
    if (!strcmp(name, "TOTK_AUDIO_CHANNELS")) return audio_channels;
    if (!strcmp(name, "TOTK_AUDIO_DEVICE")) return audio_device;
    TASSERT(!strcmp(name, "TOTK_AUDIO_LATENCY")); return audio_latency;
}
int gfx_window_focused(void) { return window_focused; }
uint64_t kern_now_ns(void) { return clock_ns; }
int kern_core_away(void) { return 0; }
void kern_core_back(int *away) { TASSERT(*away == 0); }
void plat_mutex_init(PlatMutex *m) { m->p = NULL; }
void plat_mutex_lock(PlatMutex *m) { TASSERT(m->p == NULL); m->p = (void *)1; }
void plat_mutex_unlock(PlatMutex *m) { TASSERT(m->p == (void *)1); m->p = NULL; }
PlatThread *plat_thread_new(PlatThreadFn fn, void *arg, const char *name) {
    TASSERT(!strcmp(name, "audout"));
    PlatThread *t = malloc(sizeof *t);
    TASSERT(t != NULL);
    *t = (PlatThread){fn, arg};
    threads++;
    return t; /* Deliberately do not execute the worker. */
}
void plat_thread_join(PlatThread *t) { TASSERT(t && threads); threads--; free(t); }
void plat_sleep_ms(uint32_t ms) { (void)ms; rt_fatal("unexpected worker execution"); }

static void allow_range(void *pointer, size_t size) {
    TASSERT(nranges < sizeof ranges / sizeof ranges[0]);
    ranges[nranges++] = (FixtureRange){(uintptr_t)pointer, size};
}
void *ipc_guest(uint64_t address, uint64_t size) {
    for (unsigned i = 0; i < nranges; i++) {
        uint64_t begin = ranges[i].begin, length = ranges[i].size;
        if (address >= begin && address - begin <= length && size <= length - (address - begin))
            return (void *)(uintptr_t)address;
    }
    rt_fatal("fixture guest range rejected");
}
const void *ipc_arg(const IpcRequest *q, uint32_t off, uint32_t size) {
    if (off > q->data_size || size > q->data_size - off) rt_fatal("fixture IPC argument bounds");
    return q->data + off;
}
void ipc_out(IpcResponse *r, const void *p, uint32_t size) {
    TASSERT(size <= sizeof r->data - r->data_size);
    memcpy(r->data + r->data_size, p, size);
    r->data_size += size;
}
static uint32_t handle_new(int kind, void *p) {
    for (uint32_t i = 1; i < FH_MAX; i++) if (!handles[i].ptr) {
        handles[i] = (FixtureHandle){kind, p}; return i;
    }
    rt_fatal("fixture handles exhausted");
}
uint32_t ipc_session_new(const char *name, IpcHandler handler, void *state, void (*close)(void *)) {
    IpcSession *s = calloc(1, sizeof *s);
    TASSERT(s != NULL);
    *s = (IpcSession){.name = name, .handler = handler, .state = state, .close = close, .refs = 1};
    sessions++;
    return handle_new(FH_SESSION, s);
}
uint32_t kern_event_new(void) {
    FixtureEvent *e = calloc(1, sizeof *e);
    TASSERT(e != NULL);
    e->refs = 1; events++;
    return handle_new(FH_EVENT_W, e);
}
uint32_t kern_event_readable(uint32_t writable) {
    TASSERT(writable < FH_MAX && handles[writable].kind == FH_EVENT_W && handles[writable].ptr);
    FixtureEvent *e = handles[writable].ptr;
    e->refs++;
    return handle_new(FH_EVENT_R, e);
}
void kern_event_signal(uint32_t writable) {
    TASSERT(writable < FH_MAX && handles[writable].kind == FH_EVENT_W && handles[writable].ptr);
    FixtureEvent *e = handles[writable].ptr;
    e->set = 1; e->signals++; event_signals++;
}
void kern_handle_close(uint32_t h) {
    TASSERT(h && h < FH_MAX && handles[h].ptr);
    FixtureHandle old = handles[h]; handles[h] = (FixtureHandle){0};
    if (old.kind == FH_SESSION) {
        IpcSession *s = old.ptr;
        TASSERT(s->refs == 1 && sessions);
        s->close(s->state); free(s); sessions--;
    } else {
        FixtureEvent *e = old.ptr;
        TASSERT((old.kind == FH_EVENT_W || old.kind == FH_EVENT_R) && e->refs);
        if (!--e->refs) { TASSERT(events); events--; free(e); }
    }
}

static int sdl_audio_inits;   /* out_close quits what the open initialised */
bool SDLCALL SDL_InitSubSystem(SDL_InitFlags flags) { TASSERT(flags == SDL_INIT_AUDIO); sdl_audio_inits++; return true; }
void SDLCALL SDL_QuitSubSystem(SDL_InitFlags flags) { TASSERT(flags == SDL_INIT_AUDIO && sdl_audio_inits > 0); sdl_audio_inits--; }
const char *SDLCALL SDL_GetError(void) { return "fixture"; }
SDL_AudioStream *SDLCALL SDL_OpenAudioDeviceStream(SDL_AudioDeviceID id, const SDL_AudioSpec *spec,
                                                  SDL_AudioStreamCallback callback, void *userdata) {
    int there = id == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK;
    for (int i = 0; i < noutputs; i++) there |= outputs[i].id == id;
    TASSERT(there && !callback && !userdata);
    TASSERT(spec->format == SDL_AUDIO_S16 && spec->freq == 48000);
    opens++;
    if (device_missing || id == refuses) return NULL;
    opened = id;
    SDL_AudioStream *s = calloc(1, sizeof *s);
    TASSERT(s != NULL);
    s->paused = 1; s->gain = 1; s->spec = *spec; streams++;
    return s;
}
void SDLCALL SDL_DestroyAudioStream(SDL_AudioStream *s) { TASSERT(s && streams); streams--; free(s); }
bool SDLCALL SDL_PutAudioStreamData(SDL_AudioStream *s, const void *p, int n) {
    TASSERT(s && n >= 0 && n <= 16 * 1024 * 1024);
    if (!s->writes) {
        s->first_write_size = n < (int)sizeof s->first_write ? n : (int)sizeof s->first_write;
        memcpy(s->first_write, p, (size_t)s->first_write_size);
    }
    s->queued += n; s->writes++; return true;
}
int SDLCALL SDL_GetAudioStreamQueued(SDL_AudioStream *s) { TASSERT(s != NULL); return s->queued; }
bool SDLCALL SDL_PauseAudioStreamDevice(SDL_AudioStream *s) { TASSERT(s); s->paused = 1; return true; }
bool SDLCALL SDL_ResumeAudioStreamDevice(SDL_AudioStream *s) { TASSERT(s); s->paused = 0; return true; }
bool SDLCALL SDL_ClearAudioStream(SDL_AudioStream *s) { TASSERT(s); s->queued = 0; return true; }
bool SDLCALL SDL_SetAudioStreamGain(SDL_AudioStream *s, float gain) { TASSERT(s); s->gain = gain; return true; }
const char *SDLCALL SDL_GetHint(const char *name) {
    TASSERT(!strcmp(name, SDL_HINT_AUDIO_DEVICE_SAMPLE_FRAMES)); return period_hint[0] ? period_hint : NULL;
}
bool SDLCALL SDL_SetHint(const char *name, const char *value) {
    TASSERT(!strcmp(name, SDL_HINT_AUDIO_DEVICE_SAMPLE_FRAMES) && strlen(value) < sizeof period_hint);
    strcpy(period_hint, value); return true;
}
SDL_AudioDeviceID *SDLCALL SDL_GetAudioPlaybackDevices(int *count) {
    TASSERT(sdl_audio_inits > 0);
    SDL_AudioDeviceID *ids = calloc((size_t)noutputs + 1, sizeof *ids);
    for (int i = 0; i < noutputs; i++) ids[i] = outputs[i].id;
    *count = noutputs;
    return ids;
}
const char *SDLCALL SDL_GetAudioDeviceName(SDL_AudioDeviceID id) {
    for (int i = 0; i < noutputs; i++) if (outputs[i].id == id) return outputs[i].name;
    return NULL;
}
void SDLCALL SDL_free(void *p) { free(p); }
SDL_AudioDeviceID SDLCALL SDL_GetAudioStreamDevice(SDL_AudioStream *s) { TASSERT(s); return 77; }
bool SDLCALL SDL_GetAudioDeviceFormat(SDL_AudioDeviceID id, SDL_AudioSpec *spec, int *frames) {
    /* 77: the stream's device (the period); the default output: its channels (audout.c out_mix_to_stereo) */
    TASSERT((id == 77 || id == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK || noutputs) && spec && frames);
    *spec = (SDL_AudioSpec){SDL_AUDIO_F32, id == 77 ? 2 : device_channels, device_rate}; *frames = device_period;
    return device_period > 0;
}

static IpcSession manager = {.name = "audout:u", .handler = audout_manager_handler};
static IpcSession *session(uint32_t h) {
    TASSERT(h < FH_MAX && handles[h].kind == FH_SESSION && handles[h].ptr);
    return handles[h].ptr;
}
static IpcResponse call(IpcSession *s, IpcRequest q) {
    IpcResponse r = {0}; s->handler(s, &q, &r); TASSERT(r.result == 0); return r;
}
static uint32_t u32(IpcResponse r) { uint32_t n; TASSERT(r.data_size == 4); memcpy(&n, r.data, 4); return n; }
static uint64_t u64(IpcResponse r) { uint64_t n; TASSERT(r.data_size == 8); memcpy(&n, r.data, 8); return n; }
static uint8_t u8(IpcResponse r) { TASSERT(r.data_size == 1); return r.data[0]; }
static IpcResponse command(IpcSession *s, unsigned cmd) { return call(s, (IpcRequest){.cmd = cmd}); }
static void expect_fatal(IpcSession *s, IpcRequest q, const char *fragment) {
    fatal_text[0] = 0;
    catch_fatal = 1;
    if (!setjmp(fatal_jump)) { IpcResponse r = {0}; s->handler(s, &q, &r); TASSERT(0); }
    catch_fatal = 0;
    TASSERT(strstr(fatal_text, fragment) != NULL);
    /* Rejected calls are isolated from the next case; a fatal terminates the
     * production process while this fixture unwinds only its synthetic lock. */
    if (s != &manager) ((AudioOut *)s->state)->lock.p = NULL;
}
static void clean(void) {
    TASSERT(sessions == 0 && events == 0 && threads == 0 && streams == 0);
    for (unsigned i = 1; i < FH_MAX; i++) TASSERT(handles[i].ptr == NULL);
}
static uint32_t open_out(unsigned cmd, uint32_t rate, uint32_t channels) {
    struct { uint32_t rate, channels; uint64_t aruid; } args = {rate, channels, 0x12345678};
    char input[256] = {0}, output[256]; memset(output, 0xCC, sizeof output);
    allow_range(input, sizeof input); allow_range(output, sizeof output);
    IpcRequest q = {.cmd = cmd, .has_pid = 1, .pid = 0x99, .ncopy = 1,
                    .copy = {0xffff8001u}, .data = (const uint8_t *)&args, .data_size = sizeof args};
    if (cmd == 1) { q.na = q.nb = 1; q.a[0] = (IpcBuffer){(uintptr_t)input, sizeof input};
                   q.b[0] = (IpcBuffer){(uintptr_t)output, sizeof output}; }
    else { q.nx = q.nc = 1; q.x[0] = (IpcBuffer){(uintptr_t)input, sizeof input};
           q.c[0] = (IpcBuffer){(uintptr_t)output, sizeof output}; }
    IpcResponse r = call(&manager, q);
    TASSERT(r.nmove == 1 && r.ncopy == 0 && r.data_size == 16);
    uint32_t info[4]; memcpy(info, r.data, sizeof info);
    TASSERT(info[0] == 48000 && info[1] == ((channels & 0xffff) ? (channels & 0xffff) : 2));
    TASSERT(info[2] == 2 && info[3] == 1 && !strcmp(output, "DeviceOut"));
    if (cmd == 3) TASSERT(r.nxout == 1 && r.xout[0].addr == (uintptr_t)output && r.xout[0].size == 256);
    return r.move[0];
}
static unsigned char *samples(size_t capacity) {
    unsigned char *p = _aligned_malloc(capacity, 4096);
    TASSERT(p && !((uintptr_t)p & 4095));
    memset(p, 0x31, capacity); allow_range(p, capacity); return p;
}
static IpcRequest append_request(uint64_t *tag, OutWire *wire, unsigned cmd) {
    allow_range(wire, sizeof *wire);
    IpcRequest q = {.cmd = cmd, .data = (uint8_t *)tag, .data_size = sizeof *tag};
    if (cmd == 3) { q.na = 1; q.a[0] = (IpcBuffer){(uintptr_t)wire, sizeof *wire}; }
    else { q.nx = 1; q.x[0] = (IpcBuffer){(uintptr_t)wire, sizeof *wire}; }
    return q;
}
static void append(IpcSession *s, uint64_t tag, unsigned char *p, size_t capacity, size_t bytes, size_t offset) {
    OutWire wire = {.address = (uintptr_t)p, .capacity = capacity, .size = bytes, .offset = offset};
    (void)call(s, append_request(&tag, &wire, 7));
}
static void advance(AudioOut *o, uint64_t ns) {
    clock_ns += ns; plat_mutex_lock(&o->lock); out_tick(o, clock_ns); plat_mutex_unlock(&o->lock);
}
static uint32_t released(IpcSession *s, uint64_t *out, size_t size, int pointer) {
    allow_range(out, size);
    IpcRequest q = {.cmd = pointer ? 8 : 5};
    if (pointer) { q.nc = 1; q.c[0] = (IpcBuffer){(uintptr_t)out, size}; }
    else { q.nb = 1; q.b[0] = (IpcBuffer){(uintptr_t)out, size}; }
    IpcResponse r = call(s, q);
    TASSERT(r.ncopy == 0 && r.nmove == 0);
    if (pointer) TASSERT(r.nxout == 1 && r.xout[0].addr == (uintptr_t)out && r.xout[0].size == size);
    else TASSERT(r.nxout == 0);
    return u32(r);
}

static void test_manager(void) {
    for (unsigned cmd = 0; cmd <= 2; cmd += 2) {
        char names[256]; memset(names, 0xCC, sizeof names); allow_range(names, sizeof names);
        IpcRequest q = {.cmd = cmd};
        if (cmd == 0) { q.nb = 1; q.b[0] = (IpcBuffer){(uintptr_t)names, sizeof names}; }
        else { q.nc = 1; q.c[0] = (IpcBuffer){(uintptr_t)names, sizeof names}; }
        IpcResponse r = call(&manager, q);
        TASSERT(u32(r) == 1 && !strcmp(names, "DeviceOut"));
        for (unsigned i = 10; i < sizeof names; i++) TASSERT(names[i] == 0);
        TASSERT(r.nxout == (cmd == 2));
    }
    TASSERT(u32(command(&manager, 0)) == 0);
    uint32_t h = open_out(1, 0, 0x00020000); kern_handle_close(h); clean();
    h = open_out(3, 48000, 6); kern_handle_close(h); clean();
    uint32_t bad_params[4] = {48000, 2, 0, 0};
    IpcRequest bad = {.cmd = 3, .data = (uint8_t *)bad_params, .data_size = 16};
    expect_fatal(&manager, bad, "current-process");
    bad.has_pid = 1; bad.ncopy = 1; bad.copy[0] = 0x1234;
    expect_fatal(&manager, bad, "current-process");
    bad.copy[0] = 0xffff8001; bad_params[0] = 44100;
    expect_fatal(&manager, bad, "rate/channel");
    expect_fatal(&manager, (IpcRequest){.cmd = 99}, "unimplemented"); clean();
}
static void test_fractional(void) {
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096); (void)command(s, 1);
    advance(o, UINT64_C(10000000000)); /* Empty clock must not credit the next buffer. */
    append(s, 1, p, 4096, 192, 0);
    advance(o, 0); TASSERT(o->played == 0 && o->npending == 1);
    for (unsigned i = 0; i < 10000; i++) advance(o, 100);
    TASSERT(o->played == 48 && o->npending == 0 && o->nreleased == 1);
    TASSERT(u64(command(s, 10)) == 48);
    uint64_t tag = 0; TASSERT(released(s, &tag, sizeof tag, 1) == 1 && tag == 1);
    advance(o, UINT64_C(10000000000));
    append(s, 2, p, 4096, 4, 0); advance(o, 0); TASSERT(o->npending == 1 && o->played == 48);
    advance(o, 20833); TASSERT(o->npending == 1);
    advance(o, 1); TASSERT(o->npending == 0 && o->played == 49);
    kern_handle_close(h); _aligned_free(p); clean();
}
static void test_pause(void) {
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096); append(s, 10, p, 4096, 8, 0);
    advance(o, UINT64_C(10000000000)); TASSERT(o->played == 0 && o->nreleased == 0);
    TASSERT(u32(command(s, 0)) == 1); (void)command(s, 1); advance(o, 20834);
    TASSERT(o->played == 1 && o->pending[0].used == 4);
    (void)command(s, 2); advance(o, UINT64_C(10000000000));
    TASSERT(o->played == 1 && o->npending == 1 && o->nreleased == 0);
    (void)command(s, 1); advance(o, 20834);
    TASSERT(o->played == 2 && o->npending == 0 && o->nreleased == 1);
    kern_handle_close(h); _aligned_free(p); clean();
}
static void test_snapshot(void) {
    audio_mode = "sdl";
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096);
    for (unsigned i = 0; i < 8; i++) p[16 + i] = (unsigned char)(0x80 + i);
    append(s, 0xABC, p, 4096, 8, 16);
    TASSERT(o->stream && o->stream->paused && o->stream->first_write_size == 8);
    TASSERT(!memcmp(o->pending[0].data, p + 16, 8));
    TASSERT(!memcmp(o->stream->first_write, p + 16, 8));
    memset(p, 0, 4096); TASSERT(o->pending[0].data[0] == 0x80);
    TASSERT(!strcmp(period_hint, "480") && o->lead == (2 * 480 + 240) * 4);
    advance(o, 1); TASSERT(o->npending == 1);   /* stopped: no early release */
    (void)command(s, 1); TASSERT(!o->stream->paused && o->npending == 1); advance(o, 0);
    /* Inside the lead from the start: handed back at once, played only as SDL drains it. */
    TASSERT(o->npending == 0 && o->nreleased == 1 && o->played == 0);
    o->stream->queued = 7; advance(o, 1); TASSERT(o->played == 0 && o->consumed == 0);
    o->stream->queued = 5; advance(o, 1); TASSERT(o->played == 0 && o->consumed == 0);
    o->stream->queued = 4; advance(o, 1); TASSERT(o->played == 1 && o->consumed == 4);
    o->stream->queued = 1; advance(o, 1); TASSERT(o->played == 1 && o->consumed == 4);
    o->stream->queued = 0; advance(o, 1);
    TASSERT(o->played == 2 && o->consumed == 8 && o->npending == 0 && o->nreleased == 1);
    kern_handle_close(h); _aligned_free(p); clean();
}
/* HWAoI's pattern: four 240-frame stereo buffers in flight against a device period larger than all of them. Each is
 * handed back once the device position is within the lead of its end, before SDL pulls it, one at a time and only when the
 * game has filled the one before (GitHub #193). */
static uint64_t answer(IpcSession *s, AudioOut *o, unsigned char *p, uint64_t tag, unsigned ms) {
    uint64_t got[8];
    for (unsigned keep = nranges; ms--; nranges = keep) {
        unsigned was = o->npending; advance(o, 1000000); TASSERT(was - o->npending <= 1);
        (void)released(s, got, sizeof got, 1);
        while (o->npending + o->nreleased < 4) append(s, tag++, p, 4096, 960, 0);
    }
    return tag;
}
static void test_lead(void) {
    audio_mode = "sdl"; device_period = 1024; strcpy(period_hint, "1024");   /* an explicit override is kept */
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    TASSERT(!strcmp(period_hint, "1024") && o->lead == (2 * 1024 + 240) * 4);
    unsigned char *p = samples(4096);
    for (uint64_t tag = 1; tag <= 4; tag++) append(s, tag, p, 4096, 960, 0);
    (void)command(s, 1); advance(o, 0);
    TASSERT(o->npending == 3 && o->nreleased == 1 && o->played == 0 && o->stream->queued == 3840);
    for (int i = 0; i < 50; i++) advance(o, 1000000);
    TASSERT(o->npending == 3);   /* not filled again yet: no other one before it is played */
    uint64_t tag = answer(s, o, p, 5, 200);   /* lead 9152: buffers that end up to 8640 go back */
    TASSERT(tag == 14 && o->npending == 4 && o->nreleased == 0 && o->pending[0].tag == 10 && o->stream->queued == 13 * 960);
    o->stream->queued -= 4096;   /* the device pulls one 1024-frame period */
    tag = answer(s, o, p, tag, 200);
    TASSERT(o->played == 1024 && tag == 18 && o->pending[0].tag == 14);
    o->stream->queued = 0;   /* all played: all of them go back without an answer, as a game that stops waits for */
    for (int i = 0; i < 50; i++) advance(o, 1000000);
    TASSERT(o->npending == 0 && o->nreleased == 4);
    (void)command(s, 2); append(s, tag, p, 4096, 960, 0); advance(o, 1);
    TASSERT(o->npending == 1);   /* stopped: held */
    device_period = 0; kern_handle_close(h);
    h = open_out(3, 48000, 6); o = session(h)->state;
    TASSERT(o->lead == (2 * 1024 + 240) * 12);   /* unknown period: SDL's 1024-frame default */
    device_period = 480; device_rate = 48000; period_hint[0] = 0;
    kern_handle_close(h); _aligned_free(p); clean();
}
static void test_device_rate_conversion(void) {
    audio_mode = "sdl"; device_period = 480; device_rate = 96000; period_hint[0] = 0;
    uint32_t h = open_out(3, 48000, 2); AudioOut *o = session(h)->state;
    TASSERT(o->lead == (2 * 240 + 240) * 4);
    kern_handle_close(h); device_rate = 48000; device_period = 480; period_hint[0] = 0; clean();
}
static void test_invalid(void) {
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096); uint64_t tag = 1;
    OutWire valid = {.address = (uintptr_t)p, .capacity = 4096, .size = 8, .offset = 4}, w;
    w = valid; w.address++; expect_fatal(s, append_request(&tag, &w, 7), "alignment");
    w = valid; w.capacity = 4095; expect_fatal(s, append_request(&tag, &w, 7), "alignment");
    w = valid; w.offset = 4100; expect_fatal(s, append_request(&tag, &w, 7), "range");
    w = valid; w.offset = UINT64_MAX - 3; expect_fatal(s, append_request(&tag, &w, 7), "range");
    w = valid; w.offset = 4092; expect_fatal(s, append_request(&tag, &w, 7), "range");
    w = valid; w.size = 7; expect_fatal(s, append_request(&tag, &w, 7), "partial PCM");
    w = valid; w.offset = 2; expect_fatal(s, append_request(&tag, &w, 7), "partial PCM");
    w = valid; w.next = 9; expect_fatal(s, append_request(&tag, &w, 7), "linked");
    w = valid; w.address = 0x1000; expect_fatal(s, append_request(&tag, &w, 7), "guest range");
    w = valid; tag = 0; expect_fatal(s, append_request(&tag, &w, 7), "zero buffer"); tag = 1;
    IpcRequest q = append_request(&tag, &w, 7); q.x[0].size--;
    expect_fatal(s, q, "descriptor size");
    TASSERT(o->npending == 0 && o->nreleased == 0 && o->submitted == 0);
    (void)call(s, append_request(&tag, &valid, 3));
    expect_fatal(s, append_request(&tag, &valid, 7), "duplicate");
    TASSERT(o->npending == 1); (void)command(s, 11);
    expect_fatal(s, append_request(&tag, &valid, 7), "unretrieved");
    uint64_t out; TASSERT(released(s, &out, 8, 0) == 1 && out == tag);
    (void)call(s, append_request(&tag, &valid, 7)); TASSERT(o->npending == 1);
    kern_handle_close(h); _aligned_free(p); clean();
}
static void test_capacity(void) {
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096);
    for (uint64_t tag = 1; tag <= 64; tag++) append(s, tag, p, 4096, 4, 0);
    TASSERT(o->npending == 64 && u32(command(s, 9)) == 64);
    OutWire w = {.address = (uintptr_t)p, .capacity = 4096, .size = 4}; uint64_t tag = 65;
    expect_fatal(s, append_request(&tag, &w, 7), "too many owned");
    TASSERT(u8(command(s, 11)) == 1 && o->nreleased == 64);
    expect_fatal(s, append_request(&tag, &w, 7), "too many owned");
    uint64_t out; TASSERT(released(s, &out, 8, 1) == 1 && out == 1);
    (void)call(s, append_request(&tag, &w, 7)); TASSERT(o->npending == 1 && o->nreleased == 63);
    kern_handle_close(h); _aligned_free(p); clean();
    nranges = 0;
    h = open_out(3, 48000, 2); s = session(h); o = s->state;
    p = samples(16u * 1024u * 1024u); append(s, 100, p, 16u * 1024u * 1024u, 16u * 1024u * 1024u, 0);
    w = (OutWire){.address = (uintptr_t)p, .capacity = 4096, .size = 4}; tag = 101;
    expect_fatal(s, append_request(&tag, &w, 7), "queue byte limit");
    TASSERT(o->npending == 1); kern_handle_close(h); _aligned_free(p); clean();
}
static void test_fifo(void) {
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096);
    append(s, 100, p, 4096, 4, 0); append(s, 200, p, 4096, 4, 0); append(s, 300, p, 4096, 4, 0);
    IpcResponse event_reply = command(s, 4);
    TASSERT(event_reply.ncopy == 1 && event_reply.nmove == 0);
    uint32_t event_handle = event_reply.copy[0]; FixtureEvent *event = handles[event_handle].ptr;
    TASSERT(!event->set); (void)command(s, 1); advance(o, 1000000);
    TASSERT(o->played == 3 && o->nreleased == 3 && event->signals == 3 && event->set);
    event->set = 0;
    uint64_t out[2] = {UINT64_MAX, UINT64_MAX};
    TASSERT(released(s, out, 8, 1) == 1 && out[0] == 100 && out[1] == UINT64_MAX);
    TASSERT(event->set && event->signals == 4 && o->nreleased == 2);
    event->set = 0;
    TASSERT(released(s, out, sizeof out, 0) == 2 && out[0] == 200 && out[1] == 300);
    TASSERT(!event->set && event->signals == 4 && o->nreleased == 0);
    out[0] = UINT64_MAX; TASSERT(released(s, out, sizeof out, 1) == 0 && out[0] == UINT64_MAX);
    kern_handle_close(event_handle); kern_handle_close(h); _aligned_free(p); clean();
}
static void test_event_life(void) {
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    uint32_t writable = o->event; FixtureEvent *e = handles[writable].ptr;
    IpcResponse first = command(s, 4); TASSERT(first.ncopy == 1 && first.nmove == 0 && e->refs == 2);
    IpcResponse second = {.ncopy = 1, .copy = {0xC0FFEE}};
    IpcRequest q = {.cmd = 4}; s->handler(s, &q, &second);
    TASSERT(second.ncopy == 2 && second.copy[0] == 0xC0FFEE && e->refs == 3);
    TASSERT(first.copy[0] != second.copy[1]);
    kern_handle_close(first.copy[0]); TASSERT(e->refs == 2);
    kern_handle_close(h); TASSERT(!handles[writable].ptr && sessions == 0 && events == 1 && e->refs == 1);
    TASSERT(handles[second.copy[1]].kind == FH_EVENT_R);
    kern_handle_close(second.copy[1]); clean();
}
static void test_controls(void) {
    audio_mode = "sdl";
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096); append(s, 77, p, 4096, 8, 0);
    uint64_t tag = 77; IpcRequest q = {.cmd = 6, .data = (uint8_t *)&tag, .data_size = 8};
    TASSERT(u8(call(s, q)) == 1); tag = 88; TASSERT(u8(call(s, q)) == 0);
    /* Running: Flush is refused; the buffer is inside the lead and goes back early. */
    (void)command(s, 1); TASSERT(u8(command(s, 11)) == 0 && o->npending == 0 && o->nreleased == 1);
    uint64_t back; TASSERT(released(s, &back, 8, 0) == 1 && back == 77);
    (void)command(s, 2); TASSERT(o->stream->paused);
    append(s, 78, p, 4096, 8, 0); TASSERT(o->stream->queued == 16 && o->npending == 1);
    /* Stopped: Flush drops the pending buffer and the early-released bytes still queued in SDL. */
    TASSERT(u8(command(s, 11)) == 1 && o->npending == 0 && o->nreleased == 1 && o->played == 0);
    TASSERT(o->stream->queued == 0 && o->submitted == 0 && o->consumed == 0);
    TASSERT(u8(command(s, 11)) == 0);
    TASSERT(released(s, &back, 8, 0) == 1 && back == 78);
    append(s, 79, p, 4096, 8, 0); TASSERT(released(s, &back, 8, 0) == 0);
    (void)command(s, 1); advance(o, 0); TASSERT(o->nreleased == 1); (void)command(s, 2);
    /* Nothing pending, early-released bytes queued: a stopped Flush still clears SDL and reports no buffer. */
    TASSERT(o->stream->queued == 8 && u8(command(s, 11)) == 0 && o->stream->queued == 0 && o->submitted == 0);
    float value = 0.25f; q = (IpcRequest){.cmd = 12, .data = (uint8_t *)&value, .data_size = 4};
    (void)call(s, q); TASSERT(o->stream->gain == 0.25f);
    IpcResponse r = command(s, 13); TASSERT(r.data_size == 4); memcpy(&value, r.data, 4); TASSERT(value == 0.25f);
    value = -0.01f; expect_fatal(s, q, "volume outside");
    value = 1.01f; expect_fatal(s, q, "volume outside");
    value = NAN; expect_fatal(s, q, "volume outside");
    uint64_t out; allow_range(&out, sizeof out);
    q = (IpcRequest){.cmd = 8, .nc = 1, .c = {{(uintptr_t)&out, 7}}};
    expect_fatal(s, q, "output size");
    expect_fatal(s, (IpcRequest){.cmd = 99}, "unimplemented");
    kern_handle_close(h); _aligned_free(p); clean();
}

/* The SDL gain is the game's volume times the player's (VOLUME, 0..300 %, live) and is 0 while the window is behind
   others with MUTE_UNFOCUSED on. The game still reads back its own volume. */
static void test_player_volume(void) {
    audio_mode = "sdl"; host_volume_pct = 200; cfg_ver++;
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    TASSERT(o->stream->gain == 2.0f);
    float value = 0.25f; IpcRequest q = {.cmd = 12, .data = (uint8_t *)&value, .data_size = 4};
    (void)call(s, q); TASSERT(o->stream->gain == 0.5f);
    IpcResponse r = command(s, 13); TASSERT(r.data_size == 4); memcpy(&value, r.data, 4); TASSERT(value == 0.25f);
    unsigned char *p = samples(4096);
    host_volume_pct = 50; cfg_ver++; append(s, 1, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.125f);
    host_volume_pct = 999; cfg_ver++; append(s, 2, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.75f);
    host_volume_pct = -5; cfg_ver++; append(s, 3, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.0f);
    host_volume_pct = 300; cfg_ver++; append(s, 4, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.75f);
    mute_unfocused = 1; cfg_ver++; window_focused = 0; append(s, 5, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.0f);
    window_focused = 1; append(s, 6, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.75f);
    mute_unfocused = 0; cfg_ver++; window_focused = 0; append(s, 7, p, 4096, 8, 0); TASSERT(o->stream->gain == 0.75f);
    kern_handle_close(h); _aligned_free(p); clean();
    host_volume_pct = 100; window_focused = 1; cfg_ver++;
}

/* AUDIO_LATENCY picks the SDL device period (10, 20 or 40 ms at 48 kHz); the lead follows the period SDL reports. */
static void test_latency(void) {
    audio_mode = "sdl";
    static const char *const levels[] = {"low", "normal", "high", "unknown"};
    static const int frames[] = {480, 960, 1920, 480};
    for (int i = 0; i < 4; i++) {
        audio_latency = levels[i]; period_hint[0] = 0; device_period = frames[i];
        uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
        TASSERT(atoi(period_hint) == frames[i] && o->lead == (2u * (unsigned)frames[i] + 240) * 4);
        kern_handle_close(h); clean();
    }
    audio_latency = "low"; device_period = 480; period_hint[0] = 0;
}

/* The game's 5.1 output on a device with fewer than six channels: mixed to stereo here with Ryujinx's coefficients
 * (front 1.0, centre and back 0.707, LFE 0.251, rounded, clamped), SDL gets a third of the bytes, and the queue
 * accounting stays in the game's bytes. With a 5.1 device, AUDIO_CHANNELS=surround, or a stereo game, SDL gets the
 * samples as they are. Expected values worked out apart from the code (Python, 16.16 fixed point). */
static void test_downmix(void) {
    audio_mode = "sdl"; device_period = 480; device_rate = 48000; period_hint[0] = 0;
    static const int16_t in[3][6] = {{1000, -2000, 3000, 4000, 5000, -6000},       /* FL FR FC LFE BL BR */
                                     {12345, -12345, 0, 0, 0, 0},                 /* the front pair alone */
                                     {32767, -32768, 32767, -32768, 32767, -32768}}; /* clamped */
    static const int16_t want[3][2] = {{7660, -3117}, {12345, -12345}, {32767, -32768}};
    unsigned char *p = samples(8192);
    memset(p, 0, 8192);
    memcpy(p, in, sizeof in);
    uint32_t h = open_out(3, 48000, 6); IpcSession *s = session(h); AudioOut *o = s->state;
    TASSERT(o->channels == 6 && o->sdl_channels == 2 && o->stream->spec.channels == 2);
    TASSERT(o->lead == (2 * 480 + 240) * 12);   /* the lead stays in the game's bytes */
    append(s, 1, p, 8192, 480 * 12, 0);          /* 480 frames of 5.1 */
    TASSERT(o->stream->writes == 1 && o->stream->queued == 480 * 4);
    int16_t got[3][2];
    memcpy(got, o->stream->first_write, sizeof got);
    for (int i = 0; i < 3; i++) TASSERT(got[i][0] == want[i][0] && got[i][1] == want[i][1]);
    for (int i = 6; i < 960; i++) TASSERT(((int16_t *)o->stream->first_write)[i] == 0);   /* silence stays silence */
    (void)command(s, 1); advance(o, 0);
    TASSERT(o->played == 0 && o->submitted == 480 * 12 && o->consumed == 0);
    o->stream->queued -= 240 * 4; advance(o, 1);   /* the device pulls 240 stereo frames: 240 of the game's */
    TASSERT(o->played == 240 && o->consumed == 240 * 12);
    kern_handle_close(h); clean();
    static const struct { const char *mode; int device, game, sdl; } rows[] = {
        {"auto", 6, 6, 6}, {"auto", 8, 6, 6}, {"auto", 1, 6, 2}, {"surround", 2, 6, 6}, {"stereo", 6, 6, 2},
        {"auto", 2, 2, 2}, {"stereo", 6, 2, 2}};
    for (size_t r = 0; r < sizeof rows / sizeof *rows; r++) {
        audio_channels = rows[r].mode; device_channels = rows[r].device;
        h = open_out(3, 48000, (uint32_t)rows[r].game); s = session(h); o = s->state;
        TASSERT(o->sdl_channels == (uint32_t)rows[r].sdl && o->stream->spec.channels == rows[r].sdl);
        append(s, 2, p, 8192, 240 * 2u * (unsigned)rows[r].game, 0);
        TASSERT(o->stream->queued == 240 * 2 * rows[r].sdl);
        if (rows[r].sdl == rows[r].game) TASSERT(!memcmp(o->stream->first_write, p, 96));   /* as the game wrote it */
        kern_handle_close(h); clean();
    }
    audio_channels = "auto"; device_channels = 2; _aligned_free(p);
}

/* No audio device at the start, and one after 5 s (a headset switched on): the worker's steps, every 5 ms. The game's
 * clock (played frames, buffers handed back) goes on evenly through the change, and the sound with it. */
static void test_late(unsigned channels) {
    audio_mode = "sdl"; device_missing = 1;
    uint32_t h = open_out(3, 48000, channels); IpcSession *s = session(h); AudioOut *o = s->state;
    size_t bytes = 240 * 2 * channels;
    unsigned char *p = samples(4096);
    TASSERT(!o->stream && opens == 1);
    command(s, 1);
    uint64_t tag = 1, got[8];
    unsigned worst = 0, dry = 0, keep = nranges;
    for (unsigned ms = 0; ms < 12000; ms += 5, nranges = keep) {
        if (ms == 5000) { TASSERT(opens == 2); device_missing = 0; }
        while (o->npending + o->nreleased < 4) append(s, tag++, p, 4096, bytes, 0);
        if (o->stream) {   /* the device plays 5 ms */
            int pull = 240 * 2 * (int)o->sdl_channels;
            o->stream->queued = o->stream->queued > pull ? o->stream->queued - pull : 0;
        }
        clock_ns += 5000000;
        out_step(o);
        dry = released(s, got, sizeof got, 1) ? 0 : dry + 1;
        if (dry > worst) worst = dry;
        TASSERT(!o->stream == (ms < 5995));
    }
    TASSERT(opens == 3 && !o->stream->paused && o->stream->writes > 1000 && o->sdl_channels == 2);
    TASSERT(o->played > 47 * 12000 && o->played <= 48 * 12000 + 960);
    TASSERT(worst * 5 <= 40);
    kern_handle_close(h); _aligned_free(p); clean();
}
/* AUDIO=none never asks for one, and a stopped output starts only when the game starts it. */
static void test_late_unwanted(void) {
    uint32_t h = open_out(3, 48000, 2); AudioOut *o = session(h)->state;
    clock_ns += UINT64_C(10000000000); out_step(o); out_step(o);
    TASSERT(!opens && !o->stream);
    kern_handle_close(h);
    audio_mode = "sdl"; device_missing = 1;
    h = open_out(3, 48000, 2); o = session(h)->state;
    device_missing = 0; clock_ns += UINT64_C(10000000000); out_step(o);
    TASSERT(o->stream && o->stream->paused && o->stream->gain == 1);
    kern_handle_close(h); clean();
}

/* PipeWire's block is the system's own: SDL's 480-frame buffers go until it is full, two or three together (GitHub
 * #193). The game's thread is held up for 25 ms twice a second, as on a busy PC. Before the lead followed what is taken
 * at once, 1200 frames of lead ran dry at a block of 1024. */
static void test_burst(int block) {
    audio_mode = "sdl"; device_period = 480;
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096); unsigned keep = nranges, dry = 0;
    uint64_t tag = 1, got[8], due = 0, taken = 0;
    for (; tag <= 4; tag++) append(s, tag, p, 4096, 960, 0);
    (void)command(s, 1);
    for (unsigned ms = 0; ms < 12000; ms++, nranges = keep) {
        if (ms % 500 >= 25) {
            (void)released(s, got, sizeof got, 1);
            while (o->npending + o->nreleased < 4) append(s, tag++, p, 4096, 960, 0);
        }
        while (due * 1000 <= (uint64_t)ms * 48000) due += (unsigned)block;
        while (taken + (unsigned)block < due) {   /* the block that starts now */
            if (o->stream->queued < 480 * 4) { if (ms > 2000) dry++; o->stream->queued = 0; }
            else o->stream->queued -= 480 * 4;
            taken += 480;
        }
        advance(o, 1000000);
    }
    TASSERT(dry == 0);
    TASSERT(o->lead == (block > 480 ? (2u * (unsigned)((block + 479) / 480 * 480) + 240) * 4 : (2 * 480 + 240) * 4));
    /* A smaller block again: the lead comes back down within two windows. One late tick (the PC stood still for 50 ms)
     * and one large block raise nothing. */
    for (unsigned ms = 0; ms < 12000; ms++, nranges = keep) {
        (void)released(s, got, sizeof got, 1);
        while (o->npending + o->nreleased < 4) append(s, tag++, p, 4096, 960, 0);
        if (ms % 10 == 0 && o->stream->queued >= 480 * 4) o->stream->queued -= 480 * 4;
        if (ms % 3000 == 2999) { o->stream->queued -= o->stream->queued > 5760 ? 5760 : 0; advance(o, 50000000); }
        advance(o, 1000000);
    }
    TASSERT(o->lead == (2 * 480 + 240) * 4);
    kern_handle_close(h); _aligned_free(p); clean();
}

/* The game's own sound pipeline (main+c82cc0, c7d8d8, c7ec90; GitHub #193): its output thread fills every buffer it gets
 * back at once from a ring of two mixed blocks of 480 frames and appends zeros when the ring is empty; the mixer makes the
 * next block once one is used up (mix: how long that takes). hold: the output thread is held up that many ms twice a
 * second. The device takes whole SDL buffers of `period` frames until a block of the system's is full. No hole may be in
 * what the game appends, and SDL may not run dry. */
static void test_ring(int period, int block, double mix, unsigned hold) {
    audio_mode = "sdl"; device_period = period; device_channels = 2; last_log[0] = 0;
    uint32_t h = open_out(3, 48000, 6); IpcSession *s = session(h); AudioOut *o = s->state; FixtureEvent *ev = handles[o->event].ptr;
    unsigned char *sound = samples(4096), *zeros = samples(4096); memset(sound, 1, 4096); memset(zeros, 0, 4096);
    unsigned keep = nranges, holes = 0, dry = 0; uint64_t tag = 0;
    for (uint64_t t = 1; t <= 4; t++) append(s, t, sound, 4096, 2880, 0);
    (void)command(s, 1);
    const uint64_t t0 = clock_ns, warm = t0 + UINT64_C(4000000000), end = t0 + UINT64_C(12000000000);
    uint64_t worker = t0, output = t0, mixed = 0, cycle = t0; long long carry = 0;
    int ready = 0, half = 0, mixing = 0, counted = 0;
    for (; clock_ns < end; clock_ns += 10000, nranges = keep) {
        const uint64_t now = clock_ns;
        if (!counted && now >= warm) counted = 1, audout_summary("warm");   /* the lead has settled */
        if (now >= cycle) {
            for (cycle += (uint64_t)block * 1000000000ull / 48000; carry < block; carry += period) {
                if (o->stream->queued < period * 4) dry += (unsigned)counted, o->stream->queued = 0;
                else o->stream->queued -= period * 4;
            }
            carry -= block;
        }
        if (now >= worker) out_step(o), worker = now + 2060000;
        if (mixing && now >= mixed) mixing = 0, ready++;
        if (!mixing && ready < 2) mixing = 1, mixed = now + (uint64_t)(mix * 1e6);
        if ((now - t0) / 1000000 % 500 < hold || now < output) continue;
        if (!tag) {
            uint64_t got[1];
            if (released(s, got, sizeof got, 1)) tag = got[0], output = now + 10000;
            else output = now + (ev->set ? 10000 : 50000), ev->set = 0;
            continue;
        }
        if (!ready) holes += (unsigned)counted;
        append(s, tag, ready ? sound : zeros, 4096, 2880, 0);
        if (ready && (half ^= 1) == 0) ready--;
        tag = 0, output = now + 20000;
    }
    audout_summary("60 s");
    if (holes || dry) fprintf(stderr, "period %d block %d mix %.1f hold %u: %u buffers of zeros in 8 s, dry %u; %s\n", period, block, mix, hold, holes, dry, last_log);
    TASSERT(!holes && !dry && strstr(last_log, "; 0 holes in the game's own sound"));
    kern_handle_close(h); _aligned_free(sound); _aligned_free(zeros); clean();
}
/* ... and holes that are there are counted: one to eight buffers of zeros between two with sound, not a longer rest. */
static void test_holes(void) {
    audio_mode = "sdl"; device_period = 480; audout_summary("x");
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096), *z = samples(4096); memset(p, 1, 4096); memset(z, 0, 4096);
    (void)command(s, 1); uint64_t tag = 1, got[8]; unsigned keep = nranges;
    for (const char *c = "000s0s00000000s000000000ss"; *c; c++, nranges = keep) {   /* holes: 1 and 8; 9 is a rest */
        append(s, tag++, *c == 's' ? p : z, 4096, 960, 0);
        o->stream->queued = 0; advance(o, 10000000); (void)released(s, got, sizeof got, 1);
    }
    audout_summary("60 s"); TASSERT(strstr(last_log, "; 2 holes in the game's own sound"));
    kern_handle_close(h); _aligned_free(p); _aligned_free(z); clean();
}

/* The line of every minute: what was ready at the least, and how often and how long nothing was. */
static void test_summary(void) {
    last_log[0] = 0; audout_summary("60 s"); TASSERT(!last_log[0]);   /* no device yet: no line */
    audio_mode = "sdl"; device_period = 480;
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    unsigned char *p = samples(4096); unsigned keep = nranges; uint64_t tag = 1, got[8];
    for (; tag <= 4; tag++) append(s, tag, p, 4096, 960, 0);
    (void)command(s, 1);
    for (unsigned ms = 0; ms < 3000; ms++, nranges = keep) {
        if (ms < 1000 || ms >= 1060) {   /* the game is held up once, for 60 ms */
            (void)released(s, got, sizeof got, 1);
            while (o->npending + o->nreleased < 4) append(s, tag++, p, 4096, 960, 0);
        }
        if (ms % 10 == 0) o->stream->queued -= o->stream->queued > 480 * 4 ? 480 * 4 : o->stream->queued;
        advance(o, 1000000);
        if (ms == 999) {
            audout_summary("60 s");
            TASSERT(strstr(last_log, "60 s: 720 frames ready at the least, none 0 times (0 ms in all); up to 480 taken at once; 0 holes"));
        }
    }
    audout_summary("60 s");
    unsigned low = 9, times = 0, ms = 0;
    TASSERT(sscanf(last_log, "audout: 60 s: %u frames ready at the least, none %u times (%u ms", &low, &times, &ms) == 3);
    TASSERT(low == 0 && times == 1 && ms >= 10 && ms <= 60);
    kern_handle_close(h); _aligned_free(p); clean();
}

/* AUDIO_CHANNELS=auto: the game starts on a 5.1 receiver and the player changes to headphones. SDL follows by itself and
 * would mix the six channels down at a third of the loudness: the stream is opened again with the game's own mix, and
 * what was already played is not played again. A device whose answer changes all the time is not chased for ever. */
static void test_other_device(void) {
    audio_mode = "sdl"; device_period = 480; device_channels = 6;
    uint32_t h = open_out(3, 48000, 6); IpcSession *s = session(h); AudioOut *o = s->state;
    TASSERT(o->sdl_channels == 6 && opens == 1);
    unsigned char *p = samples(16384);
    for (uint64_t tag = 1; tag <= 8; tag++) append(s, tag, p, 16384, 480 * 12, 0);
    (void)command(s, 1);
    clock_ns += 1000000; out_step(o);
    o->stream->queued -= 720 * 12;   /* the first buffer and half of the second are played */
    clock_ns += 1000000; out_step(o);
    TASSERT(o->played == 720 && o->npending == 7 && o->pending[0].tag == 2);
    device_channels = 2; clock_ns += UINT64_C(3000000000); out_step(o);
    TASSERT(opens == 2 && streams == 1 && o->sdl_channels == 2 && o->stream->spec.channels == 2 && !o->stream->paused);
    TASSERT(o->stream->queued == 3120 * 4 && o->submitted == 3120 * 12 && o->consumed == 0);
    o->stream->queued = 0;
    for (int i = 0; i < 80; i++) { clock_ns += 1000000; out_step(o); }
    TASSERT(o->npending == 0 && o->played == 720 + 3120);
    clock_ns += UINT64_C(3000000000); out_step(o); TASSERT(opens == 2);   /* the same device: left alone */
    for (int i = 0; i < 40; i++) { device_channels = i & 1 ? 2 : 6; clock_ns += UINT64_C(3000000000); out_step(o); }
    TASSERT(opens == 1 + 8 && streams == 1);
    audio_channels = "stereo"; device_channels = 2; kern_handle_close(h); audio_channels = "auto";
    _aligned_free(p); clean();
}

/* The output the player chose (Jay, Discord 2026-12-25): by its name, left when it is unplugged, taken again when it is
 * back, and changed at once from the menu. No more of the sound is lost on the way than the lead: what the game has back
 * already stays in the old stream. */
static void test_chosen_device(void) {
    audio_mode = "sdl"; device_period = 480; device_channels = 2; cfg_ver = 1;
    outputs[0].id = 18, outputs[0].name = " Headset ", outputs[1].id = 10, outputs[1].name = "Speakers";   /* no order */
    outputs[2].id = 14, outputs[2].name = "Headset"; noutputs = 3;
    audio_device = "Headset (2)";   /* ids 14 and 18: the one that came later */
    uint32_t h = open_out(3, 48000, 2); IpcSession *s = session(h); AudioOut *o = s->state;
    TASSERT(o->stream && opened == 18 && opens == 1);
    unsigned char *p = samples(16384);
    (void)command(s, 1);
    for (uint64_t tag = 1; tag <= 8; tag++) append(s, tag, p, 16384, 480 * 4, 0);
    clock_ns += 1000000; out_step(o);
    o->stream->queued -= 720 * 4;
    clock_ns += 1000000; out_step(o);
    TASSERT(o->played == 720 && opens == 1);

    outputs[0] = outputs[2], noutputs = 2;   /* unplugged */
    clock_ns += UINT64_C(600000000); out_step(o);
    TASSERT(opened == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK && opens == 2 && streams == 1 && !o->stream->paused);
    TASSERT(o->stream->queued <= 3120 * 4 && o->stream->queued >= (int)(3120 * 4 - o->lead) && o->played == 720);
    for (int i = 0; i < 100; i++) { clock_ns += UINT64_C(100000000); out_step(o); }
    TASSERT(opens == 2);                                   /* ten seconds without it: the system's is left alone */
    outputs[2].id = 22, outputs[2].name = "Headset", noutputs = 3;   /* back, as SDL gives it: with another id */
    clock_ns += UINT64_C(600000000); out_step(o);
    TASSERT(opened == 22 && opens == 3 && streams == 1);

    audio_device = "Speakers"; cfg_ver++; clock_ns += 2000000; out_step(o);   /* the menu: at the next step */
    TASSERT(opened == 10 && opens == 4 && streams == 1);
    audio_device = ""; cfg_ver++; clock_ns += 2000000; out_step(o);
    TASSERT(opened == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK && opens == 5);

    refuses = 14; audio_device = "Headset"; cfg_ver++; clock_ns += 2000000;   /* taken by another program */
    SDL_AudioStream *playing = o->stream;
    for (int i = 0; i < 100; i++, clock_ns += UINT64_C(100000000)) out_step(o);
    TASSERT(opens == 6 && o->stream == playing);           /* one try, and the sound went on */
    cfg_ver++; out_step(o); TASSERT(opens == 6);           /* another setting changed: no new try */
    refuses = 0; audio_device = "Speakers"; cfg_ver++; out_step(o);
    audio_device = "Headset"; cfg_ver++; out_step(o);
    TASSERT(opened == 14 && opens == 8 && streams == 1);   /* chosen anew: tried again */
    refuses = 10; audio_device = "Speakers"; cfg_ver++; out_step(o);
    TASSERT(opened == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK && opens == 10 && streams == 1);
    o->stream->queued = 0;
    for (int i = 0; i < 80; i++) { clock_ns += 1000000; out_step(o); }
    TASSERT(o->npending == 0);
    kern_handle_close(h); _aligned_free(p); clean();
}

int main(int argc, char **argv) {
    TASSERT(argc >= 2);
    if (!strcmp(argv[1], "manager")) test_manager();
    else if (!strcmp(argv[1], "fractional")) test_fractional();
    else if (!strcmp(argv[1], "pause")) test_pause();
    else if (!strcmp(argv[1], "snapshot")) test_snapshot();
    else if (!strcmp(argv[1], "lead")) test_lead();
    else if (!strcmp(argv[1], "device-rate")) test_device_rate_conversion();
    else if (!strcmp(argv[1], "invalid")) test_invalid();
    else if (!strcmp(argv[1], "capacity")) test_capacity();
    else if (!strcmp(argv[1], "fifo")) test_fifo();
    else if (!strcmp(argv[1], "event-life")) test_event_life();
    else if (!strcmp(argv[1], "controls")) test_controls();
    else if (!strcmp(argv[1], "player-volume")) test_player_volume();
    else if (!strcmp(argv[1], "latency")) test_latency();
    else if (!strcmp(argv[1], "downmix")) test_downmix();
    else if (!strcmp(argv[1], "late-stereo")) test_late(2);
    else if (!strcmp(argv[1], "late-surround")) test_late(6);
    else if (!strcmp(argv[1], "late-unwanted")) test_late_unwanted();
    else if (!strcmp(argv[1], "burst-480")) test_burst(480);
    else if (!strcmp(argv[1], "burst-1024")) test_burst(1024);
    else if (!strcmp(argv[1], "burst-2048")) test_burst(2048);
    else if (!strcmp(argv[1], "other-device")) test_other_device();
    else if (!strcmp(argv[1], "chosen-device")) test_chosen_device();
    else if (!strcmp(argv[1], "summary")) test_summary();
    else if (!strcmp(argv[1], "holes")) test_holes();
    else if (!strcmp(argv[1], "ring") && argc == 6) test_ring(atoi(argv[2]), atoi(argv[3]), atof(argv[4]), (unsigned)atoi(argv[5]));
    else TASSERT(0);
    puts("audout fixture check passed");
    return 0;
}
