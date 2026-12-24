"""Every way a game can end leaves its lines in the log (runtime/main.c crash_handler, hang_watch, claim_profile and the
crash section of the platform file). The real main.c starts a stand-in for the game (game_ends_fixture.c), which ends as
the test says, in its own code or in a library's (game_ends_library.c). No game, no graphics card.

With 0.4.5 a C++ exception, a breakpoint, a broken heap, an exit() or a stack overflow in a library left nothing (GitHub
#149 ended so), two threads that faulted at once cut the report off, and nothing watched before the first picture.
"""
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
HERE = ROOT / "tests/hwaoi"
CC = aod_toolchain.GPU_CC
WINDOWS = aod_toolchain.WINDOWS
FLAGS = ["-std=gnu11", "-O1", "-g", "-w", "-march=x86-64-v3"] + (["-D_WIN32_WINNT=0x0A00"] if WINDOWS else ["-D_GNU_SOURCE"])
STUB = re.compile(r"(probe_|vk_|mem_|hostfn_|rt_|prof_|ldr_|kern_)\w+$")


@unittest.skipUnless(CC.is_file(), "clang required")
class GameEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-game-ends-")
        cls.addClassCleanup(cls.tmp.cleanup)
        d = cls.dir = Path(cls.tmp.name)
        include = [*aod_toolchain.platform_include(d / "include"), "-I", str(RUNTIME)]

        def cc(*args):
            r = subprocess.run([str(CC), *FLAGS, *args], capture_output=True, text=True, errors="replace", timeout=180)
            if r.returncode:
                raise AssertionError((r.stdout + r.stderr)[:4000])

        cls.library = d / ("library.dll" if WINDOWS else "library.so")
        cc("-shared", *([] if WINDOWS else ["-fPIC"]), str(HERE / "game_ends_library.c"), "-o", str(cls.library))
        parts = [HERE / "game_ends_fixture.c", RUNTIME / "platform" / aod_toolchain.PLATFORM_C, RUNTIME / "platform/common.c",
                 RUNTIME / "sha256.c", RUNTIME / "ui_text.c"]
        objects = []
        for p in parts:
            objects.append(str(d / (p.stem + ".o")))
            cc(*include, "-c", str(p), "-o", objects[-1])
        nm = CC.with_name("llvm-nm.exe") if WINDOWS else Path("nm")
        def symbols(*flags):
            out = subprocess.run([str(nm), *flags, *objects], capture_output=True, text=True, check=True).stdout
            return {line.split()[-1] for line in out.splitlines() if line.strip() and not line.endswith(":")}
        missing = sorted(s for s in symbols("-u") - symbols("--defined-only") if STUB.match(s))
        (d / "stubs.c").write_text("".join(f"long long {s}(void) {{ return 0; }}\n" for s in missing), encoding="utf-8")
        cls.exe = d / ("game" + aod_toolchain.EXE)
        cc(*objects, str(d / "stubs.c"), *aod_toolchain.PLATFORM_LIBS, "-o", str(cls.exe))

    def start(self, end, profile="profile", group=False, **env):
        env = dict(os.environ, END=end, END_LIBRARY=str(self.library), TOTK_MENU_LANG="en", **{k: str(v) for k, v in env.items()})
        return subprocess.Popen([str(self.exe), "--profile", str(self.dir / profile), "--probe-render"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=self.dir,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if group else 0)

    def log(self, end, code=71, **env):
        p = self.start(end, **env)
        try:
            out = p.communicate(timeout=50)[0].decode("utf-8", "replace")
        finally:
            p.kill()
        self.assertEqual(p.returncode & 0xFFFFFFFF, code, f"{end}: {out[-1500:]}")
        return out

    def whole(self, out, what, module=None):
        """The short line first, then the whole report, then the wait for a save."""
        self.assertRegex(out, r"(?m)^crash: exception 0x[0-9a-f]+ at host \S+, thread \d+\r?$")
        self.assertRegex(out, rf"(?m)^FATAL: {what} \(")
        if module:
            self.assertRegex(out, rf"(?m)^  outside the game's code: in {module}, called from the frames below")
            self.assertRegex(out, rf"(?m)^  stack: .*{module}\+0x")
        self.assertRegex(out, r"(?m)^\[host\] the save gets 20000 ms\r?$")
        self.assertNotIn("the game went on", out)

    def test_faults_in_the_games_own_code(self):
        self.whole(self.log("own_fault"), "access violation")
        self.whole(self.log("own_overflow"), "stack overflow" if WINDOWS else "access violation")
        out = self.log("own_abort")
        self.assertRegex(out, r"(?m)^FATAL: abort \(")
        self.assertIn("the save gets 20000 ms", out)

    def test_faults_in_a_library(self):
        lib = re.escape(self.library.name)
        self.whole(self.log("fault"), "access violation", lib)
        self.whole(self.log("overflow"), "stack overflow" if WINDOWS else "access violation", lib)
        # raised in a system library on the library's behalf: that one is named, and the stack names the caller
        for end, what in ([("breakpoint", "breakpoint"), ("cpp", "C\\+\\+ exception"), ("handle", "invalid handle"),
                           ("missing_function", "a library or a function in it that is missing"),
                           ("heap", "heap corruption")] if WINDOWS else [("breakpoint", "breakpoint")]):
            with self.subTest(end):
                out = self.log(end)
                self.whole(out, what)
                self.assertRegex(out, rf"(?m)^  stack: .*{lib}\+0x")
        out = self.log("abort")   # no exception on Windows: the C runtime tells its handler, once
        self.assertRegex(out, r"(?m)^FATAL: abort \(")
        self.assertRegex(out, rf"(?m)^  stack: .*{lib}\+0x")
        self.assertIn("the save gets 20000 ms", out)

    def test_a_library_that_ends_the_process(self):
        lib = re.escape(self.library.name)
        for end in ["exit"] + (["exit_process"] if WINDOWS else []):
            with self.subTest(end):
                out = self.log(end)
                self.assertRegex(out, rf"(?m)^FATAL: a library ended the process \(exit\) \(0\) at host \S+ \({lib}\+0x")
                self.assertRegex(out, rf"(?m)^  stack: .*{lib}\+0x")

    @unittest.skipUnless(WINDOWS, "one top-level filter for all is Windows'")
    def test_a_crash_handler_another_module_put_in_our_place(self):
        self.whole(self.log("after_filter"), "access violation", re.escape(self.library.name))

    def test_faults_on_a_librarys_own_thread(self):
        self.whole(self.log("fault", END_FOREIGN=1), "access violation", re.escape(self.library.name))
        if WINDOWS:   # on Linux such a thread has no signal stack: its overflow is seen by the parent alone
            self.whole(self.log("overflow", END_FOREIGN=1), "stack overflow", re.escape(self.library.name))

    def test_threads_that_fault_at_once_leave_one_whole_report(self):
        for end, threads, runs in (("fault", 2, 12), ("fault", 8, 8), ("own_fault", 4, 12)):
            for i in range(runs):
                out = self.log(end, END_THREADS=threads)
                self.whole(out, "access violation", re.escape(self.library.name) if end == "fault" else None)
                self.assertEqual(out.count("FATAL: "), 1, out)
                self.assertEqual(out.count("the save gets"), 1, out)

    def test_a_fault_while_the_hang_watch_looks_at_the_clock(self):
        """The crash's time was later than the watch's then, and the difference of the two enormous: the process ended there."""
        self.whole(self.log("race"), "access violation")

    @unittest.skipUnless(WINDOWS, "on Linux such a signal ends the process without a word, as it should")
    def test_a_closed_console_is_no_crash(self):
        p = self.start("play", group=True)
        try:
            self.assertIn(b"the game runs", p.stdout.readline())
            time.sleep(0.3)
            try:
                p.send_signal(signal.CTRL_BREAK_EVENT)
            except OSError as e:
                self.skipTest(f"no console here: {e}")
            out = p.communicate(timeout=30)[0].decode("utf-8", "replace")
        finally:
            p.kill()
        self.assertEqual(p.returncode & 0xFFFFFFFF, 0xC000013A, out)   # which the launcher reads as "ended from outside"
        self.assertNotIn("FATAL", out)
        self.assertRegex(out, r"(?m)^main: the system ended the game from outside \(Ctrl\+C, a closed console\): ntdll.dll\+0x")

    def test_two_reports_of_every_thread_at_once(self):
        """main.c's hang watch and input.c's of the gamepads."""
        for _ in range(3):
            self.assertIn("two reporters, 0 wrong", self.log("reports", 0))

    def test_a_start_that_stands_still_is_reported(self):
        p = self.start("stand", TOTK_HANG_SECONDS=1)
        try:
            time.sleep(13)
        finally:
            p.kill()
        out = p.communicate()[0].decode("utf-8", "replace")
        self.assertRegex(out, r'hang: no first picture, and the start stands at "opening the window" for (9|10|11) s; where every '
                              r"thread is now \(report 1 of 3 at most\):")
        self.assertEqual(out.count("where every thread is now"), 1)
        self.assertRegex(out, r"(?m)^hang: thread \d+ '.*':.* \S+\+0x")

    def test_pictures_that_stop_are_reported_as_before(self):
        p = self.start("stop", TOTK_HANG_SECONDS=2)
        try:
            time.sleep(7)
        finally:
            p.kill()
        out = p.communicate()[0].decode("utf-8", "replace")
        self.assertRegex(out, r"hang: no frame for [234] s after frame 5; where every thread is now \(report 1 of 3 at most\):")
        self.assertNotIn("no first picture", out)

    def test_a_second_copy_on_the_same_saves_ends_and_says_why(self):
        first = self.start("play", "shared")
        self.addCleanup(lambda: (first.kill(), first.communicate()) if first.poll() is None else None)
        self.assertIn(b"the game runs", first.stdout.readline())
        t = time.time()
        out = self.log("play", 73, profile="shared")
        self.assertGreater(time.time() - t, 14)
        self.assertIn("ANOTHER COPY OF THE GAME is running with the save folder", out)
        self.assertIn("BOX The game is already running | Another copy of the game is using the same saves.", out)
        self.assertNotIn("the game runs", out)
        self.assertIsNone(first.poll(), "the first copy was disturbed")

        # another folder is another game
        other = self.start("play", "other")
        self.assertIn(b"the game runs", other.stdout.readline())
        other.communicate()

        # Restart, or closed and started again at once: the second starts while the first is still on its way out
        second = self.start("play", "shared")
        self.addCleanup(lambda: (second.kill(), second.communicate()) if second.poll() is None else None)
        time.sleep(1.5)
        first.kill()   # as a crash leaves it: nothing of the first runs any more
        first.communicate()
        self.assertRegex(second.stdout.readline(), rb"main: waited [123]\.\d s for another copy of the game to end")
        self.assertIn(b"the game runs", second.stdout.readline())
        self.assertEqual(second.communicate()[0], b"")
        self.assertEqual(second.returncode, 0)


if __name__ == "__main__":
    unittest.main()
