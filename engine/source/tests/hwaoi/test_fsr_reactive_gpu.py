"""FSR 3 and what moves by itself, on a local Vulkan GPU: the runtime's own passes (vk_temporal.c fsr3_step with
shaders/temporal_reactive.comp) on a made-up scene, a still camera, 60 pictures: ground and grass that stand still, striped
figures that sway (characters by the game's stencil), and a name that drifts, drawn over the finished picture without the
jitter, as the game does.

- The passes by themselves, with a last picture made here: FSR's masks cover the figures and nothing else, the reactive one
  only those that moved; the names come back whole and no other pixel is touched.
- With an FSR library (Windows: AMD's, amd_fidelityfx_*_vk.dll beside the built game, in refs/FidelityFX-SDK or in
  HWAOI_TEST_FSR; Linux: ours, tools/engine.py fsr3; without one this part is skipped) the picture is compared with the true one. Up to 0.4.5 figures and names were cut into slices and specks:
  FSR keeps old colours longest where it is told that nothing moves, and the game has no motion for them. Seen on 2026-12-24
  with two players and then with one, whenever the camera stood still."""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

DLLS = "amd_fidelityfx_loader_vk.dll", "amd_fidelityfx_upscaler_vk.dll"
CACHE = Path(os.environ.get("AOD_CACHE_DIR") or aod_toolchain.REPO / ".cache")
FSR = next((d for d in (Path(os.environ.get("HWAOI_TEST_FSR") or "-"), CACHE.parent / "refs/FidelityFX-SDK/Kits/FidelityFX/signedbin",
                        CACHE.parent / "work/game/work/build/hwaoi196608") if all((d / n).is_file() for n in DLLS)), None)

HEAD = r'''
#include <stdarg.h>
#include "vk_ffx.c"
#ifndef _WIN32
#include <unistd.h>
#endif
#include <math.h>
#include "hwaoi_temporal_scene.h"
#include "temporal_reactive_spv.h"
#include "vk_exec.h"
#undef vkCmdBindPipeline
#undef vkCmdCopyBufferToImage
#undef vkCmdCopyImageToBuffer
#undef vkCmdDispatch
#undef vkCmdPipelineBarrier2
#undef vkCmdPushConstants
#define VK(x) do { VkResult r_ = (x); if (r_) { fprintf(stderr, "line %d: %s = %d\n", __LINE__, #x, (int)r_); exit(1); } } while (0)
void rt_log(const char *f, ...) { va_list a; va_start(a, f); printf("LOG "); vprintf(f, a); va_end(a); printf("\n"); }
int rt_knob(const char *n, const char *d) { return strcmp(n, "FSR_DEBUG") && strcmp(d, "0") != 0; }
const char *cfg_get(const char *k) { return strcmp(k, "TOTK_FSR_LIB") ? NULL : getenv("HWAOI_FSR_LIB"); }
const char *cfg_value(const char *k) { return !strcmp(k, "TOTK_TEMPORAL") ? "fsr" : ""; }
int cfg_int(const char *k) { (void)k; return 0; }
int vk_ffx_fetch_blocking(void) { return 1; }
#ifdef _WIN32
int plat_exe_path(char *o, size_t n) { return GetModuleFileNameA(0, o, (DWORD)n) > 0; }
#else
int plat_exe_path(char *o, size_t n) { ssize_t k = readlink("/proc/self/exe", o, n - 1); return k > 0 ? o[k] = 0, 1 : 0; }
void *plat_lib_open(const char *p) { return dlopen(p, RTLD_NOW | RTLD_LOCAL); }
void *plat_lib_sym(void *l, const char *n) { return dlsym(l, n); }
#endif
int plat_file_exists(const char *p) { FILE *f = fopen(p, "rb"); if (f) fclose(f); return f != NULL; }
void plat_mutex_lock(PlatMutex *m) { (void)m; }
void plat_mutex_unlock(PlatMutex *m) { (void)m; }
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
static PFN_vkCmdPushDescriptorSetKHR push_fn;
PFN_vkCmdPushDescriptorSetKHR vk_pipeline_push_fn(void) { return push_fn; }
void rec_push(PFN_vkCmdPushDescriptorSetKHR fn, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t set, uint32_t n,
              const VkWriteDescriptorSet *w) { fn(cb, bp, l, set, n, w); }
'''

