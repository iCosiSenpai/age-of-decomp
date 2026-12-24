"""The present's own passes (runtime/vk_smaa.c, vk_fsr.c, vk_color.c) when the images they need are refused: the frames go
out without the pass, one more try every 5 s and one line for the streak, and the pass is back when memory is. Up to
0.4.5 every frame waited for the whole device and asked again, without a line. Each file whole against stubs: no GPU, no
Vulkan loader, only the headers."""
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
#include <stdio.h>
#include PASS_FILE

static int refuse, tries, idles, idle_fails, images;
static uint64_t clock_ns = 1000000000ull, handles = 1000;
uint64_t kern_now_ns(void) { return clock_ns; }
void rt_log(const char *fmt, ...) { va_list a; va_start(a, fmt); printf("LOG "); vprintf(fmt, a); va_end(a); printf("\n"); }
unsigned cfg_version(void) { return 1; }
double cfg_double(const char *k) { return strstr(k, "BRIGHTNESS") ? 20 : strstr(k, "GAMMA") ? 1 : 100; }
int cfg_int(const char *k) { (void)k; return 80; }
const char *cfg_value(const char *k) { return strstr(k, "PRESET") ? "custom" : strstr(k, "UPSCALER") ? "fsr" : "smaa"; }
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
VkResult vk_device_idle(VkDevice d) { (void)d; idles++; return idle_fails ? idle_fails--, VK_ERROR_OUT_OF_HOST_MEMORY : VK_SUCCESS; }
void vk_queue_lock(void) {}
void vk_queue_unlock(void) {}
VkResult vk_mem_refused(VkResult r) { return r; }
#undef vkCmdBindPipeline
#undef vkCmdBlitImage
#undef vkCmdCopyBufferToImage
#undef vkCmdDispatch
#undef vkCmdPipelineBarrier2
#undef vkCmdPushConstants
void rc_vkCmdBindPipeline(VkCommandBuffer a, VkPipelineBindPoint b, VkPipeline c) { (void)a, (void)b, (void)c; }
void rc_vkCmdBlitImage(VkCommandBuffer a, VkImage b, VkImageLayout c, VkImage d, VkImageLayout e, uint32_t f, const VkImageBlit *g, VkFilter h) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f, (void)g, (void)h; }
void rc_vkCmdCopyBufferToImage(VkCommandBuffer a, VkBuffer b, VkImage c, VkImageLayout d, uint32_t e, const VkBufferImageCopy *f) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f; }
void rc_vkCmdDispatch(VkCommandBuffer a, uint32_t x, uint32_t y, uint32_t z) { (void)a, (void)x, (void)y, (void)z; }
void rc_vkCmdPipelineBarrier2(VkCommandBuffer a, const VkDependencyInfo *d) { (void)a, (void)d; }
void rc_vkCmdPushConstants(VkCommandBuffer a, VkPipelineLayout l, VkShaderStageFlags s, uint32_t o, uint32_t n, const void *p) {
    (void)a, (void)l, (void)s, (void)o, (void)n, (void)p; }
void rec_push(PFN_vkCmdPushDescriptorSetKHR fn, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t set, uint32_t n,
              const VkWriteDescriptorSet *w) { (void)fn, (void)cb, (void)bp, (void)l, (void)set, (void)n, (void)w; }
