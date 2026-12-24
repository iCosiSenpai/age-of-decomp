"""The temporal motion pass (runtime/shaders/temporal_mv.comp, as shipped in temporal_mv_spv.h) on a local Vulkan GPU,
with vk_temporal.c's own choice of pc.drop for DLSS and for FSR (GitHub #35).

A synthetic 16x16 frame, the camera still: a character (stencil 1, depth 0.5) stood at columns 2..4 of rows 4..11 last
frame and stands at columns 10..12 now, on ground at depth 0.1 (stencil 2). The ground it uncovered and the character's
new place have a history of another surface: the pass marks both in its history mask (bias_out). With DLSS (drop off,
since round 4 of the 2026-12-03 audit) no motion for the upscaler (mvsr_out) may point outside the picture: with it,
DLSS left dark copies of the outline in the game (#35; with the edge of its colour input painted magenta they stayed
dark, so they do not come from that edge); with FSR the marked pixels point far outside it, which FSR takes as "no
history here". The plain motion (mv_out, frame generation's) is never outside. A copy of vk_temporal.c's choice as
0.3.9 had it (the drop for every upscaler) must fail the DLSS run. This checks the choice and the shader; DLSS itself is
not in the loop (it is tried in the game: docs/AUDIT.md A-119)."""
import hashlib
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS
EXE = "fixture" + aod_toolchain.EXE
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

HEAD = r'''
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>
#include "temporal_mv_spv.h"
#define REQUIRE(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define VK(x) do { VkResult r_ = (x); if (r_ != VK_SUCCESS) { fprintf(stderr, "line %d: %s = %d\n", __LINE__, #x, (int)r_); exit(1); } } while (0)
enum { W = 16, H = 16 };
static VkDevice dev;
static VkPhysicalDeviceMemoryProperties mp;
static uint32_t mtype(uint32_t bits, VkMemoryPropertyFlags f) {
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & f) == f) return i;
    fprintf(stderr, "no memory type\n");
    exit(1);
}
typedef struct { VkImage img; VkDeviceMemory mem; VkImageView view; } Img;
static Img image(VkFormat fmt, VkImageUsageFlags usage) {
    Img m;
    VkImageCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = fmt,
        .extent = {W, H, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = usage, .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VK(vkCreateImage(dev, &ii, NULL, &m.img));
    VkMemoryRequirements r;
    vkGetImageMemoryRequirements(dev, m.img, &r);
    VkMemoryAllocateInfo a = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r.size,
        .memoryTypeIndex = mtype(r.memoryTypeBits, 0)};
    VK(vkAllocateMemory(dev, &a, NULL, &m.mem));
    VK(vkBindImageMemory(dev, m.img, m.mem, 0));
    VkImageViewCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = m.img,
        .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = fmt, .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    VK(vkCreateImageView(dev, &vi, NULL, &m.view));
    return m;
}
typedef struct { VkBuffer buf; VkDeviceMemory mem; uint8_t *map; } Buf;
static Buf buffer(VkDeviceSize n, VkBufferUsageFlags usage) {
    Buf b;
    VkBufferCreateInfo c = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = n, .usage = usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VK(vkCreateBuffer(dev, &c, NULL, &b.buf));
    VkMemoryRequirements r;
    vkGetBufferMemoryRequirements(dev, b.buf, &r);
    VkMemoryAllocateInfo a = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r.size,
        .memoryTypeIndex = mtype(r.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)};
    VK(vkAllocateMemory(dev, &a, NULL, &b.mem));
    VK(vkBindBufferMemory(dev, b.buf, b.mem, 0));
    VK(vkMapMemory(dev, b.mem, 0, n, 0, (void **)&b.map));
    return b;
}
static float half_to_float(uint16_t h) {
    uint32_t e = (h >> 10) & 31, m = h & 1023;
    float v = e == 0 ? ldexpf((float)m, -24) : e == 31 ? (m ? NAN : INFINITY) : ldexpf((float)(m | 1024), (int)e - 25);
    return h >> 15 ? -v : v;
}
static void copy(VkCommandBuffer cb, VkBuffer b, VkDeviceSize off, VkImage img, int to_image) {
    VkBufferImageCopy c = {.bufferOffset = off, .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .imageExtent = {W, H, 1}};
    if (to_image) vkCmdCopyBufferToImage(cb, b, img, VK_IMAGE_LAYOUT_GENERAL, 1, &c);
    else vkCmdCopyImageToBuffer(cb, img, VK_IMAGE_LAYOUT_GENERAL, b, 1, &c);
}
static void barrier(VkCommandBuffer cb, VkPipelineStageFlags from, VkAccessFlags fa, VkPipelineStageFlags to, VkAccessFlags ta) {
    VkMemoryBarrier mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = fa, .dstAccessMask = ta};
    vkCmdPipelineBarrier(cb, from, to, 0, 1, &mb, 0, NULL, 0, NULL);
}
'''

