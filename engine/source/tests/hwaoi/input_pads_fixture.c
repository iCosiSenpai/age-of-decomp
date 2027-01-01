/* The gamepad side of runtime/input.c with a stand-in for SDL that can wait for seconds in any of its calls, as it does
 * for a driver, and that counts the calls made by another thread than the one that started it. No device,
 * no driver, no game. One case per run: input_pads_fixture <case>; exit code 0 when every check held. */
#ifndef INPUT_C
#define INPUT_C "../../runtime/input.c"
#endif
#include INPUT_C
#ifdef BINDS_PAGE_FAMILY   // ui/binds_page.cpp's pad_family_of_type, taken out of it by test_controls_mirror.py
#include BINDS_PAGE_FAMILY
#endif

#include <stdarg.h>

static int failures;
#define CHECK(cond, ...) do { if (!(cond)) { failures++; printf("FAIL %s:%d: ", __func__, __LINE__); \
                              printf(__VA_ARGS__); putchar('\n'); } } while (0)

// ---- what input.c asks of the rest of the runtime
const int rt_game_version = 100;
GfxStats gfx_counters;
static PlatMutex log_lock = PLAT_MUTEX_INIT;
static char log_text[1 << 16];
static size_t log_len;
void rt_log(const char *fmt, ...) {
    char line[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    plat_mutex_lock(&log_lock);
    size_t n = strlen(line);
    if (log_len + n + 2 < sizeof log_text) {
        memcpy(log_text + log_len, line, n);
        log_text[log_len + n] = '\n';
        log_len += n + 1;
        log_text[log_len] = 0;
    }
    printf("[log] %s\n", line);
    fflush(stdout);
    plat_mutex_unlock(&log_lock);
}
void rt_fatal(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    fflush(stdout);
    plat_exit(70);
}
// How often the log has this text.
static int logged(const char *text) {
    int n = 0;
    plat_mutex_lock(&log_lock);
    for (const char *s = log_text; (s = strstr(s, text)); s++) n++;
    plat_mutex_unlock(&log_lock);
    return n;
}
static volatile int front = 1;                      // the game's window is in front
static volatile unsigned focus_epoch;
static volatile uint8_t key_held[KEY_COUNT];
static volatile int capturing;
int ikb_foreground(void) { return front; }
int ikb_down(int k) { return key_held[k]; }
int ikb_escape(void) { return 0; }
int ikb_captured(void) { return 0; }
void ikb_mouse_take(int32_t *x, int32_t *y) { *x = *y = 0; }
void ikb_cursor_update(void) {}
void ikb_menu_closed(void) {}
uint64_t kern_now_ns(void) { return plat_now_ns(); }
int frame_step_native_rate(void) { return 0; }
int64_t frame_step_world_us(void) { return -1; }
uint64_t frame_step_ticks(void) { return 0; }
unsigned gfx_window_focus_messages(void) { return focus_epoch; }
int menu_is_open(void) { return 0; }
void menu_toggle(void) {}
int menu_binding_capture(void) { return capturing; }
void menu_perf_cycle(void) {}
int photo_on(void) { return 0; }
void photo_input(uint64_t b, int32_t lx, int32_t ly, int32_t rx, int32_t ry) { (void)b, (void)lx, (void)ly, (void)rx, (void)ry; }
#ifdef OLD_INPUT   // an input.c from before the pad thread, to see the cases fail
void input_game_players(int n) { (void)n; }
#endif

// ---- the stand-in for SDL
enum { AT_INIT, AT_BRIDGE, AT_LIST, AT_OPEN, AT_UPDATE, AT_RUMBLE, AT_SENSOR, AT_CLOSE, AT_COUNT };
static volatile int32_t block_ms[AT_COUNT];         // the next call there waits this long, once
static volatile int32_t foreign;                    // pad calls from another thread than the one that started SDL's
static volatile uint32_t owner;
static PlatRMutex sdl_lock = PLAT_RMUTEX_INIT;      // SDL holds one lock through all of its drivers' work
static _Thread_local char sdl_error[160];

typedef struct {
    const char *name, *serial;
    uint16_t bus, vendor, product;
    int type, motion;
    volatile int32_t present, gone;                 // gone: the next update finds it disconnected
    const char *reason;
    SDL_JoystickID id;
    volatile uint8_t button[SDL_GAMEPAD_BUTTON_COUNT];
    volatile int32_t axis[SDL_GAMEPAD_AXIS_COUNT];
    int opened, closed, sensor_on[2], sensor_calls;
    volatile int32_t rumbles, low, high;
    volatile uint32_t rumble_ms;
    uint64_t rumble_at;
} Fake;
struct SDL_Gamepad { Fake *f; SDL_JoystickID id; };
static Fake fake[6];
static SDL_JoystickID next_id = 1;

static void enter(int at, const char *what) {
    uint32_t me = plat_thread_id();
    if (owner && me != owner) {
        plat_inc32(&foreign);
        static volatile int32_t told;
        if (!plat_xchg32(&told, 1)) printf("%s called by a thread that does not own the gamepads\n", what);
    }
    plat_rmutex_lock(&sdl_lock);
    int ms = at >= 0 ? plat_xchg32(&block_ms[at], 0) : 0;
    if (ms) {
        printf("-- SDL waits %d ms in %s\n", ms, what);
        fflush(stdout);
        plat_sleep_ms((uint32_t)ms);
    }
}
static void leave(void) { plat_rmutex_unlock(&sdl_lock); }
#define PAD_CALL(at) enter(at, __func__)

static Fake *of_id(SDL_JoystickID id) {
    for (size_t i = 0; i < sizeof fake / sizeof *fake; i++)
        if (fake[i].id == id && id) return &fake[i];
    return NULL;
}
static void plug(int i) {
    plat_rmutex_lock(&sdl_lock);
    fake[i].id = next_id++, fake[i].gone = 0, fake[i].sensor_on[0] = fake[i].sensor_on[1] = 0;
    plat_xchg32(&fake[i].present, 1);
    plat_rmutex_unlock(&sdl_lock);
}
static void unplug(int i, const char *reason) { fake[i].reason = reason, plat_xchg32(&fake[i].gone, 1); }

bool SDLCALL SDL_SetHintWithPriority(const char *n, const char *v, SDL_HintPriority p) {
    (void)n; (void)v; (void)p; return true;
}
bool SDLCALL SDL_SetHint(const char *n, const char *v) { (void)n; (void)v; return true; }
bool SDLCALL SDL_GetHintBoolean(const char *n, bool d) { (void)n; return d; }
const char *SDLCALL SDL_GetError(void) { return sdl_error; }
bool SDLCALL SDL_ClearError(void) { sdl_error[0] = 0; return true; }
int SDLCALL SDL_GetVersion(void) { return SDL_VERSION; }
bool SDLCALL SDL_InitSubSystem(SDL_InitFlags f) {
    if (!(f & (SDL_INIT_GAMEPAD | SDL_INIT_JOYSTICK))) return true;
    owner = plat_thread_id();
    PAD_CALL(AT_INIT);
    leave();
    return true;
}
bool SDLCALL SDL_Init(SDL_InitFlags f) { return SDL_InitSubSystem(f); }
void SDLCALL SDL_SetEventEnabled(Uint32 t, bool on) { (void)t; (void)on; }
void SDLCALL SDL_SetJoystickEventsEnabled(bool on) { (void)on; }
void SDLCALL SDL_SetGamepadEventsEnabled(bool on) { (void)on; }
void SDLCALL SDL_free(void *p) { free(p); }
void SDLCALL SDL_UpdateGamepads(void) {
    PAD_CALL(AT_UPDATE);
    for (size_t i = 0; i < sizeof fake / sizeof *fake; i++)
        if (fake[i].present && fake[i].gone) {
            fake[i].present = 0;
            snprintf(sdl_error, sizeof sdl_error, "%s", fake[i].reason ? fake[i].reason : "");
        }
    leave();
}
SDL_JoystickID *SDLCALL SDL_GetGamepads(int *count) {
    PAD_CALL(AT_LIST);
    SDL_JoystickID *ids = calloc(sizeof fake / sizeof *fake + 1, sizeof *ids);
    int n = 0;
    for (SDL_JoystickID id = 1; id < next_id; id++)   // in connection order
        if (of_id(id) && of_id(id)->present) ids[n++] = id;
    *count = n;
    leave();
    return ids;
}
SDL_Gamepad *SDLCALL SDL_OpenGamepad(SDL_JoystickID id) {
    PAD_CALL(AT_OPEN);
    Fake *f = of_id(id);
    SDL_Gamepad *g = f && f->present ? calloc(1, sizeof *g) : NULL;
    if (g) g->f = f, g->id = id, f->opened++;
    leave();
    return g;
}
void SDLCALL SDL_CloseGamepad(SDL_Gamepad *g) { PAD_CALL(AT_CLOSE); g->f->closed++; free(g); leave(); }
bool SDLCALL SDL_GamepadConnected(SDL_Gamepad *g) {
    PAD_CALL(-1); bool on = g->f->present && g->f->id == g->id; leave(); return on;
}
#define OF_PAD(type, name, value) \
    type SDLCALL name(SDL_Gamepad *g) { PAD_CALL(-1); type v = (value); leave(); return v; }
OF_PAD(const char *, SDL_GetGamepadName, g->f->name)
OF_PAD(const char *, SDL_GetGamepadSerial, g->f->serial)
OF_PAD(Uint16, SDL_GetGamepadVendor, g->f->vendor)
OF_PAD(Uint16, SDL_GetGamepadProduct, g->f->product)
OF_PAD(SDL_GamepadType, SDL_GetGamepadType, (SDL_GamepadType)g->f->type)
OF_PAD(SDL_PropertiesID, SDL_GetGamepadProperties, 1)
OF_PAD(SDL_JoystickConnectionState, SDL_GetGamepadConnectionState,
       g->f->bus == 3 ? SDL_JOYSTICK_CONNECTION_WIRED : SDL_JOYSTICK_CONNECTION_WIRELESS)
const char *SDLCALL SDL_GetGamepadNameForID(SDL_JoystickID id) {
    PAD_CALL(-1);
    const char *s = of_id(id) ? of_id(id)->name : NULL;
    leave();
    return s;
}
const char *SDLCALL SDL_GetGamepadStringForType(SDL_GamepadType t) {
    static const char *const names[] = {"unknown", "standard", "xbox360", "xboxone", "ps3", "ps4", "ps5", "switchpro",
                                        "joyconleft", "joyconright", "joyconpair", "gamecube", "steam"};
    return (size_t)t < sizeof names / sizeof *names ? names[t] : NULL;
}
bool SDLCALL SDL_GetBooleanProperty(SDL_PropertiesID p, const char *n, bool d) {
    (void)p; (void)d;
    return !strcmp(n, SDL_PROP_GAMEPAD_CAP_RUMBLE_BOOLEAN);
}
SDL_GUID SDLCALL SDL_GetGamepadGUIDForID(SDL_JoystickID id) {   // SDL_CreateJoystickGUID's layout
    PAD_CALL(-1);
    SDL_GUID g;
    memset(&g, 0, sizeof g);
    Fake *f = of_id(id);
    if (f) {
        uint16_t w[8] = {f->bus, 0x1234, f->vendor, 0, f->product, 0, 1, 'h'};
        memcpy(g.data, w, sizeof w);
    }
    leave();
    return g;
}
void SDLCALL SDL_GUIDToString(SDL_GUID g, char *out, int n) {
    for (int i = 0; i < 16 && i * 2 + 2 < n; i++) snprintf(out + i * 2, 3, "%02x", g.data[i]);
}
SDL_GamepadButtonLabel SDLCALL SDL_GetGamepadButtonLabel(SDL_Gamepad *g, SDL_GamepadButton b) {
    static const SDL_GamepadButtonLabel xbox[] = {SDL_GAMEPAD_BUTTON_LABEL_A, SDL_GAMEPAD_BUTTON_LABEL_B,
                                                  SDL_GAMEPAD_BUTTON_LABEL_X, SDL_GAMEPAD_BUTTON_LABEL_Y},
        nintendo[] = {SDL_GAMEPAD_BUTTON_LABEL_B, SDL_GAMEPAD_BUTTON_LABEL_A, SDL_GAMEPAD_BUTTON_LABEL_Y,
                      SDL_GAMEPAD_BUTTON_LABEL_X};
    PAD_CALL(-1);
    int t = g->f->type;
    leave();
    return b > 3 ? SDL_GAMEPAD_BUTTON_LABEL_UNKNOWN : t >= 7 && t <= 10 ? nintendo[b] : xbox[b];
}
bool SDLCALL SDL_GamepadHasButton(SDL_Gamepad *g, SDL_GamepadButton b) {
    (void)b; PAD_CALL(-1); (void)g; leave(); return false;
}
bool SDLCALL SDL_GetGamepadButton(SDL_Gamepad *g, SDL_GamepadButton b) {
    PAD_CALL(-1); bool d = g->f->button[b]; leave(); return d;
}
Sint16 SDLCALL SDL_GetGamepadAxis(SDL_Gamepad *g, SDL_GamepadAxis a) {
    PAD_CALL(-1); Sint16 v = (Sint16)g->f->axis[a]; leave(); return v;
}
SDL_PowerState SDLCALL SDL_GetGamepadPowerInfo(SDL_Gamepad *g, int *pct) {
    PAD_CALL(-1); (void)g; *pct = 70; leave(); return SDL_POWERSTATE_ON_BATTERY;
}
bool SDLCALL SDL_RumbleGamepad(SDL_Gamepad *g, Uint16 low, Uint16 high, Uint32 ms) {
    PAD_CALL(AT_RUMBLE);
    g->f->low = low, g->f->high = high, g->f->rumble_ms = ms, g->f->rumble_at = plat_now_ns();
    plat_inc32(&g->f->rumbles);
    leave();
    return true;
}
bool SDLCALL SDL_RumbleGamepadTriggers(SDL_Gamepad *g, Uint16 l, Uint16 r, Uint32 ms) {
    PAD_CALL(-1); (void)g; (void)l; (void)r; (void)ms; leave(); return false;
}
bool SDLCALL SDL_GamepadHasSensor(SDL_Gamepad *g, SDL_SensorType t) {
    (void)t; PAD_CALL(-1); bool h = g->f->motion; leave(); return h;
}
bool SDLCALL SDL_SetGamepadSensorEnabled(SDL_Gamepad *g, SDL_SensorType t, bool on) {
    PAD_CALL(AT_SENSOR);
    g->f->sensor_on[t == SDL_SENSOR_GYRO] = on, g->f->sensor_calls++;
    leave();
    return true;
}
float SDLCALL SDL_GetGamepadSensorDataRate(SDL_Gamepad *g, SDL_SensorType t) {
    (void)t; PAD_CALL(-1); (void)g; leave(); return 250;
}
bool SDLCALL SDL_GetGamepadSensorData(SDL_Gamepad *g, SDL_SensorType t, float *v, int n) {
    PAD_CALL(-1);
    bool on = g->f->sensor_on[t == SDL_SENSOR_GYRO];
    for (int i = 0; i < n; i++)
        v[i] = t == SDL_SENSOR_ACCEL && i == 1 ? SDL_STANDARD_GRAVITY : t == SDL_SENSOR_GYRO ? 1 : 0;
    leave();
    return on;
}
SDL_JoystickID SDLCALL SDL_AttachVirtualJoystick(const SDL_VirtualJoystickDesc *d) { (void)d; return 0; }
SDL_Joystick *SDLCALL SDL_OpenJoystick(SDL_JoystickID id) { (void)id; return NULL; }
bool SDLCALL SDL_SetJoystickVirtualAxis(SDL_Joystick *j, int a, Sint16 v) { (void)j; (void)a; (void)v; return true; }
bool SDLCALL SDL_SetClipboardText(const char *t) { (void)t; return false; }   // platform/linux.c

// ---- what a DualSense's haptics use (pad_haptics.c): its sound card by cable, output reports by Bluetooth
static struct { const char *name; int channels; volatile int32_t there; } card = {"Speakers (DualSense Wireless Controller)", 4, 0};
static SDL_AudioStreamCallback coil_ask;
static void *coil_user;
static volatile int32_t streams, handles, reports, refuse;   // open now; reports written; the controller takes none
static float coil_most[4];                                   // the loudest sample of each channel since coils()
static uint8_t last_report[200];
SDL_AudioDeviceID *SDLCALL SDL_GetAudioPlaybackDevices(int *n) {
    SDL_AudioDeviceID *ids = calloc(3, sizeof *ids);
    ids[0] = 40, ids[1] = 41, *n = card.there ? 2 : 1;
    return ids;
}
const char *SDLCALL SDL_GetAudioDeviceName(SDL_AudioDeviceID id) { return id == 40 ? "Speakers (Realtek)" : card.there ? card.name : NULL; }
bool SDLCALL SDL_GetAudioDeviceFormat(SDL_AudioDeviceID id, SDL_AudioSpec *s, int *frames) {
    *s = (SDL_AudioSpec){SDL_AUDIO_F32, id == 41 ? card.channels : 8, 48000}, *frames = 480;
    return true;
}
SDL_AudioStream *SDLCALL SDL_OpenAudioDeviceStream(SDL_AudioDeviceID id, const SDL_AudioSpec *s, SDL_AudioStreamCallback f, void *u) {
    CHECK(id == 41 && s->format == SDL_AUDIO_F32 && s->channels == 4 && s->freq == 48000, "another sound card or format");
    coil_ask = f, coil_user = u;
    plat_inc32(&streams);
    return (SDL_AudioStream *)&coil_ask;
}
bool SDLCALL SDL_ResumeAudioStreamDevice(SDL_AudioStream *s) { (void)s; return true; }
void SDLCALL SDL_DestroyAudioStream(SDL_AudioStream *s) { (void)s; coil_ask = NULL; plat_xchg32(&streams, streams - 1); }
void SDLCALL SDL_QuitSubSystem(SDL_InitFlags f) { (void)f; }
bool SDLCALL SDL_PutAudioStreamData(SDL_AudioStream *s, const void *p, int n) {
    (void)s;
    for (int i = 0; i < n / 4; i++) coil_most[i % 4] = fmaxf(coil_most[i % 4], fabsf(((const float *)p)[i]));
    return true;
}
// The sound card asks for this many ms; the loudest of each channel then.
static const float *coils(int ms) {
    memset(coil_most, 0, sizeof coil_most);
    for (int i = 0; i < ms / 10 && coil_ask; i++) coil_ask(coil_user, NULL, 480 * 16, 480 * 16);
    return coil_most;
}
static const char *steam;
const char *SDLCALL SDL_GetGamepadPath(SDL_Gamepad *g) { PAD_CALL(-1); (void)g; leave(); return "hid-of-the-pad"; }
Uint64 SDLCALL SDL_GetGamepadSteamHandle(SDL_Gamepad *g) { PAD_CALL(-1); (void)g; leave(); return steam != NULL; }
SDL_hid_device *SDLCALL SDL_hid_open_path(const char *path) {
    CHECK(!strcmp(path, "hid-of-the-pad"), "another controller");
    plat_inc32(&handles);
    return (SDL_hid_device *)&handles;
}
int SDLCALL SDL_hid_close(SDL_hid_device *d) { (void)d; plat_xchg32(&handles, handles - 1); return 0; }
int SDLCALL SDL_hid_write(SDL_hid_device *d, const unsigned char *p, size_t n) {
    (void)d;
    if (refuse) return -1;
    memcpy(last_report, p, n < sizeof last_report ? n : sizeof last_report);
    plat_inc32(&reports);
    return (int)n;
}

// ---- the Bluetooth transport (aod_nintendo.c): its stop closes an SDL joystick, so it takes SDL's lock
static bool bridge_there;
static volatile int32_t bridge_stopped;
bool aod_nintendo_start(const char *helper, bool test) {
    (void)helper; (void)test; PAD_CALL(AT_BRIDGE); leave(); return bridge_there;
}
void aod_nintendo_tick(void) { PAD_CALL(-1); leave(); }
void aod_nintendo_stop(void) {
    plat_rmutex_lock(&sdl_lock); plat_xchg32(&bridge_stopped, 1); plat_rmutex_unlock(&sdl_lock);
}

// ---- helpers
enum { DS5, PRO, PRO_B, XBOX, DECK, PAD_KIND };
static void kinds(void) {
    fake[DS5] = (Fake){.name = "DualSense Wireless Controller", .serial = "aa-01", .bus = 5, .vendor = 0x054c,
                       .product = 0x0ce6, .type = SDL_GAMEPAD_TYPE_PS5, .motion = 1};
    fake[PRO] = (Fake){.name = "Nintendo Switch Pro Controller", .serial = "bb-01", .bus = 5, .vendor = 0x057e,
                       .product = 0x2009, .type = SDL_GAMEPAD_TYPE_NINTENDO_SWITCH_PRO, .motion = 1};
    fake[PRO_B] = fake[PRO], fake[PRO_B].serial = "bb-02";
    fake[XBOX] = (Fake){.name = "Xbox Wireless Controller", .bus = 3, .vendor = 0x045e, .product = 0x0b12,
                        .type = SDL_GAMEPAD_TYPE_XBOXONE};
    fake[DECK] = (Fake){.name = "Steam Deck Controller", .bus = 3, .vendor = 0x28de, .product = 0x1205,
                        .type = 12, .motion = 1};   // SDL_GAMEPAD_TYPE_STEAM, SDL 3.4
}

static double worst;
static const char *worst_in = "";
#define TIMED(call) do { uint64_t t_ = plat_now_ns(); call; double ms_ = (double)(plat_now_ns() - t_) / 1e6; \
                         if (ms_ > worst) worst = ms_, worst_in = #call; } while (0)
// Every call the game's, the graphics' and the menu's threads make.
static uint64_t every_call(void) {
    uint64_t b = 0, other;
    int32_t x, y, u, v;
    int id;
    InputPadInfo info[8];
    InputDeviceChoice names[8];
    InputPromptState prompts;
    InputMap map;
    TIMED(input_poll_player(0, &b, &x, &y, &u, &v));
    TIMED(input_poll_player(1, &other, &x, &y, &u, &v));
    TIMED(input_player_connected(1));
    TIMED(input_prompt_state(&prompts));
    TIMED(input_pads(info, 8));
    TIMED(input_player_pad(0, info));
    TIMED(input_keyboard_player());
    TIMED(input_device_choices(names, 8));
    TIMED(input_pad_read(&other, &x, &y));
    TIMED(input_capture(0, &id));
    TIMED(input_rumble_player(0, 100, 100, 50));
    TIMED(input_pad_identify(0));
    TIMED(input_rumble_preview());
    TIMED(input_map_snapshot(&map));
    TIMED(input_motion_start());
    TIMED(input_confirm_bottom());
    return b;
}
static uint64_t buttons_of(int p) {
    uint64_t b;
    int32_t x, y, u, v;
    input_poll_player(p, &b, &x, &y, &u, &v);
    return b;
}
#define UNTIL(cond, ms) ({ uint64_t end_ = plat_now_ns() + (ms) * 1000000ull; int ok_ = 0; \
                           while (!(ok_ = !!(cond)) && plat_now_ns() < end_) plat_sleep_ns(200000); ok_; })
