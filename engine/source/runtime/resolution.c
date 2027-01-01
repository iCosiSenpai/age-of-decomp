// Game resolution: the size the game composes its frame in (its output: canvas, UI and swapchain) and the size of its
// 3D scene, above the shipped 1920x1080 and 1600x900. The game does the rendering itself, as with the community
// resolution mods (UltraCam, Visual Fixes): the patch sets output and scene (recomp/patches-v121.txt,
// patches-v143.txt; MacNativeGames games/totk/runtime/game_patches.c and game_patches_v143.c, MIT, Copyright (c) 2026
// MacNativeGames contributors) make the game read both sizes from the patch page, and the texture heap that holds the
// output- and scene-sized render targets grows with them.
//
// Settings, read at start: TOTK_OUTPUT_RES = <w>x<h> (default 1920x1080, the game's own), TOTK_RENDER_SCALE = the
// scene's size relative to the output: "game" (default, 5/6, the game's 1600x900 at 1080p) or a percentage; above 100
// the game supersamples its scene, which smooths edges (anti-aliasing) at the cost of GPU time. The game's own final
// pass (FSR 1 EASU) scales the scene to the output; the present scales the output to the window (vk_fsr.c).
//
// Patch page: +16 the scene size {w, h} as floats, +32 the output size and +48 the swapchain size as {w, h} in one
// 64-bit word, +40 the renderer (1.2.1) or display configuration (1.4.3) the patched code stores there.
// +56 the camera's aspect ratio as a float when the output is not 16:9 (set aspect), +60 the field-of-view factor
// (set fov, res_fov_live).
// 1.4.3 scales the scene it reads by output width / 1920 (a 2560x1440 output renders its 1600x900 scene at 2128x1200;
// MacNativeGames measured the same), so its page holds the wanted size divided by that factor and the game's 5/6 needs
// no scene patch. 1.2.1 renders the size it reads (1600x900 on a 2560x1440 output): its page holds the wanted size, and
// the scene set is on whenever the output differs from 1920x1080.
//
// Heap: agl's DynamicTextureAllocator is one fixed heap, "DynamicTextureAllocatorMem" in
// System/HeapSize/Product.Nin_NX_NVN.HeapDef.byml.zs (113664 KiB, carved from "Graphics", 201728 KiB). At 2560x1440
// the shipped size runs out at the title screen. Both heaps grow by the same amount: the shipped size times the output's
// pixel ratio above 1920x1080 plus the scene's above 1600x900 (MacNativeGames' measurement: a 3440x1440 canvas with a
// 4620x1935 scene crashed at +258 MiB and loaded at +400 MiB; this formula gives +750 MiB there). romfs.c serves the
// rewritten table (res_heapdef_build) in place of the original; memory.c adds the amount to the application pool, so
// no other heap shrinks. Without the rewritten table (a RomFS that lacks it, a format this code does not know) the
// patch sets stay off and the game keeps its own sizes.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <zstd.h>

#include "cfg.h"
#include "game_target.h"
#include "host.h"
#include "hwaoi_display.h"
#include "vk_dlss.h"
#include "vk_ffx.h"
#include "vk_ffx_fetch.h"
#include "platform/platform.h"

#define BASE_W 1920
#define BASE_H 1080
#define SCENE_W 1600
#define SCENE_H 900
#define DTA_KIB 113664u      // DynamicTextureAllocatorMem, shipped
#define SCENE_MAX 4096       // per side, as MacNativeGames' TOTK_RENDER_RES

static struct {
    int decided;
    unsigned ow, oh, sw, sh;   // output and scene
    int scene_set;             // the scene differs from the game's 5/6 of the output
    int heapdef_ok;            // romfs.c serves the grown HeapDef
    int on;                    // res_init switched the patch sets on
} R;

// HWAoI: what OUTPUT_RES=auto gives on this PC: the preset of the screen's size, held back by the graphics card's
// memory, since the render targets and the texture pool grow with the picture (2560x1440 with DLAA used about
// 8.4 GiB of video memory on a 16 GiB card). 2560x1440 wants a discrete card with 12 GiB, 3840x2160 one with
// 16 GiB; a 21:9 or 32:9 screen of a preset's size gets that preset with the memory of the next 16:9 size above its
// pixel count (2560x1080 as 2560x1440, 3440x1440, 3840x1600 and 5120x1440 as 3840x2160; 5120x2160 wants 24 GiB, and gets
// 3840x1600, nearly its shape, with 16), else what a 16:9 screen of
// its height gets; a screen smaller than 1920x1080 gets 1280x720; everything else 1920x1080, the game's own. Found
// once: the allocations are made at start.
static const char *auto_output(void) {
    static char pick[16];
    if (pick[0]) return pick;
    int w = 0, h = 0, discrete = 0, screen = plat_display_size(&w, &h);
    uint64_t mib = 0;
    int card = vk_probe_memory(&mib, &discrete);
    const char *p = "1920x1080";
    int wide21 = screen && ((w == 2560 && h == 1080) || (w == 3440 && h == 1440) || (w == 3840 && h == 1600));
    int wide32 = screen && w == 5120 && h == 1440;
    if (screen && (w < 1920 || h < 1080)) p = "1280x720";
    else if (screen && w == 5120 && h == 2160 && card && discrete && mib >= 15000) p = mib >= 23000 ? "5120x2160" : "3840x1600";
    else if (wide21 && w == 2560 && card && discrete && mib >= 11000) p = "2560x1080";
    else if (wide21 && w == 3440 && card && discrete && mib >= 15000) p = "3440x1440";
    else if (wide21 && w == 3840 && card && discrete && mib >= 15000) p = "3840x1600";
    else if (wide32 && card && discrete && mib >= 15000) p = "5120x1440";
    else if (screen && w >= 3840 && h >= 2160 && card && discrete && mib >= 15000) p = "3840x2160";
    else if (screen && w >= 2560 && h >= 1440 && card && discrete && mib >= 11000) p = "2560x1440";
    snprintf(pick, sizeof pick, "%s", p);
    if (!screen) rt_log("resolution: automatic game resolution: the screen's size is unknown: %s", pick);
    else if (!card) rt_log("resolution: automatic game resolution: screen %dx%d, no graphics card listed: %s", w, h, pick);
    else rt_log("resolution: automatic game resolution: screen %dx%d, %s graphics card with %llu MiB of its own: %s", w,
                h, discrete ? "discrete" : "integrated", (unsigned long long)mib, pick);
    return pick;
}

