"""The temporal path's history and its failures (runtime/vk_temporal.c), run whole against a fake device: the scene of each
frame is the passes and draws the classification looks for (depth prepass, G-buffer, lighting with the camera's block,
the bloom's first draw), and what vk_dlss_dispatch is given is printed. No GPU, no game, no Streamline.

A cut of the camera, or a scene after a movie or a loading screen, must start a new history (DLSS and FSR both ask for
the reset flag there): 0.4.5 hands them the motion from the old camera to the new one with the old picture. The camera of
a battle, turned as fast as the settings allow, must keep it. A work image refused once, or one evaluation that fails,
must not end the upscaler for the rest of the run, and one that never works again leaves the scene to frame generation.
The textures of a scene smaller than the output take the LOD bias of its size in every scene the upscaler draws.

Two players' battle is drawn as in the frame dump of 2026-12-24: a whole scene for each, one after the other, both in the
upper half of the same targets; each then goes to its half of the picture (the grading's scissor), and one dispatch scales
the two together. Each needs its own camera, motion, history and cuts. Up to 0.4.5 the second one's got no jitter and moved
with the first one's camera, or, at the output's size, each took the other's last picture and camera."""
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

static int tell;   // what each scene gets, a line each
static int name(VkImage i);
static int r8, scene_no, images, refuse_at = -1, refuse_n, refuse_from = 4, eval_fail_at = -1, eval_fail_n, eval_fail_of, with_fsr, with_fg;
static int whole_mirrors, refused, twice;   // memory the replay can give back: the refused draw comes once more (vk_exec.c)
static uint64_t clock_ns = 1000000000ull, scene_ns = 16666667, handles = 1000;
void rt_log(const char *fmt, ...) { va_list a; va_start(a, fmt); printf("LOG "); vprintf(fmt, a); va_end(a); printf("\n"); }
__attribute__((noreturn)) void rt_fatal(const char *fmt, ...) { printf("FATAL %s\n", fmt); exit(70); }
int rt_knob(const char *name, const char *def) { return !strcmp(name, "TEMPORAL_LOG") || (strcmp(def, "0") && !(getenv("PLAIN") && !strcmp(name, "TEMPORAL_REACTIVE"))); }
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
VkResult vk_mem_refused(VkResult r) { refused |= r != VK_SUCCESS; if (r != VK_SUCCESS) printf("REFUSAL told\n"); return r; }
int vk_exec_leave_out(void) { return whole_mirrors && refused && !twice; }
void rec_drain(void) {}
static VkImage image_of(VkImageView v);
static VkImage motion_to, history_from, bound[10];
void rec_push(PFN_vkCmdPushDescriptorSetKHR fn, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t set, uint32_t n,
              const VkWriteDescriptorSet *w) {
    (void)fn, (void)cb, (void)bp, (void)l, (void)set;
    for (uint32_t i = 0; i < n; i++) {
        bound[w[i].dstBinding] = image_of(w[i].pImageInfo->imageView);
        if (w[i].dstBinding == 1) motion_to = image_of(w[i].pImageInfo->imageView);
        if (w[i].dstBinding == 3) history_from = image_of(w[i].pImageInfo->imageView);
    }
}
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
void rc_vkCmdBlitImage(VkCommandBuffer a, VkImage b, VkImageLayout c, VkImage d, VkImageLayout e, uint32_t f, const VkImageBlit *g, VkFilter h) {
    (void)a, (void)c, (void)e, (void)f, (void)h;
    if (tell)
        printf("BLIT picture %d image %d rows %d-%d to image %d rows %d-%d of %d\n", scene_no, name(b), g->srcOffsets[0].y, g->srcOffsets[1].y,
               name(d), g->dstOffsets[0].y, g->dstOffsets[1].y, g->dstOffsets[1].x); }
void rc_vkCmdClearColorImage(VkCommandBuffer a, VkImage b, VkImageLayout c, const VkClearColorValue *d, uint32_t e, const VkImageSubresourceRange *f) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f; }
void rc_vkCmdCopyImage(VkCommandBuffer a, VkImage b, VkImageLayout c, VkImage d, VkImageLayout e, uint32_t f, const VkImageCopy *g) {
    (void)a, (void)c, (void)e, (void)f;
    if (tell) printf("COPY picture %d image %d row %d to %d %ux%u\n", scene_no, name(b), g->srcOffset.y, name(d), g->extent.width, g->extent.height); }
