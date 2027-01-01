"""Photo mode (runtime/photo.c, GitHub #192): it takes the game's camera over where it stands, flies with the player's own controls,
and holds the game still, a picture further or running; leaving it gives everything back. What the two patch sets do in the
game is seen only there (docs/hwaoi/additions.md)."""
from pathlib import Path
import math
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "tests/hwaoi"
A, B, X, Y, L, R, ZL, ZR, UP, DOWN = (1 << i for i in (0, 1, 2, 3, 6, 7, 8, 9, 13, 15))
FULL = 32767


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file(), "a C compiler is required")
class Photo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-photo-", ignore_cleanup_errors=True)
        cls.exe = Path(cls.tmp.name) / ("photo" + aod_toolchain.EXE)
        p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                            "-march=x86-64-v3", "-I", str(ROOT / "runtime"), "-isystem", str(aod_toolchain.GPU_DEPS / "include"), str(HERE / "photo_fixture.c"), "-o", str(cls.exe),
                            *aod_toolchain.LIBM], capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.p = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (self.p.kill(), self.p.wait(), self.p.stdin.close(), self.p.stdout.close()))
        self.do("eye 1000 200 3000")
        self.do("at 1000 200 3800")   # looks along +z, 800 units away

    def do(self, command):
        self.p.stdin.write(command + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline().split()
        self.key = int(line.pop(0)) if command in ("key", "told") else None
        names = ("on", "camera", "hud", "ticks", "fov", "hints", "speed", "view")
        self.s = dict(zip(names, map(float, line[:8])))
        self.eye, self.at = [float(x) for x in line[8:11]], [float(x) for x in line[11:14]]
        return self.s

    def press(self, buttons=0, lx=0, ly=0, rx=0, ry=0, ms=16):
        return self.do(f"in {ms} {buttons:x} {lx} {ly} {rx} {ry}")

    def on(self):
        self.do("toggle")
        self.press()   # nothing held

    def test_it_starts_where_the_games_camera_is_and_gives_everything_back(self):
        s = self.do("toggle")
        self.assertEqual((s["camera"], s["hud"], s["hints"], s["ticks"]), (1, 0, 0, 0), "first it sees whether a camera is there")
        s = self.press()
        self.assertEqual((s["on"], s["camera"], s["hud"], s["hints"]), (1, 1, 1, 1))
        self.assertTrue(0 < s["ticks"] < 0.01, "the game stands still")
        self.assertEqual(self.eye, [1000, 200, 3000])
        for a, b in zip(self.at, [1000, 200, 3800]):
            self.assertAlmostEqual(a, b, delta=0.01)
        self.press()
        self.press(DOWN)
        self.assertEqual(self.s["fov"], 105)
        s = self.press(B)
        self.assertEqual((s["on"], s["camera"], s["hud"], s["ticks"], s["fov"], s["hints"]), (0, 0, 0, 0, 0, 0))

    def test_no_camera_to_take_over(self):
        self.do("at 1000 200 3000")
        self.assertEqual(self.do("toggle")["on"], 0)
        self.do("key")
        self.assertEqual((self.key, self.s["on"]), (0, 0), "F9 stays the game's")
        self.do("eye nan 0 0")
        self.assertEqual(self.do("toggle")["on"], 0)

    def test_the_site_and_the_mode_mean_the_same_words_of_the_page(self):
        """The camera at PAGE_AT, the mark 32 bytes after it: as the patch file's instructions say them."""
        text = (ROOT / "recomp/patches-hwaoi196608-display.txt").read_text(encoding="utf-8")
        words = [int(w, 16) for line in text.splitlines() if line.startswith("site aod_photo main") for w in line.split()[6:]]
        add, mark, load, store, last = words
        self.assertEqual((add & 0xffc003ff, mark & 0xffc003ff), (0x91000129, 0xf900013d), "add x9, x9, #n; str x29, [x9, #n]")
        page = (add >> 10 & 0xfff)
        source = (ROOT / "runtime/photo.c").read_text(encoding="utf-8")
        self.assertIn(f"#define PAGE_AT {page:#x} ", source)
        self.assertEqual((mark >> 10 & 0xfff) * 8, 32)
        self.assertIn("rt_patch_page() + PAGE_AT + 32)", source)
        self.assertEqual((load, store, last), (0xad400520, 0xad008660, 0x4ea1d404), "ldp q0, q1, [x9]; stp q0, q1, [x19, #16]; the original")

    def test_the_map_keeps_the_last_battles_camera(self):
        self.do("camera 0")
        self.do("toggle")
        for _ in range(20):
            s = self.press()
        self.assertEqual((s["on"], s["camera"], s["hud"], s["ticks"]), (0, 0, 0, 0))
        self.do("told")
        self.assertEqual(self.key, 1)

    def test_it_ends_when_the_camera_goes(self):
        self.on()
        self.press(A)
        self.do("camera 0")
        for _ in range(50):
            self.press()
        self.assertEqual(self.s["on"], 1, "a cut")
        for _ in range(20):
            self.press()
        self.assertEqual((self.s["on"], self.s["hud"], self.s["ticks"]), (0, 0, 0))

    def test_f9(self):
        self.do("bound 1")
        self.do("key")
        self.assertEqual((self.key, self.s["on"]), (0, 0), "the player's own binding")
        self.do("bound 0")
        self.do("menu 1")
        self.do("key")
        self.assertEqual((self.key, self.s["on"]), (0, 0))
        self.do("menu 0")
        self.do("key")
        self.assertEqual((self.key, self.s["on"]), (1, 1))
        self.do("key")
        self.assertEqual((self.key, self.s["on"]), (1, 0))

    def test_it_flies_where_it_looks(self):
        self.on()
        for _ in range(60):
            self.press(ly=FULL)
        self.assertAlmostEqual(self.eye[2], 3000 + 900 * 0.96, delta=1)
        self.assertAlmostEqual(self.eye[0], 1000, delta=0.01)
        here = self.eye[:]
        for _ in range(60):
            self.press(lx=FULL)
        self.assertAlmostEqual(self.eye[2], here[2], delta=0.1)
        self.assertLess(self.eye[0], here[0] - 800, "right of +z, with y up, is -x")
        for _ in range(60):
            self.press(ZR)
        self.assertAlmostEqual(self.eye[1], 200 + 900 * 0.96, delta=1)
        self.assertEqual(self.press()["on"], 1)
        here = self.eye[:]
        for _ in range(10):
            self.press(lx=3000, ly=-3000, rx=3000, ry=3000)
        self.assertEqual(self.eye, here, "a stick at rest is never quite at rest")

    def test_it_looks_around(self):
        self.on()
        for _ in range(60):
            self.press(rx=FULL)
        d = [b - a for a, b in zip(self.eye, self.at)]
        self.assertLess(d[0], -400, "to the right")
        self.assertAlmostEqual(math.hypot(*d), 800, delta=0.1)
        for _ in range(400):
            self.press(ry=FULL)
        d = [b - a for a, b in zip(self.eye, self.at)]
        self.assertTrue(795 < d[1] < 799.9, "straight up is as far as it goes")

    def test_still_a_picture_on_and_running(self):
        self.on()
        still = self.s["ticks"]
        self.assertEqual(self.press(X)["ticks"], 1)
        seen = [self.press(X)["ticks"] for _ in range(4)]
        self.assertEqual(seen[-1], still)
        self.assertLessEqual(seen.count(1), 1, "held, it is still one picture")
        self.press()
        self.assertEqual(self.press(A)["ticks"], 0, "runs")
        self.press()
        self.assertEqual(self.press(X)["ticks"], 0, "nothing to step")
        self.press()
        self.assertEqual(self.press(A)["ticks"], still)

    def test_the_button_that_goes_back_in_the_menus_leaves(self):
        self.do("confirm 1")
        self.on()
        self.assertEqual(self.press(B)["ticks"], 0, "the bottom button: it runs")
        self.press()
        self.assertEqual(self.press(A)["on"], 0)

    def test_speed_view_and_hints(self):
        self.on()
        self.assertGreater(self.press(R)["speed"], 100)
        self.press()
        self.press(L)
        self.press()
        self.assertLess(self.press(L)["speed"], 100)
        self.press()
        for _ in range(200):
            self.press(UP)
        self.assertEqual((self.s["view"], self.s["fov"]), (20, 20), "held, it goes on to its end")
        self.press()
        self.assertEqual(self.press(Y)["hints"], 0)
        self.press()
        self.assertEqual(self.press(Y)["hints"], 1)

    def test_it_starts_with_the_players_field_of_view(self):
        self.do("fov 120")
        self.on()
        self.assertEqual((self.s["view"], self.s["fov"]), (120, 0), "what is on the screen, and nothing of its own yet")
        self.assertEqual(self.press(UP)["fov"], 115)
        self.press()
        self.assertEqual(self.press(B)["fov"], 0, "the setting again")

    def test_the_press_that_opened_it_does_nothing_in_it(self):
        self.do("toggle")
        s = self.press(A)
        self.assertEqual(s["on"], 1)
        self.assertGreater(s["ticks"], 0)
        self.press()
        self.assertEqual(self.press(A)["ticks"], 0)

    def test_a_second_question_in_the_same_update_counts_once(self):
        self.on()
        self.press(ly=FULL)
        here = self.eye[:]
        self.press(ly=FULL, ms=0)
        self.assertEqual(self.eye, here)


if __name__ == "__main__":
    unittest.main()
