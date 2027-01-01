// The way into a DualSense's two voice coils (pad_haptics.h). After RenHDrum's guides for hosts (docs/integration/
// dualsense.md, recomp-games.md; MIT, see ds_haptics.h), written anew for this runtime.
//
// By cable the controller is also a sound card with four channels, its headphones, its speaker and the two coils: a sound
// stream of our own on it, which SDL asks for more when it needs it. Windows makes that sound card a second or two after
// the gamepad, so input.c asks again. By Bluetooth there is no sound card, and the coils' samples go in an output report
// every 10.667 ms, through a second handle on the controller beside SDL's; nothing is sent while nothing plays, so that the
// radio rests.
//
// The plain rumble must be off: it is another mode of the same coils, and SDL's driver leaves it when both motors are 0
// (SDL_hidapi_ps5.c, "Leaving emulated rumble bits off will restore audio haptics").
#include <stdlib.h>
#include "cfg.h"
#include "host.h"
#include "pad_haptics.h"
#include "platform/platform.h"

#define REST_NS 2000000000ull      // Bluetooth: reports go on this long after the last that moves something
#define GIVE_UP_NS 500000000ull    // ... and three that fail over this long are the end: the plain rumble then goes on
#define RUMBLE_USUAL 130.0         // RUMBLE_STRENGTH's default is the coils' full strength

struct PadHaptics {
    PlatMutex lock;                // d: the sound or Bluetooth thread, and who plays
    DsHaptics d;
    unsigned seen;                 // cfg_version its strength was read at
    SDL_AudioDeviceID device;      // the cable: the controller's sound card and our stream on it
    SDL_AudioStream *stream;
    SDL_hid_device *hid;           // Bluetooth
    PlatThread *thread;
    volatile int32_t run, broken;
};

int pad_haptics_fits(uint16_t vendor, uint16_t product) { return vendor == 0x054c && (product == 0x0ce6 || product == 0x0df2); }

// Under lock.
static void strength(PadHaptics *h) {
    unsigned v = cfg_version();
    if (v == h->seen) return;
    h->seen = v;
    ds_haptics_strength(&h->d, (float)(cfg_double("TOTK_RUMBLE_STRENGTH") / RUMBLE_USUAL));
}

static void SDLCALL more(void *user, SDL_AudioStream *stream, int wanted, int total) {
    (void)total;
    PadHaptics *h = user;
    float pcm[DS_SLOT * DS_CHANNELS];
    for (int frames = wanted / (int)(DS_CHANNELS * sizeof(float)); frames > 0;) {
        int n = frames < DS_SLOT ? frames : DS_SLOT;
        plat_mutex_lock(&h->lock);
        ds_haptics_fill(&h->d, pcm, (uint32_t)n);
        plat_mutex_unlock(&h->lock);
        if (!SDL_PutAudioStreamData(stream, pcm, n * (int)(DS_CHANNELS * sizeof(float)))) break;
        frames -= n;
    }
}

// The sound card of the one DualSense on a cable. Its name is the system's: "Speakers (DualSense Wireless Controller)",
// "Wireless Controller Analog Surround 4.0". A DualShock 4's has the second name too, but two channels.
static SDL_AudioDeviceID sound_card(void) {
    SDL_AudioDeviceID found = 0;
    int n = 0;
    SDL_AudioDeviceID *ids = SDL_GetAudioPlaybackDevices(&n);
    for (int i = 0; ids && i < n && !found; i++) {
        const char *name = SDL_GetAudioDeviceName(ids[i]);
        SDL_AudioSpec has = {0};
        int frames = 0;
        if (name && (strstr(name, "DualSense") || strstr(name, "Wireless Controller")) &&
            SDL_GetAudioDeviceFormat(ids[i], &has, &frames) && has.channels >= DS_CHANNELS)
            found = ids[i];
    }
    SDL_free(ids);
    return found;
}

static void bluetooth(void *arg) {
    PadHaptics *h = arg;
    DsBluetooth b = {0};
    uint8_t report[DS_BT_SIZE];
    uint64_t due = plat_now_ns(), moved = 0, failing = 0;
    int failed = 0;
    while (__atomic_load_n(&h->run, __ATOMIC_RELAXED)) {
        plat_mutex_lock(&h->lock);
        int moves = ds_bt_report(&b, &h->d, 64, report);
        plat_mutex_unlock(&h->lock);
        uint64_t now = plat_now_ns();
        if (moves) moved = now;
        if (moved && now - moved < REST_NS) {
            if (SDL_hid_write(h->hid, report, sizeof report) >= 0) failed = 0;
            else {
                if (!failed++) failing = now;
                if (failed >= 3 && plat_now_ns() - failing >= GIVE_UP_NS) break;
            }
        }
        due += DS_BT_PERIOD_NS;
        now = plat_now_ns();
        if (due > now) plat_sleep_ns(due - now);
        else due = now;   // late: what was missed is not sent in a burst
    }
    plat_xchg32(&h->broken, __atomic_load_n(&h->run, __ATOMIC_RELAXED));
}

PadHaptics *pad_haptics_open(SDL_Gamepad *g, int link, const char **why) {
    PadHaptics *h = calloc(1, sizeof *h);
    if (!h) { *why = "no memory"; return NULL; }
    plat_mutex_init(&h->lock);
    ds_haptics_init(&h->d, link == PAD_CABLE);
    h->seen = ~0u, strength(h);
    if (link == PAD_BLUETOOTH) {
        const char *path = SDL_GetGamepadPath(g);
        h->hid = path ? SDL_hid_open_path(path) : NULL;
        h->run = 1;
        if (!h->hid) *why = "the controller does not open a second time";
        else if (!(h->thread = plat_thread_new(bluetooth, h, "haptics"))) *why = "no thread";
        else return h;
        if (h->hid) SDL_hid_close(h->hid);
        free(h);
        return NULL;
    }
    if (!SDL_InitSubSystem(SDL_INIT_AUDIO)) *why = "no sound";
    else {
        const SDL_AudioSpec spec = {SDL_AUDIO_F32, DS_CHANNELS, DS_RATE};
        h->device = sound_card();
        if (h->device) h->stream = SDL_OpenAudioDeviceStream(h->device, &spec, more, h);
        if (h->stream && SDL_ResumeAudioStreamDevice(h->stream)) return h;
        *why = h->device ? "its sound card does not open" : "its sound card is not there";
        if (h->stream) SDL_DestroyAudioStream(h->stream);
        SDL_QuitSubSystem(SDL_INIT_AUDIO);
    }
    free(h);
    return NULL;
}

int pad_haptics_works(PadHaptics *h) {
    return h->stream ? SDL_GetAudioDeviceName(h->device) != NULL : !plat_cas32(&h->broken, 0, 0);
}

void pad_haptics_close(PadHaptics *h) {
    if (h->stream) {
        SDL_DestroyAudioStream(h->stream);   // waits for `more`
        SDL_QuitSubSystem(SDL_INIT_AUDIO);
    }
    if (h->thread) {
        plat_xchg32(&h->run, 0);
        plat_thread_join(h->thread);
    }
    if (h->hid) SDL_hid_close(h->hid);
    free(h);
}

void pad_haptics_play(PadHaptics *h, int hand, const DsNotes *n) {
    plat_mutex_lock(&h->lock);
    strength(h);
    ds_haptics_set(&h->d, hand, n);
    plat_mutex_unlock(&h->lock);
}
