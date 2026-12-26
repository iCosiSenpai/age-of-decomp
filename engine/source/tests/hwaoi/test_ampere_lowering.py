"""The Ampere -> Maxwell lowering's own instruction tests (tests/hwaoi_ampere_lowering.cpp): hand-made instructions
lowered by runtime/third_party/eglantine and run on a small independent Maxwell evaluator. No game bytes, no GPU.
The C++ file was run by no test before this one. Among its cases: FFMA's source negations as Mesa NAK encodes them,
which an upstream Eglantine change (bdec002eee) contradicts and which is therefore not ported."""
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
class AmpereLoweringTests(unittest.TestCase):
    def test_lowering_cases(self):
        with tempfile.TemporaryDirectory(prefix="ampere-lowering-") as tmp:
            exe = Path(tmp) / ("ampere_lowering" + aod_toolchain.EXE)
            command = [str(CXX), "-std=c++20", "-O1", "-Wall", "-Werror", "-Wno-unused-function",
                       "-I", str(ROOT / "runtime/third_party/eglantine"), str(ROOT / "tests/hwaoi_ampere_lowering.cpp"),
                       "-o", str(exe)]
            if os.name == "nt":
                command += ["-static-libstdc++", "-static-libgcc"]
            built = subprocess.run(command, capture_output=True, text=True, timeout=300)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("PASS", run.stdout)


if __name__ == "__main__":
    unittest.main()
