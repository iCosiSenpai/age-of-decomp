// Host input for nn::hid (runtime/ov_input.c): an SDL3 gamepad (no SDL window needed), the keyboard and the mouse,
// merged into Switch npad button bits and stick axes. Button order follows libnx HidNpadButton (ISC). The key and pad
// bindings are the tables in input_map.c (totk.ini overrides them). The keyboard and the mouse come from the window
// system's back end (input_wsys.h: input_win.c with Win32, input_sdl.c with SDL), which also owns the cursor capture.
// Keys and their map: docs/controls.md.
//
// One thread of our own makes every SDL call on the gamepads (pad_main), rumble and the six-axis sensor included. SDL
// waits for drivers inside those calls, all of them behind one lock of its own: each time a HID device of any kind
// comes or goes, DirectInput lists the devices again inside SDL_UpdateGamepads, about 100 ms and three times (on some
// PCs a minute, SDL's source says); opening a Switch controller sends it a dozen commands of up to 100 ms each; and a
// driver may never answer. (GitHub #149's log ends at this start; whether a driver hung there or the process ended is
// not known.) Everybody else reads the pads' last state under `lock`, which is never held across an SDL call, and
// leaves its rumble there for the thread to send.
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include "input_feed.h"
#include <string.h>
#include <SDL3/SDL.h>

#include "cfg.h"
#include "host.h"
#include "input.h"
#include "input_map.h"
#include "pad_haptics.h"
#if __has_include("aod_nintendo.h")
#include "aod_nintendo.h"
#else
static inline int aod_nintendo_start(const char *path, int test) { (void)path; (void)test; return 0; }
static inline void aod_nintendo_tick(void) {}
static inline void aod_nintendo_stop(void) {}
#endif
#include "input_wsys.h"
#include "nvn_api.h"
#include "photo.h"
#include "ui/menu.h"
#include "vk.h"
#include "platform/platform.h"

enum { STICK_MAX = 32767, STICK_DIR = 16384, TRIGGER_ON = 16384, RESCAN_MS = 1000 };

static PlatMutex lock = PLAT_MUTEX_INIT;
static int state;                    // 0 not started, 1 running, 2 the keyboard alone (SDL failed), -1 disabled

// Every connected gamepad is open, in connection order. Each belongs to at most one player (assign below): co-op runs
// player 1 and player 2 from separate devices, so one never moves the other. All fields under `lock`; the list itself
// and what SDL says when a pad opens are changed by the pad thread alone, which therefore reads them without it.
enum { MAX_PADS = 8 };
typedef struct {
    SDL_Gamepad *g;                  // for the pad thread only
    SDL_JoystickID id;
    char name[64], guid[33];
    char serial[32];                 // "" when SDL has none; never logged: it is the pad's Bluetooth address
    uint16_t vendor, product;
    int place;                       // the player it fed at the last assign, -1 none
    int rumble;                      // has rumble motors
    int layout;                      // PAD_LAYOUT_* in effect, -1 to pick again; live (cfg_version)
    unsigned layout_seen;
    int32_t labels[4];               // labels of its south, east, west, north buttons (PAD_LABEL_*)
    int sensors;                     // its gyro and accelerometer: 0 off, 1 on, -1 it has none or refused (logged)
    int type, switch2;               // SDL_GamepadType; a Switch 2 controller (by USB ids)
    int trigger_rumble, motion, light, back_buttons;   // what SDL says it has
    PadHaptics *haptics;             // a DualSense's coils, while they play instead of its plain rumble (pad_haptics.h)
    uint64_t haptics_next;           // when to try them (again)
    const char *haptics_why;         // why not, as last logged
    int wired, battery;              // as InputPadInfo's, looked at once a second
    uint8_t down[PAD_COUNT];         // the state at pads_at: its inputs held, by position,
    int32_t axis[4];                 // and its sticks as SDL gives them (left x, y, right x, y)
    int asked, ask_triggers;         // rumble for the pad thread to send: the newest value asked for,
    uint16_t ask_low, ask_high;
    uint64_t ask_until;              // and when it is over
    uint64_t opened_ns;              // when it connected (plat_now_ns)
    uint64_t used_ns;                // when a button or a stick of it was last held, 0 never
} Pad;
static Pad pads[MAX_PADS];
static int npads;
static uint64_t pads_at;             // when the pad thread last read them
// A state older than this counts as let go: SDL is stuck in a driver, and the game runs on with the last button held.
#define PADS_STALE_NS 1000000000ull
static unsigned pads_version;        // bumped whenever a gamepad opens or closes
static uint64_t kb_used_ns;          // when a key or the mouse was last used (under lock, or the window thread's note)
static volatile int32_t kb_active;   // the keyboard or the mouse was used after every gamepad (any thread)

static volatile int32_t background_pads;   // SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS, as the pad thread found it

// The host window is not an SDL window. Gate virtual and physical pads explicitly,
// including a held button when returning from the launcher's overlay. Under lock.
static int pad_focus_gate(int slot, uint64_t *buttons, int32_t left[2], int32_t right[2]) {
    static unsigned seen[INPUT_PLAYERS + 2];
    static uint64_t blocked[INPUT_PLAYERS + 2];
    unsigned epoch = gfx_window_focus_messages();
    if (__atomic_load_n(&background_pads, __ATOMIC_RELAXED)) {
        seen[slot] = epoch; blocked[slot] = 0; return 0;
    }
    int focused = ikb_foreground(), reset = !focused || seen[slot] != epoch;
    if (reset) blocked[slot] |= *buttons;
    seen[slot] = epoch;
    blocked[slot] &= *buttons;
    *buttons &= ~blocked[slot];
    if (!focused) {
        *buttons = 0;
        left[0] = left[1] = right[0] = right[1] = 0;
    }
    return reset;
}

static volatile int32_t pad_labels[4];           // player 1's gamepad's face labels, for the menu (any thread)
static volatile int32_t pad_type_shown;
static volatile int32_t pad_layout_shown = -1;   // player 1's gamepad's layout for the menu (any thread), -1 without one
static volatile int32_t pad_family_shown = -1;   // its PAD_FAMILY_* (input_confirm_bottom; any thread), -1 without one
static volatile int32_t motion_wanted;           // the game started a six-axis sensor (input_motion_start)
static volatile int32_t game_players = 1;        // the players the game has (input_game_players)

// SDL buttons of the gamepad inputs (input_map.h PAD_*), by position; PAD_ZL and PAD_ZR are the triggers (axes).
static const SDL_GamepadButton pad_sdl[PAD_COUNT] = {
    [PAD_SOUTH] = SDL_GAMEPAD_BUTTON_SOUTH, [PAD_EAST] = SDL_GAMEPAD_BUTTON_EAST, [PAD_WEST] = SDL_GAMEPAD_BUTTON_WEST,
    [PAD_NORTH] = SDL_GAMEPAD_BUTTON_NORTH, [PAD_LSTICK] = SDL_GAMEPAD_BUTTON_LEFT_STICK,
    [PAD_RSTICK] = SDL_GAMEPAD_BUTTON_RIGHT_STICK, [PAD_L] = SDL_GAMEPAD_BUTTON_LEFT_SHOULDER,
    [PAD_R] = SDL_GAMEPAD_BUTTON_RIGHT_SHOULDER, [PAD_START] = SDL_GAMEPAD_BUTTON_START, [PAD_BACK] = SDL_GAMEPAD_BUTTON_BACK,
    [PAD_DPAD_LEFT] = SDL_GAMEPAD_BUTTON_DPAD_LEFT, [PAD_DPAD_UP] = SDL_GAMEPAD_BUTTON_DPAD_UP,
    [PAD_DPAD_RIGHT] = SDL_GAMEPAD_BUTTON_DPAD_RIGHT, [PAD_DPAD_DOWN] = SDL_GAMEPAD_BUTTON_DPAD_DOWN,
    [PAD_LPADDLE1] = SDL_GAMEPAD_BUTTON_LEFT_PADDLE1, [PAD_RPADDLE1] = SDL_GAMEPAD_BUTTON_RIGHT_PADDLE1,
    [PAD_LPADDLE2] = SDL_GAMEPAD_BUTTON_LEFT_PADDLE2, [PAD_RPADDLE2] = SDL_GAMEPAD_BUTTON_RIGHT_PADDLE2,
};

// TOTK_INPUT_SCRIPT=<file>: lines "<frame> <button> [hold]" or "<frame> LSTICK|RSTICK <x> <y> [hold]", ORed into the real input.
// <frame> and its hold are 60 Hz ticks of game time since the first present (frame_step_ticks: presents at 60 fps), so
// the title menus get the presses at the same game time at any frame limit. A line "@<ms> ..." is timed instead: <ms>
// and its hold are milliseconds of the world clock (frame_step_world_us, game time since the loaded save's first
// frame), so it lands at the same game time at any frame rate and load length. A timed event shorter than a frame is
// applied once. In a script with timed lines (a recording) the untimed ones belong before the world clock: they stop
// when it starts, as the load ends at another tick in each run.
// at, hold: ticks, or microseconds of the world clock when timed.
typedef struct { uint64_t at, hold; int bit, stick, timed; int32_t x, y; int logged; char text[48]; } ScriptEv;
static const struct { const char *name; int bit; } script_buttons[] = {
    {"A", B_A}, {"B", B_B}, {"X", B_X}, {"Y", B_Y}, {"LCLICK", B_STICK_L}, {"RCLICK", B_STICK_R}, {"L", B_L}, {"R", B_R},
    {"ZL", B_ZL}, {"ZR", B_ZR}, {"PLUS", B_PLUS}, {"MINUS", B_MINUS}, {"LEFT", B_LEFT}, {"UP", B_UP}, {"RIGHT", B_RIGHT}, {"DOWN", B_DOWN},
};
static ScriptEv *script_ev;
static int script_n, script_state;   // 0 not loaded, 1 loaded
static int script_mixed;             // the script has timed lines: its untimed ones end where the world clock starts

static void script_load(void) {
    script_state = 1;
    const char *path = cfg_get("TOTK_INPUT_SCRIPT");
    if (!path || !*path) return;
    FILE *f = fopen(path, "r");
    if (!f) { rt_log("input: cannot open TOTK_INPUT_SCRIPT %s", path); return; }
    char line[256];
    int cap = 0, ln = 0;
    while (fgets(line, sizeof line, f)) {
        ln++;
        char *h = strchr(line, '#');
        if (h) *h = 0;
        char name[32];
        double at;
        int off = 0, timed = line[0] == '@';
        if (sscanf(line + timed, "%lf %31s%n", &at, name, &off) < 2 || at < 0) continue;
        off += timed;
        double unit = timed ? 1000.0 : 1.0;   // ms to us, or presents
        ScriptEv e = {.at = (uint64_t)(at * unit + 0.5), .hold = timed ? 66667 : 4, .bit = -1, .timed = timed};
        long a, b;
        double c;
        if (!strcmp(name, "LSTICK") || !strcmp(name, "RSTICK")) {
            int n = sscanf(line + off, "%ld %ld %lf", &a, &b, &c);
            if (n < 2) { rt_log("input: script line %d: %s needs x y [hold]", ln, name); continue; }
            e.stick = name[0] == 'L' ? 1 : 2; e.x = (int32_t)a; e.y = (int32_t)b;
            if (n >= 3 && c > 0) e.hold = (uint64_t)(c * unit + 0.5);
            snprintf(e.text, sizeof e.text, "%s %d %d", name, e.x, e.y);
        } else {
            for (size_t i = 0; i < sizeof script_buttons / sizeof *script_buttons; i++)
                if (!strcmp(name, script_buttons[i].name)) e.bit = script_buttons[i].bit;
            if (e.bit < 0) { rt_log("input: script line %d: unknown button %s", ln, name); continue; }
            if (sscanf(line + off, "%lf", &c) == 1 && c > 0) e.hold = (uint64_t)(c * unit + 0.5);
            snprintf(e.text, sizeof e.text, "%s", name);
        }
        if (script_n == cap) {
            cap = cap ? cap * 2 : 32;
            script_ev = realloc(script_ev, (size_t)cap * sizeof *script_ev);
            if (!script_ev) { script_n = 0; fclose(f); return; }
        }
        script_ev[script_n++] = e;
        script_mixed |= timed;
    }
    fclose(f);
    rt_log("input: script %s, %d events", path, script_n);
}