// The output preset in effect: OUTPUT_RES, or auto's (the default).
static const char *output_setting(void) {
    const char *value = cfg_value("TOTK_OUTPUT_RES");
    return strcmp(value, "auto") ? value : auto_output();
}

void res_auto_size(unsigned out[2]) {
    if (!hwaoi_display_size(auto_output(), out)) out[0] = 1920, out[1] = 1080;
}

static void decide(void) {
    if (R.decided) return;
    R.decided = 1;
    R.ow = BASE_W;
    R.oh = BASE_H;
    const char *o = RT_TARGET_HWAOI ? output_setting() : cfg_value("TOTK_OUTPUT_RES");
    unsigned w = 0, h = 0;
    char tail;
    if (sscanf(o, "%ux%u%c", &w, &h, &tail) == 2 && w >= 1280 && h >= 720 && w <= 7680 && h <= 4320) {
        R.ow = w & ~1u;
        R.oh = h & ~1u;
    } else {
        rt_log("resolution: TOTK_OUTPUT_RES=%s is not <width>x<height> in 1280x720..7680x4320; 1920x1080", o);
    }
    const char *s = cfg_value("TOTK_RENDER_SCALE");
    double k = 5.0 / 6.0;
    if (strcmp(s, "game")) {
        char *end;
        double pct = strtod(s, &end);
        if (end != s && !*end && pct >= 25 && pct <= 400) {
            k = pct / 100.0;
            R.scene_set = 1;
        } else {
            rt_log("resolution: TOTK_RENDER_SCALE=%s is not game or a percentage 25..400; game", s);
        }
    }
    double sw = R.ow * k, sh = R.oh * k;
    double fit = fmin(1.0, fmin(SCENE_MAX / sw, SCENE_MAX / sh));
    if (fit < 1.0) R.scene_set = 1;
    R.sw = (unsigned)(sw * fit + 0.5);
    R.sh = (unsigned)(sh * fit + 0.5);
}

static int bigger(void) {
    decide();
    return R.ow != BASE_W || R.oh != BASE_H || R.scene_set;
}

uint64_t res_heap_extra_kib(void) {
    if (RT_TARGET_HWAOI) return 0; // This fork does not use TotK's HeapDef or heap sizes.
    if (!bigger()) return 0;
    double grow = fmax(0.0, (double)R.ow * R.oh / (BASE_W * BASE_H) - 1.0) +
                  fmax(0.0, (double)R.sw * R.sh / (SCENE_W * SCENE_H) - 1.0);
    if (grow <= 0) return 0;
    return (uint64_t)ceil(DTA_KIB * (1.0 + grow) / 1024.0) * 1024 - DTA_KIB;
}

uint64_t res_heap_extra_bytes(void) {
    if (RT_TARGET_HWAOI) {
        // Only application capacity changes here. HWAoI never uses TotK's BYML
        // HeapDef paths or heap-size formula (res_heap_extra_kib remains zero).
        const char *on = cfg_get("TOTK_NATIVE_1080");
        if (rt_patch_set("hwaoi_display") < 0 || !hwaoi_native_wanted(on, cfg_value("TOTK_RENDER_SCALE"))) return 0;
        unsigned out[2], scene[2], window[2]; uint64_t child, parent, extra;
        if (!hwaoi_display_dimensions(output_setting(), cfg_get("TOTK_SCENE_RES"), out, scene))
            rt_fatal("resolution: invalid HWAoI native output/diagnostic scene preset");
        hwaoi_display_window(out, window);
        if (!hwaoi_display_pool_plan(scene, window, cfg_get("TOTK_DISPLAY_POOL_TEST"), &child, &parent, &extra))
            rt_fatal("resolution: DISPLAY_POOL_TEST must be 0, 1 or pool MiB in 4655..8704");
        return extra;
    }
    return ((res_heap_extra_kib() << 10) + 0x1fffff) & ~0x1fffffull;
}

// ---- the HeapDef table. BYML version 2..7, little endian ("YB"): a hash node is {u8 0xC1, u24 count} and count
// entries {u24 key index, u8 type, u32 value}; an int (type 0xD1) is stored in the entry, so a size changes in place.
typedef struct { uint8_t *p; size_t n; uint32_t keys; } Byml;

