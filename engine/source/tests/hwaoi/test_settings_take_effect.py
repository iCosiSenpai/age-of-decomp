"""What a setting does, from its value to what the game's own instructions compute: CHEAT_MATERIALS and CHEAT_EXP (the factor the lifted
sites multiply with), HUD_POSITION and FOV (from a change in the menu, through the present's settings check, to the page), CAMERA_SPEED (to
the turn rate). The real cfg.c and patches.c, and the functions of resolution.c, gfx_present.c and ov_input.c as they are; no game.
The sites' words themselves are test_display_settings.py's."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402
from test_battle_clock import BASE, ROOT, lifted  # noqa: E402  (puts recomp/ and tools/ on the path)
import patches  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

MATERIALS, EXPERIENCE, ACROSS, UP = SITES = (0x132DD08, 0x11E5A80, 0x1E9D348, 0x1E9D72C)
SOURCE = r'''
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
#include "patches.c"
#include "cpu.h"
#include "simd.h"
#undef assert
#define assert(x) ((x) ? (void)0 : (fprintf(stderr, "line %d: %s\n", __LINE__, #x), exit(1)))
volatile int g_fnprof = 0;
void fnprof_hit(uint64_t a, uint64_t b, uint64_t d) { (void)a, (void)b, (void)d; }
void rt_log(const char *fmt, ...) { (void)fmt; }
void rt_fatal(const char *fmt, ...) { va_list a; va_start(a, fmt); vfprintf(stderr, fmt, a); exit(70); }
int plat_mem_commit(uint64_t at, uint64_t size) {
#ifdef _WIN32
    return VirtualAlloc((void *)(uintptr_t)at, size, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE) == (void *)(uintptr_t)at;
#else
    return mmap((void *)(uintptr_t)at, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) == (void *)(uintptr_t)at;
#endif
}
// what cfg.c asks of the platform: no file here, the settings come from the environment and cfg_set
int plat_exe_path(char *out, size_t n) { (void)out, (void)n; return 0; }
uint8_t *plat_file_read(const char *p, uint64_t *n) { (void)p, (void)n; return NULL; }
int plat_file_exists(const char *p) { (void)p; return 0; }
int64_t plat_file_size(const char *p) { (void)p; return 0; }
int plat_file_write_atomic(const char *p, const void *d, size_t n) { (void)p, (void)d, (void)n; return 0; }
void plat_mutex_lock(PlatMutex *m) { (void)m; }
void plat_mutex_unlock(PlatMutex *m) { (void)m; }
@LIFTED@

// ---- resolution.c and gfx_present.c: a changed setting reaches the page at the next present
#define FOV_MIN 70
#define FOV_MAX 140
@PRESENT@
static int applied;
static void stale(const char *why) { (void)why; }
void gfx_window_apply_settings(void) { applied++; }
@LIVE@

// ---- ov_input.c: and the camera's speed when the game reads its controller
typedef struct { int64_t sampling; uint64_t buttons; int32_t lx, ly, rx, ry; uint32_t attributes, pad; } NpadState;
enum { ATTR_CONNECTED = 1, ATTR_LEFT_CONNECTED = 8, ATTR_RIGHT_CONNECTED = 32, STYLE_FULL_KEY = 1, STYLE_JOY_DUAL = 4 };
static PlatMutex lock = PLAT_MUTEX_INIT;
static int64_t sample;
static uint32_t styles = STYLE_FULL_KEY;
static int player_of(uint32_t id) { return id ? -1 : 0; }
static uint32_t player_style(int p) { (void)p; return STYLE_FULL_KEY; }
static int player_live(int p) { return p == 0; }
int input_poll_player(int p, uint64_t *b, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) { (void)p; *b = 0, *lx = *ly = *rx = *ry = 0; return 1; }
int input_confirm_bottom(void) { return 0; }
static void guide_icons(int confirm) { (void)confirm; }
static void battle_buttons(void) {}
void frame_step_slow_test(void) {}
@INPUT@

static u128 lane(float f) { uint32_t u; memcpy(&u, &f, 4); return u; }
static float flt(u128 v) { uint32_t u = (uint32_t)v; float f; memcpy(&f, &u, 4); return f; }
static uint32_t materials(uint32_t have, uint32_t got) { Cpu c = {0}; c.x[12] = have, c.x[20] = got; f_700132dd08(&c); return (uint32_t)c.x[12]; }
static uint32_t experience(uint32_t got) { Cpu c = {0}; c.x[1] = got; f_70011e5a80(&c); return (uint32_t)c.x[1]; }
static void turned(float factor) {   // the turn rate the two stick readers keep, and the stick read that comes before them
    NpadState s;
    npad_read_state(&s, 0, STYLE_FULL_KEY);
    Cpu c = {0};
    c.v[0] = lane(2.5f), f_7001e9d348(&c), f_7001e9d72c(&c);
    assert(flt(c.v[9]) == 2.5f * factor && flt(c.v[8]) == 2.5f * factor);
}
static float hud(void) { float f; memcpy(&f, (uint8_t *)page + 0x700, 4); return f; }
static float fov(void) { float f; memcpy(&f, (uint8_t *)page + 60, 4); return f; }

int main(int argc, char **argv) {
    rt_patches_init();
    if (argc == 3) {   // the cheats, read when the game starts: what three more of a material and 100 experience become
        assert(materials(10, 0xabcd0003) == 10 + 3 * (uint32_t)atoi(argv[1]) && experience(100) == 100 * (uint32_t)atoi(argv[2]));
        return puts("settings passed"), 0;
    }
    const int edges = rt_patch_set("hwaoi_hud_edges"), view = rt_patch_set("fov");
    assert(edges >= 0 && view >= 0);
    uint32_t canvas = 2580;   // 3440x1440
    memcpy((uint8_t *)page + 0xa8, &canvas, 4);
    window_settings_live();
    assert(!rt_patch_enabled(edges) && !rt_patch_enabled(view) && !applied);
    cfg_set("TOTK_HUD_POSITION", "edges"), window_settings_live();
    assert(rt_patch_enabled(edges) && hud() == 330.0f && !rt_patch_enabled(view) && applied == 1);
    window_settings_live();
    assert(applied == 1);   // nothing changed: nothing is asked again
    cfg_set("TOTK_FOV", "120"), window_settings_live();
    assert(rt_patch_enabled(view) && fov() == 1.2f && rt_patch_enabled(edges));
    cfg_set("TOTK_FOV", "500"), window_settings_live();
    assert(fov() == 1.4f);
    cfg_set("TOTK_FOV", "100"), cfg_set("TOTK_HUD_POSITION", "middle"), window_settings_live();
    assert(!rt_patch_enabled(edges) && !rt_patch_enabled(view));
    canvas = 1920, memcpy((uint8_t *)page + 0xa8, &canvas, 4);   // 16:9: the edges are where the game has them
    cfg_set("TOTK_HUD_POSITION", "edges"), window_settings_live();
    assert(!rt_patch_enabled(edges));

    turned(1);
    cfg_set("TOTK_CAMERA_SPEED", "250"), turned(2.5f);
    cfg_set("TOTK_CAMERA_SPEED", "1000"), turned(3);   // as far as the row goes
    cfg_set("TOTK_CAMERA_SPEED", "10"), turned(.6f);
    cfg_set("TOTK_CAMERA_SPEED", "100"), turned(1);
    return puts("settings passed"), 0;
}
'''


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class SettingsTakeEffect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-settings-")
        folder = Path(cls.tmp.name)
        table = patches.load(ROOT / "recomp/patches-hwaoi196608-display.txt", [("main", BASE, 0x29a0000)])
        text = {n: (ROOT / "runtime" / n).read_text(encoding="utf-8") for n in ("resolution.c", "gfx_present.c", "ov_input.c")}
        parts = {"LIFTED": [line for at in SITES for line in lifted(table, at, [table.sites["main"][at][2]])],
                 "PRESENT": [function(text["resolution.c"], "static void res_hud_live(void)"), "static volatile int32_t fov_photo;\n" + function(text["resolution.c"], "int res_fov_set(void)"),
                             function(text["resolution.c"], "void res_fov_live(void)")],
                 "LIVE": [function(text["gfx_present.c"], "static void window_settings_live(void)")],
                 "INPUT": [function(text["ov_input.c"], f"static {n}") for n in ("int camera_pct(void)", "void camera_rate(void)", "void npad_read_state(")]}
        source = SOURCE
        for name, lines in parts.items():
            source = source.replace(f"@{name}@", "\n".join(lines))
        (folder / "fixture.c").write_text(source, encoding="utf-8")
        (folder / "patches.h").write_text(f"#define RT_PATCH_COUNT {len(table.sets)}\n#define RT_PATCH_PAGE {table.page:#x}ull\n#define RT_PATCH_SETS(X) "
                                          + " ".join(f'X({i},{n},"{env}",{on})' for i, (n, env, on) in enumerate(table.sets)) + "\n", encoding="utf-8")
        cls.exe = folder / ("fixture" + aod_toolchain.EXE)
        p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-w", "-march=x86-64-v3", "-I", str(folder), "-I", str(ROOT / "runtime"),
                            str(folder / "fixture.c"), str(ROOT / "runtime/cfg.c"), "-o", str(cls.exe), *aod_toolchain.LIBM], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_fixture(self, *args, **settings):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HWAOI_", "TOTK_", "DKB_"))}
        p = subprocess.run([str(self.exe), *args], env={**env, **{f"HWAOI_{k}": v for k, v in settings.items()}}, capture_output=True, text=True, timeout=30)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "settings passed"), f"{args} {settings}: {p.stderr}")

    def test_materials_and_experience_come_as_many_times_as_chosen(self):
        self.run_fixture("1", "1")
        for n in ("2", "5", "10"):
            self.run_fixture(n, "1", CHEAT_MATERIALS=n)
            self.run_fixture("1", n, CHEAT_EXP=n)
        self.run_fixture("10", "2", CHEAT_MATERIALS="10", CHEAT_EXP="2")
        for other in ("0", "off", "1", "on", "50", "-3"):   # nothing that is no factor of the list multiplies
            self.run_fixture("1", "1", CHEAT_MATERIALS=other, CHEAT_EXP=other)

    def test_the_hud_the_view_and_the_camera_follow_a_change_while_the_game_runs(self):
        self.run_fixture()


if __name__ == "__main__":
    unittest.main()