static int pads_now(void) { InputPadInfo p[8]; return input_pads(p, 8); }
// The player a fake pad feeds: 0, 1, -1 nobody, -2 not connected.
static int player_of(int i) {
    InputPadInfo p[8];
    int n = input_pads(p, 8), me = -2, seen = 0;
    plat_rmutex_lock(&sdl_lock);
    int64_t id = fake[i].present ? (int64_t)fake[i].id : 0;
    plat_rmutex_unlock(&sdl_lock);
    plat_mutex_lock(&lock);
    for (int k = 0; k < n && k < npads; k++)
        if (pads[k].id == id && id) me = p[k].player, seen = 1;
    plat_mutex_unlock(&lock);
    return seen ? me : -2;
}
#define PLAYER(i, want) CHECK(UNTIL(player_of(i) == (want), 3000), "%s feeds player %d, not %d", fake[i].name, \
                              player_of(i) + 1, (want) + 1)

// ---- the cases
// SDL waits in one step of the start; nobody else does, the keyboard plays, and the pad is there once SDL goes on.
static void start_blocked(int at, const char *in_log) {
    plug(DS5);
    fake[DS5].button[SDL_GAMEPAD_BUTTON_EAST] = 1;
    key_held[KEY_SPACE] = 1;   // B by default
    block_ms[at] = 2500;
    uint64_t t0 = plat_now_ns(), b = 0;
    int keys = 0;
    while (plat_now_ns() - t0 < 2000000000ull) {
        b = every_call();
        keys |= (b >> B_B & 1) != 0;
        CHECK(!(b >> B_A & 1), "the pad's button is there while SDL still waits");
        if (failures > 3) break;
        plat_sleep_ms(8);
    }
    CHECK(worst < 50, "a call waited %.1f ms for SDL: %s", worst, worst_in);
    CHECK(keys, "the keyboard does not play while SDL waits");
    CHECK(UNTIL(buttons_of(0) >> B_A & 1, 4000), "the pad does not play once SDL went on");
    CHECK(logged(in_log) >= 2, "the log does not name the step before and after it (\"%s\")", in_log);
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

// SDL hangs for more than five seconds: the log says where it waits, meanwhile.
static void hung(void) {
    plug(DS5);
    block_ms[AT_INIT] = 6000;
    uint64_t t0 = plat_now_ns();
    every_call();
    UNTIL(logged("still"), 5600);
    double at = (double)(plat_now_ns() - t0) / 1e9;
    CHECK(logged("still"), "nothing in the log after five seconds of waiting");
    CHECK(at > 4.5 && at < 5.6, "the line came after %.1f s", at);
#ifdef _WIN32
    CHECK(logged("it waits in "), "the log does not say in which module the thread waits");
#endif
    CHECK(worst < 50, "a call waited %.1f ms for SDL: %s", worst, worst_in);
    CHECK(UNTIL(pads_now() == 1, 3000), "the pad is not there after the hang");
}

// A device change makes SDL wait inside its update: the last state holds for a second, then the pad counts as let go,
// and it is back when SDL is.
static void hot_plug(void) {
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    fake[DS5].button[SDL_GAMEPAD_BUTTON_EAST] = 1;
    CHECK(UNTIL(buttons_of(0) >> B_A & 1, 1000), "the button is not there");
    worst = 0;
    block_ms[AT_UPDATE] = 2200;
    UNTIL(!block_ms[AT_UPDATE], 1000);
    uint64_t t0 = plat_now_ns(), last = 0;
    int held_early = 1, held_late = 0;
    while ((last = plat_now_ns() - t0) < 2000000000ull) {
        int held = every_call() >> B_A & 1;
        if (last < 800000000ull) held_early &= held;
        if (last > 1200000000ull) held_late |= held;
        plat_sleep_ms(4);
    }
    CHECK(worst < 50, "a call waited %.1f ms for SDL: %s", worst, worst_in);
    CHECK(held_early, "a short wait of SDL let the button go");
    CHECK(!held_late, "the button is still held after more than a second without news of the pad");
    CHECK(UNTIL(buttons_of(0) >> B_A & 1, 1000), "the button is not back");
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

static int by_ms(const void *a, const void *b) {
    return (*(const double *)a > *(const double *)b) - (*(const double *)a < *(const double *)b);
}
static void breathe(void) { for (uint64_t t = plat_now_ns(); plat_now_ns() - t < 30000;) plat_pause(); }
// How old a pad's state is when the game reads it, and how long a rumble takes to reach SDL.
static void latency(void) {
    enum { N = 150 };
    static double press[N], shake[N];
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    for (int i = 0; i < N; i++) {
        fake[DS5].button[SDL_GAMEPAD_BUTTON_EAST] = !(i & 1);
        uint64_t t = plat_now_ns();
        while ((int)(buttons_of(0) >> B_A & 1) == (i & 1) && plat_now_ns() - t < 100000000ull) breathe();
        press[i] = (double)(plat_now_ns() - t) / 1e6;
        int before = fake[DS5].rumbles;
        t = plat_now_ns();
        input_rumble_player(0, (uint16_t)(1000 + i), 1, 250);
        while (fake[DS5].rumbles == before && plat_now_ns() - t < 100000000ull) breathe();
        shake[i] = (double)(plat_now_ns() - t) / 1e6;
        CHECK(fake[DS5].low == 1000 + i, "another rumble arrived");
        plat_sleep_ns(700000 + (uint64_t)(i % 13) * 110000);   // not in step with the pad thread
    }
    qsort(press, N, sizeof *press, by_ms);
    qsort(shake, N, sizeof *shake, by_ms);
    printf("a button: median %.2f ms, nine in ten %.2f, slowest %.2f; rumble: %.2f, %.2f, %.2f\n", press[N / 2],
           press[N * 9 / 10], press[N - 1], shake[N / 2], shake[N * 9 / 10], shake[N - 1]);
    CHECK(press[N / 2] < 2 && press[N * 9 / 10] < 4, "the pad's state is older than a millisecond or two");
    CHECK(shake[N / 2] < 2 && shake[N * 9 / 10] < 4, "rumble waits longer than a millisecond or two");
}

// Rumble never waits, the newest value wins, a stop is never lost, and one that is over is not played late.
static void rumble(void) {
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    CHECK(input_rumble_player(0, 5000, 6000, 250) == 1, "no gamepad took the rumble");
    CHECK(UNTIL(fake[DS5].low == 5000 && fake[DS5].high == 6000 && fake[DS5].rumble_ms, 500), "it did not arrive");
    CHECK(input_rumble_player(1, 1, 1, 250) == 0, "player 2 has no pad to rumble");
    block_ms[AT_RUMBLE] = 700;
    worst = 0;
    input_rumble_player(0, 7000, 7000, 250);
    UNTIL(!block_ms[AT_RUMBLE], 500);
    for (int i = 0; i < 100; i++) {   // 200 ms of the game's stream: the last value is over when the driver is done
        TIMED(input_rumble_player(0, (uint16_t)(8000 + i), 1, 250));
        plat_sleep_ns(2000000);
    }
    CHECK(worst < 50, "a rumble waited %.1f ms for the driver", worst);
    plat_sleep_ms(900);
    CHECK(fake[DS5].low == 0 && fake[DS5].high == 0, "a rumble that was over is played late (%d)", fake[DS5].low);
    input_rumble_player(0, 9000, 9000, 250);
    input_rumble_player(0, 0, 0, 0);
    CHECK(UNTIL(fake[DS5].low == 0 && fake[DS5].high == 0, 500), "the stop is lost");
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

// A DualSense's coils by cable: only when the player wants them, when its sound card comes, each hand its own notes; the
// plain rumble is off meanwhile and goes on when they end.
static void haptics_cable(void) {
    fake[DS5].bus = 3;
    plug(DS5), plug(XBOX);
    CHECK(UNTIL(pads_now() == 2, 3000), "no pad");
    cfg_set("TOTK_PLAYER1_DEVICE", "auto");
    card.there = 1;
    plat_sleep_ms(1200);
    CHECK(!streams && !logged("haptics"), "haptics nobody turned on");
    card.there = 0;
    input_rumble_player(0, 5000, 6000, 250);
    CHECK(UNTIL(fake[DS5].low == 5000, 500), "the plain rumble");
    cfg_set("TOTK_DUALSENSE_HAPTICS", "1");
    CHECK(UNTIL(logged("no haptics (its sound card is not there), plain rumble"), 3000), "nothing said of the sound card");
    input_rumble_player(0, 5100, 6000, 250);
    CHECK(UNTIL(fake[DS5].low == 5100, 500), "no plain rumble while the sound card is not there yet");
    plat_sleep_ms(2200);
    CHECK(logged("no haptics") == 1, "the same said again");
    card.there = 1;   // Windows makes it a moment after the gamepad
    CHECK(UNTIL(logged("haptics on (its sound card)"), 4000), "no haptics");
    CHECK(streams == 1 && !fake[DS5].low && !fake[DS5].high, "the plain rumble holds the coils");
    int before = fake[DS5].rumbles;
    CHECK(input_rumble_player(0, 7000, 7000, 250) == 1, "a gamepad with haptics counts as one that rumbles");
    input_haptics_player(0, 0, 0.25f, 160, 0, 320);
    const float *c = coils(100);
    CHECK(c[2] > 0.38f && c[2] < 0.48f && c[3] == 0 && c[0] == 0 && c[1] == 0, "the left hand alone: %.2f %.2f %.2f %.2f",
          (double)c[0], (double)c[1], (double)c[2], (double)c[3]);
    input_haptics_player(1, 1, 1, 160, 0, 320);
    CHECK(coils(100)[3] == 0, "the other player's notes");
    coils(300);
    CHECK(coils(50)[2] < 0.001f, "a game that says nothing any more: silence after a quarter of a second");
    cfg_set("TOTK_RUMBLE_STRENGTH", "65");   // half of the usual 130
    input_haptics_player(0, 1, 1, 160, 0, 320);
    c = coils(100);
    CHECK(c[3] > 0.38f && c[3] < 0.41f, "half the strength: %.2f", (double)c[3]);
    cfg_set("TOTK_RUMBLE_STRENGTH", "130");
    CHECK(fake[DS5].rumbles == before, "the plain rumble beside the haptics");
    CHECK(input_rumble_preview() && coils(50)[2] > 0.3f, "the menu's try");
    cfg_set("TOTK_DUALSENSE_HAPTICS", "0");
    CHECK(UNTIL(!streams, 3000) && logged("no haptics (turned off)"), "still on");
    input_rumble_player(0, 5200, 6000, 250);
    CHECK(UNTIL(fake[DS5].low == 5200, 500), "no plain rumble after them");
    cfg_set("TOTK_DUALSENSE_HAPTICS", "1");
    CHECK(UNTIL(streams == 1, 2500), "not on again at once");
    unplug(DS5, "gone"), card.there = 0;
    CHECK(UNTIL(!streams && pads_now() == 1, 3000), "its sound stream outlives the controller");
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

// By Bluetooth: a report every 10.7 ms while something plays and 2 s more, and the plain rumble when the controller takes none.
static void haptics_bluetooth(void) {
    cfg_set("TOTK_DUALSENSE_HAPTICS", "1");
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    CHECK(UNTIL(logged("haptics on (Bluetooth)"), 4000) && handles == 1, "no haptics");
    plat_sleep_ms(300);
    CHECK(!reports, "%d reports of silence", reports);
    uint64_t t = plat_now_ns();
    while (plat_now_ns() - t < 1000000000ull) input_haptics_player(0, 0, 0.5f, 80, 0.2f, 200), plat_sleep_ns(16000000);
    int n = reports;
    CHECK(n > 80 && n < 97, "%d reports in a second, 94 are due", n);   // never more: the controller plays at its own pace
    uint32_t crc = ds_bt_crc(last_report, 138);
    CHECK(last_report[0] == 0x32 && !memcmp(&crc, last_report + 138, 4), "not a report the controller takes");
    plat_sleep_ms(2600);
    n = reports;
    plat_sleep_ms(300);
    CHECK(reports == n, "the radio never rests");
    refuse = 1;
    for (int i = 0; i < 40; i++) input_haptics_player(0, 0, 0.5f, 80, 0.2f, 200), plat_sleep_ms(20);
    CHECK(UNTIL(logged("no haptics (the controller stopped taking them), plain rumble") && !handles, 3000), "nobody noticed");
    input_rumble_player(0, 5000, 6000, 250);
    CHECK(UNTIL(fake[DS5].low == 5000, 500), "no plain rumble then");
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

// The sensors run only while the game wants motion and the player has it on.
static void motion(void) {
    static MotionState s[16];
    plug(DS5), plug(PRO);
    CHECK(UNTIL(pads_now() == 2, 3000), "no pads");
    plat_sleep_ms(60);
    CHECK(!fake[DS5].sensor_calls, "the sensors are on before the game asked for them");
    cfg_set("TOTK_MOTION", "0");
    input_motion_start();
    plat_sleep_ms(100);
    CHECK(!fake[DS5].sensor_on[0] && !fake[DS5].sensor_on[1], "motion = 0 leaves the sensors on");
    CHECK(!motion_read(input_motion_player(0), s, 16, plat_now_ns()), "motion = 0 and samples");
    cfg_set("TOTK_MOTION", "1");
    CHECK(UNTIL(motion_read(input_motion_player(0), s, 16, plat_now_ns()) == 16, 1000), "no samples");
    CHECK(UNTIL(motion_read(input_motion_player(1), s, 16, plat_now_ns()) == 16, 1000), "no samples of player 2");
    CHECK(fake[DS5].sensor_on[0] && fake[DS5].sensor_on[1] && fake[PRO].sensor_on[0], "the sensors are not on");
    CHECK(s[0].acc[2] < -0.99f, "gravity %.2f", s[0].acc[2]);
    int64_t from = s[0].sampling;
    uint64_t t0 = plat_now_ns();
    plat_sleep_ms(500);
    motion_read(input_motion_player(1), s, 1, plat_now_ns());
    double hz = (double)(s[0].sampling - from) * 1e9 / (double)(plat_now_ns() - t0);
    CHECK(hz > 150 && hz < 270, "%.0f samples a second, not about 250", hz);
    cfg_set("TOTK_MOTION", "0");
    CHECK(UNTIL(!fake[DS5].sensor_on[0] && !fake[DS5].sensor_on[1] && !fake[PRO].sensor_on[1], 500), "still on");
    CHECK(UNTIL(!motion_read(input_motion_player(0), s, 1, plat_now_ns()), 500), "samples after it was turned off");
    // turning them on waits for the pad (a Switch controller gets several commands): nobody else does
    block_ms[AT_SENSOR] = 700;
    cfg_set("TOTK_MOTION", "1");
    UNTIL(!block_ms[AT_SENSOR], 500);
    worst = 0;
    for (int i = 0; i < 50; i++) every_call(), plat_sleep_ms(4);
    CHECK(worst < 50, "a call waited %.1f ms for the sensors: %s", worst, worst_in);
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

// Two players on Automatic: a pad that drops leaves its place empty, and gets it back.
static void players(void) {
    plug(DS5), plug(PRO);
    PLAYER(DS5, 0);
    PLAYER(PRO, 1);
    // One player: the other pad takes over at once, and gives the place back unless it was used meanwhile.
    unplug(DS5, "");
    PLAYER(PRO, 0);
    plug(DS5);
    PLAYER(DS5, 0);
    PLAYER(PRO, 1);
    unplug(DS5, "");
    PLAYER(PRO, 0);
    fake[PRO].button[SDL_GAMEPAD_BUTTON_EAST] = 1;
    CHECK(UNTIL(buttons_of(0) >> B_A & 1, 500), "the pad that took over does not play");
    fake[PRO].button[SDL_GAMEPAD_BUTTON_EAST] = 0;
    UNTIL(!buttons_of(0), 500);
    plug(DS5);
    PLAYER(DS5, 1);
    PLAYER(PRO, 0);
    // Two players: whoever drops, the other keeps playing as before.
    input_game_players(2);
    unplug(PRO, "");
    PLAYER(PRO, -2);
    PLAYER(DS5, 1);
    CHECK(input_player_connected(1), "player 2 lost the controller too");
    plat_sleep_ms(100);
    PLAYER(DS5, 1);
    plug(PRO);
    PLAYER(PRO, 0);
    PLAYER(DS5, 1);
    unplug(DS5, "");
    PLAYER(DS5, -2);
    PLAYER(PRO, 0);
    // another pad takes the empty place; the one that comes back is not needed then, once the other was used
    plug(XBOX);
    PLAYER(XBOX, 1);
    fake[XBOX].button[SDL_GAMEPAD_BUTTON_SOUTH] = 1;
    CHECK(UNTIL(buttons_of(1) >> B_B & 1, 500), "the new pad does not play");
    fake[XBOX].button[SDL_GAMEPAD_BUTTON_SOUTH] = 0;
    UNTIL(!buttons_of(1), 500);
    plug(DS5);
    PLAYER(DS5, -1);
    PLAYER(XBOX, 1);
    // player 1's pad drops, player 2 leaves the game: the pad that is there takes over
    unplug(PRO, "");
    PLAYER(PRO, -2);
    plat_sleep_ms(50);
    CHECK(player_of(XBOX) == 1, "player 2's pad moved with player 2 still there");
    input_game_players(1);
    CHECK(UNTIL(player_of(XBOX) == 0 || player_of(DS5) == 0, 3000), "nobody took over");
    CHECK(!foreign, "%d SDL calls from another thread", foreign);
}

// Two pads of one model with player 2 on "none": the second one, there all along, only stands in for the one that
// drops. With serial numbers, without them (Xbox pads) and with ones of zeros alone, which are none; then player 1's
// by hand.
static void twins(void) {
    static const struct { const char *first, *second; int by_hand; } t[] = {
        {"bb-01", "bb-02", 0}, {"", "", 0}, {"00-00-00", "00-00-00", 0}, {"bb-01", "bb-02", 1}, {"", "", 1}};
    for (size_t i = 0; i < sizeof t / sizeof *t; i++) {
        printf("serial numbers \"%s\" and \"%s\"%s\n", t[i].first, t[i].second, t[i].by_hand ? ", by hand" : "");
        fake[PRO].serial = t[i].first, fake[PRO_B].serial = t[i].second;
        cfg_set("TOTK_PLAYER1_DEVICE", "auto");
        cfg_set("TOTK_PLAYER2_DEVICE", "none");
        plug(PRO);
        PLAYER(PRO, 0);
        plug(PRO_B);
        PLAYER(PRO_B, -1);
        if (t[i].by_hand) {
            char v[64];
            plat_mutex_lock(&lock); pad_value(0, v, sizeof v); plat_mutex_unlock(&lock);
            cfg_set("TOTK_PLAYER1_DEVICE", v);
        }
        int before = failures;
        for (int again = 0; again < 2 && failures == before; again++) {
            unplug(PRO, "");
            PLAYER(PRO_B, 0);
            plug(PRO);
            PLAYER(PRO, 0);
        }
        CHECK(player_of(PRO_B) == -1 || failures > before, "both play");
        unplug(PRO, "");   // the player goes on with the other one: it stays theirs
        PLAYER(PRO_B, 0);
        fake[PRO_B].button[SDL_GAMEPAD_BUTTON_EAST] = 1;
        CHECK(UNTIL(buttons_of(0) >> B_A & 1, 500), "the pad that stood in does not play");
        fake[PRO_B].button[SDL_GAMEPAD_BUTTON_EAST] = 0;
        UNTIL(!buttons_of(0), 500);
        plug(PRO);
        PLAYER(PRO, -1);
        PLAYER(PRO_B, 0);
        unplug(PRO, ""), unplug(PRO_B, "");
        CHECK(UNTIL(pads_now() == 0, 3000), "still connected");
        cfg_set("TOTK_PLAYER2_DEVICE", "keyboard");   // a device chosen anew: the next round starts without a lost pad
        pads_now();
    }
    // The second one connects only while the first is gone: its serial number says that it is not the first.
    fake[PRO].serial = "bb-01", fake[PRO_B].serial = "bb-02";
    cfg_set("TOTK_PLAYER1_DEVICE", "auto");
    cfg_set("TOTK_PLAYER2_DEVICE", "none");
    plug(PRO);
    PLAYER(PRO, 0);
    unplug(PRO, "");
    PLAYER(PRO, -2);
    plug(PRO_B);
    PLAYER(PRO_B, 0);
    plug(PRO);
    PLAYER(PRO, 0);
    PLAYER(PRO_B, -1);
}

// Two pads of one model, each player's chosen by hand (pad:<GUID>:0 and :1), and a pad chosen on its cable that comes
// back over Bluetooth: SDL's GUID has the connection in it.
static void by_hand(void) {
    char v[64];
    plug(PRO), plug(PRO_B);
    PLAYER(PRO, 0);
    PLAYER(PRO_B, 1);
    plat_mutex_lock(&lock); pad_value(0, v, sizeof v); plat_mutex_unlock(&lock);
    cfg_set("TOTK_PLAYER1_DEVICE", v);
    plat_mutex_lock(&lock); pad_value(1, v, sizeof v); plat_mutex_unlock(&lock);
    cfg_set("TOTK_PLAYER2_DEVICE", v);
    PLAYER(PRO, 0);
    PLAYER(PRO_B, 1);
    input_game_players(2);
    unplug(PRO, "");
    PLAYER(PRO, -2);
    PLAYER(PRO_B, 1);
    plug(PRO);
    PLAYER(PRO, 0);
    PLAYER(PRO_B, 1);
    unplug(PRO, ""), unplug(PRO_B, "");   // both, and back in the other order
    PLAYER(PRO_B, -2);
    PLAYER(PRO, -2);
    plug(PRO_B);
    PLAYER(PRO_B, 1);
    plug(PRO);
    PLAYER(PRO, 0);
    PLAYER(PRO_B, 1);
    input_game_players(1);   // one player goes on: with the gamepad in their hands, not the one connected first
    plat_sleep_ms(50);
    PLAYER(PRO, 0);
    PLAYER(PRO_B, 1);
    unplug(PRO, ""), unplug(PRO_B, "");
    CHECK(UNTIL(pads_now() == 0, 3000), "still connected");
    // the player chooses anew while the game runs: nothing of before counts
    cfg_set("TOTK_PLAYER1_DEVICE", "auto");
    fake[DS5].bus = 3;
    plug(DS5);
    PLAYER(DS5, 0);
    plat_mutex_lock(&lock); pad_value(0, v, sizeof v); plat_mutex_unlock(&lock);
    CHECK(!strncmp(v, "pad:03", 6), "the cable's value %s", v);
    cfg_set("TOTK_PLAYER1_DEVICE", "keyboard");
    cfg_set("TOTK_PLAYER2_DEVICE", v);
    PLAYER(DS5, 1);
    unplug(DS5, "");
    PLAYER(DS5, -2);
    cfg_set("TOTK_PLAYER1_DEVICE", "none");    // a change of the settings: only the saved value names the pad now
    fake[DS5].bus = 5;
    plug(DS5);
    PLAYER(DS5, 1);
}

// Whose buttons a pad has: SDL's types 7 to 11 are Nintendo's, 12 is a Steam Deck's or a Steam Controller's.
static void family(void) {
    static const struct { int type, family, bottom; } t[] = {
        {0, PAD_FAMILY_GENERIC, 1}, {1, PAD_FAMILY_GENERIC, 1}, {2, PAD_FAMILY_XBOX, 1}, {3, PAD_FAMILY_XBOX, 1},
        {4, PAD_FAMILY_PLAYSTATION, 1}, {5, PAD_FAMILY_PLAYSTATION, 1}, {6, PAD_FAMILY_PLAYSTATION, 1},
        {7, PAD_FAMILY_NINTENDO, 0}, {8, PAD_FAMILY_NINTENDO, 0}, {9, PAD_FAMILY_NINTENDO, 0},
        {10, PAD_FAMILY_NINTENDO, 0}, {11, PAD_FAMILY_NINTENDO, 0}, {12, PAD_FAMILY_XBOX, 1},
        {13, PAD_FAMILY_GENERIC, 1}};
    for (size_t i = 0; i < sizeof t / sizeof *t; i++) {
        InputPadInfo p[8];
        fake[DECK].type = t[i].type;
        plug(DECK);
        CHECK(UNTIL(input_pads(p, 8) == 1, 3000), "no pad");
        buttons_of(0);
        CHECK(p[0].family == t[i].family, "SDL's type %d is family %d, not %d", t[i].type, p[0].family, t[i].family);
        CHECK(input_confirm_bottom() == t[i].bottom, "SDL's type %d confirms on the %s button", t[i].type,
              t[i].bottom ? "right" : "bottom");
        printf("type %2d: family %d\n", t[i].type, p[0].family);
        unplug(DECK, "");
        CHECK(UNTIL(pads_now() == 0, 3000), "still connected");
    }
}

// The log of a pad that goes and comes back (GitHub #153): name, type, connection and SDL's reason.
static void in_the_log(void) {
    plug(PRO);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    CHECK(logged("input: gamepad \"Nintendo Switch Pro Controller\" connected (switchpro, Bluetooth") == 1,
          "the first line");
    unplug(PRO, "hid_read_timeout: unexpected poll error (device disconnected)");
    uint64_t t0 = plat_now_ns();
    CHECK(UNTIL(logged("input: gamepad \"Nintendo Switch Pro Controller\" disconnected (switchpro, Bluetooth"), 400),
          "no line when it goes");
    printf("the line came after %.0f ms\n", (double)(plat_now_ns() - t0) / 1e6);
    CHECK(logged("unexpected poll error"), "SDL's reason is not in the log");
    CHECK(UNTIL(logged("player 1: keyboard and mouse; player 2: nothing"), 500), "who plays now is not in the log");
    plug(PRO);
    CHECK(UNTIL(logged("input: gamepad \"Nintendo Switch Pro Controller\" connected (switchpro, Bluetooth") == 2, 3000),
          "no line when it comes back");
    CHECK(UNTIL(logged("player 1: keyboard and mouse + \"Nintendo Switch Pro Controller\"") == 2, 500),
          "not player 1's again");
    CHECK(!logged("bb-01"), "the serial number is in the log");
    unplug(PRO, NULL);
    CHECK(UNTIL(logged("disconnected (switchpro") == 2, 1500), "no line without a reason");
}

// The press a waiting cell binds, and what was held before it.
static void capture(void) {
    int id = 0;
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    fake[DS5].button[SDL_GAMEPAD_BUTTON_EAST] = 1;
    plat_sleep_ms(30);
    CHECK(input_capture(1, &id) == INPUT_CAPTURE_NONE, "the reset binds");
    plat_sleep_ms(30);
    CHECK(input_capture(0, &id) == INPUT_CAPTURE_NONE, "a button held since before binds");
    fake[DS5].button[SDL_GAMEPAD_BUTTON_NORTH] = 1;
    CHECK(UNTIL(input_capture(0, &id) == INPUT_CAPTURE_PAD, 500) && id == PAD_NORTH, "the press is not taken (%d)", id);
    // the game's window goes behind another one: the pad is nobody's here, and what was held then stays out
    fake[DS5].button[SDL_GAMEPAD_BUTTON_NORTH] = 0;
    CHECK(UNTIL(buttons_of(0) >> B_A & 1, 500), "the button is not there");
    front = 0, focus_epoch++;
    CHECK(!buttons_of(0), "a pad plays behind another window");
    front = 1, focus_epoch++;
    CHECK(!buttons_of(0), "a button held outside plays when the window is back");
    fake[DS5].button[SDL_GAMEPAD_BUTTON_EAST] = 0;
    plat_sleep_ms(30);
    buttons_of(0);
    fake[DS5].button[SDL_GAMEPAD_BUTTON_EAST] = 1;
    CHECK(UNTIL(buttons_of(0) >> B_A & 1, 500), "the next press is lost");
}

// exit() while SDL hangs: the process ends all the same (the script measures it).
static void leave_hung(void) {
    bridge_there = true;
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
    block_ms[AT_UPDATE] = 30000;
    UNTIL(!block_ms[AT_UPDATE], 1000);
}
// ... and when it does not hang, the Bluetooth controller is given back.
static void say_stopped(void) {
    printf("the Bluetooth helper was %s\n", bridge_stopped ? "stopped" : "left alone"); fflush(stdout);
}
static void leave_well(void) {
    atexit(say_stopped);   // runs after input.c's own handler, which is registered later
    bridge_there = true;
    plug(DS5);
    CHECK(UNTIL(pads_now() == 1, 3000), "no pad");
}

// For test_controls_mirror.py, which gives the launcher's controls.ts the same: "<player 1's device> <player 2's>
// <GUID>..." a line in, "<the keyboard's player> <each pad's>..." a line out; then every SDL type's family.
static void mirror(void) {
#ifndef OLD_INPUT
    char line[1024];
    state = 1;   // no thread and no SDL: the list is the line's
    while (fgets(line, sizeof line, stdin)) {
        const char *word = strtok(line, " \n");
        if (!word) continue;
        cfg_set("TOTK_PLAYER1_DEVICE", word);
        cfg_set("TOTK_PLAYER2_DEVICE", strtok(NULL, " \n"));
        plat_mutex_lock(&lock);
        for (npads = 0; npads < MAX_PADS && (word = strtok(NULL, " \n")); npads++) {
            pads[npads] = (Pad){.place = -1, .layout = 0};
            snprintf(pads[npads].guid, sizeof pads[npads].guid, "%s", word);
        }
        pads_version++;
        assign();
        printf("> %d", kb_owner);
        for (int i = 0; i < npads; i++) printf(" %d", pad_owner[i]);
        printf("\n");
        plat_mutex_unlock(&lock);
    }
    for (int t = 0; t <= 13; t++) {
        Pad p = {.type = t, .labels = {PAD_LABEL_A, PAD_LABEL_B, PAD_LABEL_X, PAD_LABEL_Y}};
#ifdef BINDS_PAGE_FAMILY
        printf("type %d %d %d\n", t, pad_family(&p), pad_family_of_type(t));
#else
        printf("type %d %d\n", t, pad_family(&p));
#endif
    }
#endif
}

int main(int argc, char **argv) {
    static const struct { const char *name; void (*run)(void); } cases[] = {{"mirror", mirror},
        {"hung", hung}, {"hot-plug", hot_plug}, {"latency", latency}, {"rumble", rumble},
        {"haptics-cable", haptics_cable}, {"haptics-bluetooth", haptics_bluetooth}, {"motion", motion},
        {"players", players}, {"twins", twins}, {"by-hand", by_hand}, {"family", family}, {"log", in_the_log},
        {"capture", capture},
        {"exit-hung", leave_hung}, {"exit", leave_well}};
    const char *name = argc > 1 ? argv[1] : "";
    setvbuf(stdout, NULL, _IONBF, 0);
    cfg_init();
    kinds();
    if (!strcmp(name, "start-init")) start_blocked(AT_INIT, "SDL");
    else if (!strcmp(name, "start-bridge")) start_blocked(AT_BRIDGE, "the Bluetooth helper's start");
    else if (!strcmp(name, "start-list")) start_blocked(AT_LIST, "the search for gamepads");
    else if (!strcmp(name, "start-open")) start_blocked(AT_OPEN, "opening \"DualSense Wireless Controller\"");
    else {
        size_t i = 0;
        while (i < sizeof cases / sizeof *cases && strcmp(name, cases[i].name)) i++;
        if (i == sizeof cases / sizeof *cases) { printf("no case %s\n", name); return 2; }
        cases[i].run();
    }
    printf(failures ? "%d checks failed\n" : "every check held\n", failures);
    exit(failures ? 1 : 0);
}
