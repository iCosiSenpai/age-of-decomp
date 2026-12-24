"""Which way the game's pools reach the GPU, on the PCs nobody here has (docs/AUDIT.md, the tenth audit's memory findings).

pool_memory_fixture.c runs the whole of vk_memory.c and vk_sync.c on a graphics card made of host memory: heaps with
budgets, a largest allocation and buffer, sparse binds, refusals, a write watch or none. Every case checks what the game
sees: a draw reads the bytes the CPU wrote, the CPU gets the bytes the GPU wrote. The cases:

- way: integrated GPUs of AMD (Windows shows a third of their memory as system memory, too little for an import) and
  Intel, a dedicated card, a Steam Deck, Linux kernels before 6.7 (nobody can tell the written pages: every other way
  copies the whole 4.6 GiB pool for each submission), a driver that refuses a buffer over 4 GiB, a card without sparse
  buffers. The large pool goes the way that card is meant to have, the log says which and why, and where every pool is
  imported the mirrors' bookkeeping stays off.
- binds, rebind: vkQueueBindSparse out of memory (A-149): once, for more than a few binds, for one page for a moment. The
  game goes on and every byte is right, those the CPU wrote in a range a shader only declared too. For one page for good it
  ends with its reason: the GPU would read zeros there and the write-back would put them into the game's memory. A lost
  device ends it as before.
- pages: a page of a staged mirror there is no memory for: one unused page or a whole mirror goes, and shadow storage of
  4.6 GiB is made only when neither helps.
- random: any order of copies, shader writes, reads and splits with pages, binds and commands refused, against a model of
  every byte. A pool has one way within a submission: before that, 5 of 40 runs on a dedicated card, 6 on one without
  imports and 6 on a Steam Deck read or wrote wrong bytes where a page was refused (5, 0 and 4 with e920caf).
- hang: a thread that uploads gives a whole mirror back while one, two or three submissions are on their way.
- retired: memory that waits for the submission before is there when the replay has waited for that and asks again, and
  nothing waits for ever because the upload lock was taken.
- settle: shadow storage made in the middle of a submission keeps what the GPU wrote before (A-159 a).
- copy-first, mark, small-things, failed-shadow: a copy right before a pool's first use, a refusal nobody needs to
  repeat a command for, a test switch without a number, books kept for shadow storage that was never made.
No GPU or game is needed.
"""
from concurrent.futures import ThreadPoolExecutor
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
        for kind in ("once", "pieces", "page", "declared", "declared-import"):
            with self.subTest(kind):
                self.case("binds", kind)
        self.case("rebind")

    def test_a_lost_device_and_a_page_never_bound_do(self):
        for kind, reason in (("lost", "(-4)"), ("never", "(-2)")):
            with self.subTest(kind):
                self.assertIn("FATAL: vk: vkQueueBindSparse of 1 pools failed " + reason, self.case("binds", kind, code=70))

    def test_a_refused_page_costs_no_shadow_storage(self):
        for kind in ("evict", "flight", "whole", "none"):
            with self.subTest(kind):
                self.case("pages", kind)

    def test_random_work_with_memory_refused(self):
        # ways[]: AMD 740M, Intel with 8 GB, a dedicated card, one with imports off, a Steam Deck
        runs = [(card, seed, 2) for card in (6, 7, 8) for seed in range(1, 41)]
        runs += [(card, seed, 15) for card in (0, 5, 6, 7, 8) for seed in range(1, 11)]

        def one(run):
            return run, subprocess.run([str(self.exe), "random", *map(str, run)], capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=120)
        with ThreadPoolExecutor(4) as pool:
            wrong = [(run, r.returncode, r.stderr[-300:]) for run, r in pool.map(one, runs) if r.returncode]
        self.assertEqual(wrong, [], f"{len(wrong)} of {len(runs)} runs")

    def test_an_upload_can_give_a_mirror_back(self):
        for on_their_way in ("1", "2", "3"):
            with self.subTest(on_their_way):
                self.case("hang", on_their_way)

    def test_retired_memory_is_there_after_the_wait(self):
        for run in range(5):   # a race
            with self.subTest(run):
                self.case("retired")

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
