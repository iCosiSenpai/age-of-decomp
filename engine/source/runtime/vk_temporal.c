// Temporal AA and upscaling in the game's frame (vk_temporal.h): AMD FSR (vk_ffx.c) or NVIDIA DLSS (vk_dlss.c), as
// native anti-aliasing on the lighting target or in place of the game's own upscale. "FSR" below stands for either.
// The structure follows totk-pc-recomp's vk_dlaa.c (pass classification, camera capture, viewport jitter, camera-only
// motion vectors, recording into the replay's command buffer); the classification is HWAoI's own, from the frame
// reconnaissance in docs/hwaoi/temporal-recon.md:
//
// - G-buffer: a pass with t0 RGBA8 sRGB, t1 RGBA16 UNORM, t2 R11G11B10F and a D32S8 depth, all of one size (the
//   scene's). After it, a pass with exactly one R11G11B10F target of that size and that depth is the lighting target
//   (scene colour: opaque, sky and every transparent go into it, linear HDR, before the tonemap): it arms the frame.
// - Camera: the lighting draw's fragment shader (SPIR-V hash ad60a723207be8b6, or 1f117d51945d8d8e on frames with fewer
//   lights, up to 0.3.9's translator) has c3 with vec4 [11] = camera position and [12..15] = the view-projection (row
//   vectors: clip = (x, y, z, 1) * M); the draw is recognised by that content (camera * M = (0, 0, near, 0)), not by
//   a hash. The block moves every frame, so its bytes are copied when the draw is recorded; last frame's copy is kept.
//   With two players the draw's viewport is half the target's height (Run).
// - Scene end: the bloom chain's first draw (fragment stage HWAOI_BLOOM_FS_ORIGIN, the game's own name of it, one
//   R11G11B10F target half the scene's width, no depth: hwaoi_temporal_scene.h). FSR runs right before it, in place on
//   the lighting target, so bloom, grade, tonemap and UI see the anti-aliased picture. Two earlier half-width passes (a
//   copy after the lighting, a DoF-like effect) also read the scene colour, so the width alone does not end the scene.
//   A shader of the game is never named here by the hash of our SPIR-V: the translator changes it (GitHub #82).
// - Jitter: a Halton(2,3) sub-pixel offset on the viewport of the draws that render with the scene depth (prepass,
//   G-buffer, forward effects, transparents) until the scene ends. Full-screen draws (6 vertices or fewer: lighting, sky,
//   velocity, shadow mask, composites) are not moved: they shade by window position and would sample the G-buffer off
//   by the offset.
// - Motion: the game has no velocity buffer (its rg16f pass is a scaled sky-only motion-blur term), so the vectors are
//   the camera's only (shaders/temporal_mv.comp). Characters and crowds that move on their own get no vectors of their
//   own and can trail.
// The game's RCAS (the scene sharpness override, vk_exec_draw.c) is off while FSR runs; FSR's own sharpening
// (HWAOI_SHARPNESS, 0..100) takes its place.
#include "vk_temporal.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "hwaoi_temporal_scene.h"
#include "host.h"
#include "nvn_api.h"
#include "platform/platform.h"
#include "temporal_mv_spv.h"
#include "temporal_reactive_spv.h"
#include "vk.h"
#include "vk_dlss.h"
#include "vk_ffx.h"

#define CAM_OFF (11 * 16)                // vec4 [11] camera position, [12..15] view-projection
#define CAM_BYTES (5 * 16)
#define CAM_BLOCK_MIN 0x200u             // the least size of a lighting fragment c3 (0x500 and 0x600 seen)
#define FMT_T0 VK_FORMAT_R8G8B8A8_SRGB
#define FMT_T1 VK_FORMAT_R16G16B16A16_UNORM
#define FMT_LIGHT VK_FORMAT_B10G11R11_UFLOAT_PACK32
#define FMT_DEPTH VK_FORMAT_D32_SFLOAT_S8_UINT
#define CAM_NEAR 64.0f                   // in play, 10 in a special move; reversed Z, finite far (recon section 2)
#define CAM_NEAR_MIN 1.0                 // what a near plane can be (the camera test)
#define CAM_NEAR_MAX 1000.0
#define CAM_FAR 210000.0f
#define LOG_EVERY 3600

typedef struct {
    VkImage img;
    VmaAllocation mem;
    VkImageView view;
} Img;

// One camera's scene, what the motion pass and the upscaler make of it, and what they keep for its next one. One player has
// one. Two players have a scene each, one after the other in every picture (seen in a frame dump of a battle on 2026-12-24):
// both in the upper half of the same targets, viewport 0 0 1706 480 of 1706x960, each to its own bloom. The game then puts the
// first's picture into the upper half of the screen's and the second's into the lower one (scene_place), and scales the
// two together (EASU). So each has a run of its own: camera, motion, history, upscaler.
typedef struct {
    // this scene
    int cam_ok, jit_used, ended;
    double cam[16];                   // its view-projection (row-major, rows = vec4 12..15)
    float cam_pos[4], cam_near;
    VkImage cam_color;                // the lighting target that camera was read in
    // across scenes
    double prev[16];
    HwaoiView view, prev_view;        // this scene's camera and prev's, taken apart
    uint64_t prev_ns;                 // when prev's scene ended
    int prev_ok, reset;
    uint32_t anew;                    // how often its history started
    double dlss_cam[16], dlss_prev[16];   // the cameras of the scene that ended last, for DLSS
    int dlss_cam_ok, dlss_prev_ok, dlss_moving;
    VkImage last_color;
    float jx, jy;                     // the offset this scene's draws take
    float ux, uy;                     // the offset this scene was drawn with (FSR and the motion vectors)
    uint32_t jframe;
    uint64_t last_ns;
    // work images and FSR context for one size
    uint32_t w, h, ow, oh;
    Img mv, zcopy, out, cin;          // cin: the LDR input as RGBA16F (fsr4-vk takes only float colour), or a player's half
    // The history mask (DLSS) and the characters' motion (mv_pass): this frame's depth with the characters marked
    // (hist, negative where the stencil says character), last frame's (zprev, copied from hist after the pass) and
    // its jitter, the mask made from them (bias), and a 1x1 stencil for a depth target without one (nost).
    Img zprev, bias, hist, nost;
    Img mvsr;   // the upscalers' motion vectors: mv, or far outside the picture where the history is dropped
    Img mark;   // TEMPORAL_EDGE_MARK (a test): a picture of the colour input's format, all magenta
    Img expo;   // 1x1: the game's exposure, for DLSS on the linear picture (GitHub #128)
    int expo_ok;                      // expo holds the exposure of a scene of this size
    VkFormat mark_fmt;
    int zprev_ok, bias_ok;
    float pjx, pjy;
    void *ctx;
    Img marks, react, chars;          // FSR 3's masks (fsr3_step): what the first is made from, it, and the characters
    Img plain;                        // the finished picture before names and markers were drawn over it (names_begin)
    int plain_ok;                     // ... of this scene
} Run;

static struct {
    int tried, failed;
    int backend;                      // the BACKEND_* this run settled on, once tried
    Run player[2];                    // one player's, or the first's; the second's
    Run *run;                         // the one whose scene is being drawn, or was drawn last
    // this frame
    int gbuf, armed, done;
    uint32_t gw, gh;                  // the G-buffer's size
    VkExecTarget color, depth;        // the armed pair
    int half;                         // the scene is a player's: its light covers the upper half of the target alone
    int place;                        // the half of the picture the last player's scene went to: 1 upper, 2 lower, 0 no such
    // across frames
    int two;                          // the last scene was a player's half
    uint32_t troubles;                // failures not forgotten yet (trouble)
    uint64_t good, retry_at;          // evaluations in a row since the last one; the scene that tries again after it
    uint32_t sw, sh;                  // the scene size FSR last ran at: draws with a D32S8 depth of that size jitter
    float lod;                        // and add this to their textures' LOD bias; 0: the scene is as large as the output
    int jit_ok, hold;
    int expo_told;                    // what was said of the exposure in the log
    int second_gone;                  // the GPU is done with the second player's last scene
    VkExecTarget finished;            // the picture names and markers were drawn over last
    // fsr3_step
    VkDescriptorSetLayout f3_dsl;
    VkPipelineLayout f3_layout;
    VkPipeline f3_pipe;
    VkSampler f3_samp;                // linear
    int f3_failed;
    int optional;                     // image2d: go on without it when it is refused
    // motion pass
    VkDescriptorSetLayout dsl;
    VkPipelineLayout layout;
    VkPipeline pipe;
    VkSampler samp;
    // counters
    uint64_t runs, frames, missed, nocam, holds, pairs;
    uint32_t nocam_run;               // scenes without a camera in a row
    uint32_t unended;                 // lit scenes in a row whose end (the bloom's first draw) was not met
    int presents;                     // presents since the last frame_begin
} T = {.run = T.player};

static int knob(const char *name, int def) {
    static const char *names[8];
    static int vals[8], n;
    for (int i = 0; i < n; i++)
        if (names[i] == name) return vals[i];
    int v = rt_knob(name, def ? "1" : "0");
    if (n < 8) names[n] = name, vals[n++] = v;
    return v;
}

// The upscaler of this run, fixed at start: NVIDIA DLSS through Streamline (vk_dlss.c) or AMD FSR (vk_ffx.c). Both take
// the same inputs here and run at the same two places in the frame. BACKEND_FG is no upscaler: frame generation
// (FRAME_GEN, vk_dlss.c) alone needs the scene's depth and motion vectors, so the scene is found and the motion pass
// runs, with no jitter and nothing changed in the picture; with an upscaler it takes the same two images as it does.
enum { BACKEND_NONE, BACKEND_FSR, BACKEND_DLSS, BACKEND_FG };
static int backend(void) {
    if (T.tried) return T.backend;
    return vk_dlss_wanted() ? BACKEND_DLSS : vk_ffx_wanted() ? BACKEND_FSR : vk_fg_wanted() ? BACKEND_FG : BACKEND_NONE;
}
static const char *backend_name(void) {
    int b = backend();
    return b == BACKEND_DLSS ? "DLSS" : b == BACKEND_FG ? "frame generation's motion pass" : "FSR";
}
static int backend_usable(void) {
    int b = backend();
    return b == BACKEND_DLSS ? vk_dlss_available() : b == BACKEND_FG ? vk_fg_available() : vk_ffx_available();
}

