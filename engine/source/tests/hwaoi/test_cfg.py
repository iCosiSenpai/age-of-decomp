"""The settings file (runtime/cfg.c) and the key and button tables (runtime/input_map.c): the checks of runtime/cfg_probe.c, which needs no
game but was only reachable as a mode of the built one (hwaoi --probe-cfg), so nothing ran them."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

MAIN = r'''
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include "host.h"
#include "input.h"
void rt_log(const char *fmt, ...) { (void)fmt; }
void rt_fatal(const char *fmt, ...) { va_list a; va_start(a, fmt); vfprintf(stderr, fmt, a); exit(70); }
int input_confirm_bottom(void) { return 0; }   // no gamepad here
const char *ov_language(void) { return "en-US"; }
@RUMBLE@
int main(void) { return probe_cfg(); }
'''


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class SettingsFile(unittest.TestCase):
    def test_the_checks_of_cfg_probe_pass(self):
        with tempfile.TemporaryDirectory(prefix="aod-cfg-") as temp:
            folder, runtime = Path(temp), ROOT / "runtime"
            (folder / "main.c").write_text(MAIN.replace("@RUMBLE@", function((runtime / "input.c").read_text(encoding="utf-8"), "uint16_t rumble_motor(")),
                                           encoding="utf-8")
            exe = folder / ("cfg" + aod_toolchain.EXE)
            sources = [runtime / n for n in ("cfg_probe.c", "cfg.c", "input_map.c", "ui_text.c", "platform/common.c", "platform/" + aod_toolchain.PLATFORM_C)]
            p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-w", "-march=x86-64-v3", *aod_toolchain.platform_include(folder),
                                "-I", str(runtime), str(folder / "main.c"), *map(str, sources), "-o", str(exe), *aod_toolchain.PLATFORM_LIBS,
                                *(["-luser32", "-lgdi32", "-lole32"] if os.name == "nt" else [])], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("HWAOI_", "TOTK_", "DKB_"))}
            p = subprocess.run([str(exe)], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, "probe-cfg: ok"), p.stderr)


if __name__ == "__main__":
    unittest.main()
