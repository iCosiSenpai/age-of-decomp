"""Where the temporal path (DLSS, DLAA, FSR 3/4, frame generation) finds the scene's end (GitHub #82).

0.4.0 and 0.4.1 never ran DLSS, FSR 3/4 or frame generation: vk_temporal.c knew the bloom chain's first draw by the
hash of our SPIR-V of its fragment shader, and 0.4.0's translator changes gave every shader other SPIR-V. The draw is
now known by the game's own name of its fragment stage (nvn2_origin), which no translator change moves. This compiles
runtime/hwaoi_temporal_scene.h's test with the draws around the bloom, and checks that vk_temporal.c asks it with the
bound fragment stage's NVN 2 name and names no shader of the game by a SPIR-V hash. No game and no game data.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


FIXTURE = r'''
#include <stdio.h>
#include "hwaoi_temporal_scene.h"
#define LIGHT_W 2560u
int main(void) {
    // the copy after the lighting and the bloom's last step up have the bloom's shape (0.3.x frame dumps)
    const uint64_t bloom = HWAOI_BLOOM_FS_ORIGIN, copy = 0x5f811bd277d18501ull, last_up = 0x65e9b3d59a26cdf5ull;
    int failed = 0;
#define CASE(want, ...) do { int got = hwaoi_temporal_scene_end(__VA_ARGS__); \
        if (got != (want)) { printf("line %d: %d, want %d\n", __LINE__, got, (want)); failed = 1; } } while (0)
    CASE(1, bloom, 0, 1, 1, LIGHT_W / 2, LIGHT_W);          // the bloom's first draw
    CASE(1, bloom, 0, 1, 1, 853, 1706);                     // an odd scene width (1706x960: 853)
    CASE(1, bloom, 0, 1, 1, 1280, 2559);                    // rounded either way
    CASE(0, copy, 0, 1, 1, LIGHT_W / 2, LIGHT_W);           // the copy after the lighting: same shape, another stage
    CASE(0, last_up, 0, 1, 1, LIGHT_W / 2, LIGHT_W);        // the bloom's last step up, into the first one's image
    CASE(0, 0xea720eaba64c5709ull, 0, 1, 1, LIGHT_W / 2, LIGHT_W);   // 0.3.x's SPIR-V hash of the bloom: not a name
    CASE(0, 0, 0, 1, 1, LIGHT_W / 2, LIGHT_W);              // a stage that is not NVN 2
    CASE(0, bloom, 1, 1, 1, LIGHT_W / 2, LIGHT_W);          // with a depth target
    CASE(0, bloom, 0, 2, 1, LIGHT_W / 2, LIGHT_W);          // two targets (the DoF-like effect has two)
    CASE(0, bloom, 0, 1, 0, LIGHT_W / 2, LIGHT_W);          // not the lighting's format
    CASE(0, bloom, 0, 1, 1, LIGHT_W, LIGHT_W);              // full width
    CASE(0, bloom, 0, 1, 1, LIGHT_W / 4, LIGHT_W);          // the bloom's next step down
    return failed;
}
'''


class TemporalSceneEnd(unittest.TestCase):
    def test_bloom_is_known_by_its_nvn2_name(self):
        cc = compiler()
        if not cc:
            self.skipTest("no clang (set AOD_TEST_CC)")
        with tempfile.TemporaryDirectory(prefix="aod-scene-end-") as tmp:
            src, exe = Path(tmp) / "scene_end.c", Path(tmp) / ("scene_end" + (".exe" if os.name == "nt" else ""))
            src.write_text(FIXTURE, encoding="utf-8")
            subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "runtime"), str(src), "-o",
                            str(exe)], check=True)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_origin_is_set(self):
        header = (ROOT / "runtime/hwaoi_temporal_scene.h").read_text(encoding="utf-8")
        value = re.search(r"#define HWAOI_BLOOM_FS_ORIGIN UINT64_C\((0x[0-9a-f]{16})\)", header)
        self.assertIsNotNone(value)
        self.assertNotEqual(int(value.group(1), 16), 0)

    def test_vk_temporal_asks_with_the_bound_fragment_stage(self):
        temporal = (ROOT / "runtime/vk_temporal.c").read_text(encoding="utf-8")
        self.assertIn("hwaoi_temporal_scene_end(vk_exec_fragment_origin(ex)", temporal)
        # a hash of our SPIR-V is for log lines only: no test of one against a constant
        self.assertNotIn("BLOOM_FS_PREFIX", temporal)
        self.assertIsNone(re.search(r"\bfh\s*(>>|==|!=)", temporal))
        self.assertIsNone(re.search(r"\bhash\s*(>>|==|!=)", temporal))
        draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
        self.assertIn("uint64_t vk_exec_fragment_origin(const VkExec *ex) {", draw)


if __name__ == "__main__":
    unittest.main()
