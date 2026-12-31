"""A story film on a picture wider than 16:9 (GitHub #194): the game copies the film's 1920x1080 picture over its whole
scene with one draw. vk_exec_draw.c film_draw knows that copy from every other draw and film_fit.h gives it the middle in
its own shape. The runtime's own functions against stubs: no GPU, only the Vulkan headers."""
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
CODE = r'''
#include <stdio.h>
#include <stdlib.h>
#include "film_fit.h"
#include "tex.h"
#include "vk_exec.h"
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "check line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
void rt_log(const char *fmt, ...) { (void)fmt; }
static int film_w, film_h;
int movie_picture_size(int *w, int *h) { return *w = film_w, *h = film_h, film_w != 0; }
static int nvn_stage_of(uint32_t s) { return s == VK_SHADER_STAGE_VERTEX_BIT ? NVN_STAGE_VS : NVN_STAGE_FS; }
static VkTexImage film = {.width = 1920, .height = 1080}, other = {.width = 960, .height = 540};
static int locked;
void vk_texture_lock(void) { locked++; }
void vk_texture_unlock(void) { locked--; }
const VkTexImage *vk_texture_by_id_locked(const dpool_ref *p, int id, view_t *v, int *hv) { (void)p, (void)v, (void)hv; if (locked != 1) abort(); return id == 7 ? &film : id == 8 ? &other : NULL; }
static int g_film_x, g_film_w;
@CODE@
static VkExec ex;
static VkPipeBinding binds[3];
static GfxShaderRes res[3] = {{.slot = 0}, {.slot = 1}, {.slot = 3}};
static VkPipeInfo info = {.n_bindings = 2, .bindings = binds};
static void copy_draw(uint32_t w, uint32_t h) {   // the game's draw, as a frame dump of the gallery shows it at 5120x1440
    memset(&ex, 0, sizeof ex);
    ex.pass_w = w, ex.pass_h = h, ex.has_vp = 1, ex.vp[0][2] = (float)w, ex.vp[0][3] = (float)h;
    ex.color[0].image = (VkImage)(uintptr_t)5, ex.color[0].width = w, ex.color[0].height = h;
    ex.tex[NVN_STAGE_FS][0] = 7, ex.tex[NVN_STAGE_FS][1] = 7;
    info.n_bindings = 2;
    binds[0] = (VkPipeBinding){.kind = GFX_RES_UBO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .count = 1, .res = &res[2]};
    binds[1] = (VkPipeBinding){.kind = GFX_RES_TEX, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .count = 1, .res = &res[0]};
}
int main(void) {
    static const int fits[][4] = {   // the area, where the picture starts and how wide it is
        {5120, 1440, 1280, 2560}, {7680, 2160, 1920, 3840}, {3440, 1440, 440, 2560}, {2560, 1080, 320, 1920}, {3840, 1600, 498, 2844}, {3413, 960, 853, 1707}};
    copy_draw(5120, 1440);
    CHECK(!film_draw(&ex, &info, 4));   // no film was played yet
    film_w = 1920, film_h = 1080;
    for (unsigned i = 0; i < sizeof fits / sizeof *fits; i++) {
        copy_draw((uint32_t)fits[i][0], (uint32_t)fits[i][1]);
        CHECK(film_draw(&ex, &info, 4));
        if (g_film_x != fits[i][2] || g_film_w != fits[i][3]) { fprintf(stderr, "%dx%d: %d %d\n", fits[i][0], fits[i][1], g_film_x, g_film_w); return 1; }
        CHECK(fits[i][0] - g_film_w == 2 * g_film_x);
    }
    static const int same[][2] = {{1920, 1080}, {2560, 1440}, {3840, 2160}, {1280, 800}, {1366, 768}};   // 16:9 and taller: as ever
    for (unsigned i = 0; i < 5; i++) { copy_draw((uint32_t)same[i][0], (uint32_t)same[i][1]); CHECK(!film_draw(&ex, &info, 4)); }
    copy_draw(5120, 1440); CHECK(film_draw(&ex, &info, 3) && film_draw(&ex, &info, 6));   // one triangle or two: the game's is of triangles
    CHECK(!film_draw(&ex, &info, 36));                                                 // a mesh
    copy_draw(5120, 1440), ex.depth.image = (VkImage)(uintptr_t)6; CHECK(!film_draw(&ex, &info, 4));   // the 2D layer's pass
    copy_draw(5120, 1440), ex.color[0].height = 2160; CHECK(!film_draw(&ex, &info, 4));                // the window's texture
    copy_draw(5120, 1440), ex.vp[0][0] = 1280, ex.vp[0][2] = 2560; CHECK(!film_draw(&ex, &info, 4));   // placed by the game
    copy_draw(5120, 1440), ex.tex[NVN_STAGE_FS][0] = 8; CHECK(!film_draw(&ex, &info, 4));               // another picture
    copy_draw(5120, 1440), ex.tex[NVN_STAGE_FS][0] = 0; CHECK(!film_draw(&ex, &info, 4));
    copy_draw(5120, 1440), info.n_bindings = 3;                                        // an effect that mixes two pictures
    binds[2] = (VkPipeBinding){.kind = GFX_RES_TEX, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .count = 1, .res = &res[1]};
    CHECK(!film_draw(&ex, &info, 4));
    puts("film fit check passed");
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and (DEPS / "vulkan/vulkan.h").is_file(), "clang and the Vulkan headers required")
class FilmFitTests(unittest.TestCase):
    def test_a_film_keeps_its_shape_on_a_wide_picture_and_nothing_else_moves(self):
        draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="aod-film-") as tmp:
            c, exe = Path(tmp) / "fixture.c", Path(tmp) / ("film" + aod_toolchain.EXE)
            c.write_text(CODE.replace("@CODE@", function(draw, "static int film_draw(")), encoding="utf-8")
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
