"""The window title's note (gfx_window_note, GitHub #71): every language's text fits the note and title buffers whole.

Round 8 of the 2026-12-03 audit: the Russian note was cut at the 192-byte note buffer, in the middle of what to press.
snprintf cuts silently, so this checks the sizes in both window back ends against the texts in runtime/ui_text.c.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
NOTES = ("UI_MENU_NOT_OPENED", "UI_MENU_CLOSED_UNDRAWN",
         "UI_MENU_BLACK_TRANSLATOR", "UI_MENU_BLACK_PIPELINES", "UI_MENU_BLACK_MEMORY", "UI_MENU_BLACK")   # vk_backend.c


def c_string(body):
    """The bytes of a C string literal's body (only the escapes the texts use)."""
    return body.replace('\\"', '"').replace("\\\\", "\\").encode("utf-8")


class WindowNote(unittest.TestCase):
    def test_every_note_fits_the_buffers(self):
        text = (RUNTIME / "ui_text.c").read_text(encoding="utf-8")
        title = re.search(r'#define RT_GAME_TITLE "([^"]*)"', (RUNTIME / "game_target.h").read_text(encoding="utf-8"))
        self.assertIsNotNone(title)
        for name in NOTES:
            found = re.findall(r"\[" + name + r'\] = "((?:[^"\\]|\\.)*)"', text)
            self.assertEqual(len(found), 4, f"{name}: one text in each of en, it, ru and zh")
            for back_end in ("gfx_window_win.c", "gfx_window_sdl.c"):
                src = (RUNTIME / back_end).read_text(encoding="utf-8")
                note_size = int(re.search(r"static char g_note\[(\d+)\];", src)[1])
                title_size = int(re.search(r"char title\[(\d+)\];", src)[1])
                for body in found:
                    note = c_string(body)
                    with self.subTest(back_end=back_end, note=body[:40]):
                        self.assertLess(len(note), note_size, "the note is cut in g_note")
                        # "<game> - <note>" and its terminator
                        self.assertLess(len(title[1]) + 3 + len(note), title_size, "the title is cut")
                wide = re.search(r"wchar_t w\[(\d+)\];", src)
                if wide:   # the UTF-16 copy holds as many units as the UTF-8 title has bytes at most
                    self.assertGreaterEqual(int(wide[1]), title_size)


if __name__ == "__main__":
    unittest.main()
