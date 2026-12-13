"""The game never waits for the thread that packs idle recording copies (Age of Decomp): up to 0.4.4 it kept the copies'
lock while it compressed, and every recording, submission and release of the game stood still for a whole pass, 20 to
86 ms every 250 ms in a battle; and hundreds of copies whose control memory came round were given back to the system on
the game's own thread, 175 ms every two minutes. runtime/nvn_api_cmd.c with stand-ins for the pages, the codec, the thread and the clock."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class CopyPackLockTests(unittest.TestCase):
    def test_the_game_records_reads_and_releases_while_a_copy_is_packed(self):
        with tempfile.TemporaryDirectory(prefix="aod-copy-pack-") as temporary:
            executable = Path(temporary) / "fixture.exe"
            compiled = subprocess.run(
                [str(CC), "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                 "-ffunction-sections", "-fdata-sections", "-I", str(ROOT / "runtime"),
                 str(ROOT / "tests/hwaoi/copy_pack_lock_fixture.c"), str(ROOT / "runtime/nvn_api_cmd.c"),
                 "-Wl,--gc-sections", "-lpthread", *(["-static"] if sys.platform == "win32" else []), "-o", str(executable)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            for case in ("record", "release", "read", "read-release", "ring"):
                with self.subTest(case=case):
                    run = subprocess.run([str(executable), case], capture_output=True, text=True, timeout=30)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("the game did not wait", run.stdout)


if __name__ == "__main__":
    unittest.main()
