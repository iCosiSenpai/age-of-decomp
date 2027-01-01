// Original host implementation; protocol facts from switchbrew/libnx audout.c/h
// and the target SDK OpenAudioOut wrapper. No system firmware code is used.
// PCM16 snapshots are copied into the SDL stream on append. A buffer goes back to
// the guest once SDL holds a lead of `lead` bytes (two device periods plus one
// guest buffer) without it: HWAoI keeps only four 5-ms buffers in flight, and
// releasing them only when the device pulled their bytes left less queued than
// one SDL/PipeWire period (1024 frames), so every period ended in silence.
// Explicit AUDIO=none or an unavailable audio device uses a real-time sample clock instead. A device that appears later
// (a headset or a receiver switched on after the game) is taken within 3 s; one that goes away SDL replaces by itself.
// Only the default device is exposed; unsupported formats/modes fail visibly.
// The SDL gain is the game's own volume (SetAudioOutVolume) times the player's: TOTK_VOLUME (0..300 %, the launcher's
// and the menu's master volume) and, with TOTK_MUTE_UNFOCUSED=1, silence while the game window is not in front. Both
// are live; TOTK_AUDIO_LATENCY=low|normal|high (10, 20, 40 ms device periods) applies when the output opens.
// The game opens a 5.1 output (FL, FR, FC, LFE, BL, BR). On a device with fewer than six channels it is mixed to stereo
// here (audio_downmix.h, as Ryujinx does), not by SDL: SDL's 5.1-to-stereo conversion weighs the front channels 0.29
// (about -10.6 dB), so on headphones and stereo speakers the whole game played about a third as loud as on the console
// (a player on RecompLauncher needed the volume at 200 %, 2026-12-07). TOTK_AUDIO_CHANNELS=auto|stereo|surround: auto
// mixes to stereo when the default output has fewer than six channels; stereo always; surround hands SDL all six.
// SDL follows the default output by itself when the player changes it, but the choice above is made for one device: with
// auto it is made again every OUT_RETRY_NS, and the stream is opened again when it differs (a receiver, then headphones).
// TOTK_AUDIO_DEVICE names another output than the default one (audio_device.h). It is live: the worker looks every
// OUT_LOOK_NS which output should play and opens that one when it is not the one that does: another choice in the menu,
// the chosen one unplugged (SDL plays on into nothing) or back. One that does not open is not tried again until it is
// chosen or plugged in anew: opening takes its time, and the sound goes on meanwhile.
//
// The lead: SDL's device period is what it asked for, not what is taken at once. Under PipeWire the system's own block
// (1024 frames as a rule, 2048 with some programs open) stays as it is, so SDL's 480-frame buffers go two or three at a
// time: 1440 frames were taken from a lead of 1200, and 15 ms were left for the game to make the next ones, 5 ms at 2048
// (GitHub #193: stutter on a PC with four cores, gone when the system's block was forced to 480). So the worker watches
// how much goes at once and the lead is two of those plus a guest buffer.
//
// The pace: a lead alone did not help (GitHub #193, still with 0.4.9). The game's output thread (main+c82cc0) fills every
// buffer it gets back at once, from a ring of two blocks of 10 ms that its mixer (main+c7ec90) has ready: four buffers.
// One more before the next block is mixed, and it appends 5 ms of zeros. The console gives back one every 5 ms. With
// SDL's buffers going three at a time six came back within microseconds, and the sound had holes that nothing here or in
// pw-top showed: 12 a second at a block of 1024, 100 with 40 ms buffers. So they go back one by one, on a clock.
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <SDL3/SDL.h>
#include "audout.h"
#include "audio_device.h"
#include "audio_downmix.h"
#include "cfg.h"
#include "platform/platform.h"

