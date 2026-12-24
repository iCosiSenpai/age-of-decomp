"""The end of the game's process on Windows (runtime/platform/win32.c plat_exit): the open streams are written, and a DLL
whose detach code never returns cannot keep the process, as NVIDIA's frame generation did at the end of a game (it waited
there for a thread of its own, which ExitProcess had already ended). A shader translator that is being started at that
moment does not stay behind: CreateProcessW lets a new process run last, and one whose creator ends before that never runs
and never ends, with the game's log and the translator's file open (found 2026-12-24 under load: an engine test's
stand-in translator, suspended for good). No game, GPU or Vulkan."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.CLANG

DLL = r'''
#include <windows.h>
static HANDLE never;
BOOL WINAPI DllMain(HINSTANCE h, DWORD why, void *r) {
    (void)h, (void)r;
    if (why == DLL_PROCESS_ATTACH) never = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (why == DLL_PROCESS_DETACH) WaitForSingleObject(never, INFINITE);
    return TRUE;
}
'''

EXE = r'''
#include <stdio.h>
#include <string.h>
#include <windows.h>
@PLAT_EXIT@
int main(int argc, char **argv) {
    (void)argc;
    if (!LoadLibraryA(argv[1])) return 90;
    FILE *f = fopen(argv[2], "w");
    if (!f) return 91;
    fputs("in the file", f);   // in the C runtime's buffer, as a log line is
    fputs("in stdout", stdout);
    if (!strcmp(argv[3], "exit-process")) ExitProcess(7);
    plat_exit(7);
    return 92;
}
'''


# Ends while another thread starts and stops one child after the other; a child ends with its input.
STARTS = r'''
#include <stdio.h>
#include <stdlib.h>
#include "platform/platform.h"
static char self[1024];
static void start(void *arg) {
    (void)arg;
    for (PlatChild *c; (c = plat_child_start(self, "--child", NULL)); plat_child_stop(c)) {}
    plat_exit(9);
}
int main(int argc, char **argv) {
    if (argc == 2) { while (getchar() != EOF) {} return 0; }
    snprintf(self, sizeof self, "%s", argv[1]);
    if (!plat_thread_spawn(start, NULL, "start", 0)) return 8;
    plat_sleep_ms((uint32_t)atoi(argv[2]));
    plat_exit(7);
}
'''


def function(source, signature):
    start = source.index(signature)
    brace = source.index("{", start)
    depth, end = 1, brace + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


class FatalTests(unittest.TestCase):
    def test_a_fatal_error_ends_the_process_the_same_way(self):
        fatal = function((ROOT / "runtime/dispatch.c").read_text(encoding="utf-8"), "void rt_fatal(")
        self.assertIn("plat_exit(rt_fatal_code)", fatal)   # 70, or the code of a reason that has its own (dispatch.h)
        self.assertNotIn("_Exit(", fatal)   # on Windows the C runtime's _Exit, _exit and quick_exit run the DLLs' detach code


@unittest.skipUnless(os.name == "nt" and CC.is_file(), "Windows Clang required")
class ExitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-exit-")
        cls.dir = Path(cls.tmp.name)
        win = (ROOT / "runtime/platform/win32.c").read_text(encoding="utf-8")
        cls.dll, cls.exe = cls.dir / "hang.dll", cls.dir / "game.exe"
        cls.starts = cls.dir / f"aod-exit-{os.getpid()}.exe"
        (cls.dir / "starts.c").write_text(STARTS, encoding="utf-8")
        (cls.dir / "hang.c").write_text(DLL, encoding="utf-8")
        (cls.dir / "game.c").write_text(EXE.replace("@PLAT_EXIT@", function(win, "void plat_exit(int code)")), encoding="utf-8")
        for command in ([str(CC), "-O1", "-shared", str(cls.dir / "hang.c"), "-o", str(cls.dll)],
                        [str(CC), "-std=gnu11", "-O1", str(cls.dir / "game.c"), "-o", str(cls.exe)],
                        [str(CC), "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections",
                         *aod_toolchain.platform_include(cls.dir / "include"), "-I", str(ROOT / "runtime"), str(cls.dir / "starts.c"),
                         str(ROOT / "runtime/platform/win32.c"), str(ROOT / "runtime/platform/common.c"), "-Wl,--gc-sections",
                         *aod_toolchain.PLATFORM_LIBS, "-o", str(cls.starts)]):
            r = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=120)
            if r.returncode:
                cls.tmp.cleanup()
                raise AssertionError(r.stdout + r.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, mode):
        self.file = self.dir / f"{mode}.txt"
        return subprocess.Popen([str(self.exe), str(self.dll), str(self.file), mode], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def end(self, p):
        p.kill()
        try:
            p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            pass   # leave a process Windows will not end behind instead of stopping the run

    def test_plat_exit_ends_the_process_and_writes_the_open_streams(self):
        p = self.start("plat-exit")
        try:
            out, _ = p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            self.end(p)
            self.fail("plat_exit did not end the process: a DLL's detach code ran")
        self.assertEqual(p.returncode, 7)
        self.assertEqual(out, b"in stdout")
        self.assertEqual(self.file.read_text(), "in the file")

    def test_the_dll_would_keep_a_process_that_calls_exit_process(self):
        # the control: without it the test above would pass for a DLL that does not hang
        p = self.start("exit-process")
        try:
            p.communicate(timeout=4)
        except subprocess.TimeoutExpired:
            pass
        else:
            self.fail("the test DLL no longer keeps a process that calls ExitProcess")
        finally:
            self.end(p)

    def test_a_child_that_is_being_started_does_not_stay_behind(self):
        def one(run):
            return subprocess.run([str(self.starts), str(self.starts), str(20 + run)], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=60).returncode

        def left():
            listed = subprocess.run(["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {self.starts.name}"],
                                    capture_output=True, text=True, errors="replace").stdout
            return listed.count(self.starts.name)
        try:
            with ThreadPoolExecutor(4) as pool:
                self.assertEqual(list(pool.map(one, range(40))), [7] * 40)
            end = time.monotonic() + 60   # those that ran end with their input, which the end of their creator closes
            while left() and time.monotonic() < end:
                time.sleep(0.2)
            self.assertEqual(left(), 0, "children that never ran stayed behind")
        finally:
            subprocess.run(["taskkill", "/F", "/IM", self.starts.name], capture_output=True)


if __name__ == "__main__":
    unittest.main()