static void script_apply(uint64_t *b, int32_t sl[2], int32_t sr[2]) {
    if (!script_state) script_load();
    if (!script_n) return;
    uint64_t fr = __atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED), tick = frame_step_ticks();
    int64_t w = frame_step_world_us();
    for (int i = 0; i < script_n; i++) {
        ScriptEv *e = &script_ev[i];
        if (e->timed ? w < 0 : script_mixed && w >= 0) continue;
        uint64_t now = e->timed ? (uint64_t)w : tick;
        if (now < e->at || (now >= e->at + e->hold && (e->logged || !e->timed))) continue;
        if (!e->logged) {
            e->logged = 1;
            if (e->timed) rt_log("input: script frame %llu at %.1f ms: %s", (unsigned long long)fr, w / 1000.0, e->text);
            else rt_log("input: script frame %llu tick %llu: %s", (unsigned long long)fr, (unsigned long long)tick, e->text);
        }
        if (e->stick) { int32_t *s = e->stick == 1 ? sl : sr; s[0] = e->x; s[1] = e->y; }
        else *b |= 1ull << e->bit;
    }
}

// TOTK_INPUT_RECORD=<file>: writes the merged input as TOTK_INPUT_SCRIPT lines, one per button press and per stick
// segment, so a played session replays as a script. A stick segment ends when an axis moves by more than REC_STICK_STEP.
// An event that begins on the world clock is written timed ("@<ms>", hold in ms), one before it in ticks
// (frame_step_ticks). When the world clock starts, held buttons and sticks are cut there and go on as timed events.
enum { REC_STICK_STEP = 2048 };
static FILE *rec;
static int rec_state;                // 0 not opened, 1 recording, -1 off
static uint64_t rec_down[16];        // tick + 1 at which each button went down, 0 while up
static int64_t rec_down_w[16];       // the world clock then, -1 before it started
static uint64_t rec_stick_from[2];   // tick + 1 at which the current non-zero stick segment began
static int64_t rec_stick_w[2];
static int32_t rec_stick[2][2];
static int64_t rec_last_w = -1;      // the world clock at the previous apply

// "<tick> <what> <hold>" or "@<ms> <what> <hold ms>": from tick from and world clock from_w to now.
static void rec_line(uint64_t from, int64_t from_w, uint64_t fr, int64_t w, const char *what) {
    if (from_w >= 0 && w >= from_w)
        fprintf(rec, "@%.1f %s %.1f\n", from_w / 1000.0, what, (w > from_w ? w - from_w : 1000) / 1000.0);
    else
        fprintf(rec, "%llu %s %llu\n", (unsigned long long)from, what, (unsigned long long)(fr > from ? fr - from : 1));
}

static void rec_close_stick(int s, uint64_t fr, int64_t w) {
    if (!rec_stick_from[s]) return;
    char what[48];
    snprintf(what, sizeof what, "%s %d %d", s ? "RSTICK" : "LSTICK", rec_stick[s][0], rec_stick[s][1]);
    rec_line(rec_stick_from[s] - 1, rec_stick_w[s], fr, w, what);
    rec_stick_from[s] = 0;
}

static void rec_flush_all(void) {
    if (rec_state != 1) return;
    uint64_t fr = frame_step_ticks() + 1;
    int64_t w = frame_step_world_us();
    for (int i = 0; i < 16; i++)
        if (rec_down[i]) { rec_line(rec_down[i] - 1, rec_down_w[i], fr, w, script_buttons[i].name); rec_down[i] = 0; }
    rec_close_stick(0, fr, w);
    rec_close_stick(1, fr, w);
    fflush(rec);
}

static void rec_apply(uint64_t b, const int32_t sl[2], const int32_t sr[2]) {
    if (!rec_state) {
        const char *path = cfg_get("TOTK_INPUT_RECORD");   // no default: not recording when unset
        rec = path && *path ? fopen(path, "w") : NULL;
        rec_state = rec ? 1 : -1;
        if (path && *path && !rec) rt_log("input: cannot open TOTK_INPUT_RECORD %s", path);
        if (rec) { fprintf(rec, "# Recorded input (TOTK_INPUT_RECORD); frame = 60 Hz ticks of game time, @ms = world clock.\n"); atexit(rec_flush_all);
                   rt_log("input: recording to %s", path); }
    }
    if (rec_state != 1) return;
    uint64_t fr = frame_step_ticks();
    int64_t w = frame_step_world_us();
    int wrote = 0;
    if (w >= 0 && rec_last_w < 0) {   // the world clock starts: what is held goes on as timed events from @0
        for (int i = 0; i < 16; i++)
            if (rec_down[i]) {
                rec_line(rec_down[i] - 1, -1, fr, -1, script_buttons[i].name);
                rec_down[i] = fr + 1, rec_down_w[i] = w;
                wrote = 1;
            }
        for (int s = 0; s < 2; s++)
            if (rec_stick_from[s]) {
                rec_close_stick(s, fr, -1);
                rec_stick_from[s] = fr + 1, rec_stick_w[s] = w;
                wrote = 1;
            }
    }
    rec_last_w = w;
    for (int i = 0; i < 16; i++) {
        int bit = script_buttons[i].bit, down = (b >> bit & 1) != 0;
        if (down && !rec_down[i]) rec_down[i] = fr + 1, rec_down_w[i] = w;
        else if (!down && rec_down[i]) {
            rec_line(rec_down[i] - 1, rec_down_w[i], fr, w, script_buttons[i].name);
            rec_down[i] = 0;
            wrote = 1;
        }
    }
    const int32_t *st[2] = {sl, sr};
    for (int s = 0; s < 2; s++) {
        int moved = abs(st[s][0] - rec_stick[s][0]) > REC_STICK_STEP || abs(st[s][1] - rec_stick[s][1]) > REC_STICK_STEP ||
                    ((st[s][0] || st[s][1]) != (rec_stick[s][0] || rec_stick[s][1]));
        if (!moved) continue;
        if (rec_stick_from[s]) { rec_close_stick(s, fr, w); wrote = 1; }
        rec_stick[s][0] = st[s][0]; rec_stick[s][1] = st[s][1];
        if (st[s][0] || st[s][1]) rec_stick_from[s] = fr + 1, rec_stick_w[s] = w;
    }
    if (wrote) fflush(rec);
}

static float mouse_sens = -1;              // TOTK_MOUSE_SENS, 0 = mouse camera off; live (cfg_version)
static unsigned mouse_sens_seen;

static float mouse_sens_get(void) {
    unsigned ver = cfg_version();
    if (mouse_sens >= 0 && ver == mouse_sens_seen) return mouse_sens;
    mouse_sens_seen = ver;
    double v = cfg_double("TOTK_MOUSE_SENS");
    mouse_sens = (float)(v < 0 ? 0 : v > 10 ? 10 : v);
    return mouse_sens;
}


// The mouse camera as a right-stick sample, held for the whole presented frame. Under `lock`.
static void mouse_camera(int32_t out[2]) {
    static uint64_t frame = ~0ull, t0;
    static int32_t held[2];
    uint64_t now = plat_now_ns();
    int32_t dx, dy;
    if (!ikb_captured()) {
        ikb_mouse_take(&dx, &dy);
        held[0] = held[1] = 0;
        frame = ~0ull;
    } else {
        uint64_t fr = __atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED);
        double age = frame == ~0ull ? 0 : (double)(now - t0) / 1e9;
        if (fr != frame) {
            double dt = age < 0.004 ? 0.004 : age > 0.1 ? 0.1 : age;
            ikb_mouse_take(&dx, &dy);
            input_mouse_stick(dx, dy, dt, mouse_sens_get(), held);
            frame = fr;
            t0 = now;
        } else if (age > 0.1) {
            held[0] = held[1] = 0;   // frames stopped: do not hold a deflection
        }
    }
    out[0] = held[0];
    out[1] = held[1];
}

static float stick_dead = -1;              // TOTK_STICK_DEADZONE as a fraction of full deflection; live (cfg_version)
static unsigned stick_dead_seen;

static float stick_dead_get(void) {
    unsigned ver = cfg_version();
    if (stick_dead >= 0 && ver == stick_dead_seen) return stick_dead;
    stick_dead_seen = ver;
    double v = cfg_double("TOTK_STICK_DEADZONE");
    stick_dead = (float)(v < 0 ? 0 : v > 50 ? 50 : v) / 100.f;
    return stick_dead;
}

static int32_t label_of(SDL_GamepadButtonLabel lb) {
    return lb == SDL_GAMEPAD_BUTTON_LABEL_A          ? PAD_LABEL_A
           : lb == SDL_GAMEPAD_BUTTON_LABEL_B        ? PAD_LABEL_B
           : lb == SDL_GAMEPAD_BUTTON_LABEL_X        ? PAD_LABEL_X
           : lb == SDL_GAMEPAD_BUTTON_LABEL_Y        ? PAD_LABEL_Y
           : lb == SDL_GAMEPAD_BUTTON_LABEL_CROSS    ? PAD_LABEL_CROSS
           : lb == SDL_GAMEPAD_BUTTON_LABEL_CIRCLE   ? PAD_LABEL_CIRCLE
           : lb == SDL_GAMEPAD_BUTTON_LABEL_SQUARE   ? PAD_LABEL_SQUARE
           : lb == SDL_GAMEPAD_BUTTON_LABEL_TRIANGLE ? PAD_LABEL_TRIANGLE
                                                     : PAD_LABEL_NONE;
}

// Under lock: a gamepad's layout, picked again when a setting or the gamepad changed; logs each change.
static int pad_layout_get(Pad *p) {
    unsigned ver = cfg_version();
    if (p->layout >= 0 && ver == p->layout_seen) return p->layout;
    p->layout_seen = ver;
    int was = p->layout;
    const char *set = cfg_value("TOTK_PAD_LAYOUT");
    p->layout = input_pad_layout_pick(set);
    if (p->layout != was)
        rt_log("input: \"%s\" layout %s (pad_layout = %s)", p->name,
               p->layout == PAD_LAYOUT_XBOX ? "xbox: A is the bottom button" : "nintendo: every button where a Switch controller has it",
               set);
    return p->layout;
}

// ---- Players (TOTK_PLAYER<n>_DEVICE, live): which devices feed which Switch controller
// "auto": the first gamepad no other player has; player 1 also gets the keyboard and mouse unless a player chose them.
// "keyboard": the keyboard and mouse. "pad:<SDL GUID>:<k>": the k-th connected gamepad of that model (input_device_choices
// names them). "none" (player 2): not connected. A device belongs to one player only.
static int pad_owner[MAX_PADS];      // the player each open gamepad feeds, -1 none
static int kb_owner;                 // the player the keyboard and mouse feed, -1 none
static unsigned assign_cfg_seen = ~0u, assign_pads_seen = ~0u;

static void pad_value(int i, char *out, size_t n) {
    int k = 0;
    for (int j = 0; j < i; j++) k += !strcmp(pads[j].guid, pads[i].guid);
    snprintf(out, n, "pad:%s:%d", pads[i].guid, k);
}