int vk_temporal_wanted(void) { return backend() != BACKEND_NONE; }

int vk_temporal_active(void) {
    if (!backend() || T.failed) return 0;
    if (!T.tried) {
        int b = backend(), usable = backend_usable();
        T.backend = b, T.tried = 1;
        if (!usable && b != BACKEND_FG)
            rt_log("temporal: TEMPORAL=%s but %s is not usable on this PC (see the %s lines above): rendering unchanged, "
                   "no jitter", cfg_value("TOTK_TEMPORAL"), backend_name(), b == BACKEND_DLSS ? "dlss:" : "fsr:");
        // without its upscaler the scene is still read when frame generation runs
        if (!usable && vk_fg_available()) T.backend = BACKEND_FG, usable = 1;
        if (!usable) {   // frame generation alone that does not run said why at start ("frame generation: off: ...")
            T.failed = 1;
            return 0;
        }
        T.jit_ok = 0, T.player[0].reset = T.player[1].reset = 1;
        if (T.backend == BACKEND_FG)
            rt_log("temporal: the scene's depth and camera motion for frame generation (no upscaler, no jitter)");
        else
            rt_log("temporal: %s on the lighting target (%s); jitter %s, camera motion %s, sharpness %d%s", backend_name(),
                   backend() == BACKEND_DLSS ? vk_dlss_quality() : vk_ffx_version(),
                   knob("TEMPORAL_JITTER", 1) ? "on" : "off", knob("TEMPORAL_MV", 1) ? "on" : "off",
                   cfg_int("TOTK_SHARPNESS"), vk_fg_available() ? "; its depth and motion also go to frame generation" : "");
    }
    return 1;
}

static int resting(void) { return T.frames < T.retry_at; }   // after a failure (trouble): the game's own picture until then

int vk_temporal_running(void) { return backend() && backend_usable() && !T.failed && !resting(); }

int vk_temporal_upscales(void) { return backend() != BACKEND_FG && vk_temporal_running(); }
int vk_temporal_feeds_fg(void) { return vk_fg_available() && vk_temporal_running() && !T.two; }   // scene_end

// 1 while the upscaler sharpens its own result (FSR's RCAS), so the game's sharpening pass stays off; DLSS has none.
int vk_temporal_sharpens(void) { return backend() == BACKEND_FSR && vk_temporal_running(); }

static void free_work_at(Run *run, uint64_t fence);
static void free_runs_at(uint64_t fence) { free_work_at(&T.player[0], fence), free_work_at(&T.player[1], fence); }
static void new_histories(void) { for (Run *run = T.player; run < T.player + 2; run++) run->reset = 1, run->prev_ok = 0; }

static void fail(const char *what, uint64_t fence) {
    free_runs_at(fence);
    T.jit_ok = 0, T.done = 1, T.lod = 0;
    if (backend() != BACKEND_FG && vk_fg_available()) {   // frame generation needs the scene, not its upscaler
        rt_log("temporal: %s failed: %s off for this run, the scene goes to frame generation alone", what, backend_name());
        T.backend = BACKEND_FG, T.troubles = 0, T.retry_at = 0;
        return;
    }
    rt_log("temporal: %s failed: %s off for this run (rendering unchanged from here on)", what, backend_name());
    T.failed = 1;
}

// Something failed that may work again (no memory for a work image, one evaluation): the scenes keep the game's own
// picture for a second, then for two, four and eight, and another one tries; the eighth failure is the last. 600 good
// evaluations forget the earlier ones. Up to 0.4.5 the first failure turned the upscaler off for the run, with the
// scene still drawn small for it. The work images go meanwhile, as memory may be what is short: fence is the value the
// command buffer being recorded signals, which may use them.
static void trouble(const char *what, uint64_t fence) {
    new_histories(), T.good = 0;
    if (++T.troubles >= 8) return fail(what, fence);
    uint32_t wait = 60u << (T.troubles < 4 ? T.troubles - 1 : 3);
    free_runs_at(fence);
    T.jit_ok = 0, T.done = 1, T.retry_at = T.frames + wait;
    rt_log("temporal: %s failed (%u of 8): the game's own picture for %u scenes, then %s again", what, T.troubles, wait,
           backend_name());
}

// FNV-1a of the SPIR-V, as vk_dump.c names shaders in passes.txt
static uint64_t spirv_hash(const GfxShader *s) {
    static struct { const GfxShader *s; uint64_t h; } tab[4096];
    if (!s) return 0;
    uint32_t j = (uint32_t)(((uintptr_t)s >> 4) * 0x9E3779B97F4A7C15ull >> 52);
    for (uint32_t i = 0; i < 4096; i++, j = (j + 1) & 4095) {
        if (tab[j].s == s) return tab[j].h;
        if (tab[j].s) continue;
        uint64_t words = 0, h = 0xcbf29ce484222325ull;
        const uint8_t *b = (const uint8_t *)gfx_shader_spirv(s, &words);
        for (uint64_t n = 0; b && n < words * 4; n++) h = (h ^ b[n]) * 0x100000001b3ull;
        tab[j].s = s, tab[j].h = h;
        return h;
    }
    return 0;
}

// ---------------------------------------------------------------- per frame
static float halton(uint32_t i, uint32_t b) {
    float f = 1, r = 0;
    for (; i; i /= b) f /= (float)b, r += f * (float)(i % b);
    return r;
}

// The jitter moves on right after FSR ran (the replay may record the next frame's scene before this frame's present
// is handled). The sequence has 8 x (output / scene)^2 phases, 16 at least.
static void next_jitter(Run *run) {
    double r = run->w ? (double)run->ow / run->w : 1.0;
    uint32_t phases = (uint32_t)ceil(8.0 * r * r - 1e-6);
    if (phases < 16) phases = 16;
    if (phases > 72) phases = 72;
    uint32_t i = run->jframe++ % phases + 1;
    run->jx = halton(i, 2) - 0.5f, run->jy = halton(i, 3) - 0.5f;
    T.jit_ok = !T.hold && knob("TEMPORAL_JITTER", 1);
}

// The next scene is the second player's after one whose picture went to the upper half, else the first's.
static void scene_begin(void) {
    T.run = &T.player[T.place == 1];
    T.run->cam_ok = T.run->jit_used = T.run->ended = T.run->plain_ok = 0;
    T.gbuf = T.armed = T.half = T.place = 0;
}

// A new scene: the depth prepass or a G-buffer pass after the last scene was resolved, or after two presents without
// FSR (a frame that never reached the FSR point). The present itself is no frame boundary: the replay can record the
// next frame's scene before this frame's present is handled; and the game draws depth-only and G-buffer-shaped passes
// between its lighting and its bloom, so an armed frame alone does not start a new one.
static void frame_begin(void) {
    T.frames++;
    int presents = __atomic_exchange_n(&T.presents, 0, __ATOMIC_RELAXED);
    if (presents > HWAOI_CUT_PRESENTS && (T.player[0].prev_ok || T.player[1].prev_ok)) {
        new_histories();   // a film, a loading screen or a menu of its own lay between
        if (knob("TEMPORAL_LOG", 0))
            rt_log("temporal: a new history at present %llu: %d presents after the last scene",
                   (unsigned long long)__atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED), presents);
    }
    // A lit scene whose end was not met shows the game's own picture: said once a stretch lasts 600 scenes (GitHub #82:
    // a translator change hid the bloom from its old test, and nothing said so).
    if (T.armed && !T.done) {
        if (++T.unended == 600) {
            char bloom[96];
            snprintf(bloom, sizeof bloom, "the bloom's first draw (fragment stage %016llx)",
                     (unsigned long long)HWAOI_BLOOM_FS_ORIGIN);
            rt_log("temporal: %s has not run in 600 lit scenes in a row: %s was not met, so the game's own picture is "
                   "shown (scene %llu)", backend_name(), T.run->ended ? "the game's upscale (its EASU dispatch)" : bloom,
                   (unsigned long long)T.frames);
        }
    } else if (T.done) {
        if (T.unended >= 600) rt_log("temporal: %s runs again after %u lit scenes", backend_name(), T.unended);
        T.unended = 0;
    }
    if (!T.done) {
        T.missed++;
        // a jittered frame that FSR did not resolve shakes on screen: no jitter for a second
        if (T.player[0].jit_used || T.player[1].jit_used) T.hold = 60, T.holds++;
        T.jit_ok = 0, T.player[0].reset = T.player[1].reset = 1;
    } else if (T.hold) {
        T.hold--;
    }
    T.done = T.player[0].ended = T.player[1].ended = T.player[0].jit_used = T.player[1].jit_used = 0;
    scene_begin();
}

void vk_temporal_present(void) { __atomic_fetch_add(&T.presents, 1, __ATOMIC_RELAXED); }

static int same_size(const VkExecTarget *a, const VkExecTarget *b) {
    return a->image && b->image && a->width == b->width && a->height == b->height;
}

static void names_begin(VkExec *ex);

