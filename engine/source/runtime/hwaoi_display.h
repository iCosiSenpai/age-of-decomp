// Native HWAoI presets. Window dimensions are independent of these allocations.
#pragma once
#include <stdint.h>
#include <string.h>

#define HWAOI_TEXTURE_POOL_BASE UINT64_C(0x122f00000)

// Whether the native-display patch sets (hwaoi_display, hwaoi_native1080: scene = output, both scale policies 1.0) are
// wanted. TOTK_NATIVE_1080 decides when set; otherwise they are, except with RENDER_SCALE=game: the game's own path
// then runs (its 1600x900 scene, dynamic resolution and temporal upscaler to 1080p, which also smooths edges).
static inline int hwaoi_native_wanted(const char *native_1080, const char *render_scale) {
    if (native_1080 && *native_1080) return strcmp(native_1080, "0") != 0;
    return !render_scale || strcmp(render_scale, "game") != 0;
}

// The game resolutions: 16:9 from 1280x720 to 3840x2160, and the 21:9 and 32:9 monitor sizes (GitHub #8). The game
// presents the output's crop of its window's textures (hwaoi_display_window), and the camera takes the scene's own
// shape (the renderer's +0x664 / +0x668), so a wider output shows more of the world at the sides; the 2D canvas follows
// the output's shape at a height of 1080 (hwaoi_display_canvas), so the interface keeps its proportions.
static inline int hwaoi_display_size(const char *value, unsigned size[2]) {
    static const struct { const char *name; unsigned w, h; } presets[] = {
        {"1280x720", 1280, 720}, {"1920x1080", 1920, 1080},
        {"2560x1440", 2560, 1440}, {"3840x2160", 3840, 2160},
        {"2560x1080", 2560, 1080}, {"3440x1440", 3440, 1440}, {"3840x1600", 3840, 1600},
        {"5120x2160", 5120, 2160}, {"5120x1440", 5120, 1440},
    };
    for (unsigned i = 0; i < sizeof presets / sizeof *presets; i++) {
        if (value && !strcmp(value, presets[i].name)) {
            size[0] = presets[i].w; size[1] = presets[i].h;
            return 1;
        }
    }
    return 0;
}

static inline int hwaoi_display_dimensions(const char *output, const char *scene_override,
                                            unsigned out[2], unsigned scene[2]) {
    unsigned o[2], s[2];
    if (!hwaoi_display_size(output, o)) return 0;
    s[0] = o[0]; s[1] = o[1];
    if (scene_override && (!hwaoi_display_size(scene_override, s) || s[0] > o[0] || s[1] > o[1])) return 0;
    out[0] = o[0]; out[1] = o[1]; scene[0] = s[0]; scene[1] = s[1];
    return 1;
}

// The size of the presented window's textures (set hwaoi_display, page +0x90): the game makes them 3840x2160, its
// largest window, whatever the output, and presents the output's crop of them, so an output wider or higher than that
// gets textures as wide or as high as itself (5120x2160 at 5120x1440); every 16:9 size and the 21:9 ones up to 3840 wide keep
// the game's own.
static inline void hwaoi_display_window(const unsigned out[2], unsigned window[2]) {
    window[0] = out[0] > 3840 ? out[0] : 3840;
    window[1] = out[1] > 2160 ? out[1] : 2160;
}

// The 2D canvas the game lays its interface out on (set hwaoi_ui_canvas, page +0xa8) and the factor from canvas units to
// output pixels (page +0xb8): 1080 units high and as wide as the output's shape, so 1920x1080 at every 16:9 size and
// 2560x1080 at 2560x1080 or 2580x1080 at 3440x1440. Its screen cameras frame the whole canvas and one factor scales
// both axes, so nothing is stretched; the game's layouts, the battle HUD's too, stay in the 16:9 middle of a wider
// canvas (seen at 2560x1080, 3440x1440 and 3840x1600 on 2026-11-26). Even widths only.
static inline void hwaoi_display_canvas(const unsigned out[2], unsigned canvas[2], float *scale) {
    canvas[1] = 1080;
    canvas[0] = out[1] ? ((unsigned)(((uint64_t)out[0] * 1080 + out[1] / 2) / out[1]) + 1) & ~1u : 1920;
    *scale = out[1] ? (float)out[1] / 1080.0f : 1.0f;
}

// The 2D recorder's quads (the map's icons) are placed for a 1920-wide screen: on a wider canvas they move right by half
// the extra width, in output pixels (page +0xc0, set hwaoi_ui_quads). 0 at every 16:9 size.
static inline float hwaoi_display_quad_offset(const unsigned out[2], float scale) {
    float dx = ((float)out[0] - 1920.0f * scale) / 2.0f;
    return dx > 0.5f ? dx : 0.0f;
}