static const char *player_device(int p) {
    char key[32];
    snprintf(key, sizeof key, "TOTK_PLAYER%d_DEVICE", p + 1);
    const char *v = cfg_value(key);
    return v && *v ? v : "auto";
}

static unsigned shown_seen = ~0u;    // shown_update below: the settings and gamepads it last looked at
static int shown_pad = -2;           // ... and the gamepad it chose (-1 none)

// The gamepad each player lost and has not got back (under lock): its place waits for it.
static struct { int waits; uint64_t at; Pad pad; } lost[INPUT_PLAYERS];

// How much a says it is the gamepad player p lost: 3 the same serial number, 2 the same model on the same kind of
// connection (SDL's GUID), 1 the same model, 0 another one. SDL gives a pad that comes back a new id. Two serial
// numbers decide alone. Without them it is one that connected after the loss: a second pad of the model, there all
// along, is not.
static int pad_like(const Pad *a, int p) {
    const Pad *b = &lost[p].pad;
    int model = a->vendor && a->vendor == b->vendor && a->product == b->product, same = !strcmp(a->guid, b->guid);
    if (*a->serial && *b->serial) return (model || same) && !strcmp(a->serial, b->serial) ? 3 : 0;
    return a->opened_ns < lost[p].at ? 0 : same ? 2 : model;
}

// 1 when a saved device value (pad:<GUID>:<k>) names the model of pads[i], whatever the connection: a GUID starts with
// the bus (USB 03, Bluetooth 05) and a checksum of the names, then come the vendor and, four digits on, the product.
static int value_model(const char *value, int i) {
    const char *a = value + 4, *b = pads[i].guid;
    return strlen(value) > 4 + 32 && a[32] == ':' && strncmp(a + 8, "0000", 4) && !strncmp(a + 8, b + 8, 4) &&
           !strncmp(a + 16, b + 16, 4) && !strncmp(a + 12, "0000", 4) &&
           !strncmp(a + 20, "0000", 4);   // else a name's letters
}

static int has_pad(int p) {
    for (int i = 0; i < npads; i++)
        if (pad_owner[i] == p) return 1;
    return 0;
}

// Under lock: pad_owner and kb_owner for the current settings and gamepads; logs each change.
// A gamepad keeps its player while it stays connected, so with two players (input_game_players) one that drops never
// moves the other player's. When the game has one player and that one is without, another gamepad takes over at once. A
// gamepad that comes back gets its player again, unless the one that took over has been used since. A device chosen in
// the menu starts all of it anew.
static void assign(void) {
    static char dev_was[INPUT_PLAYERS][64];
    static int two_was;
    unsigned v = cfg_version();
    int two = __atomic_load_n(&game_players, __ATOMIC_RELAXED) > 1;
    if (v == assign_cfg_seen && pads_version == assign_pads_seen && two == two_was) return;
    const char *dev[INPUT_PLAYERS];
    int chosen_anew = 0;
    for (int p = 0; p < INPUT_PLAYERS; p++) {
        dev[p] = player_device(p);
        chosen_anew |= strcmp(dev_was[p], dev[p]) != 0;
        snprintf(dev_was[p], sizeof dev_was[p], "%s", dev[p]);
    }
    for (int p = 0; p < INPUT_PLAYERS && chosen_anew; p++) lost[p].waits = 0;
    assign_cfg_seen = v, assign_pads_seen = pads_version, two_was = two;
    for (int i = 0; i < MAX_PADS; i++) pad_owner[i] = !chosen_anew && i < npads ? pads[i].place : -1;
    kb_owner = -1;
    for (int like = 3; like; like--)
        for (int p = 0; p < INPUT_PLAYERS; p++) {
            int back = -1, instead = -1;
            for (int i = 0; i < npads && lost[p].waits; i++) {
                if (pads[i].place == p) instead = i;
                else if (back < 0 && pads[i].place < 0 && pad_owner[i] < 0 && pad_like(&pads[i], p) == like) back = i;
            }
            if (back < 0) continue;
            lost[p].waits = 0;
            if (instead >= 0 && pads[instead].used_ns > lost[p].at) continue;
            if (instead >= 0) pad_owner[instead] = -1;
            pad_owner[back] = p;
        }
    int one_without = !two && !has_pad(0) && strcmp(dev[0], "keyboard") && strcmp(dev[0], "none");
    for (int i = 0; i < npads && one_without; i++) pad_owner[i] = -1;
    for (int p = 0; p < INPUT_PLAYERS; p++) {
        if (!strcmp(dev[p], "keyboard") && kb_owner < 0) kb_owner = p;
        if (strncmp(dev[p], "pad:", 4)) continue;
        int found = has_pad(p);
        for (int i = 0; i < npads && !found; i++) {
            char val[64];
            pad_value(i, val, sizeof val);
            if (pad_owner[i] < 0 && !strcmp(val, dev[p])) pad_owner[i] = p, found = 1;
        }
        // Launchers up to 0.1.2 counted the gamepads of one model from 1, the runtime from 0: a value that names one
        // past the last connected gamepad of its model is the last one.
        const char *colon = strrchr(dev[p], ':');
        size_t stem = colon ? (size_t)(colon - dev[p]) + 1 : 0;
        for (int i = npads - 1; i >= 0 && !found && stem; i--) {
            char val[64], next[64];
            pad_value(i, val, sizeof val);
            if (pad_owner[i] >= 0 || strncmp(val, dev[p], stem)) continue;
            snprintf(next, sizeof next, "%.*s%d", (int)stem, val, atoi(val + stem) + 1);
            int later = 0;
            for (int j = i + 1; j < npads; j++) later |= !strcmp(pads[j].guid, pads[i].guid);
            if (!later && !strcmp(next, dev[p])) pad_owner[i] = p, found = 1;
        }
        // Chosen on its cable and connected over Bluetooth now, or the other way: the first free one of its model.
        for (int i = 0; i < npads && !found; i++)
            if (pad_owner[i] < 0 && value_model(dev[p], i)) pad_owner[i] = p, found = 1;
    }
    for (int p = 0; p < INPUT_PLAYERS; p++) {
        if (strcmp(dev[p], "auto") || has_pad(p)) continue;
        for (int i = 0; i < npads; i++)
            if (pad_owner[i] < 0) { pad_owner[i] = p; break; }
    }
    for (int i = 0; i < npads; i++) pads[i].place = pad_owner[i];
    if (kb_owner < 0 && strcmp(dev[0], "none")) kb_owner = 0;
    char summary[256];
    size_t len = 0;
    for (int p = 0; p < INPUT_PLAYERS; p++) {
        len += (size_t)snprintf(summary + len, sizeof summary - len, "%splayer %d:", p ? "; " : "", p + 1);
        int any = 0;
        if (kb_owner == p) len += (size_t)snprintf(summary + len, sizeof summary - len, " keyboard and mouse"), any = 1;
        for (int i = 0; i < npads && len < sizeof summary; i++)
            if (pad_owner[i] == p)
                len += (size_t)snprintf(summary + len, sizeof summary - len, "%s \"%s\"", any ? " +" : "", pads[i].name), any = 1;
        if (!any && len < sizeof summary) len += (size_t)snprintf(summary + len, sizeof summary - len, " nothing");
        if (len >= sizeof summary) len = sizeof summary - 1;
    }
    static char last[256];
    if (strcmp(summary, last)) {
        snprintf(last, sizeof last, "%s", summary);
        rt_log("input: %s", summary);
    }
    shown_seen = ~0u;   // the gamepad the menu shows is picked again (shown_update)
}

void input_game_players(int n) { plat_xchg32(&game_players, n); }

static int pad_family(const Pad *p);

// Under lock: the gamepad whose labels and layout the menu shows: the one used last, else player 1's first; and
// whether the keyboard or the mouse was used after every gamepad.
static void shown_update(void) {
    int last = -1;
    for (int i = 0; i < npads; i++)
        if (pads[i].used_ns && (last < 0 || pads[i].used_ns > pads[last].used_ns)) last = i;
    uint64_t kb_at = __atomic_load_n(&kb_used_ns, __ATOMIC_RELAXED);
    plat_xchg32(&kb_active, kb_at && (last < 0 || kb_at > pads[last].used_ns));
    for (int i = 0; i < npads && last < 0; i++)
        if (pad_owner[i] == 0) last = i;
    unsigned ver = cfg_version() + pads_version * 65537u;
    if (last == shown_pad && ver == shown_seen) return;
    shown_pad = last, shown_seen = ver;
    plat_xchg32(&pad_layout_shown, last < 0 ? -1 : pad_layout_get(&pads[last]));
    plat_xchg32(&pad_type_shown, last < 0 ? 0 : pads[last].type);
    plat_xchg32(&pad_family_shown, last < 0 ? -1 : pad_family(&pads[last]));
    for (int k = 0; k < 4; k++) plat_xchg32(&pad_labels[k], last < 0 ? PAD_LABEL_NONE : pads[last].labels[k]);
}

int input_confirm_bottom(void) {
    const char *v = cfg_value("TOTK_CONFIRM_BUTTON");
    if (!v || !strcmp(v, "right") || plat_cas32(&kb_active, 0, 0)) return 0;
    int family = (int)plat_cas32(&pad_family_shown, 0, 0);
    return family >= 0 && (!strcmp(v, "bottom") || family != PAD_FAMILY_NINTENDO);
}

// The TOTK_BIND_* values last applied, one per line; the tables are built again when one changes (the menu's remapping rows write
// them while the game runs). Under lock.
static unsigned binds_seen = ~0u;
static char binds_applied[8192];

static void binds_refresh(void) {
    unsigned v = cfg_version();
    if (v == binds_seen) return;
    binds_seen = v;
    char now[sizeof binds_applied];
    size_t len = 0;
    for (int p = 0; p < INPUT_PLAYERS; p++)
        for (int a = 0; a < ACTION_COUNT; a++) {
            char var[40];
            input_bind_var(p, a, var, sizeof var);
            const char *s = cfg_get(var);
            len += (size_t)snprintf(now + len, len < sizeof now ? sizeof now - len : 0, "%s\n", s ? s : "");
        }
    if (!strcmp(now, binds_applied)) return;
    memcpy(binds_applied, now, sizeof now);
    input_map_configure();
}

// TOTK_TEST_PAD=<lx>,<ly>,<rx>,<ry> (test runs): an SDL virtual gamepad whose sticks rest at these raw SDL axis values
// (-32768..32767, down is +y), attached before the first scan so it is the gamepad the game reads: drift and full
// deflection go through the same mapping and dead zone as a real pad. The pad thread's.
static void test_pad_attach(void) {
    static SDL_Joystick *joy;   // kept open: a virtual joystick's axes are set through an open handle
    const char *e = cfg_get("TOTK_TEST_PAD");
    int v[4];
    if (!e || !*e) return;
    if (sscanf(e, "%d,%d,%d,%d", &v[0], &v[1], &v[2], &v[3]) != 4) {
        rt_log("input: TOTK_TEST_PAD=%s is not <lx>,<ly>,<rx>,<ry>; no test gamepad", e);
        return;
    }
    SDL_VirtualJoystickDesc d;
    SDL_INIT_INTERFACE(&d);
    d.type = SDL_JOYSTICK_TYPE_GAMEPAD;
    d.naxes = SDL_GAMEPAD_AXIS_COUNT;
    d.nbuttons = SDL_GAMEPAD_BUTTON_COUNT;
    d.name = "TotK test gamepad";
    SDL_JoystickID id = SDL_AttachVirtualJoystick(&d);
    joy = id ? SDL_OpenJoystick(id) : NULL;
    if (!joy) {
        rt_log("input: test gamepad not attached (%s)", SDL_GetError());
        return;
    }
    static const SDL_GamepadAxis axes[4] = {SDL_GAMEPAD_AXIS_LEFTX, SDL_GAMEPAD_AXIS_LEFTY, SDL_GAMEPAD_AXIS_RIGHTX,
                                            SDL_GAMEPAD_AXIS_RIGHTY};
    for (int i = 0; i < 4; i++)
        SDL_SetJoystickVirtualAxis(joy, axes[i], (Sint16)(v[i] < -32768 ? -32768 : v[i] > 32767 ? 32767 : v[i]));
    rt_log("input: test gamepad attached, sticks at %d,%d %d,%d", v[0], v[1], v[2], v[3]);
}