void vk_temporal_pass(VkExec *ex) {
    if (!vk_temporal_active()) return;
    const VkExecTarget *c = ex->color, *z = &ex->depth;
    int scene_depth = z->image && z->format == FMT_DEPTH && !z->level && z->width >= 320;
    if (scene_depth && (T.done || T.place == 1 || __atomic_load_n(&T.presents, __ATOMIC_RELAXED) >= 2) &&
        (ex->pass_ncolor == 0 || (ex->pass_ncolor == 3 && c[0].format == FMT_T0))) {
        if (T.place == 1 && !T.done) scene_begin();   // the second player's scene of a picture that is scaled after it
        else frame_begin();
    }
    if (T.done) return;
    names_begin(ex);
    if (ex->pass_ncolor == 3 && z->image && z->format == FMT_DEPTH && c[0].format == FMT_T0 && c[1].format == FMT_T1 &&
        c[2].format == FMT_LIGHT && same_size(&c[0], z) && same_size(&c[1], z) && same_size(&c[2], z) &&
        !c[0].level && z->width >= 320) {
        T.gbuf = 1, T.gw = z->width, T.gh = z->height;
        return;
    }
    if (T.gbuf && ex->pass_ncolor == 1 && c[0].image && c[0].format == FMT_LIGHT && !c[0].level && !c[0].is3d &&
        c[0].samples <= 1 && z->image && z->format == FMT_DEPTH && c[0].width == T.gw && c[0].height == T.gh &&
        same_size(&c[0], z)) {
        // A camera already read stays. While a character glows (a ready Sync Strike), the game draws once into the
        // G-buffer's third target alone, which has the lighting's format, between its lighting and the transparent
        // draws. A scene lit into another target brings its own camera (vk_temporal_draw).
        T.color = c[0], T.depth = *z, T.armed = 1;
    }
}

// ---------------------------------------------------------------- work images, motion pass
static int image2d(uint32_t w, uint32_t h, VkFormat f, VkImageUsageFlags usage, Img *im) {
    const VkCtx *c = vk_ctx();
    VkImageCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = f,
                            .extent = {w, h, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
                            .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = usage, .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE};
    VkResult r = vmaCreateImage(c->vma, &ii, &ai, &im->img, &im->mem, NULL);
    if ((T.optional ? r : vk_mem_refused(r)) != VK_SUCCESS) return 0;   // told, the replay makes room and draws once more
    VkImageViewCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = im->img,
                                .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = f,
                                .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    return vkCreateImageView(c->device, &vi, NULL, &im->view) == VK_SUCCESS;
}

static void free_img(Img *im) {
    const VkCtx *c = vk_ctx();
    if (im->view) vkDestroyImageView(c->device, im->view, NULL);
    if (im->img) vmaDestroyImage(c->vma, im->img, im->mem);
    memset(im, 0, sizeof *im);
}

// What the scene's textures add to their LOD bias when w of the output's ow pixels a row are drawn: with
// log2(w / ow) the card picks the level it would pick at the output's size. NVIDIA (DLSS Programming Guide 310.6.0,
// section 3.5) and AMD (FSR 2's README) recommend one level more, "NativeBias + log2(Render XResolution / Display
// XResolution) - 1.0", and NVIDIA names log2 alone as the least, for content that flickers. The game's hair and foliage
// were not judged by eye with the full one yet: TOTK_UPSCALE_LOD=<n> (a test) adds n to log2, none leaves the bias out.
static float lod_for(uint32_t w, uint32_t ow) {
    const char *e = cfg_get("TOTK_UPSCALE_LOD");
    if (w >= ow || (e && !strcmp(e, "none"))) return 0;
    float bias = log2f((float)w / (float)ow) + (e ? strtof(e, NULL) : 0);
    rt_log("temporal: the scene's textures take a LOD bias of %.2f more (%u of %u pixels a row%s%s)", (double)bias, w, ow,
           e && *e ? ", UPSCALE_LOD=" : "", e ? e : "");
    return bias;
}
float vk_temporal_lod_bias(void) { return T.lod; }

// FSR 3 is told what moves by itself, and names and markers go past it (shaders/temporal_reactive.comp says why and how).
// FSR 4 and DLSS judge a history another way and get none of it. TOTK_TEMPORAL_REACTIVE=0 (a test) is how it was up to
// 0.4.5.
static int reactive(void) { return backend() == BACKEND_FSR && vk_ffx_takes_reactive() && knob("TEMPORAL_REACTIVE", 1); }

static void full_barrier(VkCommandBuffer cb) {
    VkMemoryBarrier2 mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2,
                           .srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                           .srcAccessMask = VK_ACCESS_2_MEMORY_WRITE_BIT,
                           .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                           .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT};
    VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &mb};
    vkCmdPipelineBarrier2(cb, &di);
}

typedef struct { Img im[15]; void *ffx; int second; } Work;
static void work_free(void *arg) {   // the completion thread
    Work *k = arg;
    if (k->ffx) vk_ffx_release(k->ffx);
    for (int i = 0; i < 15; i++) free_img(&k->im[i]);
    if (k->second) __atomic_store_n(&T.second_gone, 1, __ATOMIC_RELEASE);
    free(k);
}
// The work images and FSR's context go once the GPU has reached fence. Those an attempt made before it was refused one
// go too; up to 0.4.5 they stayed allocated while memory was short.
static void free_work_at(Run *run, uint64_t fence) {
    if (!run->ctx && !run->mv.img) return;
    Work *k = malloc(sizeof *k);
    if (!k) rt_fatal("vk: out of memory (the temporal path's images)");
    *k = (Work){{run->mv, run->zcopy, run->out, run->cin, run->zprev, run->bias, run->hist, run->nost, run->mvsr,
                 run->mark, run->expo, run->marks, run->react, run->chars, run->plain},
                backend() == BACKEND_FSR ? run->ctx : NULL, run == &T.player[1]};
    run->ctx = NULL;
    run->mv = run->zcopy = run->out = run->cin = run->zprev = run->bias = run->hist = run->nost = (Img){0};
    run->mvsr = run->mark = run->expo = run->marks = run->react = run->chars = run->plain = (Img){0};
    vk_completion_add(fence, work_free, k);
}

// What fsr3_step needs. Memory for it that is refused is not asked for twice: FSR goes on without it at this size.
static void fsr3_images(VkExec *ex, Run *run, int finished) {
    const VkImageUsageFlags u = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT,
                            c = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    if (!reactive()) return;
    T.optional = 1;
    int ok = image2d(run->w, run->h, VK_FORMAT_R8_UNORM, u, &run->marks) && image2d(run->w, run->h, VK_FORMAT_R8_UNORM, u, &run->react) &&
             image2d(run->w, run->h, VK_FORMAT_R8_UNORM, u, &run->chars) && (!finished || image2d(run->w, run->h, FMT_T0, c, &run->plain));
    T.optional = 0;
    if (!ok) {
        free_img(&run->marks), free_img(&run->react), free_img(&run->chars), free_img(&run->plain);
        rt_log("temporal: no memory for FSR's masks at %ux%u: it goes without them", run->w, run->h);
        return;
    }
    const VkImage im[4] = {run->marks.img, run->react.img, run->chars.img, run->plain.img};
    VkImageMemoryBarrier2 ib[4];
    for (int i = 0; i < 4; i++)
        ib[i] = (VkImageMemoryBarrier2){.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2,
                                        .srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                                        .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                                        .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT,
                                        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = VK_IMAGE_LAYOUT_GENERAL,
                                        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .image = im[i],
                                        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .imageMemoryBarrierCount = finished ? 4 : 3,
                           .pImageMemoryBarriers = ib};
    vkCmdPipelineBarrier2(ex->cb, &di);
}

// The work images and FSR's context for a render and output size (a new size frees the old ones).
static int size_for(VkExec *ex, Run *run, uint32_t w, uint32_t h, uint32_t ow, uint32_t oh, int hdr) {
    VkCommandBuffer cb = ex->cb;
    if (run->ctx && run->w == w && run->h == h && run->ow == ow && run->oh == oh) return 1;   // the mode (hdr) follows the sizes
    free_work_at(run, ex->fence);
    VkImageUsageFlags u = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
                          VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    int upscaler = backend() != BACKEND_FG;   // frame generation alone: the motion vectors and the depth copy only
    if (!image2d(w, h, VK_FORMAT_R16G16_SFLOAT, u, &run->mv) || !image2d(w, h, VK_FORMAT_R32_SFLOAT, u, &run->zcopy) ||
        (upscaler && !image2d(ow, oh, VK_FORMAT_R16G16B16A16_SFLOAT, u, &run->out)) ||
        (upscaler && (!hdr || T.half) && !image2d(w, h, VK_FORMAT_R16G16B16A16_SFLOAT, u, &run->cin)) ||
        !image2d(w, h, VK_FORMAT_R32_SFLOAT, u, &run->zprev) || !image2d(w, h, VK_FORMAT_R8_UNORM, u, &run->bias) ||
        !image2d(w, h, VK_FORMAT_R32_SFLOAT, u, &run->hist) || !image2d(w, h, VK_FORMAT_R16G16_SFLOAT, u, &run->mvsr) ||
        !image2d(1, 1, VK_FORMAT_R8_UINT, VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, &run->nost) ||
        !image2d(1, 1, VK_FORMAT_R32_SFLOAT, u, &run->expo))
        return 0;
    run->zprev_ok = run->bias_ok = run->expo_ok = 0;
    VkImageMemoryBarrier2 ib[10];
    VkImage im[10] = {run->mv.img, run->zcopy.img, run->zprev.img, run->bias.img, run->hist.img, run->nost.img, run->mvsr.img,
                      run->expo.img, run->out.img, run->cin.img};
    uint32_t nim = !upscaler ? 8 : run->cin.img ? 10 : 9;
    for (uint32_t i = 0; i < nim; i++)
        ib[i] = (VkImageMemoryBarrier2){.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2,
                                        .srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                                        .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                                        .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT,
                                        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = VK_IMAGE_LAYOUT_GENERAL,
                                        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .image = im[i],
                                        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .imageMemoryBarrierCount = nim,
                           .pImageMemoryBarriers = ib};
    vkCmdPipelineBarrier2(cb, &di);
    // DLSS keeps its state inside Streamline, per size (aod_dlss.cpp): only the work images are ours
    run->ctx = backend() != BACKEND_FSR ? (void *)&T : vk_ffx_create(w, h, ow, oh, hdr, 1, 0);
    if (!run->ctx) return 0;
    run->w = w, run->h = h, run->ow = ow, run->oh = oh, run->reset = 1;
    T.lod = upscaler ? lod_for(w, ow) : 0;
    fsr3_images(ex, run, !hdr);
    return 1;
}

