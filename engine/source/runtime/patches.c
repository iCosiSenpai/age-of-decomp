// Code patch sets (recomp/patches.py, gen.py --patches). The generator lifts both the original and the replacement
// instructions of every patched site, and rt_patch_on[set] picks one when the site runs, so a set is switched at start
// without touching code, and also while the game runs (rt_patch_switch: the frame-limit setting of the menu). The sets,
// their environment switches and defaults, and the patch page come from the generated patches.h; without it (C
// generated without --patches) there are no sets and every site runs the original.
//
// The patch page is the first 4 KiB page after main's image, inside the module window memory.c reserved: replacement
// code reaches it with one adrp, as MacNativeGames' data page after main (games/totk/runtime/game_patches.c). Its
// layout belongs to the sets that use it (frame_rate.c: +0 the 30 Hz ratio, +4 the frame step in seconds, +8 the
// step in 60 Hz ticks).
// Probe modes never call rt_patches_init: every set stays off.
#include "cfg.h"
#include "platform/platform.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "host.h"
#include "game_target.h"
#include "hwaoi_display.h"
#include "hwaoi_rate.h"

#if __has_include("patches.h")
#include "patches.h"
#endif
#ifndef RT_PATCH_COUNT
#define RT_PATCH_COUNT 0
#endif

uint8_t rt_patch_on[RT_PATCH_COUNT > 0 ? RT_PATCH_COUNT : 1];   // read by the generated C at every patched site

#if RT_PATCH_COUNT
static const struct { const char *name, *env; int on; } sets[] = {
#define X(i, n, e, d) {#n, e, d},
    RT_PATCH_SETS(X)
#undef X
};
static void *page;
#endif

void rt_patches_init(void) {
#if RT_PATCH_COUNT
    if (!plat_mem_commit(RT_PATCH_PAGE, 0x1000))
        rt_fatal("patches: cannot commit the patch page at %#llx", RT_PATCH_PAGE);
    page = (void *)(uintptr_t)RT_PATCH_PAGE;
    char list[1024];   // 30 sets with their names: longer than 512 since 0.4.5, and the log cut the last ones off
    size_t n = 0;
    list[0] = 0;
    for (int i = 0; i < RT_PATCH_COUNT; i++) {
        const char *e = cfg_get(sets[i].env);
        int on = sets[i].on;
        // HWAoI: the native-display sets follow the 3D resolution when TOTK_NATIVE_1080 is unset (hwaoi_display.h).
        if (RT_TARGET_HWAOI && !strcmp(sets[i].env, "TOTK_NATIVE_1080"))
            on = hwaoi_native_wanted(NULL, cfg_value("TOTK_RENDER_SCALE"));
        // HWAoI: the rate sets are on unless a developer turns them off (TOTK_RATE_UNLOCK=0). Up to 0.4.5 a game started
        // at 30 or 60 went without: it slowed down with every picture the PC did not make in time (GitHub #155). At a
        // steady 60 they give what the game's own code gives (frame_rate.c).
        if (RT_TARGET_HWAOI && !strcmp(sets[i].env, "TOTK_RATE_UNLOCK")) on = 1;
        // a set with a row in the settings table takes its default from there; the generated default serves the rest
        rt_patch_on[i] = (uint8_t)(cfg_meta(sets[i].env) ? cfg_bool(sets[i].env) : e && *e ? strcmp(e, "0") != 0 : on);
    }
    // HWAoI, GitHub #189: how many times each material and all experience count, words of the page the two sets read.
    static const struct { const char *set, *env; int at; } times[] = {{"aod_cheat_materials", "TOTK_CHEAT_MATERIALS", 0x224},
                                                                      {"aod_cheat_exp", "TOTK_CHEAT_EXP", 0x228}};
    for (size_t k = 0; k < sizeof times / sizeof *times; k++) {
        int set = rt_patch_set(times[k].set);
        if (set < 0 || !rt_patch_on[set]) continue;
        uint32_t n_times = (uint32_t)cfg_int(times[k].env);
        if (!n_times || n_times > 10) n_times = 1;   // "on" by hand is no number
        memcpy((uint8_t *)page + times[k].at, &n_times, sizeof n_times);
    }
    // HWAoI: the 2D recorder's quads (set hwaoi_ui_quads), rectangles and lines (hwaoi_ui_shapes) are scaled for the
    // canvas of hwaoi_ui_canvas, the shared text texture is laid out in its units (hwaoi_ui_text, GitHub #23), and
    // the parked panes, the fade, the map's frame, the menus' background and what covers the map follow its width
    // (GitHub #104, #103, #139): they only make sense with it.
    int canvas = rt_patch_set("hwaoi_ui_canvas");
    static const char *const canvas_parts[] = {"hwaoi_ui_quads", "hwaoi_ui_shapes", "hwaoi_ui_text",
                                               "hwaoi_wide_parked", "hwaoi_wide_fade", "hwaoi_wide_frame",
                                               "hwaoi_wide_menu", "hwaoi_wide_cover", "hwaoi_wide_onscreen"};
    for (size_t k = 0; k < sizeof canvas_parts / sizeof *canvas_parts; k++) {
        int part = rt_patch_set(canvas_parts[k]);
        if (canvas >= 0 && part >= 0 && !rt_patch_on[canvas]) rt_patch_on[part] = 0;
    }
    for (int i = 0; i < RT_PATCH_COUNT; i++) {
        n += (size_t)snprintf(list + n, sizeof list - n, "%s%s %s", i ? ", " : "", sets[i].name,
                              rt_patch_on[i] ? "on" : "off");
        if (n >= sizeof list) n = sizeof list - 1;
    }
    rt_log("patches: %s (page %#llx)", list, RT_PATCH_PAGE);
#endif
}

int rt_patch_set(const char *name) {
#if RT_PATCH_COUNT
    for (int i = 0; i < RT_PATCH_COUNT; i++)
        if (!strcmp(sets[i].name, name)) return i;
#endif
    (void)name;
    return -1;
}

int rt_patch_enabled(int set) { return set >= 0 && set < RT_PATCH_COUNT && rt_patch_on[set]; }

void rt_patch_disable(int set) {
    if (set >= 0 && set < RT_PATCH_COUNT) rt_patch_on[set] = 0;
}

void rt_patch_switch(int set, int on) {
    if (set >= 0 && set < RT_PATCH_COUNT) __atomic_store_n(&rt_patch_on[set], (uint8_t)(on != 0), __ATOMIC_RELAXED);
}

void *rt_patch_page(void) {
#if RT_PATCH_COUNT
    return page;
#else
    return NULL;
#endif
}
