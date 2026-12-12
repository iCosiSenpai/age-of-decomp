"""Which graphics card runs the game (runtime/vk_card.h, vk_device.c pick_device and vk_probe_memory).

A laptop's game started on the Intel chip beside an RTX 3050 Ti and stopped on a feature that chip does not have
(RecompLauncher report 183797, 0.4.2): the choice was a number in Vulkan's list, whose order is another one for another
program, and the features were asked for after the choice. The real code of vk_device.c and the real settings code run
here on made-up lists of cards (gpu_choice_fixture.c). No graphics card, no game.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC, DEPS = aod_toolchain.GPU_CC, aod_toolchain.GPU_DEPS / "include"

FORMAT = "shaderStorageImageReadWithoutFormat"   # what the report's Intel chip lacks
RTX, INTEL, SOFT = 2, 1, 4                       # VkPhysicalDeviceType: discrete, integrated, CPU
RTX_NAME, INTEL_NAME = "NVIDIA GeForce RTX 3050 Ti Laptop GPU", "Intel(R) UHD Graphics"


def rtx(lacks="", name=RTX_NAME, mib=4096):
    return f"{name}|{RTX}|{mib}|{lacks}"


def intel(lacks="", name=INTEL_NAME):
    return f"{name}|{INTEL}|16000|{lacks}"


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class GpuChoice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-gpu-choice-")
        folder = Path(cls.tmp.name)
        source = (ROOT / "runtime/vk_device.c").read_text(encoding="utf-8")
        start = source.index("static const char *const k_required_ext[]")
        end = source.index("typedef struct {\n    VkPhysicalDeviceFeatures2 f2;", start)
        (folder / "device.inc").write_text(source[start:end], encoding="utf-8")
        cls.exe = folder / ("fixture" + aod_toolchain.EXE)
        built = subprocess.run([str(CC), "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-bitwise-instead-of-logical",
                                "-I", str(ROOT / "runtime"), "-I", str(DEPS), "-I", str(folder),
                                str(ROOT / "runtime/cfg.c"), str(ROOT / "tests/hwaoi/gpu_choice_fixture.c"),
                                "-o", str(cls.exe)], capture_output=True, text=True)
        if built.returncode:
            raise RuntimeError(built.stdout + built.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, cards, ini="", env=None):
        """(the card in use or None, the settings file after the start, the log, (memory, dedicated) of the look before)"""
        with tempfile.TemporaryDirectory(prefix="aod-game-") as game:
            path = Path(game) / "hwaoi.ini"
            path.write_text(ini, encoding="utf-8")
            clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("HWAOI_", "TOTK_", "DKB_"))}
            ran = subprocess.run([str(self.exe), str(Path(game) / "hwaoi.exe"), *cards], env={**clean, **(env or {})},
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            lines = ran.stdout.splitlines()
            pick = next(line for line in lines if line.startswith("pick "))[5:]
            probe = next(line for line in lines if line.startswith("probe ")).split()[1:]
            if pick == "none":
                self.assertEqual(probe[0], "0", "the look before the start found a card the start does not take")
                return None, path.read_text(encoding="utf-8"), ran.stdout, None
            self.assertEqual(probe[1], cards[int(pick)].split("|")[2], "the look before the start took another card")
            self.menu = [line[5:] for line in lines if line.startswith("card ")]
            return int(pick), path.read_text(encoding="utf-8"), ran.stdout, (int(probe[1]), probe[2] == "1")

    def test_automatic_takes_a_dedicated_card_in_either_order(self):
        self.assertEqual(self.start([rtx(), intel()])[0], 0)
        self.assertEqual(self.start([intel(), rtx()])[0], 1)
        pick, _, log, probe = self.start([intel()])
        self.assertEqual((pick, probe), (0, (16000, False)))
        self.assertIn(f"vk: using gpu 0: {INTEL_NAME} (automatic)", log)

    def test_a_card_is_found_by_its_name_in_either_order(self):
        for ini, name in ((f"gpu_name = {INTEL_NAME}\n", "Intel"), (f"GPU_NAME = {RTX_NAME.lower()}\n", "NVIDIA")):
            for cards in ([rtx(), intel()], [intel(), rtx()]):
                with self.subTest(ini=ini, cards=cards):
                    pick, after, log, _ = self.start(cards, ini)
                    self.assertTrue(cards[pick].startswith(name))
                    self.assertEqual(after, ini)
                    self.assertIn("(gpu_name = ", log)

    def test_the_report_goes_on_with_the_card_that_can(self):
        """gpu_index = 1 and an Intel chip without the feature: code 70 up to 0.4.3."""
        pick, after, log, probe = self.start([rtx(), intel(FORMAT)], "[display]\ngpu_index = 1\nfov = 100\n")
        self.assertEqual((pick, probe), (0, (4096, True)))
        self.assertIn(f"vk: gpu 1 cannot run the game: it lacks the feature {FORMAT}", log)
        self.assertIn(f"vk: the chosen graphics card, {INTEL_NAME} (gpu_index = 1), cannot run the game: going on with", log)
        self.assertIn(f"vk: using gpu 0: {RTX_NAME} (automatic)", log)
        self.assertEqual(after, "[display]\nfov = 100\n", "the number of a card that cannot run the game goes")

    def test_a_chosen_name_that_cannot_run_the_game_is_kept_and_passed_over(self):
        for lacks in (FORMAT, "api", "window", "queue", "VK_EXT_external_memory_host", "depthClipControl", "synchronization2",
                      "timelineSemaphore", "drawIndirectFirstInstance"):
            with self.subTest(lacks=lacks):
                ini = f"gpu_name = {INTEL_NAME}\n"
                if lacks == "window":   # only the start can ask that: the look before it takes the card
                    cards = [rtx(), f"{INTEL_NAME}|{INTEL}|4096|{lacks}"]
                else:
                    cards = [rtx(), intel(lacks)]
                pick, after, log, _ = self.start(cards, ini)
                self.assertEqual(pick, 0)
                self.assertEqual(after, ini)
                self.assertIn("cannot run the game: it lacks ", log)
                self.assertEqual(self.menu, [f"1 {RTX_NAME} <- used", f"0 {INTEL_NAME}"])

    def test_automatic_passes_over_a_dedicated_card_that_cannot(self):
        self.assertEqual(self.start([rtx("VK_KHR_push_descriptor"), intel()])[0], 1)
        self.assertEqual(self.start([f"llvmpipe|{SOFT}|8000|", intel(), rtx(FORMAT)])[0], 1)

    def test_an_old_number_becomes_the_name(self):
        for cards, number, name in (([rtx(), intel()], 1, INTEL_NAME), ([intel(), rtx()], 1, RTX_NAME)):
            pick, after, log, _ = self.start(cards, f"; mine\n[display]\ngpu_index = {number}\nfov = 100\n")
            self.assertEqual(pick, number)
            self.assertIn(f"(gpu_index = {number})", log)
            self.assertIn(f"gpu_name = {name}\n", after)
            self.assertNotIn("gpu_index", after)
            self.assertTrue(after.startswith("; mine\n[display]\n") and "fov = 100\n" in after)
            # The next start finds the same card whatever the order is
            again = list(reversed(cards))
            pick, last, _, _ = self.start(again, after)
            self.assertTrue(again[pick].startswith(name))
            self.assertEqual(last, after)

    def test_a_number_the_launcher_reads_as_another_card_is_automatic(self):
        """Two cards that can both run the game, listed the other way round by the launcher: the number may mean either."""
        ini = "[display]\ngpu_index = 1\nfov = 100\n"
        pick, after, log, _ = self.start([rtx(), intel()], ini, {"AOD_GPU_NUMBER_NAME": RTX_NAME})
        self.assertEqual((pick, after), (0, "[display]\nfov = 100\n"))
        self.assertIn("(gpu_index = 1) is another one in the launcher's list, " + RTX_NAME, log)
        for said in (INTEL_NAME, INTEL_NAME.upper(), ""):   # the same card there, or a launcher that does not say
            pick, after, _, _ = self.start([rtx(), intel()], ini, {"AOD_GPU_NUMBER_NAME": said})
            self.assertEqual(pick, 1)
            self.assertIn(f"gpu_name = {INTEL_NAME}\n", after)
        pick, after, _, _ = self.start([rtx(), intel()], f"gpu_name = {INTEL_NAME}\n", {"AOD_GPU_NUMBER_NAME": RTX_NAME})
        self.assertEqual(pick, 1, "a name is sure whatever the launcher's list is")
        pick, _, _, _ = self.start([rtx(), intel()], "", {"HWAOI_GPU_INDEX": "1", "AOD_GPU_NUMBER_NAME": RTX_NAME})
        self.assertEqual(pick, 1, "and so is a developer's number")

    def test_a_card_that_is_gone(self):
        ini = "gpu_name = NVIDIA GeForce RTX 4090\n"   # an external card, unplugged: the choice stays for its return
        pick, after, log, _ = self.start([intel(), rtx()], ini)
        self.assertEqual((pick, after), (1, ini))
        self.assertIn("vk: the chosen graphics card (gpu_name = NVIDIA GeForce RTX 4090) is not among these", log)
        ini = "gpu_index = 2\n"
        pick, after, log, _ = self.start([intel(), rtx()], ini)
        self.assertEqual((pick, after), (1, ini))
        self.assertIn("vk: the chosen graphics card (gpu_index = 2) is not among these", log)

    def test_two_equal_cards(self):
        a, b = rtx(name="NVIDIA GeForce RTX 5070 Ti", mib=16303), rtx(name="NVIDIA GeForce RTX 5070 Ti", mib=16304)
        _, after, _, _ = self.start([a, intel(), b], "gpu_index = 2\n")
        self.assertIn("gpu_name = NVIDIA GeForce RTX 5070 Ti (2)\n", after)
        self.assertEqual(self.start([a, b], after)[0], 1)
        self.assertEqual(self.start([intel(), a], after)[0], 1)   # one of the two is left
        self.assertEqual(self.start([a, b], "gpu_name = NVIDIA GeForce RTX 5070 Ti\n")[0], 0)
        self.start([a, b])
        self.assertEqual(self.menu, ["1 NVIDIA GeForce RTX 5070 Ti <- used", "1 NVIDIA GeForce RTX 5070 Ti (2)"])

    def test_a_part_of_a_name(self):
        """What GPU_NAME took before it was the menus' setting."""
        self.assertEqual(self.start([rtx(), intel()], "gpu_name = intel\n")[0], 1)
        two = [rtx(name="AMD Radeon 780M", lacks=FORMAT), rtx(name="AMD Radeon RX 7900 XT"), intel()]
        self.assertEqual(self.start(two, "gpu_name = radeon\n")[0], 1)
        self.assertEqual(self.start([rtx(), intel(FORMAT)], "gpu_name = intel\n")[0], 0)

    def test_a_number_from_the_environment_wins_and_is_not_saved(self):
        ini = f"gpu_name = {RTX_NAME}\n"
        pick, after, _, _ = self.start([rtx(), intel()], ini, {"HWAOI_GPU_INDEX": "1"})
        self.assertEqual((pick, after), (1, ini))
        pick, after, _, _ = self.start([rtx(), intel()], "gpu_index = 0\n", {"HWAOI_GPU_NAME": "Intel"})
        self.assertEqual((pick, after), (1, "gpu_index = 0\n"))

    def test_a_value_that_is_no_number_is_automatic(self):
        for value in ("", "-1", "first", "1x"):
            with self.subTest(value=value):
                self.assertEqual(self.start([intel(), rtx()], f"gpu_index = {value}\n")[0], 1)

    def test_no_card_can_run_the_game(self):
        pick, after, log, _ = self.start([rtx("api"), intel(FORMAT)], "gpu_index = 0\n")
        self.assertIsNone(pick)
        self.assertEqual(after, "gpu_index = 0\n")
        self.assertIn("vk: gpu 0 cannot run the game: it lacks Vulkan 1.3", log)
        self.assertIn("vk: no graphics card here can run the game (see above)", log)
        self.assertIsNone(self.start([])[0])

    def test_a_long_list_is_cut_not_overrun(self):
        self.assertEqual(self.start([intel(name=f"Card {i}") for i in range(18)], "gpu_name = card 15\n")[0], 15)


if __name__ == "__main__":
    unittest.main()