static int fsr3_init(void) {
    if (T.f3_pipe) return 1;
    const VkCtx *c = vk_ctx();
    VkDescriptorSetLayoutBinding b[9];
    for (uint32_t i = 0; i < 9; i++)
        b[i] = (VkDescriptorSetLayoutBinding){i, i < 6 ? VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER : VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
                                              1, VK_SHADER_STAGE_COMPUTE_BIT, NULL};
    VkDescriptorSetLayoutCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                           .flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR,
                                           .bindingCount = 9, .pBindings = b};
    VkPushConstantRange pr = {VK_SHADER_STAGE_COMPUTE_BIT, 0, 32};
    VkSamplerCreateInfo si = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .magFilter = VK_FILTER_LINEAR,
                              .minFilter = VK_FILTER_LINEAR, .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
                              .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
                              .addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE};
    VkShaderModuleCreateInfo mi = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
                                   .codeSize = sizeof temporal_reactive_spv, .pCode = temporal_reactive_spv};
    VkShaderModule m = VK_NULL_HANDLE;
    if (T.f3_failed || vkCreateDescriptorSetLayout(c->device, &dci, NULL, &T.f3_dsl) != VK_SUCCESS) return T.f3_failed = 1, 0;
    VkPipelineLayoutCreateInfo li = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1,
                                     .pSetLayouts = &T.f3_dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pr};
    VkComputePipelineCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
                                      .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                                                .stage = VK_SHADER_STAGE_COMPUTE_BIT, .pName = "main"}};
    int ok = vkCreatePipelineLayout(c->device, &li, NULL, &T.f3_layout) == VK_SUCCESS &&
             vkCreateSampler(c->device, &si, NULL, &T.f3_samp) == VK_SUCCESS &&
             vkCreateShaderModule(c->device, &mi, NULL, &m) == VK_SUCCESS;
    ci.stage.module = m, ci.layout = T.f3_layout;
    ok = ok && vkCreateComputePipelines(c->device, VK_NULL_HANDLE, 1, &ci, NULL, &T.f3_pipe) == VK_SUCCESS;
    if (m) vkDestroyShaderModule(c->device, m, NULL);
    rt_log(ok ? "temporal: FSR is told what moves by itself, and names and markers go past it"
              : "temporal: no pipeline for FSR's masks: it goes without them for this run");
    return T.f3_failed = !ok, ok;
}

// A step of temporal_reactive.comp over w x h pixels: 0 and 1 make the masks from the picture (color) and FSR's last one,
// 2 puts what color has more than last, names and markers, onto FSR's picture.
static void fsr3_step(VkExec *ex, Run *run, uint32_t step, VkImageView color, VkImageView last, uint32_t w, uint32_t h, int row) {
    VkCommandBuffer cb = ex->cb;
    const VkImageView views[9] = {color, last, run->mv.view, run->hist.view, run->expo.view, step == 1 ? run->marks.view : run->react.view,
                                  step == 1 ? run->react.view : run->marks.view, run->chars.view, run->out.view};
    VkDescriptorImageInfo ii[9];
    VkWriteDescriptorSet wr[9];
    for (uint32_t i = 0; i < 9; i++) {
        ii[i] = (VkDescriptorImageInfo){i == 5 ? T.f3_samp : i < 5 ? T.samp : VK_NULL_HANDLE, views[i], VK_IMAGE_LAYOUT_GENERAL};
        wr[i] = (VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = i, .descriptorCount = 1,
                                       .descriptorType = i < 6 ? VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER
                                                               : VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &ii[i]};
    }
    struct { float size[2], out_size[2], jitter[2]; uint32_t step; int32_t row; } pc = {
        {(float)run->w, (float)run->h}, {(float)run->ow, (float)run->oh}, {run->ux, run->uy}, step, row};
    vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, T.f3_pipe);
    rec_push(vk_pipeline_push_fn(), cb, VK_PIPELINE_BIND_POINT_COMPUTE, T.f3_layout, 0, 9, wr);
    vkCmdPushConstants(cb, T.f3_layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof pc, &pc);
    vkCmdDispatch(cb, (w + 7) / 8, (h + 7) / 8, 1);
    full_barrier(cb);
    ex->recorded += 5;
}

// After the tone map the game draws names, bars and markers over the finished picture, in passes of their own with the
// scene's depth (so in every frame dump of a scene smaller than the output). Before the first one the picture is kept.
static void names_begin(VkExec *ex) {
    Run *run = T.run;
    const VkExecTarget *c = &ex->color[0];
    if (!run->plain.img || !run->ended || run->plain_ok || ex->pass_ncolor != 1 || c->format != FMT_T0 || c->level || c->base_layer ||
        !same_size(c, &T.color) || ex->depth.image != T.depth.image || (T.half && !T.place))
        return;
    VkImageSubresourceLayers s = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
    VkImageCopy r = {s, {0, (int32_t)(T.half && T.place == 2 ? run->h : 0), 0}, s, {0, 0, 0}, {run->w, run->h, 1}};
    full_barrier(ex->cb);
    vkCmdCopyImage(ex->cb, c->image, VK_IMAGE_LAYOUT_GENERAL, run->plain.img, VK_IMAGE_LAYOUT_GENERAL, 1, &r);
    full_barrier(ex->cb);
    ex->recorded += 3;
    T.finished = *c, run->plain_ok = 1;
}