MAIN = r'''
enum { W = 640, H = 352, OW = 960, OH = 528, PICTURES = 60 };
static VkPhysicalDeviceMemoryProperties mp;
static VkQueue queue;
static VkCommandBuffer cb;
static uint32_t type_of(uint32_t bits, VkMemoryPropertyFlags f) {
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++) if (bits >> i & 1 && (mp.memoryTypes[i].propertyFlags & f) == f) return i;
    exit(1);
}
static Img image(uint32_t w, uint32_t h, VkFormat f) {
    Img m = {0};
    VkDeviceMemory mem;
    VkMemoryRequirements r;
    VkImageCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = f, .extent = {w, h, 1},
        .mipLevels = 1, .arrayLayers = 1, .samples = 1, .usage = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
        VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT};
    VK(vkCreateImage(ctx.device, &ci, 0, &m.img));
    vkGetImageMemoryRequirements(ctx.device, m.img, &r);
    VkMemoryAllocateInfo a = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r.size, .memoryTypeIndex = type_of(r.memoryTypeBits, 1)};
    VK(vkAllocateMemory(ctx.device, &a, 0, &mem));
    VK(vkBindImageMemory(ctx.device, m.img, mem, 0));
    VkImageViewCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = m.img, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = f, .subresourceRange = {1, 0, 1, 0, 1}};
    VK(vkCreateImageView(ctx.device, &vi, 0, &m.view));
    VkImageMemoryBarrier2 ib = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2, .srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
        .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT, .newLayout = VK_IMAGE_LAYOUT_GENERAL, .image = m.img, .subresourceRange = {1, 0, 1, 0, 1}};
    VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &ib};
    vkCmdPipelineBarrier2(cb, &di);
    return m;
}
static VkBuffer buffer(size_t n, void **p) {
    VkBuffer b;
    VkDeviceMemory mem;
    VkMemoryRequirements r;
    VkBufferCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = n, .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VK(vkCreateBuffer(ctx.device, &ci, 0, &b));
    vkGetBufferMemoryRequirements(ctx.device, b, &r);
    VkMemoryAllocateInfo a = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r.size, .memoryTypeIndex = type_of(r.memoryTypeBits, 2 | 4)};
    VK(vkAllocateMemory(ctx.device, &a, 0, &mem));
    VK(vkBindBufferMemory(ctx.device, b, mem, 0));
    VK(vkMapMemory(ctx.device, mem, 0, n, 0, p));
    return b;
}
static void begin(void) { VkCommandBufferBeginInfo b = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO}; VK(vkBeginCommandBuffer(cb, &b)); }
static void end(void) {
    VK(vkEndCommandBuffer(cb));
    VkSubmitInfo s = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    VK(vkQueueSubmit(queue, 1, &s, 0));
    VK(vkQueueWaitIdle(queue));
}
static uint16_t f16(float v) { int e; float m = frexpf(v, &e); e += 14; return v <= 0 ? 0 : e <= 0 ? (uint16_t)(v * 16777216.0f) : (uint16_t)((e << 10) + (int)((m * 2 - 1) * 1024)); }
static float h2f(uint16_t h) { int e = h >> 10 & 31, m = h & 1023; return (h >> 15 ? -1.0f : 1.0f) * (e ? ldexpf((float)(m | 1024), e - 25) : ldexpf((float)m, -24)); }
static float shown(float v) { return powf(v < 0 ? 0 : v > 1 ? 1 : v, 1 / 2.2f) * 255; }

// The scene at x, y (render pixels) in picture t: what is there, its colour and depth.
enum { GROUND, GRASS, FIGURE, NAME, KINDS };
static float sway;
static uint32_t noise(int x, int y) { uint32_t n = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u; n = (n ^ n >> 13) * 1274126177u; return n ^ n >> 16; }
static int scene(float x, float y, int t, float c[3], float *z) {
    for (int k = 0; k < 12; k++) {   // figures of thin red stripes on black
        float cx = 60 + (float)(k % 6) * 104 + sway * sinf((float)t * 0.16f + (float)k), cy = 110 + (float)(k / 6) * 110 + 0.6f * sway * sinf((float)t * 0.2f + 2 * (float)k);
        float dx = x - cx, dy = y - cy;
        if (fabsf(dy) < 50 && fabsf(dx) < 24 - 8 * fabsf(sinf(dy * 0.09f))) {
            float s = sinf(dy * 0.8f + 0.3f * dx);
            c[0] = s > 0.6f ? 0.6f : 0.03f, c[1] = s > 0.6f ? 0.03f : 0.015f, c[2] = s > 0.6f ? 0.06f : 0.03f;
            return *z = 0.03f, FIGURE;
        }
    }
    *z = 0.003f + 0.000003f * y;
    if (y > 235) {   // blades thinner than a pixel, light and dark; the lower figures stand in them
        float a = x + 0.3f * (y - 235);
        uint32_t n = noise((int)floorf(a / 2.3f), (int)(y / 17));
        float b = a / 2.3f - floorf(a / 2.3f) < 0.3f ? (n & 1 ? 0.35f : 0.01f) : 0.06f;
        return c[0] = 0.5f * b, c[1] = b, c[2] = 0.2f * b, GRASS;
    }
    float g = 0.05f + 0.03f * (float)(noise((int)floorf(x / 2.5f), (int)floorf(y / 2.5f)) & 255) / 255 + (sinf(x * 0.35f + 0.05f * y) > 0.97f ? 0.08f : 0);
    return c[0] = 0.4f * g, c[1] = g, c[2] = 0.9f * g, GROUND;
}
static int name_at(float x, float y, int t, float c[3]) {   // strokes of two pixels
    float lx = x - 200 - 0.17f * sway * (float)t, ly = y - 24;
    if (!(lx > 0 && lx < 130 && ly > 0 && ly < 11 && (sinf(lx * 0.9f) > 0.2f || (sinf(ly * 1.3f) > 0.8f && sinf(lx * 0.23f) > 0)))) return 0;
    return c[0] = 0.2f, c[1] = 0.5f, c[2] = 0.95f, 1;
}
static int truth(int x, int y, int t, float c[3]) {   // the true picture's pixel at the output's size, 16 samples
    int kind = GROUND;
    float k[3], z;
    c[0] = c[1] = c[2] = 0;
    for (int q = 0; q < 16; q++) {
        int w = scene(((float)x + ((float)(q % 4) + 0.5f) / 4) * W / OW, ((float)y + ((float)(q / 4) + 0.5f) / 4) * H / OH, t, k, &z);
        if (w > kind) kind = w;
        for (int j = 0; j < 3; j++) c[j] += k[j] / 16;
    }
    return kind;
}
static float halton(uint32_t i, uint32_t b) { float f = 1, r = 0; for (; i; i /= b) f /= (float)b, r += f * (float)(i % b); return r; }

int main(int argc, char **argv) {   // <sway> <0: as up to 0.4.5, 1: with the masks and the names put back, 2: the passes alone>
    int with = argc > 2 && atoi(argv[2]), alone = argc > 2 && atoi(argv[2]) == 2;
    sway = argc > 1 ? (float)atof(argv[1]) : 0;
    VkApplicationInfo ai = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_3};
    VkInstanceCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &ai};
    VK(vkCreateInstance(&ic, 0, &ctx.instance));
    uint32_t n = 8;
    VkPhysicalDevice cards[8];
    if (vkEnumeratePhysicalDevices(ctx.instance, &n, cards) < 0 || !n) { fprintf(stderr, "vkCreateInstance: no device\n"); return 1; }
    for (uint32_t i = 0; i < n; i++) {   // the one named by HWAOI_TEST_GPU, else a card of its own, else the first
        VkPhysicalDeviceProperties p;
        const char *want = getenv("HWAOI_TEST_GPU");
        vkGetPhysicalDeviceProperties(cards[i], &p);
        if (!i || (want ? strstr(p.deviceName, want) != NULL : p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU)) ctx.phys = cards[i], ctx.props = p;
    }
    printf("on %s\n", ctx.props.deviceName);
    vkGetPhysicalDeviceMemoryProperties(ctx.phys, &mp);
    VkPhysicalDeviceVulkan13Features f13 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES};
    VkPhysicalDeviceVulkan12Features f12 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, .pNext = &f13};
    VkPhysicalDeviceVulkan11Features f11 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES, .pNext = &f12};
    VkPhysicalDeviceFeatures2 f2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &f11};
    vkGetPhysicalDeviceFeatures2(ctx.phys, &f2);
    float prio = 1;
    const char *ext = VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME;
    VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &prio};
    VkDeviceCreateInfo dc = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &f2, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi, .enabledExtensionCount = 1, .ppEnabledExtensionNames = &ext};
    VK(vkCreateDevice(ctx.phys, &dc, 0, &ctx.device));
    vkGetDeviceQueue(ctx.device, 0, 0, &queue);
    push_fn = (PFN_vkCmdPushDescriptorSetKHR)vkGetDeviceProcAddr(ctx.device, "vkCmdPushDescriptorSetKHR");
    VkCommandPool pool;
    VkCommandPoolCreateInfo pc = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT};
    VK(vkCreateCommandPool(ctx.device, &pc, 0, &pool));
    VkCommandBufferAllocateInfo ca = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1};
    VK(vkAllocateCommandBuffers(ctx.device, &ca, &cb));
    VkSamplerCreateInfo si = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE, .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE};
    VK(vkCreateSampler(ctx.device, &si, 0, &T.samp));
    if (!alone) vk_ffx_init();
    if (!alone && (!vk_ffx_available() || !vk_ffx_takes_reactive())) { printf("no FSR 3 here\n"); return 77; }

    static Run run = {.w = W, .h = H, .ow = OW, .oh = OH};
    static VkExec ex;
    static uint8_t what[W * H];
    static float before[OW * OH * 3];
    uint8_t *up, *down;
    VkBuffer in = buffer((size_t)W * H * 28 + 16, (void **)&up), out = buffer((size_t)OW * OH * 8, (void **)&down);
    ex.cb = cb;
    begin();
    run.cin = image(W, H, VK_FORMAT_R16G16B16A16_SFLOAT), run.plain = image(W, H, VK_FORMAT_R16G16B16A16_SFLOAT), run.zcopy = image(W, H, VK_FORMAT_R32_SFLOAT);
    run.mv = image(W, H, VK_FORMAT_R16G16_SFLOAT), run.hist = image(W, H, VK_FORMAT_R32_SFLOAT), run.expo = image(1, 1, VK_FORMAT_R32_SFLOAT);
    run.out = image(OW, OH, VK_FORMAT_R16G16B16A16_SFLOAT), run.marks = image(W, H, VK_FORMAT_R8_UNORM), run.react = image(W, H, VK_FORMAT_R8_UNORM), run.chars = image(W, H, VK_FORMAT_R8_UNORM);
    end();
    if (!alone && !(run.ctx = vk_ffx_create(W, H, OW, OH, 0, 1, 0))) return 1;
    for (int t = alone ? PICTURES - 1 : 0; t < PICTURES; t++) {
        uint32_t i = (uint32_t)(t - 1) % 19 + 1;
        run.ux = t ? halton(i, 2) - 0.5f : 0, run.uy = t ? halton(i, 3) - 0.5f : 0, run.reset = t == 0;
        uint16_t *c = (uint16_t *)up, *final = (uint16_t *)(up + (size_t)W * H * 20);
        float *z = (float *)(up + (size_t)W * H * 8), *hist = z + W * H;
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
            int j = y * W + x;
            float k[3];
            what[j] = (uint8_t)scene((float)x + 0.5f - run.ux, (float)y + 0.5f - run.uy, t, k, &z[j]);
            hist[j] = what[j] == FIGURE ? -z[j] : z[j];
            for (int q = 0; q < 3; q++) c[j * 4 + q] = f16(k[q]);
            name_at((float)x + 0.5f, (float)y + 0.5f, t, k);
            for (int q = 0; q < 3; q++) final[j * 4 + q] = f16(k[q]);
            c[j * 4 + 3] = final[j * 4 + 3] = 0x3c00;
        }
        memset(up + (size_t)W * H * 16, 0, (size_t)W * H * 4);
        *(float *)(up + (size_t)W * H * 28) = 1;
        begin();
        // cin: what FSR gets, with the names in it as up to 0.4.5 or without; plain: the picture without them
        const struct { VkImage i; size_t at; uint32_t w, h; } put[6] = {{run.cin.img, with ? 0 : 20, W, H}, {run.plain.img, 0, W, H}, {run.zcopy.img, 8, W, H}, {run.hist.img, 12, W, H}, {run.mv.img, 16, W, H}, {run.expo.img, 28, 1, 1}};
        for (int q = 0; q < 6; q++) {
            VkBufferImageCopy b = {.bufferOffset = put[q].at * W * H, .imageSubresource = {1, 0, 0, 1}, .imageExtent = {put[q].w, put[q].h, 1}};
            vkCmdCopyBufferToImage(cb, in, put[q].i, VK_IMAGE_LAYOUT_GENERAL, 1, &b);
        }
        full_barrier(cb);
        if (alone) {   // FSR's last picture: the true one of eight pictures ago, as a history that lags behind
            for (int y = 0; y < OH; y++) for (int x = 0; x < OW; x++) {
                float k[3];
                truth(x, y, t - 8, k);
                for (int q = 0; q < 4; q++) ((uint16_t *)down)[(y * OW + x) * 4 + q] = q < 3 ? f16(k[q]) : 0x3c00;
            }
            VkBufferImageCopy b = {.imageSubresource = {1, 0, 0, 1}, .imageExtent = {OW, OH, 1}};
            vkCmdCopyBufferToImage(cb, out, run.out.img, VK_IMAGE_LAYOUT_GENERAL, 1, &b);
            full_barrier(cb);
        }
        VkFfxDispatch d = {.color = {run.cin.img, VK_FORMAT_R16G16B16A16_SFLOAT, W, H}, .depth = {run.zcopy.img, VK_FORMAT_R32_SFLOAT, W, H}, .mv = {run.mv.img, VK_FORMAT_R16G16_SFLOAT, W, H},
            .out = {run.out.img, VK_FORMAT_R16G16B16A16_SFLOAT, OW, OH}, .jx = run.ux, .jy = run.uy, .dt_ms = 18.2f, .cam_near = 64, .cam_far = 210000, .reset = run.reset, .fov_y = 0.63f, .sharpness = 0.8f};
        if (with && !run.reset) {
            if (!fsr3_init()) return 1;
            for (uint32_t step = 0; step < 2; step++) fsr3_step(&ex, &run, step, run.cin.view, run.out.view, W, H, 0);
            d.reactive = (VkFfxImage){run.react.img, VK_FORMAT_R8_UNORM, W, H}, d.composition = (VkFfxImage){run.chars.img, VK_FORMAT_R8_UNORM, W, H};
        }
        if (!alone && !vk_ffx_dispatch(run.ctx, cb, &d)) return 1;
        full_barrier(cb);
        if (with && !run.reset) {   // the names back, from a picture that has them: cin takes its place
            VkBufferImageCopy b = {.bufferOffset = (VkDeviceSize)W * H * 20, .imageSubresource = {1, 0, 0, 1}, .imageExtent = {W, H, 1}};
            vkCmdCopyBufferToImage(cb, in, run.cin.img, VK_IMAGE_LAYOUT_GENERAL, 1, &b);
            full_barrier(cb);
            fsr3_step(&ex, &run, 2, run.cin.view, run.plain.view, OW, OH, 0);
        }
        VkBufferImageCopy b = {.imageSubresource = {1, 0, 0, 1}, .imageExtent = {OW, OH, 1}};
        vkCmdCopyImageToBuffer(cb, run.out.img, VK_IMAGE_LAYOUT_GENERAL, out, 1, &b);
        full_barrier(cb);
        end();
        if (t == PICTURES - 2) for (int j = 0; j < OW * OH * 3; j++) before[j] = shown(h2f(((uint16_t *)down)[j / 3 * 4 + j % 3]));
    }
    if (getenv("AOD_PICTURE")) {   // FSR's last picture as it is, to compare two libraries
        FILE *f = fopen(getenv("AOD_PICTURE"), "wb");
        if (!f || fwrite(down, 8, (size_t)OW * OH, f) != (size_t)OW * OH || fclose(f)) return 1;
    }
    double error[KINDS] = {0}, flicker[KINDS] = {0}, count[KINDS] = {0}, mask[2][KINDS] = {{0}}, pixels[KINDS] = {0};
    int touched = 0;
    for (int y = 0; y < OH; y++) for (int x = 0; x < OW; x++) {
        float want[3], k[3];
        const uint16_t *got = (uint16_t *)down + (y * OW + x) * 4;
        int kind = truth(x, y, PICTURES - (alone ? 9 : 1), want), named = 0, beside = 0;
        for (int q = 0; q < 16; q++) {   // a name over it: whole where every sample has it
            float c[3];
            if (name_at(((float)x + ((float)(q % 4) + 0.5f) / 4) * W / OW, ((float)y + ((float)(q / 4) + 0.5f) / 4) * H / OH, PICTURES - 1, c)) named++;
            if (name_at((float)(int)(((float)x + 0.5f) * W / OW - 1.5f + (float)(q % 4)) + 0.5f, (float)(int)(((float)y + 0.5f) * H / OH - 1.5f + (float)(q / 4)) + 0.5f, PICTURES - 1, k)) beside = 1;
        }
        if (alone && !beside) for (int j = 0; j < 3; j++) touched += got[j] != f16(want[j]);
        if (named) for (int j = 0; j < 3; j++) want[j] += ((const float[]){0.2f, 0.5f, 0.95f}[j] - want[j]) * (float)named / 16;
        if (named) kind = NAME;
        for (int j = 0; j < 3; j++) {
            float v = shown(h2f(got[j])), e = v - shown(want[j]);
            error[kind] += e * e / 3, flicker[kind] += fabsf(v - before[(y * OW + x) * 3 + j]) / 3;
        }
        count[kind]++;
    }
    if (alone) printf("touched %d\n", touched);
    for (int m = 0; with && m < 2; m++) {
        begin();
        VkBufferImageCopy b = {.imageSubresource = {1, 0, 0, 1}, .imageExtent = {W, H, 1}};
        vkCmdCopyImageToBuffer(cb, m ? run.chars.img : run.react.img, VK_IMAGE_LAYOUT_GENERAL, out, 1, &b);
        end();
        for (int j = 0; j < W * H; j++) mask[m][what[j]] += down[j] / 255.0, pixels[what[j]] += m;
    }
    for (int k = 0; k < KINDS; k++)
        printf("%s error %.3f flicker %.3f reactive %.4f composition %.4f\n", (const char *[]){"ground", "grass", "figures", "name"}[k], sqrt(error[k] / count[k]), flicker[k] / count[k],
               pixels[k] ? mask[0][k] / pixels[k] : 0, pixels[k] ? mask[1][k] / pixels[k] : 0);
    return 0;
}
'''