static int u32_at(const Byml *b, size_t off, uint32_t *v) {
    if (off + 4 > b->n) return 0;
    memcpy(v, b->p + off, 4);
    return 1;
}

static const char *key_name(const Byml *b, uint32_t k) {
    uint32_t head, at;
    if (!u32_at(b, b->keys, &head) || (head & 0xff) != 0xc2 || k >= head >> 8 || !u32_at(b, b->keys + 4 + 4 * k, &at) ||
        b->keys + at >= b->n || !memchr(b->p + b->keys + at, 0, b->n - b->keys - at))
        return NULL;
    return (const char *)b->p + b->keys + at;
}

// The offset of the value of hash node `node`'s entry `name`, which must have type `type`; 0 when there is none.
static size_t field(const Byml *b, uint32_t node, const char *name, uint8_t type) {
    uint32_t head;
    if (!u32_at(b, node, &head) || (head & 0xff) != 0xc1) return 0;
    for (uint32_t i = 0; i < head >> 8; i++) {
        uint32_t e;
        if (!u32_at(b, node + 4 + 8 * (size_t)i, &e)) return 0;
        const char *k = key_name(b, e & 0xffffff);
        size_t value = node + 8 + 8 * (size_t)i;   // the entry's value word, which the caller reads and writes
        if (k && !strcmp(k, name)) return e >> 24 == type && value + 4 <= b->n ? value : 0;
    }
    return 0;
}

static size_t heap_size_field(const Byml *b, uint32_t heaps, const char *heap) {
    size_t at = field(b, heaps, heap, 0xc1);
    uint32_t node;
    return at && u32_at(b, at, &node) ? field(b, node, "Size", 0xd1) : 0;
}

int res_heapdef_build(const void *in, size_t n, void **out, size_t *out_n) {
    uint64_t extra = res_heap_extra_kib();
    *out = NULL;
    if (!extra) return 0;
    if (ZSTD_getDictID_fromFrame(in, n)) {
        rt_log("resolution: the HeapDef table needs a zstd dictionary; the game keeps its own resolution");
        return 0;
    }
    unsigned long long raw = ZSTD_getFrameContentSize(in, n);
    if (raw == ZSTD_CONTENTSIZE_UNKNOWN || raw == ZSTD_CONTENTSIZE_ERROR || raw > (64u << 20)) {
        rt_log("resolution: the HeapDef table is not a zstd frame with a size; the game keeps its own resolution");
        return 0;
    }
    Byml b = {malloc((size_t)raw), (size_t)raw, 0};
    if (!b.p) return 0;
    size_t got = ZSTD_decompress(b.p, b.n, in, n);
    uint32_t root, heaps = 0;
    uint16_t ver = 0;
    if (!ZSTD_isError(got) && got == b.n && b.n >= 16) memcpy(&ver, b.p + 2, 2);
    size_t heaps_at = 0, dta_at = 0, gfx_at = 0;
    if (ver >= 2 && ver <= 7 && !memcmp(b.p, "YB", 2) && u32_at(&b, 4, &b.keys) && u32_at(&b, 12, &root) &&
        (heaps_at = field(&b, root, "Heaps", 0xc1)) && u32_at(&b, heaps_at, &heaps)) {
        dta_at = heap_size_field(&b, heaps, "DynamicTextureAllocatorMem");
        gfx_at = heap_size_field(&b, heaps, "Graphics");
    }
    if (!dta_at || !gfx_at) {
        rt_log("resolution: the HeapDef table has no DynamicTextureAllocatorMem / Graphics sizes; the game keeps its own "
               "resolution");
        free(b.p);
        return 0;
    }
    int32_t dta, gfx;
    memcpy(&dta, b.p + dta_at, 4);
    memcpy(&gfx, b.p + gfx_at, 4);
    int32_t dta2 = dta + (int32_t)extra, gfx2 = gfx + (int32_t)extra;
    memcpy(b.p + dta_at, &dta2, 4);
    memcpy(b.p + gfx_at, &gfx2, 4);
    size_t cap = ZSTD_compressBound(b.n);
    void *z = malloc(cap);
    size_t zn = z ? ZSTD_compress(z, cap, b.p, b.n, 9) : 0;
    free(b.p);
    if (!z || ZSTD_isError(zn)) {
        free(z);
        return 0;
    }
    *out = z;
    *out_n = zn;
    rt_log("resolution: HeapDef DynamicTextureAllocatorMem %d -> %d KiB, Graphics %d -> %d KiB", dta, dta2, gfx, gfx2);
    return 1;
}

void res_heapdef_served(void) { R.heapdef_ok = 1; }

// ---- start: the patch page and the sets
static uint64_t pack(unsigned w, unsigned h) { return (uint64_t)h << 32 | w; }

