"""The in-game menu's behaviour, without a GPU: the real menu.cpp, option_rows.cpp, binds_page.cpp, cfg.c and input_map.c, driven by
tests/menu_headless.cpp (its commands are there). Every test is a way a setting was lost or a player was stuck (the twelfth audit)."""
import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ["tests/menu_headless.cpp", "tests/menu_preview_stubs.cpp", "runtime/ui/menu.cpp", "runtime/ui/option_rows.cpp",
           "runtime/ui/binds_page.cpp", "runtime/ui_text.c", "runtime/cfg.c", "runtime/input_map.c", "runtime/platform/common.c",
           "runtime/platform/" + aod_toolchain.PLATFORM_C,
           *(f"runtime/third_party/imgui/{n}.cpp" for n in ("imgui", "imgui_draw", "imgui_tables", "imgui_widgets"))]
UNBOUND = "key:default"   # a bind_ line that names no gamepad button


def has_embed():
    """menu.cpp holds its fonts with #embed: clang 19 or later."""
    if not aod_toolchain.GPU_CXX.is_file() or not (aod_toolchain.GPU_DEPS / "include/vulkan/vulkan.h").is_file():
        return False
    return subprocess.run([str(aod_toolchain.GPU_CXX), "-std=c++20", "-fsyntax-only", "-x", "c++", "-"], capture_output=True, text=True,
                          input="#ifndef __has_embed\n#error no\n#endif\n").returncode == 0


