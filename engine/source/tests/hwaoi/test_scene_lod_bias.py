"""The LOD bias of a scene that DLSS or FSR scales up (vk_temporal.h VK_TEMPORAL_LOD): the scene's draws sample their mip-
mapped 2D textures through a sampler of their own with log2(scene / output) added to the game's bias, every other draw
through the game's, and neither of the two descriptor memos (vk_exec_draw.c tex_info_lookup and bind_sig) hands one
draw the other's. Up to 0.4.5 every texture was sampled for the small picture. The runtime's own functions against stubs:
no GPU, only the Vulkan headers. That the bias is there in every scene, also in one without the jitter, is
test_temporal_history.py's."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEPS = aod_toolchain.GPU_DEPS / "include"

HEAD = r'''
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include "tex.h"
#include "vk_exec.h"
#include "vk_temporal.h"
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "check line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
static VkCtx context = {.props = {.limits = {.maxSamplerLodBias = 15, .maxSamplerAnisotropy = 16}}};
VkCtx *vk_ctx(void) { return &context; }
void rt_fatal(const char *fmt, ...) { va_list ap; va_start(ap, fmt); vfprintf(stderr, fmt, ap); va_end(ap); exit(73); }
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceFeatures2(VkPhysicalDevice d, VkPhysicalDeviceFeatures2 *f) { (void)d, (void)f; }
static float made_bias[64];          // of sampler n + 1
static int made;
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSampler(VkDevice d, const VkSamplerCreateInfo *i, const VkAllocationCallbacks *a, VkSampler *o) {
    (void)d, (void)a;
    made_bias[made] = i->mipLodBias;
    *o = (VkSampler)(uintptr_t)++made;
    return VK_SUCCESS;
}
static float bias_of(VkSampler s) { return made_bias[(uintptr_t)s - 1]; }
// samplers by content (nvn_hmap.h's place) and one descriptor slot a sampler id
static int samplers;
static struct { samp_par k; void *v; } by_content[64];
static int contents;
static void *nvn_hm_get(int *m, const samp_par *k) {
    (void)m;
    for (int i = 0; i < contents; i++) if (!memcmp(&by_content[i].k, k, sizeof *k)) return by_content[i].v;
    return NULL;
}
static void nvn_hm_put(int *m, const samp_par *k, void *v) { (void)m, by_content[contents].k = *k, by_content[contents++].v = v; }
enum { DESC_SAMPLER = 2 };
@SLOT@
typedef struct { uint32_t kind; union { SampSlot sampler; } u; } DescSlot;
static DescSlot slots[8];
static DescSlot *descriptor_slot(const dpool_ref *pool, int id, uint32_t limit, int create) { (void)pool, (void)limit, (void)create; return &slots[id]; }
@TEXTURE@

// what the look-up of a texture reads (vk_exec_draw.c)
static VkTexImage image = {.image = (VkImage)(uintptr_t)88, .format = VK_FORMAT_BC7_SRGB_BLOCK, .aspect = VK_IMAGE_ASPECT_COLOR_BIT, .levels = 8};
static int lookups, memo = 1;
const VkTexImage *vk_texture_by_id_locked(const dpool_ref *p, int id, view_t *v, int *hv) { (void)p, (void)id; if (hv) *hv = 0; if (v) memset(v, 0, sizeof *v), lookups++; return &image; }
void vk_texture_storage_bound_locked(const VkTexImage *img) { (void)img; }
uint32_t vk_texture_slots_gen(void) { return 1; }
uint32_t vk_texture_epoch(void) { return 1; }
uint32_t vk_sampler_gen(void) { return 1; }
uint64_t vk_mem_gen(void) { return 1; }
uint64_t vk_usnap_gen(void) { return 1; }
static uint64_t descriptor_serial = 1;
static void descriptor_state(VkExec *ex) { (void)ex; }
static int td_mode(void) { return memo; }
static uint64_t token_of(const VkExec *ex, uint64_t h) { (void)ex, (void)h; return 1; }
static struct { unsigned td_miss; } BS;
static int view_failed;
static uint32_t token_hash(uint64_t tok, uint64_t more) { return (uint32_t)(((tok >> 32 | more << 32) * 0x9E3779B97F4A7C15ull) >> 32); }
static int in_fbl(const VkExec *ex, VkImage i) { (void)ex, (void)i; return 0; }
static VkImageView get_view(VkExec *ex, const VkTexImage *i, const view_t *v, int hv, uint16_t t, int s) { (void)ex, (void)i, (void)v, (void)hv, (void)t, (void)s; return (VkImageView)(uintptr_t)99; }
VkImageAspectFlags vk_exec_view_aspect(const VkTexImage *i, const view_t *v, int hv) { (void)v, (void)hv; return i->aspect; }
static VkImageView storage_dummy(int a, int b) { (void)a, (void)b; return VK_NULL_HANDLE; }
static int dummy_index(VkImageViewType t, int ms) { (void)t, (void)ms; return 0; }
static struct { VkSampler samp, samp_shadow; struct { VkImageView view; } img[1]; } Z;
static void image_binding_diag(const VkExec *ex, const GfxShaderRes *r, uint64_t h, int storage, int separate, const VkTexImage *img,
                               const view_t *v, int hv, VkImageView raw, const VkDescriptorImageInfo *out) {
    (void)ex, (void)r, (void)h, (void)storage, (void)separate, (void)img, (void)v, (void)hv, (void)raw, (void)out; }
static float scene_bias = -0.585f;
float vk_temporal_lod_bias(void) { return scene_bias; }
static void tex_info_full(VkExec *ex, const GfxShaderRes *r, uint64_t h, int storage, int separate, VkDescriptorImageInfo *out, VkImage *image);

// what the signature of a draw's descriptors reads: a pipeline with nothing but textures that did not change
typedef struct { int st; const GfxShaderRes *res; } RsPtr;
typedef struct { uint32_t off, len; } RsRange;
typedef struct { uint32_t n, bytes; uint8_t sup, c0, ok, np; RsPtr p[4]; RsRange r[1]; } RsList;
static struct { int on; uint64_t h[64]; uint32_t hn; const VkPipeInfo *info; uint64_t gen; uint8_t body[64]; } RS = {.on = 1};
static uint64_t bind_gen = 1;
static uint32_t c0_binst;
static const RsList *rs_list(const VkExec *ex, const VkPipeInfo *info) { (void)ex, (void)info; static const RsList l = {.ok = 1}; return &l; }
static void support_in(const VkExec *ex, float in[3]) { (void)ex, (void)in; }
static uint64_t ubo_ptr(const VkExec *ex, int st, const GfxShaderRes *r) { (void)ex, (void)st, (void)r; return 0; }
'''

TAIL = r'''
static VkSampler sampled(int temporal, int stage, uint16_t type, uint64_t samp) {   // one texture of a draw
    static VkExec ex;
    GfxShaderRes r = {.type = type};
    VkDescriptorImageInfo out;
    g_tjit = temporal, lod_stage = stage == NVN_STAGE_FS;   // as prepare_draw and bind_resources set them
    tex_info_lookup(&ex, &r, samp << 20 | 5, 0, 0, &out);
    return out.sampler;
}
#define NEAR(a, b) (fabsf((a) - (b)) < 1e-4f)
int main(void) {
    enum { T2D = 2, T2DARRAY = 0x102, T3D = 4, CUBE = 5, COMPARE = 0x402, SCENE = VK_TEMPORAL_LOD, JITTERED = VK_TEMPORAL_LOD | VK_TEMPORAL_JITTER };
    const samp_par mips = {.minf = 3, .magf = 1, .lod_max = 1000}, own = {.minf = 5, .magf = 1, .lod_max = 1000, .lod_bias = -0.5f},
                   flat = {.minf = 1, .magf = 1, .lod_max = 1000}, base = {.minf = 3, .magf = 1, .lod_max = 0},
                   shadow = {.minf = 3, .magf = 1, .lod_max = 1000, .cmp_mode = 1};
    const samp_par *const all[] = {&mips, &own, &flat, &base, &shadow};
    for (int i = 0; i < 5; i++) slots[i].kind = DESC_SAMPLER, slots[i].u.sampler.p = *all[i];
    const int VS = NVN_STAGE_VS, FS = NVN_STAGE_FS;
    for (memo = 0; memo <= 2; memo++) {   // TOTK_TEX_MEMO=0, 1 and check
        VkSampler game = sampled(0, FS, T2D, 0), scene = sampled(SCENE, FS, T2D, 0);
        CHECK(NEAR(bias_of(game), 0) && NEAR(bias_of(scene), -0.585f));
        int before = lookups;
        for (int i = 0; i < 100; i++) {   // the shadows' pass and the scene's take turns with one texture
            CHECK(sampled(0, FS, T2D, 0) == game);
            CHECK(sampled(i & 1 ? SCENE : JITTERED, FS, T2D, 0) == scene);
        }
        CHECK(memo != 1 || lookups == before);   // and both stay in the memo
        CHECK(sampled(VK_TEMPORAL_JITTER, FS, T2D, 0) == game);        // a scene as large as the output
        CHECK(sampled(SCENE, VS, T2D, 0) == game);
        CHECK(sampled(SCENE, FS, CUBE, 0) == game && sampled(SCENE, FS, T3D, 0) == game);
        CHECK(sampled(SCENE, FS, T2DARRAY, 0) == scene);
        CHECK(NEAR(bias_of(sampled(SCENE, FS, T2D, 1)), -1.085f) && NEAR(bias_of(sampled(0, FS, T2D, 1)), -0.5f));
        for (uint64_t s = 2; s < 5; s++) CHECK(sampled(SCENE, FS, s == 4 ? COMPARE : T2D, s) == sampled(0, FS, s == 4 ? COMPARE : T2D, s));
    }
    int had = made;
    for (memo = 0; memo <= 2; memo++) {   // a scene of another size later in the run, and the first size again
        scene_bias = -1;
        VkSampler small = sampled(SCENE, FS, T2D, 0);
        CHECK(NEAR(bias_of(small), -1) && made == had + 1 && sampled(SCENE, FS, T2D, 0) == small);
        scene_bias = -0.585f;
        CHECK(NEAR(bias_of(sampled(SCENE, FS, T2D, 0)), -0.585f) && NEAR(bias_of(sampled(0, FS, T2D, 0)), 0));
    }
    scene_bias = -1;

    // what the frame dump prints (vk_dump.c)
    GfxShaderRes r = {.type = T2D}, cube = {.type = CUBE};
    g_tjit = SCENE;
    CHECK(vk_exec_lod_bias(&r, FS, &mips) == -1 && !vk_exec_lod_bias(&r, VS, &mips) && !vk_exec_lod_bias(&cube, FS, &mips) &&
          !vk_exec_lod_bias(&r, FS, &flat));
    g_tjit = VK_TEMPORAL_JITTER;
    CHECK(!vk_exec_lod_bias(&r, FS, &mips));

    // a draw with the same bindings as the one before it is built again when only the bias came or went
    static prog_t prog;
    static VkExec ex;
    VkPipeInfo info = {0};
    ex.prog = &prog;
    const int draws[] = {0, 0, SCENE, SCENE, JITTERED, VK_TEMPORAL_JITTER, 0}, same[] = {0, 1, 0, 1, 1, 0, 1};
    for (int i = 0; i < 7; i++) {
        g_tjit = draws[i];
        CHECK(bind_sig(&ex, &info) == same[i]);
    }
    g_tjit = SCENE;   // ... and when it is another one
    CHECK(!bind_sig(&ex, &info) && bind_sig(&ex, &info));
    scene_bias = -0.585f;
    CHECK(!bind_sig(&ex, &info) && bind_sig(&ex, &info));
    puts("scene LOD bias check passed");
    return 0;
}
'''


def function(source: str, start: str) -> str:
    begin = source.index(start)
    at = source.index("{", begin) + 1
    depth = 1
    while depth:
        depth += (source[at] == "{") - (source[at] == "}")
        at += 1
    return source[begin:at] + "\n"


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and (DEPS / "vulkan/vulkan.h").is_file(), "clang and the Vulkan headers required")
class SceneLodBiasTests(unittest.TestCase):
    def test_the_scene_samples_for_the_output_and_the_rest_as_the_game_does(self):
        tex = (ROOT / "runtime/vk_texture.c").read_text(encoding="utf-8")
        draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
        slot = next(line for line in tex.splitlines() if "} SampSlot;" in line)
        texture = [function(tex, "static VkCompareOp compare_op("),
                   next(line for line in tex.splitlines() if line.endswith("} sf;")) + "\n",
                   *(function(tex, s) for s in ("static void sampler_features(", "static VkSampler make_sampler(",
                                                "static VkSampler sampler_for(", "VkSampler vk_sampler_by_id_locked(",
                                                "VkSampler vk_sampler_point_by_id_locked(", "int vk_sampler_takes_bias(",
                                                "VkSampler vk_sampler_biased_by_id_locked("))]
        memo = draw[draw.index("#define TD_N 8192"):draw.index("static void tex_info_full(", draw.index("#define TD_N 8192"))]
        code = "".join([HEAD.replace("@SLOT@", slot.split("//")[0]).replace("@TEXTURE@", "".join(texture)),
                        function(draw, "static VkImageViewType res_view_type("), memo,
                        function(draw, "static void tex_info_full(VkExec *ex, const GfxShaderRes *r, uint64_t h, int storage, int separate,\n"
                                       "                          VkDescriptorImageInfo *out, VkImage *image) {"),
                        function(draw, "static int bind_sig("), TAIL])
        with tempfile.TemporaryDirectory(prefix="aod-lod-") as tmp:
            c, exe = Path(tmp) / "fixture.c", Path(tmp) / ("lod" + aod_toolchain.EXE)
            c.write_text(code, encoding="utf-8")
            p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Wno-unused-function",
                                "-Wno-missing-field-initializers", "-Wno-nullability-completeness", "-march=x86-64-v3",
                                "-I", str(ROOT / "runtime"), "-I", str(DEPS), "-I", str(DEPS / "vma"), str(c), "-o", str(exe),
                                *aod_toolchain.LIBM], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr[:4000])
            p = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("check passed", p.stdout)


if __name__ == "__main__":
    unittest.main()