#define OUT_MAX_BUFFERS 64
#define OUT_RETRY_NS 3000000000ull
#define OUT_LOOK_NS 500000000ull     // how often the chosen output is looked for
#define OUT_BURST_NS 4000000ull      // what SDL takes within this time counts as taken at once
#define OUT_BURST_LATE_NS 6000000ull // a tick later than this saw several periods together: it says nothing
#define OUT_WINDOW_NS 5000000000ull  // how long the largest ones count
#define OUT_MAX_BYTES (16u * 1024u * 1024u)
typedef struct { uint64_t next, address, capacity, size, offset; } OutWire;
_Static_assert(sizeof(OutWire) == 40, "AudioOutBuffer");
typedef struct { uint64_t tag, bytes, used, end; uint8_t *data; } OutBuffer;  // end: stream offset past its bytes
typedef struct {
    PlatMutex lock;
    PlatThread *thread;
    SDL_AudioStream *stream;
    int sdl_audio;             // this stream holds a reference on SDL's audio subsystem (released in out_close)
    int wanted;                // not AUDIO=none: without a stream the worker looks for a device every OUT_RETRY_NS
    uint64_t tried_ns;         // when it last did
    SDL_AudioDeviceID device, refused;   // the output the stream is on, and a chosen one that did not open
    char asked[AUDIO_OUTPUT_NAME];       // TOTK_AUDIO_DEVICE when `refused` was written
    uint64_t look_ns;          // when to look for the chosen output again
    unsigned device_seen;      // cfg_version then
    volatile int32_t running;
    uint32_t event, state, rate, channels, lead;
    uint32_t base_lead;        // the lead for SDL's own period; `lead` is this or more (out_watch)
    uint64_t burst, burst_ns;  // game bytes taken since burst_ns
    int burst_late;            // a late tick is part of it
    uint64_t top[3], window_ns, burst_max;   // the three largest of this window; the third of the last or this one
    unsigned lead_logs, reopened;
    uint32_t sdl_channels;     // what the SDL stream takes: channels, or 2 when 5.1 is mixed to stereo here
    int16_t *mix;              // the stereo mix of one appended buffer (grows to the largest)
    size_t mix_frames;
    uint64_t played, last_ns, fraction, submitted, consumed;
    float volume;              // the game's own (SetAudioOutVolume, 0..1)
    float host, gain;          // the player's factor (volume and background mute), and the gain SDL has
    unsigned host_seen;        // cfg_version the player's volume was read at
    int mute_unfocused;        // TOTK_MUTE_UNFOCUSED at that version
    OutBuffer pending[OUT_MAX_BUFFERS];
    uint64_t released[OUT_MAX_BUFFERS];
    unsigned npending, nreleased;
    unsigned away;             // handed back ahead of the device and not filled again yet
    uint64_t next_ns;          // when the next one may go back (out_tick)
    unsigned quiet;            // buffers of nothing but zeros since the last one with sound (out_sum_quiet)
    int sounded;               // there was one with sound
    // TRACE=audio: per-second appends, smallest/largest buffer, lowest SDL queue and ticks it ran dry.
    uint64_t tr_ns, tr_appends, tr_min, tr_max, tr_dry, tr_ticks;
    int tr_low;
} AudioOut;

// How the sound did since the last audout_summary (perf.c, with the frame times of the minute): the game's frames that
// waited for the device at the least, how often and how long none did, and the most that was taken at once. A player's
// log then says whether the game was late or the sound broke further on, in SDL or the system (GitHub #193: it stutters
// on a wireless headset under PipeWire although enough is ready here).
static volatile int64_t sum_ticks, sum_low = INT64_MAX, sum_dry, sum_dry_ns, sum_burst, sum_holes;
static uint64_t sum_dry_since;   // the worker's and the game's calls, under o->lock

static void out_sum(const AudioOut *o, uint64_t queued, uint64_t now) {
    int64_t frames = (int64_t)(queued / (2 * o->channels)), burst = (int64_t)(o->burst_max / (2 * o->channels));
    plat_inc64(&sum_ticks);
    if (frames < __atomic_load_n(&sum_low, __ATOMIC_RELAXED)) __atomic_store_n(&sum_low, frames, __ATOMIC_RELAXED);
    if (burst > __atomic_load_n(&sum_burst, __ATOMIC_RELAXED)) __atomic_store_n(&sum_burst, burst, __ATOMIC_RELAXED);
    if (!queued && !sum_dry_since) plat_inc64(&sum_dry);
    if (sum_dry_since) plat_add64(&sum_dry_ns, (int64_t)(now - sum_dry_since));
    sum_dry_since = queued ? 0 : now;
}
// A hole: one to eight buffers (up to 40 ms) of nothing but zeros between two with sound. The game's own silence is longer.
static void out_sum_quiet(AudioOut *o, const uint8_t *pcm, uint64_t bytes) {
    int zero = bytes && !pcm[0] && !memcmp(pcm, pcm + 1, (size_t)bytes - 1);
    if (zero) { o->quiet++; return; }
    if (o->sounded && o->quiet && o->quiet <= 8) plat_inc64(&sum_holes);
    o->quiet = 0, o->sounded = 1;
}
void audout_summary(const char *tag) {
    int64_t ticks = plat_xchg64(&sum_ticks, 0), low = plat_xchg64(&sum_low, INT64_MAX), dry = plat_xchg64(&sum_dry, 0);
    int64_t dry_ns = plat_xchg64(&sum_dry_ns, 0), burst = plat_xchg64(&sum_burst, 0), holes = plat_xchg64(&sum_holes, 0);
    if (!ticks) return;
    rt_log("audout: %s: %lld frames ready at the least, none %lld times (%.0f ms in all); up to %lld taken at once; "
           "%lld holes in the game's own sound", tag, (long long)low, (long long)dry, dry_ns / 1e6, (long long)burst, (long long)holes);
}

