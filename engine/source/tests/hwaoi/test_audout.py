"""Actual AudioOut adapter with deterministic synthetic clocks/SDL/kernel mocks.

No audio device, guest executable, ROM or firmware is used by this fixture.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402


ROOT = Path(__file__).resolve().parents[2]
CLANG = aod_toolchain.CLANG
# SDL3 headers: HWAOI_SDL_INCLUDE, else the Age of Decomp toolchain beside this checkout
# (<project>/engine/source -> <project>/.cache/toolchain/windows/deps/include), else the older layout.
SDL_CANDIDATES = [Path(p) for p in (os.environ.get("HWAOI_SDL_INCLUDE"),) if p] + [
    ROOT.parent.parent / ".cache" / "toolchain" / "windows" / "deps" / "include",
    aod_toolchain.DEPS / "include"]
SDL_INCLUDE = next((p for p in SDL_CANDIDATES if (p / "SDL3/SDL.h").is_file()), SDL_CANDIDATES[-1])


@unittest.skipUnless(os.name == "nt" and CLANG.is_file()
                     and (SDL_INCLUDE / "SDL3/SDL.h").is_file(),
                     "Windows Clang and existing SDL3 headers required")
class AudioOutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="audout-fixture-")
        cls.executable = Path(cls.temporary.name) / "audout-fixture.exe"
        command = [str(CLANG), "-std=gnu11", "-O1", "-flto", "-march=x86-64-v3",
                   "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections",
                   "-Wl,--exclude-all-symbols", "-DSDL_STATIC_LIB", "-DSDL_MAIN_HANDLED",
                   "-I", str(ROOT / "runtime"), "-I", str(SDL_INCLUDE),
                   str(ROOT / "tests/hwaoi/audout_fixture.c"), "-o", str(cls.executable)]
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=60)
        if result.returncode:
            cls.temporary.cleanup()
            raise AssertionError(result.stdout + result.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def run_case(self, *name):
        result = subprocess.run([str(self.executable), *name], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("check passed", result.stdout)

    def test_manager_protocol_and_legacy_auto_select_buffers(self):
        self.run_case("manager")

    def test_null_playback_accumulates_fractional_frames(self):
        self.run_case("fractional")

    def test_stopped_buffers_do_not_complete_and_resume_keeps_progress(self):
        self.run_case("pause")

    def test_buffer_offsets_snapshot_and_input_byte_consumption(self):
        self.run_case("snapshot")

    def test_buffers_return_within_the_device_lead(self):
        self.run_case("lead")

    def test_device_rate_is_converted_to_guest_stream_rate(self):
        self.run_case("device-rate")

    def test_invalid_buffer_ranges_alignment_and_duplicates_rejected(self):
        self.run_case("invalid")

    def test_queue_capacity_includes_uncollected_releases(self):
        self.run_case("capacity")

    def test_fifo_releases_event_and_partial_c_buffer_draining(self):
        self.run_case("fifo")

    def test_event_copy_handle_ownership_survives_session_close(self):
        self.run_case("event-life")

    def test_flush_volume_and_command_failure_paths(self):
        self.run_case("controls")

    def test_player_volume_and_background_mute_scale_the_game_volume(self):
        self.run_case("player-volume")

    def test_audio_latency_sets_the_device_period(self):
        self.run_case("latency")

    def test_five_one_is_mixed_to_stereo_for_a_stereo_device(self):
        self.run_case("downmix")

    def test_a_device_that_appears_after_the_start_plays(self):   # up to 0.4.5: silent until the game was closed
        self.run_case("late-stereo")
        self.run_case("late-surround")

    def test_no_device_is_taken_that_nobody_wants(self):
        self.run_case("late-unwanted")

    def test_the_lead_follows_what_the_system_takes_at_once(self):   # GitHub #193: PipeWire's block, not SDL's
        for block in (480, 1024, 2048):
            with self.subTest(block=block):
                self.run_case(f"burst-{block}")

    def test_the_log_says_when_the_game_was_late_with_its_sound(self):   # GitHub #193
        self.run_case("summary")

    def test_the_game_never_gets_more_buffers_than_it_has_sound_for(self):   # GitHub #193, still with 0.4.9: 12 to 106 holes a second
        for case in ("480 480 2 0", "480 1024 2 0", "480 2048 2 0", "960 1024 2 0", "1920 1024 2 0", "480 1024 4 25", "480 480 4 25"):
            with self.subTest(case=case):
                self.run_case("ring", *case.split())

    def test_holes_in_the_games_sound_are_counted(self):
        self.run_case("holes")

    def test_the_chosen_output_plays_and_the_systems_while_it_is_gone(self):
        self.run_case("chosen-device")

    def test_headphones_after_a_receiver_get_the_stereo_mix(self):
        self.run_case("other-device")


if __name__ == "__main__":
    unittest.main()
