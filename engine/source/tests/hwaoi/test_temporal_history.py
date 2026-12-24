"""The temporal path's history and its failures (runtime/vk_temporal.c), run whole against a fake device: the scene of each
frame is the passes and draws the classification looks for (depth prepass, G-buffer, lighting with the camera's block,
the bloom's first draw), and what vk_dlss_dispatch is given is printed. No GPU, no game, no Streamline.

A cut of the camera, or a scene after a movie or a loading screen, must start a new history (DLSS and FSR both ask for
the reset flag there): 0.4.5 hands them the motion from the old camera to the new one with the old picture. The camera of
a battle, turned as fast as the settings allow, must keep it. A work image refused once, or one evaluation that fails,
must not end the upscaler for the rest of the run, and one that never works again leaves the scene to frame generation.
The textures of a scene smaller than the output take the LOD bias of its size in every scene the upscaler draws.

Two players' battle is one scene whose upper half is the first player's and whose lower half the second's (seen in the
game on 2026-12-24): up to 0.4.5 the lower half moved with the first player's camera. Each has its own camera, motion and
cuts, and with DLSS a history of its own."""
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = r'''
#include <stdarg.h>
#include "vk_temporal.c"

static int scene_no, images, refuse_at = -1, refuse_n, eval_fail_at = -1, eval_fail_n, with_fsr, with_fg;
static int whole_mirrors, refused, twice;   // memory the replay can give back: the refused draw comes once more (vk_exec.c)
static uint64_t clock_ns = 1000000000ull, scene_ns = 16666667, handles = 1000;
void rt_log(const char *fmt, ...) { va_list a; va_start(a, fmt); printf("LOG "); vprintf(fmt, a); va_end(a); printf("\n"); }
__attribute__((noreturn)) void rt_fatal(const char *fmt, ...) { printf("FATAL %s\n", fmt); exit(70); }
int rt_knob(const char *name, const char *def) { return !strcmp(name, "TEMPORAL_LOG") || strcmp(def, "0") != 0; }
const char *cfg_get(const char *k) { return !strcmp(k, "TOTK_UPSCALE_LOD") ? getenv("UPSCALE_LOD") : NULL; }
const char *cfg_value(const char *k) { return !strcmp(k, "TOTK_TEMPORAL") ? with_fsr ? "fsr" : "dlss" : ""; }
int cfg_int(const char *k) { (void)k; return 0; }
__typeof__(gfx_counters) gfx_counters;
const uint32_t *gfx_shader_spirv(const GfxShader *s, uint64_t *words) { (void)s; *words = 0; return NULL; }
uint64_t plat_now_ns(void) { return clock_ns; }
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
VkResult vk_device_idle(VkDevice d) { (void)d; return VK_SUCCESS; }
void vk_queue_lock(void) {}
void vk_queue_unlock(void) {}
void vk_completion_add(uint64_t fence, void (*fn)(void *), void *arg) { (void)fence; fn(arg); }
VkResult vk_mem_refused(VkResult r) { refused |= r != VK_SUCCESS; return r; }
int vk_exec_leave_out(void) { return whole_mirrors && refused && !twice; }
void rec_drain(void) {}
void rec_push(PFN_vkCmdPushDescriptorSetKHR fn, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t set, uint32_t n,
              const VkWriteDescriptorSet *w) { (void)fn, (void)cb, (void)bp, (void)l, (void)set, (void)n, (void)w; }
PFN_vkCmdPushDescriptorSetKHR vk_pipeline_push_fn(void) { return NULL; }
static uint32_t sw = 2560, sh = 1440;   // the scene's size; smaller than the output: the upscaler takes the EASU's place
void res_sizes(unsigned out[2], unsigned scene[2]) { out[0] = 2560, out[1] = 1440, scene[0] = sw, scene[1] = sh; }
#undef vkCmdBindPipeline
#undef vkCmdBlitImage
#undef vkCmdClearColorImage
#undef vkCmdCopyImage
#undef vkCmdDispatch
#undef vkCmdPipelineBarrier2
#undef vkCmdPushConstants
void rc_vkCmdBindPipeline(VkCommandBuffer a, VkPipelineBindPoint b, VkPipeline c) { (void)a, (void)b, (void)c; }
static int tell;   // two players: what each half gets, a line each
void rc_vkCmdBlitImage(VkCommandBuffer a, VkImage b, VkImageLayout c, VkImage d, VkImageLayout e, uint32_t f, const VkImageBlit *g, VkFilter h) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f, (void)h;
    if (tell && g->dstSubresource.mipLevel == 0)
        printf("BLIT scene %d %dx%d to %d,%d-%d,%d\n", scene_no, g->srcOffsets[1].x, g->srcOffsets[1].y, g->dstOffsets[0].x,
               g->dstOffsets[0].y, g->dstOffsets[1].x, g->dstOffsets[1].y); }
void rc_vkCmdClearColorImage(VkCommandBuffer a, VkImage b, VkImageLayout c, const VkClearColorValue *d, uint32_t e, const VkImageSubresourceRange *f) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f; }
void rc_vkCmdCopyImage(VkCommandBuffer a, VkImage b, VkImageLayout c, VkImage d, VkImageLayout e, uint32_t f, const VkImageCopy *g) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f, (void)g; }
// the motion pass's constants, as temporal_mv.comp declares them
static struct { float r[16], size[2], jitter[2], pjitter[2], history, tolerance; uint32_t chars, drop, expo, x, y; } pushed;
static uint32_t pushed_n;
void rc_vkCmdDispatch(VkCommandBuffer a, uint32_t x, uint32_t y, uint32_t z) {
    (void)a, (void)z;
    if (!tell) return;
    // the motion it gives a surface 2000 units away in the middle of the part, as the shader works it out
    float d = 64.0f / 2000 - 64.0f / 210000, c[4];
    for (int k = 0; k < 4; k++) c[k] = d * pushed.r[8 + k] + pushed.r[12 + k];
    printf("MOTION scene %d part %u,%u %gx%g groups %ux%u history %g drop %u expo %u jitter %.4f,%.4f moves %.2f,%.2f\n", scene_no,
           pushed.x, pushed.y, pushed.size[0], pushed.size[1], x, y, pushed.history, pushed.drop, pushed.expo, pushed.jitter[0],
           pushed.jitter[1], c[0] / c[3] * 0.5f * pushed.size[0], -c[1] / c[3] * 0.5f * pushed.size[1]);
}
void rc_vkCmdPipelineBarrier2(VkCommandBuffer a, const VkDependencyInfo *d) { (void)a, (void)d; }
void rc_vkCmdPushConstants(VkCommandBuffer a, VkPipelineLayout l, VkShaderStageFlags s, uint32_t o, uint32_t n, const void *p) {
    (void)a, (void)l, (void)s;
    memcpy((char *)&pushed + o, p, n), pushed_n = n; }
#define NEW(T) ((T)(uintptr_t)++handles)
VKAPI_ATTR VkResult VKAPI_CALL vkCreateComputePipelines(VkDevice d, VkPipelineCache c, uint32_t n, const VkComputePipelineCreateInfo *i, const VkAllocationCallbacks *a, VkPipeline *o) { (void)d, (void)c, (void)n, (void)i, (void)a; *o = NEW(VkPipeline); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorSetLayout(VkDevice d, const VkDescriptorSetLayoutCreateInfo *i, const VkAllocationCallbacks *a, VkDescriptorSetLayout *o) { (void)d, (void)i, (void)a; *o = NEW(VkDescriptorSetLayout); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateImageView(VkDevice d, const VkImageViewCreateInfo *i, const VkAllocationCallbacks *a, VkImageView *o) { (void)d, (void)i, (void)a; *o = NEW(VkImageView); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreatePipelineLayout(VkDevice d, const VkPipelineLayoutCreateInfo *i, const VkAllocationCallbacks *a, VkPipelineLayout *o) { (void)d, (void)i, (void)a; *o = NEW(VkPipelineLayout); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSampler(VkDevice d, const VkSamplerCreateInfo *i, const VkAllocationCallbacks *a, VkSampler *o) { (void)d, (void)i, (void)a; *o = NEW(VkSampler); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateShaderModule(VkDevice d, const VkShaderModuleCreateInfo *i, const VkAllocationCallbacks *a, VkShaderModule *o) { (void)d, (void)i, (void)a; *o = NEW(VkShaderModule); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroyImageView(VkDevice d, VkImageView v, const VkAllocationCallbacks *a) { (void)d, (void)v, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroyShaderModule(VkDevice d, VkShaderModule v, const VkAllocationCallbacks *a) { (void)d, (void)v, (void)a; }
VkResult vmaCreateImage(VmaAllocator v, const VkImageCreateInfo *i, const VmaAllocationCreateInfo *c, VkImage *img, VmaAllocation *m, VmaAllocationInfo *o) {
    (void)v, (void)i, (void)c, (void)o;
    if (refuse_at >= 0 && scene_no >= refuse_at && images >= 4 && refuse_n > 0) { refuse_n--; return VK_ERROR_OUT_OF_DEVICE_MEMORY; }
    *img = NEW(VkImage), *m = NEW(VmaAllocation), images++;
    return VK_SUCCESS;
}
void vmaDestroyImage(VmaAllocator v, VkImage img, VmaAllocation m) { (void)v, (void)img, (void)m; images--; }
int vk_dlss_wanted(void) { return !with_fsr && !getenv("FG_ALONE"); }
int vk_dlss_available(void) { return 1; }
const char *vk_dlss_quality(void) { return "native"; }
int vk_ffx_wanted(void) { return with_fsr; }
int vk_ffx_available(void) { return with_fsr; }
const char *vk_ffx_version(void) { return ""; }
__typeof__(vk_ffx_create) vk_ffx_create;
__typeof__(vk_ffx_create(0, 0, 0, 0, 0, 0, 0)) vk_ffx_create(uint32_t a, uint32_t b, uint32_t c, uint32_t d, int e, int f, int g) { (void)a, (void)b, (void)c, (void)d, (void)e, (void)f, (void)g; images++; return &images; }
int vk_ffx_dispatch(void *c, VkCommandBuffer cb, const VkFfxDispatch *d) {
    (void)c, (void)cb;
    printf("FSR scene %d reset %d fov %.2f jitter %.4f,%.4f\n", scene_no, d->reset, d->fov_y * 180 / 3.14159265358979, d->jx, d->jy);
    return 1;
}
void vk_ffx_release(void *c) { if (c == &images) images--; }
int vk_fg_available(void) { return with_fg; }
int vk_fg_wanted(void) { return with_fg; }
int vk_fg_scene(VkCommandBuffer cb, const VkDlssDispatch *d) { (void)cb; printf("FG scene %d reset %d\n", scene_no, d->reset); return 1; }
static int ran;
int vk_dlss_dispatch(VkCommandBuffer cb, const VkDlssDispatch *d) {
    (void)cb;
    if (eval_fail_at >= 0 && scene_no >= eval_fail_at && eval_fail_n > 0) { eval_fail_n--; return 0; }
    if (!d->half) printf("DLSS scene %d reset %d moving %d\n", scene_no, d->reset, d->moving);
    // whose camera it is: how far to the right it looks (the third column of the view-projection is that way for depth)
    else printf("HALF %d scene %d reset %d moving %d part %u,%u %ux%u of %ux%u out %ux%u jitter %.4f,%.4f looks %.1f from %d\n",
                d->half, scene_no, d->reset, d->moving, d->x, d->y, d->w, d->h, d->color.width, d->color.height, d->out.width,
                d->out.height, d->jx, d->jy, atan2(d->vp[3], d->vp[11]) * 180 / 3.14159265358979, d->prev_vp != NULL);
    return ran = 1;
}
void vk_exec_barrier(VkExec *ex) { ex->in_pass = 0; }
void vk_exec_draw_new_cb(void) {}
void vk_exec_pass_begin(VkExec *ex) { ex->in_pass = 1; }
static uint64_t origin;
uint64_t vk_exec_fragment_origin(const VkExec *ex) { (void)ex; return origin; }
VkImageView vk_exec_target_view(const VkTexImage *img, VkFormat format, VkImageViewType type, uint32_t aspect, uint32_t level, uint32_t layer, uint32_t layers, int blocks) {
    (void)img, (void)format, (void)type, (void)aspect, (void)level, (void)layer, (void)layers, (void)blocks; return NEW(VkImageView); }
static VkTexImage img_easu[2];   // its input and output, handles 1 and 2 of the compute stage
const VkTexImage *vk_texture_by_id(const dpool_ref *p, int id, view_t *v, int *has) { (void)p, (void)v, *has = 0; return id == 1 || id == 2 ? &img_easu[id - 1] : NULL; }

// the camera's block: vec4 [11] the position, [12..15] the view-projection (row vectors, reversed Z)
static float block[20];
static double shape = 16 / 9.0;   // the camera's: 32:9 for a player's half of a 16:9 picture
int vk_exec_ubo_read(const VkExec *ex, int stage, int slot, uint64_t off, void *out, size_t n) {
    (void)ex;
    if (stage != 1 || slot || off != CAM_OFF || n != sizeof block) return 0;
    memcpy(out, block, n);
    return 1;
}
static void camera(double x, double y, double z, double yaw_deg, double fov_deg) {
    double a = yaw_deg * 3.14159265358979 / 180, s = sin(a), c = cos(a), near = 64, far = 210000;
    double ys = 1 / tan(fov_deg * 3.14159265358979 / 360), xs = ys / shape;
    double view[4][4] = {{c, 0, s, 0}, {0, 1, 0, 0}, {-s, 0, c, 0}, {0, 0, 0, 1}};
    double p[3] = {x, y, z};
    for (int k = 0; k < 3; k++) for (int i = 0; i < 3; i++) view[3][k] -= p[i] * view[i][k];
    double proj[4][4] = {{xs, 0, 0, 0}, {0, ys, 0, 0}, {0, 0, -near / far, 1}, {0, 0, near, 0}};
    block[0] = (float)x, block[1] = (float)y, block[2] = (float)z, block[3] = 1;
    for (int r = 0; r < 4; r++) for (int k = 0; k < 4; k++) {
        double v = 0;
        for (int j = 0; j < 4; j++) v += view[r][j] * proj[j][k];
        block[4 + r * 4 + k] = (float)v;
    }
}
static VkTexImage img_light, img_depth, img_g[2], img_bloom;
static VkExecTarget target(VkTexImage *i, uintptr_t h, VkFormat f, uint32_t w, uint32_t hh) {
    return (VkExecTarget){.image = (VkImage)h, .format = f, .width = w, .height = hh, .samples = 1, .layers = 1, .img = i};
}
static int views = 1, half;   // scenes a picture; and the lighting's viewport covers half of the target, the other is not lit
// Two players: the camera's block of each half. by_player: all that one half's scene is made of before the other's begins,
// else each kind of pass draws both; lower_first: the second player's half comes first. The runtime takes them all.
static float blocks[2][20];
static int players, by_player, lower_first;
static int drawn(VkExec *ex, int n, int32_t count) {   // a draw into player n's half
    int lower = n ^ lower_first, jit;
    ex->has_vp = 1, ex->vp[0][0] = 0, ex->vp[0][1] = lower ? (float)(sh / 2) : 0, ex->vp[0][2] = (float)sw, ex->vp[0][3] = (float)(sh / 2);
    memcpy(block, blocks[lower], sizeof block);
    jit = vk_temporal_draw(ex, NULL, count);
    if (jit & VK_TEMPORAL_JITTER) {   // where record_fixed puts it, and what that is in the half's clip space
        float x = ex->vp[0][0], y = ex->vp[0][1];
        vk_temporal_viewport(&x, &y);
        printf("DRAWN %d scene %d by %.4f,%.4f clip %.6f,%.6f\n", lower + 1, scene_no, x - ex->vp[0][0], y - ex->vp[0][1],
               2 * (x - ex->vp[0][0]) / ex->vp[0][2], -2 * (y - ex->vp[0][1]) / ex->vp[0][3]);
    }
    return jit;
}
static void two_players(VkExec *ex, VkExecTarget z) {
    VkExecTarget g[3] = {target(&img_g[0], 2, FMT_T0, sw, sh), target(&img_g[1], 3, FMT_T1, sw, sh), target(&img_light, 4, FMT_LIGHT, sw, sh)};
    for (int turn = 0; turn < (by_player ? 2 : 1); turn++)
        for (int pass = 0; pass < 3; pass++) {   // depth, G-buffer, the light with the transparents after it
            ex->depth = z, ex->pass_ncolor = pass == 0 ? 0 : pass == 1 ? 3 : 1;
            for (int i = 0; i < ex->pass_ncolor; i++) ex->color[i] = pass == 2 ? g[2] : g[i];
            vk_temporal_pass(ex);
            ex->ubo[1][0].size = 0x600;
            for (int n = by_player ? turn : 0; n < (by_player ? turn + 1 : 2); n++) {
                if (pass == 2) for (int k = 0; k < 3; k++) drawn(ex, n, 6);   // the lighting has three draws
                drawn(ex, n, 300);
            }
        }
    ex->has_vp = 0;
}
static void scene(void) {
    static VkExec ex;
    int prepass = 0, gbuffer = 0;
    scene_no++, clock_ns += scene_ns, refused = twice = 0;
    VkExecTarget z = target(&img_depth, 1, FMT_DEPTH, sw, sh), none = {0};
    ex.depth = target(&img_depth, 9, FMT_DEPTH, 2048, 2048), ex.pass_ncolor = 0;      // a shadow map
    vk_temporal_pass(&ex);
    int shadow = vk_temporal_draw(&ex, NULL, 300);
    if (players) { two_players(&ex, z); goto bloom; }
    ex.depth = z, ex.pass_ncolor = 0;                                   // the depth prepass
    vk_temporal_pass(&ex);
    prepass = vk_temporal_draw(&ex, NULL, 300);
    ex.color[0] = target(&img_g[0], 2, FMT_T0, sw, sh), ex.color[1] = target(&img_g[1], 3, FMT_T1, sw, sh);
    ex.color[2] = target(&img_light, 4, FMT_LIGHT, sw, sh), ex.pass_ncolor = 3;   // the G-buffer
    vk_temporal_pass(&ex);
    gbuffer = vk_temporal_draw(&ex, NULL, 300);
    ex.color[0] = ex.color[2], ex.pass_ncolor = 1;                      // the lighting
    vk_temporal_pass(&ex);
    ex.ubo[1][0].size = 0x500;
    ex.has_vp = 1, ex.vp[0][2] = (float)sw, ex.vp[0][3] = (float)sh / (half ? 2 : 1);
    vk_temporal_draw(&ex, NULL, 6), vk_temporal_draw(&ex, NULL, 300);
bloom:
    ex.color[0] = target(&img_bloom, 5, FMT_LIGHT, sw / 2, sh / 2), ex.depth = none;       // the bloom's first draw
    vk_temporal_pass(&ex);
    origin = HWAOI_BLOOM_FS_ORIGIN, ran = 0;
    vk_temporal_draw(&ex, NULL, 3);
    if (vk_exec_leave_out()) twice = 1, vk_temporal_draw(&ex, NULL, 3);
    origin = 0;
    if (sw < 2560) {   // the game's upscale
        static const GfxShaderRes res;
        const VkPipeBinding b[2] = {{.kind = GFX_RES_TEX, .res = &res}, {.kind = GFX_RES_IMG, .res = &res}};
        const VkPipeInfo info = {.n_bindings = 2, .bindings = b};
        const int32_t groups[3] = {160, 90, 1};
        img_easu[0] = (VkTexImage){.format = VK_FORMAT_R8G8B8A8_SRGB, .width = sw, .height = sh};
        img_easu[1] = (VkTexImage){.format = VK_FORMAT_R8G8B8A8_SRGB, .width = 2560, .height = 1440};
        ex.tex[5][0] = 1, ex.img[5][0] = 2;
        printf("EASU scene %d replaced %d\n", scene_no, vk_temporal_dispatch(&ex, NULL, &info, groups));
    }
    ex.color[0] = target(&img_bloom, 6, VK_FORMAT_R8G8B8A8_SRGB, 2560, 1440), ex.pass_ncolor = 1;   // the HUD
    vk_temporal_pass(&ex);
    printf("DRAWS scene %d %d %d %d %d bias %.3f\n", scene_no, shadow, prepass, gbuffer, vk_temporal_draw(&ex, NULL, 300),
           (double)vk_temporal_lod_bias());
    if (scene_no % views) return;
    gfx_counters.frames++;
    vk_temporal_present();
}
int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "";
    double x = 1000, yaw = 10;
    whole_mirrors = getenv("MIRRORS") != NULL, with_fg = getenv("FG") != NULL, with_fsr = getenv("FSR") != NULL;
    if (getenv("SCENE")) sscanf(getenv("SCENE"), "%ux%u", &sw, &sh);
    double turn = 0, fps = 0;
    half = !strcmp(mode, "one-half");
    if (!strncmp(mode, "split", 5)) {   // a battle of two players: their cameras turn opposite ways, 0.3 and 0.5 degrees a scene
        by_player = getenv("BY_PLAYER") != NULL, lower_first = getenv("LOWER_FIRST") != NULL, tell = 1;
        for (int i = 1; i <= 40; i++) {
            players = !strcmp(mode, "split-to-one") ? i < 20 : !strcmp(mode, "split-from-one") ? i >= 20 : 1;
            shape = 32 / 9.0;
            double cut = i >= 20 ? 140 : 0;
            camera(1000 + 4 * i, 300, 0, 10 + 0.3 * i + (strstr(mode, "cut-1") || strstr(mode, "cut-both") ? cut : 0), 41);
            memcpy(blocks[0], block, sizeof block);
            camera(9000, 300, 4000 - 4 * i, -50 - 0.5 * i - (strstr(mode, "cut-2") || strstr(mode, "cut-both") ? cut : 0), 41);
            memcpy(blocks[1], block, sizeof block);
            shape = 16 / 9.0;
            if (!players) camera(1000 + 4 * i, 300, 0, 10 + 0.3 * i, 41);
            scene();
            printf("FEEDS scene %d %d\n", scene_no, vk_temporal_feeds_fg());
        }
        printf("END images %d failed %d\n", images, T.failed);
        return 0;
    }
    if (!strcmp(mode, "players")) {   // two players: a scene each, in turn
        views = 2;
        for (int i = 0; i < 300; i++) camera(1000 + i, 300, 0, 10, 41), scene(), camera(9000 + i, 300, 4000, 200, 41), scene();
        return 0;
    }
    if (sscanf(mode, "orbit:%lf:%lf", &turn, &fps) == 2) {   // a battle: the camera circles the hero 783 units away, who
        scene_ns = (uint64_t)(1e9 / fps);                    // runs along x, at so many degrees a second
        for (int i = 1; i <= 200; i++) {
            x += 1332 / fps, yaw += turn / fps;
            double a = yaw * 3.14159265358979 / 180;
            camera(x + 783 * sin(a), 300, -783 * cos(a), yaw, 41);
            scene();
        }
        return 0;
    }
    if (!strncmp(mode, "lunge:", 6)) {   // the camera behind an attack's lunge, units a scene at 90 FPS (a log of 2026-11-30)
        static const int step[] = {55, 157, 115, 154, 213, 297, 400, 481, 480, 396, 293, 210, 153, 114, 87, 68, 0, 0};
        int merged = 90 / atoi(mode + 6);
        scene_ns = 11111111ull * (uint64_t)merged;
        for (int i = 0; i < 40; i++) {
            for (int k = i * merged; k < (i + 1) * merged; k++) x += k >= 18 && k < 36 ? step[k - 18] : 0;
            camera(x, 300, 0, yaw, 41);
            scene();
        }
        return 0;
    }
    if (!strcmp(mode, "refused")) refuse_at = 1, refuse_n = 1;
    if (!strcmp(mode, "refused-more")) refuse_at = 1, refuse_n = 3;
    if (!strcmp(mode, "evaluation")) eval_fail_at = 20, eval_fail_n = 1;
    if (!strcmp(mode, "always")) eval_fail_at = 20, eval_fail_n = 1 << 30;
    int n = !strncmp(mode, "refused", 7) || !strcmp(mode, "evaluation") ? 4000 : !strcmp(mode, "always") ? 8000 : 40;
    for (int i = 1; i <= n; i++) {
        double fov = 41;
        x += 4, yaw += 0.3;                                             // a camera that follows the hero
        if (!strcmp(mode, "cut") && i == 20) x += 6000, yaw += 140;     // a cut
        if (!strcmp(mode, "turn-cut") && i == 20) yaw += 90;            // the reverse shot
        if (!strcmp(mode, "step-cut") && i == 20) x += 2500;            // elsewhere, looking the same way
        if (!strcmp(mode, "zoom-cut") && i >= 20) fov = 20;             // the close-up
        if (!strcmp(mode, "attack-zoom") && i >= 20) fov = i == 20 ? 34 : i == 21 ? 28 : 23.5;   // 1.22 times a scene
        if (!strcmp(mode, "gap") && i == 20) {                          // a movie or a loading screen: presents, no scene
            for (int k = 0; k < 300; k++) vk_temporal_present();
            x += 150, yaw += 5;
        }
        camera(x, 300, 0, yaw, fov);
        scene();
    }
    printf("END images %d failed %d\n", images, T.failed);
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "the toolchain's compiler and the Vulkan headers are required")
class TemporalHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-temporal-")
        c, cls.exe = Path(cls.tmp.name) / "fixture.c", Path(cls.tmp.name) / ("temporal" + aod_toolchain.EXE)
        c.write_text(FIXTURE, encoding="utf-8")
        deps = aod_toolchain.GPU_DEPS
        p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-w", "-march=x86-64-v3",
                            *(["-D_WIN32_WINNT=0x0A00"] if os.name == "nt" else []), "-I", str(ROOT / "runtime"),
                            "-I", str(deps / "include"), "-I", str(deps / "include/vma"), str(c), "-o", str(cls.exe),
                            *([] if os.name == "nt" else ["-lm"])], capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr[:3000]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def scenes(self, mode, **env):
        p = subprocess.run([str(self.exe), mode], capture_output=True, text=True, timeout=60, env={**os.environ, **env})
        self.assertEqual(p.returncode, 0, p.stdout[-2000:] + p.stderr)
        self.out = p.stdout
        self.log = [ln for ln in p.stdout.splitlines() if ln.startswith("LOG ") and "came as near as" not in ln]
        end = re.search(r"END images (-?\d+) failed (\d+)", p.stdout)
        self.end = end and end.groups()
        return {int(s): (int(r), int(m)) for s, r, m in re.findall(r"DLSS scene (\d+) reset (\d) moving (\d)", p.stdout)}

    def test_a_camera_that_follows_the_hero_keeps_its_history(self):
        # 200 degrees a second is the right stick held over, 600 the same at CAMERA_SPEED=300 (measured on 2026-11-30)
        for mode, n in [("follow", 40), ("lunge:90", 40), ("lunge:45", 40), ("lunge:30", 40)] + [(f"orbit:{turn}:{fps}", 200) for turn in (200, 600) for fps in (20, 30, 60, 90, 120)]:
            with self.subTest(mode):
                got = self.scenes(mode)
                self.assertEqual(len(got), n)
                self.assertEqual([s for s, (r, _) in got.items() if r and s > 2], [], self.log[-3:])
                self.assertTrue(all(m for s, (_, m) in got.items() if s > 1))

    def test_an_attacks_fast_zoom_keeps_its_history(self):
        """Seen in the training field: a special attack's close-up goes up to 1.22 times a scene, some scenes in a row."""
        got = self.scenes("attack-zoom")
        self.assertEqual([s for s, (r, _) in got.items() if r and s > 2], [], self.log[-3:])

    def test_a_cut_starts_a_new_history(self):
        for mode in ("cut", "turn-cut", "zoom-cut", "step-cut"):
            with self.subTest(mode):
                got = self.scenes(mode)
                self.assertEqual(got[20], (1, 0), "(reset, motion) of the first scene after the cut")
                self.assertEqual([s for s, (r, _) in got.items() if r and s > 2], [20])
                self.assertEqual(sum("a new history" in ln for ln in self.log), 1, self.log)   # TEMPORAL_LOG

    def test_scenes_that_take_turns_do_not_take_each_other_s_history(self):
        got = self.scenes("players")
        self.assertEqual(len(got), 600)
        self.assertEqual({v for s, v in got.items()}, {(1, 0)})

    def split(self, mode, **env):
        """Two players: {(scene, 0 the upper or 1 the lower half): what DLSS and the motion pass got}, checked for what
        holds in every scene: where the halves lie, and one jitter for the draws, the motion pass and the upscaler."""
        self.scenes(mode, **env)
        w, h = map(int, env.get("SCENE", "2560x1440").split("x"))
        half = {}
        for n, x, y, pw, ph, gx, gy, history, drop, expo, jitter, mx, my in re.findall(
                r"MOTION scene (\d+) part (\d+),(\d+) (\d+)x(\d+) groups (\d+)x(\d+) history (\d) drop (\d) expo (\d) "
                r"jitter (\S+) moves (\S+),(\S+)", self.out):
            if int(ph) == h:
                continue   # one camera
            self.assertEqual((x, int(y) % (h // 2), int(pw), int(ph)), ("0", 0, w, h // 2))
            self.assertEqual((int(gx), int(gy)), (-(-w // 8), -(-h // 2 // 8)))
            half[int(n), int(y) * 2 // h] = {"history": int(history), "drop": int(drop), "jitter": jitter, "x": float(mx),
                                             "y": float(my), "expo": int(expo)}
        for n, reset, moving, x, y, part, of, out, jitter, looks, last in re.findall(
                r"HALF \d scene (\d+) reset (\d) moving (\d) part (\d+),(\d+) (\S+) of (\S+) out (\S+) jitter (\S+) looks (\S+) "
                r"from (\d)", self.out):
            self.assertEqual((x, part, of, out), ("0", f"{w}x{h // 2}", f"{w}x{h}", "2560x720"))
            half[int(n), int(y) * 2 // h].update(reset=int(reset), moving=int(moving), looks=float(looks), told=jitter,
                                                 last=int(last))
        for n, told in re.findall(r"FSR scene (\d+) .* jitter (\S+)", self.out):
            for lower in (0, 1):
                if (int(n), lower) in half:
                    half[int(n), lower]["told"] = told
        for (n, lower), e in half.items():
            self.assertEqual(e["jitter"], e["told"], n)
            draws = set(re.findall(rf"DRAWN {lower + 1} scene {n} by (\S+) clip", self.out))
            self.assertEqual(bool(draws), n > 1, (n, lower))   # the first scene has no jitter
            for at in draws:   # the viewport's place, a float beside 480, against the offset itself
                for a, b in zip(at.split(","), e["told"].split(",")):
                    self.assertAlmostEqual(float(a), float(b), delta=0.001, msg=(n, lower))
        return half

    def test_two_players_halves_move_with_their_own_cameras(self):
        for scene in ("1706x960", "2560x1440", "1280x720"):   # Quality, DLAA and Performance at 2560x1440
            for order in ({}, {"BY_PLAYER": "1"}, {"LOWER_FIRST": "1"}, {"BY_PLAYER": "1", "LOWER_FIRST": "1"}):
                with self.subTest(scene, **order):
                    half = self.split("split", SCENE=scene, **order)
                    self.assertEqual(len(half), 80)
                    # 0.3 degrees and 4 units to the right a scene, 0.5 and 4 to the left: what stands 2000 units ahead moves
                    f = 1 / math.tan(math.radians(20.5)) / (32 / 9) * int(scene.split("x")[0]) / 2
                    right = f * (math.tan(math.radians(0.3)) + 4 * math.cos(math.radians(16)) / 2000)
                    left = f * (math.tan(math.radians(0.5)) + 4 * math.sin(math.radians(60)) / 2000)
                    for (n, lower), e in half.items():
                        self.assertAlmostEqual(e["looks"], -50 - 0.5 * n if lower else 10 + 0.3 * n, delta=0.06)
                        self.assertEqual((e["reset"], e["moving"], e["last"], e["history"]), (0, 1, 1, 1) if n > 1 else (1, 0, 0, 0))
                        self.assertEqual(e["drop"], 0)
                        if n > 1:
                            self.assertAlmostEqual(e["x"], -left if lower else right, delta=0.03 * right, msg=(n, lower))
                            self.assertAlmostEqual(e["y"], 0, delta=0.01)
                    self.assertEqual(sorted(half[2, i]["expo"] for i in (0, 1))[0], 0)   # the exposure is written once
                    shown = re.findall(r"BLIT scene 7 2560x720 to (\S+)", self.out)
                    self.assertEqual(sorted(shown), ["0,0-2560,720", "0,720-2560,1440"])
                    told = [ln for ln in self.log if "two players" in ln]
                    self.assertEqual(len(told), 1, self.log)

    def test_a_cut_in_one_players_half_leaves_the_other_s_history(self):
        for which in (0, 1):
            with self.subTest(which):
                half = self.split(f"split-cut-{which + 1}", SCENE="1706x960")
                self.assertEqual({k for k, e in half.items() if e["reset"]}, {(1, 0), (1, 1), (20, which)})
                self.assertEqual({k for k, e in half.items() if not e["history"]}, {(1, 0), (1, 1), (20, which)})
                self.assertEqual((half[20, which]["x"], half[20, which]["last"]), (0, 0))   # no motion between the two cameras
                told = [ln for ln in self.log if "a new history" in ln]
                self.assertEqual(len(told), 1, self.log)
                self.assertIn(f"for the {('first', 'second')[which]} half at present", told[0])
                # FSR keeps one history for the picture: every pixel of the half is sent out of it, none of the other's
                half = self.split(f"split-cut-{which + 1}", SCENE="1706x960", FSR="1")
                self.assertEqual({int(n) for n in re.findall(r"FSR scene (\d+) reset 1", self.out)}, {1})
                self.assertEqual({k for k, e in half.items() if e["history"] == 2}, {(20, which)})
                self.assertEqual({e["drop"] for e in half.values()}, {3})   # and nothing comes over the border

    def test_a_cut_in_both_halves_starts_a_new_history(self):
        half = self.split("split-cut-both", SCENE="1706x960")
        self.assertEqual({k for k, e in half.items() if e["reset"]}, {(n, i) for n in (1, 20) for i in (0, 1)})
        self.split("split-cut-both", SCENE="1706x960", FSR="1")
        self.assertEqual({int(n) for n in re.findall(r"FSR scene (\d+) reset 1", self.out)}, {1, 20})

    def test_between_one_player_and_two_a_new_history_starts(self):
        half = self.split("split-to-one", SCENE="1706x960")
        self.assertEqual({n for n, _ in half}, set(range(1, 20)))
        got = {int(n): (r, m) for n, r, m in re.findall(r"DLSS scene (\d+) reset (\d) moving (\d)", self.out)}
        self.assertEqual(got, {n: ("0", "1") if n > 20 else ("1", "0") for n in range(20, 41)})
        self.assertEqual(sum("one camera for the whole picture again" in ln for ln in self.log), 1, self.log)
        half = self.split("split-from-one", SCENE="1706x960")
        self.assertEqual({k for k, e in half.items() if e["reset"]}, {(20, 0), (20, 1)})
        for mode in ("split-to-one", "split-from-one"):
            self.split(mode, SCENE="1706x960", FSR="1")
            self.assertEqual({int(n) for n in re.findall(r"FSR scene (\d+) reset 1", self.out)}, {1, 20}, mode)

    def test_fsr_is_told_the_field_of_view_of_both_halves_together(self):
        self.split("split", SCENE="1706x960", FSR="1")
        fov = {float(f) for f in re.findall(r"FSR scene \d+ reset \d fov (\S+)", self.out)}
        self.assertEqual(fov, {round(2 * math.degrees(math.atan(2 * math.tan(math.radians(20.5)))), 2)})

    def test_frame_generation_rests_with_two_players(self):
        """It takes one camera a frame. The menu's note follows vk_temporal_feeds_fg."""
        for env in ({"FG": "1"}, {"FG": "1", "FSR": "1"}, {"FG": "1", "FG_ALONE": "1"}):
            with self.subTest(**env):
                self.scenes("split-from-one", SCENE="1706x960", **env)
                self.assertEqual([int(n) for n in re.findall(r"FG scene (\d+)", self.out)], list(range(1, 20)))
                feeds = {int(n): int(v) for n, v in re.findall(r"FEEDS scene (\d+) (\d)", self.out)}
                self.assertEqual(feeds, {n: int(n < 20) for n in range(1, 41)})
                self.assertTrue(any("frame generation rests" in ln for ln in self.log), self.log)
                self.scenes("split-to-one", SCENE="1706x960", **env)
                got = {int(n): int(r) for n, r in re.findall(r"FG scene (\d+) reset (\d)", self.out)}
                self.assertEqual(got, {n: int(n == 20) for n in range(20, 41)})

    def test_one_camera_moves_the_whole_picture_as_before(self):
        got = self.scenes("one-half")   # a half is lit and no other
        self.assertEqual((len(got), [s for s, (r, _) in got.items() if r and s > 1]), (40, []))
        self.assertEqual(sum("covers 2560x720 at 0,0 of 2560x1440 and no other half was lit" in ln for ln in self.log), 1, self.log)
        for mode in ("follow", "refused"):   # one player, 40 scenes and 4000
            self.scenes(mode)
            self.assertFalse(any("two players" in ln or "half" in ln for ln in self.log), self.log)

    def test_a_scene_after_a_movie_starts_a_new_history(self):
        got = self.scenes("gap")
        self.assertEqual(got[20], (1, 0), "(reset, motion) of the first scene after 300 presents without one")

    def draws(self, mode, **env):
        """{scene: (shadow, prepass, G-buffer, HUD draw)} (1 jitter, 2 LOD bias) and the bias after the last scene."""
        got = self.scenes(mode, **env)
        lines = re.findall(r"DRAWS scene (\d+) (\d) (\d) (\d) (\d) bias (\S+)", self.out)
        return got, {int(n): tuple(map(int, d)) for n, *d, _ in lines}, float(lines[-1][-1])

    def test_the_scene_s_textures_take_the_bias_of_its_size(self):
        for size, bias in (("1706x960", math.log2(1706 / 2560)), ("1506x848", math.log2(1506 / 2560)), ("1280x720", -1)):
            for env in ({}, {"FSR": "1"}):
                with self.subTest(size, **env):
                    got, draws, lod = self.draws("follow", SCENE=size, **env)
                    self.assertTrue(math.isclose(lod, bias, abs_tol=0.002), lod)
                    self.assertEqual(set(self.out.split("EASU scene 40 replaced ")[1][:1]), {"1"})
                    # the first scene says how large it is; from then on both, and nothing for shadows and HUD
                    self.assertEqual([n for n, d in draws.items() if n > 2 and d != (0, 3, 3, 0)], [], draws)
        _, _, lod = self.draws("follow", SCENE="1280x720", UPSCALE_LOD="-1")
        self.assertEqual(lod, -2)
        for env in ({}, {"SCENE": "1280x720", "UPSCALE_LOD": "none"}):   # a scene of the output's size; and a test
            _, draws, lod = self.draws("follow", **env)
            self.assertEqual((lod, {d for n, d in draws.items() if n > 2}), (0, {(0, 1, 1, 0)}))

    def test_the_bias_stays_in_scenes_without_jitter_and_goes_with_the_upscaler(self):
        _, draws, _ = self.draws("cut", SCENE="1706x960")   # a new history has no say in it
        self.assertEqual({d[2] for n, d in draws.items() if n > 2}, {3})
        got, draws, _ = self.draws("evaluation", SCENE="1706x960")
        self.assertEqual({d[2] & 2 for n, d in draws.items() if 2 < n <= 20 or n > 81}, {2})
        self.assertEqual({d[2] for n, d in draws.items() if 21 <= n < 79}, {0})   # the game's own picture meanwhile
        self.assertIn(2, {d[2] for d in draws.values()})   # the first scene after it: no jitter yet, the bias already

    def test_an_image_refused_while_memory_can_be_given_back_costs_no_scene(self):
        got = self.scenes("refused", MIRRORS="1")
        self.assertEqual(len(got), 4000, self.log[:5])
        self.assertEqual(self.end[0], "9")   # those of the attempt that was refused one are gone

    def test_an_upscaler_that_never_works_again_leaves_the_scene_to_frame_generation(self):
        got = self.scenes("always", FG="1")
        self.assertLess(len(got), 100)
        self.assertEqual(self.end[1], "0")
        self.assertGreater(self.out.count("FG scene"), 5000)

    def test_fsr_is_told_the_camera_s_field_of_view(self):   # up to 0.4.5: 41 degrees whatever it was
        self.scenes("zoom-cut", FSR="1")
        fov = {int(s): float(f) for s, f in re.findall(r"FSR scene (\d+) reset \d fov ([\d.]+)", self.out)}
        self.assertTrue(math.isclose(fov[10], 41, abs_tol=0.05) and math.isclose(fov[30], 20, abs_tol=0.05), fov)

    def test_one_failure_does_not_end_the_upscaler_for_the_run(self):
        for mode in ("refused", "refused-more", "evaluation"):
            with self.subTest(mode):
                got = self.scenes(mode)
                self.assertGreater(len(got), 3000, f"scenes of 4000 that DLSS drew; {self.log[-1]}")

    def test_a_failure_that_lasts_ends_it_and_frees_its_images(self):
        got = self.scenes("always")
        self.assertEqual(self.end[1], "1")
        self.assertLess(len(got), 100)
        self.assertEqual(self.end[0], "0", "work images still allocated with the upscaler off")
        self.assertLess(len(self.log), 20)


if __name__ == "__main__":
    unittest.main()