MAIN = r'''
int main(int argc, char **argv) {
    REQUIRE(argc == 4 && (!strcmp(argv[1], "dlss") || !strcmp(argv[1], "fsr")));
    float game_exposure = !strcmp(argv[2], "nan") ? NAN : (float)atof(argv[2]);   // what the game's texture holds
    int dlss = !strcmp(argv[1], "dlss");
    VkApplicationInfo ai = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_1};
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &ai};
    VkInstance inst;
    VK(vkCreateInstance(&ici, NULL, &inst));
    uint32_t n = 0;
    VK(vkEnumeratePhysicalDevices(inst, &n, NULL));
    REQUIRE(n);
    VkPhysicalDevice *pd = calloc(n, sizeof *pd);
    VK(vkEnumeratePhysicalDevices(inst, &n, pd));
    VkPhysicalDevice phys = pd[0];
    free(pd);
    vkGetPhysicalDeviceMemoryProperties(phys, &mp);
    VkPhysicalDeviceFeatures have, want = {0};
    vkGetPhysicalDeviceFeatures(phys, &have);
    REQUIRE(have.shaderStorageImageExtendedFormats);   // rg16f and r8 storage images, as the runtime's device has
    want.shaderStorageImageExtendedFormats = VK_TRUE;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &n, NULL);
    VkQueueFamilyProperties *qf = calloc(n, sizeof *qf);
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &n, qf);
    uint32_t q = 0;
    while (q < n && !(qf[q].queueFlags & VK_QUEUE_COMPUTE_BIT)) q++;
    REQUIRE(q < n);
    free(qf);
    float prio = 1;
    VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = q,
        .queueCount = 1, .pQueuePriorities = &prio};
    VkDeviceCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1,
        .pQueueCreateInfos = &qi, .pEnabledFeatures = &want};
    VK(vkCreateDevice(phys, &dci, NULL, &dev));
    VkQueue queue;
    vkGetDeviceQueue(dev, q, 0, &queue);

    // The frame: last frame's character at columns 2..4, this frame's at 10..12, rows 4..11.
    float depth[W * H], prev[W * H];
    uint8_t sten[W * H];
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            int row = y >= 4 && y <= 11, now = row && x >= 10 && x <= 12, was = row && x >= 2 && x <= 4;
            depth[y * W + x] = now ? 0.5f : 0.1f;
            sten[y * W + x] = now ? 1 : 2;
            prev[y * W + x] = was ? -0.5f : 0.1f;
        }
    const VkImageUsageFlags in = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    const VkImageUsageFlags out = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
    Img zin = image(VK_FORMAT_R32_SFLOAT, in), ph = image(VK_FORMAT_R32_SFLOAT, in), st = image(VK_FORMAT_R8_UINT, in);
    Img mv = image(VK_FORMAT_R16G16_SFLOAT, out), mvsr = image(VK_FORMAT_R16G16_SFLOAT, out);
    Img zout = image(VK_FORMAT_R32_SFLOAT, out), hout = image(VK_FORMAT_R32_SFLOAT, out), bias = image(VK_FORMAT_R8_UNORM, out);
    Img ein = image(VK_FORMAT_R32_SFLOAT, in), eout = image(VK_FORMAT_R32_SFLOAT, out | VK_IMAGE_USAGE_TRANSFER_DST_BIT);
    Img all[10] = {zin, ph, st, mv, mvsr, zout, hout, bias, ein, eout};
    Buf up = buffer(W * H * 17, VK_BUFFER_USAGE_TRANSFER_SRC_BIT), down = buffer(W * H * 13, VK_BUFFER_USAGE_TRANSFER_DST_BIT);
    memcpy(up.map, depth, sizeof depth);
    memcpy(up.map + W * H * 4, prev, sizeof prev);
    memcpy(up.map + W * H * 8, sten, sizeof sten);
    float expo[W * H], before[W * H];   // the game's texture: the exposure, then other numbers; the last scene's exposure
    for (int i = 0; i < W * H; i++) expo[i] = i ? 0.25f : game_exposure, before[i] = 7.0f;
    memcpy(up.map + W * H * 9, expo, sizeof expo);
    memcpy(up.map + W * H * 13, before, sizeof before);

    VkSamplerCreateInfo sci = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .magFilter = VK_FILTER_NEAREST,
        .minFilter = VK_FILTER_NEAREST, .mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST,
        .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE, .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
        .addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE};
    VkSampler samp;
    VK(vkCreateSampler(dev, &sci, NULL, &samp));
    VkDescriptorType types[10] = {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
        VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
        VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
        VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE};
    VkImageView views[10] = {zin.view, mv.view, zout.view, ph.view, bias.view, st.view, hout.view, mvsr.view, ein.view, eout.view};
    VkDescriptorSetLayoutBinding lb[10];
    VkDescriptorImageInfo ii[10];
    VkWriteDescriptorSet wr[10];
    for (int i = 0; i < 10; i++) {
        int sampled = types[i] == VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
        lb[i] = (VkDescriptorSetLayoutBinding){.binding = (uint32_t)i, .descriptorType = types[i], .descriptorCount = 1,
            .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
        ii[i] = (VkDescriptorImageInfo){sampled ? samp : VK_NULL_HANDLE, views[i], VK_IMAGE_LAYOUT_GENERAL};
    }
    VkDescriptorSetLayoutCreateInfo slci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = 10, .pBindings = lb};
    VkDescriptorSetLayout sl;
    VK(vkCreateDescriptorSetLayout(dev, &slci, NULL, &sl));
    VkDescriptorPoolSize sizes[2] = {{VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 4}, {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 6}};
    VkDescriptorPoolCreateInfo dpci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1,
        .poolSizeCount = 2, .pPoolSizes = sizes};
    VkDescriptorPool dp;
    VK(vkCreateDescriptorPool(dev, &dpci, NULL, &dp));
    VkDescriptorSetAllocateInfo dsai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = dp,
        .descriptorSetCount = 1, .pSetLayouts = &sl};
    VkDescriptorSet ds;
    VK(vkAllocateDescriptorSets(dev, &dsai, &ds));
    for (int i = 0; i < 10; i++)
        wr[i] = (VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = ds,
            .dstBinding = (uint32_t)i, .descriptorCount = 1, .descriptorType = types[i], .pImageInfo = &ii[i]};
    vkUpdateDescriptorSets(dev, 10, wr, 0, NULL);
    // vk_temporal.c mv_pass's own push constants, filled as it fills them
    PC_STRUCT
    for (int i = 0; i < 16; i++) pc.r[i] = (float)(i % 5 == 0);   // the camera did not move
    pc.size[0] = W, pc.size[1] = H, pc.jitter[0] = pc.jitter[1] = 0, pc.pjitter[0] = pc.pjitter[1] = 0;
    pc.history = 1, pc.tolerance = BIAS_TOLERANCE, pc.chars = 1;
    pc.drop = (uint32_t)temporal_drop_default(dlss), pc.expo = (uint32_t)atoi(argv[3]);
    VkPushConstantRange pr = {VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof pc};
    VkPipelineLayoutCreateInfo plci = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1,
        .pSetLayouts = &sl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pr};
    VkPipelineLayout pl;
    VK(vkCreatePipelineLayout(dev, &plci, NULL, &pl));
    VkShaderModuleCreateInfo mci = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = sizeof temporal_mv_spv, .pCode = temporal_mv_spv};
    VkShaderModule sm;
    VK(vkCreateShaderModule(dev, &mci, NULL, &sm));
    VkComputePipelineCreateInfo cpci = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .layout = pl,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT,
                  .module = sm, .pName = "main"}};
    VkPipeline pipe;
    VK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci, NULL, &pipe));
    VkCommandPoolCreateInfo cpi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = q};
    VkCommandPool pool;
    VK(vkCreateCommandPool(dev, &cpi, NULL, &pool));
    VkCommandBufferAllocateInfo cai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    VkCommandBuffer cb;
    VK(vkAllocateCommandBuffers(dev, &cai, &cb));
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    VK(vkBeginCommandBuffer(cb, &bi));
    VkImageMemoryBarrier ib[10];
    for (int i = 0; i < 10; i++)
        ib[i] = (VkImageMemoryBarrier){.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask =
            VK_ACCESS_TRANSFER_WRITE_BIT | VK_ACCESS_SHADER_WRITE_BIT, .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
            .newLayout = VK_IMAGE_LAYOUT_GENERAL, .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .image = all[i].img,
            .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
                         VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 0, NULL, 0, NULL, 10, ib);
    copy(cb, up.buf, 0, zin.img, 1);
    copy(cb, up.buf, W * H * 4, ph.img, 1);
    copy(cb, up.buf, W * H * 8, st.img, 1);
    copy(cb, up.buf, W * H * 9, ein.img, 1);
    copy(cb, up.buf, W * H * 13, eout.img, 1);
    barrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
            VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);
    vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipe);
    vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &ds, 0, NULL);
    vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof pc, &pc);
    vkCmdDispatch(cb, W / 8, H / 8, 1);
    barrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
            VK_ACCESS_TRANSFER_READ_BIT);
    copy(cb, down.buf, 0, mv.img, 0);
    copy(cb, down.buf, W * H * 4, mvsr.img, 0);
    copy(cb, down.buf, W * H * 8, bias.img, 0);
    copy(cb, down.buf, W * H * 9, eout.img, 0);
    barrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_HOST_READ_BIT);
    VK(vkEndCommandBuffer(cb));
    VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    VK(vkQueueSubmit(queue, 1, &si, VK_NULL_HANDLE));
    VK(vkQueueWaitIdle(queue));

    int bad = 0, marked = 0, outside = 0;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            int i = y * W + x, row = y >= 4 && y <= 11;
            int expect = row && ((x >= 2 && x <= 4) || (x >= 10 && x <= 12));   // uncovered ground, the character's new place
            int b = down.map[W * H * 8 + i] > 127;
            const uint16_t *m = (const uint16_t *)down.map + 2 * i, *s = (const uint16_t *)(down.map + W * H * 4) + 2 * i;
            float mx = half_to_float(m[0]), my = half_to_float(m[1]), sx = half_to_float(s[0]), sy = half_to_float(s[1]);
            float px = x + 0.5f + mx, py = y + 0.5f + my, qx = x + 0.5f + sx, qy = y + 0.5f + sy;
            int out_m = !(px >= 0 && px <= W && py >= 0 && py <= H), out_s = !(qx >= 0 && qx <= W && qy >= 0 && qy <= H);
            marked += b, outside += out_s;
            if (b != expect) { fprintf(stderr, "history mask at (%d,%d): %d, expected %d\n", x, y, b, expect); bad++; }
            if (out_m) { fprintf(stderr, "frame generation's motion outside the picture at (%d,%d)\n", x, y); bad++; }
            if (dlss && out_s) {
                if (bad < 40) fprintf(stderr, "DLSS's motion outside the picture at (%d,%d): (%g,%g)\n", x, y, sx, sy);
                bad++;
            }
            if (!dlss && b && !(sx == -4.0f * W && sy == -4.0f * H)) {
                fprintf(stderr, "FSR's motion at the marked (%d,%d) is (%g,%g), not outside the picture\n", x, y, sx, sy);
                bad++;
            }
            if (!b && (sx != mx || sy != my)) { fprintf(stderr, "upscaler motion != motion at (%d,%d)\n", x, y); bad++; }
        }
    printf("temporal mv %s: drop %u, %d pixels in the history mask, %d upscaler motions outside the picture, %d problems\n",
           argv[1], pc.drop, marked, outside, bad);
    float exposure[2];
    memcpy(exposure, down.map + W * H * 9, sizeof exposure);
    printf("exposure %g, beside it %g\n", exposure[0], exposure[1]);
    vkDestroyPipeline(dev, pipe, NULL);
    vkDestroyShaderModule(dev, sm, NULL);
    vkDestroyPipelineLayout(dev, pl, NULL);
    vkDestroyDescriptorPool(dev, dp, NULL);
    vkDestroyDescriptorSetLayout(dev, sl, NULL);
    vkDestroySampler(dev, samp, NULL);
    vkDestroyCommandPool(dev, pool, NULL);
    for (int i = 0; i < 10; i++) {
        vkDestroyImageView(dev, all[i].view, NULL);
        vkDestroyImage(dev, all[i].img, NULL);
        vkFreeMemory(dev, all[i].mem, NULL);
    }
    vkDestroyBuffer(dev, up.buf, NULL), vkFreeMemory(dev, up.mem, NULL);
    vkDestroyBuffer(dev, down.buf, NULL), vkFreeMemory(dev, down.mem, NULL);
    vkDestroyDevice(dev, NULL);
    vkDestroyInstance(inst, NULL);
    return bad ? 1 : 0;
}
'''


