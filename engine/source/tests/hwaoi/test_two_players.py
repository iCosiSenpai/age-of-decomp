"""Two players chosen with one device (runtime/ov_input.c): the game says nothing, so a notice does; and input.c hears
how many players the game has, so that a dropped gamepad keeps its place while there are two. The real functions, no
game."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
sys.path.insert(0, str(ROOT / "tests"))
import aod_toolchain  # noqa: E402
from nvn2_compute_c0_test import function  # noqa: E402

CC = aod_toolchain.GPU_CC
HEAD = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef struct { uint64_t x[8]; } Cpu;
typedef struct { int8_t players; uint8_t pad[3]; uint32_t selected; } ControllerSupportResult;
enum { INPUT_PLAYERS = 2, STYLE_HANDHELD = 2 };
typedef enum { UI_MENU_NOTICE_PLAYER2 = 7, UI_MENU_NOTICE_PLAYER2_HOW } UiTextId;
static uint32_t styles = 1, disconnected_ids = 3;
static int second, notices, game_has = 1;
static void *arg_p(Cpu *c, int i) { return (void *)(uintptr_t)c->x[i]; }
static uint64_t arg_x(Cpu *c, int i) { return c->x[i]; }
static void ret_x(Cpu *c, uint64_t v) { c->x[0] = v; }
static uint32_t player_id(int p) { return (uint32_t)p; }
static uint32_t id_bit(uint32_t id) { return 1u << id; }
static int input_player_connected(int p) { return p == 0 || second; }
__attribute__((unused)) static void input_game_players(int n) { game_has = n; }
static int step_has = -1;
static void frame_step_players(int n) { step_has = n; }
__attribute__((unused)) static void menu_notice(UiTextId head, UiTextId text, unsigned seconds) {
    assert(head == UI_MENU_NOTICE_PLAYER2 && text == UI_MENU_NOTICE_PLAYER2_HOW && seconds >= 8);
    notices++;
}
static void rt_log(const char *fmt, ...) { (void)fmt; }
'''
MAIN = r'''
static int ask(int min, int max) {
    uint8_t arg[8] = {(uint8_t)min, (uint8_t)max};
    ControllerSupportResult out = {0};
    Cpu c = {{(uint64_t)(uintptr_t)&out, (uint64_t)(uintptr_t)arg}};
    ov_controller_support(&c);
    assert(c.x[0] == 0);
    return out.players;
}
static void style(uint32_t s) { Cpu c = {{s}}; ov_supported_styles(&c); }
int main(void) {
    style(7);
    assert(ask(1, 1) == 1 && !notices && game_has == 1);
    style(0x1d);                                      // the game's two-player choice: styles, then the applet
    assert(ask(2, 2) == 1 && notices == 1 && game_has == 1 && step_has == 1);
    style(7);
    second = 1, style(0x1d);
    assert(ask(2, 2) == 2 && notices == 1 && game_has == 2 && step_has == 2);
    style(0x1d);
    assert(game_has == 2);
    style(7);                                         // back to one player
    assert(game_has == 1 && step_has == 1);
    puts("two players checks passed");
    return 0;
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class TwoPlayers(unittest.TestCase):
    def test_a_missing_second_device_is_said_and_the_count_reaches_the_input(self):
        source = (ROOT / "runtime/ov_input.c").read_text(encoding="utf-8")
        body = "\n".join(function(source, "static void " + name + "(")
                         for name in ("game_has_players", "ov_supported_styles", "ov_controller_support"))
        with tempfile.TemporaryDirectory(prefix="aod-two-players-") as temp:
            code, exe = Path(temp) / "fixture.c", Path(temp) / ("fixture" + aod_toolchain.EXE)
            code.write_text(HEAD + body + MAIN, encoding="utf-8")
            build = subprocess.run([str(CC), "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(code), "-o", str(exe)],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
