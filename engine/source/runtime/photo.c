// Photo mode (Age of Decomp, GitHub #192, asked by tomiii511): a camera the player flies, with the game standing still, a
// picture further, or running on.
//
// The camera: every camera of the game's world goes through main+1e93c4c, which builds the matrices of a scene view (one
// of two at +0x20 of the 0x4c0 bytes each player has at [[main+284e590]]+0x18b6480) from its eye at +0x10 and the point it looks at,
// +0x20. The set aod_photo (recomp/patches-hwaoi196608-display.txt) gives it the two at page +0xe00 instead, so the
// picture, what is in view, the units' names and the sound all follow. The set is off until the mode is on, and then the
// game's own code runs.
//
// Standing still: the length of an update in 60 Hz ticks (frame_rate.c), which is what 90 and 120 FPS are made of, becomes
// next to nothing; the game goes on making pictures. A picture further is one update of a whole tick.
//
// The controls are the player's own: they come as the game would get them, so the keys and buttons bound to moving, to the
// camera and to A, B, X, Y, L, R, ZL and ZR work here too, on any keyboard layout.
#include <math.h>
#include <string.h>

#include "cfg.h"
#include "host.h"
#include "input.h"
#include "input_map.h"
#include "photo.h"
#include "platform/platform.h"
#include "ui/menu.h"

#define PAGE_AT 0xe00            // {eye x y z 1, look-at x y z 1}, then a u64 the set writes each time it is used
#define VIEWS 0x18b6480u
#define STILL 0.00001f           // ticks an update while the game stands still: 0.001 crept, 13 units in 5 s
#define SPEED 900.0f             // units a second at 100 %; a character runs about 1,350
#define TURN 2.0f                // radians a second with the stick all the way over
enum { SPEED_MIN = 10, SPEED_MAX = 1000, VIEW_MIN = 20, VIEW_MAX = 200 };

static struct {
    float eye[3], yaw, pitch, far;
    int speed, view, paused, hints, step;
    uint64_t at_ns, held, held_ns, used_ns;
} P;
static volatile int32_t on;      // 1, or ASKING while it is not known yet whether a camera is there
enum { ASKING = 2 };
#define GONE_NS 1000000000ull    // no camera for so long (a loading picture, the map): the mode ends by itself

static int set_of(void) {
    static int set = -2;
    if (set == -2) set = rt_patch_set("aod_photo");
    return set;
}

// The first player's view, as the game has it now.
static int view_read(float eye[4], float at[4]) {
    const RtLoaded *game = ldr_module(0);
    uint64_t root, big, views[2];
    return game && plat_mem_read(game->base + 0x284e590, &root, 8) && plat_mem_read(root, &big, 8) &&
           plat_mem_read(big + VIEWS, views, sizeof views) && views[0] && views[1] &&
           plat_mem_read(views[0] + 0x30, eye, 16) && plat_mem_read(views[0] + 0x40, at, 16);
}

static int view_sane(const float eye[4], const float at[4]) {
    float d = 0;
    for (int i = 0; i < 3; i++) {
        if (!(fabsf(eye[i]) < 1e7f) || !(fabsf(at[i]) < 1e7f)) return 0;
        d += (at[i] - eye[i]) * (at[i] - eye[i]);
    }
    return d > 1.0f;
}

int photo_on(void) { return on != 0; }
int photo_offered(void) {
    float eye[4], at[4];
    return set_of() >= 0 && frame_step_native_rate() && view_read(eye, at) && view_sane(eye, at);
}

static void camera_store(void) {
    float c = cosf(P.pitch), w[8] = {P.eye[0], P.eye[1], P.eye[2], 1, 0, 0, 0, 1};
    w[4] = P.eye[0] + sinf(P.yaw) * c * P.far;
    w[5] = P.eye[1] + sinf(P.pitch) * P.far;
    w[6] = P.eye[2] + cosf(P.yaw) * c * P.far;
    memcpy((uint8_t *)rt_patch_page() + PAGE_AT, w, sizeof w);
}

// Whether the set was used since the last time, which says that the game moves a camera: the view keeps its last values
// when a battle is over.
static int camera_used(void) {
    volatile uint64_t *mark = (volatile uint64_t *)((uint8_t *)rt_patch_page() + PAGE_AT + 32);
    return *mark && (*mark = 0, 1);
}

static void leave(const char *why) {
    plat_xchg32(&on, 0);
    rt_patch_switch(set_of(), 0);
    rt_patch_switch(rt_patch_set("aod_photo_hud"), 0);
    frame_step_hold(0);
    res_fov_photo(0);
    input_menu(0);   // the press that ended it stays here
    rt_log("photo: off%s", why);
}

static void nowhere(void) {
    rt_log("photo: no camera of the game's world to take over here");
    menu_notice(UI_MENU_PHOTO, UI_MENU_PHOTO_NOWHERE, 5);
}