// SDL's own HIDAPI drivers for every pad the game can be played with, so they work natively (rumble, gyro, Joy-Con
// pairs) without Steam Input or virtual drivers: DualShock 4, DualSense, Switch Pro, Joy-Con (paired into one pad),
// Switch 2 Pro Controller and Joy-Con 2, NSO GameCube. libusb is asked for where SDL has it (wired Switch 2 pads on
// Windows). Default priority: an SDL_* environment variable the player set still wins. Names as strings, so an older
// SDL without a hint simply ignores it. SDL_AUTO_UPDATE_JOYSTICKS off: with SDL's window (Linux) its event loop would
// read the gamepads too, and wait for their drivers.
static void hidapi_hints(void) {
    static const char *const on[] = {
        "SDL_JOYSTICK_HIDAPI", "SDL_JOYSTICK_HIDAPI_PS4", "SDL_JOYSTICK_HIDAPI_PS5", "SDL_JOYSTICK_HIDAPI_SWITCH",
        "SDL_JOYSTICK_HIDAPI_SWITCH2", "SDL_JOYSTICK_HIDAPI_JOY_CONS", "SDL_JOYSTICK_HIDAPI_COMBINE_JOY_CONS",
        "SDL_JOYSTICK_HIDAPI_GAMECUBE", "SDL_HIDAPI_LIBUSB",
    };
    for (size_t i = 0; i < sizeof on / sizeof *on; i++) SDL_SetHintWithPriority(on[i], "1", SDL_HINT_DEFAULT);
    SDL_SetHintWithPriority("SDL_AUTO_UPDATE_JOYSTICKS", "0", SDL_HINT_DEFAULT);
}

// ---- the pad thread
//
// What it waits for right now, for the log: a driver that hangs says nothing, and neither does SDL.
enum { STEP_SLOW_MS = 100, STEP_HUNG_MS = 5000, STEPS_LOGGED = 24 };
static PlatMutex step_lock = PLAT_MUTEX_INIT;
static struct {
    const char *what;
    char pad[64];
    uint64_t since;                  // 0: nothing
    int told, own_lines;             // what the log has of it; the caller writes the lines before and after it
} step;                              // under step_lock
static volatile int32_t pad_thread, pad_quit;    // its thread id, 0 once it has ended; exit() asks it to
static PlatEvent pad_gone;                       // it has given back what it held

static void step_start(const char *what, const char *pad, int own_lines) {
    plat_mutex_lock(&step_lock);
    step.what = what, step.told = 0, step.own_lines = own_lines;
    snprintf(step.pad, sizeof step.pad, "%s", pad ? pad : "");
    step.since = plat_now_ns();
    plat_mutex_unlock(&step_lock);
}
static void step_begin(const char *what, const char *pad) { step_start(what, pad, 0); }

// "opening "DualSense"" and the like, under step_lock. Every device change brings a few waits of about 100 ms on
// Windows: after STEPS_LOGGED of them only the longer ones are worth a line (returns whether this one is).
static int steps_logged;
static int step_name(char *out, size_t n, uint64_t ms) {
    snprintf(out, n, *step.pad ? "%s \"%s\"" : "%s", step.what, step.pad);
    return ms >= 1000 || steps_logged < STEPS_LOGGED;
}

static void step_end(void) {
    char name[160];
    plat_mutex_lock(&step_lock);
    uint64_t ms = (plat_now_ns() - step.since) / 1000000u;
    int say = (ms >= STEP_SLOW_MS || step.told) && !step.own_lines && step_name(name, sizeof name, ms);
    int last = say && ++steps_logged == STEPS_LOGGED;
    step.since = 0;
    plat_mutex_unlock(&step_lock);
    if (say) rt_log("input: %s took %.2f s%s", name, (double)ms / 1000,
                    last ? " (later ones under a second are not logged)" : "");
}

// plat_threads_report: the modules on the pad thread's stack, innermost first, into arg (512 bytes).
static void step_stack(const PlatThreadStack *t, void *arg) {
    if (t->id != (uint32_t)__atomic_load_n(&pad_thread, __ATOMIC_RELAXED)) return;
    char *out = arg, module[96];
    size_t n = 0;
    for (int i = 0; i < t->nframes && n < 400; i++) {
        uintptr_t base = 0;
        if (plat_module_of(t->frames[i], module, sizeof module, &base))
            n += (size_t)snprintf(out + n, 512 - n, "%s%s+%#llx", n ? " < " : "", module,
                                  (unsigned long long)(t->frames[i] - base));
    }
}

// A thread that only looks at the other one: after 100 ms the log says what it waits for, so the line is there when the
// player ends a game that seems stuck, and after five seconds in which modules it waits (Windows).
static void pad_watch(void *arg) {
    (void)arg;
    while (plat_sleep_ms(50), __atomic_load_n(&pad_thread, __ATOMIC_RELAXED)) {
        char name[160], where[512] = "";
        plat_mutex_lock(&step_lock);
        uint64_t ms = step.since ? (plat_now_ns() - step.since) / 1000000u : 0;
        int tell = ms >= STEP_HUNG_MS && step.told < 2 ? 2 : ms >= STEP_SLOW_MS && !step.told ? 1 : 0;
        if (tell && ((tell == 1 && step.own_lines) || !step_name(name, sizeof name, ms))) tell = 0;
        if (tell) step.told = tell;
        plat_mutex_unlock(&step_lock);
        if (tell == 1) rt_log("input: %s takes its time; the game does not wait for it", name);
        if (tell < 2) continue;
        plat_threads_report(step_stack, where);
        rt_log("input: %s still runs after %d s; the game goes on with the keyboard and the mouse%s%s", name,
               STEP_HUNG_MS / 1000, *where ? "; it waits in " : "", where);
    }
}

// For the log: SDL's type of a pad, its connection (the bus SDL's GUID starts with) and its USB ids.
static const char *pad_is(const Pad *p, char *out, size_t n) {
    unsigned bus = 0;
    sscanf(p->guid, "%2x", &bus);
    const char *type = SDL_GetGamepadStringForType((SDL_GamepadType)p->type);
    snprintf(out, n, "%s, %s%s, %04x:%04x", type ? type : "unknown type",
             bus == 3 ? "USB" : bus == 5 ? "Bluetooth" : bus == 0xff ? "virtual" : "unknown connection",
             bus != 5 && !p->wired ? " wireless" : "", p->vendor, p->product);
    return out;
}

static void pad_power(SDL_Gamepad *g, int *wired, int *battery) {
    SDL_JoystickConnectionState c = SDL_GetGamepadConnectionState(g);
    *wired = c == SDL_JOYSTICK_CONNECTION_WIRED ? 1 : c == SDL_JOYSTICK_CONNECTION_WIRELESS ? 0 : -1;
    int percent = -1;
    SDL_PowerState power = SDL_GetGamepadPowerInfo(g, &percent);
    *battery = power == SDL_POWERSTATE_ERROR || power == SDL_POWERSTATE_UNKNOWN || power == SDL_POWERSTATE_NO_BATTERY
                   ? -1 : percent;
}

// Opens a new gamepad (any brand SDL knows: Xbox, PlayStation, Switch, generic); its log line names what it has.
static void pad_open(SDL_JoystickID id) {
    Pad p = {.id = id, .layout = -1, .place = -1};
    const char *name = SDL_GetGamepadNameForID(id);
    snprintf(p.name, sizeof p.name, "%s", name && *name ? name : "Gamepad");
    SDL_ClearError();
    step_begin("opening", p.name);
    SDL_Gamepad *g = p.g = SDL_OpenGamepad(id);
    step_end();
    if (!g) {
        static int told;
        if (told < 8) rt_log("input: gamepad \"%s\" did not open (%s)%s", p.name, SDL_GetError(),
                             ++told == 8 ? " (later ones are not logged)" : "");
        return;
    }
    if ((name = SDL_GetGamepadName(g)) && *name) snprintf(p.name, sizeof p.name, "%s", name);
    SDL_GUIDToString(SDL_GetGamepadGUIDForID(id), p.guid, sizeof p.guid);
    const char *serial = SDL_GetGamepadSerial(g);
    if (serial && serial[strspn(serial, "0-:")])   // zeros alone: none
        snprintf(p.serial, sizeof p.serial, "%s", serial);
    p.vendor = SDL_GetGamepadVendor(g), p.product = SDL_GetGamepadProduct(g);
    p.type = (int)SDL_GetGamepadType(g);
    // Switch 2: Joy-Con 2 right and left, Pro Controller 2, the NSO GameCube controller
    p.switch2 = p.vendor == 0x057e &&
                (p.product == 0x2066 || p.product == 0x2067 || p.product == 0x2069 || p.product == 0x2073);
    for (int k = 0; k < 4; k++) p.labels[k] = label_of(SDL_GetGamepadButtonLabel(g, pad_sdl[PAD_SOUTH + k]));
    SDL_PropertiesID props = SDL_GetGamepadProperties(g);
    p.rumble = SDL_GetBooleanProperty(props, SDL_PROP_GAMEPAD_CAP_RUMBLE_BOOLEAN, false);
    p.trigger_rumble = SDL_GetBooleanProperty(props, SDL_PROP_GAMEPAD_CAP_TRIGGER_RUMBLE_BOOLEAN, false);
    p.light = SDL_GetBooleanProperty(props, SDL_PROP_GAMEPAD_CAP_RGB_LED_BOOLEAN, false) ||
              SDL_GetBooleanProperty(props, SDL_PROP_GAMEPAD_CAP_PLAYER_LED_BOOLEAN, false);
    p.motion = SDL_GamepadHasSensor(g, SDL_SENSOR_GYRO) && SDL_GamepadHasSensor(g, SDL_SENSOR_ACCEL);
    p.back_buttons = SDL_GamepadHasButton(g, SDL_GAMEPAD_BUTTON_LEFT_PADDLE1) ||
                     SDL_GamepadHasButton(g, SDL_GAMEPAD_BUTTON_RIGHT_PADDLE1);
    pad_power(g, &p.wired, &p.battery);
    p.opened_ns = plat_now_ns();
    char is[96];
    rt_log("input: gamepad \"%s\" connected (%s; %s, %s, east button %s)", p.name, pad_is(&p, is, sizeof is),
           p.rumble ? "rumble" : "no rumble", p.motion ? "gyro and accelerometer" : "no motion sensors",
           p.labels[PAD_EAST - PAD_SOUTH] == PAD_LABEL_A ? "labelled A" : "not labelled A");
    plat_mutex_lock(&lock);
    pads[npads++] = p;
    pads_version++;
    plat_mutex_unlock(&lock);
}

// Closes pads[i], which went away; why: SDL's error at that moment, "" when it gave none.
static void pad_close(int i, const char *why) {
    char is[96];
    rt_log("input: gamepad \"%s\" disconnected (%s)%s%s", pads[i].name, pad_is(&pads[i], is, sizeof is),
           *why ? "; SDL says: " : "", why);
    plat_mutex_lock(&lock);
    Pad p = pads[i];
    // A gamepad that only stood in, unused, does not take the lost one's place in here either.
    if (p.place >= 0 && (!lost[p.place].waits || p.used_ns > lost[p.place].at))
        lost[p.place].waits = 1, lost[p.place].at = plat_now_ns(), lost[p.place].pad = p;
    memmove(&pads[i], &pads[i + 1], (size_t)(npads - i - 1) * sizeof *pads);
    npads--;
    pads_version++;
    plat_mutex_unlock(&lock);
    if (p.haptics) pad_haptics_close(p.haptics);
    step_begin("closing", p.name);
    SDL_CloseGamepad(p.g);
    step_end();
}

