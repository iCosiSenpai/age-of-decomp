"""Buffer textures in the two memos of a draw's descriptors (vk_exec_draw.c), the runtime's own functions against stubs.
bind_sig: a draw that differs from the one before it only in a buffer texture's handle builds its descriptors again. Up to
0.4.8 rs_list left those handles out, and the draw read the buffer of the draw before it.
texel_view_of: a view kept for a buffer is not given to another buffer that got the same handle after a pool went."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402
from test_scene_lod_bias import function  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEPS = aod_toolchain.GPU_DEPS / "include"

HEAD = r'''
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include "tex.h"
#include "nvn_hmap.h"
#include "vk_exec.h"
#include "vk_temporal.h"
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "check line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define MAX_DESC 1024
#define MAX_BINDINGS 128
#define DS_SIG_BYTES 64
static VkCtx context;
VkCtx *vk_ctx(void) { return &context; }
void rt_fatal(const char *fmt, ...) { va_list ap; va_start(ap, fmt); vfprintf(stderr, fmt, ap); va_end(ap); exit(73); }
void rt_log(const char *fmt, ...) { (void)fmt; }
uint32_t vk_texture_slots_gen(void) { return 1; }
uint32_t vk_texture_epoch(void) { return 1; }
uint32_t vk_sampler_gen(void) { return 1; }
uint64_t vk_mem_gen(void) { return 1; }
uint64_t vk_usnap_gen(void) { return 1; }
float vk_temporal_lod_bias(void) { return 0; }
static uint64_t pool_gen = 1;
uint64_t vk_mem_pool_gen(void) { return pool_gen; }
static int views, dropped;
VKAPI_ATTR VkResult VKAPI_CALL vkCreateBufferView(VkDevice d, const VkBufferViewCreateInfo *i, const VkAllocationCallbacks *a, VkBufferView *o) {
    (void)d, (void)i, (void)a; *o = (VkBufferView)(uintptr_t)++views; return VK_SUCCESS; }
void vk_defer_buffer_view(VkBufferView v) { (void)v; dropped++; }
static int g_tjit, c0_binst;
static uint64_t bind_gen = 1;
static uint64_t tbv_made, tbv_failed;
static int nvn_stage_of(uint32_t s) { return s == VK_SHADER_STAGE_VERTEX_BIT ? NVN_STAGE_VS : NVN_STAGE_FS; }
static int c0_on(void) { return 0; }
static int ssbo_slot(const GfxShaderRes *r, int st, int *ubo) { (void)st; *ubo = 0; return r->slot; }
static int ubo_ptr_res(const GfxShaderRes *r) { (void)r; return 0; }
static uint64_t ubo_ptr(const VkExec *ex, int st, const GfxShaderRes *r) { (void)ex, (void)st, (void)r; return 0; }
static void support_in(const VkExec *ex, float in[3]) { (void)ex, (void)in; }
@CODE@
int main(void) {
    static prog_t prog;
    static VkExec ex;
    ex.prog = &prog;
    static const VkDescriptorType types[] = {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER,
                                             VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER};
    for (int t = 0; t < 4; t++) {
        int img = t >= 2;
        GfxShaderRes res = {.slot = 7};
        VkPipeBinding one = {.kind = img ? GFX_RES_IMG : GFX_RES_TEX, .type = types[t], .count = 1,
                             .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .res = &res};
        VkPipeInfo info = {.n_bindings = 1, .bindings = &one};
        rs_last = NULL;
        nvn_hm_clear(&rs_lists, free);
        typeof(&ex.tex[0][0]) slot = img ? (void *)&ex.img[NVN_STAGE_FS][7] : (void *)&ex.tex[NVN_STAGE_FS][7];
        *slot = 100, bind_gen++;
        CHECK(!bind_sig(&ex, &info));
        bind_gen++;
        CHECK(bind_sig(&ex, &info));                  // the same handle bound again
        *slot = 101, bind_gen++;
        CHECK(!bind_sig(&ex, &info));                 // another one
        CHECK(bind_sig(&ex, &info));
    }
    VkBuffer a = (VkBuffer)(uintptr_t)5;
    VkBufferView v = texel_view_of(a, 256, 4096, VK_FORMAT_R32_UINT);
    CHECK(v && texel_view_of(a, 256, 4096, VK_FORMAT_R32_UINT) == v && views == 1);
    pool_gen++;   // the pool of buffer 5 went and another one got the handle
    VkBufferView w = texel_view_of(a, 256, 4096, VK_FORMAT_R32_UINT);
    CHECK(w && w != v && dropped == 1 && texel_view_of(a, 256, 4096, VK_FORMAT_R32_UINT) == w && views == 2);
    puts("texel buffer binds check passed");
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and (DEPS / "vulkan/vulkan.h").is_file(), "clang and the Vulkan headers required")
class TexelBufferBindTests(unittest.TestCase):
    def test_another_buffer_texture_is_another_draw_and_another_buffer_another_view(self):
        draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
        lines = draw.splitlines()
        first = next(i for i, l in enumerate(lines) if l.startswith("#define RS_BYTES"))
        last = next(i for i, l in enumerate(lines) if l.startswith("static const RsList *rs_last_l;"))
        # RS and the lists' types and variables, as they are declared there
        state = "\n".join(lines[first:last + 1]) + "\n"
        views = "\n".join(l for l in lines if l.startswith("#define TBV_SLOTS") or l.endswith("} TBV[TBV_SLOTS];")) + "\n"
        code = HEAD.replace("@CODE@", "".join([state, views, function(draw, "static VkBufferView texel_view_of("),
                                               function(draw, "static void rs_add("),
                                               function(draw, "static const RsList *rs_list("),
                                               function(draw, "static int bind_sig(")]))
        with tempfile.TemporaryDirectory(prefix="aod-texel-") as tmp:
            c, exe = Path(tmp) / "fixture.c", Path(tmp) / ("texel" + aod_toolchain.EXE)
            c.write_text(code, encoding="utf-8")
            p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Wno-unused-function",
                                "-Wno-unused-variable", "-Wno-missing-field-initializers", "-Wno-nullability-completeness",
                                "-march=x86-64-v3", "-I", str(ROOT / "runtime"), "-I", str(DEPS), "-I", str(DEPS / "vma"),
                                str(c), "-o", str(exe), *aod_toolchain.LIBM], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr[:4000])
            p = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("check passed", p.stdout)


if __name__ == "__main__":
    unittest.main()
