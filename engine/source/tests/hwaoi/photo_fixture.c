// runtime/photo.c with a game's memory made here, for test_photo.py. Commands on stdin, a line each, and the state after it:
//   eye <x> <y> <z> | at <x> <y> <z> (the game's camera) | key | toggle | bound <0|1> | menu <0|1>
//   confirm <0|1> (1: the bottom button confirms in the game's menus)
//   fov <percent> (the player's setting)
//   camera <0|1> (the game moves one) | told (how often the player was told that there is none)
//   in <ms> <buttons, hex> <lx> <ly> <rx> <ry> (an update's controls, so much later)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../../runtime/photo.c"

static _Alignas(8) uint8_t page[4096], *view;
static int sets[2], bound, menu, fov, bottom, fov_set = 100;
static float held;
static uint64_t now = 1000000000ull;
static RtLoaded game;
const RtLoaded *ldr_module(int i) { return i ? NULL : &game; }
int plat_mem_read(uint64_t at, void *out, size_t n) { return at > 0x10000 && (memcpy(out, (void *)(uintptr_t)at, n), 1); }
uint64_t plat_now_ns(void) { return now; }
int rt_patch_set(const char *name) { return !strcmp(name, "aod_photo") ? 0 : !strcmp(name, "aod_photo_hud") ? 1 : !strcmp(name, "hwaoi_confirm") ? 2 : -1; }
int rt_patch_enabled(int set) { return set == 2 ? bottom : sets[set]; }
void rt_patch_switch(int set, int on_) { sets[set] = on_; }
void *rt_patch_page(void) { return page; }
int frame_step_native_rate(void) { return 1; }
void frame_step_hold(float t) { held = t; }
void res_fov_photo(int pct) { fov = pct; }
int res_fov_set(void) { return fov_set; }
void input_menu(int open) { (void)open; }
int menu_is_open(void) { return menu; }
static int told, camera = 1;
void menu_notice(UiTextId head, UiTextId text, unsigned s) { (void)s; told += head == UI_MENU_PHOTO && text == UI_MENU_PHOTO_NOWHERE; }
int input_map_key_bound(int key) { return key == KEY_F9 && bound; }
void rt_log(const char *fmt, ...) { (void)fmt; }

int main(void) {
    char l[160], what[16];
    uint8_t *image = calloc(1, 0x284e600), *big = calloc(1, VIEWS + 64);
    uint64_t *root = calloc(1, 8);
    view = calloc(2, 0x4c0);
    game.base = (uint64_t)(uintptr_t)image;
    *root = (uint64_t)(uintptr_t)big;
    *(uint64_t *)(image + 0x284e590) = (uint64_t)(uintptr_t)root;
    ((uint64_t *)(big + VIEWS))[0] = (uint64_t)(uintptr_t)view;
    ((uint64_t *)(big + VIEWS))[1] = 2;
    while (fgets(l, sizeof l, stdin)) {
        float f[3] = {0};
        unsigned ms = 0, b = 0;
        int s[4] = {0};
        sscanf(l, "%15s %f %f %f", what, f, f + 1, f + 2);
        if (!strcmp(what, "eye")) memcpy(view + 0x30, f, sizeof f);
        else if (!strcmp(what, "at")) memcpy(view + 0x40, f, sizeof f);
        else if (!strcmp(what, "key")) printf("%d ", photo_key());
        else if (!strcmp(what, "toggle")) photo_toggle();
        else if (!strcmp(what, "bound")) bound = (int)f[0];
        else if (!strcmp(what, "menu")) menu = (int)f[0];
        else if (!strcmp(what, "confirm")) bottom = (int)f[0];
        else if (!strcmp(what, "fov")) fov_set = (int)f[0];
        else if (!strcmp(what, "camera")) camera = (int)f[0];
        else if (!strcmp(what, "told")) printf("%d ", told);
        else if (!strcmp(what, "in")) {
            if (camera && sets[0]) memcpy(page + PAGE_AT + 32, &root, sizeof root);   // the site, once an update
            sscanf(l, "%*s %u %x %d %d %d %d", &ms, &b, s, s + 1, s + 2, s + 3);
            now += ms * 1000000ull;
            photo_input(b, s[0], s[1], s[2], s[3]);
        }
        float w[8];
        PhotoHints h;
        memcpy(w, page + PAGE_AT, sizeof w);
        int hints = photo_hints(&h);
        printf("%d %d %d %g %d %d %d %d %.3f %.3f %.3f %.3f %.3f %.3f\n", photo_on(), sets[0], sets[1], held, fov, hints, h.speed, h.view,
               w[0], w[1], w[2], w[4], w[5], w[6]);
        fflush(stdout);
    }
    return 0;
}
