"""The game's pools on a real driver: pool_memory_fixture.c with REAL_GPU, the whole of vk_memory.c and vk_sync.c, the
system's own write watch and VMA. What the CPU writes is read by the GPU and the other way round, at the start, across the
middle and at the end of a pool of 4655 MiB.

- As AMD's integrated GPUs on Windows: MEMORY_CLASS=uma, an allocation of 2 GiB at most and 5,426 MiB for imports. The
  large pool gets a partial mirror and no other copy. Little memory is used, so it runs on every device with sparse
  buffers.
- Where the driver makes no buffer that large (lavapipe) or the kernel tells no written pages (Linux before 6.7; CI's and
  WSL's), the pool is imported in parts, whatever else is asked for. Linux only: there an import of pages nobody has
  written costs nothing on lavapipe.
"""
from pathlib import Path
import os
import platform
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEPS = aod_toolchain.GPU_DEPS / "include"
APU = ("TOTK_MEMORY_CLASS=uma", "TOTK_IMPORT_PART_MB=2048", "TOTK_HOST_BUDGET=5426")
WATCHED = os.name == "nt" or tuple(map(int, platform.release().split(".")[:2])) >= (6, 7)


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "local Vulkan toolchain required")
class PoolMemoryGpuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="aod-pool-memory-gpu-")
        folder = Path(cls.temp.name)
        cls.exe = folder / ("fixture" + aod_toolchain.EXE)
        runtime, vma = ROOT / "runtime", folder / "vma.o"
        includes = ["-I", str(runtime), "-I", str(DEPS), "-I", str(DEPS / "vma")]
        static = ["-static-libgcc", "-Wl,-Bstatic", "-lstdc++", "-Wl,-Bdynamic"]
        for command in (
                [str(aod_toolchain.GPU_CXX), "-O2", "-DNDEBUG", *includes, "-c", str(runtime / "vk_vma.cpp"), "-o", str(vma)],
                [str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Wno-unused-function",
                 "-Wno-unused-variable", "-Wno-unused-parameter", "-Wno-missing-field-initializers", "-DREAL_GPU",
                 "-DRT_TARGET_HWAOI=1", *aod_toolchain.platform_include(folder), *includes,
                 str(Path(__file__).with_name("pool_memory_fixture.c")), str(runtime / "vk_sync.c"),
                 str(runtime / "platform" / aod_toolchain.PLATFORM_C), str(runtime / "platform/common.c"), str(vma),
                 "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections", *static, "-L", str(aod_toolchain.GPU_DEPS / "lib"),
                 *aod_toolchain.VULKAN_LIBS, *aod_toolchain.PLATFORM_LIBS, "-o", str(cls.exe)]):
            built = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            if built.returncode:
                cls.temp.cleanup()
                raise AssertionError((built.stdout + built.stderr)[-6000:])

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_fixture(self, *args):
        run = subprocess.run([str(self.exe), *args], env=aod_toolchain.vulkan_env(), capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=120)
        aod_toolchain.skip_without_vulkan(self, run)
        self.assertEqual(run.returncode, 0, (run.stdout + run.stderr)[-6000:])
        return run.stdout

    def devices(self):
        first = self.run_fixture("0")
        names = [first.split(" ", 1)[1].strip()]
        return names + [self.run_fixture(str(i)).split(" ", 1)[1].strip() for i in range(1, int(first.split()[0]))]

    def test_a_pool_the_driver_does_not_take(self):
        for i, name in enumerate(self.devices()):
            with self.subTest(name):
                software = "llvmpipe" in name
                out = self.run_fixture(str(i), "pieces", "imported in 3 parts" if software or not WATCHED else "a partial mirror", *APU)
                print(out.strip().splitlines()[-1])

    @unittest.skipIf(os.name == "nt", "an import here takes 4.6 GiB of memory")
    def test_a_driver_without_large_buffers_and_an_old_kernel(self):
        for i, name in enumerate(self.devices()):
            if "llvmpipe" not in name:
                continue
            for settings in ((), ("TOTK_SHADOW=1",), ("TOTK_SHADOW=1", "TOTK_MEMORY=import")):
                with self.subTest(name, settings=settings):
                    out = self.run_fixture(str(i), "pieces", "imported in 3 parts", *settings)
                    print(out.strip().splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