def source(mutate=None):
    """The fixture, with vk_temporal.c's own push constants, tolerance and drop choice (mutate: text -> text)."""
    temporal = (ROOT / "runtime/vk_temporal.c").read_text(encoding="utf-8")
    pc = re.search(r"struct \{ float r\[16\], size\[2\][^;]*; uint32_t chars, drop, expo; \} pc;", temporal)
    tolerance = re.search(r"#define BIAS_TOLERANCE [0-9.]+f", temporal)
    if not pc or not tolerance:
        raise AssertionError("vk_temporal.c's push constants or tolerance moved: update this test")
    choice = function(temporal, "static int temporal_drop_default(")
    if mutate:
        choice = mutate(choice)
    return HEAD + tolerance[0] + "\n" + choice + "\n" + MAIN.replace("PC_STRUCT", pc[0])


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "local Vulkan GPU/compiler required")
class TemporalMotionGpuTests(unittest.TestCase):
    def test_the_shipped_shader_is_built_from_its_source(self):
        header = (ROOT / "runtime/temporal_mv_spv.h").read_text(encoding="utf-8")
        recorded = re.search(r"source sha256 ([0-9a-f]{64})", header)[1]
        shader = (ROOT / "runtime/shaders/temporal_mv.comp").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(recorded, hashlib.sha256(shader).hexdigest(), "run tools/build_shaders.py")

    def build(self, folder, code):
        (folder / "fixture.c").write_text(code, encoding="utf-8")
        command = [str(CC), "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                   "-I", str(ROOT / "runtime"), "-I", str(DEPS / "include"), "fixture.c", "-L", str(DEPS / "lib"),
                   *aod_toolchain.VULKAN_LIBS, "-o", EXE]
        p = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def fixture(self, folder, backend, exposure="2521.39", bound="1"):
        p = subprocess.run([str(folder / EXE), backend, exposure, bound], cwd=folder, capture_output=True, text=True, timeout=60)
        aod_toolchain.skip_without_vulkan(self, p)
        return p

    def test_dlss_gets_no_motion_out_of_the_picture_and_fsr_does(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-temporal-mv-") as tmp:
            folder = Path(tmp)
            self.build(folder, source())
            p = self.fixture(folder, "dlss")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("drop 0, 48 pixels in the history mask, 0 upscaler motions outside the picture", p.stdout)
            p = self.fixture(folder, "fsr")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("drop 1, 48 pixels in the history mask, 48 upscaler motions outside the picture", p.stdout)
            # 0.3.9's choice (the drop for every upscaler) gives DLSS the motions out of the picture: the check fails.
            self.build(folder, source(lambda text: text.replace("return !dlss;", "return (void)dlss, 1;")))
            p = self.fixture(folder, "dlss")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("DLSS's motion outside the picture", p.stderr)


    def test_dlss_gets_the_games_exposure(self):
        """GitHub #128: DLSS judges its history in the brightness it is told. In a dark cave the game's exposure is about
        2,500 and DLSS's own measure was far below it, so it kept the copies a turning camera leaves there."""
        with tempfile.TemporaryDirectory(prefix="hwaoi-temporal-expo-") as tmp:
            folder = Path(tmp)
            self.build(folder, source())
            for held, bound, expect in (("2521.39", "1", "2521.39"), ("0.0126915", "1", "0.0126915"), ("0", "1", "1"),
                                        ("nan", "1", "1"), ("-3", "1", "1"), ("1e30", "1", "1"), ("2521.39", "0", "7"),
                                        ("2521.39", "2", "1")):
                # bound 0: the scene had none, the last one's stays; 2: the tone-mapped picture, whose exposure is 1
                p = self.fixture(folder, "dlss", held, bound)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn(f"exposure {expect}, beside it 7\n", p.stdout, (held, bound))

    def test_the_exposure_goes_from_the_bloom_to_dlss(self):
        temporal = (ROOT / "runtime/vk_temporal.c").read_text(encoding="utf-8")
        self.assertIn("t->format == VK_FORMAT_R32_SFLOAT && t->width == 4 && t->height == 1", temporal)
        self.assertIn("const VkTexImage *e = hdr && (exposure_told() || reactive()) ? game_exposure(ex) : NULL;", temporal)
        # an upscaling mode: the tone-mapped picture, decoded from sRGB by the blit into T.cin, with the exposure 1
        self.assertIn("int decoded = copy && cf == VK_FORMAT_R8G8B8A8_SRGB && exposure_told();", temporal)
        self.assertIn(".expo = {decoded || (!copy && run->expo_ok) ? run->expo.img : VK_NULL_HANDLE,", temporal)
        self.assertIn(".hdr = !copy || decoded,", temporal)
        self.assertIn("pc.expo = ev ? 1 : one ? 2 : 0;", temporal)
        self.assertIn("mv_pass(ex, run, zv, sv, ev, !hdr, w, h, run->ux, run->uy);", temporal)
        dlss = (ROOT / "runtime/aod_dlss.cpp").read_text(encoding="utf-8")
        self.assertIn("o.useAutoExposure = expo ? sl::Boolean::eFalse : sl::Boolean::eTrue;", dlss)
        self.assertIn("sl::kBufferTypeExposure", dlss)
        self.assertIn("|| expo != set.expo) {", dlss)   # the options follow when the texture comes or goes


if __name__ == "__main__":
    unittest.main()
