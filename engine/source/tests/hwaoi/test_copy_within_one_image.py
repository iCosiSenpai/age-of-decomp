"""copy_t2t when two textures resolve to one image (runtime/vk_exec_xfer.c), with the production function copied into a
fixture of stubs: no GPU or game inputs.

Two textures over the same guest storage share one VkTexImage, so a texture copy can name one image on both sides. In
the training field the validation layer reported HWAoI's copy of a whole 1920x1080 texture onto itself:
VUID-vkCmdCopyImage-pRegions-00124 (a blit: VUID-vkCmdBlitImage-pRegions-00217) forbids a source and a destination that
share memory. Every copy, blit or resolve copy_t2t records must read and write disjoint memory; a copy of every texel
onto itself records nothing and still marks the destination as written by the GPU; a copy or blit between overlapping
regions reads a staged copy of its source. Against vk_exec_xfer.c before the fix the overlap checks fail."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = Path(os.environ.get("AOD_CC", str(aod_toolchain.GPU_CC)))
DEPS = Path(os.environ.get("AOD_DEPS", str(aod_toolchain.GPU_DEPS / "include")))
XFER = Path(os.environ.get("HWAOI_TEST_XFER", str(ROOT / "runtime/vk_exec_xfer.c")))
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

PREAMBLE = r'''
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include "tex.h"
#include "vk_exec.h"
#define CHECK(x) do { if(!(x)) { fprintf(stderr,"check line %d: %s\n",__LINE__,#x); exit(1); } } while(0)
enum { W_FORMAT, W_REGION, W_BUFFER, W_OVERLAP, W_COPY, W_CLEAR, W_QUERY, W_DEPTH_COPY, W_COUNT };
static tex_t src_tex, dst_tex;
static VkTexImage image;          // the one image both textures resolve to
static NVNcopyRegion want_s, want_d;
static int ncmd, written, deferred, staged_images;
static struct { int kind; VkImage s, d; VkImageSubresourceLayers sl, dl; VkOffset3D so[2], dof[2]; } cmd[8];
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
static void warn_once(int key, const char *fmt, ...) { (void)key; (void)fmt; }
static int combined_depth_stencil(const tex_t *t) { (void)t; return 0; }
static void depth_copy_diag(VkExec *ex, const char *op, const char *side, const tex_t *t, const view_t *v, int has_v,
                            const NVNcopyRegion *r, int flags, uint64_t buffer) {
    (void)ex; (void)op; (void)side; (void)t; (void)v; (void)has_v; (void)r; (void)flags; (void)buffer;
}
static int copy_depth_stencil(VkExec *ex, const p_copy_t2t *p) { (void)ex; (void)p; return 0; }
static int copy_decoded_astc(VkExec *ex, const p_copy_t2t *p) { (void)ex; (void)p; return 0; }
VkResult vk_mem_refused(VkResult r) { return r; }
void vk_exec_pass_end(VkExec *ex) { (void)ex; }
void vk_exec_barrier(VkExec *ex) { (void)ex; }
void vk_texture_gpu_written(const tex_t *t) { CHECK(t == &dst_tex); written++; }
void vk_defer_image(VkImage img, VmaAllocation alloc) { CHECK(img && img != image.image && alloc); deferred++; }
VkResult vmaCreateImage(VmaAllocator a, const VkImageCreateInfo *ci, const VmaAllocationCreateInfo *ai, VkImage *img,
                        VmaAllocation *alloc, VmaAllocationInfo *info) {
    (void)a; (void)ai; (void)info;
    CHECK(ci->format == image.format && ci->samples == image.samples);
    CHECK(ci->usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT && ci->usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT);
    *img = (VkImage)(uintptr_t)(900 + ++staged_images), *alloc = (VmaAllocation)(uintptr_t)77;
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkCmdPipelineBarrier2(VkCommandBuffer cb, const VkDependencyInfo *di) { (void)cb; (void)di; }
VKAPI_ATTR void VKAPI_CALL vkCmdCopyImage(VkCommandBuffer cb, VkImage s, VkImageLayout sl, VkImage d, VkImageLayout dl,
                                          uint32_t n, const VkImageCopy *r) {
    (void)cb; (void)sl; (void)dl; CHECK(n == 1 && ncmd < 8);
    cmd[ncmd].kind = 0, cmd[ncmd].s = s, cmd[ncmd].d = d, cmd[ncmd].sl = r->srcSubresource, cmd[ncmd].dl = r->dstSubresource;
    cmd[ncmd].so[0] = r->srcOffset, cmd[ncmd].dof[0] = r->dstOffset;
    cmd[ncmd].so[1] = (VkOffset3D){r->srcOffset.x + (int32_t)r->extent.width, r->srcOffset.y + (int32_t)r->extent.height,
                                   r->srcOffset.z + (int32_t)r->extent.depth};
    cmd[ncmd].dof[1] = (VkOffset3D){r->dstOffset.x + (int32_t)r->extent.width, r->dstOffset.y + (int32_t)r->extent.height,
                                    r->dstOffset.z + (int32_t)r->extent.depth};
    ncmd++;
}
VKAPI_ATTR void VKAPI_CALL vkCmdBlitImage(VkCommandBuffer cb, VkImage s, VkImageLayout sl, VkImage d, VkImageLayout dl,
                                          uint32_t n, const VkImageBlit *r, VkFilter f) {
    (void)cb; (void)sl; (void)dl; (void)f; CHECK(n == 1 && ncmd < 8);
    cmd[ncmd].kind = 1, cmd[ncmd].s = s, cmd[ncmd].d = d, cmd[ncmd].sl = r->srcSubresource, cmd[ncmd].dl = r->dstSubresource;
    cmd[ncmd].so[0] = r->srcOffsets[0], cmd[ncmd].so[1] = r->srcOffsets[1];
    cmd[ncmd].dof[0] = r->dstOffsets[0], cmd[ncmd].dof[1] = r->dstOffsets[1];
    ncmd++;
}
VKAPI_ATTR void VKAPI_CALL vkCmdResolveImage(VkCommandBuffer cb, VkImage s, VkImageLayout sl, VkImage d,
                                             VkImageLayout dl, uint32_t n, const VkImageResolve *r) {
    (void)cb; (void)s; (void)sl; (void)d; (void)dl; (void)n; (void)r; CHECK(!"a resolve within one image");
}
'''

RESOLVE = r'''
static int sub_resolve(const tex_t *t, const view_t *v, int has_v, const NVNcopyRegion *r, int defaults_to_level,
                       int allow_decoded, Sub *s, const char *operation) {
    (void)v; (void)has_v; (void)defaults_to_level; (void)allow_decoded; (void)operation;
    CHECK(t == &src_tex || t == &dst_tex);
    memset(s, 0, sizeof *s);
    const NVNcopyRegion *w = t == &src_tex ? &want_s : &want_d;
    CHECK(r->xoffset == w->xoffset && r->width == w->width);
    s->img = &image, s->aspect = VK_IMAGE_ASPECT_COLOR_BIT, s->f.vk = image.format;
    s->bpb = 4, s->bw = s->bh = 1;
    s->x = r->xoffset, s->y = r->yoffset, s->z = r->zoffset, s->w = (uint32_t)r->width, s->h = (uint32_t)r->height;
    s->nz = (uint32_t)r->depth;
    return 1;
}
'''

MAIN = r'''
static int overlap(int a0, int a1, int b0, int b1) { return a0 < b1 && b0 < a1; }
int main(int argc, char **argv) {
    CHECK(argc == 2);
    const char *mode = argv[1];
    image = (VkTexImage){.image = (VkImage)(uintptr_t)111, .format = VK_FORMAT_R8G8B8A8_UNORM, .type = VK_IMAGE_TYPE_2D,
                         .aspect = VK_IMAGE_ASPECT_COLOR_BIT, .width = 1920, .height = 1080, .depth = 1, .levels = 1,
                         .layers = 1, .samples = 1,
                         .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT};
    want_s = (NVNcopyRegion){0, 0, 0, 1920, 1080, 1}, want_d = want_s;
    if (!strcmp(mode, "shifted")) want_d = (NVNcopyRegion){100, 50, 0, 1920 - 100, 1080 - 50, 1},
                                  want_s = (NVNcopyRegion){0, 0, 0, 1920 - 100, 1080 - 50, 1};
    else if (!strcmp(mode, "scaled")) want_d = (NVNcopyRegion){0, 0, 0, 960, 540, 1};
    else if (!strcmp(mode, "disjoint")) want_s = (NVNcopyRegion){0, 0, 0, 900, 1080, 1},
                                        want_d = (NVNcopyRegion){1000, 0, 0, 900, 1080, 1};
    else CHECK(!strcmp(mode, "onto-itself"));
    VkExec ex = {.cb = (VkCommandBuffer)(uintptr_t)17};
    p_copy_t2t p = {.src = &src_tex, .dst = &dst_tex, .sr = want_s, .dr = want_d};
    copy_t2t(&ex, &p);
    CHECK(written == 1);
    for (int i = 0; i < ncmd; i++) {   // what Vulkan asks: no command reads and writes the same texels
        if (cmd[i].s != cmd[i].d) continue;
        CHECK(!(overlap(cmd[i].so[0].x, cmd[i].so[1].x, cmd[i].dof[0].x, cmd[i].dof[1].x) &&
                overlap(cmd[i].so[0].y, cmd[i].so[1].y, cmd[i].dof[0].y, cmd[i].dof[1].y)));
    }
    if (!strcmp(mode, "onto-itself")) CHECK(ncmd == 0 && !staged_images);
    if (!strcmp(mode, "shifted") || !strcmp(mode, "scaled")) {
        CHECK(ncmd == 2 && staged_images == 1 && deferred == 1);
        CHECK(cmd[0].kind == 0 && cmd[0].s == image.image && cmd[0].d != image.image);
        CHECK(cmd[1].s == cmd[0].d && cmd[1].d == image.image && cmd[1].kind == !strcmp(mode, "scaled"));
    }
    if (!strcmp(mode, "disjoint")) CHECK(ncmd == 1 && cmd[0].s == image.image && cmd[0].d == image.image && !staged_images);
    puts("copy within one image passed");
    return 0;
}
'''


def source(xfer_text):
    start = xfer_text.index("typedef struct {\n    const VkTexImage *img;")
    sub = xfer_text[start:xfer_text.index("// Resolves tex,", start)]
    funcs = ["static VkImageSubresourceLayers sub_layers(", "static VkOffset3D sub_offset(",
             "static VkExtent3D sub_extent(", "static int regions_share_memory(", "static int stage_source(",
             "static void copy_t2t("]
    body = "\n".join(function(xfer_text, name) for name in funcs if name in xfer_text)
    return PREAMBLE + sub + RESOLVE + body + MAIN


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(),
                     "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class CopyWithinOneImageTests(unittest.TestCase):
    def test_no_copy_reads_and_writes_the_same_texels(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-copy-one-image-") as tmp:
            path = Path(tmp) / "fixture.c"
            path.write_text(source(XFER.read_text(encoding="utf-8")), encoding="utf-8")
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                result = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                         "-march=x86-64-v3", "-I", str(ROOT / "runtime"), "-I", str(DEPS),
                                         "-I", str(DEPS / "vma"), str(path), "-o", str(exe)],
                                        capture_output=True, encoding="utf-8", errors="replace", timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for mode in ("onto-itself", "shifted", "scaled", "disjoint"):
                    with self.subTest(opt=opt, mode=mode):
                        run = subprocess.run([str(exe), mode], capture_output=True, encoding="utf-8",
                                             errors="replace", timeout=10)
                        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                        self.assertIn("copy within one image passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