// Set fov, the scene view's projection (main+84acf8; the units' labels): the return address of main+84aa34's frame that
// marks it (main+1e93e60, after the scene view update's call at main+1e93e5c) and the factor table {factor, 1.0}, 1.0
// until res_fov_live writes the setting's factor. The camera update (main+2e74bc) scales only the cameras the battle
// view updates: the first of its six return addresses (main+1e99bcc; the last is 0x764 after it, in the site's code).
static void fov_view_page(uint8_t *page) {
    uint64_t scene_view_return = 0x7001e93e60ull;
    uint64_t battle_view_first = 0x7001e99bccull;
    float view_factor[2] = {1.0f, 1.0f};
    memcpy(page + 0xd0, &scene_view_return, sizeof scene_view_return);
    memcpy(page + 0xd8, &battle_view_first, sizeof battle_view_first);
    memcpy(page + 0xe0, view_factor, sizeof view_factor);
}

// Set hwaoi_wide_cull: the factor on clip x of the frustum the game culls with, {s, 1, 1, 1} at page +0x740, so that on
// an output wider than 16:9 what stands at the picture's sides is in view for it too (GitHub #103, #85). At 16:9 the
// set is off and the original code runs.
static void wide_cull_page(uint8_t *page, const unsigned out[2]) {
    float s = hwaoi_display_cull_scale(out), factor[4] = {s, 1.0f, 1.0f, 1.0f};
    memcpy(page + 0x740, factor, sizeof factor);
    int set = rt_patch_set("hwaoi_wide_cull");
    if (s == 1.0f) rt_patch_disable(set);
    else if (rt_patch_enabled(set)) rt_log("resolution: the game's view widened %.3f times for what it draws", 1.0f / s);
}

#define MAP_FRAMES 4   // a picture counts as drawn for this many frames (main+afe400: frame - covered < 4)

// The 2D layer on a canvas wider than 16:9. Set hwaoi_wide_parked (GitHub #104), page +0x750: the render-target panes
// the menus keep past the edges of a 16:9 screen move out by half the canvas's extra width. Set hwaoi_wide_fade (GitHub
// #103), page +0x770: the pane the game fades to black with gets the canvas's width. Set hwaoi_wide_frame (GitHub #104),
// page +0x780 and +0x8c0: the world map's frame and the preparations' bars stand at the canvas's edges. Set hwaoi_wide_cover (GitHub #104), page +0x788: the
// map is left out behind a full-screen picture. Set hwaoi_wide_menu (GitHub #139), page +0x900: what the menus show
// behind themselves, their bars and the abilities' strip. A pane is known by its name hash. Set hwaoi_wide_onscreen (GitHub
// #104) takes dx from there: what lies that far past the 16:9 screen counts as on the screen. All are off at 16:9.
static void wide_panes_page(uint8_t *page, unsigned canvas_w) {
    struct { float dx, edge, steep, unused; uint64_t target_class, unused2; uint32_t fade, width; float same, wide; }
        block = {((float)canvas_w - 1920.0f) * 0.5f, 959.0f, 10000.0f, 0.0f, 0x7002762370ull, 0,
                 0xd19a5ef1u, 1920, 1.0f, (float)canvas_w / 1920.0f};   // "PIC_fade"
    memcpy(page + 0x750, &block, sizeof block);
    struct { float dx, wide; uint32_t frame, covered, corner[4], part[8], parent[4], cover[4], strip, side, map, unused; }
        map = {((float)canvas_w - 1920.0f) * 0.5f, (float)canvas_w / 1920.0f,
               MAP_FRAMES, 0,   // res_frame's count, and the last one a picture covered the map in: none yet
               {0x09988680u, 0x46fdea06u, 0xbbc35ed2u, 0xf928c258u},   // NULL_lt, NULL_rt, NULL_lb, NULL_rb
               {0xc173c2cau, 0xc1b95f3bu, 0x119f262au, 0xb6576819u,    // PIC_appline_u, _d, _sh_u, _sh_d
                0x14010fb3u, 0xd8cabc49u, 0x00d73117u, 0x00d73117u},   // PIC_scanning_line, PIC_main_parts_eff_sheikahblue, WIN_glow_blue
               {0x774f2699u, 0x8aef819du, 0x774f2699u, 0x8aef819du},   // NULL_frame_updown, NULL_appline
               {0x900306d6u, 0x785aacabu, 0x974f56dcu, 0x900306d6u},   // PIC_ext_still_facilities_shop, PIC_bg_minus, PIC_bg_sky
               0x731798d4u, 0xa7e08fbfu,   // 02_00_worldmap_parts_map_tab_area, NULL_frame_side
               0x9290be5eu, 0};            // NULL_worldmap_size
    memcpy(page + 0x780, &map, sizeof map);
    // The preparations before a battle: the shade on the left (1584 wide around x = -168) decides the factor. The shade
    // behind the map's lists is 600 wide from the 16:9 screen's left edge.
    struct { uint32_t part[8]; float wide, shade, unused[2]; uint32_t left[4]; }
        ready = {{0x8f0666dau, 0xe0f89d86u, 0x0e614eedu, 0xbf0b258cu,    // PIC_base_header, PIC_base, PIC_bg_btl_preparation, WIN_base_bk
                  0xafd2ec8au, 0xf5db3c94u, 0xc2b6e189u, 0xa448bf68u},   // PIC_base_green, PIC_base_zonau, PIC_eff_wave_00, _01
                 ((float)canvas_w * 0.5f - 168.0f) / 792.0f, ((float)canvas_w * 0.5f - 360.0f) / 600.0f, {0.0f, 0.0f},
                 {0x77ef0219u, 0x77ef0219u, 0x77ef0219u, 0x77ef0219u}};   // PIC_cmn_bg_gra_l
    memcpy(page + 0x8c0, &ready, sizeof ready);
    // What a menu that opens over the game shows behind itself, and its bars (GitHub #139). Names of 0 are free places.
    struct { uint32_t part[16], under[4], parent[4]; float wide; uint32_t strip, extra, cover; }
        menu = {{0x9aad57aeu, 0x5000b3cbu,               // BLUR_capture, PIC_ktglkids_scl_capture_plane_full_rgba8_2
                 0x88d67aceu, 0x96eda447u,               // pic_downside, pic_upside
                 0xa1a24e7bu, 0x0f153deau,               // PIC_base_tabmenu, PIC_base_keyguide
                 0xa58f3329u, 0xf239e583u,               // PIC_bg_star, PIC_bg_star_eff
                 0x291e13b0u, 0x900306d6u,               // BLUR_still_facilities, PIC_ext_still_facilities_shop
                 0x33e289acu},                           // PIC_rendertarget_base
                {0x2a8c059eu, 0x1e5d24b0u, 0x2a8c059eu, 0x1e5d24b0u},   // PIC_ktglkids_scl_capture_plane_full_rgba8, PIC_cmn_parts
                {0x8755109du, 0x8755109du, 0x8755109du, 0x8755109du},   // NULL_top
                (float)canvas_w / 1920.0f, 1920u | 220u << 16, canvas_w - 1920u, 0x900306d6u};
    memcpy(page + 0x900, &menu, sizeof menu);
    // Shades as high as the screen that end at its left (-1) or right (1) edge: they go on to the canvas's.
    struct { uint32_t part[4], parent[4]; float side[4], dx; uint32_t strip; }
        shade = {{0xe0fd9e74u, 0xad193fb0u, 0x5d6f982cu},   // WIN_base, PIC_cmn_parts_black, PIC_cmn_parts_green
                 {0x3e9b6017u, 0x627c9b91u, 0x627c9b91u},   // NULL_base, NULL_inout
                 {1.0f, -1.0f, -1.0f}, ((float)canvas_w - 1920.0f) * 0.5f, 0x8e0fd16cu};   // RT_rendertarget_base
    memcpy(page + 0x970, &shade, sizeof shade);
    if (canvas_w <= 1920) {
        rt_patch_disable(rt_patch_set("hwaoi_wide_parked"));
        rt_patch_disable(rt_patch_set("hwaoi_wide_fade"));
        rt_patch_disable(rt_patch_set("hwaoi_wide_frame"));
        rt_patch_disable(rt_patch_set("hwaoi_wide_menu"));
        rt_patch_disable(rt_patch_set("hwaoi_wide_cover"));
        rt_patch_disable(rt_patch_set("hwaoi_wide_onscreen"));
    }
}