static VkResult made(void *out) { *(uint64_t *)out = ++handles; return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateComputePipelines(VkDevice d, VkPipelineCache c, uint32_t n, const VkComputePipelineCreateInfo *i, const VkAllocationCallbacks *a, VkPipeline *o) { (void)d, (void)c, (void)n, (void)i, (void)a; return made(o); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorSetLayout(VkDevice d, const VkDescriptorSetLayoutCreateInfo *i, const VkAllocationCallbacks *a, VkDescriptorSetLayout *o) { (void)d, (void)i, (void)a; return made(o); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateImageView(VkDevice d, const VkImageViewCreateInfo *i, const VkAllocationCallbacks *a, VkImageView *o) { (void)d, (void)i, (void)a; return made(o); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreatePipelineLayout(VkDevice d, const VkPipelineLayoutCreateInfo *i, const VkAllocationCallbacks *a, VkPipelineLayout *o) { (void)d, (void)i, (void)a; return made(o); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSampler(VkDevice d, const VkSamplerCreateInfo *i, const VkAllocationCallbacks *a, VkSampler *o) { (void)d, (void)i, (void)a; return made(o); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateShaderModule(VkDevice d, const VkShaderModuleCreateInfo *i, const VkAllocationCallbacks *a, VkShaderModule *o) { (void)d, (void)i, (void)a; return made(o); }
VKAPI_ATTR void VKAPI_CALL vkDestroyDescriptorSetLayout(VkDevice d, VkDescriptorSetLayout o, const VkAllocationCallbacks *a) { (void)d, (void)o, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroyImageView(VkDevice d, VkImageView o, const VkAllocationCallbacks *a) { (void)d, (void)o, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroyPipeline(VkDevice d, VkPipeline o, const VkAllocationCallbacks *a) { (void)d, (void)o, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroyPipelineLayout(VkDevice d, VkPipelineLayout o, const VkAllocationCallbacks *a) { (void)d, (void)o, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroySampler(VkDevice d, VkSampler o, const VkAllocationCallbacks *a) { (void)d, (void)o, (void)a; }
VKAPI_ATTR void VKAPI_CALL vkDestroyShaderModule(VkDevice d, VkShaderModule o, const VkAllocationCallbacks *a) { (void)d, (void)o, (void)a; }
static VKAPI_ATTR void VKAPI_CALL nothing(void) {}
VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice d, const char *n) { (void)d, (void)n; return nothing; }
VkResult vmaCreateImage(VmaAllocator v, const VkImageCreateInfo *i, const VmaAllocationCreateInfo *c, VkImage *img, VmaAllocation *m, VmaAllocationInfo *o) {
    (void)v, (void)i, (void)c, (void)o, (void)m;
    if (refuse && i->extent.width > 1000) return tries++, VK_ERROR_OUT_OF_DEVICE_MEMORY;   // not SMAA's small tables
    images++;
    return made(img);
}
void vmaDestroyImage(VmaAllocator v, VkImage img, VmaAllocation m) { (void)v, (void)img, (void)m; images--; }
static char memory[1 << 20];
VkResult vmaCreateBuffer(VmaAllocator v, const VkBufferCreateInfo *b, const VmaAllocationCreateInfo *c, VkBuffer *o, VmaAllocation *m, VmaAllocationInfo *i) {
    (void)v, (void)b, (void)c, (void)m;
    if (i) i->pMappedData = memory;
    return made(o);
}
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation m) { (void)v, (void)b, (void)m; }
VkResult vmaMapMemory(VmaAllocator v, VmaAllocation m, void **p) { (void)v, (void)m; *p = memory; return VK_SUCCESS; }
void vmaUnmapMemory(VmaAllocator v, VmaAllocation m) { (void)v, (void)m; }
VkResult vmaFlushAllocation(VmaAllocator v, VmaAllocation m, VkDeviceSize o, VkDeviceSize s) { (void)v, (void)m, (void)o, (void)s; return VK_SUCCESS; }

static int frame(int h) {   // one present: whether the pass drew
    const int crop[4] = {0, 0, 1920, h}, to[4] = {0, 0, 2560, 1440 * h / 1080};
    clock_ns += 16666667;
    VkImage src = (VkImage)(uintptr_t)7, out = VK_NULL_HANDLE;
    VkFormat f = VK_FORMAT_R8G8B8A8_UNORM;
    (void)to, (void)out;
#if PASS == 0
    return vk_smaa_record(VK_NULL_HANDLE, src, f, crop, 0, &out, &f);
#elif PASS == 1
    return vk_fsr_record(VK_NULL_HANDLE, 0, src, f, 1920, h, crop, (VkImage)(uintptr_t)8, to);
#else
    return vk_color_record(VK_NULL_HANDLE, 0, src, f, crop) != VK_NULL_HANDLE;
#endif
}
int main(void) {
    int drew = 0, back = 0;
    for (int i = 0; i < 5; i++) drew += frame(1080);
    refuse = 1;
    for (int i = 0; i < 1200; i++) drew += frame(1000);   // 20 s at another size, without memory for it
    refuse = 0;
    while (back < 1200 && !frame(1000)) back++;
    for (int i = 0; i < 5; i++) drew += frame(1000);
    printf("DREW %d BACK %d TRIES %d IDLES %d\n", drew, back, tries, idles);
    // a wait for the device that fails proves nothing finished: the images in use stay
    int had = images;
    idle_fails = 1;
    printf("UNPROVEN %d %d\n", frame(900), images == had);
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "the toolchain's compiler and the Vulkan headers are required")
class PresentPassRetryTests(unittest.TestCase):
    def run_pass(self, number, source):
        deps = aod_toolchain.GPU_DEPS
        with tempfile.TemporaryDirectory(prefix="aod-pass-") as tmp:
            c, exe = Path(tmp) / "fixture.c", Path(tmp) / ("pass" + aod_toolchain.EXE)
            c.write_text(FIXTURE, encoding="utf-8")
            p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-w", "-march=x86-64-v3", f"-DPASS={number}",
                                f'-DPASS_FILE="{source}"', *(["-D_WIN32_WINNT=0x0A00"] if os.name == "nt" else []),
                                "-I", str(ROOT / "runtime"), "-I", str(deps / "include"), "-I", str(deps / "include/vma"),
                                str(c), "-o", str(exe), *aod_toolchain.LIBM], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr[:3000])
            return subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, check=True).stdout

    def test_a_refused_image_is_asked_for_again_every_five_seconds(self):
        for number, source, name in ((0, "vk_smaa.c", "SMAA"), (1, "vk_fsr.c", "FSR 1 on the window"),
                                     (2, "vk_color.c", "the colour adjustment")):
            with self.subTest(source):
                out = self.run_pass(number, source)
                drew, back, tries, idles = map(int, re.search(r"DREW (\d+) BACK (\d+) TRIES (\d+) IDLES (\d+)", out).groups())
                self.assertEqual(drew, 10, out)
                self.assertLessEqual(back, 300, out)
                self.assertTrue(4 <= tries <= 5, out)
                self.assertLessEqual(idles, 2, out)
                streak = out[:out.index("DREW")]
                self.assertEqual(streak.count(f"LOG vk: no memory for {name}: off, and tried again every 5 s"), 1, out)
                self.assertEqual(streak.count(f"LOG vk: {name} is on again"), 1, out)
                self.assertRegex(out, r"UNPROVEN 0 1")


if __name__ == "__main__":
    unittest.main()