static void pads_scan(const char *why) {
    for (int i = npads - 1; i >= 0; i--)
        if (!SDL_GamepadConnected(pads[i].g)) pad_close(i, why);
    int n = 0;
    step_begin("the search for gamepads", NULL);
    SDL_JoystickID *ids = SDL_GetGamepads(&n);
    step_end();
    for (int i = 0; ids && i < n && npads < MAX_PADS; i++) {
        int known = 0;
        for (int k = 0; k < npads; k++) known |= pads[k].id == ids[i];
        if (!known) pad_open(ids[i]);
    }
    SDL_free(ids);
    for (int i = 0; i < npads; i++) {
        int wired, battery;
        pad_power(pads[i].g, &wired, &battery);
        plat_mutex_lock(&lock);
        pads[i].wired = wired, pads[i].battery = battery;
        plat_mutex_unlock(&lock);
    }
}

// Once a second: each DualSense gets its haptics while the player wants them, and its plain rumble when they do not work.
// The plain one is turned off first: it holds the coils (pad_haptics.c). Two DualSenses on cables keep it: nothing here
// says which of the two sound cards is whose.
static void pads_haptics(void) {
    const int wanted = cfg_bool("TOTK_DUALSENSE_HAPTICS");
    int cables = 0;
    uint64_t now = plat_now_ns();
    for (int i = 0; i < npads; i++) cables += pad_haptics_fits(pads[i].vendor, pads[i].product) && pads[i].wired == 1;
    for (int i = 0; i < npads; i++) {
        Pad *p = &pads[i];
        if (!pad_haptics_fits(p->vendor, p->product) || SDL_GetGamepadSteamHandle(p->g)) continue;   // Steam's own copy of one
        const int link = p->wired == 1 ? PAD_CABLE : PAD_BLUETOOTH;
        const char *why = NULL;
        PadHaptics *h = p->haptics, *gone = NULL;
        if (h && !wanted) why = "turned off", gone = h;
        else if (h && !pad_haptics_works(h)) why = "the controller stopped taking them", gone = h;
        else if (h && link == PAD_CABLE && cables > 1) why = "two DualSense controllers on cables", gone = h;
        else if (h || !wanted || now < p->haptics_next) continue;
        else if (link == PAD_CABLE && cables > 1) why = "two DualSense controllers on cables", h = NULL;
        else {
            step_begin("opening the haptics of", p->name);
            SDL_RumbleGamepad(p->g, 0, 0, 0);
            h = pad_haptics_open(p->g, link, &why);
            step_end();
        }
        if (gone) h = NULL;
        plat_mutex_lock(&lock);
        p->haptics = h, p->asked = 0;
        p->haptics_next = !wanted ? 0 : now + (gone ? 10000000000ull : 2000000000ull);
        plat_mutex_unlock(&lock);
        if (gone) pad_haptics_close(gone);
        if (h) rt_log("input: \"%s\": haptics on (%s)", p->name, link == PAD_CABLE ? "its sound card" : "Bluetooth");
        else if (why != p->haptics_why) rt_log("input: \"%s\": no haptics (%s), plain rumble", p->name, why);
        p->haptics_why = h ? NULL : why;
    }
}

// What SDL last read becomes the state everybody sees, and the rumble they left goes out.
static void pads_exchange(void) {
    static uint8_t down[MAX_PADS][PAD_COUNT];
    static int32_t axis[MAX_PADS][4];
    for (int i = 0; i < npads; i++) {
        SDL_Gamepad *g = pads[i].g;
        for (int b = PAD_SOUTH; b < PAD_COUNT; b++)
            down[i][b] = b == PAD_ZL   ? SDL_GetGamepadAxis(g, SDL_GAMEPAD_AXIS_LEFT_TRIGGER) > TRIGGER_ON
                         : b == PAD_ZR ? SDL_GetGamepadAxis(g, SDL_GAMEPAD_AXIS_RIGHT_TRIGGER) > TRIGGER_ON
                                       : SDL_GetGamepadButton(g, pad_sdl[b]);   // false without paddles
        static const SDL_GamepadAxis sticks[4] = {SDL_GAMEPAD_AXIS_LEFTX, SDL_GAMEPAD_AXIS_LEFTY,
                                                  SDL_GAMEPAD_AXIS_RIGHTX, SDL_GAMEPAD_AXIS_RIGHTY};
        for (int a = 0; a < 4; a++) axis[i][a] = SDL_GetGamepadAxis(g, sticks[a]);
    }
    static Pad ask[MAX_PADS];
    int asks = 0;
    plat_mutex_lock(&lock);
    for (int i = 0; i < npads; i++) {
        memcpy(pads[i].down, down[i], sizeof down[i]);
        memcpy(pads[i].axis, axis[i], sizeof axis[i]);
        if (pads[i].asked) ask[asks++] = pads[i], pads[i].asked = 0;
    }
    pads_at = plat_now_ns();
    plat_mutex_unlock(&lock);
    for (int i = 0; i < asks; i++) {
        uint64_t now = plat_now_ns();
        int on = ask[i].ask_until > now;   // else a stop, or a rumble that ended while a driver kept this thread
        uint16_t low = on ? ask[i].ask_low : 0, high = on ? ask[i].ask_high : 0;
        uint32_t ms = on ? (uint32_t)((ask[i].ask_until - now) / 1000000u) + 1 : 0;
        step_begin("rumble on", ask[i].name);
        SDL_RumbleGamepad(ask[i].g, low, high, ms);
        if (ask[i].ask_triggers)   // unsupported pads return false: ignored
            SDL_RumbleGamepadTriggers(ask[i].g, high, high, ms);
        step_end();
    }
}

static void pad_sensors(Pad *p, int on) {
    SDL_ClearError();
    step_begin(on ? "turning on the motion sensors of" : "turning off the motion sensors of", p->name);
    bool ok = SDL_SetGamepadSensorEnabled(p->g, SDL_SENSOR_GYRO, on) &&
              SDL_SetGamepadSensorEnabled(p->g, SDL_SENSOR_ACCEL, on);
    step_end();
    p->sensors = !on ? 0 : ok ? 1 : -1;
    if (!on) rt_log("input: \"%s\" motion sensors off", p->name);
    else if (ok) rt_log("input: \"%s\" motion sensors on (gyro %.0f Hz, accelerometer %.0f Hz)", p->name,
                        (double)SDL_GetGamepadSensorDataRate(p->g, SDL_SENSOR_GYRO),
                        (double)SDL_GetGamepadSensorDataRate(p->g, SDL_SENSOR_ACCEL));
    else rt_log("input: \"%s\" motion sensors did not start (%s): its six-axis sensor reads a controller at rest",
                p->name, SDL_GetError());
}

// 250 Hz: the newest gyro and accelerometer sample of each player's first gamepad that has both goes into the fusion.
// The sensors run only for that: while the game has its six-axis sensor started and the player has motion on
// (TOTK_MOTION, live). Otherwise nothing is fed, and the six-axis sensor reads at rest.
#define MOTION_NS 4000000u
static void pads_motion(void) {
    int from[INPUT_PLAYERS], owner[MAX_PADS];
    int on = __atomic_load_n(&motion_wanted, __ATOMIC_RELAXED) && input_motion_enabled();
    plat_mutex_lock(&lock);
    assign();
    memcpy(owner, pad_owner, sizeof owner);
    plat_mutex_unlock(&lock);
    for (int p = 0; p < INPUT_PLAYERS; p++) from[p] = -1;
    for (int i = 0; i < npads; i++) {
        int p = on ? owner[i] : -1;
        if (p >= 0 && !pads[i].motion && !pads[i].sensors) {
            pads[i].sensors = -1;
            rt_log("input: \"%s\" has no gyro and accelerometer: its six-axis sensor reads a controller at rest",
                   pads[i].name);
        }
        int feeds = p >= 0 && from[p] < 0 && pads[i].sensors >= 0;
        if (feeds) from[p] = i;
        if (pads[i].sensors >= 0 && feeds != pads[i].sensors) pad_sensors(&pads[i], feeds);
    }
    for (int p = 0; p < INPUT_PLAYERS; p++) {
        float a[3], g[3];
        double acc[3], gyro[3];
        if (from[p] < 0 || !SDL_GetGamepadSensorData(pads[from[p]].g, SDL_SENSOR_ACCEL, a, 3) ||
            !SDL_GetGamepadSensorData(pads[from[p]].g, SDL_SENSOR_GYRO, g, 3))
            continue;
        input_motion_axes(a, g, acc, gyro);
        motion_feed(input_motion_player(p), acc, gyro, kern_now_ns());
    }
}

// exit() only, plat_exit ends the process at once: the pad thread gives the Bluetooth controller back, unless it hangs.
static void pads_leave(void) {
    plat_xchg32(&pad_quit, 1);
    plat_event_wait_ns(&pad_gone, 2000000000ull);
}

static void pad_main(void *arg) {
    (void)arg;
    plat_xchg32(&pad_thread, (int32_t)plat_thread_id());
    plat_thread_priority(PLAT_PRIO_ABOVE_NORMAL);   // a turn it misses is a button that arrives late
    // A line before SDL starts and one after it, however long it takes: the process itself may end in a driver there.
    rt_log("input: SDL starts the gamepads, on a thread of their own");
    hidapi_hints();
    uint64_t t0 = plat_now_ns();
    step_start("SDL's start", NULL, 1);
    bool ok = SDL_Init(SDL_INIT_GAMEPAD);
    step_end();
    if (!ok) {
        rt_log("input: SDL gamepad init failed (%s), keyboard only", SDL_GetError());
        plat_mutex_lock(&lock);
        state = 2;
        plat_mutex_unlock(&lock);
        plat_xchg32(&pad_thread, 0);
        return;
    }
    rt_log("input: SDL is ready after %.0f ms", (double)(plat_now_ns() - t0) / 1e6);
    // Nobody takes the pads' events: they would fill SDL's queue within a minute, and each one refused then replaces
    // the error that says why a gamepad went.
    SDL_SetJoystickEventsEnabled(false);
    SDL_SetGamepadEventsEnabled(false);
    SDL_SetEventEnabled(SDL_EVENT_JOYSTICK_UPDATE_COMPLETE, false);
    SDL_SetEventEnabled(SDL_EVENT_GAMEPAD_UPDATE_COMPLETE, false);
    plat_xchg32(&background_pads, SDL_GetHintBoolean("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", false));
    step_begin("the Bluetooth helper's start", NULL);
    int helper = aod_nintendo_start(getenv("AOD_NINTENDO_BRIDGE"), 0);
    step_end();
    if (helper) atexit(pads_leave);
    test_pad_attach();
    uint64_t next_scan = 0, next_motion = 0, due = plat_now_ns();
    while (!__atomic_load_n(&pad_quit, __ATOMIC_RELAXED)) {
        step_begin("reading the Bluetooth helper", NULL);
        aod_nintendo_tick();
        step_end();
        SDL_ClearError();
        uint64_t now = plat_now_ns();
        step_begin("reading the gamepads", NULL);
        SDL_UpdateGamepads();
        step_end();
        uint64_t took = plat_now_ns() - now;
        int gone = 0;
        for (int i = 0; i < npads; i++) gone |= !SDL_GamepadConnected(pads[i].g);
        if (gone || now >= next_scan) {
            char why[160];
            snprintf(why, sizeof why, "%s", gone ? SDL_GetError() : "");
            pads_scan(why);
            pads_haptics();
            if (!next_scan && !npads) rt_log("input: no gamepad (keyboard only until one is connected)");
            next_scan = plat_now_ns() + RESCAN_MS * 1000000ull;
        }
        pads_exchange();
        if (now >= next_motion) {
            next_motion = next_motion + 2 * MOTION_NS > now ? next_motion + MOTION_NS : now + MOTION_NS;
            pads_motion();
        }
        // Every millisecond, so that a state is hardly older than one read for the game at that moment; less often when
        // the drivers take their time over it, and when there is only a new gamepad to look for.
        due += !npads ? 8000000u : took < 1000000u / 8 ? 1000000u : took * 8 < MOTION_NS ? took * 8 : MOTION_NS;
        now = plat_now_ns();
        if (due < now + 100000u) due = now + 500000u;   // late: the drivers kept it
        plat_wait_ns(due - now);
    }
    aod_nintendo_stop();
    plat_event_set(&pad_gone);
    plat_xchg32(&pad_thread, 0);
}

