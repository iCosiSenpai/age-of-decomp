"""Which passes count as the picture drawn every frame (runtime/vk_oneshot.h; RecompLauncher report 171357).

A draw into a per-frame target is left out until its shaders are made; into another target it waits, and a view of the
scene shares 250 ms of waiting a frame. In a player's log at 1920x1080 neither held: the game's 2048x2048 shadow map,
drawn with depth alone, had been taken for the scene because it is larger, and a new effect's 480x270 pass, a quarter of
the picture, was below a fixed 640x360. One picture stood for 22.5 seconds. This replays what that log shows.

A target of the scene's own size counted as drawn every frame before anything was drawn into it, so what a view made once
was missing for good when a shader of it was not ready (tenth audit, finding 7 of shaders-draws): the first picture that
draws into such a target waits now, with the views' 250 ms.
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
INCLUDE = aod_toolchain.GPU_DEPS / "include"

FIXTURE = r'''
#include <stdio.h>
#include "vk_oneshot.h"
static int fails;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); fails++; } } while (0)
int main(void) {
    VkSceneSize s = {0};
    // The window's 3840x2160 texture, drawn with no depth of its size; another resolution; then the scene at 1920x1080,
    // with shadow maps and volumes beside it.
    CHECK(!vk_scene_size_note(&s, 3840, 2160, 0, 0, 99) && !s.w);
    CHECK(vk_scene_size_note(&s, 3840, 2160, 0, 1, 100) && s.w == 3840);
    for (uint64_t f = 101; f < 1000; f++) vk_scene_size_note(&s, 1920, 1080, 0, 1, f);
    CHECK(s.w == 1920 && s.h == 1080);
    for (uint64_t f = 1000; f < 1200; f++) {
        CHECK(!vk_scene_size_note(&s, 2048, 2048, 0, 0, f));   // depth alone
        CHECK(!vk_scene_size_note(&s, 2560, 1440, 0, 0, f));   // a panel without depth
        CHECK(!vk_scene_size_note(&s, 1920, 1080, 0, 0, f));   // the scene's own depth says nothing new
        CHECK(!vk_scene_size_note(&s, 960, 540, 0, 1, f));
        CHECK(!vk_scene_size_note(&s, 4096, 4096, 1, 1, f));   // a texture's smaller level
        CHECK(!vk_scene_size_note(&s, 1920, 1080, 0, 1, f));
    }
    CHECK(s.w == 1920 && s.h == 1080 && s.at == 1199);
    // Ten seconds at smaller sizes: the largest of a whole frame, then the scene again at once.
    int told = 0;
    for (uint64_t f = 1200; f < 1900; f++) {
        told += vk_scene_size_note(&s, 1432, 360, 0, 1, f), told += vk_scene_size_note(&s, 1800, 1024, 0, 1, f);
        CHECK(s.w == (f <= 1800 ? 1920 : 1800) || f == 1801);
    }
    CHECK(told == 1 && s.w == 1800 && s.h == 1024);
    CHECK(vk_scene_size_note(&s, 1920, 1080, 0, 1, 1900) && s.w == 1920);
    // Effects at a quarter of the scene are views at every resolution; icons, strips and cubes of a probe are not.
    CHECK(vk_scene_view(&s, 480, 270) && vk_scene_view(&s, 960, 540) && vk_scene_view(&s, 640, 360));
    CHECK(!vk_scene_view(&s, 256, 256) && !vk_scene_view(&s, 1920, 8) && !vk_scene_view(&s, 240, 135));
    CHECK(!vk_scene_view(&s, 512, 512) && !vk_scene_view(&s, 600, 300));   // large enough, but a texture's shape
    s = (VkSceneSize){0};
    CHECK(!vk_scene_view(&s, 480, 270) && vk_scene_view(&s, 1600, 900));   // before any scene: the fixed size alone
    vk_scene_size_note(&s, 3840, 2160, 0, 1, 1);
    CHECK(!vk_scene_view(&s, 480, 270) && vk_scene_view(&s, 960, 540));
    s = (VkSceneSize){0};
    vk_scene_size_note(&s, 5120, 1440, 0, 1, 700);
    CHECK(s.w == 5120 && vk_scene_view(&s, 1280, 360));
    s = (VkSceneSize){.w = 1706, .h = 960};                       // a resolution that does not divide evenly
    CHECK(vk_scene_view(&s, 427, 240));
    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''


ONCE_HEAD = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "gfx.h"
#include "host.h"
#include "vk_exec.h"
#include "vk_oneshot.h"
#include "platform/platform.h"
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
enum { ONESHOT_WAIT_MS = 30000 };
typeof(gfx_counters) gfx_counters;
VkExecFrame vk_exec_frame;
const char *cfg_value(const char *name) { (void)name; return "1"; }
void rt_log(const char *fmt, ...) { (void)fmt; }
static uint64_t now;                                       // ns
uint64_t kern_now_ns(void) { return now; }
#define perf_count(kind) ((void)(kind))
static void resolve_rt(VkExec *ex) { (void)ex; }
'''

ONCE_MAIN = r'''
static int notes;
static void oneshot_skip_note(VkExec *ex) { (void)ex; notes++; }
static int pipe_skip_mode(void) { return 0; }              // strict: how players run
static uint64_t cost;                                      // ns a shader takes from now on
static const GfxShader *shader_for(VkExec *ex, int stage, int *present, int *pending, int await) {
    (void)ex, (void)stage, (void)present, (void)pending;
    CHECK(await);
    now += cost;
    return (const GfxShader *)&cost;
}
// A draw whose vertex shader is not made yet: 1 when it is drawn, 0 when it is left out of this picture.
static int draw(VkExec *ex) {
    int has_vs = 1, has_fs = 1, has_gs = 0, vs_wait = 1, fs_wait = 0, gs_wait = 0;
    const GfxShader *vs = NULL, *fs = NULL, *gs = NULL;
@WAIT@
    (void)skip, (void)fs, (void)gs;
    return vs != NULL;
}
static VkTexImage image[8];
static VkExecTarget target(int i, uint32_t w, uint32_t h) {
    if (!image[i].image) image[i].image = (VkImage)(uintptr_t)(0x1000 + 0x100 * i);
    return (VkExecTarget){.image = image[i].image, .img = &image[i], .layers = 1, .width = w, .height = h};
}
static VkExec *view(int colour, int depth, uint32_t w, uint32_t h) {
    static VkExec ex;
    memset(&ex, 0, sizeof ex);
    if (colour >= 0) ex.color[0] = target(colour, w, h);
    if (depth >= 0) ex.depth = target(depth, w, h);
    ex.pass_w = w, ex.pass_h = h;
    return &ex;
}
static void pass_end(VkExec *ex) {                         // vk_exec_pass_end
    uint64_t stamp = gfx_counters.frames + 1;
    if (ex->color[0].image) tfr_note(&ex->color[0], stamp, ex->depth.image && ex->depth.width == ex->color[0].width && ex->depth.height == ex->color[0].height);
    if (ex->depth.image) tfr_note(&ex->depth, stamp, 0);
}
static double waited(VkExec *ex, int draws, int *drawn) {  // ms the draws of one pass stop the picture for
    uint64_t t0 = now;
    *drawn = 0;
    for (int i = 0; i < draws; i++) *drawn += draw(ex);
    pass_end(ex);
    return (double)(now - t0) / 1e6;
}
int main(void) {
    int drawn;
    cost = 40000000;
    gfx_counters.frames = 100;
    for (int f = 0; f < 3; f++, gfx_counters.frames++) pass_end(view(0, 1, 1920, 1080));   // the scene
    // The scene's own targets: left out until the shader is there, without a wait.
    CHECK(waited(view(0, 1, 1920, 1080), 5, &drawn) == 0 && drawn == 0);
    // A view made once, in two passes: what it draws is there, in the second pass too.
    CHECK(waited(view(2, 3, 1920, 1080), 2, &drawn) == 80 && drawn == 2);
    CHECK(waited(view(2, 3, 1920, 1080), 1, &drawn) == 40 && drawn == 1);
    // More than a picture may wait for: 250 ms in all and the last shader's rest, whatever the views are.
    CHECK(waited(view(4, 5, 1920, 1080), 50, &drawn) <= 250 - 120 + 40 && drawn == 4 && notes == 46);
    gfx_counters.frames++;
    CHECK(waited(view(6, -1, 1920, 1080), 50, &drawn) <= 250 + 40 && drawn >= 6);          // without depth: never 30 s a draw
    CHECK(waited(view(-1, 7, 1920, 1080), 50, &drawn) == 0);                               // the same picture: nothing left
    // The next picture draws into the same targets: they are of every picture now.
    gfx_counters.frames++;
    CHECK(waited(view(2, 3, 1920, 1080), 5, &drawn) == 0 && drawn == 0);
    CHECK(waited(view(6, -1, 1920, 1080), 5, &drawn) == 0 && drawn == 0);
    // Two of them in one slot of the target history, drawn every picture: neither is taken for a new one.
    VkExecTarget a = target(2, 1920, 1080), b;
    for (uintptr_t h = 0x90000; ; h += 0x100) {
        image[7] = (VkTexImage){.image = (VkImage)h};
        b = target(7, 1920, 1080);
        if (tfr_slot(&a) == tfr_slot(&b)) break;
    }
    for (int f = 0; f < 3; f++, gfx_counters.frames++) {
        pass_end(view(2, -1, 1920, 1080)), pass_end(view(7, -1, 1920, 1080));
        if (f) CHECK(waited(view(2, -1, 1920, 1080), 5, &drawn) == 0 && waited(view(7, -1, 1920, 1080), 5, &drawn) == 0);
    }
    // A lookup table drawn once still waits for all it needs.
    image[5] = (VkTexImage){.image = (VkImage)(uintptr_t)0x77700};
    CHECK(waited(view(5, -1, 32, 32), 50, &drawn) == 2000 && drawn == 50);
    puts("ok");
    return 0;
}
'''


def between(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


def once_source():
    x = (ROOT / "runtime/vk_exec.c").read_text(encoding="utf-8")
    d = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    first = "static int os_fresh;" if "static int os_fresh;" in d else "static int oneshot_scene("
    return (ONCE_HEAD + between(x, "typedef struct { VkImage image; uint32_t level, layer; uint64_t last, prev; } TargetFrames;",
                                "// One line naming each target of the current pass") +
            between(d, first, "// The first draw a spent budget skips in a frame") +
            ONCE_MAIN.replace("@WAIT@", between(d, "    int oneshot = -1, skip = pipe_skip_mode();", "    if (light_quad_fault_skip(ex, vs, fs)) return 0;")))


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class OneShotPasses(unittest.TestCase):
    @unittest.skipUnless((INCLUDE / "vulkan/vulkan.h").is_file(), "Vulkan headers required (aod_toolchain.GPU_DEPS)")
    def test_a_view_drawn_once_is_not_left_without_its_draws(self):
        with tempfile.TemporaryDirectory(prefix="aod-once-") as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(once_source(), encoding="utf-8")
            exe = tmp / ("fixture" + aod_toolchain.EXE)
            built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                    "-Wno-missing-field-initializers", "-Wno-unused-but-set-variable",
                                    "-Wno-unused-variable", "-I", str(ROOT / "runtime"), "-I", str(INCLUDE), "-I",
                                    str(INCLUDE / "vma"), str(tmp / "fixture.c"), "-o", str(exe), *aod_toolchain.LIBM],
                                   capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_the_scene_is_a_colour_target_and_its_quarter_a_view(self):
        with tempfile.TemporaryDirectory(prefix="aod-oneshot-") as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(FIXTURE, encoding="utf-8")
            exe = tmp / ("fixture" + aod_toolchain.EXE)
            built = subprocess.run([str(CC), "-std=gnu11", "-Wall", "-Werror", "-I", str(ROOT / "runtime"),
                                    str(tmp / "fixture.c"), "-o", str(exe)], capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_the_replay_says_which_targets_are_views(self):
        text = (ROOT / "runtime/vk_exec.c").read_text(encoding="utf-8")
        self.assertIn("tfr_note(&ex->color[i], stamp, ex->depth.image && ex->depth.width == ex->color[i].width &&", text)
        self.assertIn("tfr_note(&ex->depth, stamp, 0);", text)


if __name__ == "__main__":
    unittest.main()
