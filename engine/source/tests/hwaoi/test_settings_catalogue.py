"""The launcher's settings (apps/launcher/src/lib/settings/catalog.json, from which the manifest and docs/SETTINGS.md are made) against the game's own
table (runtime/cfg.c metas[], sections[]) and its menu: a default, a restart mark, a section or a value that only one of the two knows,
and a row the launcher locks by setting it in the environment."""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT.parents[1] / "apps/launcher"


def this_game(text):
    """The C text without comments and without the other branch of #if RT_TARGET_HWAOI."""
    out, keep = [], [True]
    for line in text.splitlines():
        word = line.split()
        if word and word[0].startswith("#if"):
            keep.append("RT_TARGET_HWAOI" not in line or "!" not in line)
        elif word and word[0] == "#else":
            keep[-1] = not keep[-1]
        elif word and word[0] == "#endif":
            keep.pop()
        elif all(keep):
            out.append(re.sub(r"(^|\s)//.*", "", line))
    return "\n".join(out)


class SettingsCatalogue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = this_game((ROOT / "runtime/cfg.c").read_text(encoding="utf-8"))
        rows = text.split("static const CfgMeta metas[] = {")[1].split("\n};")[0]
        cls.table = {k: (default, None if values == "NULL" else values.strip('"'), live == "LIVE") for k, default, values, live in
                     re.findall(r'\{"(\w+)",\s*"([^"]*)",\s*(NULL|"[^"]*"),\s*(LIVE|RESTART)\}', rows)}
        assert len(cls.table) == rows.count('{"'), "a row of metas[] this test cannot read"
        cls.sections = dict(re.findall(r'\{"(\w+)", "([a-z ]+)"\}', text.split("sections[] = {")[1].split("\n};")[0]))
        cls.settings = {s["key"].upper(): s for s in json.loads((LAUNCHER / "src/lib/settings/catalog.json").read_text(encoding="utf-8"))["settings"]}
        cls.menu = this_game("".join((ROOT / "runtime/ui" / n).read_text(encoding="utf-8") for n in ("menu.cpp", "binds_page.cpp")))

    def test_every_setting_of_the_launcher_is_the_games(self):
        for key, s in self.settings.items():
            with self.subTest(key):
                self.assertIn(key, self.table)
                default, values, live = self.table[key]
                self.assertEqual(s["default"], default, "the default")
                self.assertEqual(bool(s.get("restart")), not live, "whether it waits for a restart")
                self.assertEqual(s["section"], self.sections.get(key), "the section it is written to")
                for choice in s.get("choices", []) if values else []:
                    if choice["value"]:   # "": unset
                        self.assertIn(choice["value"], values.split("|"))
                if s["kind"] == "slider":
                    low, high = map(float, values.split(".."))
                    self.assertTrue(low <= s["min"] < s["max"] <= high, f"{s['min']} to {s['max']} in {values}")

    def test_the_menus_sliders_stay_within_the_table(self):
        sliders = re.findall(r'opt_slider\("TOTK_(\w+)", \w+, ([-\d.]+)f?, ([-\d.]+)f?,', self.menu)
        sliders += re.findall(r'\{"TOTK_(COLOR_\w+)", \w+, \w+, ([-\d.]+)f?, ([-\d.]+)f?,', self.menu)
        self.assertGreaterEqual(len(sliders), 16)
        for key, low, high in sliders:
            with self.subTest(key):
                least, most = map(float, self.table[key][1].split(".."))
                self.assertTrue(least <= float(low) < float(high) <= most)

    def test_a_row_without_a_default_has_an_automatic_choice(self):
        """An on/off row cannot show "the driver decides", nor go back to it."""
        for key in re.findall(r'opt_toggle\("TOTK_(\w+)"', self.menu):
            self.assertNotEqual(self.table[key][0], "", key)

    def test_the_launcher_fixes_no_row_of_the_menu(self):
        """A variable in the environment greys the row out for good (HWAOI_TRACE up to 0.3.7, HWAOI_PIPE_SKIP up to 0.4.9). Meant: full screen in
        Big Picture, and the name of the graphics card for a game built before it knew names."""
        start = (LAUNCHER / "src-tauri/src/game.rs").read_text(encoding="utf-8").split("#[cfg(test)]")[0]
        shown = set(re.findall(r'"TOTK_(\w+)"', self.menu))
        fixed = set(re.findall(r'\("HWAOI_(\w+)"', start)) & shown
        self.assertEqual(fixed - {"FULLSCREEN", "GPU_NAME"}, set())


if __name__ == "__main__":
    unittest.main()