// The number of the frame now made, for set hwaoi_wide_cover (page +0x788): called at every present. It starts past
// MAP_FRAMES, so that no picture covers the map before one was drawn.
void res_frame(uint64_t present) {
    uint8_t *page = RT_TARGET_HWAOI ? rt_patch_page() : NULL;
    if (page) __atomic_store_n((uint32_t *)(void *)(page + 0x788), (uint32_t)present + MAP_FRAMES, __ATOMIC_RELAXED);
}

void res_init(void) {
    if (RT_TARGET_HWAOI) {
        int display = rt_patch_set("hwaoi_display");
        if (rt_patch_enabled(display)) {
            unsigned size[2], scene[2];
            const char *value = output_setting();
            if (!hwaoi_display_dimensions(value, cfg_get("TOTK_SCENE_RES"), size, scene))
                rt_fatal("resolution: HWAoI OUTPUT_RES=%s unsupported; choose auto, 1280x720, 1920x1080, 2560x1440, "
                         "3840x2160, 2560x1080, 3440x1440, 3840x1600, 5120x2160 or 5120x1440", value);
            // Temporal upscaling: the scene below the output by HWAOI_FSR_QUALITY, scaled back by FSR in place of the
            // game's FSR 1 EASU (vk_temporal.c). An explicit SCENE_RES wins. The texture pool is planned from the scene
            // (hwaoi_display_pool_plan below), the application memory reserved for the output's plan
            // (res_heap_extra_bytes). The game's output-size pictures (the upscaler's, the HUD's) come from the same pool:
            // at 3840x2160 with DLSS Performance (scene 1920x1080, pool 4655 MiB) three stage loads, a whole mission and
            // 8 minutes of menus held on an RTX 5070 Ti, where the same pool under a 3840x2160 scene ended the game at its
            // first stage load with a guest abort (A-215, 2026-12-25).
            const char *quality = cfg_value("TOTK_FSR_QUALITY");
            // DLSS Super Resolution takes the same place with the same ratios (vk_dlss.c). Without its files the scene
            // stays at the output size; on a card that turns out not to run DLSS the game's own upscale takes over.
            if (!cfg_get("TOTK_SCENE_RES") && vk_dlss_wanted() && strcmp(vk_dlss_quality(), "native")) {
                const char *dq = vk_dlss_quality();
                if (!hwaoi_display_fsr_scene(size, dq, scene))
                    rt_fatal("resolution: DLSS_QUALITY=%s unsupported; choose native, quality, balanced or performance", dq);
                if (!vk_dlss_files_present()) {
                    scene[0] = size[0], scene[1] = size[1];
                    rt_log("resolution: DLSS_QUALITY=%s needs Streamline's DLLs and nvngx_dlss.dll; the scene stays at "
                           "the output size", dq);
                } else {
                    rt_log("resolution: DLSS_QUALITY=%s: scene %ux%u for DLSS to scale to %ux%u", dq, scene[0], scene[1],
                           size[0], size[1]);
                }
            }
            if (!cfg_get("TOTK_SCENE_RES") && !strcmp(cfg_value("TOTK_TEMPORAL"), "fsr") && strcmp(quality, "native")) {
                if (!hwaoi_display_fsr_scene(size, quality, scene))
                    rt_fatal("resolution: FSR_QUALITY=%s unsupported; choose native, quality, balanced or performance", quality);
                if (!vk_ffx_lib_present()) vk_ffx_fetch_blocking();   // Windows: AMD's DLLs from the SDK repository
                if (!vk_ffx_lib_present()) {
                    scene[0] = size[0], scene[1] = size[1];
                    rt_log("resolution: FSR_QUALITY=%s needs the FSR library next to the executable "
                           "(Linux: tools/build_fsr4_vk.sh; Windows: downloaded automatically); the scene stays at the output size", quality);
                } else {
                    rt_log("resolution: FSR_QUALITY=%s: scene %ux%u for FSR to scale to %ux%u", quality, scene[0], scene[1],
                           size[0], size[1]);
                }
            }
            const char *scale = cfg_value("TOTK_RENDER_SCALE");
            if (strcmp(scale, "game") && strcmp(scale, "100"))
                rt_fatal("resolution: HWAoI native presets require RENDER_SCALE=100 or game");
            R.decided = R.on = 1;
            R.ow = size[0]; R.oh = size[1]; R.sw = scene[0]; R.sh = scene[1];
            const char *diagnostic_scene = cfg_get("TOTK_SCENE_RES");
            if (diagnostic_scene) {
                rt_log("resolution: diagnostic scene override %ux%u", R.sw, R.sh);
            }
            uint64_t dimensions = pack(size[0], size[1]);
            uint64_t scene_dimensions = pack(R.sw, R.sh);
            uint8_t *page = rt_patch_page();
            if (!page) rt_fatal("resolution: HWAoI display patch page unavailable");
            memcpy(page + 0x80, &scene_dimensions, sizeof scene_dimensions);
            memcpy(page + 0x88, &dimensions, sizeof dimensions);
            // The presented window's textures: the game's 3840x2160 unless the output is wider or higher (32:9)
            unsigned window[2];
            hwaoi_display_window(size, window);
            uint64_t window_dimensions = pack(window[0], window[1]);
            memcpy(page + 0x90, &window_dimensions, sizeof window_dimensions);
            uint64_t texture_pool, texture_parent, application_extra;
            const char *pool_test = cfg_get("TOTK_DISPLAY_POOL_TEST");
            if (!hwaoi_display_pool_plan(scene, window, pool_test, &texture_pool, &texture_parent, &application_extra))
                rt_fatal("resolution: DISPLAY_POOL_TEST must be 0, 1 or pool MiB in 4655..8704");
            if (application_extra && mem_layout()->pool < (UINT64_C(9) << 30) + application_extra)
                rt_fatal("resolution: enlarged native scene requires a larger application pool; remove the APP_POOL override");
            memcpy(page + 0x98, &texture_pool, sizeof texture_pool);
            memcpy(page + 0xa0, &texture_parent, sizeof texture_parent);
            // set hwaoi_ui_canvas: the screen cameras frame the game's 2D canvas, 1080 high and of the output's shape;
            // +0xb8 turns canvas units into output pixels (2D primitive corners)
            unsigned canvas_size[2];
            float canvas_scale;
            hwaoi_display_canvas(size, canvas_size, &canvas_scale);
            uint64_t canvas = pack(canvas_size[0], canvas_size[1]);
            memcpy(page + 0xa8, &canvas, sizeof canvas);
            memcpy(page + 0xb8, &canvas_scale, sizeof canvas_scale);
            // set hwaoi_ui_quads: the quads' corners, placed by the game for a 1920-wide screen, move right by half the
            // canvas's extra width (x of both corner pairs; 0 at 16:9)
            float dx = hwaoi_display_quad_offset(size, canvas_scale), quad_offset[4] = {dx, 0.0f, dx, 0.0f};
            memcpy(page + 0xc0, quad_offset, sizeof quad_offset);
            wide_cull_page(page, size);
            wide_panes_page(page, canvas_size[0]);
            float fov_factor = 1.0f;   // set fov reads it from the start; res_fov_live writes the setting's factor
            memcpy(page + 60, &fov_factor, sizeof fov_factor);
            fov_view_page(page);
            if (application_extra)
                rt_log("resolution: experimental texture pool %llu MiB, matching parent %llu MiB plus bookkeeping",
                       (unsigned long long)(texture_pool >> 20), (unsigned long long)(texture_parent >> 20));
            rt_log("resolution: HWAoI native output %ux%u, scene %ux%u, window %ux%u, 2D canvas %ux%u, 2D quads "
                   "+%.0f px; restart required to change allocations", R.ow, R.oh, R.sw, R.sh, window[0], window[1],
                   canvas_size[0], canvas_size[1], dx);
            return;
        }
        // Set hwaoi_ui_canvas reads the canvas and its scale from the page whatever the 3D resolution is: at the game's
        // own 1920x1080 picture the canvas is the output and a canvas unit a pixel, as in the original code.
        uint8_t *own_page = rt_patch_page();
        if (own_page) {
            uint64_t canvas = pack(1920, 1080);
            float canvas_scale = 1.0f;
            memcpy(own_page + 0xa8, &canvas, sizeof canvas);
            memcpy(own_page + 0xb8, &canvas_scale, sizeof canvas_scale);
            float quad_offset[4] = {0.0f, 0.0f, 0.0f, 0.0f};
            memcpy(own_page + 0xc0, quad_offset, sizeof quad_offset);
            wide_cull_page(own_page, (const unsigned[2]){1920, 1080});
            wide_panes_page(own_page, 1920);
            float fov_factor = 1.0f;
            memcpy(own_page + 60, &fov_factor, sizeof fov_factor);
            fov_view_page(own_page);
        }
        int native = rt_patch_set("hwaoi_native1080");
        const char *requested = cfg_get("TOTK_NATIVE_1080");
        if (native < 0 && requested && !strcmp(requested, "1"))
            rt_fatal("resolution: native 1080p requires the exact-build HWAoI code profile; regenerate first");
        // Off with the game's own 3D resolution (RENDER_SCALE=game) or TOTK_NATIVE_1080=0: the game draws its own 1080p
        // picture and the present fits it to the window, so another OUTPUT_RES only applies with the native one.
        if (strcmp(cfg_value("TOTK_OUTPUT_RES"), "1920x1080") && strcmp(cfg_value("TOTK_OUTPUT_RES"), "auto"))
            rt_log("resolution: the game's own 3D resolution draws at 1920x1080; OUTPUT_RES=%s applies with the native one",
                   cfg_value("TOTK_OUTPUT_RES"));
        rt_log("resolution: HWAoI %s", rt_patch_enabled(native)
               ? "native 1920x1080 scene profile enabled; allocation limits and dynamic scale patched"
               : "original scene allocation and dynamic-resolution policy");
        return;
    }
    if (!bigger()) {
        rt_log("resolution: the game's own (output 1920x1080, scene 1600x900)");
        return;
    }
    int output = rt_patch_set("output"), scene = rt_patch_set("scene");
    if (output < 0 || scene < 0) {
        rt_log("resolution: the generated C has no output and scene patch sets; the game keeps its own resolution");
        return;
    }
    fs_init();   // romfs.c serves the grown HeapDef from here on (res_heapdef_served)
    if (res_heap_extra_kib() && !R.heapdef_ok) {   // sizes at or below the shipped ones fit the shipped heaps
        rt_log("resolution: no grown HeapDef table; the game keeps its own resolution");
        return;
    }
    uint8_t *page = rt_patch_page();
    double k = RT_V143 ? (double)R.ow / BASE_W : 1.0;   // 1.4.3's own scaling of the scene with the output width
    int scene_on = R.scene_set || (!RT_V143 && (R.ow != BASE_W || R.oh != BASE_H));
    float sc[2] = {(float)(R.sw / k), (float)(R.sh / k)};
    uint64_t out = pack(R.ow, R.oh), none = 0;
    memcpy(page + 16, sc, sizeof sc);
    memcpy(page + 32, &out, 8);
    memcpy(page + 40, &none, 8);
    memcpy(page + 48, &out, 8);
    rt_patch_switch(output, R.ow != BASE_W || R.oh != BASE_H);
    rt_patch_switch(scene, scene_on);
    R.on = 1;
    // Another shape than 16:9 (more than 1% off): the camera takes the output's ratio (recomp/patches-v121.txt and
    // patches-v143.txt, set aspect), so a 21:9 output shows more of the world at the sides instead of a stretched 16:9 view. The HUD's layouts
    // for that shape come from romfs-patches-<w>x<h> (romfs.c overlay_init, tools/make_romfs_patches.py --aspect).
    double ratio = (double)R.ow / R.oh, game = (double)BASE_W / BASE_H;
    int aspect = rt_patch_set("aspect");
    if (!res_is_16x9(R.ow, R.oh)) {
        if (aspect < 0) {
            rt_log("resolution: output %ux%u is not 16:9 and this game version has no camera aspect patch; the view "
                   "is stretched", R.ow, R.oh);
        } else {
            float r = (float)ratio;
            memcpy(page + 56, &r, sizeof r);
            rt_patch_switch(aspect, 1);
            rt_log("resolution: camera aspect ratio %.4f (16:9 is %.4f)", ratio, game);
        }
    } else {
        rt_patch_switch(aspect, 0);   // the page holds no ratio
    }
    rt_log("resolution: output %ux%u, scene %ux%u%s; texture heap +%llu KiB", R.ow, R.oh, R.sw, R.sh,
           scene_on ? "" : " (the game's own 5/6 of the output)", (unsigned long long)res_heap_extra_kib());
}

