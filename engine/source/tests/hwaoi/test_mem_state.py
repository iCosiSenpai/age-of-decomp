"""The state of the game's pages is known without asking Windows (Age of Decomp): VirtualQuery walks the whole run of
pages in one state, so one question about the game's heap took 11 ms on average in a battle, and each first write into a
frozen region and each checked address of a system call asked it. tests/hwaoi/mem_state_fixture.c compares the platform
file's own table with the system after every change."""
import os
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
class MemStateTests(unittest.TestCase):
    def test_the_table_agrees_with_the_system_and_answers_at_once(self):
        windows = os.name == "nt"
        with tempfile.TemporaryDirectory(prefix="aod-mem-state-") as temporary:
            folder = Path(temporary)
            if not windows:   # linux.c's clipboard needs SDL, which the test neither needs nor has (as test_romfs_mods.py)
                (folder / "SDL3").mkdir()
                (folder / "SDL3/SDL_clipboard.h").write_text(
                    "#include <stdbool.h>\n"
                    "static inline bool SDL_SetClipboardText(const char *text) { (void)text; return false; }\n")
            executable = folder / "fixture.exe"
            compiled = subprocess.run(
                [str(CC), *(["-D_WIN32_WINNT=0x0A00"] if windows else []),
                 "-std=gnu11", "-O2", "-Wall", "-Wextra", "-ffunction-sections", "-fdata-sections", "-I", str(folder),
                 "-I", str(ROOT / "runtime"), str(ROOT / "tests/hwaoi/mem_state_fixture.c"),
                 str(ROOT / "runtime/platform" / ("win32.c" if windows else "linux.c")), str(ROOT / "runtime/platform/common.c"),
                 "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(executable)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("page states checked", run.stdout)
            print(run.stdout.strip().splitlines()[0])


if __name__ == "__main__":
    unittest.main()