// Under lock, at the first call: the pad thread starts, and everybody goes on with the keyboard until it has gamepads.
static void start(void) {
    binds_refresh();
    const char *e = cfg_get("TOTK_INPUT");
    if (e && !strcmp(e, "none")) { state = -1; rt_log("input: disabled (TOTK_INPUT=none)"); return; }
    plat_event_init(&pad_gone, 1, 0);
    // SDL's events, which need no driver, start here: the sound may start on another thread while the gamepads still
    // do, and SDL counts the users of its parts without a lock. This use more than the gamepads' own keeps them
    // running.
    state = 2;
    plat_xchg32(&pad_thread, -1);
    if (SDL_InitSubSystem(SDL_INIT_EVENTS) && plat_thread_spawn(pad_main, NULL, "gamepads", 0)) {
        state = 1;
        plat_thread_spawn(pad_watch, NULL, "gamepad watch", 256 << 10);
    } else rt_log("input: the gamepads' thread did not start, keyboard only");
}

static void stick_bits(uint64_t *b, int32_t x, int32_t y, int first) {
    if (x < -STICK_DIR) *b |= 1ull << (first + 0);
    if (y > STICK_DIR) *b |= 1ull << (first + 1);
    if (x > STICK_DIR) *b |= 1ull << (first + 2);
    if (y < -STICK_DIR) *b |= 1ull << (first + 3);
}

static void pick(int32_t *x, int32_t *y, int32_t kx, int32_t ky) {
    int64_t a = (int64_t)*x * *x + (int64_t)*y * *y, b = (int64_t)kx * kx + (int64_t)ky * ky;
    if (b > a) { *x = kx; *y = ky; }
}

// Under lock: the pad thread's news of the gamepads is recent; else they count as let go (PADS_STALE_NS).
static int pads_fresh(void) {
    uint64_t now = plat_now_ns();
    return now <= pads_at || now - pads_at < PADS_STALE_NS;
}

// Under lock: one gamepad's inputs by position (pd[PAD_*] != 0 held), ORed into pd.
static void pad_physical(const Pad *pp, uint8_t pd[PAD_COUNT]) {
    if (!pads_fresh()) return;
    for (int p = PAD_SOUTH; p < PAD_COUNT; p++) pd[p] |= pp->down[p];
}

// Under lock: one gamepad's buttons (Switch bits after TOTK_PAD_LAYOUT and the TOTK_BIND_* lines) ORed into *b, and its
// sticks where they are deflected further than sl / sr; SDL's Y grows downwards, the Switch's upwards. menu: for the settings menu.
static void pad_read(Pad *pp, const InputMap *map, int menu, uint64_t *b, int32_t sl[2], int32_t sr[2]) {
    uint8_t pd[PAD_COUNT] = {0};
    int32_t l[2] = {0, 0}, r[2] = {0, 0};
    pad_physical(pp, pd);
    *b |= (menu ? input_map_menu_buttons : input_map_pad_buttons_m)(map, pd, pad_layout_get(pp));
    if (pads_fresh()) {
        float dead = stick_dead_get();
        input_pad_stick(pp->axis[0], -pp->axis[1], dead, l);
        input_pad_stick(pp->axis[2], -pp->axis[3], dead, r);
    }
    // In use: a button held, or a stick pushed past half way (a resting stick that drifts does not count)
    int used = abs(l[0]) > STICK_DIR || abs(l[1]) > STICK_DIR || abs(r[0]) > STICK_DIR || abs(r[1]) > STICK_DIR;
    for (int p = PAD_SOUTH; p < PAD_COUNT && !used; p++) used = pd[p];
    if (used) pp->used_ns = plat_now_ns();
    pick(&sl[0], &sl[1], l[0], l[1]);
    pick(&sr[0], &sr[1], r[0], r[1]);
}

// The optional diagnostic feed works with input=none as well as live controls,
// so scripted progression does not need desktop focus. Default: no file I/O.
static void feed_apply(uint64_t *buttons, int32_t left[2], int32_t right[2]) {
    static int initialized;
    static const char *path;
    static uint64_t next_poll;
    static int baseline_read;
    static InputFeed feed;
    if (!initialized) {
        path = cfg_get("TOTK_INPUT_FEED"); initialized = 1;
        if (path && *path) rt_log("input: diagnostic feed %s (commands expire within 10 seconds)", path);
    }
    if (!path || !*path) return;
    uint64_t now = plat_now_ns();
    if (now >= next_poll) {
        next_poll = now + 33333333;
        FILE *f = fopen(path, "r");
        if (f) {
            char line[256];
            if (fgets(line, sizeof line, f) && fgetc(f) == EOF && input_feed_accept(&feed, line, now)) {
                if (!baseline_read) {
                    baseline_read = 1;
                    feed.until = now; // a previous process's final command must not replay on launch
                    rt_log("input: diagnostic feed baseline %llu; waiting for a new command", (unsigned long long)feed.sequence);
                } else {
                if (feed.fps) {
                    const char *rate_experiment = cfg_get("TOTK_EXPERIMENTAL_RATE");
                    if ((!frame_step_native_rate() && (!rate_experiment || strcmp(rate_experiment, "1"))) || cfg_from_env("TOTK_FPS_LIMIT"))
                        rt_log("input: FPS experiment rejected; enable EXPERIMENTAL_RATE and leave FPS_LIMIT free of an environment override");
                    else {
                        char value[16]; snprintf(value, sizeof value, "%u", feed.fps);
                        cfg_set("TOTK_FPS_LIMIT", value);
                    }
                }
                if (feed.width) {
                    if (cfg_from_env("TOTK_WINDOW_SIZE")) rt_log("input: output resize rejected; WINDOW_SIZE is fixed by the environment");
                    else {
                        char value[32]; snprintf(value, sizeof value, "%ux%u", feed.width, feed.height);
                        cfg_set("TOTK_WINDOW_SIZE", value);
                        rt_log("input: output resolution %s requested; internal game resolution unchanged", value);
                    }
                }
                rt_log("input: diagnostic command %llu buttons=%#llx left=%d,%d right=%d,%d hold_ms=%llu",
                    (unsigned long long)feed.sequence, (unsigned long long)feed.buttons,
                    feed.axis[0], feed.axis[1], feed.axis[2], feed.axis[3],
                    (unsigned long long)((feed.until - now) / 1000000));
                }
            }
            fclose(f);
        }
    }
    input_feed_merge(&feed, now, buttons, left, right);
}

// When a gamepad of each player was last used (pad_read's used_ns), for the keyboard's check below: written under lock
// by poll_player, read also by the window thread (input_note_keyboard).
static uint64_t pad_used_at[INPUT_PLAYERS];

// Under lock, after pad_read: pad_used_at from the open gamepads and their players.
static void pad_used_note(void) {
    uint64_t used[INPUT_PLAYERS] = {0};
    for (int i = 0; i < npads; i++)
        if (pad_owner[i] >= 0 && pad_owner[i] < INPUT_PLAYERS && pads[i].used_ns > used[pad_owner[i]])
            used[pad_owner[i]] = pads[i].used_ns;
    for (int q = 0; q < INPUT_PLAYERS; q++) __atomic_store_n(&pad_used_at[q], used[q], __ATOMIC_RELAXED);
}

// The keyboard or the mouse of player p was used (keys: a key or a mouse button is down; else the mouse only moved).
// A mapping tool (Steam Input's desktop configuration, DS4Windows, DSX, reWASD) also turns a gamepad's buttons,
// touchpad or gyro into keys and mouse motion, which arrive with the pad's own input: taken as the keyboard's, they made
// it the device in use at every press, so the menus' confirm button and the button pictures went back and forth
// (GitHub #18). Keys within a quarter of a second of that player's gamepad input stay the gamepad's, and mouse motion
// alone never takes over from a gamepad once one was used (Age of Decomp's menu has the same rule for the pointer).
// Logged once for each. Returns whether the keyboard is now the device in use. Any thread: atomics only.
#define KB_WITH_PAD_KEYS_NS 250000000ull
static int kb_note_used(int p, int keys) {
    uint64_t now = plat_now_ns();
    uint64_t pad_at = p >= 0 && p < INPUT_PLAYERS ? __atomic_load_n(&pad_used_at[p], __ATOMIC_RELAXED) : 0;
    if (pad_at && (!keys || now - pad_at < KB_WITH_PAD_KEYS_NS)) {
        static volatile int32_t logged[2];
        if (keys || now - pad_at < KB_WITH_PAD_KEYS_NS) {   // a nudged mouse long after the pad is not worth a line
            if (!plat_xchg32(&logged[keys != 0], 1))
                rt_log("input: %s together with a gamepad's input (a mapping tool such as Steam Input or DS4Windows?): "
                       "the gamepad stays the device in use", keys ? "keys" : "mouse motion");
        }
        return 0;
    }
    __atomic_store_n(&kb_used_ns, now, __ATOMIC_RELAXED);
    return 1;
}

// Player p's controller: the gamepads and, when it owns them, the keyboard and mouse that feed it (assign). Returns 1
// when the player has a device (player 1 always counts as connected). Script, feed and recording belong to player 1.
#define MENU_HOLD_MINUS_NS 500000000ull   // the menu button held this long is Minus (poll_player)

