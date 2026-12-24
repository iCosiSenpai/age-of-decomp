"""Windows 11 takes the 1 ms timer away from a process without a visible window; the runtime refuses that at its start."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MAIN = r'''
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <timeapi.h>
#include <stdio.h>
%s
static double ms(void) { LARGE_INTEGER t, f; QueryPerformanceCounter(&t); QueryPerformanceFrequency(&f); return 1e3 * t.QuadPart / f.QuadPart; }
int main(int argc, char **argv) {
    (void)argv;
    WNDCLASSW c = {.lpfnWndProc = DefWindowProcW, .lpszClassName = L"aod", .hInstance = GetModuleHandleW(NULL)};
    RegisterClassW(&c);
    HWND w = CreateWindowExW(0, L"aod", L"timer test", WS_OVERLAPPEDWINDOW, 0, 0, 300, 200, NULL, NULL, c.hInstance, NULL);
    if (argc > 1) timeBeginPeriod(1);   // what the runtime did before
    else plat_timer_1ms();
    ShowWindow(w, SW_SHOWMINNOACTIVE);
    for (double t = ms(); ms() - t < 1500;) { MSG m; while (PeekMessageW(&m, NULL, 0, 0, PM_REMOVE)) DispatchMessageW(&m); Sleep(5); }
    double t = ms();
    for (int i = 0; i < 40; i++) Sleep(1);
    printf("%%.3f", (ms() - t) / 40);
    return 0;
}
'''


@unittest.skipUnless(sys.platform == "win32" and aod_toolchain.GPU_CC.is_file(), "Windows and its C compiler required")
class TimerBackground(unittest.TestCase):
    def test_a_minimised_game_keeps_its_short_waits(self):
        source = (ROOT / "runtime/platform/win32.c").read_text(encoding="utf-8")
        start = source.index("#ifndef PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION")
        body = source[start:source.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory(prefix="aod-timer-") as temp:
            code, exe = Path(temp) / "fixture.c", Path(temp) / "fixture.exe"
            code.write_text(MAIN % body, encoding="utf-8")
            build = subprocess.run([str(aod_toolchain.GPU_CC), "-O1", "-Wall", "-Wextra", "-Werror", str(code), "-o", str(exe),
                                    "-luser32", "-lwinmm"], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            wait = lambda *args: float(subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=30).stdout)
            before = wait("before")
            if before < 8:
                self.skipTest(f"this Windows keeps the timer of a minimised window ({before:.1f} ms)")
            self.assertLess(wait(), 5)


if __name__ == "__main__":
    unittest.main()