int audout_output_names(char *names, size_t each, int max) {
    AudioOutput all[AUDIO_OUTPUT_MAX];
    int n = audio_outputs(all, max < AUDIO_OUTPUT_MAX ? max : AUDIO_OUTPUT_MAX);
    for (int i = 0; i < n; i++) snprintf(names + (size_t)i * each, each, "%s", all[i].name);
    return n;
}

static void out_need(int ok, const char *what) {
    if (!ok) { ipc_backtrace(); rt_fatal("audout: %s", what); }
}
int gfx_window_focused(void);   // gfx.h: 1 while the game window has the input focus

// The stream's SDL gain: the game's volume times the player's (see the top of the file). Called with o->lock held on
// open, on SetAudioOutVolume and on every append, so a changed setting or focus reaches the sound within a buffer.
static void out_apply_gain(AudioOut *o) {
    unsigned version = cfg_version();
    if (version != o->host_seen) {
        o->host_seen = version;
        double pct = cfg_double("TOTK_VOLUME");
        o->host = (float)((pct > 0 ? (pct < 300 ? pct : 300) : 0) / 100);
        o->mute_unfocused = cfg_bool("TOTK_MUTE_UNFOCUSED");
    }
    float gain = o->volume * o->host;
    if (o->mute_unfocused && !gfx_window_focused()) gain = 0;
    if (o->stream && gain != o->gain) {
        out_need(SDL_SetAudioStreamGain(o->stream, gain), "SDL gain failed");
        o->gain = gain;
    }
}

// Whether a 5.1 output is mixed to stereo here for this device (see the top of the file). Called with SDL's audio up.
static int out_mix_to_stereo(SDL_AudioDeviceID id) {
    const char *mode = cfg_value("TOTK_AUDIO_CHANNELS");
    if (!strcmp(mode, "stereo")) return 1;
    if (!strcmp(mode, "surround")) return 0;
    SDL_AudioSpec device;
    int frames = 0;
    // A device whose format SDL cannot tell is taken for stereo, what most PCs have.
    if (!SDL_GetAudioDeviceFormat(id, &device, &frames)) return 1;
    return device.channels < 6;
}

// SDL device period for TOTK_AUDIO_LATENCY: low 480 frames (10 ms at 48 kHz, the default), normal 960, high 1920.
static const char *out_latency_frames(void) {
    const char *v = cfg_value("TOTK_AUDIO_LATENCY");
    return !strcmp(v, "high") ? "1920" : !strcmp(v, "normal") ? "960" : "480";
}
typedef struct { SDL_AudioStream *stream; uint32_t channels, lead; SDL_AudioDeviceID id; } OutDevice;   // channels: sdl_channels
// The output that should play now: the chosen one when it is there and opens, else the default. With SDL's audio up.
static SDL_AudioDeviceID out_which(AudioOut *o) {
    const char *name = cfg_value("TOTK_AUDIO_DEVICE");
    if (strcmp(o->asked, name)) o->refused = 0, snprintf(o->asked, sizeof o->asked, "%s", name);
    SDL_AudioDeviceID id = audio_output_by_name(name);
    return id && id != o->refused ? id : SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK;
}
// Opens the output that should play; d->stream NULL without a usable one. Called while no other thread has o, or by the
// worker without o->lock: a device may take its time to open.
static void out_open(AudioOut *o, OutDevice *d) {
    *d = (OutDevice){.channels = o->channels};
    if (!o->sdl_audio && !SDL_InitSubSystem(SDL_INIT_AUDIO)) return;
    o->sdl_audio = 1;
    d->id = out_which(o);
    if (o->channels == 6 && out_mix_to_stereo(d->id)) d->channels = 2;
    SDL_AudioSpec spec = {SDL_AUDIO_S16, (int)d->channels, (int)o->rate};
    // A 10-ms device period keeps the lead short; AUDIO_LATENCY trades it for fewer underruns on slow or Bluetooth
    // outputs. An explicit SDL hint still wins.
    if (!SDL_GetHint(SDL_HINT_AUDIO_DEVICE_SAMPLE_FRAMES))
        SDL_SetHint(SDL_HINT_AUDIO_DEVICE_SAMPLE_FRAMES, out_latency_frames());
    d->stream = SDL_OpenAudioDeviceStream(d->id, &spec, NULL, NULL);
    if (!d->stream && d->id != SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK) {
        rt_log("audout: the chosen audio output does not open (%s): the system's plays", SDL_GetError());
        o->refused = d->id;
        if (o->stream && o->device == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK) return;   // it plays already
        d->id = SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK;
        d->channels = o->channels == 6 && out_mix_to_stereo(d->id) ? 2 : o->channels;
        spec.channels = (int)d->channels;
        d->stream = SDL_OpenAudioDeviceStream(d->id, &spec, NULL, NULL);
    }
    if (!d->stream) return;
    SDL_AudioSpec device;
    int period = 0;
    if (!SDL_GetAudioDeviceFormat(SDL_GetAudioStreamDevice(d->stream), &device, &period) || period <= 0 || device.freq <= 0) {
        period = 1024;
        device.freq = (int)o->rate;
    }
    // SDL reports frames at the DEVICE rate; queued bytes are measured
    // at the guest stream's rate. Round up before adding two periods.
    uint64_t guest_period = ((uint64_t)period * o->rate + (unsigned)device.freq - 1) / (unsigned)device.freq;
    uint64_t lead = (2 * guest_period + o->rate / 200) * 2u * o->channels;
    out_need(lead <= OUT_MAX_BYTES, "unsupported audio device period");
    d->lead = (uint32_t)lead;
}

