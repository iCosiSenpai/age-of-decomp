"""AUDIT A-103: runtime/nvn2_lower.cpp rewrote every c1 word that looked like a native instruction offset as a BRX
jump-table entry, zeros included, when a stage had a BRX. It now rewrites only the words of each table it finds in the
compiler's pattern (LDC.32 c[0x1][k << 2 + base], k = IMNMX(x, N)), and keeps the old rule for any other form.
Original hand-assembled stages (brx_table_fixture.cpp); no game bytes, no GPU."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler is
import aod_toolchain  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CXX = aod_toolchain.GPU_CXX


@unittest.skipUnless(CXX.is_file(), f"C++ compiler not found: {CXX}")
class BrxJumpTableTests(unittest.TestCase):
    def test_only_the_table_words_are_rewritten(self):
        with tempfile.TemporaryDirectory(prefix="brx-table-") as tmp:
            exe = Path(tmp) / ("brx_table" + aod_toolchain.EXE)
            command = [str(CXX), "-std=c++20", "-O1", "-Wall", "-Werror", "-Wno-unused-function",
                       "-I", str(ROOT / "runtime/third_party/eglantine"), str(HERE / "brx_table_fixture.cpp"),
                       "-o", str(exe)]
            if os.name == "nt":
                command += ["-static-libstdc++", "-static-libgcc"]
            built = subprocess.run(command, capture_output=True, text=True, timeout=180)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertNotIn("FAIL", run.stdout)
            self.assertEqual(run.stdout.count("PASS"), 10, run.stdout)


if __name__ == "__main__":
    unittest.main()