static int poll_player(int p, uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {
    uint64_t b = 0;
    int32_t sl[2] = {0, 0}, sr[2] = {0, 0};
    int connected = p == 0;
    int focus_reset = 0;
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state > 0) {
        binds_refresh();
        assign();
        for (int i = 0; i < npads; i++)
            if (pad_owner[i] == p) connected = 1, pad_read(&pads[i], input_map_player(p), 0, &b, sl, sr);
        pad_used_note();
        shown_update();
        if (kb_owner == p) connected = 1;
        focus_reset = pad_focus_gate(p, &b, sl, sr);
        if (kb_owner == p && ikb_foreground()) {
            uint8_t down[KEY_COUNT] = {0};
            // Mouse buttons count only while the cursor is captured, and a button already held when the capture began
            // (the click that refocused the window) is ignored until it is released.
            static int was_captured;
            static uint8_t mouse_ignore[KEY_COUNT];
            int cap = ikb_captured();
            for (int k = 1; k < KEY_COUNT; k++) {
                down[k] = ikb_down(k);
                if (k < KEY_MOUSE_L || k > KEY_MOUSE_X2) continue;
                if (cap && !was_captured) mouse_ignore[k] = down[k];
                if (!down[k]) mouse_ignore[k] = 0;
                if (!cap || mouse_ignore[k]) down[k] = 0;
            }
            was_captured = cap;
            const InputMap *map = input_map_player(p);
            b |= input_map_buttons_m(map, down);
            int32_t k[2];
            input_map_stick_m(map, down, 0, k);
            pick(&sl[0], &sl[1], k[0], k[1]);
            input_map_stick_m(map, down, 1, k);
            pick(&sr[0], &sr[1], k[0], k[1]);
            mouse_camera(k);
            pick(&sr[0], &sr[1], k[0], k[1]);
            int keys = 0;
            for (int i = 1; i < KEY_COUNT && !keys; i++) keys = down[i];
            if (keys || k[0] || k[1]) kb_note_used(p, keys);
        }
    }
    if (p == 0) {
        script_apply(&b, sl, sr);
        feed_apply(&b, sl, sr);
        rec_apply(b, sl, sr);
    }
    // The menu button (B_MENU: a gamepad button the player bound, none by default; only gamepads set its bit, the
    // keyboard's menu key, Esc, is the window's): a tap opens or closes the menu when released; held for half a second
    // it is the game's Minus (the map) until released, so binding it to Back keeps the map. A press that began while a remapping cell waited (it is being bound)
    // does nothing. The game never sees the bit.
    static uint64_t menu_down_at[INPUT_PLAYERS];
    static int menu_held_minus[INPUT_PLAYERS], menu_press_ignored[INPUT_PLAYERS];
    int menu_tap = 0;
    if (focus_reset) { menu_down_at[p] = 0; menu_held_minus[p] = 0; menu_press_ignored[p] = 1; }
    if (b & 1ull << B_MENU) {
        uint64_t t = plat_now_ns();
        if (!menu_down_at[p]) menu_down_at[p] = t ? t : 1, menu_press_ignored[p] = menu_binding_capture();
        else if (!menu_held_minus[p] && !menu_press_ignored[p] && !menu_is_open() &&
                 t - menu_down_at[p] >= MENU_HOLD_MINUS_NS)
            menu_held_minus[p] = 1;
        if (menu_held_minus[p]) b |= 1ull << B_MINUS;
    } else if (menu_down_at[p]) {
        menu_tap = !menu_held_minus[p] && !menu_press_ignored[p] && !menu_binding_capture();
        menu_down_at[p] = 0, menu_held_minus[p] = 0;
    }
    b &= ~(1ull << B_MENU);
    // Minus and Plus held together (gamepad or keys) open or close the menu and never reach the game; either player can
    static int combo_held[INPUT_PLAYERS];
    int32_t st[4] = {sl[0], sl[1], sr[0], sr[1]};
    int toggle = input_menu_gate(&combo_held[p], menu_is_open(), &b, st);
    static int overlay_held[INPUT_PLAYERS];   // L3+R3 step the performance overlay (F10)
    int overlay = input_overlay_gate(&overlay_held[p], &b);
    sl[0] = st[0], sl[1] = st[1], sr[0] = st[2], sr[1] = st[3];
    plat_mutex_unlock(&lock);
    if (toggle || menu_tap) menu_toggle();
    if (overlay) menu_perf_cycle();
    stick_bits(&b, sl[0], sl[1], B_SL_LEFT);
    stick_bits(&b, sr[0], sr[1], B_SR_LEFT);
    *buttons = b; *lx = sl[0]; *ly = sl[1]; *rx = sr[0]; *ry = sr[1];
    return connected;
}

// Text entry (swkbd_*.c): while it is open the game reads no input, as behind the keyboard applet; after it closes
// the game reads none until every button and stick direction is released, so the press that closed it stays there.
// g_block: 0 off, 1 text entry open, 2 closed, waiting for the release. The cursor is released while it is open.
static volatile int32_t g_block;
static volatile int32_t g_menu;   // the in-game menu, the same way (input_menu)

int input_cursor_allowed(void) {
    const char *in = cfg_get("TOTK_INPUT");
    return g_block != 1 && g_menu != 1 && mouse_sens_get() > 0 && !(in && !strcmp(in, "none"));
}

void input_block(int on) {
    plat_xchg32(&g_block, on ? 1 : 2);
    ikb_cursor_update();
}

// The in-game menu (ui/menu.cpp) blocks the game's input the same way: g_menu 0 closed, 1 open, 2 closed, waiting for
// the release. The cursor is released while it is open, for the menu's mouse.
void input_menu(int open) {
    plat_xchg32(&g_menu, open ? 1 : 2);
    if (!open) ikb_menu_closed();   // the capture before Esc comes back
    ikb_cursor_update();
}

// 1 while flag (g_block, g_menu) blocks the game's input; state 2 ends at the first poll with nothing held.
static int blocked(volatile int32_t *flag, uint64_t buttons) {
    int32_t k = *flag;
    return k && !(k == 2 && !buttons && plat_cas32(flag, 0, 2) == 2);
}

int input_poll_player(int p, uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {
    if (p < 0 || p >= INPUT_PLAYERS) { *buttons = 0; *lx = *ly = *rx = *ry = 0; return 0; }
    int connected = poll_player(p, buttons, lx, ly, rx, ry);
    // Player 1's releases end a text entry or menu block (blocked); the other players stay quiet until then.
    int quiet = p == 0 ? blocked(&g_block, *buttons) | blocked(&g_menu, *buttons) : g_block != 0 || g_menu != 0;
    if (photo_on()) {   // photo mode takes player 1's controls, and the game gets nobody's (photo.c)
        if (p == 0 && !quiet) photo_input(*buttons, *lx, *ly, *rx, *ry);
        quiet = 1;
    }
    if (quiet) { *buttons = 0; *lx = *ly = *rx = *ry = 0; }
    return connected;
}

void input_poll(uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {
    input_poll_player(0, buttons, lx, ly, rx, ry);
}

void input_poll_ui(uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {
    poll_player(0, buttons, lx, ly, rx, ry);
}

int input_player_connected(int p) {
    if (p == 0) return 1;
    if (p < 0 || p >= INPUT_PLAYERS) return 0;
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state > 0) assign();
    int connected = kb_owner == p || has_pad(p);
    plat_mutex_unlock(&lock);
    return connected;
}

int input_device_choices(InputDeviceChoice *out, int max) {
    int n = 0;
    plat_mutex_lock(&lock);
    if (!state) start();
    for (int i = 0; i < npads && n < max; i++, n++) {
        pad_value(i, out[n].value, sizeof out[n].value);
        int same = 0, k = 0;
        for (int j = 0; j < npads; j++) same += !strcmp(pads[j].guid, pads[i].guid), k += j < i && !strcmp(pads[j].guid, pads[i].guid);
        if (same > 1) snprintf(out[n].name, sizeof out[n].name, "%s #%d", pads[i].name, k + 1);
        else snprintf(out[n].name, sizeof out[n].name, "%s", pads[i].name);
    }
    plat_mutex_unlock(&lock);
    return n;
}

// The menu: any gamepad navigates it.
int input_pad_read(uint64_t *buttons, int32_t *lx, int32_t *ly) {
    uint64_t b = 0;
    int32_t sl[2] = {0, 0}, sr[2] = {0, 0};
    int ok = 0;
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state > 0) binds_refresh();
    if (state == 1) {
        assign();
        for (int i = 0; i < npads; i++) ok = 1, pad_read(&pads[i], &input_map, 1, &b, sl, sr);
        pad_used_note();
        shown_update();
    }
    pad_focus_gate(INPUT_PLAYERS, &b, sl, sr);
    plat_mutex_unlock(&lock);
    *buttons = b;
    *lx = sl[0];
    *ly = sl[1];
    return ok;
}

// ---- the connected devices, for the menu
static int pad_family(const Pad *p) {
    // SDL_GAMEPAD_TYPE_STEAM, which headers before SDL 3.4 lack: a Steam Deck's own buttons, Steam Controllers, the
    // HORIPAD for Steam. A is at the bottom, as on an Xbox pad. The menu's binds_page.cpp and the launcher's gamepad.rs
    // and controls.ts say the same.
    enum { TYPE_STEAM = 12 };
    return p->type == SDL_GAMEPAD_TYPE_XBOX360 || p->type == SDL_GAMEPAD_TYPE_XBOXONE || p->type == TYPE_STEAM
               ? PAD_FAMILY_XBOX
         : p->type == SDL_GAMEPAD_TYPE_PS3 || p->type == SDL_GAMEPAD_TYPE_PS4 || p->type == SDL_GAMEPAD_TYPE_PS5
               ? PAD_FAMILY_PLAYSTATION
         : (p->type >= SDL_GAMEPAD_TYPE_NINTENDO_SWITCH_PRO && p->type <= SDL_GAMEPAD_TYPE_GAMECUBE) || p->switch2 ||
                   p->labels[PAD_EAST - PAD_SOUTH] == PAD_LABEL_A
               ? PAD_FAMILY_NINTENDO   // also a pad of another maker that prints A on its east button
               : PAD_FAMILY_GENERIC;
}

static void pad_info(int i, InputPadInfo *o) {
    const Pad *p = &pads[i];
    memset(o, 0, sizeof *o);
    pad_value(i, o->value, sizeof o->value);
    int same = 0, k = 0;
    for (int j = 0; j < npads; j++) same += !strcmp(pads[j].guid, p->guid), k += j < i && !strcmp(pads[j].guid, p->guid);
    if (same > 1) snprintf(o->name, sizeof o->name, "%s #%d", p->name, k + 1);
    else snprintf(o->name, sizeof o->name, "%s", p->name);
    o->type = p->type, o->switch2 = p->switch2;
    o->family = pad_family(p);
    o->player = pad_owner[i];
    o->wired = p->wired, o->battery = p->battery;
    o->haptics = pad_haptics_fits(p->vendor, p->product);
    o->rumble = p->rumble, o->trigger_rumble = p->trigger_rumble, o->motion = p->motion, o->light = p->light;
    o->back_buttons = p->back_buttons;
    o->layout = pad_layout_get(&pads[i]);
    for (int b = 0; b < 4; b++) o->labels[b] = p->labels[b];
}

int input_pads(InputPadInfo *out, int max) {
    int n = 0;
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state == 1) {
        assign();
        for (; n < npads && n < max; n++) pad_info(n, &out[n]);
    }
    plat_mutex_unlock(&lock);
    return n;
}

int input_player_pad(int player, InputPadInfo *out) {
    int found = 0;
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state == 1) {
        assign();
        for (int i = 0; i < npads && !found; i++)
            if (pad_owner[i] == player) pad_info(i, out), found = 1;
    }
    plat_mutex_unlock(&lock);
    return found;
}

int input_keyboard_player(void) {
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state > 0) assign();
    int p = state > 0 ? kb_owner : -1;
    plat_mutex_unlock(&lock);
    return p;
}

// Under lock: rumble for the pad thread to send at its next turn; the newest value replaces one not sent yet. 1 when
// the gamepad has motors.
static int rumble_ask(Pad *p, uint16_t low, uint16_t high, uint32_t ms, int triggers) {
    if (p->haptics) return 1;   // input_haptics_player's
    if (!p->rumble) return 0;
    p->ask_low = low, p->ask_high = high, p->ask_triggers = triggers;
    p->ask_until = plat_now_ns() + ms * 1000000ull;
    p->asked = 1;
    return 1;
}

// Under lock: a short rumble of the menu's on a DualSense's coils: both notes, a quarter of a second (ds_haptics.h DS_STALE).
static void haptics_sample(Pad *p) {
    static const DsNotes n = {0.35f, 160, 0.6f, 320};
    for (int h = 0; h < 2 && p->haptics; h++) pad_haptics_play(p->haptics, h, &n);
}

