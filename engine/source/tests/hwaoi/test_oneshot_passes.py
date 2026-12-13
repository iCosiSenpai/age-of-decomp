"""Which passes count as the picture drawn every frame (runtime/vk_oneshot.h; RecompLauncher report 171357).

A draw into a per-frame target is left out until its shaders are made; into another target it waits, and a view of the
scene shares 250 ms of waiting a frame. In a player's log at 1920x1080 neither held: the game's 2048x2048 shadow map,
drawn with depth alone, had been taken for the scene because it is larger, and a new effect's 480x270 pass, a quarter of
the picture, was below a fixed 640x360. One picture stood for 22.5 seconds. This replays what that log shows.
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


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class OneShotPasses(unittest.TestCase):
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