// 16:9 within 1% (1366x768 counts): the shape the game's own layouts and camera are made for.
int res_is_16x9(unsigned w, unsigned h) {
    double rel = ((double)w / h) / ((double)BASE_W / BASE_H);
    return rel >= 0.99 && rel <= 1.01;
}

// The game resolution asks for a romfs-patches-<w>x<h> overlay: it is not 16:9 and the game version has the camera
// aspect patch (set aspect); the UI layouts of another shape only fit a camera that follows the same shape.
int res_wants_wide_overlay(const unsigned out[2]) {
    return !res_is_16x9(out[0], out[1]) && rt_patch_set("aspect") >= 0;
}

// Field of view (TOTK_FOV, percent of the game's own, 70..140, live): the camera's vertical view angle times the
// factor on page +60 (set fov: recomp/patches-v143.txt for TotK 1.4.3, recomp/patches-hwaoi196608-display.txt for
// HWAoI, where res_init puts 1.0 there first). The horizontal angle follows through the aspect ratio. 100 switches the
// set off, so the camera code is the game's own. Runs on a settings change (gfx_present.c window_settings_live), the
// first time at the first present.
#define FOV_MIN 70
#define FOV_MAX 140
// The battle HUD at the screen's edges (TOTK_HUD_POSITION, GitHub #44): set hwaoi_hud_edges moves the battle screen's
// parts left or right of the canvas's 16:9 middle by dx = (canvas width - 1920) / 2 canvas units, when the battle's
// layout is built (main+affe80), and the minimap's frames with them. The page's block at +0x700: dx, the threshold of
// a part's visual centre (300), the steepness of the step, then the name hash and child count of the two parents whose
// children move: the battle screen's root and the minimap's container. 0 at 16:9 and with HUD_POSITION=middle, and
// then the set is off. Runs with res_fov_live, on a settings change and at the first present.
static void res_hud_live(void) {
    static int set = -2;
    static float shown = -1.0f;
    if (set == -2) set = rt_patch_set("hwaoi_hud_edges");
    uint8_t *page = rt_patch_page();
    if (set < 0 || !page) return;
    uint32_t canvas_w;
    memcpy(&canvas_w, page + 0xa8, sizeof canvas_w);   // res_init's canvas (pack: width in the low word)
    const char *v = cfg_value("TOTK_HUD_POSITION");
    float dx = v && !strcmp(v, "edges") && canvas_w > 1920 ? (float)(canvas_w - 1920) * 0.5f : 0.0f;
    if (dx == shown) return;
    shown = dx;
    struct { float dx, threshold, steep, unused; uint32_t root_hash, root_children, map_hash, map_children; } hud = {
        dx, 300.0f, 10000.0f, 0.0f, 0x3a8b6d26u, 59,   // "NULL_root" with the battle screen's 59 parts
        0x7585dfb3u, 11};                               // "NULL_all_inout" with the minimap's 11 frames
    memcpy(page + 0x700, &hud, sizeof hud);   // before the switch: a site that sees it on reads the block
    rt_patch_switch(set, dx != 0.0f);
    rt_log("resolution: battle HUD %s (%.0f canvas units to each side; from the next battle)",
           dx != 0.0f ? "at the screen's edges" : "in the 16:9 middle", dx);
}