static int mv_init(void) {
    if (T.pipe) return 1;
    const VkCtx *c = vk_ctx();
    VkDescriptorSetLayoutBinding b[10] = {
        {0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {1, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {2, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {3, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {4, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {5, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {6, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {7, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {8, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
        {9, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL}};
    VkDescriptorSetLayoutCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                           .flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR,
                                           .bindingCount = 10, .pBindings = b};
    VkPushConstantRange pr = {VK_SHADER_STAGE_COMPUTE_BIT, 0, 116};
    VkSamplerCreateInfo si = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .magFilter = VK_FILTER_NEAREST,
                              .minFilter = VK_FILTER_NEAREST, .mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST,
                              .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
                              .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
                              .addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE};
    VkShaderModuleCreateInfo mi = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
                                   .codeSize = sizeof temporal_mv_spv, .pCode = temporal_mv_spv};
    VkShaderModule m = VK_NULL_HANDLE;
    // Age of Decomp: called again after a failure (trouble), so what was made stays
    if (!T.dsl && vkCreateDescriptorSetLayout(c->device, &dci, NULL, &T.dsl) != VK_SUCCESS) return 0;
    VkPipelineLayoutCreateInfo li = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1,
                                     .pSetLayouts = &T.dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pr};
    if ((!T.layout && vkCreatePipelineLayout(c->device, &li, NULL, &T.layout) != VK_SUCCESS) ||
        (!T.samp && vkCreateSampler(c->device, &si, NULL, &T.samp) != VK_SUCCESS) ||
        vkCreateShaderModule(c->device, &mi, NULL, &m) != VK_SUCCESS)
        return 0;
    VkComputePipelineCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
                                      .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                                                .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = m, .pName = "main"},
                                      .layout = T.layout};
    VkResult r = vkCreateComputePipelines(c->device, VK_NULL_HANDLE, 1, &ci, NULL, &T.pipe);
    vkDestroyShaderModule(c->device, m, NULL);
    return r == VK_SUCCESS;
}

// Gauss-Jordan inverse in double precision (totk vk_dlaa.c inv4)
static int inv4(const double m[16], double o[16]) {
    double a[4][8];
    for (int r = 0; r < 4; r++)
        for (int k = 0; k < 8; k++) a[r][k] = k < 4 ? m[r * 4 + k] : (k - 4 == r);
    for (int col = 0; col < 4; col++) {
        int piv = col;
        for (int r = col + 1; r < 4; r++)
            if (fabs(a[r][col]) > fabs(a[piv][col])) piv = r;
        if (fabs(a[piv][col]) < 1e-300) return 0;
        for (int k = 0; k < 8; k++) { double t = a[col][k]; a[col][k] = a[piv][k]; a[piv][k] = t; }
        double d = a[col][col];
        for (int k = 0; k < 8; k++) a[col][k] /= d;
        for (int r = 0; r < 4; r++)
            if (r != col) {
                double f = a[r][col];
                for (int k = 0; k < 8; k++) a[r][k] -= f * a[col][k];
            }
    }
    for (int r = 0; r < 4; r++)
        for (int k = 0; k < 4; k++) o[r * 4 + k] = a[r][k + 4];
    return 1;
}

// The motion pass: reprojection R = inverse(this VP) * last VP (row vectors), the depth copied to R32F. 0: no motion
// (no camera now or last frame; the vectors are zero and the history restarts).
// The relative difference of distance from which last frame's surface counts as another one (temporal_mv.comp).
// 0.03: a hand in front of a body differs by more, a slope seen at a low angle by less inside its 3x3 pixels.
#define BIAS_TOLERANCE 0.03f

// Age of Decomp (GitHub #35): whether a pixel whose history is another surface's gets a motion out of the picture
// (temporal_mv.comp's pc.drop) when TEMPORAL_DROP does not say. FSR takes that motion as "no history here" (the
// shader's comment says every upscaler does: DLSS does not). With DLSS, where the camera turned around Zelda or she
// moved across the picture, the background she uncovered took dark copies of her outline (the cave of the first
// mission, 2560x1440, DLSS Quality and DLAA, SDR: copies in 7 of 8 runs with it, the eighth's shots catching no move;
// none in 8 runs without it). They are dark, not the picture's edge: with that edge painted magenta (TEMPORAL_EDGE_MARK,
// below) they stayed dark, so DLSS does not take the edge's pixel there; how it comes to darken them cannot be seen from outside it. So DLSS gets the
// plain motion there, and what it keeps of such a pixel's history is its own choice. Frame generation always takes the
// plain motion (mv_out). tests/hwaoi/test_temporal_mv_gpu.py checks this choice with the shader on a synthetic scene
// (a check of the choice and of the shader, not of DLSS).
static int temporal_drop_default(int dlss) { return !dlss; }

// Age of Decomp (GitHub #128): the game's exposure, for DLSS on the linear picture (DLAA). The game measures its picture
// and multiplies it by an exposure before the tone map: about 0.013 in daylight, 1 in the menus and 2,500 in a dark
// cave. DLSS estimated one of its own (useAutoExposure) and in the cave it was far too low: the copies of Zelda that a
// turning camera leaves in the history were nothing to it and it kept them, and the game's exposure then made them
// plain. The bloom's first draw, where the scene ends, samples that exposure: a 4x1 R32F texture that holds it in its
// first texel (docs/hwaoi/temporal-recon.md). NULL: not bound there.
// An upscaling mode takes the picture after the tone map, whose exposure is 1. Its sRGB values are decoded on the way
// into run->cin, so DLSS is told that the colour is linear (the same flag): as display colour the dark was again too dark
// to count, and faint copies of plants, people and outlines stayed behind the turning camera.
// TOTK_DLSS_EXPOSURE (a test): auto is how it was before, a number a fixed exposure (aod_dlss.cpp).
static int exposure_told(void) {
    const char *e = cfg_get("TOTK_DLSS_EXPOSURE");
    return backend() == BACKEND_DLSS && !(e && *e);
}
static const VkTexImage *game_exposure(VkExec *ex) {
    for (int slot = 0; slot < 8; slot++) {
        uint64_t h = ex->tex[1][slot];
        view_t v;
        int hv = 0;
        const VkTexImage *t = h ? vk_texture_by_id(&ex->tex_pool, NVN_HANDLE_TEX(h), &v, &hv) : NULL;
        if (t && t->format == VK_FORMAT_R32_SFLOAT && t->width == 4 && t->height == 1 && t->depth == 1) return t;
    }
    return NULL;
}

// sv: the scene depth's stencil (VK_NULL_HANDLE: the target has none, and characters get the camera's motion).
// TEMPORAL_CHARS: the stencil bits of a character (HWAoI's G-buffer writes 1 for characters, 2 for the rest of the
// scene; seen in a frame dump on 2026-11-23); 0 gives every pixel the camera's motion, as before.
// ev: the game's exposure texture (VK_NULL_HANDLE: run->expo keeps what it holds).
// one: no such texture is meant, the exposure is 1 (the tone-mapped picture).
static int mv_pass(VkExec *ex, Run *run, VkImageView zv, VkImageView sv, VkImageView ev, int one, uint32_t w, uint32_t h,
                   float jx, float jy) {
    VkCommandBuffer cb = ex->cb;
    double r[16], ci[16];
    int moving = run->cam_ok && run->prev_ok && knob("TEMPORAL_MV", 1) && inv4(run->cam, ci);
    for (int i = 0; i < 16; i++) r[i] = (i % 5 == 0);
    if (moving)
        for (int i = 0; i < 4; i++)
            for (int k = 0; k < 4; k++) {
                double v = 0;
                for (int j = 0; j < 4; j++) v += ci[i * 4 + j] * run->prev[j * 4 + k];
                r[i * 4 + k] = v;
            }
    // The characters' motion (every backend: DLSS, FSR, frame generation) and the history mask (DLSS only), with a
    // camera for both frames and last frame's depth at this size. DLSS_BIAS=0 leaves the mask out. Two tests: ab, a
    // second with the characters' motion and the mask and a second without, by the present's number (for HWAOI_SHOTS);
    // all, every pixel marked (DLSS then keeps no history).
    static int mode = -1, chars = -1, drop = 1;
    if (mode < 0) {
        const char *e = cfg_get("TOTK_DLSS_BIAS");
        mode = !e || !*e ? 1 : !strcmp(e, "0") ? 0 : !strcmp(e, "ab") ? 2 : !strcmp(e, "all") ? 3 : 1;
        if (mode != 1) rt_log("temporal: DLSS history mask: %s", mode == 0 ? "off" : mode == 2 ? "a second on, a second off" : "every pixel");
        e = cfg_get("TOTK_TEMPORAL_CHARS");
        chars = e && *e ? (int)(strtol(e, NULL, 0) & 0xff) : 1;
        drop = knob("TEMPORAL_DROP", temporal_drop_default(backend() == BACKEND_DLSS));   // GitHub #35: off with DLSS
        rt_log("temporal: characters %s; a history that is another surface's is %s", chars ? "get their own motion (stencil bit 1)" : "get the camera's motion only",
               drop ? "dropped (motion out of the picture)" : "kept");
    }
    int on = mode == 2 ? (int)((__atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED) / 60) & 1) : 1;
    int want = backend() == BACKEND_DLSS && mode != 0 && on, all = mode == 3;
    int history = all ? 2 : moving && run->zprev_ok && !run->reset;
    run->bias_ok = want || all;
    struct { float r[16], size[2], jitter[2], pjitter[2], history, tolerance; uint32_t chars, drop, expo; } pc;
    for (int i = 0; i < 16; i++) pc.r[i] = (float)r[i];
    pc.size[0] = (float)w, pc.size[1] = (float)h, pc.jitter[0] = jx, pc.jitter[1] = jy;
    pc.pjitter[0] = run->pjx, pc.pjitter[1] = run->pjy, pc.history = (float)history, pc.tolerance = BIAS_TOLERANCE;
    pc.chars = sv && on ? (uint32_t)chars : 0;
    pc.drop = (uint32_t)drop, pc.expo = ev ? 1 : one ? 2 : 0;
    VkDescriptorImageInfo zi = {T.samp, zv, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo mi = {VK_NULL_HANDLE, run->mv.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo di = {VK_NULL_HANDLE, run->zcopy.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo pi = {T.samp, run->zprev.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo bi = {VK_NULL_HANDLE, run->bias.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo si = {T.samp, sv ? sv : run->nost.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo hi = {VK_NULL_HANDLE, run->hist.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo ri = {VK_NULL_HANDLE, run->mvsr.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo ei = {T.samp, ev ? ev : run->zprev.view, VK_IMAGE_LAYOUT_GENERAL};
    VkDescriptorImageInfo xi = {VK_NULL_HANDLE, run->expo.view, VK_IMAGE_LAYOUT_GENERAL};
    VkWriteDescriptorSet wr[10] = {
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 0, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &zi},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 1, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &mi},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 2, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &di},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 3, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &pi},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 4, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &bi},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 5, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &si},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 6, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &hi},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 7, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &ri},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 8, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &ei},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstBinding = 9, .descriptorCount = 1,
         .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &xi}};
    vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, T.pipe);
    rec_push(vk_pipeline_push_fn(), cb, VK_PIPELINE_BIND_POINT_COMPUTE, T.layout, 0, 10, wr);
    vkCmdPushConstants(cb, T.layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof pc, &pc);
    vkCmdDispatch(cb, (w + 7) / 8, (h + 7) / 8, 1);
    full_barrier(cb);
    // This frame's depth with its characters is next frame's "last frame" (FSR and Streamline read run->zcopy).
    VkImageCopy whole = {.srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                         .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .extent = {w, h, 1}};
    vkCmdCopyImage(cb, run->hist.img, VK_IMAGE_LAYOUT_GENERAL, run->zprev.img, VK_IMAGE_LAYOUT_GENERAL, 1, &whole);
    full_barrier(cb);
    run->zprev_ok = 1, run->pjx = jx, run->pjy = jy;
    ex->recorded += 7;
    return moving;
}

// ---------------------------------------------------------------- the scene's end and FSR
// A camera that is not the last scene's moved on (hwaoi_temporal_cut) starts a new history, with no motion between the
// two. TEMPORAL_LOG=1 says each, and every 600 scenes how near to the limits a camera came without one.
static void camera_cut(Run *run) {
    uint64_t now = plat_now_ns();
    double s = run->prev_ns ? (double)(now - run->prev_ns) / 1e9 : 1;
    run->prev_ns = now;
    if (!run->cam_ok || !run->prev_ok) return;
    HwaoiCut c;
    int cut = hwaoi_temporal_cut(&run->view, &run->prev_view, s, &c);
    if (cut) run->reset = 1, run->prev_ok = 0;
    if (!knob("TEMPORAL_LOG", 0)) return;
    if (cut)
        rt_log("temporal: a new history%s at present %llu: %.1f ms after the last scene the camera turned %.1f degrees (limit "
               "%.0f), moved %.0f units (%.0f), field of view x%.2f (%.2f)",
               !T.half ? "" : run == T.player ? " for player 1" : " for player 2",
               (unsigned long long)__atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED), s * 1000, c.turn, c.turn_max,
               c.move, c.move_max, c.zoom, HWAOI_CUT_ZOOM);
    static HwaoiCut turn, move, zoom;   // the scenes that came nearest to each limit
    static unsigned n;
    if (!cut) {
        if (!n || c.turn / c.turn_max > turn.turn / turn.turn_max) turn = c;
        if (!n || c.move / c.move_max > move.move / move.move_max) move = c;
        if (!n || c.zoom > zoom.zoom) zoom = c;
        if (++n < 600) return;
        rt_log("temporal: 600 scenes without a cut came as near as: turn %.1f of %.0f degrees, move %.0f of %.0f units, field of "
               "view x%.3f of %.2f", turn.turn, turn.turn_max, move.move, move.move_max, zoom.zoom, HWAOI_CUT_ZOOM);
        n = 0;
    }
}