// The game's samples, whole frames, into the stream.
static void out_put(AudioOut *o, const uint8_t *pcm, uint64_t bytes) {
    if (!bytes) return;
    if (o->sdl_channels == o->channels) {
        out_need(SDL_PutAudioStreamData(o->stream, pcm, (int)bytes), "SDL sample submission failed");
        return;
    }
    // 5.1 mixed to stereo (out_mix_to_stereo): SDL gets a third of the bytes; the accounting stays in the game's.
    size_t frames = (size_t)(bytes / 12);
    if (frames > o->mix_frames) {
        int16_t *grown = realloc(o->mix, frames * 4);
        out_need(grown != NULL, "downmix allocation");
        o->mix = grown, o->mix_frames = frames;
    }
    audio_downmix_51((const int16_t *)pcm, o->mix, frames);
    out_need(SDL_PutAudioStreamData(o->stream, o->mix, (int)(frames * 4)), "SDL sample submission failed");
}

static void out_take(AudioOut *o, const OutDevice *d) {
    o->stream = d->stream, o->device = d->id, o->sdl_channels = d->channels, o->lead = o->base_lead = d->lead;
    o->burst = o->burst_max = o->top[0] = o->top[1] = o->top[2] = 0;
    o->burst_ns = o->window_ns = kern_now_ns();
}

// The stream takes over from the silent clock or from another device's stream (lock held): what has not been played of
// the pending buffers goes into it, and the accounting starts with it.
static void out_adopt(AudioOut *o, const OutDevice *d) {
    if (o->stream)   // buffers in a stream are counted by their end, not by what was used of them
        for (unsigned i = 0; i < o->npending; i++) {
            OutBuffer *b = &o->pending[i];
            uint64_t left = b->end > o->consumed ? b->end - o->consumed : 0;
            if (left < b->bytes - b->used) b->used = b->bytes - left;
        }
    out_take(o, d);
    o->gain = 1;   // SDL streams start at gain 1
    o->submitted = o->consumed = o->fraction = 0;
    for (unsigned i = 0; i < o->npending; i++) {
        OutBuffer *b = &o->pending[i];
        out_put(o, b->data + b->used, b->bytes - b->used);
        b->end = o->submitted += b->bytes - b->used;
    }
    out_apply_gain(o);
    if (!o->state) out_need(SDL_ResumeAudioStreamDevice(o->stream), "SDL resume failed");
}

