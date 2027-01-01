"""TOTK_ONE_PER_CORE off, its default, leaves every thread's processors alone (runtime/perf.c cpu_placement).

Up to 0.4.9 the first present gave all threads of the process the mask it had read, also with the setting off: 64 bits, so
on a Linux PC with more logical processors the game kept to the first 64, and a mask a driver had set for one of its own
threads was gone. The production function runs here against a made-up PC.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402
from test_core_relocation import function  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
HEAD = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
static int knob, block_b, calls;
static uint64_t given, all_, one_;
static int rt_knob(const char *name, const char *def) { (void)name; (void)def; return knob; }
#define RT_KNOB_ON(mode) ((mode) == 2 ? block_b : (mode))
static void rt_log(const char *format, ...) { (void)format; }
static int plat_cpu_cores(uint64_t *all, uint64_t *first) { *all = all_, *first = one_; return 4; }
static int plat_process_affinity(uint64_t mask) { calls++; given = mask; return 1; }
'''
MAIN = r'''
#define CHECK(x) do { if (!(x)) { printf("line %d: %s\n", __LINE__, #x); return 1; } } while (0)
int main(int argc, char **argv) {
    CHECK(argc == 2);
    knob = atoi(argv[1]), all_ = 0xff, one_ = 0x55;
    for (int i = 0; i < 10; i++) cpu_placement();
    if (knob == 0) CHECK(calls == 0);
    if (knob == 1) CHECK(calls == 1 && given == 0x55);
    if (knob == 2) {   /* A and B blocks */
        CHECK(calls == 1 && given == 0xff);
        block_b = 1, cpu_placement();
        CHECK(calls == 2 && given == 0x55);
        block_b = 0, cpu_placement(), cpu_placement();
        CHECK(calls == 3 && given == 0xff);
    }
    puts("passed");
    return 0;
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class CorePlacementTests(unittest.TestCase):
    def test_off_touches_nothing_and_on_sets_it_once(self):
        perf = (ROOT / "runtime/perf.c").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="core-placement-") as temporary:
            path = Path(temporary) / "fixture.c"
            path.write_text(HEAD + function(perf, "static void cpu_placement(void)") + MAIN, encoding="utf-8")
            exe = path.with_name("fixture" + aod_toolchain.EXE)
            build = subprocess.run([str(CC), "-std=gnu11", "-O1", str(path), "-o", str(exe)], capture_output=True, text=True,
                                   timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            for knob in ("0", "1", "2"):
                with self.subTest(knob=knob):
                    run = subprocess.run([str(exe), knob], capture_output=True, text=True, timeout=15)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