void photo_toggle(void) {
    float eye[4], at[4];
    if (on) {
        leave("");
        return;
    }
    if (!photo_offered() || !view_read(eye, at)) {
        nowhere();
        return;
    }
    float d[3] = {at[0] - eye[0], at[1] - eye[1], at[2] - eye[2]}, flat = hypotf(d[0], d[2]);
    memset(&P, 0, sizeof P);
    memcpy(P.eye, eye, sizeof P.eye);
    P.far = hypotf(flat, d[1]);
    P.yaw = atan2f(d[0], d[2]);
    P.pitch = atan2f(d[1], flat);
    P.speed = 100;
    P.view = res_fov_set();   // as the player has it, so the first step goes on from there
    P.paused = P.hints = 1;
    P.held = ~0ull;   // nothing counts until it is released
    P.used_ns = plat_now_ns();
    camera_store();   // before the switch: the set reads it
    camera_used();
    rt_patch_switch(set_of(), 1);
    plat_xchg32(&on, ASKING);
}

int photo_key(void) {
    if (!on) {
        if (menu_is_open() || input_map_key_bound(KEY_F9)) return 0;
        if (!photo_offered()) return 0;
    }
    photo_toggle();
    return 1;
}

static int confirm_bottom(void) {
    static int set = -2;
    if (set == -2) set = rt_patch_set("hwaoi_confirm");
    return rt_patch_enabled(set);
}

static float axis(int32_t v) {   // the stick's middle does nothing, and a little is slow
    float x = (float)v / 32767.0f, a = fabsf(x);
    return a < 0.12f ? 0 : copysignf((a - 0.12f) / 0.88f * ((a - 0.12f) / 0.88f), x);
}

void photo_input(uint64_t b, int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    uint64_t now = plat_now_ns();
    float s = P.at_ns ? (float)(now - P.at_ns) * 1e-9f : 0;
    if (P.at_ns && s < 0.002f) return;   // the game asks for every kind of controller in turn
    P.at_ns = now;
    if (s > 0.1f) s = 0.1f;
    if (camera_used()) P.used_ns = now;
    else if (on == ASKING && now - P.used_ns > GONE_NS / 4) { leave(""); nowhere(); return; }
    else if (now - P.used_ns > GONE_NS) { leave(": the camera is gone"); return; }
    if (on == ASKING) {
        if (P.used_ns != now) return;
        rt_patch_switch(rt_patch_set("aod_photo_hud"), 1);
        frame_step_hold(STILL);
        plat_xchg32(&on, 1);
        rt_log("photo: on, from %.0f %.0f %.0f", P.eye[0], P.eye[1], P.eye[2]);
    }
    if (P.step && !--P.step) frame_step_hold(STILL);
    uint64_t pressed = b & ~P.held;
    if (b != P.held) P.held_ns = now;
    P.held = b;
#define TAP(x) (pressed >> (x) & 1)
#define HELD(x) (P.held >> (x) & 1)
    int other = confirm_bottom();        // the button that goes back in the menus is the one that leaves
    int again = 0;                       // L, R, up and down go on while they are held
    static uint64_t again_ns;
    if (now - P.held_ns > 350000000ull && now - again_ns > 60000000ull) again = 1, again_ns = now;
    if (TAP(other ? B_A : B_B)) { photo_toggle(); return; }
    if (TAP(other ? B_B : B_A)) P.paused = !P.paused, P.step = 0, frame_step_hold(P.paused ? STILL : 0);
    if (TAP(B_X) && P.paused) P.step = 1, frame_step_hold(1.0f);
    if (TAP(B_Y)) P.hints = !P.hints;
    if (TAP(B_L) || (again && HELD(B_L))) P.speed = P.speed * 4 / 5 > SPEED_MIN ? P.speed * 4 / 5 : SPEED_MIN;
    if (TAP(B_R) || (again && HELD(B_R))) P.speed = P.speed * 5 / 4 < SPEED_MAX ? P.speed * 5 / 4 + 1 : SPEED_MAX;
    int view = P.view;
    if (TAP(B_UP) || (again && HELD(B_UP))) view -= 5;
    if (TAP(B_DOWN) || (again && HELD(B_DOWN))) view += 5;
    view = view < VIEW_MIN ? VIEW_MIN : view > VIEW_MAX ? VIEW_MAX : view;
    if (view != P.view) res_fov_photo(P.view = view);

    float turn = TURN * s * (P.view < 100 ? (float)P.view / 100.0f : 1.0f);   // slower through a long lens
    P.yaw -= axis(rx) * turn;
    P.pitch += axis(ry) * turn;
    P.pitch = P.pitch > 1.5f ? 1.5f : P.pitch < -1.5f ? -1.5f : P.pitch;
    float go = SPEED * s * (float)P.speed / 100.0f, f = axis(ly) * go, r = axis(lx) * go, c = cosf(P.pitch);
    P.eye[0] += sinf(P.yaw) * c * f - cosf(P.yaw) * r;
    P.eye[1] += sinf(P.pitch) * f + (float)((int)HELD(B_ZR) - (int)HELD(B_ZL)) * go;
    P.eye[2] += cosf(P.yaw) * c * f + sinf(P.yaw) * r;
    camera_store();
}

int photo_hints(PhotoHints *h) {
    *h = (PhotoHints){P.hints, P.paused, P.speed, P.view, confirm_bottom()};
    return on == 1 && P.hints;
}
