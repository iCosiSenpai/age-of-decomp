"""The gamepads' thread (runtime/input.c): nobody else waits for SDL or a driver.

input_pads_fixture.c compiles the real input.c with a stand-in for SDL that waits for seconds where a driver would
(Windows lists every DirectInput device again when any HID device comes or goes; GitHub #149's log ends at the start)
and checks every call the game's threads make meanwhile, the latency, rumble, motion, the players' places, the log and
the exit. No device and no game. HWAOI_TEST_INPUT_C=<path> runs the cases on another input.c, with -DOLD_INPUT, as one
from before the thread needs.
"""
import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
SDL = next((p for p in (Path(os.environ.get("HWAOI_SDL_INCLUDE", "/nowhere")), aod_toolchain.DEPS / "include",
                        aod_toolchain.OWN.parent / "linux" / "deps" / "include", Path("/usr/include"))
            if (p / "SDL3" / "SDL.h").is_file()), None)
VULKAN = aod_toolchain.GPU_DEPS / "include"
CASES = ("start-init", "start-bridge", "start-list", "start-open", "hung", "hot-plug", "latency", "rumble", "motion",
         "haptics-cable", "haptics-bluetooth",
         "players", "twins", "by-hand", "family", "log", "capture", "exit-hung", "exit")


READY = CC.is_file() and SDL is not None and (VULKAN / "vulkan" / "vulkan.h").is_file()
WHY = "a C compiler, SDL 3's and Vulkan's headers are required (aod_toolchain)"


def build(folder, *defines):
    """input_pads_fixture.c as a program in `folder`; an AssertionError with the compiler's words if that fails."""
    exe = folder / ("input-pads" + aod_toolchain.EXE)
    other = os.environ.get("HWAOI_TEST_INPUT_C")
    command = [str(CC), "-std=gnu11", "-O1", "-g", "-Wall", "-Wno-unused-function", "-march=x86-64-v3",
               "-DSDL_STATIC_LIB", "-DSDL_MAIN_HANDLED", *(["-D_WIN32_WINNT=0x0A00"] if os.name == "nt" else []),
               *([f'-DINPUT_C="{Path(other).as_posix()}"', "-DOLD_INPUT"] if other else ["-Werror"]), *defines,
               "-I", str(ROOT / "runtime"), "-I", str(SDL), "-I", str(VULKAN), "-I", str(VULKAN / "vma"),
               str(ROOT / "tests" / "hwaoi" / "input_pads_fixture.c"),
               *(str(ROOT / "runtime" / f) for f in ("input_map.c", "motion_fusion.c", "pad_haptics.c", "cfg.c", "platform/common.c",
                                                     "platform/" + aod_toolchain.PLATFORM_C)),
               "-o", str(exe), *(["-luser32", "-lgdi32", "-lole32", "-ladvapi32"] if os.name == "nt" else []),
               *aod_toolchain.PLATFORM_LIBS]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return exe


@unittest.skipUnless(READY, WHY)
class InputPads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="aod-input-pads-")
        cls.addClassCleanup(cls.temp.cleanup)
        folder = Path(cls.temp.name)
        exe = build(folder)

        def run(case):
            started = time.monotonic()
            env = {k: v for k, v in os.environ.items() if not k.startswith(("TOTK_", "HWAOI_", "SDL_", "AOD_NINTENDO"))}
            try:
                r = subprocess.run([str(exe), case], cwd=folder, env=env, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=40)
                return r.returncode, r.stdout + r.stderr, time.monotonic() - started
            except subprocess.TimeoutExpired as e:
                out = e.stdout or ""
                out = out if isinstance(out, str) else out.decode("utf-8", "replace")
                return None, out + "\nstill running after 40 s", 40.0

        # Mostly waiting: side by side, but for the one that measures milliseconds.
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            waiting = {case: pool.submit(run, case) for case in CASES if case != "latency"}
            cls.results = {case: future.result() for case, future in waiting.items()}
        cls.results["latency"] = run("latency")

    def check(self, case):
        code, text, seconds = self.results[case]
        if os.environ.get("AOD_TEST_VERBOSE"):
            print(f"== {case} ({seconds:.1f} s)\n{text}")
        self.assertEqual(code, 0, f"{case} ({seconds:.1f} s)\n{text}")
        self.assertIn("every check held", text)
        return text, seconds

    def test_start_goes_on_while_sdl_starts(self):
        self.check("start-init")

    def test_start_goes_on_while_the_bluetooth_helper_starts(self):
        self.check("start-bridge")

    def test_start_goes_on_while_sdl_looks_for_gamepads(self):
        self.check("start-list")

    def test_start_goes_on_while_a_gamepad_opens(self):
        self.check("start-open")

    def test_a_hang_is_in_the_log_while_it_lasts(self):
        self.check("hung")

    def test_a_device_change_makes_nobody_wait(self):
        self.check("hot-plug")

    def test_a_state_is_a_millisecond_or_two_old_at_most(self):
        self.check("latency")

    def test_a_dualsense_on_a_cable_plays_the_games_notes(self):
        self.check("haptics-cable")

    def test_a_dualsense_by_bluetooth_plays_the_games_notes(self):
        self.check("haptics-bluetooth")

    def test_rumble_is_handed_over(self):
        self.check("rumble")

    def test_sensors_follow_the_motion_setting(self):
        self.check("motion")

    def test_a_dropped_gamepad_keeps_its_players_place(self):
        self.check("players")

    def test_another_gamepad_of_the_model_only_stands_in(self):
        self.check("twins")

    def test_gamepads_chosen_by_hand_keep_their_players(self):
        self.check("by-hand")

    def test_steam_gamepads_are_no_nintendo_ones(self):
        self.check("family")

    def test_a_disconnect_and_a_reconnect_are_in_the_log(self):
        self.check("log")

    def test_binding_and_focus_read_the_same_state(self):
        self.check("capture")

    def test_the_exit_does_not_wait_for_a_hung_driver(self):
        _, seconds = self.check("exit-hung")
        self.assertLess(seconds, 6)

    def test_the_exit_gives_the_bluetooth_controller_back(self):
        text, _ = self.check("exit")
        self.assertIn("the Bluetooth helper was stopped", text)


if __name__ == "__main__":
    unittest.main()