// the motion pass's constants, as temporal_mv.comp declares them
static struct { float r[16], size[2], jitter[2], pjitter[2], history, tolerance; uint32_t chars, drop, expo; } pushed;
static struct { float size[2], out_size[2], jitter[2]; uint32_t step; int32_t row; } fsr3;   // and those of temporal_reactive.comp
static uint32_t pushed_n;
static int player_now;   // whose scene the fixture draws: 1 or 2, 0 with one player
static VkImage motion_to, history_from, bound[10];
void rc_vkCmdDispatch(VkCommandBuffer a, uint32_t x, uint32_t y, uint32_t z) {
    (void)a, (void)z;
    if (!tell) return;
    if (pushed_n == sizeof fsr3) {
        printf("STEP%u picture %d size %gx%g to %gx%g groups %ux%u jitter %.4f,%.4f row %d color %d last %d into %d and %d on %d\n", fsr3.step, scene_no,
               fsr3.size[0], fsr3.size[1], fsr3.out_size[0], fsr3.out_size[1], x, y, fsr3.jitter[0], fsr3.jitter[1], fsr3.row,
               name(bound[0]), name(bound[1]), name(bound[6]), name(bound[7]), name(bound[8]));
        return;
    }
    // the motion it gives a surface 2000 units away in the middle of the picture, as the shader works it out
    float d = 64.0f / 2000 - 64.0f / 210000, c[4];
    for (int k = 0; k < 4; k++) c[k] = d * pushed.r[8 + k] + pushed.r[12 + k];
    printf("MOTION picture %d player %d size %gx%g groups %ux%u history %g jitter %.4f,%.4f moves %.2f,%.2f into %d from %d\n", scene_no,
           player_now, pushed.size[0], pushed.size[1], x, y, pushed.history, pushed.jitter[0], pushed.jitter[1],
           c[0] / c[3] * 0.5f * pushed.size[0], -c[1] / c[3] * 0.5f * pushed.size[1], name(motion_to), name(history_from));
}
void rc_vkCmdPipelineBarrier2(VkCommandBuffer a, const VkDependencyInfo *d) { (void)a, (void)d; }
void rc_vkCmdPushConstants(VkCommandBuffer a, VkPipelineLayout l, VkShaderStageFlags s, uint32_t o, uint32_t n, const void *p) {
    (void)a, (void)l, (void)s;
    if ((pushed_n = n) == sizeof fsr3) memcpy(&fsr3, p, n);
    else memcpy((char *)&pushed + o, p, n < sizeof pushed ? n : sizeof pushed); }