static IpcBuffer out_input(const IpcRequest *rq) {
    if (rq->na && rq->a[0].size) return rq->a[0];
    return rq->nx ? rq->x[0] : (IpcBuffer){0};
}
static IpcBuffer out_output(const IpcRequest *rq, IpcResponse *rs) {
    if (rq->nb && rq->b[0].size) return rq->b[0];
    if (rq->nc && rq->c[0].size) {
        rs->xout[rs->nxout++] = (IpcBuffer){rq->c[0].addr, rq->c[0].size, 0};
        return rq->c[0];
    }
    return (IpcBuffer){0};
}
// Caller holds lock. Retain release IDs until the guest retrieves them.
static void out_release_head(AudioOut *o) {
    out_need(o->npending && o->nreleased < OUT_MAX_BUFFERS, "release queue overflow");
    o->released[o->nreleased++] = o->pending[0].tag;
    free(o->pending[0].data);
    memmove(o->pending, o->pending + 1, (--o->npending) * sizeof(o->pending[0]));
    kern_event_signal(o->event);
}
static void out_consume(AudioOut *o, uint64_t bytes, int played) {
    uint64_t consumed = 0;
    while (o->npending) {
        OutBuffer *b = &o->pending[0];
        uint64_t n = b->bytes - b->used;
        if (n > bytes) n = bytes;
        b->used += n; bytes -= n; consumed += n;
        if (b->used != b->bytes) break;
        out_release_head(o);
    }
    if (played) o->played += consumed / (2 * o->channels);
}
// What the device takes at once, from what is gone since the last tick (the top of the file). The third largest of a
// window counts, so that one hiccup changes nothing; more is believed at once, less when a window has passed.
static void out_watch(AudioOut *o, uint64_t taken, uint64_t now, uint64_t elapsed) {
    if (now - o->burst_ns > OUT_BURST_NS) {
        if (!o->burst_late)
            for (int i = 0; i < 3; i++)
                if (o->burst > o->top[i]) {
                    memmove(&o->top[i + 1], &o->top[i], (size_t)(2 - i) * sizeof o->top[0]);
                    o->top[i] = o->burst;
                    break;
                }
        o->burst = 0, o->burst_late = 0;
        if (taken) o->burst_ns = now;
    }
    if (taken) o->burst += taken, o->burst_late |= elapsed > OUT_BURST_LATE_NS;
    const int over = now - o->window_ns >= OUT_WINDOW_NS;
    if (o->top[2] > o->burst_max || over) o->burst_max = o->top[2];
    if (over) o->window_ns = now, o->top[0] = o->top[1] = o->top[2] = 0;
    uint64_t lead = 2 * o->burst_max + o->rate / 200 * 2u * o->channels, most = (uint64_t)o->rate * 2u * o->channels;
    if (lead > most) lead = most;
    if (lead < o->base_lead) lead = o->base_lead;
    if (lead == o->lead) return;
    o->lead = (uint32_t)lead;
    if (o->lead_logs++ < 8)
        rt_log("audout: the system takes %llu frames at once: lead %u frames",
               (unsigned long long)(o->burst_max / (2 * o->channels)), o->lead / (2 * o->channels));
}
static void out_tick(AudioOut *o, uint64_t now) {
    uint64_t elapsed = now >= o->last_ns ? now - o->last_ns : 0;
    o->last_ns = now;
    if (o->stream) {
        // Device-side accounting runs with or without pending buffers: early-released bytes stay in SDL's queue.
        int sdl_queued = SDL_GetAudioStreamQueued(o->stream);
        out_need(sdl_queued >= 0, "SDL queue accounting");
        // SDL counts its input's bytes; with 5.1 mixed to stereo that is a third of the game's (whole frames).
        int queued = o->sdl_channels == o->channels ? sdl_queued
                                                    : sdl_queued / (int)(2 * o->sdl_channels) * (int)(2 * o->channels);
        out_need((uint64_t)queued <= o->submitted - o->consumed, "SDL queue accounting");
        uint64_t at = o->submitted - (uint64_t)queued;
        // SDL input is whole PCM frames. Do not accumulate partial-frame loss.
        at -= at % (2 * o->channels);
        if (!o->state) out_watch(o, at - o->consumed, now, elapsed);
        o->played += (at - o->consumed) / (2 * o->channels);
        o->consumed = at;
        if (!o->state) out_sum(o, (uint64_t)queued, now);
        else sum_dry_since = 0;
        if (rt_trace & RT_TRACE_AUDIO) {
            o->tr_ticks++;
            if (!queued && !o->state) o->tr_dry++;
            if (o->tr_low < 0 || queued < o->tr_low) o->tr_low = queued;
            if (now - o->tr_ns >= 1000000000ull) {
                rt_log("audout trace: %llu appends (%llu..%llu frames), SDL queue low %d frames, dry %llu of %llu ticks, "
                       "%u pending, lead %u frames", (unsigned long long)o->tr_appends, (unsigned long long)o->tr_min,
                       (unsigned long long)o->tr_max, o->tr_low / (int)(2 * o->channels),
                       (unsigned long long)o->tr_dry, (unsigned long long)o->tr_ticks, o->npending,
                       o->lead / (2 * o->channels));
                o->tr_ns = now; o->tr_appends = o->tr_max = o->tr_dry = o->tr_ticks = 0; o->tr_min = ~0ull; o->tr_low = -1;
            }
        }
        if (o->state) return;
        // Every pending buffer's bytes are already queued in SDL. Hand them back from the lead on, one at a time and only
        // when the game has filled the one before (the top of the file): never faster than 5/4 of real time, or twice that
        // while less than one of the system's blocks is queued. What has been played goes back without an answer too: a
        // game that stops its sound waits for all of them.
        while (o->npending && o->pending[0].end <= at + o->lead && now >= o->next_ns &&
               (!o->away || o->pending[0].end <= at)) {
            uint64_t ns = o->pending[0].bytes * 1000000000ull / (2ull * o->channels * o->rate);
            ns = (uint64_t)queued < o->burst_max ? ns / 2 : ns * 4 / 5;
            if (o->next_ns + ns < now) o->next_ns = now - ns;   // after a wait the next one follows at once, no more
            o->next_ns += ns;
            out_release_head(o);
            o->away++;
        }
        return;
    }
    if (o->state || !o->npending) { o->fraction = 0; return; }
    {
        // Saturate a long suspension to the bounded queue duration; do not wrap.
        if (elapsed > 100000000000ull) elapsed = 100000000000ull;
        uint64_t scaled = elapsed * o->rate + o->fraction;
        uint64_t frames = scaled / 1000000000ull;
        o->fraction = scaled % 1000000000ull;
        out_consume(o, frames * (2 * o->channels), 1);
    }
}
static void out_step(AudioOut *o) {
    OutDevice d = {0};
    SDL_AudioStream *old = NULL;
    const SDL_AudioDeviceID was = o->device;
    uint64_t now = kern_now_ns();
    // only this thread sets o->stream once it runs
    if (o->wanted && o->stream && (now >= o->look_ns || o->device_seen != cfg_version())) {
        o->look_ns = now + OUT_LOOK_NS, o->device_seen = cfg_version();
        if (out_which(o) != o->device) {
            out_open(o, &d);
            if (!d.stream) o->look_ns = now + OUT_RETRY_NS;
        }
    }
    if (o->wanted && !d.stream && now - o->tried_ns >= OUT_RETRY_NS) {
        o->tried_ns = now;
        // a driver that answers differently each time gets eight tries
        if (!o->stream) out_open(o, &d);
        else if (o->channels == 6 && o->reopened < 8 && (out_mix_to_stereo(o->device) ? 2u : 6u) != o->sdl_channels)
            o->reopened++, out_open(o, &d);
    }
    plat_mutex_lock(&o->lock);
    out_tick(o, kern_now_ns());
    if (d.stream) old = o->stream, out_adopt(o, &d);
    plat_mutex_unlock(&o->lock);
    if (!d.stream) return;
    rt_log("audout: %s: SDL output%s, lead %u frames",
           !old ? "an audio device is there now" : d.id == was ? "the audio output has other channels now"
           : d.id != SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK ? "the chosen audio output plays now"
           : *o->asked ? "the chosen audio output is not there: the system's plays" : "the system's audio output plays now",
           d.channels != o->channels ? " (5.1 mixed to stereo here)" : "", d.lead / (2u * o->channels));
    if (old) SDL_DestroyAudioStream(old);
}
static void out_worker(void *state) {
    AudioOut *o = state;
    while (plat_cas32(&o->running, 0, 0)) {
        out_step(o);
        plat_sleep_ms(2);
    }
}
static void out_close(void *state) {
    AudioOut *o = state;
    plat_xchg32(&o->running, 0);
    int away = kern_core_away();
    plat_thread_join(o->thread);
    if (o->stream) SDL_DestroyAudioStream(o->stream);
    if (o->sdl_audio) SDL_QuitSubSystem(SDL_INIT_AUDIO);
    kern_core_back(&away);
    for (unsigned i = 0; i < o->npending; i++) free(o->pending[i].data);
    kern_handle_close(o->event);
    rt_log("audout: closed after %llu consumed PCM frames", (unsigned long long)o->played);
    free(o->mix);
    free(o);
}
static void out_append(AudioOut *o, const IpcRequest *rq) {
    uint64_t tag = IPC_ARG(rq, uint64_t, 0);
    IpcBuffer in = out_input(rq);
    out_need(in.size == sizeof(OutWire), "Append buffer descriptor size");
    OutWire w;
    memcpy(&w, ipc_guest(in.addr, in.size), sizeof w);
    out_need(tag != 0, "zero buffer identifier");
    out_need(w.next == 0, "linked audio buffers unsupported");
    out_need(w.address && !(w.address & 0xfff) && w.capacity && !(w.capacity & 0xfff), "sample buffer alignment");
    out_need(w.capacity <= OUT_MAX_BYTES && w.offset <= w.capacity && w.size <= w.capacity - w.offset,
             "sample buffer range");
    out_need(w.size % (2 * o->channels) == 0 && w.offset % (2 * o->channels) == 0, "partial PCM frame");
    // Validate the entire advertised guest range before any pointer arithmetic.
    const uint8_t *source = ipc_guest(w.address, w.capacity);
    out_need(o->npending + o->nreleased < OUT_MAX_BUFFERS, "too many owned buffers");
    uint64_t total = w.size;
    for (unsigned i = 0; i < o->npending; i++) {
        out_need(o->pending[i].tag != tag, "duplicate buffer identifier");
        total += o->pending[i].bytes;
    }
    for (unsigned i = 0; i < o->nreleased; i++) out_need(o->released[i] != tag, "unretrieved buffer identifier");
    out_need(total <= OUT_MAX_BYTES, "PCM queue byte limit");
    uint8_t *copy = malloc(w.size ? (size_t)w.size : 1);
    out_need(copy != NULL, "sample allocation");
    memcpy(copy, source + w.offset, (size_t)w.size);
    out_sum_quiet(o, copy, w.size);
    if (o->stream) out_put(o, copy, w.size);
    o->submitted += w.size;
    if (rt_trace & RT_TRACE_AUDIO) {
        uint64_t f = w.size / (2 * o->channels);
        o->tr_appends++;
        if (f < o->tr_min) o->tr_min = f;
        if (f > o->tr_max) o->tr_max = f;
    }
    o->pending[o->npending++] = (OutBuffer){tag, w.size, 0, o->submitted, copy};
    if (o->away) o->away--;
}
static void out_handler(IpcSession *s, const IpcRequest *rq, IpcResponse *rs) {
    AudioOut *o = s->state;
    plat_mutex_lock(&o->lock);
    out_tick(o, kern_now_ns());
    switch (rq->cmd) {
    case 0: IPC_OUT(rs, o->state); break;
    case 1:
        if (o->state) {
            if (o->stream) out_need(SDL_ResumeAudioStreamDevice(o->stream), "SDL resume failed");
            o->last_ns = kern_now_ns(); o->fraction = 0; o->state = 0;
            rt_log("audout: started %u Hz PCM16 x%u", o->rate, o->channels);
        }
        break;
    case 2:
        // Stop only the host stream, retaining unconsumed buffers for restart or
        // an explicit Flush. No buffer is falsely reported as played on Stop.
        if (o->stream) out_need(SDL_PauseAudioStreamDevice(o->stream), "SDL pause failed");
        o->state = 1; o->fraction = 0; break;
    case 3: case 7: out_append(o, rq); out_apply_gain(o); break;
    case 4: rs->copy[rs->ncopy++] = kern_event_readable(o->event); break;
    case 5: case 8: {
        IpcBuffer out = out_output(rq, rs);
        out_need(out.size >= 8 && out.size % 8 == 0, "released-buffer output size");
        uint32_t n = o->nreleased;
        if (n > out.size / 8) n = (uint32_t)(out.size / 8);
        memcpy(ipc_guest(out.addr, out.size), o->released, (size_t)n * 8);
        memmove(o->released, o->released + n, (o->nreleased - n) * 8);
        o->nreleased -= n;
        if (o->nreleased) kern_event_signal(o->event);
        IPC_OUT(rs, n); break;
    }
    case 6: {
        uint64_t tag = IPC_ARG(rq, uint64_t, 0);
        uint8_t found = 0;
        for (unsigned i = 0; i < o->npending; i++) found |= o->pending[i].tag == tag;
        IPC_OUT(rs, found); break;
    }
    case 9: { uint32_t n = o->npending; IPC_OUT(rs, n); break; }
    case 10: IPC_OUT(rs, o->played); break;
    case 11: {
        uint8_t flushed = o->state && o->npending;
        // Early-released bytes may still sit in SDL's queue with nothing pending; a stopped flush drops them too.
        if (o->state && (flushed || o->submitted != o->consumed)) {
            if (o->stream) out_need(SDL_ClearAudioStream(o->stream), "SDL flush failed");
            while (o->npending) out_release_head(o);
            o->submitted = o->consumed = o->fraction = 0;
        }
        IPC_OUT(rs, flushed); break;
    }
    case 12: {
        float v = IPC_ARG(rq, float, 0);
        out_need(isfinite(v) && v >= 0 && v <= 1, "volume outside 0..1");
        o->volume = v;
        out_apply_gain(o); break;
    }
    case 13: IPC_OUT(rs, o->volume); break;
    default: plat_mutex_unlock(&o->lock); ipc_unimplemented(s, rq);
    }
    plat_mutex_unlock(&o->lock);
}
void audout_manager_handler(IpcSession *s, const IpcRequest *rq, IpcResponse *rs) {
    switch (rq->cmd) {
    case 0: case 2: {
        IpcBuffer out = out_output(rq, rs);
        uint32_t count = out.size >= 0x100 ? 1 : 0;
        if (count) { char *p = ipc_guest(out.addr, out.size); memset(p, 0, 0x100); memcpy(p, "DeviceOut", 10); }
        IPC_OUT(rs, count); return;
    }
    case 1: case 3: {
        uint32_t rate = IPC_ARG(rq, uint32_t, 0);
        uint16_t channels = IPC_ARG(rq, uint16_t, 4);
        uint16_t reserved = IPC_ARG(rq, uint16_t, 6);
        uint64_t aruid = IPC_ARG(rq, uint64_t, 8);
        out_need(rq->has_pid && rq->ncopy == 1 && rq->copy[0] == 0xffff8001u, "Open requires current-process handle/PID");
        // High half is reserved, not another channel-count field. libnx's
        // historical default sets it to 2 while the low-half count is zero.
        (void)reserved;
        if (!rate) rate = 48000;
        if (!channels) channels = 2;
        out_need(rate == 48000 && (channels == 1 || channels == 2 || channels == 6), "unsupported rate/channel count");
        IpcBuffer in = out_input(rq), out = out_output(rq, rs);
        out_need(in.size && in.size <= 0x100 && out.size >= 0x100, "device name buffers");
        const char *name = ipc_guest(in.addr, in.size);
        out_need(memchr(name, 0, (size_t)in.size) != NULL, "unterminated device name");
        out_need(!*name || !strcmp(name, "DeviceOut"), "unsupported output device");
        char *name_out = ipc_guest(out.addr, out.size);
        memset(name_out, 0, 0x100); memcpy(name_out, "DeviceOut", 10);
        AudioOut *o = calloc(1, sizeof *o);
        out_need(o != NULL, "state allocation");
        o->state = 1; o->rate = rate; o->channels = o->sdl_channels = channels; o->volume = 1;
        o->host = 1; o->gain = 1; o->host_seen = ~0u;   // SDL streams start at gain 1; the first apply reads the setting
        o->last_ns = kern_now_ns(); o->event = kern_event_new();
        o->tr_ns = o->last_ns; o->tr_min = ~0ull; o->tr_low = -1;
        plat_mutex_init(&o->lock);
        const char *mode = cfg_get("TOTK_AUDIO");
        const int silent = (mode && !strcmp(mode, "none")) || cfg_get("TOTK_AUDIO_OFF");
        o->wanted = !silent, o->tried_ns = o->last_ns;
        if (o->wanted) {
            OutDevice d;
            out_open(o, &d);
            if (d.stream) out_take(o, &d);
            else rt_log("audout: no usable SDL audio device (%s); playing without sound until there is one", SDL_GetError());
        }
        out_apply_gain(o);   // the player's volume from the first sample (no other thread has o yet)
        o->running = 1;
        o->thread = plat_thread_new(out_worker, o, "audout");
        out_need(o->thread != NULL, "worker creation");
        struct { uint32_t rate, channels, format, state; } info = {rate, channels, 2, 1};
        IPC_OUT(rs, info);
        rs->move[rs->nmove++] = ipc_session_new("IAudioOut", out_handler, o, out_close);
        rt_log("audout: opened %u Hz PCM16 x%u, aruid %#llx, %s%s, lead %u frames", rate, channels,
               (unsigned long long)aruid, !o->stream ? "silent sample clock" : o->device == SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK ?
               *o->asked ? "SDL output (the chosen one is not there: the system's)" : "SDL output" : "SDL output (the chosen one)",
               o->stream && o->sdl_channels != channels ? " (5.1 mixed to stereo here)" : "",
               o->lead / (2u * channels));
        return;
    }
    default: ipc_unimplemented(s, rq);
    }
}