// The scene is drawn (the bloom's first draw): the motion vectors and the R32F depth are made from the scene depth
// now, whether FSR runs right away (native) or at the game's EASU (upscaling), where that depth may be reused.
static int scene_end(VkExec *ex, Run *run, uint32_t ow, uint32_t oh, int hdr) {
    const VkExecTarget *t = &T.color, *z = &T.depth;
    uint32_t w = t->width, h = t->height >> T.half;   // a player's scene: the upper half of the targets
    oh >>= T.half;
    vk_exec_barrier(ex);   // ends the pass: what drew the scene is done
    VkCommandBuffer cb = ex->cb;
    run->ended = 1;
    if (!mv_init()) return trouble("motion pass setup", ex->fence), 0;
    if (!size_for(ex, run, w, h, ow, oh, hdr)) {
        if (vk_exec_leave_out()) return free_work_at(run, ex->fence), run->ended = 0;   // the replay gives memory back now, and
        return trouble("work image or FSR context creation", ex->fence), 0;     // this draw comes once more
    }
    if (!T.half) {   // one player: what the second one's scenes had goes, DLSS's part once the GPU is done with it
        Run *second = &T.player[1];
        if (run != second && (second->ctx || second->mv.img)) free_work_at(second, ex->fence), second->prev_ok = 0;
        if (T.second_gone && __atomic_exchange_n(&T.second_gone, 0, __ATOMIC_ACQUIRE) && !second->mv.img) vk_dlss_release(1);
    }
    T.two = T.half;
    camera_cut(run);
    if (run->last_color != t->image) run->reset = 1, run->last_color = t->image;
    run->ux = run->jit_used ? run->jx : 0.0f, run->uy = run->jit_used ? run->jy : 0.0f;
    VkImageView zv = vk_exec_target_view(z->img, z->format, VK_IMAGE_VIEW_TYPE_2D, VK_IMAGE_ASPECT_DEPTH_BIT, z->level,
                                         z->base_layer, 1, 0);
    // DLSS also takes the two cameras themselves (vk_dlss.c); run->prev becomes this frame's below
    run->dlss_cam_ok = run->cam_ok, run->dlss_prev_ok = run->cam_ok && run->prev_ok;
    if (run->cam_ok) memcpy(run->dlss_cam, run->cam, sizeof run->dlss_cam);
    if (run->dlss_prev_ok) memcpy(run->dlss_prev, run->prev, sizeof run->dlss_prev);
    // the stencil, where the depth target has one: it marks the characters (mv_pass)
    VkImageView sv = z->format == VK_FORMAT_D32_SFLOAT_S8_UINT || z->format == VK_FORMAT_D24_UNORM_S8_UINT ||
                             z->format == VK_FORMAT_D16_UNORM_S8_UINT
                         ? vk_exec_target_view(z->img, z->format, VK_IMAGE_VIEW_TYPE_2D, VK_IMAGE_ASPECT_STENCIL_BIT,
                                               z->level, z->base_layer, 1, 0)
                         : VK_NULL_HANDLE;
    // DLSS takes the game's own exposure (game_exposure); a scene without the texture keeps the last one's.
    // The masks of FSR 3 judge colours as they are shown and need it too.
    const VkTexImage *e = hdr && (exposure_told() || reactive()) ? game_exposure(ex) : NULL;
    VkImageView ev = e ? vk_exec_target_view(e, e->format, VK_IMAGE_VIEW_TYPE_2D, VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1, 0)
                       : VK_NULL_HANDLE;
    if (ev) run->expo_ok = 1;
    if (hdr && backend() == BACKEND_DLSS && T.expo_told != 1 + run->expo_ok) {
        T.expo_told = 1 + run->expo_ok;
        rt_log("temporal: the picture's exposure for DLSS: %s", run->expo_ok ? "the game's own"
               : exposure_told() ? "DLSS's own (the bloom samples no exposure texture)" : "DLSS's own (DLSS_EXPOSURE)");
    }
    run->dlss_moving = mv_pass(ex, run, zv, sv, ev, !hdr, w, h, run->ux, run->uy);
    if (!run->dlss_moving) {
        if (!run->cam_ok) T.nocam++;
        if (!run->cam_ok || !run->prev_ok) run->reset = 1;   // TEMPORAL_MV=0 (a test) keeps the history
    }
    // A longer stretch without a camera (no motion vectors, no history) is said in the log: it is where to look next.
    if (!run->cam_ok) {
        if (++T.nocam_run == 60)
            rt_log("temporal: no camera in 60 scenes in a row (scene %llu)", (unsigned long long)T.frames);
    } else {
        if (T.nocam_run >= 60) rt_log("temporal: the camera is back after %u scenes", T.nocam_run);
        T.nocam_run = 0;
    }
    if (knob("TEMPORAL_LOG", 0) && !T.half) {   // stretches of a still camera, by present number (for HWAOI_SHOTS)
        static uint64_t still, from;
        uint64_t f = __atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED);
        int same = run->cam_ok && run->prev_ok && !memcmp(run->prev, run->cam, sizeof run->cam);
        if (same && !still++) from = f;
        if (!same && still >= 30) rt_log("temporal: still camera at presents %llu-%llu", (unsigned long long)from,
                                         (unsigned long long)f);
        if (!same) still = 0;
    }
    if (run->cam_ok) memcpy(run->prev, run->cam, sizeof run->prev), run->prev_view = run->view;
    run->prev_ok = run->cam_ok;
    T.sw = t->width, T.sh = t->height;
    // Frame generation takes this frame's cameras, depth and motion vectors now: Streamline copies the two images
    // inside the command buffer, since the next frame's scene may overwrite them before this frame is shown. It takes one
    // camera a frame: with two players it gets none, the game's own frames are shown, and the menu says that it is off
    // (vk_temporal_feeds_fg).
    if (vk_fg_available() && !T.half) {
        const VkImageUsageFlags work = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
                                       VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
        VkDlssDispatch fd = {.depth = {run->zcopy.img, run->zcopy.view, VK_FORMAT_R32_SFLOAT, w, h, work},
                             .mv = {run->mv.img, run->mv.view, VK_FORMAT_R16G16_SFLOAT, w, h, work},
                             .jx = run->ux, .jy = run->uy, .vp = run->dlss_cam_ok ? run->dlss_cam : NULL,
                             .prev_vp = run->dlss_prev_ok ? run->dlss_prev : NULL, .reset = run->reset, .moving = run->dlss_moving};
        rec_drain();   // Streamline records into the command buffer itself
        vk_fg_scene(cb, &fd);
        full_barrier(cb);
        ex->recorded += 3;
    }
    vk_exec_draw_new_cb();   // the motion pass bound a pipeline of its own
    ex->dirty |= VK_EXEC_DIRTY_ALL;
    return 1;
}

// Frame generation without an upscaler: nothing in the picture changes, the frame is done once its depth and motion
// vectors are handed over.
static void fg_only_done(Run *run) {
    run->reset = 0, T.done = 1;
    if (++T.good == 600) T.troubles = 0;
    if (++T.runs == 1 || T.runs == 300 || T.runs % LOG_EVERY == 0)
        rt_log("temporal: %llu scenes for frame generation at %ux%u (%llu frames without the scene's end, %llu without a "
               "camera; camera %.0f %.0f %.0f)", (unsigned long long)T.runs, run->w, run->h, (unsigned long long)T.missed,
               (unsigned long long)T.nocam, (double)run->cam_pos[0], (double)run->cam_pos[1], (double)run->cam_pos[2]);
}

// TOTK_TEMPORAL_EDGE_MARK=1 (a test, GitHub #35, round 5 of the 2026-12-03 audit): the outermost 4 pixels of DLSS's
// colour input are painted magenta before each evaluation. Where a motion points out of the picture and DLSS takes the
// edge's pixel instead of dropping that history, magenta comes in there: the colour of the trails says whether they
// come from the picture's edge. Off unless asked for; the picture's own edge shows the paint too. Seen on 2026-12-03:
// the area the camera's turn brings in at the left or right edge takes magenta (up to ~200 pixels wide at 2560x1440),
// as at any edge; the dark copies the drop leaves around a character stay dark.
static void edge_mark(VkExec *ex, Run *run, VkImage color, VkFormat cf, uint32_t w, uint32_t h, VkImageUsageFlags usage) {
    VkCommandBuffer cb = ex->cb;
    static int told;
    if (!(usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT) || w < 8 || h < 8) {
        if (!told++) rt_log("temporal: TEMPORAL_EDGE_MARK: the colour input cannot be written to (usage 0x%x)", usage);
        return;
    }
    if (run->mark.img && run->mark_fmt != cf) free_img(&run->mark);
    if (!run->mark.img) {
        if (!image2d(w, h, cf, VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, &run->mark)) {
            if (!told++) rt_log("temporal: TEMPORAL_EDGE_MARK: no image for the paint");
            return;
        }
        run->mark_fmt = cf;
        VkImageMemoryBarrier2 ib = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2,
                                    .srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                                    .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                                    .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT,
                                    .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = VK_IMAGE_LAYOUT_GENERAL,
                                    .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                    .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .image = run->mark.img,
                                    .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
        VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .imageMemoryBarrierCount = 1,
                               .pImageMemoryBarriers = &ib};
        vkCmdPipelineBarrier2(cb, &di);
        VkClearColorValue magenta = {.float32 = {1.0f, 0.0f, 1.0f, 1.0f}};
        VkImageSubresourceRange all = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        vkCmdClearColorImage(cb, run->mark.img, VK_IMAGE_LAYOUT_GENERAL, &magenta, 1, &all);
        full_barrier(cb);
        ex->recorded += 3;
        rt_log("temporal: TEMPORAL_EDGE_MARK: the outermost 4 pixels of DLSS's colour input (%ux%u, format %d) are magenta",
               w, h, (int)cf);
    }
    const uint32_t b = 4;
    VkImageSubresourceLayers s = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
    VkImageCopy r[4] = {
        {s, {0, 0, 0}, s, {0, 0, 0}, {w, b, 1}},                                         // top
        {s, {0, (int32_t)(h - b), 0}, s, {0, (int32_t)(h - b), 0}, {w, b, 1}},           // bottom
        {s, {0, 0, 0}, s, {0, 0, 0}, {b, h, 1}},                                         // left
        {s, {(int32_t)(w - b), 0, 0}, s, {(int32_t)(w - b), 0, 0}, {b, h, 1}}};          // right
    vkCmdCopyImage(cb, run->mark.img, VK_IMAGE_LAYOUT_GENERAL, color, VK_IMAGE_LAYOUT_GENERAL, 4, r);
    full_barrier(cb);
    ex->recorded += 2;
}

