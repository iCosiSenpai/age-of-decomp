"""The DualSense's haptics (runtime/ds_haptics.h): the same waves as their original, RenHDrum, whose author tuned them on the
controller. How they get there: test_input_pads.py."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "tests/hwaoi"


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file(), "a C compiler is required")
class DsHaptics(unittest.TestCase):
    def test_the_waves_are_the_originals(self):
        with tempfile.TemporaryDirectory(prefix="aod-haptics-") as tmp:
            exe = Path(tmp) / ("haptics" + aod_toolchain.EXE)
            p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-march=x86-64-v3",
                                "-I", str(ROOT / "runtime"), str(HERE / "ds_haptics_fixture.c"), "-o", str(exe), *aod_toolchain.LIBM],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr)
            for chunk in (64, 256, 480, 1000):
                with self.subTest(chunk=chunk):
                    p = subprocess.run([str(exe), str(HERE / "ds_haptics_waves.txt"), str(chunk)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(p.returncode, 0, p.stdout)


if __name__ == "__main__":
    unittest.main()
