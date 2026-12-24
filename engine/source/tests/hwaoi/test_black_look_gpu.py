"""Whether the picture the game presents is black, asked of a real graphics card (vk_backend.c picture_look).

The check runs on every PC from the first picture until one is not black, so its commands have to be right on every
driver: the production code records them here for textures of the test's own, and the validation layer, where there is one,
counts what is wrong with them. A picture is black up to 8 of 255 in its own codes (sRGB or not), only the presented part
of the texture counts, and the game's loading sign, a mark of 60 x 90 pixels in the corner of a black 1920x1080 picture,
is found within a few looks.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS


def source():
    backend = (ROOT / "runtime/vk_backend.c").read_text(encoding="utf-8")
    a = backend.index("enum { LOOK_W = 64")
    look = backend[a:backend.index("static const struct { const char *why; UiTextId head, text; } black_says", a)]
    return r'''
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vk.h"
// Recorded directly, without the runtime's command recorder.
#undef vkCmdPipelineBarrier2
#undef vkCmdBlitImage
#undef vkCmdCopyImageToBuffer
#undef vkCmdCopyBufferToImage
#define REQUIRE(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define VK(x) REQUIRE((x) == VK_SUCCESS)
static VkCtx context;
VkCtx *vk_ctx(void) { return &context; }
static char said[300];
static int lines;
void rt_log(const char *f, ...) {
    va_list a;
    va_start(a, f), vsnprintf(said, sizeof said, f, a), va_end(a);
    lines++, fprintf(stderr, "%s\n", said);
}
static VkQueue queue;
static VkCommandBuffer cb;
static int recording, no_memory, gone_images, gone_buffers;
static uint64_t issued = 100, done = 100;                  // the timeline
static VkDeviceMemory allocate(const VkMemoryRequirements *r, VkMemoryPropertyFlags flags) {
    uint32_t i = 0;
    while (i < context.mem_props.memoryTypeCount && !((r->memoryTypeBits >> i & 1) &&
           (context.mem_props.memoryTypes[i].propertyFlags & flags) == flags)) i++;
    REQUIRE(i < context.mem_props.memoryTypeCount);
    VkMemoryAllocateInfo a = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r->size, .memoryTypeIndex = i};
    VkDeviceMemory m;
    VK(vkAllocateMemory(context.device, &a, NULL, &m));
    return m;
}
// VMA's part, with plain memory. The fixture's own calls give it no allocator and no wishes.
static VmaAllocator none;
static const VmaAllocationCreateInfo any;
VkResult vmaCreateImage(VmaAllocator v, const VkImageCreateInfo *ii, const VmaAllocationCreateInfo *ai, VkImage *image,
                        VmaAllocation *alloc, VmaAllocationInfo *info) {
    (void)v, (void)ai, (void)info;
    if (no_memory) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    VkMemoryRequirements r;
    VK(vkCreateImage(context.device, ii, NULL, image));
    vkGetImageMemoryRequirements(context.device, *image, &r);
    VkDeviceMemory m = allocate(&r, 0);
    VK(vkBindImageMemory(context.device, *image, m, 0));
    *alloc = (VmaAllocation)(uintptr_t)m;
    return VK_SUCCESS;
}
VkResult vmaCreateBuffer(VmaAllocator v, const VkBufferCreateInfo *bi, const VmaAllocationCreateInfo *ai, VkBuffer *buffer,
                         VmaAllocation *alloc, VmaAllocationInfo *info) {
    (void)v, (void)ai;
    VkMemoryRequirements r;
    VK(vkCreateBuffer(context.device, bi, NULL, buffer));
    vkGetBufferMemoryRequirements(context.device, *buffer, &r);
    VkDeviceMemory m = allocate(&r, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    VK(vkBindBufferMemory(context.device, *buffer, m, 0));
    VK(vkMapMemory(context.device, m, 0, VK_WHOLE_SIZE, 0, &info->pMappedData));
    *alloc = (VmaAllocation)(uintptr_t)m;
    return VK_SUCCESS;
}
VkResult vmaInvalidateAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize n) { (void)v, (void)a, (void)o, (void)n; return VK_SUCCESS; }
static void destroy(VkImage i, VkBuffer b, VmaAllocation a) {
    if (i) vkDestroyImage(context.device, i, NULL);
    if (b) vkDestroyBuffer(context.device, b, NULL);
    vkFreeMemory(context.device, (VkDeviceMemory)(uintptr_t)a, NULL);
}
void vk_defer_image(VkImage i, VmaAllocation a) { if (i) destroy(i, VK_NULL_HANDLE, a), gone_images++; }
void vk_defer_buffer(VkBuffer b, VmaAllocation a) { if (b) destroy(VK_NULL_HANDLE, b, a), gone_buffers++; }
static void begin(void) {
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    VK(vkResetCommandBuffer(cb, 0));
    VK(vkBeginCommandBuffer(cb, &bi));
}
static void run(void) {
    VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    VK(vkEndCommandBuffer(cb));
    VK(vkQueueSubmit(queue, 1, &si, VK_NULL_HANDLE));
    VK(vkQueueWaitIdle(queue));
}
VkCommandBuffer vk_upload_begin(void) { begin(), recording = 1; return cb; }
void vk_upload_end(void) { run(), recording = 0; }
uint64_t vk_sync_fence_done(void) { return done; }
uint64_t vk_sync_issued(void) { return issued; }
''' + look + r'''
static int errors;
static VKAPI_ATTR VkBool32 VKAPI_CALL message(VkDebugUtilsMessageSeverityFlagBitsEXT s, VkDebugUtilsMessageTypeFlagsEXT t,
                                              const VkDebugUtilsMessengerCallbackDataEXT *d, void *u) {
    (void)s, (void)t, (void)u;
    fprintf(stderr, "validation: %s\n", d->pMessage);
    return errors++, VK_FALSE;
}
static void device(void) {
    VkApplicationInfo ai = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_3};
    uint32_t n = 0;
    vkEnumerateInstanceLayerProperties(&n, NULL);
    VkLayerProperties *l = calloc(n + 1, sizeof *l);
    vkEnumerateInstanceLayerProperties(&n, l);
    int layer = 0;
    for (uint32_t i = 0; i < n; i++) layer |= !strcmp(l[i].layerName, "VK_LAYER_KHRONOS_validation");
    free(l);
    VkDebugUtilsMessengerCreateInfoEXT mi = {.sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT,
        .messageSeverity = VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT | VK_DEBUG_UTILS_MESSAGE_SEVERITY_WARNING_BIT_EXT,
        .messageType = VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT, .pfnUserCallback = message};
    VkValidationFeatureEnableEXT sync = VK_VALIDATION_FEATURE_ENABLE_SYNCHRONIZATION_VALIDATION_EXT;
    VkValidationFeaturesEXT vf = {.sType = VK_STRUCTURE_TYPE_VALIDATION_FEATURES_EXT, .pNext = &mi,
                                  .enabledValidationFeatureCount = 1, .pEnabledValidationFeatures = &sync};
    const char *layers[] = {"VK_LAYER_KHRONOS_validation"}, *ext[] = {"VK_EXT_debug_utils"};
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pNext = layer ? &vf : NULL, .pApplicationInfo = &ai,
        .enabledLayerCount = layer ? 1 : 0, .ppEnabledLayerNames = layers, .enabledExtensionCount = layer ? 1 : 0,
        .ppEnabledExtensionNames = ext};
    VK(vkCreateInstance(&ici, NULL, &context.instance));
    if (layer) {
        PFN_vkCreateDebugUtilsMessengerEXT make =
            (PFN_vkCreateDebugUtilsMessengerEXT)(void *)vkGetInstanceProcAddr(context.instance, "vkCreateDebugUtilsMessengerEXT");
        VkDebugUtilsMessengerEXT m;
        VK(make(context.instance, &mi, NULL, &m));
    }
    printf("validation layer: %s\n", layer ? "on" : "not installed");
    VK(vkEnumeratePhysicalDevices(context.instance, &n, NULL));
    REQUIRE(n);
    VkPhysicalDevice *d = calloc(n, sizeof *d);
    VK(vkEnumeratePhysicalDevices(context.instance, &n, d));
    context.phys = d[0], free(d);
    vkGetPhysicalDeviceMemoryProperties(context.phys, &context.mem_props);
    float one = 1;                                         // family 0: graphics, on every driver this runs on
    VkPhysicalDeviceVulkan13Features f = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .synchronization2 = VK_TRUE};
    VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &one};
    VkDeviceCreateInfo di = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &f, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi};
    VK(vkCreateDevice(context.phys, &di, NULL, &context.device));
    vkGetDeviceQueue(context.device, 0, 0, &queue);
    VkCommandPoolCreateInfo pi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT};
    VkCommandPool pool;
    VK(vkCreateCommandPool(context.device, &pi, NULL, &pool));
    VkCommandBufferAllocateInfo ca = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1};
    VK(vkAllocateCommandBuffers(context.device, &ca, &cb));
}

// The game's texture: W x H, of which the present shows CW x CH from its corner.
enum { W = 2560, H = 1440, CW = 1920, CH = 1080 };
static const int crop[4] = {0, 0, CW, CH};
static VkTexImage tex;
static VmaAllocation tex_alloc;
static void texture(VkFormat format) {
    VkImageCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = format,
        .extent = {W, H, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT};
    if (tex.image) destroy(tex.image, VK_NULL_HANDLE, tex_alloc);
    VK(vmaCreateImage(none, &ii, &any, &tex.image, &tex_alloc, NULL));
    tex.format = format, tex.width = W, tex.height = H;
}
// All of it in one code of 255, then a rectangle in another.
static void paint(int code, int x, int y, int w, int h, int sign) {
    static VkBuffer buffer;
    static VmaAllocation alloc;
    static VmaAllocationInfo info;
    static int laid;
    static VkImage last;
    if (!buffer) {
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = 4ull * W * H, .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT};
        VK(vmaCreateBuffer(none, &bi, &any, &buffer, &alloc, &info));
    }
    uint8_t *p = info.pMappedData;
    for (int i = 0; i < W * H; i++) p[4 * i] = p[4 * i + 1] = p[4 * i + 2] = (uint8_t)code, p[4 * i + 3] = 255;
    for (int j = y; j < y + h; j++) for (int i = x; i < x + w; i++) memset(p + 4 * (j * W + i), sign, 3);
    laid = laid && last == tex.image, last = tex.image;
    begin();
    look_barrier(cb, tex.image, laid ? VK_IMAGE_LAYOUT_GENERAL : VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_GENERAL,
                 VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, 0, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, VK_ACCESS_2_MEMORY_WRITE_BIT);
    VkBufferImageCopy c = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .imageExtent = {W, H, 1}};
    vkCmdCopyBufferToImage(cb, buffer, tex.image, VK_IMAGE_LAYOUT_GENERAL, 1, &c);
    run(), laid = 1;
}
static uint64_t frame;
// Presents until the picture was looked at n times more, or one was found not to be black.
static void present(int n, uint64_t value) {
    for (uint64_t until = look.looked + (uint64_t)n; !look.over && look.looked < until;) {
        picture_look(&tex, crop, ++frame, value ? issued + 1 : 0);
        done = ++issued - 1;                               // this present's value, and the one before it is done
    }
}
static void again(void) { memset(&look, 0, sizeof look); }

int main(void) {
    device();
    static const VkFormat formats[] = {VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R8G8B8A8_SRGB, VK_FORMAT_B8G8R8A8_UNORM, VK_FORMAT_B8G8R8A8_SRGB};
    for (unsigned f = 0; f < 4; f++) {
        texture(formats[f]);
        again(), paint(0, 0, 0, 0, 0, 0), present(5, f & 1);
        REQUIRE(!look.over && look.looked == 5);
        paint(8, 0, 0, 0, 0, 0), present(3, 0);            // as dark as black on any screen
        REQUIRE(!look.over && look.looked == 8);
        paint(0, CW, 0, W - CW, H, 255), present(3, 0);    // bright, but outside what is shown
        REQUIRE(!look.over && look.looked == 11);
        paint(0, 0, CH, W, H - CH, 255), present(3, 0);
        REQUIRE(!look.over && look.looked == 14);
        REQUIRE(lines == (int)(3 * f));
        paint(0, 1740, 910, 60, 90, 250), present(3, 0);   // the game's loading sign
        REQUIRE(look.over == 1 && lines == (int)(3 * f + 1));
        REQUIRE(strstr(said, "picture: the game's own is not black by present ") && atoi(strstr(said, "after ") + 6) >= 14);
        again(), paint(16, 0, 0, 0, 0, 0), present(1, 0);
        REQUIRE(look.over == 1);
        // A mark smaller than a cell of the look is found too: each look takes other texels of it.
        again(), paint(0, 700, 500, 9, 9, 255), present(60, 0);
        REQUIRE(look.over == 1);
    }
    int images = gone_images, buffers = gone_buffers;
    REQUIRE(images == 12 && buffers == 12);                // nothing is kept once it is over
    // One frame out of LOOK_EVERY, and never a second one before the first has been read.
    again(), paint(0, 0, 0, 0, 0, 0), frame = 0;
    done = 0;
    for (int i = 0; i < 300; i++) picture_look(&tex, crop, ++frame, 0), issued++;
    REQUIRE(look.value && !look.looked);
    done = issued, picture_look(&tex, crop, ++frame, 0);
    REQUIRE(look.looked == 1 && !look.over);
    look_end();
    // No memory for it: over, and no harm done.
    again(), no_memory = 1, frame = LOOK_EVERY - 1, picture_look(&tex, crop, ++frame, 0);
    REQUIRE(look.over && !look.image && !look.buffer);
    picture_look(&tex, crop, frame += LOOK_EVERY, 0);
    REQUIRE(!errors);
    printf("the look at the picture passed: 4 formats\n");
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "local Vulkan GPU and compiler required")
class BlackLookGpu(unittest.TestCase):
    def test_black_and_not_black_are_told_apart(self):
        with tempfile.TemporaryDirectory(prefix="aod-black-look-") as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(source(), encoding="utf-8")
            exe = tmp / ("fixture" + aod_toolchain.EXE)
            built = subprocess.run([str(CC), "-std=gnu11", "-O2", "-Wall", "-Wno-nonnull", "-I", str(ROOT / "runtime"), "-I",
                                    str(DEPS / "include"), "-I", str(DEPS / "include/vma"), str(tmp / "fixture.c"),
                                    "-L", str(DEPS / "lib"), *aod_toolchain.VULKAN_LIBS, "-o", str(exe)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr[-6000:])
            run = subprocess.run([str(exe)], cwd=tmp, env=aod_toolchain.vulkan_env(), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=120)
            aod_toolchain.skip_without_vulkan(self, run)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr[-6000:])
            self.assertIn("4 formats", run.stdout)


if __name__ == "__main__":
    unittest.main()