// Two players' scenes lie in the upper half of the game's targets, but in the picture it scales (copy) the second's is the
// lower half: 1 there.
static uint32_t lower(const Run *run, int copy) { return T.half && copy && run != T.player; }

// FSR for one scene, from color (the render size) into run->out (RGBA16F, the output size). fsr4-vk takes only float
// colour, so an 8-bit input (upscaling) is blitted into run->cin first; sRGB images decode there. So is a player's half,
// from where it lies in color. 0: it failed.
static int evaluate(VkExec *ex, Run *run, VkImage color, VkFormat cf, int copy) {
    VkCommandBuffer cb = ex->cb;
    uint32_t w = run->w, h = run->h, ow = run->ow, oh = run->oh;
    uint64_t now = plat_now_ns();
    double dt = run->last_ns ? (double)(now - run->last_ns) / 1e6 : 0;
    run->last_ns = now;
    int sharp = cfg_int("TOTK_SHARPNESS"), into = copy || T.half;
    int told = reactive() && run->react.img && fsr3_init(), names = told && copy && run->plain_ok && cf == FMT_T0;
    VkFfxDispatch d = {.color = {color, cf, w, h}, .depth = {run->zcopy.img, VK_FORMAT_R32_SFLOAT, w, h},
                       .mv = {run->mvsr.img, VK_FORMAT_R16G16_SFLOAT, w, h},
                       .out = {run->out.img, VK_FORMAT_R16G16B16A16_SFLOAT, ow, oh},
                       .jx = run->ux, .jy = run->uy, .dt_ms = dt > 0 && dt < 100 ? (float)dt : 16.67f,
                       .cam_near = run->cam_ok ? run->cam_near : CAM_NEAR,
                       .cam_far = CAM_FAR, .reset = run->reset,
                       .fov_y = run->cam_ok ? (float)(2 * atan(run->view.tan_half)) : 41.0f * 3.14159265f / 180.0f,
                       .sharpness = sharp <= 0 ? 0.0f : sharp >= 100 ? 1.0f : (float)sharp / 100.0f};
    if (into) {
        int32_t y = names ? 0 : (int32_t)(lower(run, copy) * h);
        VkImageBlit b = {.srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                         .srcOffsets = {{0, y, 0}, {(int32_t)w, y + (int32_t)h, 1}},
                         .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                         .dstOffsets = {{0, 0, 0}, {(int32_t)w, (int32_t)h, 1}}};
        vkCmdBlitImage(cb, names ? run->plain.img : color, VK_IMAGE_LAYOUT_GENERAL, run->cin.img, VK_IMAGE_LAYOUT_GENERAL, 1, &b, VK_FILTER_NEAREST);
        full_barrier(cb);
        ex->recorded += 2;
        d.color = (VkFfxImage){run->cin.img, VK_FORMAT_R16G16B16A16_SFLOAT, w, h};
    }
    if (backend() == BACKEND_DLSS && knob("TEMPORAL_EDGE_MARK", 0))
        edge_mark(ex, run, d.color.image, d.color.format, w, h, into ? VK_IMAGE_USAGE_TRANSFER_DST_BIT : T.color.img->usage);
    // The first picture of a history has nothing to be wrong about. The lighting target is judged with the game's
    // exposure, the finished picture's is 1 (mv_pass).
    if (told && !run->reset && (copy || run->expo_ok)) {
        VkImageView cv = into ? run->cin.view
                              : vk_exec_target_view(T.color.img, T.color.format, VK_IMAGE_VIEW_TYPE_2D,
                                                    VK_IMAGE_ASPECT_COLOR_BIT, T.color.level, T.color.base_layer, 1, 0);
        for (uint32_t step = 0; step < 2; step++) fsr3_step(ex, run, step, cv, run->out.view, w, h, 0);
        d.reactive = (VkFfxImage){run->react.img, VK_FORMAT_R8_UNORM, w, h};
        d.composition = (VkFfxImage){run->chars.img, VK_FORMAT_R8_UNORM, w, h};
    }
    int ran;
    rec_drain();   // the upscaler records into the command buffer itself: the recorder thread must have made every call so far
    if (backend() == BACKEND_DLSS) {
        const VkImageUsageFlags work = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
                                       VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
        // into: the picture was blitted into run->cin; else the lighting target itself, through a view of its level 0
        VkImageView cv = into ? run->cin.view
                              : vk_exec_target_view(T.color.img, T.color.format, VK_IMAGE_VIEW_TYPE_2D,
                                                    VK_IMAGE_ASPECT_COLOR_BIT, T.color.level, T.color.base_layer, 1, 0);
        int decoded = copy && cf == VK_FORMAT_R8G8B8A8_SRGB && exposure_told();   // run->cin: the tone-mapped picture, linear
        VkDlssDispatch dd = {
            .color = {d.color.image, cv, d.color.format, w, h,
                      into ? work : T.color.img->usage},
            .depth = {run->zcopy.img, run->zcopy.view, VK_FORMAT_R32_SFLOAT, w, h, work},
            .mv = {run->mvsr.img, run->mvsr.view, VK_FORMAT_R16G16_SFLOAT, w, h, work},
            .out = {run->out.img, run->out.view, VK_FORMAT_R16G16B16A16_SFLOAT, ow, oh, work},
            .bias = {run->bias_ok ? run->bias.img : VK_NULL_HANDLE, run->bias.view, VK_FORMAT_R8_UNORM, w, h, work},
            .expo = {decoded || (!copy && run->expo_ok) ? run->expo.img : VK_NULL_HANDLE, run->expo.view, VK_FORMAT_R32_SFLOAT,
                     1, 1, work},
            .jx = run->ux, .jy = run->uy, .vp = run->dlss_cam_ok ? run->dlss_cam : NULL,
            .prev_vp = run->dlss_prev_ok ? run->dlss_prev : NULL,
            .reset = run->reset, .hdr = !copy || decoded, .moving = run->dlss_moving, .player = (int)(run - T.player)};
        ran = cv && vk_dlss_dispatch(cb, &dd);
    } else {
        ran = vk_ffx_dispatch(run->ctx, cb, &d);
    }
    if (ran && names) {
        full_barrier(cb);
        fsr3_step(ex, run, 2, vk_exec_target_view(T.finished.img, T.finished.format, VK_IMAGE_VIEW_TYPE_2D, VK_IMAGE_ASPECT_COLOR_BIT,
                                                  0, 0, 1, 0), run->plain.view, ow, oh, (int)(lower(run, copy) * h));
    }
    vk_exec_draw_new_cb();   // it bound pipelines and descriptors of its own: the next draw binds everything again
    ex->dirty |= VK_EXEC_DIRTY_ALL;
    return ran;
}

// ... and run->out blitted into dst, into the scene's place there.
static void show(VkExec *ex, Run *run, VkImage dst, uint32_t level, uint32_t layer, int copy) {
    VkCommandBuffer cb = ex->cb;
    uint32_t ow = run->ow, oh = run->oh;
    int32_t y = (int32_t)(lower(run, copy) * oh);
    full_barrier(cb);
    // TEMPORAL_DEBUG=1 (native): the motion vectors (x red, y green, render pixels) in place of the picture
    // ... and TEMPORAL_DEBUG=mask: the history mask (red where DLSS is told to drop its history)
    int dbg = !copy && knob("TEMPORAL_DEBUG", 0);
    static int dbg_mask = -1;
    if (dbg_mask < 0) {
        const char *e = cfg_get("TOTK_TEMPORAL_DEBUG");
        dbg_mask = e && !strcmp(e, "mask");
    }
    {
        VkImageBlit b = {.srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                         .srcOffsets = {{0, 0, 0}, {(int32_t)ow, (int32_t)oh, 1}},
                         .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, level, layer, 1},
                         .dstOffsets = {{0, y, 0}, {(int32_t)ow, y + (int32_t)oh, 1}}};
        VkImage shown = dbg && dbg_mask && run->bias_ok ? run->bias.img : dbg ? run->mv.img : run->out.img;
        vkCmdBlitImage(cb, shown, VK_IMAGE_LAYOUT_GENERAL, dst, VK_IMAGE_LAYOUT_GENERAL, 1, &b,
                       VK_FILTER_NEAREST);
    }
    full_barrier(cb);
    ex->recorded += 4;
    run->anew += run->reset != 0, run->reset = 0;
    next_jitter(run);
}

// FSR in place: the scene drawn last from the lighting target into it (native), or the game's 8-bit picture into its
// upscaled one (copy), with both players' scenes when there are two. 0: it failed (trouble), and dst is as it was.
static int fsr(VkExec *ex, VkImage color, VkFormat cf, VkImage dst, uint32_t level, uint32_t layer, int copy) {
    Run *first = T.half && copy ? T.player : T.run, *last = T.run;
    vk_exec_barrier(ex);
    for (Run *run = first; run <= last; run++)
        if (!evaluate(ex, run, color, cf, copy))
            return trouble(backend() == BACKEND_DLSS ? "DLSS evaluation" : "FSR dispatch", ex->fence), 0;
    for (Run *run = first; run <= last; run++) show(ex, run, dst, level, layer, copy);
    T.done = 1;
    if (++T.good == 600) T.troubles = 0;
    if (++T.runs == 1 || T.runs == 300 || T.runs % LOG_EVERY == 0)
        rt_log("temporal: %llu frames through %s at %ux%u -> %ux%u (%llu frames without the upscaling point, %llu "
               "without a camera, %llu jitter holds; last jitter %.3f %.3f, camera %.0f %.0f %.0f)",
               (unsigned long long)T.runs, backend_name(), last->w, last->h, last->ow, last->oh, (unsigned long long)T.missed,
               (unsigned long long)T.nocam,
               (unsigned long long)T.holds, (double)last->ux, (double)last->uy, (double)last->cam_pos[0], (double)last->cam_pos[1],
               (double)last->cam_pos[2]);
    if (T.half && last != T.player && (++T.pairs == 1 || T.pairs == 300 || T.pairs % LOG_EVERY == 0))
        rt_log("temporal: %llu pictures of two players, each half through %s by itself at %ux%u -> %ux%u: new histories so far "
               "%u for player 1, %u for player 2", (unsigned long long)T.pairs, backend_name(), last->w, last->h, last->ow,
               last->oh, T.player[0].anew, T.player[1].anew);
    return 1;
}