@unittest.skipUnless(has_embed(), "clang++ 19 or later and the Vulkan headers required")
class MenuHeadless(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-menu-")
        cls.folder = folder = Path(cls.tmp.name)
        common = ["-O1", "-w", "-fno-strict-aliasing", "-march=x86-64-v3", *aod_toolchain.platform_include(folder),
                  "-I", str(ROOT / "runtime"), "-I", str(ROOT / "runtime/third_party/imgui"), "-I", str(aod_toolchain.GPU_DEPS / "include")]

        def compile_one(item):
            number, source = item
            out, cxx = folder / f"{number}.o", source.endswith(".cpp")
            p = subprocess.run([str(aod_toolchain.GPU_CXX if cxx else aod_toolchain.GPU_CC), *common, "-std=c++20" if cxx else "-std=gnu11",
                                "-c", str(ROOT / source), "-o", str(out)], capture_output=True, text=True)
            assert p.returncode == 0, p.stderr
            return str(out)
        with concurrent.futures.ThreadPoolExecutor(max(2, (os.cpu_count() or 4) // 4)) as pool:
            objects = list(pool.map(compile_one, enumerate(SOURCES)))
        cls.exe = folder / ("menu" + aod_toolchain.EXE)
        libs = [*aod_toolchain.PLATFORM_LIBS, "-luser32", "-lgdi32", "-lole32", "-static"] if os.name == "nt" else aod_toolchain.PLATFORM_LIBS
        p = subprocess.run([str(aod_toolchain.GPU_CXX), *objects, "-o", str(cls.exe), *libs], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def menu(self, ini, *commands, env=None):
        """The printed lines: {KEY: value} and the states in order, with the log and the file as it is afterwards."""
        (self.folder / "hwaoi.ini").write_text(ini, encoding="utf-8")
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("HWAOI_", "TOTK_", "DKB_", "AOD_PREVIEW", "MENU_PREVIEW"))}
        p = subprocess.run([str(self.exe), *commands], env={**clean, **(env or {})}, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        values, states = {}, []
        for line in p.stdout.splitlines():
            if line.startswith("open="):
                states.append({k: int(v) for k, v in (word.split("=") for word in line.split())})
            else:
                key, value = line.split("=", 1)
                values[key] = value
        return values, states, p.stderr, (self.folder / "hwaoi.ini").read_text(encoding="utf-8")

    def test_photo_mode_from_the_menu(self):
        """Its row closes the menu and starts the mode; where there is no camera to take over it is greyed and does nothing."""
        for battle in "10":
            values, states, *_ = self.menu("", "toggle", "tab=1", "focus=##photo", "key=Enter", "photo", "state",
                                           env={"AOD_PREVIEW_PHOTO": battle})
            self.assertEqual((values["photo"], states[0]["open"]), (battle, int(battle == "0")))

    def test_a_colour_profile_of_the_launcher_is_what_the_sliders_start_from(self):
        """The launcher writes the profile's name alone. Before, one step on Contrast went from Vivid's 115 and 135 to 105 and 100."""
        names = [f"COLOR_{n}" for n in ("PRESET", "BRIGHTNESS", "CONTRAST", "SATURATION", "GAMMA")]
        get = [f"get={n}" for n in names]
        values, *_ = self.menu("[display]\ncolor_preset = vivid\n", "toggle", "focus=COLOR_CONTRAST", "key=RightArrow", *get)
        self.assertEqual([values[n] for n in names], ["custom", "0", "120", "135", "0.95"])
        # the player's own values from an earlier Custom stay in the file while a profile is only looked at
        ini = "[display]\ncolor_preset = clarity\ncolor_contrast = 130\n"
        self.assertEqual(self.menu(ini, "toggle", "focus=COLOR_CONTRAST", "toggle")[3], ini)
        # and with Custom they are what the sliders show; from a value between two steps to the next step, not past it
        for press, want in (("RightArrow", "105"), ("LeftArrow", "100")):
            values, *_ = self.menu("[display]\ncolor_preset = custom\ncolor_contrast = 103\n", "toggle", "focus=COLOR_CONTRAST", f"key={press}", *get)
            self.assertEqual([values[n] for n in names], ["custom", "-", want, "-", "-"])

    def test_a_choice_the_driver_makes_can_be_had_back(self):
        """The pipeline library: unset is the driver's choice. Before, off and on again forced it on."""
        enter = ["key=Enter"]
        for presses, want in ((1, ("0", 1)), (2, ("1", 1)), (3, ("-", 0))):
            values, states, *_ = self.menu("", "toggle", "tab=5", "focus=GPL", *enter * presses, "get=GPL", "state")
            self.assertEqual((values["GPL"], states[0]["restart"]), want, f"{presses} presses")

    def test_which_draws_are_skipped_can_be_chosen(self):
        """Up to 0.4.9 the environment fixed it in every start."""
        values, states, *_ = self.menu("", "toggle", "tab=5", "focus=PIPE_SKIP", "key=RightArrow", "get=PIPE_SKIP", "key=LeftArrow", "state")
        self.assertEqual(values["PIPE_SKIP"], "any")
        self.assertEqual(states[0]["restart"], 0, "back at the default, strict")

    def test_the_sound_output_is_kept_by_its_name(self):
        """Jay, Discord 2026-12-25: the game went from the headphones to the speakers by itself."""
        at = ["toggle", "tab=2", "focus=AUDIO_DEVICE"]
        for presses, want in ((1, "Speakers (Realtek(R) Audio)"), (2, "Headphones (Wireless Headset)")):
            values, states, _, ini = self.menu("[audio]\nvolume = 90\n", *at, *["key=RightArrow"] * presses, "get=AUDIO_DEVICE", "state", "toggle")
            self.assertEqual((values["AUDIO_DEVICE"], states[0]["restart"]), (want, 0))
            self.assertIn(f"[audio]\nvolume = 90\naudio_device = {want}\n", ini)
        # one that is not connected stays chosen until the player takes another
        ini = "[audio]\naudio_device = Anna's [blue] earphones; 2 = L+R\n"
        values, _, _, after = self.menu(ini, *at, "get=AUDIO_DEVICE", "toggle")
        self.assertEqual((values["AUDIO_DEVICE"], after), ("Anna's [blue] earphones; 2 = L+R", ini))
        _, _, _, after = self.menu("[audio]\naudio_device = Speakers (Realtek(R) Audio)\n", *at, "key=LeftArrow", "toggle")
        self.assertNotIn("Realtek", after)   # back to Automatic

    def test_a_cell_that_waits_ends_with_the_menu(self):
        wait = ["toggle", "tab=3", "focus=BIND_A#2", "key=Enter", "state"]
        # F1 closes the menu under it: opening again waits for nothing
        _, states, *_ = self.menu("", *wait, "toggle", "state", "toggle", "state")
        self.assertEqual([s["waits"] for s in states], [1, 0, 0])
        # three frames that cannot be drawn do too, and the menu comes back on its first page: the other pages must be there
        _, states, *_ = self.menu("", *wait, "undrawn=3", "state", "toggle", "state", "key=E", "state", "key=Escape", "state")
        self.assertEqual([(s["open"], s["tab"], s["waits"]) for s in states], [(1, 3, 1), (0, 3, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])

    def test_a_controller_alone_cannot_lose_the_buttons_the_menus_need(self):
        """X on a cell clears it. Before, X on A's own left no way to confirm, here and in the game, and none to bind it again."""
        for name in ("A", "B", "PLUS", "MINUS"):
            values, states, _, ini = self.menu("", "toggle", "tab=3", f"focus=BIND_{name}#2", "pad=north", f"get=BIND_{name}", "toggle")
            self.assertEqual((values[f"BIND_{name}"], ini), ("-", ""), name)
        # another cell clears as before, and so does player 2's, who does not steer the menus
        values, *_ = self.menu("", "toggle", "tab=3", "focus=BIND_L#2", "pad=north", "get=BIND_L")
        self.assertEqual(values["BIND_L"], UNBOUND)
        values, *_ = self.menu("[input]\nbinds_player = 2\n", "toggle", "tab=3", "focus=P2_BIND_A#2", "pad=north", "get=P2_BIND_A")
        self.assertEqual(values["P2_BIND_A"], UNBOUND)
        # nor by giving the button away: Open menu has none to give back for it. A free one it takes, and Plus can go then
        values, *_ = self.menu("", "toggle", "tab=3", "focus=BIND_MENU#2", "key=Enter", "press=east", "get=BIND_MENU", "get=BIND_A")
        self.assertEqual(values, {"BIND_MENU": "-", "BIND_A": "-"})
        values, *_ = self.menu("", "toggle", "tab=3", "focus=BIND_MENU#2", "key=Enter", "press=lstick", "focus=BIND_PLUS#2", "pad=north",
                               "get=BIND_MENU", "get=BIND_PLUS")
        self.assertIn("pad:lstick", values["BIND_MENU"])
        self.assertEqual(values["BIND_PLUS"], UNBOUND)
        # two needed buttons that change places are fine
        values, *_ = self.menu("", "toggle", "tab=3", "focus=BIND_A#2", "key=Enter", "press=south", "get=BIND_A", "get=BIND_B")
        self.assertIn("pad:south", values["BIND_A"])
        self.assertIn("pad:east", values["BIND_B"])

    def test_a_file_without_a_confirm_button_can_be_put_right_with_the_controller(self):
        _, states, *_ = self.menu(f"[input]\nbind_a = {UNBOUND}\n", "toggle", "tab=3", "focus=BIND_A#2", "pad=east", "state")
        self.assertEqual(states[0]["waits"], 1, "the right button confirms in this menu while nothing else does")

    def test_the_game_language_keeps_the_country(self):
        for code in ("en-GB", "fr-CA", "es-419", "pt", "pt-BR", "zh-Hant"):
            values, *_ = self.menu(f"[language]\nlang = {code}\n", "toggle", "tab=1", "focus=LANG", "key=RightArrow", "key=LeftArrow", "get=LANG")
            self.assertEqual(values["LANG"], code)

    def test_resetting_everything_says_what_it_does(self):
        """Its description: also the settings only the launcher shows, but not the buttons bound in Controls."""
        keys = ("VOLUME", "CHEAT_HEALTH", "BIND_L", "BATTLE_B")
        values, *_ = self.menu("[audio]\nvolume = 40\n[cheats]\ncheat_health = 1\n[input]\nbind_l = pad:r\nbattle_b = r\n", "toggle", "tab=5",
                               "focus=##reset", "key=Enter", "frames=4", "key=RightArrow", "key=Enter", *(f"get={k}" for k in keys))
        self.assertEqual([values[k] for k in keys], ["-", "-", "pad:r", "-"])

    def test_every_page_has_room_for_its_texts(self):
        """The menu logs a text it had to cut. Every page in its four languages, in a small window (also on a
        screen at 200 %) and a large one."""
        walk = ["frames=4", "key=E"] * 6
        for lang in ("en", "ru", "it", "zh-Hans"):
            for pads in ("xbox", "pro2,ps5"):
                with self.subTest(lang=lang, pads=pads):
                    *_, log, _ = self.menu(f"[language]\nmenu_lang = {lang}\n", "toggle", *walk, "dpi=192", *walk, "size=2560x1440", *walk,
                                           env={"AOD_PREVIEW_PADS": pads, "MENU_PREVIEW_FG": "2"})
                    bad = [line for line in log.splitlines() if " cut" in line or "overlap" in line or "run under" in line]
                    self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