int input_pad_identify(int index) {
    int ok = 0;
    plat_mutex_lock(&lock);
    if (index >= 0 && index < npads) haptics_sample(&pads[index]), ok = rumble_ask(&pads[index], 0x5000, 0x9000, 350, 0);
    plat_mutex_unlock(&lock);
    return ok;
}

int input_rumble_preview(void) {
    // A game rumble of middle strength on each motor (the HD rumble's usual amplitudes), as ov_input.c drives it
    double s = cfg_double("TOTK_RUMBLE_STRENGTH"), c = cfg_double("TOTK_RUMBLE_CURVE");
    float strength = (float)(s < 0 ? 0 : s > 300 ? 3 : s / 100), curve = (float)(c < 0.2 ? 0.2 : c > 1.5 ? 1.5 : c);
    uint16_t low = rumble_motor(0.35f, curve, strength), high = rumble_motor(0.6f, curve, strength);
    int triggers = input_rumble_triggers_enabled(), ok = 0;
    plat_mutex_lock(&lock);
    for (int i = 0; i < npads; i++) haptics_sample(&pads[i]), ok |= rumble_ask(&pads[i], low, high, 300, triggers);
    plat_mutex_unlock(&lock);
    return ok;
}

int input_keyboard_active(void) { return (int)plat_cas32(&kb_active, 0, 0); }

int input_battle_button(int b) {
    static const struct { const char *key; int8_t button; } keys[] = {
        {"TOTK_BATTLE_A", B_A}, {"TOTK_BATTLE_B", B_B}, {"TOTK_BATTLE_X", B_X}, {"TOTK_BATTLE_Y", B_Y},
        {"TOTK_BATTLE_L", B_L}, {"TOTK_BATTLE_R", B_R}, {"TOTK_BATTLE_ZL", B_ZL}, {"TOTK_BATTLE_ZR", B_ZR}};
    static const struct { const char *name; int8_t button; } names[] = {
        {"a", B_A}, {"b", B_B}, {"x", B_X}, {"y", B_Y}, {"l", B_L}, {"r", B_R}, {"zl", B_ZL}, {"zr", B_ZR}};
    for (size_t k = 0; k < sizeof keys / sizeof *keys; k++) {
        if (keys[k].button != b) continue;
        const char *v = cfg_value(keys[k].key);
        for (size_t n = 0; v && n < sizeof names / sizeof *names; n++)
            if (!strcmp(v, names[n].name)) return names[n].button;
    }
    return b;
}

void input_prompt_state(InputPromptState *o) {
    memset(o, 0, sizeof *o);
    o->keyboard = 1;
    o->layout = -1;
    plat_mutex_lock(&lock);
    if (state > 0) {   // never the call that starts the input: this runs on the graphics threads
        binds_refresh();
        int pad = -1;
        if (state == 1) {
            assign();
            shown_update();
            pad = shown_pad;
        }
        if (pad >= 0 && pad < npads) {
            o->keyboard = kb_active != 0;
            o->family = pad_family(&pads[pad]);
            o->layout = pad_layout_get(&pads[pad]);
            for (int k = 0; k < 4; k++) o->labels[k] = pads[pad].labels[k];
        }
        const InputMap *pm = input_map_player(pad >= 0 && pad < npads && pad_owner[pad] > 0 ? pad_owner[pad] : 0);
        const InputMap *km = input_map_player(kb_owner > 0 ? kb_owner : 0);
        for (int a = 0; a < 24; a++) {
            uint8_t pads_of[INPUT_PAD_BINDING_MAX], keys_of[INPUT_BINDING_MAX];
            if (a < 16 && o->layout >= 0 && input_map_pads_of(pm, a, o->layout, pads_of, INPUT_PAD_BINDING_MAX))
                o->pad[a] = pads_of[0];
            if (input_map_keys_of(km, a, keys_of, INPUT_BINDING_MAX)) o->key[a] = keys_of[0];
        }
    }
    plat_mutex_unlock(&lock);
    for (int b = 0; b < 16; b++) {
        int to = input_battle_button(b);
        o->battle[b] = to == b ? 0 : (uint8_t)(to + 1);
    }
}

// Any thread (the window's): not under lock; the time is stored atomically, the hint moves by one event at most.
void input_note_keyboard(void) {
    int p = __atomic_load_n(&kb_owner, __ATOMIC_RELAXED);   // a stale value only checks the other player's pads once
    if (kb_note_used(p < 0 ? 0 : p, 1)) plat_xchg32(&kb_active, 1);
}

uint16_t rumble_motor(float a, float curve, float strength) {
    if (!(a > 0) || !(strength > 0)) return 0;
    float v = powf(a > 1 ? 1 : a, curve) * strength * 65535.0f + 0.5f;
    return v >= 65535.0f ? 65535 : (uint16_t)v;
}

int input_pad_layout(void) {
    return (int)plat_cas32(&pad_layout_shown, 0, 0);
}

int input_pad_label(int pad_id) {
    if (pad_id < PAD_SOUTH || pad_id > PAD_NORTH) return PAD_LABEL_NONE;
    int label = (int)plat_cas32(&pad_labels[pad_id - PAD_SOUTH], 0, 0);
    if (label) return label;
    const char *pad = getenv("RECOMPLAUNCHER_PAD");
    if (pad && !strcmp(pad, "playstation")) {
        static const int labels[] = {PAD_LABEL_CROSS, PAD_LABEL_CIRCLE, PAD_LABEL_SQUARE, PAD_LABEL_TRIANGLE};
        return labels[pad_id - PAD_SOUTH];
    }
    if (pad && !strcmp(pad, "xbox")) {
        static const int labels[] = {PAD_LABEL_A, PAD_LABEL_B, PAD_LABEL_X, PAD_LABEL_Y};
        return labels[pad_id - PAD_SOUTH];
    }
    return PAD_LABEL_NONE;
}
int input_pad_type(void) {
    int type = (int)plat_cas32(&pad_type_shown, 0, 0);
    if (type) return type;
    const char *pad = getenv("RECOMPLAUNCHER_PAD");
    return pad && !strcmp(pad, "playstation") ? SDL_GAMEPAD_TYPE_PS5
         : pad && !strcmp(pad, "xbox") ? SDL_GAMEPAD_TYPE_XBOXONE : 0;
}

void input_map_snapshot_player(int player, InputMap *m) {
    plat_mutex_lock(&lock);
    if (!state) start();
    if (state > 0) binds_refresh();
    *m = *input_map_player(player);
    plat_mutex_unlock(&lock);
}

void input_map_snapshot(InputMap *m) { input_map_snapshot_player(0, m); }

int input_capture(int reset, int *id) {
    static uint8_t prev_k[KEY_COUNT], prev_p[PAD_COUNT];
    static int prev_esc;
    uint8_t k[KEY_COUNT] = {0}, p[PAD_COUNT] = {0};
    int fg = ikb_foreground();
    for (int i = 1; i < KEY_COUNT; i++) k[i] = fg && ikb_down(i);
    int esc = fg && ikb_escape();
    plat_mutex_lock(&lock);
    if (!state) start();
    for (int i = 0; i < npads; i++) pad_physical(&pads[i], p);   // any gamepad can be the one being bound
    uint64_t physical = 0;
    for (int i = 0; i < PAD_COUNT; i++) if (p[i]) physical |= 1ull << i;
    int32_t neutral_left[2] = {0, 0}, neutral_right[2] = {0, 0};
    pad_focus_gate(INPUT_PLAYERS + 1, &physical, neutral_left, neutral_right);
    for (int i = 0; i < PAD_COUNT; i++) p[i] = (physical >> i) & 1;
    plat_mutex_unlock(&lock);
    int got = INPUT_CAPTURE_NONE;
    if (!reset) {
        if (esc && !prev_esc) got = INPUT_CAPTURE_CANCEL;
        for (int i = 1; i < KEY_COUNT && !got; i++)
            if (k[i] && !prev_k[i]) got = INPUT_CAPTURE_KEY, *id = i;
        for (int i = 1; i < PAD_COUNT && !got; i++)
            if (p[i] && !prev_p[i]) got = INPUT_CAPTURE_PAD, *id = i;
    }
    memcpy(prev_k, k, sizeof k);
    memcpy(prev_p, p, sizeof p);
    prev_esc = esc;
    return got;
}

int input_rumble_triggers_enabled(void) {
    return cfg_bool("TOTK_RUMBLE_TRIGGERS");
}

int input_rumble_player(int player, uint16_t low, uint16_t high, uint32_t ms) {
    int ok = 0;
    static int triggers = -1;
    static unsigned seen;
    if (triggers < 0 || seen != cfg_version()) seen = cfg_version(), triggers = input_rumble_triggers_enabled();
    plat_mutex_lock(&lock);
    if (state == 1) assign();
    for (int i = 0; i < npads; i++)
        if (pad_owner[i] == player) ok |= rumble_ask(&pads[i], low, high, ms, triggers);
    plat_mutex_unlock(&lock);
    return ok;
}

int input_rumble(uint16_t low, uint16_t high, uint32_t ms) { return input_rumble_player(0, low, high, ms); }

void input_haptics_player(int player, int hand, float low, float low_hz, float high, float high_hz) {
    const DsNotes n = {low, low_hz, high, high_hz};
    plat_mutex_lock(&lock);
    for (int i = 0; i < npads; i++)
        if (pads[i].haptics && pad_owner[i] == player) pad_haptics_play(pads[i].haptics, hand, &n);
    plat_mutex_unlock(&lock);
}

// SDL gamepad sensor axes (SDL_sensor.h, a gamepad held in front of you): x to the right, y up out of the face (lying
// flat face up, +y points at the ceiling), z toward the player (out of the bottom edge). The accelerometer reads the
// push against gravity in m/s^2 (lying flat: y = +9.81); the gyro reads rad/s, counter-clockwise positive (right hand).
// Switch six-axis axes (nn::hid, as MacNativeGames' GCMotion feed and its Pro Controller HID path use them): x to the
// right, y toward the top edge (away from the player), z out of the face; acceleration as gravity reads (lying flat:
// z = -1 G). So Switch x = SDL x, Switch y = -SDL z, Switch z = SDL y: a rotation (right-handed to right-handed), so the
// gyro keeps its sense, while the acceleration is also negated (push -> gravity) and scaled to G.
void input_motion_axes(const float a[3], const float g[3], double acc[3], double gyro[3]) {
    acc[0] = -a[0] / SDL_STANDARD_GRAVITY;
    acc[1] = a[2] / SDL_STANDARD_GRAVITY;
    acc[2] = -a[1] / SDL_STANDARD_GRAVITY;
    gyro[0] = g[0];
    gyro[1] = -g[2];
    gyro[2] = g[1];
}

// Each player's six-axis sensor: player 1's is motion_global() (the fusion ov_input.c always read).
MotionFusion *input_motion_player(int p) {
    static MotionFusion *others[INPUT_PLAYERS];
    if (p <= 0 || p >= INPUT_PLAYERS) return motion_global();
    MotionFusion *m = __atomic_load_n(&others[p], __ATOMIC_ACQUIRE);
    if (m) return m;
    MotionFusion *fresh = motion_new(), *expected = NULL;
    if (!__atomic_compare_exchange_n(&others[p], &expected, fresh, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return expected;
    return fresh;
}

int input_motion_enabled(void) {
    static int on = -1;
    static unsigned seen;
    unsigned v = cfg_version();
    if (on < 0 || v != seen) {
        seen = v;
        on = cfg_bool("TOTK_MOTION");
    }
    return on;
}

void input_motion_start(void) {
    plat_mutex_lock(&lock);
    if (!state) start();
    if (!plat_xchg32(&motion_wanted, 1) && !input_motion_enabled())
        rt_log("input: motion off (TOTK_MOTION=0); it can be turned on while the game runs");
    plat_mutex_unlock(&lock);
}