// What the game culls with (set hwaoi_wide_cull, page +0x740): the factor on clip x that opens its 16:9 frustum to the
// output's shape, (16/9) / (w / h): 1 at every 16:9 size, 0.744 at 3440x1440, 0.5 at 5120x1440. Never above 1.
static inline float hwaoi_display_cull_scale(const unsigned out[2]) {
    uint64_t game = (uint64_t)out[1] * 16, wide = (uint64_t)out[0] * 9;
    return wide > game ? (float)((double)game / (double)wide) : 1.0f;
}

// The scene for the temporal upscaler (HWAOI_TEMPORAL=fsr, HWAOI_FSR_QUALITY): the output divided by 1.5 (quality),
// 1.7 (balanced) or 2 (performance) on each side, rounded to even sizes (1920x1080: 1280x720, 1130x636, 960x540).
// Smaller than the output, so the application memory reserved for the output's texture pool plan covers its own.
static inline int hwaoi_display_fsr_scene(const unsigned out[2], const char *quality, unsigned scene[2]) {
    unsigned tenths = !quality ? 0 : !strcmp(quality, "quality") ? 15 : !strcmp(quality, "balanced") ? 17
                    : !strcmp(quality, "performance") ? 20 : 0;
    if (!tenths) return 0;
    for (int i = 0; i < 2; i++) scene[i] = 2 * ((out[i] * 10 + tenths) / (2 * tenths));
    return 1;
}

// Keep the original pool through 1080p and grow it for larger presets.
// Reserve matching application memory for any increase in pool capacity.
// The diagnostic override can set the capacity without changing game files.
static inline int hwaoi_display_pool_plan(const unsigned out[2], const unsigned scene[2], const unsigned window[2],
                                          const char *override, uint64_t *child, uint64_t *parent,
                                          uint64_t *application_extra) {
    // The render targets scale with the scene's pixel count: 838 MiB more per extra 1080p worth of pixels (3840x2160 is
    // 3 extra: 7169 MiB; 5632 MiB failed loading a stage and 6144 MiB was full after 15-20 minutes, when a movie's
    // 2 MiB surface found 1 MiB free in 27 blocks). The pool is address space until used (resident memory does not
    // grow); the ceiling is the guest heap window (memory.c HEAP_CAP 13 GiB, 9 GiB of it the base application pool).
    // 5120x2160 is the largest: 8318 MiB.
    // A window larger than the game's 3840x2160 (hwaoi_display_window) adds its three textures' extra pixels, 4 bytes
    // each (format 0x38): 32 MiB at 5120x2160. Which pool they come from was not looked for; reserving them here only
    // costs address space.
    uint64_t px = (uint64_t)scene[0] * scene[1], base_px = UINT64_C(1920) * 1080;
    uint64_t bytes = HWAOI_TEXTURE_POOL_BASE;
    if (px > base_px) bytes += ((UINT64_C(838) * (px - base_px)) / base_px) << 20;
    // Age of Decomp: that is with the scene as large as the output. A quarter of it belongs to the output (in a frame dump
    // of 0.4.1, 1706x960 to 2560x1440, the scene's targets take 51 bytes a pixel and the output's 16), and stays as
    // large when DLSS or FSR draws the scene smaller: 4K with Performance got the pool of 1080p. Less than 64 MiB more
    // (1440p with Quality: 31) is left alone, as that has been played on the game's own pool.
    double part = 0.75 * ((double)px / base_px - 1) + 0.25 * ((double)out[0] * out[1] / base_px - 1);
    if (part > 0) {
        uint64_t both = HWAOI_TEXTURE_POOL_BASE + ((uint64_t)(838 * part) << 20);
        if (both > bytes + (UINT64_C(64) << 20)) bytes = both;
    }
    uint64_t window_px = window ? (uint64_t)window[0] * window[1] : 0, game_window_px = UINT64_C(3840) * 2160;
    if (window_px > game_window_px) bytes += ((window_px - game_window_px) * 3 * 4 + 0xfffff) & ~UINT64_C(0xfffff);
    if (bytes > (UINT64_C(8704) << 20)) bytes = UINT64_C(8704) << 20;
    if (override) {
        if (!strcmp(override, "1")) bytes = UINT64_C(6) << 30;
        else if (!strcmp(override, "0")) bytes = HWAOI_TEXTURE_POOL_BASE;
        else {
            unsigned mib = 0;
            for (const unsigned char *p = (const unsigned char *)override; *p; p++) {
                if (*p < '0' || *p > '9') return 0;
                mib = mib * 10 + (*p - '0');
                if (mib > 8704) return 0;   // the 13 GiB guest heap window (memory.c HEAP_CAP) minus the 9 GiB base pool
            }
            if (mib < 4655) return 0;
            bytes = (uint64_t)mib << 20;
        }
    }
    *child = bytes;
    *parent = bytes + (UINT64_C(395) << 20) + 0x5008;
    *application_extra = (bytes - HWAOI_TEXTURE_POOL_BASE + 0x1fffff) & ~UINT64_C(0x1fffff);
    return 1;
}
