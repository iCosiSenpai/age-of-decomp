"""CPU fixture for mailbox pictures on the monitor's refreshes (GitHub #154, runtime/present_align.h).

A player found 60 FPS on a 60 Hz monitor uneven with "Fast" (mailbox) in cutscenes and while walking, and smooth with
V-Sync (FIFO). With mailbox the compositor shows the window's latest picture at each refresh; the game's pacer counted
its frames by its own clock, and each picture went out as soon as it was made, so two pictures could come in one refresh
(the first never shown) and the next refresh showed the old one again. The pacer's pace() and the lines of
nvnQueuePresentTexture that put a slot on the refreshes are extracted from production source and run in a model of the
game's loop (two images, a frame's work of 2 to 12 ms drawn at random) and of the compositor (a picture is shown from the
first refresh it arrived before; a later one in the same refresh replaces it). Checked, at 60 Hz, 59.94 Hz and 120 Hz
with refresh phases all over the period: every picture made in time is shown, and for the same number of refreshes;
one made too late is still shown, at the next refresh, with the back end's hold (TOTK_PRESENT_HOLD) on or off. Without the alignment (up to 0.4.6) pictures made in
time are replaced unseen, and the check fails. A game that cannot keep up (about 50 FPS) gets as many pictures shown as without it. Also which frame
limits and refresh rates are aligned at all. No GPU or game is needed.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler is
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402


def between(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


def source(aligned=True):
    o = (ROOT / "runtime/nvn_api_obj.c").read_text(encoding="utf-8")
    pace = function(o, "static uint64_t pace(")
    lines = between(o, "    uint64_t grid = align_grid(period, &vblank, &refresh), n = grid;", "    static volatile int32_t told")
    at = re.search(r"gfx_backend\(\)->present\(t, o->crop, (.*)\);", o).group(1)   # the time the back end may hold to
    return r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "present_align.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
''' + pace + r'''
typedef struct { uint64_t pace; } Win;
static int ALIGNED = ''' + ("1" if aligned else "0") + r''';
static int OVER;                       // every frame's work 14 to 24 ms: about 50 FPS, frames late all the time
static int HOLD;                       // TOTK_PRESENT_HOLD on (vk_backend.c present_hold): every present waits for its time
static uint64_t R, V0, kern_now;       // the monitor's refresh, one of its vblanks; the time of the present call
static uint64_t last_vblank(uint64_t now) {return V0 + (now - V0) / R * R;}   // what the compositor tells
static uint64_t align_grid(uint64_t period, uint64_t *vblank, uint64_t *refresh) {
 if (!ALIGNED) return 0;
 *vblank = last_vblank(kern_now), *refresh = R;
 return align_refreshes(period, R);
}
// nvnQueuePresentTexture's slot: production lines; returns the time the host present waits for (0: none), as the back
// end does it: vk_be_present holds when present_hold() or nvn_present_aligned()
static uint64_t present_slot(Win *o, uint64_t now, uint64_t period_in, uint64_t *free_out) {
 uint64_t period = period_in, vblank = 0, refresh = 0;
 kern_now = now;
''' + lines + r'''
 *free_out = free_at;
 uint64_t at = ''' + at + r''';
 return n || HOLD ? at : 0;
}
static uint32_t seed = 0x1357;
static uint32_t rnd(uint32_t n) {seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;return seed%n;}
#define FRAMES 3000
static uint64_t shown[FRAMES + 2];
static uint8_t late[FRAMES + 2];
// One run: frames at `period` on a monitor of refresh `refresh`; a picture is shown from the first refresh it arrived
// 500 us before. Returns the pictures replaced unseen, late ones too (a late picture goes out at once and is shown at
// the next refresh); *uneven: shown pictures that did not stay for the same number of refreshes as the others, next to
// no late one.
static int run(uint64_t period, uint64_t refresh, uint64_t phase, int late_every, int *uneven) {
 R = refresh, V0 = 1000000000ull + phase;
 Win o = {0};
 uint64_t avail[2] = {0, 0}, t = 2000000000ull, n_expect = align_refreshes(period, refresh);
 for (int k = 1; k <= FRAMES; k++) {
  int idx = k & 1;
  if (avail[idx] > t) t = avail[idx];                       // nvnWindowAcquireTexture
  late[k] = late_every && k % late_every == 0;
  t += late[k] ? period + 3000000ull : OVER ? 14000000ull + rnd(10000000) : 2000000ull + rnd(10000000);   // the frame's work: 2 to 12 ms, or too long
  uint64_t hold = present_slot(&o, t, period, &avail[idx]);
  uint64_t host = t + 200000ull;                            // the blit is submitted, then the present
  if (hold > host) host = hold;                             // held by the back end
  shown[k] = V0 + ((host + 500000ull - V0) / refresh + 1) * refresh;
 }
 int replaced = 0, bad = 0, prev = 0;
 for (int k = 4; k < FRAMES; k++) {   // from the fourth: the first present sets the phase
  if (shown[k] == shown[k + 1]) { replaced += !OVER || !late[k]; continue; }   // never on the screen
  if (prev && n_expect && (shown[k] - shown[prev]) / refresh != n_expect) {
   int near_late = 0;
   for (int j = prev; j <= k + 1; j++) near_late |= late[j];
   bad += !near_late;
  }
  prev = k;
 }
 *uneven = bad;
 return replaced;
}
int main(void) {
 CHECK(align_refreshes(16666667, 16666667) == 1);   // 60 FPS, 60 Hz
 CHECK(align_refreshes(16666667, 16683350) == 1);   // 60 FPS, 59.94 Hz
 CHECK(align_refreshes(33333333, 16666667) == 2);   // 30 FPS, 60 Hz
 CHECK(align_refreshes(16666667, 8333333) == 2);    // 60 FPS, 120 Hz
 CHECK(align_refreshes(16666667, 6944444) == 0);    // 60 FPS, 144 Hz: not a whole number of refreshes
 CHECK(align_refreshes(11111111, 16666667) == 0);   // 90 FPS, 60 Hz
 CHECK(align_refreshes(8333333, 16666667) == 0);    // 120 FPS, 60 Hz
 const uint64_t M = 1000000000ull, F = 16666667ull, S = ALIGN_SLACK_NS;   // a vblank at M, 60 Hz
 CHECK(align_next(M, M, F) == M && align_next(M + S, M, F) == M && align_next(M + S + 1, M, F) == M + F);
 CHECK(align_next(M - 1, M, F) == M && align_next(M - F / 2, M, F) == M && align_next(M - F + S, M, F) == M - F);
 CHECK(align_next(M + 5 * F + 300, M, F) == M + 5 * F && align_next(M - 3 * F - 300, M, F) == M - 3 * F);
 const uint64_t cases[][2] = {{16666667, 16666667}, {16666667, 16683350}, {16666667, 8333333}, {33333333, 16666667}};
 int replaced = 0, uneven = 0, u;
 for (HOLD = 0; HOLD < 2; HOLD++)   // the back end's hold off (Age of Decomp's default) and on
  for (int c = 0; c < 4; c++)
   for (uint64_t ph = 0; ph < 16000000ull; ph += 1000000ull) {
    replaced += run(cases[c][0], cases[c][1], ph, 0, &u), uneven += u;
    replaced += run(cases[c][0], cases[c][1], ph, 97, &u), uneven += u;   // now and then a frame too late
   }
 HOLD = 0;
 printf("replaced %d uneven %d\n", replaced, uneven);
 CHECK(replaced == 0 && uneven == 0);
 // A game that cannot keep up: pictures made after their slot go out at once, as without the alignment, and as many
 // are shown (within 1 %)
 OVER = 1;
 double rate[2];
 int was = ALIGNED;
 for (int a = 0; a < 2; a++) {
  ALIGNED = a;
  long lost = 0, made = 0;
  uint64_t span = 0;
  for (uint64_t ph = 0; ph < 16000000ull; ph += 1000000ull) {
   int uu;
   lost += run(16666667, 16666667, ph, 0, &uu), made += FRAMES - 4, span += shown[FRAMES] - shown[4];
  }
  rate[a] = (made - lost) / (span / 1e9);
 }
 ALIGNED = was, OVER = 0;
 printf("behind: %.2f pictures shown a second aligned, %.2f not\n", rate[1], rate[0]);
 CHECK(rate[1] >= rate[0] * 0.99);
 puts("present alignment checks passed");
 return 0;
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class PresentAlignTests(unittest.TestCase):
    def run_fixture(self, folder, aligned):
        src = Path(folder) / f"fixture-{int(aligned)}.c"
        exe = src.with_suffix(".exe")
        src.write_text(source(aligned), encoding="utf-8")
        compiled = subprocess.run([str(CC), "-std=c11", "-O2", "-Wall", "-Werror", "-Wno-unused-function",
                                   "-I", str(ROOT / "runtime"), str(src), "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)

    def test_every_mailbox_picture_is_shown_evenly(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-present-align-") as folder:
            run = self.run_fixture(folder, True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("present alignment checks passed", run.stdout)

    def test_without_it_pictures_are_lost(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-present-align-") as folder:
            run = self.run_fixture(folder, False)
            self.assertNotEqual(run.returncode, 0, run.stdout)
            self.assertNotIn("replaced 0 ", run.stdout)


if __name__ == "__main__":
    unittest.main()