#define NEW(T) ((T)(uintptr_t)++handles)
VKAPI_ATTR VkResult VKAPI_CALL vkCreateComputePipelines(VkDevice d, VkPipelineCache c, uint32_t n, const VkComputePipelineCreateInfo *i, const VkAllocationCallbacks *a, VkPipeline *o) { (void)d, (void)c, (void)n, (void)i, (void)a; *o = NEW(VkPipeline); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorSetLayout(VkDevice d, const VkDescriptorSetLayoutCreateInfo *i, const VkAllocationCallbacks *a, VkDescriptorSetLayout *o) { (void)d, (void)i, (void)a; *o = NEW(VkDescriptorSetLayout); return VK_SUCCESS; }
static struct { VkImageView v; VkImage i; } made[4096];   // the view of each work image
static int name(VkImage i) { return (int)(uintptr_t)i; }
static VkImage image_of(VkImageView v) { for (int i = 0; i < 4096; i++) if (made[i].v == v) return made[i].i; return VK_NULL_HANDLE; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateImageView(VkDevice d, const VkImageViewCreateInfo *i, const VkAllocationCallbacks *a, VkImageView *o) {
    static int n;
    (void)d, (void)a;
    *o = NEW(VkImageView), made[n].v = *o, made[n].i = i->image, n = (n + 1) % 4095;
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreatePipelineLayout(VkDevice d, const VkPipelineLayoutCreateInfo *i, const VkAllocationCallbacks *a, VkPipelineLayout *o) { (void)d, (void)i, (void)a; *o = NEW(VkPipelineLayout); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSampler(VkDevice d, const VkSamplerCreateInfo *i, const VkAllocationCallbacks *a, VkSampler *o) { (void)d, (void)i, (void)a; *o = NEW(VkSampler); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateShaderModule(VkDevice d, const VkShaderModuleCreateInfo *i, const VkAllocationCallbacks *a, VkShaderModule *o) { (void)d, (void)i, (void)a; *o = NEW(VkShaderModule); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroyImageView(VkDevice d, VkImageView v, const VkAllocationCallbacks *a) { (void)d, (void)v, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroyShaderModule(VkDevice d, VkShaderModule v, const VkAllocationCallbacks *a) { (void)d, (void)v, (void)a; }
VkResult vmaCreateImage(VmaAllocator v, const VkImageCreateInfo *i, const VmaAllocationCreateInfo *c, VkImage *img, VmaAllocation *m, VmaAllocationInfo *o) {
    (void)v, (void)i, (void)c, (void)o;
    if (getenv("REFUSE_R8") && (i->format == VK_FORMAT_R8_UNORM) && ++r8 == atoi(getenv("REFUSE_R8"))) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    if (refuse_at >= 0 && scene_no >= refuse_at && images >= refuse_from && refuse_n > 0) { refuse_n--; return VK_ERROR_OUT_OF_DEVICE_MEMORY; }
    *img = NEW(VkImage), *m = NEW(VmaAllocation), images++;
    return VK_SUCCESS;
}
void vmaDestroyImage(VmaAllocator v, VkImage img, VmaAllocation m) { (void)v, (void)img, (void)m; images--; }
int vk_dlss_wanted(void) { return !with_fsr && !getenv("FG_ALONE"); }
int vk_dlss_available(void) { return 1; }
const char *vk_dlss_quality(void) { return "native"; }
int vk_ffx_wanted(void) { return with_fsr; }
int vk_ffx_available(void) { return with_fsr; }
int vk_ffx_takes_reactive(void) { return !getenv("FSR4"); }
const char *vk_ffx_version(void) { return ""; }
__typeof__(vk_ffx_create) vk_ffx_create;
__typeof__(vk_ffx_create(0, 0, 0, 0, 0, 0, 0)) vk_ffx_create(uint32_t a, uint32_t b, uint32_t c, uint32_t d, int e, int f, int g) { (void)a, (void)b, (void)c, (void)d, (void)e, (void)f, (void)g; static char contexts[256]; static int n; images++; return tell ? (void *)((uintptr_t)contexts + 256 - (uintptr_t)contexts % 256 + (uintptr_t)(++n & 0xff)) : (void *)&images; }
int vk_ffx_dispatch(void *c, VkCommandBuffer cb, const VkFfxDispatch *d) {
    (void)c, (void)cb;
    printf("FSR scene %d reset %d fov %.2f\n", scene_no, d->reset, d->fov_y * 180 / 3.14159265358979);
    if (tell) printf("AFTER picture %d %.2f ms\nMASKS picture %d reactive %d %ux%u composition %d %ux%u\n", scene_no, d->dt_ms, scene_no, name(d->reactive.image),
                     d->reactive.width, d->reactive.height, name(d->composition.image), d->composition.width, d->composition.height);
    if (tell) printf("GIVEN picture %d run %d reset %d color %d %ux%u motion %d out %d %ux%u jitter %.4f,%.4f moving 0 looks 0 last 0\n", scene_no,
                     (int)(uintptr_t)c & 0xff, d->reset, name(d->color.image), d->color.width, d->color.height, name(d->mv.image),
                     name(d->out.image), d->out.width, d->out.height, d->jx, d->jy);
    return 1;
}
void vk_ffx_release(void *c) { if (c) images--; }
int vk_fg_available(void) { return with_fg; }
int vk_fg_wanted(void) { return with_fg; }
int vk_fg_scene(VkCommandBuffer cb, const VkDlssDispatch *d) { (void)cb; printf("FG scene %d reset %d\n", scene_no, d->reset); return 1; }
void vk_dlss_release(int player) { printf("RELEASE player %d in picture %d\n", player + 1, scene_no); }
static int ran;
int vk_dlss_dispatch(VkCommandBuffer cb, const VkDlssDispatch *d) {
    (void)cb;
    if (eval_fail_at >= 0 && scene_no >= eval_fail_at && eval_fail_n > 0 && d->player == eval_fail_of) { eval_fail_n--; return 0; }
    printf("DLSS scene %d reset %d moving %d\n", scene_no, d->reset, d->moving);
    if (tell) printf("GIVEN picture %d run %d reset %d color %d %ux%u motion %d out %d %ux%u jitter %.4f,%.4f moving %d looks %.1f last %d\n", scene_no,
                     d->player, d->reset, name(d->color.image), d->color.width, d->color.height, name(d->mv.image), name(d->out.image),
                     d->out.width, d->out.height, d->jx, d->jy, d->moving, atan2(d->vp[3], d->vp[11]) * 180 / 3.14159265358979, d->prev_vp != NULL);
    return ran = 1;
}
void vk_exec_barrier(VkExec *ex) { ex->in_pass = 0; }
void vk_exec_draw_new_cb(void) {}
void vk_exec_pass_begin(VkExec *ex) { ex->in_pass = 1; }
static uint64_t origin;
uint64_t vk_exec_fragment_origin(const VkExec *ex) { (void)ex; return origin; }
VkImageView vk_exec_target_view(const VkTexImage *img, VkFormat format, VkImageViewType type, uint32_t aspect, uint32_t level, uint32_t layer, uint32_t layers, int blocks) {
    (void)format, (void)type, (void)aspect, (void)level, (void)layer, (void)layers, (void)blocks;
    VkImageView v = NEW(VkImageView);
    if (img->image) made[4095].v = v, made[4095].i = img->image;   // the finished picture's, for the step that puts the names back
    return v; }
static VkTexImage img_easu[2];   // its input and output, handles 1 and 2 of the compute stage
const VkTexImage *vk_texture_by_id(const dpool_ref *p, int id, view_t *v, int *has) {
    static const VkTexImage exposure = {.image = (VkImage)13, .format = VK_FORMAT_R32_SFLOAT, .width = 4, .height = 1, .depth = 1};
    return (void)p, (void)v, *has = 0, id == 1 || id == 2 ? &img_easu[id - 1] : id == 3 ? &exposure : NULL; }

// the camera's block: vec4 [11] the position, [12..15] the view-projection (row vectors, reversed Z)
static float block[20];
int vk_exec_ubo_read(const VkExec *ex, int stage, int slot, uint64_t off, void *out, size_t n) {
    (void)ex;
    if (stage != 1 || slot || off != CAM_OFF || n != sizeof block) return 0;
    memcpy(out, block, n);
    return 1;
}
static double shape = 16 / 9.0;   // the camera's: 32:9 for a player's half of a 16:9 picture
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
static VkTexImage img_light = {.image = (VkImage)4}, img_depth, img_g[2], img_bloom, img_done = {.image = (VkImage)11};   // img_done: the tone-mapped picture
static VkExecTarget target(VkTexImage *i, uintptr_t h, VkFormat f, uint32_t w, uint32_t hh) {
    return (VkExecTarget){.image = (VkImage)h, .format = f, .width = w, .height = hh, .samples = 1, .layers = 1, .img = i};
}
static VkRect2D scissor;
VkRect2D vk_exec_scissor(const VkExec *ex) { (void)ex; return scissor; }
// A picture of two players as the game draws it (passes 2 to 203 of the dump): scenes 1 and 2 in the upper half of the same
// targets, each to its bloom and its grading, then the scaling, once.
static float blocks[2][20];
static void two_players(void) {
    static VkExec ex;
    if (getenv("EXPOSURE")) ex.tex[1][2] = 3;
    uint32_t h = sh / 2;
    scene_no++, clock_ns += scene_ns, refused = twice = 0;
    VkExecTarget z = target(&img_depth, 1, FMT_DEPTH, sw, sh), none = {0}, light = target(&img_light, 4, FMT_LIGHT, sw, sh);
    for (player_now = 1; player_now <= 2; player_now++) {
        int moved[8], n = 0;
        memcpy(block, blocks[player_now - 1], sizeof block);
        if (player_now == 2) clock_ns += 1000000;
        ex.has_vp = 1, ex.vp[0][0] = ex.vp[0][1] = 0, ex.vp[0][2] = (float)sw, ex.vp[0][3] = (float)h, scissor = (VkRect2D){{0, 0}, {sw, sh}};
        ex.depth = z, ex.pass_ncolor = 0;                              // 0008: the depth prepass
        vk_temporal_pass(&ex), moved[n++] = vk_temporal_draw(&ex, NULL, 300);
        ex.color[0] = target(&img_g[0], 2, FMT_T0, sw, sh), ex.color[1] = target(&img_g[1], 3, FMT_T1, sw, sh);
        ex.color[2] = target(&img_light, 7, FMT_LIGHT, sw, sh), ex.pass_ncolor = 3;   // 0010 to 0023: the G-buffer
        vk_temporal_pass(&ex), moved[n++] = vk_temporal_draw(&ex, NULL, 300);
        ex.color[0] = light, ex.pass_ncolor = 1, ex.ubo[1][0].size = 0x600;   // 0040: the lighting
        vk_temporal_pass(&ex);
        for (int i = 0; i < 4 - player_now; i++) moved[n++] = 4 | vk_temporal_draw(&ex, NULL, 6);
        ex.pass_ncolor = 0, ex.vp[0][3] = (float)sh;                   // 0044: a depth pass between lighting and bloom
        vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 6);
        ex.color[0] = light, ex.pass_ncolor = 1, ex.vp[0][3] = (float)h;      // 0050 to 0088: effects and transparents
        vk_temporal_pass(&ex), moved[n++] = vk_temporal_draw(&ex, NULL, 300);
        float x = 0, y = 0;
        vk_temporal_viewport(&x, &y);
        printf("DRAWN picture %d player %d by %.4f,%.4f:", scene_no, player_now, x, y);
        for (int i = 0; i < n; i++) printf(" %d", moved[i] & 4 ? moved[i] & 1 : 10 + moved[i]);   // 1x: a draw of the scene's
        ex.color[0] = target(&img_bloom, 5, FMT_LIGHT, sw / 2, sh / 2), ex.depth = none;       // 0091: the bloom's first draw
        ex.vp[0][2] = (float)(sw / 2), ex.vp[0][3] = (float)h, scissor.extent = (VkExtent2D){sw / 2, h / 2};
        printf("\n");
        vk_temporal_pass(&ex), origin = HWAOI_BLOOM_FS_ORIGIN;
        vk_temporal_draw(&ex, NULL, 3);
        if (vk_exec_leave_out()) twice = 1, vk_temporal_draw(&ex, NULL, 3);
        origin = 0, ex.color[0] = light, ex.vp[0][2] = (float)sw, ex.vp[0][3] = (float)sh, scissor.extent = (VkExtent2D){sw, h};
        vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 3);         // 0104: the bloom put into the scene colour
        if (!getenv("NO_GRADE")) {
            ex.color[0] = target(&img_light, 8, FMT_LIGHT, sw, sh), scissor.offset.y = player_now == 2 ? (int)h : 0;
            vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 3);     // 0108, 0195: the grading, into the player's half
        }
        ex.color[0] = target(&img_done, 11, FMT_T0, sw, sh), ex.depth = target(&img_depth, 9, FMT_DEPTH, 2560, 1440);
        vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 3);         // 0109, 0196: the tone map
        ex.depth = z, ex.vp[0][1] = player_now == 2 ? (float)h : 0, ex.vp[0][3] = (float)h;    // 0114, 0200: markers and names
        for (int again = 0; again < 2; again++) vk_temporal_pass(&ex);  // two passes, 0200 and 0201
        printf("MARKERS picture %d player %d %d\n", scene_no, player_now, vk_temporal_draw(&ex, NULL, 300));
        printf("FEEDS picture %d %d\n", scene_no, vk_temporal_feeds_fg());
    }
    player_now = 0;
    if (sw < 2560) {
        static const GfxShaderRes res;
        const VkPipeBinding b[2] = {{.kind = GFX_RES_TEX, .res = &res}, {.kind = GFX_RES_IMG, .res = &res}};
        const VkPipeInfo info = {.n_bindings = 2, .bindings = b};
        const int32_t groups[3] = {160, 90, 1};
        img_easu[0] = (VkTexImage){.image = (VkImage)11, .format = VK_FORMAT_R8G8B8A8_SRGB, .width = sw, .height = sh};
        img_easu[1] = (VkTexImage){.image = (VkImage)12, .format = VK_FORMAT_R8G8B8A8_SRGB, .width = 2560, .height = 1440};
        ex.tex[5][0] = 1, ex.img[5][0] = 2;
        printf("EASU scene %d replaced %d\n", scene_no, vk_temporal_dispatch(&ex, NULL, &info, groups));
        img_easu[0] = img_easu[1];                                     // 0202: the sharpening, as many groups
        if (vk_temporal_dispatch(&ex, NULL, &info, groups)) printf("SHARPENING replaced\n");
    }
    ex.color[0] = target(&img_bloom, 10, FMT_T0, 3840, 2160), ex.depth = target(&img_depth, 9, FMT_DEPTH, 2560, 1440);   // the HUD
    vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 300);
    gfx_counters.frames++;
    vk_temporal_present();
}
static int views = 1;   // scenes a picture
static void scene(void) {
    static VkExec ex;
    if (getenv("EXPOSURE")) ex.tex[1][2] = 3;
    scene_no++, clock_ns += scene_ns, refused = twice = 0;
    VkExecTarget z = target(&img_depth, 1, FMT_DEPTH, sw, sh), none = {0};
    ex.depth = target(&img_depth, 9, FMT_DEPTH, 2048, 2048), ex.pass_ncolor = 0;      // a shadow map
    vk_temporal_pass(&ex);
    int shadow = vk_temporal_draw(&ex, NULL, 300);
    ex.depth = z, ex.pass_ncolor = 0;                                   // the depth prepass
    vk_temporal_pass(&ex);
    int prepass = vk_temporal_draw(&ex, NULL, 300);
    ex.color[0] = target(&img_g[0], 2, FMT_T0, sw, sh), ex.color[1] = target(&img_g[1], 3, FMT_T1, sw, sh);
    ex.color[2] = target(&img_light, 4, FMT_LIGHT, sw, sh), ex.pass_ncolor = 3;   // the G-buffer
    vk_temporal_pass(&ex);
    int gbuffer = vk_temporal_draw(&ex, NULL, 300);
    ex.color[0] = ex.color[2], ex.pass_ncolor = 1;                      // the lighting
    vk_temporal_pass(&ex);
    ex.ubo[1][0].size = 0x500;
    ex.has_vp = 1, ex.vp[0][2] = (float)sw, ex.vp[0][3] = (float)sh;
    vk_temporal_draw(&ex, NULL, 6), vk_temporal_draw(&ex, NULL, 300);
    ex.color[0] = target(&img_bloom, 5, FMT_LIGHT, sw / 2, sh / 2), ex.depth = none;       // the bloom's first draw
    vk_temporal_pass(&ex);
    origin = HWAOI_BLOOM_FS_ORIGIN, ran = 0;
    vk_temporal_draw(&ex, NULL, 3);
    if (vk_exec_leave_out()) twice = 1, vk_temporal_draw(&ex, NULL, 3);
    origin = 0;
    if (sw < 2560) {   // the tone map, the markers and names in two passes, and the game's upscale
        ex.color[0] = target(&img_done, 11, FMT_T0, sw, sh), ex.depth = target(&img_depth, 9, FMT_DEPTH, 2560, 1440), ex.pass_ncolor = 1;
        vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 3), ex.depth = z;
        vk_temporal_pass(&ex), vk_temporal_draw(&ex, NULL, 300), vk_temporal_pass(&ex);
        static const GfxShaderRes res;
        const VkPipeBinding b[2] = {{.kind = GFX_RES_TEX, .res = &res}, {.kind = GFX_RES_IMG, .res = &res}};
        const VkPipeInfo info = {.n_bindings = 2, .bindings = b};
        const int32_t groups[3] = {160, 90, 1};
        ex.depth = none;
        img_easu[0] = (VkTexImage){.image = (VkImage)11, .format = VK_FORMAT_R8G8B8A8_SRGB, .width = sw, .height = sh};
        img_easu[1] = (VkTexImage){.image = (VkImage)12, .format = VK_FORMAT_R8G8B8A8_SRGB, .width = 2560, .height = 1440};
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
    tell = getenv("TELL") != NULL;
    if (!strncmp(mode, "split", 5)) {   // a battle of two players, 40 pictures: the cameras turn opposite ways, 0.3 and 0.5 degrees each
        tell = 1;
        if (!strcmp(mode, "split-refused")) refuse_at = 1, refuse_n = 1, refuse_from = 12;   // an image of the second player's
        if (!strcmp(mode, "split-evaluation-1") || !strcmp(mode, "split-evaluation-2")) eval_fail_at = 20, eval_fail_n = 1, eval_fail_of = mode[17] - '1';
        for (int i = 1, n = refuse_n || eval_fail_n ? 200 : 40; i <= n; i++) {
            int two = !strcmp(mode, "split-to-one") ? i < 20 : !strcmp(mode, "split-from-one") ? i >= 20 : !strcmp(mode, "split-film") ? i < 20 || i > 24 : 1;
            double cut = i >= 20 ? 140 : 0;
            shape = 32 / 9.0;
            camera(1000 + 4 * i, 300, 0, 10 + 0.3 * i + (strstr(mode, "cut-1") || strstr(mode, "cut-both") ? cut : 0), 41);
            memcpy(blocks[0], block, sizeof block);
            camera(1000, 300, 200 - 4 * i, -50 - 0.5 * i - (strstr(mode, "cut-2") || strstr(mode, "cut-both") ? cut : 0), 41);
            memcpy(blocks[1], block, sizeof block);
            shape = 16 / 9.0;
            camera(1000 + 4 * i, 300, 0, 10 + 0.3 * i, 41);
            if (two) two_players();
            else scene(), printf("FEEDS picture %d %d\n", scene_no, vk_temporal_feeds_fg());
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

    def test_whole_scenes_that_take_turns_do_not_take_each_other_s_history(self):
        got = self.scenes("players")
        self.assertEqual(len(got), 600)
        self.assertEqual({v for s, v in got.items()}, {(1, 0)})
        for mode in ("players", "follow", "refused"):
            self.scenes(mode)
            self.assertFalse(any("two players" in ln for ln in self.log), self.log)

    def split(self, mode, **env):
        """Two players: {(picture, player): what the motion pass and the upscaler got}, checked for what holds in every
        picture: each player's scene has images of its own, the same in every picture; its draws, motion pass and upscaler
        have one jitter; its half of the picture goes in and comes back to its place."""
        self.scenes(mode, **env)
        w, h = map(int, env.get("SCENE", "2560x1440").split("x"))
        got = {}
        for n, player, size, gx, gy, history, jitter, x, y, into, since in re.findall(
                r"MOTION picture (\d+) player ([12]) size (\S+) groups (\d+)x(\d+) history (\d) jitter (\S+) moves (\S+),(\S+) into (\d+) "
                r"from (\d+)", self.out):
            self.assertEqual((size, int(gx), int(gy)), (f"{w}x{h // 2}", -(-w // 8), -(-h // 2 // 8)))
            got[int(n), int(player)] = {"history": int(history), "jitter": jitter, "x": float(x), "y": float(y), "own": (into, since)}
        two = {n for n, _ in got}
        given = {n: re.findall(rf"GIVEN picture {n} run (\d+) reset (\d) color (\d+) (\S+) motion (\d+) out (\d+) (\S+) jitter (\S+) moving (\d) "
                               r"looks (\S+) last (\d)", self.out) for n in two}
        for n in two:
            self.assertEqual(len(given[n]), 2, n)
            blits = re.findall(rf"BLIT picture {n} image (\d+) rows (\S+) to image (\d+) rows (\S+) of (\d+)", self.out)
            for player, (run, reset, color, size, motion, out, shown, jitter, moving, looks, last) in enumerate(given[n], 1):
                e = got[n, player]
                e.update(run=run, reset=int(reset), moving=int(moving), looks=float(looks), last=int(last))
                e["own"] += (color, motion, out)
                self.assertEqual((size, shown), (f"{w}x{h // 2}", "2560x720"))
                self.assertEqual(jitter, e["jitter"], (n, player))
                drawn = re.search(rf"DRAWN picture {n} player {player} by (\S+): (.*)", self.out)
                jittered = {d for d in drawn[2].split() if len(d) == 2}, {d for d in drawn[2].split() if len(d) == 1}
                self.assertEqual(jittered[1], {"0"})                # the lighting's own draws stay
                if n > min(two) + 1:   # ... and every other one of both scenes takes the offset, and the LOD bias of a smaller scene
                    self.assertEqual((drawn[1], jittered[0]), (jitter, {"13" if w < 2560 else "11"}), (n, player))
                # smaller: the game's one picture of both, back into the upscaled one; else the lighting target, both in its upper half
                source, target, row = ("11", "12", player - 1) if w < 2560 else ("4", "4", 0)
                taken = (source, f"{row * h // 2}-{(row + 1) * h // 2}", color, f"0-{h // 2}", str(w))
                if "FSR" in env and w < 2560:   # FSR 3: from the copy of its half without names
                    copy = re.search(rf"COPY picture {n} image 11 row {row * h // 2} to (\d+) {w}x{h // 2}\n", self.out)
                    taken = (copy[1], f"0-{h // 2}", *taken[2:])
                self.assertIn(taken, blits)
                self.assertIn((out, "0-720", target, f"{row * 720}-{(row + 1) * 720}", "2560"), blits)
            self.assertFalse(set(got[n, 1]["own"]) & set(got[n, 2]["own"]), n)
        self.assertFalse(re.search(r"MARKERS picture \d+ player \d [^0]|SHARPENING", self.out))
        return got

    ALL = [(scene, env) for scene in ("1706x960", "1280x720", "2560x1440") for env in ({}, {"FSR": "1"})]

    def test_two_players_scenes_move_with_their_own_cameras(self):
        for scene, env in self.ALL:
            with self.subTest(scene, **env):
                got = self.split("split", SCENE=scene, **env)
                self.assertEqual(len(got), 80)
                # 0.3 degrees and 4 units to the right a picture, 0.5 and 4 to the left: what stands 2000 units ahead moves
                f = 1 / math.tan(math.radians(20.5)) / (32 / 9) * int(scene.split("x")[0]) / 2
                right = f * (math.tan(math.radians(0.3)) + 4 * math.cos(math.radians(16)) / 2000)
                left = f * (math.tan(math.radians(0.5)) + 4 * math.sin(math.radians(60)) / 2000)
                for (n, player), e in got.items():
                    self.assertEqual((e["reset"], e["history"]), (0, 1) if n > 1 else (1, 0), (n, player))
                    if not env:
                        self.assertAlmostEqual(e["looks"], -50 - 0.5 * n if player == 2 else 10 + 0.3 * n, delta=0.06)
                        self.assertEqual((e["moving"], e["last"]), (n > 1, n > 1))
                    if n > 1:
                        self.assertAlmostEqual(e["x"], right if player == 1 else -left, delta=0.03 * right, msg=(n, player))
                        self.assertAlmostEqual(e["y"], 0, delta=0.01)
                for player in (1, 2):   # the last picture's depth and the upscaler's history are the same scene's
                    self.assertEqual(len({(e["run"], *e["own"]) for (_, p), e in got.items() if p == player}), 1)
                self.assertNotEqual(got[9, 1]["run"], got[9, 2]["run"])
                after = {ms for n, ms in re.findall(r"AFTER picture (\d+) (\S+) ms", self.out) if int(n) > 1}
                self.assertEqual(after, {"17.67"} if env else set())   # since its own last scene, not the other player's
                self.assertEqual(sum("pictures of two players" in ln and "1 for player 1, 1 for player 2" in ln for ln in self.log), 1, self.log)

    def test_each_players_jitter_covers_the_pixel(self):
        for scene in ("1706x960", "2560x1440"):   # at the output's size the two take turns in one row of scenes
            got = self.split("split", SCENE=scene)
            for player in (1, 2):
                at = [tuple(map(float, got[n, player]["jitter"].split(","))) for n in range(2, 18)]
                self.assertEqual({(x > 0, y > 0) for x, y in at}, {(a, b) for a in (False, True) for b in (False, True)}, (scene, player))
                self.assertEqual(len(set(at)), 16)

    def test_a_cut_of_one_player_s_camera_leaves_the_other_s_history(self):
        for scene, env in self.ALL:
            for player in (1, 2):
                with self.subTest(scene, player=player, **env):
                    got = self.split(f"split-cut-{player}", SCENE=scene, **env)
                    self.assertEqual({k for k, e in got.items() if e["reset"]}, {(1, 1), (1, 2), (20, player)})
                    self.assertEqual({k for k, e in got.items() if not e["history"]}, {(1, 1), (1, 2), (20, player)})
                    self.assertEqual(got[20, player]["x"], 0)   # no motion between the two cameras
                    told = [ln for ln in self.log if "a new history" in ln]
                    self.assertEqual((len(told), f"for player {player} at present" in told[0]), (1, True), self.log)
            got = self.split("split-cut-both", SCENE=scene, **env)
            self.assertEqual({k for k, e in got.items() if e["reset"]}, {(n, p) for n in (1, 20) for p in (1, 2)})

    def test_from_two_players_to_one_and_back(self):
        for scene, env in self.ALL:
            with self.subTest(scene, **env):
                got = self.split("split-to-one", SCENE=scene, **env)
                self.assertEqual({n for n, _ in got}, set(range(1, 20)))
                one = re.findall(r"GIVEN picture (\d+) run \d+ reset (\d) color \d+ (\S+) motion \d+ out \d+ (\S+)", self.out)
                self.assertEqual([o for o in one if int(o[0]) >= 20], [(str(n), str(int(n == 20)), scene, "2560x1440") for n in range(20, 41)])
                self.assertEqual(self.end, (str((10 if scene != "2560x1440" else 9) + (5 if env and scene != "2560x1440" else 4 if env else 0)), "0"))
                if not env:   # what DLSS keeps for the second player goes once the GPU is done with it
                    self.assertEqual(re.findall(r"RELEASE player (\d) in picture (\d+)", self.out), [("2", "20")])
                got = self.split("split-from-one", SCENE=scene, **env)
                self.assertEqual({k for k, e in got.items() if e["reset"]}, {(20, 1), (20, 2)})
                got = self.split("split-film", SCENE=scene, **env)   # one camera for five pictures
                self.assertEqual({k for k, e in got.items() if e["reset"]}, {(n, p) for n in (1, 25) for p in (1, 2)})

    def test_fsr_3_is_told_what_moves_by_itself_and_gets_no_names(self):
        """Its two masks, made from the picture it gets and its own last one, and the picture from before names and markers
        were drawn over it; what they changed is put onto its result. The passes themselves: test_fsr_reactive_gpu.py."""
        for mode, scene, half in (("follow", "1706x960", 0), ("follow", "2560x1440", 0), ("split", "1706x960", 1), ("split", "2560x1440", 1)):
            with self.subTest(mode, scene=scene):
                self.scenes(mode, SCENE=scene, FSR="1", TELL="1", EXPOSURE="1")
                w, h = map(int, scene.split("x"))
                small, h, oh = w < 2560, h >> half, 1440 >> half
                lines = [ln for ln in self.out.splitlines() if re.match(r"(COPY|BLIT|STEP\d|GIVEN|MASKS) picture 9 ", ln)]
                picture = "\n".join(lines) + "\n"
                given = re.findall(r"color (\d+) \S+ motion \d+ out (\d+) \S+ jitter (\S+) ", picture)
                masks = re.findall(rf"MASKS picture 9 reactive (\d+) {w}x{h} composition (\d+) {w}x{h}\n", picture)
                steps = re.findall(rf"STEP(\d) picture 9 size {w}x{h} to 2560x{oh} groups (\S+) jitter (\S+) row (\d+) color (\d+) last (\d+) into (\d+) and (\d+) on (\d+)\n", picture)
                self.assertEqual((len(given), len(masks), len(steps)), (1 + half, 1 + half, (1 + half) * (3 if small else 2)), picture)
                small_groups, big = f"{-(-w // 8)}x{-(-h // 8)}", f"320x{-(-oh // 8)}"
                for i, ((color, out, jitter), (reactive, composition)) in enumerate(zip(given, masks)):
                    first, second, *third = steps[i * len(steps) // len(given):(i + 1) * len(steps) // len(given)]
                    self.assertEqual(first[:6] + second[:6], ("0", small_groups, jitter, "0", color, out, "1", small_groups, jitter, "0", color, out))
                    self.assertEqual((second[6], second[7]), (reactive, composition))
                    self.assertNotIn(first[6], (reactive, composition))
                    if small:   # the picture's own half without names goes in, once a scene, and the names onto the result
                        plain = re.findall(rf"COPY picture 9 image 11 row {i * h} to (\d+) {w}x{h}\n", picture)
                        self.assertEqual(len(plain), 1, picture)
                        self.assertIn(f"BLIT picture 9 image {plain[0]} rows 0-{h} to image {color} ", picture)
                        self.assertEqual((third[0][:6], third[0][8]), (("2", big, jitter, str(i * h), "11", plain[0]), out))
                order = [ln.split()[0] for ln in lines if not ln.startswith(("COPY", "BLIT"))]
                self.assertEqual(order, (["STEP0", "STEP1", "MASKS", "GIVEN"] + ["STEP2"] * small) * (1 + half))
                self.assertNotRegex(self.out, r"STEP[01] picture 1 ")   # a new history has nothing to be wrong about
        self.scenes("follow", FSR="1", TELL="1")   # the lighting target without its exposure: no telling how bright it is shown
        self.assertNotIn("STEP", self.out)

    def test_nothing_else_is_told(self):
        for env in ({}, {"FG": "1"}, {"FG_ALONE": "1", "FG": "1"}, {"FSR": "1", "FSR4": "1"}, {"FSR": "1", "PLAIN": "1"}):
            for mode in ("follow", "split"):
                with self.subTest(mode, **env):
                    self.scenes(mode, SCENE="1706x960", TELL="1", EXPOSURE="1", **env)
                    self.assertNotRegex(self.out, r"STEP|COPY picture \d+ image 11 |reactive [1-9]")

    def test_fsr_goes_on_without_the_masks_when_there_is_no_memory_for_them(self):
        for nth in ("2", "3", "4"):   # the first R8 image is not one of them
            for mirrors in ({}, {"MIRRORS": "1"}):
                self.scenes("follow", SCENE="1706x960", FSR="1", TELL="1", REFUSE_R8=nth, **mirrors)
                self.assertEqual((len(re.findall(r"GIVEN picture", self.out)), self.out.count("reset 1 color"), self.end), (40, 1, ("11", "0")), self.log)
                self.assertNotRegex(self.out, r"STEP|reactive [1-9]|REFUSAL")   # told, the replay would draw the command again
                self.assertEqual(sum("goes without them" in ln for ln in self.log), 1, self.log)

    def test_a_picture_without_both_players_scenes_stays_the_game_s(self):
        self.scenes("split", SCENE="1706x960", NO_GRADE="1")   # nothing says whose half a scene is
        self.assertEqual(set(re.findall(r"EASU scene \d+ replaced (\d)", self.out)), {"0"})
        self.assertNotIn("GIVEN", self.out)

    def rested(self, given, since):
        """Both players' runs come back after the rest (60 scenes, two a picture), each with one new history. At the output's
        size a scene goes through by itself, so the second player's may be back in the picture before the first's."""
        first = [min(n for n, run, _ in given if n > since and run == r) for r in (0, 1)]
        self.assertTrue(first[0] - since in range(29, 34) and first[0] - first[1] in (0, 1), first)
        for r in (0, 1):
            self.assertEqual([g for g in given if g[0] > since and g[1] == r], [(n, r, int(n == first[r])) for n in range(first[r], 201)])

    def test_one_player_s_failure_rests_both_and_they_come_back(self):
        for scene in ("1706x960", "2560x1440"):
            for player in (1, 2):
                with self.subTest(scene, player=player):
                    self.scenes(f"split-evaluation-{player}", SCENE=scene)
                    given = [tuple(map(int, g)) for g in re.findall(r"GIVEN picture (\d+) run (\d) reset (\d)", self.out)]
                    self.rested(given, 20)
                    if scene == "1706x960":   # the picture of the failure is the game's own: neither half was put into it
                        self.assertNotRegex(self.out, r"BLIT picture 20 image \d+ rows \S+ to image 12 ")
                        self.assertIn("EASU scene 20 replaced 0", self.out)
                    self.assertEqual(self.end, ("20", "0"))

    def test_an_image_refused_for_the_second_player(self):
        self.scenes("split-refused", SCENE="1706x960")
        self.rested([tuple(map(int, g)) for g in re.findall(r"GIVEN picture (\d+) run (\d) reset (\d)", self.out)], 1)
        self.assertEqual(self.end, ("20", "0"))
        self.scenes("split-refused", SCENE="1706x960", MIRRORS="1")   # while memory can be given back no picture is lost
        self.assertEqual((self.out.count("GIVEN"), self.out.count(" reset 1 color"), self.end), (400, 2, ("20", "0")))

    def test_frame_generation_rests_with_two_players(self):
        """It takes one camera a frame. The menu's note follows vk_temporal_feeds_fg."""
        for env in ({"FG": "1"}, {"FG": "1", "FSR": "1"}, {"FG": "1", "FG_ALONE": "1"}):
            for scene in ("1706x960", "2560x1440"):
                with self.subTest(scene, **env):
                    self.scenes("split-from-one", SCENE=scene, **env)
                    self.assertEqual([int(n) for n in re.findall(r"FG scene (\d+)", self.out)], list(range(1, 20)))
                    feeds = {int(n): int(v) for n, v in re.findall(r"FEEDS picture (\d+) (\d)", self.out)}
                    self.assertEqual(feeds, {n: int(n < 20) for n in range(1, 41)})
                    self.assertEqual(sum("frame generation rests" in ln for ln in self.log), 1, self.log)
                    self.scenes("split-to-one", SCENE=scene, **env)
                    again = {int(n): int(r) for n, r in re.findall(r"FG scene (\d+) reset (\d)", self.out)}
                    self.assertEqual(again, {n: int(n == 20) for n in range(20, 41)})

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