// Where a player's scene goes, which says whose it is: after its bloom the game grades the scene colour into a target of
// the same size and format (one draw a scene, as with one player), and the scissor is the player's half of the picture.
static void scene_place(const VkExec *ex) {
    if (T.place || !T.run->ended || ex->pass_ncolor != 1 || ex->depth.image || ex->color[0].format != FMT_LIGHT ||
        ex->color[0].image == T.color.image || !same_size(&ex->color[0], &T.color))
        return;
    int32_t y = vk_exec_scissor(ex).offset.y;
    T.place = y == 0 ? 1 : (uint32_t)y * 2 == T.color.height ? 2 : 0;
}

int vk_temporal_draw(VkExec *ex, const GfxShader *fs, int32_t count) {
    if (!vk_temporal_active()) return 0;
    if (T.half) scene_place(ex);
    if (T.done) return 0;
    Run *run = T.run;
    uint64_t fh = fs ? spirv_hash(fs) : 0;
    // The camera: the lighting draws (fragment shaders ad60a723207be8b6 and, with fewer lights, 1f117d51945d8d8e,
    // whose c3 blocks share the layout) are full-screen draws into the armed target. Any such draw's c3 is taken when
    // its vec4 [11] is a point and [12..15] a view-projection that maps it to clip (0, 0, near, 0), as the camera does.
    // A block of 0x100 bytes ends with them, and no lighting block seen is that small. The game binds its uniform
    // memory in steps of 0x100 bytes, so a smaller block (an effect's) can end with what the lighting's block held
    // four frames ago.
    if (T.armed && (!run->cam_ok || run->cam_color != T.color.image) && count <= 6 && ex->color[0].image == T.color.image &&
        ex->depth.image && ex->ubo[1][0].size >= CAM_BLOCK_MIN) {
        float v[CAM_BYTES / 4];
        if (vk_exec_ubo_read(ex, 1, 0, CAM_OFF, v, sizeof v) && v[3] == 1.0f) {
            double p[4];
            for (int k = 0; k < 4; k++) p[k] = v[0] * v[4 + k] + v[1] * v[8 + k] + v[2] * v[12 + k] + v[16 + k];
            if (fabs(p[0]) < 0.5 && fabs(p[1]) < 0.5 && fabs(p[3]) < 0.5 &&
                p[2] > CAM_NEAR_MIN && p[2] < CAM_NEAR_MAX) {
                for (int i = 0; i < 16; i++) run->cam[i] = v[4 + i];
                run->cam_near = (float)p[2];
                memcpy(run->cam_pos, v, sizeof run->cam_pos);
                run->cam_ok = hwaoi_view(run->cam, v, &run->view), run->cam_color = T.color.image;
                const float *vp = ex->vp[0];   // a player's half: the upper one alone
                T.half = ex->has_vp && vp[0] == 0 && vp[1] == 0 && vp[2] == (float)T.color.width &&
                         vp[3] * 2 == (float)T.color.height;
                static int fg_told;
                if (T.half && vk_fg_available() && !fg_told++)
                    rt_log("temporal: frame generation rests while two players share the picture: it takes one camera a frame");
                static uint64_t told[4];
                for (int i = 0; i < 4 && told[i] != fh; i++)
                    if (!told[i]) {
                        told[i] = fh;
                        rt_log("temporal: camera from the lighting draw of fragment stage %016llx (SPIR-V %016llx, c3 "
                               "%#llx bytes)", (unsigned long long)vk_exec_fragment_origin(ex),
                               (unsigned long long)fh, (unsigned long long)ex->ubo[1][0].size);
                        break;
                    }
            }
        }
    }
    // The shape first (a few draws a frame have it), then the game's name of the fragment stage (hwaoi_temporal_scene.h).
    if (T.armed && !ex->depth.image && ex->pass_ncolor == 1 && ex->color[0].format == FMT_LIGHT &&
        ex->color[0].width * 2 + 2 >= T.color.width && ex->color[0].width * 2 <= T.color.width + 2 &&
        hwaoi_temporal_scene_end(vk_exec_fragment_origin(ex), ex->depth.image != VK_NULL_HANDLE, ex->pass_ncolor,
                                 ex->color[0].format == FMT_LIGHT, ex->color[0].width, T.color.width)) {
        if (run->ended) return 0;
        if (resting()) return run->ended = T.done = 1, 0;
        unsigned o[2], s[2];
        res_sizes(o, s);
        int open = ex->in_pass, native = T.color.width >= o[0];
        if (T.half && backend() == BACKEND_FG) return T.two = run->ended = T.done = 1, 0;   // it takes no such scene (scene_end)
        if (T.color.level || T.color.base_layer) fail("a lighting target that is not level 0 / layer 0", ex->fence);
        // native: FSR in place now; upscaling: FSR runs in place of the game's EASU (vk_temporal_dispatch)
        else if (scene_end(ex, run, native ? T.color.width : o[0], native ? T.color.height : o[1], native)) {
            if (backend() == BACKEND_FG) fg_only_done(run);
            else if (native) fsr(ex, T.color.image, T.color.format, T.color.image, 0, 0, 0);
        }
        if (open) vk_exec_pass_begin(ex);
        return 0;
    }
    int scene = !run->ended && ex->depth.image && ex->depth.format == FMT_DEPTH && ex->depth.width == T.sw &&
                ex->depth.height == T.sh;
    int jit = scene && T.jit_ok && count > 6;
    if (jit) run->jit_used = 1;
    return (jit ? VK_TEMPORAL_JITTER : 0) | (scene && T.lod < 0 && !resting() ? VK_TEMPORAL_LOD : 0);
}

void vk_temporal_viewport(float *x, float *y) { *x += T.run->jx, *y += T.run->jy; }

// The game's FSR 1 EASU at a scene smaller than the output (cs 7f87acdabd353565: (ow/16) x (oh/16) groups, the
// tonemapped scene sampled, the output-size picture stored) is replaced by FSR on the same input. The input is the
// game's LDR picture after its tonemap, with the world UI already in it (FSR without HDR flags). RCAS and the HUD
// follow unchanged.
int vk_temporal_dispatch(VkExec *ex, const GfxShader *cs, const VkPipeInfo *info, const int32_t g[3]) {
    const Run *run = T.run;
    if (!vk_temporal_active() || T.done || !run->ended || !run->ctx || !info) return 0;
    if (T.half && (run == T.player || !T.player[0].ended || T.place != 2)) {   // both players' halves, or the game's own scaling
        static int half_told;
        if (!half_told++)
            rt_log("temporal: a picture of two players without both their scenes (the last is player %d's, place %d): the game "
                   "scales it", (int)(run - T.player) + 1, T.place);
        return 0;
    }
    unsigned o[2], s[2];
    res_sizes(o, s);
    if (T.sw >= o[0] || run->ow != o[0] || (run->oh << T.half) != o[1] || g[2] != 1 || (uint32_t)g[0] != (o[0] + 15) / 16 ||
        (uint32_t)g[1] != (o[1] + 15) / 16)
        return 0;
    const VkTexImage *in = NULL, *out = NULL;
    int n_in = 0, n_out = 0;
    for (uint32_t i = 0; i < info->n_bindings; i++) {
        const VkPipeBinding *bd = &info->bindings[i];
        if (!bd->res || (bd->kind != GFX_RES_TEX && bd->kind != GFX_RES_IMG)) continue;
        int img = bd->kind == GFX_RES_IMG, slot = bd->res->slot;
        uint64_t hd = img ? (slot >= 0 && slot < 32 ? ex->img[5][slot] : 0) : (slot >= 0 && slot < 128 ? ex->tex[5][slot] : 0);
        view_t v;
        int hv = 0;
        const VkTexImage *t = hd ? vk_texture_by_id(&ex->tex_pool, NVN_HANDLE_TEX(hd), &v, &hv) : NULL;
        if (!t || (hv && ((v.set_levels && v.base_level) || (v.set_layers && v.min_layer)))) continue;
        if (img) out = t, n_out++;
        else in = t, n_in++;
    }
    static int told;
    uint64_t hash = spirv_hash(cs);
    int fmt_ok = in && out && (in->format == VK_FORMAT_R8G8B8A8_SRGB || in->format == VK_FORMAT_R8G8B8A8_UNORM) &&
                 (out->format == VK_FORMAT_R8G8B8A8_SRGB || out->format == VK_FORMAT_R8G8B8A8_UNORM);
    if (n_in != 1 || n_out != 1 || in->width != T.sw || in->height != T.sh || out->width < o[0] || out->height < o[1] ||
        !fmt_ok) {
        if (told++ < 4)
            rt_log("temporal: a dispatch of cs %016llx at %dx%d groups is not the expected EASU (%d inputs %ux%u fmt %d, "
                   "%d outputs %ux%u fmt %d): the game's own runs", (unsigned long long)hash, g[0], g[1], n_in,
                   in ? in->width : 0, in ? in->height : 0, in ? (int)in->format : 0, n_out, out ? out->width : 0,
                   out ? out->height : 0, out ? (int)out->format : 0);
        return 0;
    }
    if (!told) {
        told = 1;
        rt_log("temporal: %s replaces the game's EASU (cs %016llx): %ux%u fmt %d -> %ux%u of %ux%u fmt %d", backend_name(),
               (unsigned long long)hash, T.sw, T.sh, (int)in->format, o[0], o[1], out->width, out->height, (int)out->format);
    }
    return fsr(ex, in->image, in->format, out->image, 0, 0, 1);
}
