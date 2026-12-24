"""Which way the game's pools reach the GPU, on the PCs nobody here has (docs/AUDIT.md, the tenth audit's memory findings).

pool_memory_fixture.c runs the whole of vk_memory.c and vk_sync.c on a graphics card made of host memory: heaps with
budgets, a largest allocation and buffer, sparse binds, refusals, a write watch or none. Every case checks what the game
sees: a draw reads the bytes the CPU wrote, the CPU gets the bytes the GPU wrote. The cases:

- way: integrated GPUs of AMD (Windows shows a third of their memory as system memory, too little for an import) and
  Intel, a dedicated card, a Steam Deck, Linux kernels before 6.7 (nobody can tell the written pages: every other way
  copies the whole 4.6 GiB pool for each submission), a driver that refuses a buffer over 4 GiB, a card without sparse
  buffers. The large pool goes the way that card is meant to have, the log says which and why, and where every pool is
  imported the mirrors' bookkeeping stays off.
- binds, rebind: vkQueueBindSparse out of memory (A-149): once, for more than a few binds, for one page for good. The
  game goes on, that page alone has no memory, and gets it when there is some; a lost device still ends the game.
- pages: a page of a staged mirror there is no memory for: one unused page or a whole mirror goes, and shadow storage of
  4.6 GiB is made only when neither helps.
- hang: a thread that uploads gives a whole mirror back while a submission is on its way.
- settle: shadow storage made in the middle of a submission keeps what the GPU wrote before (A-159 a).
- copy-first, mark, small-things, failed-shadow: a copy right before a pool's first use, a refusal nobody needs to
  repeat a command for, a test switch without a number, books kept for shadow storage that was never made.
No GPU or game is needed.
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
DEPS = aod_toolchain.GPU_DEPS / "include"


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class PoolMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="aod-pool-memory-")
        folder = Path(cls.temp.name)
        cls.exe = folder / ("fixture" + aod_toolchain.EXE)
        runtime = ROOT / "runtime"
        built = subprocess.run(
            [str(CC), "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Wno-unused-function", "-Wno-unused-parameter",
             "-Wno-missing-field-initializers", "-Wno-sign-compare", "-DRT_TARGET_HWAOI=1", *aod_toolchain.platform_include(folder), "-I", str(runtime), "-I", str(DEPS),
             "-I", str(DEPS / "vma"), str(Path(__file__).with_name("pool_memory_fixture.c")), str(runtime / "vk_sync.c"),
             str(runtime / "platform" / aod_toolchain.PLATFORM_C), str(runtime / "platform/common.c"), "-ffunction-sections",
             "-fdata-sections", "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, *aod_toolchain.LIBM, "-o", str(cls.exe)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if built.returncode:
            cls.temp.cleanup()
            raise AssertionError((built.stdout + built.stderr)[-6000:])

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def case(self, *args, code=0):
        run = subprocess.run([str(self.exe), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=60)
        self.assertEqual(run.returncode, code, (run.stdout + run.stderr)[-6000:])
        return run.stdout + run.stderr

    def test_each_card_reads_the_games_memory(self):
        for k in range(int(self.case("count").split()[0])):
            with self.subTest(way=k):
                self.case("way", str(k))

    def test_a_refused_bind_does_not_end_the_game(self):
        for kind in ("once", "pieces", "page"):
            with self.subTest(kind):
                self.case("binds", kind)
        self.case("rebind")

    def test_a_lost_device_still_does(self):
        self.assertIn("vkQueueBindSparse", self.case("binds", "lost", code=70))

    def test_a_refused_page_costs_no_shadow_storage(self):
        for kind in ("evict", "flight", "whole", "none"):
            with self.subTest(kind):
                self.case("pages", kind)

    def test_an_upload_can_give_a_mirror_back(self):
        self.case("hang")

    def test_shadow_storage_in_the_middle_of_a_submission(self):
        self.case("settle")

    def test_a_copy_right_before_the_first_use(self):
        self.case("copy-first")

    def test_small_things(self):
        for name in ("mark", "small-things", "failed-shadow"):
            with self.subTest(name):
                self.case(name)


if __name__ == "__main__":
    unittest.main()