def source():
    """The fixture around vk_temporal.c's own Run, fsr3_init and fsr3_step."""
    t = (ROOT / "runtime/vk_temporal.c").read_text(encoding="utf-8")
    run = t[t.index("typedef struct {\n    VkImage img;"):t.index("} Img;") + 7] + t[t.index("typedef struct {\n    // this scene"):t.index("} Run;") + 7]
    state = "static struct { " + " ".join(re.search(rf"    ([\w ]*\b{n};)", t)[1] for n in ("samp", "f3_dsl", "f3_layout", "f3_pipe", "f3_samp", "f3_failed")) + " } T;\n"
    return "\n".join((HEAD, run, state, function(t, "static void full_barrier("), function(t, "static int fsr3_init("),
                      function(t, "static void fsr3_step("), MAIN))


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "local Vulkan GPU/compiler required")
class FsrMovingThingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-reactive-")
        cls.folder, deps = Path(cls.tmp.name), aod_toolchain.GPU_DEPS
        (cls.folder / "fixture.c").write_text(source(), encoding="utf-8")
        p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O2", "-w", "-march=x86-64-v3",
                            "-D_WIN32_WINNT=0x0A00" if os.name == "nt" else "-D_GNU_SOURCE", "-I", str(ROOT / "runtime"), "-I", str(deps / "include"),
                            "-I", str(deps / "include/vma"), "fixture.c", "-L", str(deps / "lib"), *aod_toolchain.VULKAN_LIBS,
                            "-o", "fixture" + aod_toolchain.EXE], cwd=cls.folder, capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr[:3000]
        if os.name != "nt" and aod_toolchain.FSR3.is_file():
            shutil.copy(aod_toolchain.FSR3, cls.folder / "libaod_fsr3.so")   # where the game has it
        for name in DLLS if FSR and os.name == "nt" else ():
            shutil.copy(FSR / name, cls.folder)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def pictures(self, sway, how):
        p = subprocess.run([str(self.folder / ("fixture" + aod_toolchain.EXE)), str(sway), str(how)], cwd=self.folder, capture_output=True, text=True, timeout=120)
        aod_toolchain.skip_without_vulkan(self, p)
        if p.returncode == 77:
            self.skipTest("AMD's library offers no FSR 3 on this GPU")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.out = p.stdout
        return {k: dict(zip(("error", "flicker", "reactive", "composition"), map(float, v))) for k, *v in
                re.findall(r"^(\w+) error (\S+) flicker (\S+) reactive (\S+) composition (\S+)$", p.stdout, re.M)}

    def test_the_shipped_shader_is_built_from_its_source(self):
        header = (ROOT / "runtime/temporal_reactive_spv.h").read_text(encoding="utf-8")
        shader = (ROOT / "runtime/shaders/temporal_reactive.comp").read_bytes().replace(b"\r\n", b"\n")
        self.assertIn(hashlib.sha256(shader).hexdigest(), header, "run tools/build_shaders.py")

    def test_the_masks_cover_the_figures_and_the_names_come_back(self):
        for sway in (0, 14):
            got = self.pictures(sway, 2)
            self.assertEqual({k: v["composition"] for k, v in got.items()}, {"ground": 0, "grass": 0, "figures": 1, "name": 0})
            self.assertEqual((got["ground"]["reactive"], got["grass"]["reactive"]), (0, 0), got)
            if sway:   # the last picture has them elsewhere
                self.assertGreater(got["figures"]["reactive"], 0.6, got)
            else:
                self.assertLess(got["figures"]["reactive"], 0.02, got)
            self.assertIn("touched 0\n", self.out)   # but for the names FSR's picture is what it was, to the bit
            self.assertLess(got["name"]["error"], 30, got)

    @unittest.skipUnless(FSR if os.name == "nt" else aod_toolchain.FSR3.is_file(), "no FSR library here (HWAOI_TEST_FSR; tools/engine.py fsr3)")
    def test_fsr_draws_what_moves_whole_and_what_stands_as_before(self):
        for sway in (3, 14):   # half a pixel a picture, and two
            before, now = self.pictures(sway, 0), self.pictures(sway, 1)
            self.assertLess(now["figures"]["error"], 0.65 * before["figures"]["error"], (sway, before, now))
            self.assertLess(now["name"]["error"], 0.7 * before["name"]["error"], (sway, before, now))
            for still in ("ground", "grass"):
                self.assertLess(now[still]["error"], 1.03 * before[still]["error"], (sway, before, now))
        before, now = self.pictures(0, 0), self.pictures(0, 1)
        self.assertLess(now["grass"]["error"], 1.01 * before["grass"]["error"], (before, now))   # FSR widens its masks by a pixel
        for still in ("ground", "grass"):
            self.assertLess(now[still]["flicker"], before[still]["flicker"] + 0.02, (before, now))
        self.assertLess(now["figures"]["flicker"], 0.5, now)   # of 255 steps
        self.assertLess(now["figures"]["error"], 1.2 * before["figures"]["error"], (before, now))


if __name__ == "__main__":
    unittest.main()
