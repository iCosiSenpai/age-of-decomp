"""runtime/kernel.c as a whole on real threads: who gets a virtual core when priorities change without a thread that comes
or goes, what the kernel does while a thread is being stopped, whom an event wakes, and what the log says of a slow frame.

Up to 0.4.9 a mutex's owner that waited for a core was given the better priority of those who waited for the mutex, and
nobody looked at it: the best thread of the game waited as long as an unrelated one had game code to run (`donate`: 160 ms
of it, 160.3 ms of waiting). A stop of a thread was waited for with the kernel lock held, on Windows until that thread had
a processor again: no thread got into the kernel meanwhile (`stop-lets-others-in`; 89 to 125 ms with 4 processors and 8 busy
threads). kernel_threads_fixture.c has the cases; none depends on how fast this PC is.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
CC = aod_toolchain.GPU_CC


def build(top: Path, kernel: Path = None) -> Path:
    """The fixture; kernel: another kernel.c than the tree's."""
    fixture = Path(__file__).with_name("kernel_threads_fixture.c")
    if kernel:
        text = fixture.read_text(encoding="utf-8").replace('"../../runtime/kernel.c"', f'"{kernel.as_posix()}"')
        fixture = top / "fixture.c"
        fixture.write_text(text, encoding="utf-8")
    exe = top / ("kernel_threads" + aod_toolchain.EXE)
    done = subprocess.run(
        [str(CC), "-std=gnu11", "-O2", "-march=x86-64-v3", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
         *aod_toolchain.platform_include(top), "-I", str(RUNTIME), "-c", str(fixture), "-o", str(top / "fixture.o")],
        capture_output=True, text=True, timeout=180)
    if done.returncode:
        raise AssertionError(done.stdout + done.stderr)
    done = subprocess.run(
        [str(CC), "-std=gnu11", "-O2", "-march=x86-64-v3", "-ffunction-sections", "-fdata-sections",
         *aod_toolchain.platform_include(top), "-I", str(RUNTIME), str(top / "fixture.o"),
         str(RUNTIME / "platform" / aod_toolchain.PLATFORM_C), str(RUNTIME / "platform/common.c"), "-Wl,--gc-sections",
         *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)], capture_output=True, text=True, timeout=180)
    if done.returncode:
        raise AssertionError(done.stdout + done.stderr)
    return exe


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class KernelThreadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="kernel-threads-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.exe = build(Path(cls.temporary.name))

    def run_case(self, name):
        run = subprocess.run([str(self.exe), name], capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, f"{name}: {run.returncode}\n{run.stdout}{run.stderr}")
        self.assertIn(f"{name}: passed", run.stdout)

    def test_a_mutex_owner_that_waits_for_a_core_is_raised_and_runs(self):
        self.run_case("donate")

    def test_so_it_is_when_a_signal_turns_a_waiter_into_one_for_the_mutex(self):
        self.run_case("condvar")

    def test_an_owner_that_unlocks_makes_room_for_who_is_better_now(self):
        self.run_case("unlock")

    def test_a_new_priority_or_core_mask_counts_at_once(self):
        self.run_case("set-priority")
        self.run_case("core-mask")

    def test_others_get_into_the_kernel_while_a_thread_is_being_stopped(self):
        self.run_case("stop-lets-others-in")

    def test_a_thread_that_ends_while_it_is_being_stopped_is_not_freed_before(self):
        self.run_case("owner-ends-in-a-stop")

    def test_an_event_wakes_its_own_waiters_only(self):
        self.run_case("events")

    def test_a_frame_s_time_is_told_apart(self):
        self.run_case("frame")

    def test_a_crowd_of_threads_loses_nothing(self):
        self.run_case("crowd")


if __name__ == "__main__":
    unittest.main()