// The player's own field of view, in percent of the game's.
int res_fov_set(void) {
    int pct = cfg_int("TOTK_FOV");
    return pct < FOV_MIN ? FOV_MIN : pct > FOV_MAX ? FOV_MAX : pct;
}

static volatile int32_t fov_photo;
void res_fov_live(void) {
    res_hud_live();
    static int set = -2, shown = 100;
    if (set == -2) set = rt_patch_set("fov");
    int pct = fov_photo ? fov_photo : res_fov_set();
    if (pct == shown) return;
    shown = pct;
    if (set < 0) {
        rt_log("resolution: this game version has no field-of-view patch; TOTK_FOV=%d does nothing", pct);
        return;
    }
    float k = pct / 100.0f;
    memcpy((uint8_t *)rt_patch_page() + 60, &k, sizeof k);   // before the switch: a site that sees it on reads k
    float view_factor[2] = {k, 1.0f};   // the battle's camera updates (main+2e74bc) and the scene view's projection
                                        // (the units' labels, main+84acf8)
    memcpy((uint8_t *)rt_patch_page() + 0xe0, view_factor, sizeof view_factor);
    rt_patch_switch(set, pct != 100);
    rt_log("resolution: field of view %d%% of the game's", pct);
}

void res_fov_photo(int pct) {
    fov_photo = pct;
    res_fov_live();
}

void res_wanted(unsigned out[2]) {
    decide();
    out[0] = R.ow, out[1] = R.oh;
}

void res_sizes(unsigned out[2], unsigned scene[2]) {
    if (RT_TARGET_HWAOI) {
        if (R.on) {
            out[0] = R.ow; out[1] = R.oh; scene[0] = R.sw; scene[1] = R.sh;
            return;
        }
        out[0] = BASE_W; out[1] = BASE_H;
        int native = rt_patch_enabled(rt_patch_set("hwaoi_native1080"));
        scene[0] = native ? BASE_W : 0; scene[1] = native ? BASE_H : 0;
        return;
    }
    decide();
    out[0] = R.on ? R.ow : BASE_W, out[1] = R.on ? R.oh : BASE_H;
    scene[0] = R.on ? R.sw : SCENE_W, scene[1] = R.on ? R.sh : SCENE_H;
}
