"""A game that runs with a black picture says so, and why (audit of 2026-12-23).

Several players had sound and a black picture, and neither the screen nor the log said a word: `skipped=` was 0 in every
log because nothing ever wrote it. Three things are checked here, without a game or a GPU:

1. runtime/black_picture.h, the decision, with made-up counters: each failure is found, and a first start that makes
   shaders for minutes, a loading, a fade and a movie are not. A false alarm is worse than a late one.
2. vk_backend.c picture_check, the production code with a clock of its own: gfx_stats gets the numbers, the log one line
   for a reason, the player the notice every minute while it lasts, and the title its note until it is over.
3. vk_exec_draw.c and vk_exec.c, the production code: a draw or dispatch that is left out is counted once under its
   reason, one that is drawn under none, also when TOTK_TRACE=gfx resets the frame's counters.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS / "include"
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

CHECK = r'''
static int fails;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); fails++; } } while (0)
'''

DECISION = r'''
#include <stdio.h>
#include <string.h>
#include "black_picture.h"
''' + CHECK + r'''
// What a second of play adds. Everything not named is 0.
typedef struct { int fps, drawn, shader, wait, pipeline, memory, made; } Rate;
static BlackState s;
static BlackCounts n;
static int why, found;                                     // the last answer, and the first one that was not BLACK_NO
static uint64_t found_ms;                                  // when, since start()
static uint64_t t0;
static int begins, ends;                                   // how often the player was told that it is so, and that it is over

static void start(void) {
    memset(&s, 0, sizeof s), memset(&n, 0, sizeof n);
    n.ms = t0 = 1000000, why = found = 0, found_ms = 0, begins = ends = 0;
    black_why(&s, &n);                                     // the first present
}
static void play(double seconds, Rate r) {                 // asked every BLACK_WINDOW_MS, as vk_backend.c does
    for (int i = 0; i < (int)(seconds * 1000 / BLACK_WINDOW_MS + 0.5); i++) {
        double w = BLACK_WINDOW_MS / 1000.0;
        n.ms += BLACK_WINDOW_MS, n.presents += (uint64_t)(r.fps * w);
        n.drawn += (uint64_t)(r.drawn * w), n.shader += (uint64_t)(r.shader * w), n.wait += (uint64_t)(r.wait * w);
        n.pipeline += (uint64_t)(r.pipeline * w), n.memory += (uint64_t)(r.memory * w), n.made += (uint64_t)(r.made * w);
        if (!n.seen && r.fps * w >= 30) n.looked++;
        int was = why;
        why = black_why(&s, &n);
        begins += why && !was, ends += was && !why;
        if (why && !found) found = why, found_ms = n.ms - t0;
    }
}
#define HOUR 3600

int main(void) {
    // ---- what must stay quiet
    // A warm start: the first loading is black but for a small sign, then an hour of play with loadings in between.
    start(), play(10, (Rate){.fps = 50, .drawn = 140}), n.seen = 1;
    play(HOUR, (Rate){.fps = 60, .drawn = 60000}), play(180, (Rate){.fps = 60, .drawn = 120});
    CHECK(!found);
    // A first start on a slow PC: for 40 s everything waits, a shader comes every few seconds, then half of it is drawn
    // for five minutes; the picture stays black until 100 s.
    start();
    for (int i = 0; i < 8; i++) play(5, (Rate){.fps = 20, .wait = 300}), n.made += i % 2;
    play(60, (Rate){.fps = 20, .drawn = 300, .wait = 300, .made = 1}), n.seen = 1;
    play(300, (Rate){.fps = 20, .drawn = 5000, .wait = 2000, .made = 2});
    CHECK(!found);
    // The slowest there may be: three minutes for the first shader and for each one after it (a player's PC took 72 s for
    // its first picture and 31 s for one shader). Its processes were started and have not answered, but none was lost.
    start(), n.xlate_lost = 0;
    for (int i = 0; i < 12; i++) play(170, (Rate){.fps = 15, .wait = 200}), n.made++;
    CHECK(!found);
    // The picture is black for ten minutes while a few of its shaders are still on their way each second.
    start(), play(600, (Rate){.fps = 60, .drawn = 5000, .wait = 100, .made = 1});
    CHECK(!found);
    // A loading that asks for hardly any draws, and one that asks for none.
    start(), play(300, (Rate){.fps = 60, .drawn = 30}), play(300, (Rate){.fps = 60});
    CHECK(!found);
    // The game's own fades, movies and loadings after its first picture.
    start(), n.seen = 1, play(600, (Rate){.fps = 60, .drawn = 120});
    CHECK(!found);
    // The PC sleeps for an hour in a black loading, and in a first start: one long window each.
    start(), play(30, (Rate){.fps = 60, .drawn = 200}), n.ms += HOUR * 1000ull, play(5, (Rate){.fps = 60, .drawn = 200});
    CHECK(!found);
    start(), play(10, (Rate){.fps = 60, .wait = 500, .made = 1}), n.ms += HOUR * 1000ull, play(30, (Rate){.fps = 60, .wait = 500});
    CHECK(!found);
    // A picture that lacks a few things: a refused pipeline, a program the translator refuses, a small pool without a
    // buffer, a window in which everything waits (a new scene).
    start(), n.seen = 1, n.pools = 1, n.xlate_answers = 500;
    play(600, (Rate){.fps = 60, .drawn = 60000, .shader = 900, .pipeline = 700, .memory = 1500});
    play(5, (Rate){.fps = 60, .wait = 60000, .made = 1}), play(60, (Rate){.fps = 60, .drawn = 60000});
    CHECK(!found);
    // Two translators died on their first requests, others answer.
    start(), n.seen = 1, n.xlate_lost = 2, n.xlate_answers = 1, play(60, (Rate){.fps = 60, .drawn = 5000, .shader = 100});
    CHECK(!found);
    // None starts on this PC, but every shader is in the cache: nothing is missing.
    start(), n.xlate_down = 3, n.xlate_lost = 6, n.seen = 1, play(HOUR, (Rate){.fps = 60, .drawn = 60000});
    CHECK(!found);

    // ---- 1. the translator
    // It dies at its start in a first session: known at the first look.
    start(), n.xlate_down = 1, n.xlate_lost = 2, play(5, (Rate){.fps = 60, .shader = 140});
    CHECK(found == BLACK_TRANSLATOR && found_ms == 5000);
    // In a later one most is cached: the picture lacks what is new.
    start(), n.xlate_down = 1, n.xlate_lost = 2, n.seen = 1, play(5, (Rate){.fps = 60, .drawn = 9000, .shader = 60});
    CHECK(found == BLACK_TRANSLATOR && found_ms == 5000);
    // It worked and is gone since: only when nothing is drawn any more.
    start(), n.xlate_down = 1, n.xlate_lost = 9, n.xlate_answers = 40, play(30, (Rate){.fps = 60, .drawn = 5000, .shader = 900});
    CHECK(!found);
    play(10, (Rate){.fps = 60, .shader = 5900});
    CHECK(found == BLACK_TRANSLATOR);
    // It hangs: its processes are ended after a minute and are lost then.
    start(), play(60, (Rate){.fps = 60, .wait = 140}), n.xlate_lost = 2, n.xlate_down = 1;
    CHECK(!found);
    play(5, (Rate){.fps = 60, .shader = 140});
    CHECK(found == BLACK_TRANSLATOR && found_ms == 65000);
    // Something else does (the driver's compiler): nothing is finished for three minutes.
    start(), n.xlate_answers = 300, play(300, (Rate){.fps = 60, .wait = 140});
    CHECK(found == BLACK_WAITING && found_ms == 180000);
    // ---- 2. nothing is drawn
    start(), n.xlate_answers = 900, play(20, (Rate){.fps = 60, .pipeline = 140, .made = 30});
    CHECK(found == BLACK_PIPELINES && found_ms == 10000);
    start(), n.xlate_answers = 900, play(20, (Rate){.fps = 60, .drawn = 1, .shader = 140, .made = 30});
    CHECK(found == BLACK_SHADERS && found_ms == 10000);
    start(), play(20, (Rate){.fps = 60, .memory = 140, .pipeline = 20});   // addresses in no pool at all
    CHECK(found == BLACK_MEMORY && found_ms == 10000);
    // ---- 3. the large pool has no buffer: the texts are drawn, the scene is not
    start(), n.pools = 1, n.seen = 1, play(20, (Rate){.fps = 60, .drawn = 3000, .memory = 6000});
    CHECK(found == BLACK_MEMORY && found_ms == 10000);
    // ---- 4. everything is drawn, and black
    start(), play(300, (Rate){.fps = 60, .drawn = 5000});
    CHECK(found == BLACK_DRAWN && found_ms == 60000);
    start(), play(300, (Rate){.fps = 7, .drawn = 700});    // 600 pictures take longer
    CHECK(found == BLACK_DRAWN && found_ms > 60000 && found_ms <= 95000);
    // The one refused pipeline may be the one that puts the picture together.
    start(), play(300, (Rate){.fps = 60, .drawn = 5000, .pipeline = 60});
    CHECK(found == BLACK_DRAWN && found_ms == 60000);
    // ---- it ends when its cause does, and the last rule for good with the first picture
    n.seen = 1, play(5, (Rate){.fps = 60, .drawn = 5000});
    CHECK(!why);
    found = 0, play(HOUR, (Rate){.fps = 60, .drawn = 5000});
    CHECK(!found);
    start(), n.xlate_down = 1, n.xlate_lost = 2, play(30, (Rate){.fps = 60, .shader = 140});
    n.xlate_down = 0, n.xlate_answers = 1, play(5, (Rate){.fps = 60, .drawn = 100, .wait = 40, .made = 3});
    CHECK(found && !why);

    // ---- what is found holds until its opposite is shown
    // No translator, nearly every shader cached: an effect that lacks one is on the screen every other window.
    start(), n.xlate_down = 3, n.xlate_lost = 6, n.seen = 1;
    for (int i = 0; i < 60; i++) play(5, (Rate){.fps = 60, .drawn = 48000}), play(5, (Rate){.fps = 60, .drawn = 48000, .shader = 8});
    CHECK(why == BLACK_TRANSLATOR && begins == 1 && !ends);
    n.xlate_down = 0, play(5, (Rate){.fps = 60, .drawn = 48000});   // a new process runs and has translated nothing yet
    CHECK(why == BLACK_TRANSLATOR);
    n.xlate_answers = 1, play(60, (Rate){.fps = 60, .drawn = 48000, .made = 1});
    CHECK(!why && begins == 1 && ends == 1);
    // A loading that asks for hardly any draws shows no picture.
    start(), n.xlate_answers = 900, play(20, (Rate){.fps = 60, .pipeline = 140}), play(30, (Rate){.fps = 60, .drawn = 20});
    CHECK(why == BLACK_PIPELINES && begins == 1);
    play(5, (Rate){.fps = 60, .drawn = 5000, .pipeline = 140});
    CHECK(!why && ends == 1);
    start(), n.pools = 1, n.seen = 1, play(20, (Rate){.fps = 60, .drawn = 3000, .memory = 6000}), play(30, (Rate){.fps = 60, .drawn = 20});
    CHECK(why == BLACK_MEMORY && begins == 1);
    // Nor does a black one with something on its way, or without draws.
    start(), play(70, (Rate){.fps = 60, .drawn = 5000}), play(30, (Rate){.fps = 60, .drawn = 5000, .wait = 900});
    play(30, (Rate){.fps = 60, .drawn = 20}), play(30, (Rate){.fps = 60, .drawn = 5000});
    CHECK(why == BLACK_DRAWN && begins == 1);
    n.seen = 1, play(5, (Rate){.fps = 60, .drawn = 5000});
    CHECK(!why && ends == 1);

    // ---- after an outage what was missed in it is made again
    // The counters of a real start whose translator came back after 80 s: up to 0.4.6's first builds the look after it said
    // "its shaders cannot be translated".
    start(), n.xlate_down = 3, n.xlate_lost = 3, play(80, (Rate){.fps = 60, .shader = 6988});
    CHECK(why == BLACK_TRANSLATOR);
    n.xlate_down = 0, n.xlate_answers = 9, n.made += 9;
    n.ms += 6100, n.presents += 300, n.drawn += 133, n.shader += 34053, n.wait += 132, why = black_why(&s, &n);
    CHECK(!why);
    // A slow PC needs a while for them, and some of the programs are not asked for at once.
    int before = begins;
    play(120, (Rate){.fps = 60, .shader = 5000, .wait = 900, .made = 1});
    n.seen = 1, play(60, (Rate){.fps = 60, .drawn = 5000, .wait = 20, .made = 1});
    CHECK(!why && begins == before);
    // The same when one had worked before, and for an outage that begins and ends between two looks of a first start.
    start(), n.xlate_answers = 40, n.xlate_lost = 1, play(20, (Rate){.fps = 60, .wait = 900, .made = 1});
    n.xlate_lost = 3, play(5, (Rate){.fps = 60, .shader = 5000, .made = 1}), play(5, (Rate){.fps = 60, .shader = 900, .wait = 800, .made = 1});
    CHECK(!found);
    // But not for ever: nothing gets finished any more.
    play(200, (Rate){.fps = 60, .shader = 900, .wait = 800});
    CHECK(found == BLACK_WAITING);
    // The minute of black pictures begins when the outage ends.
    start(), n.xlate_answers = 40, n.xlate_down = 1, n.xlate_lost = 2, play(55, (Rate){.fps = 60, .drawn = 5000, .shader = 900});
    n.xlate_down = 0, play(55, (Rate){.fps = 60, .drawn = 5000});
    CHECK(!found);
    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''


def check_source():
    text = (ROOT / "runtime/vk_backend.c").read_text(encoding="utf-8")
    a = text.index("static const struct { const char *why, ")
    glue = text[a:text.index("// The present after the frame count", a)]
    return r'''
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "black_picture.h"
#include "nvn_api.h"
#include "vk.h"
#include "vk_exec.h"
#include "ui/menu.h"
''' + CHECK + r'''
static uint64_t clock_ms = 5000000;
#define plat_now_ms() clock_ms
static struct { uint64_t looked; int over; } look;
GfxStats gfx_counters;
static VkExecFrame totals;
static GfxTranslator xlate;
static VkPipeStats pipes;
static VkMemStats memory;
static uint64_t translated, failures;
void vk_exec_totals(VkExecFrame *x) { *x = totals; }
void gfx_shader_translator(GfxTranslator *t) { *t = xlate; }
void vk_pipeline_stats(VkPipeStats *p) { *p = pipes; }
void vk_mem_stats(VkMemStats *m) { *m = memory; }
void gfx_shader_counts(uint64_t *keys, uint64_t *n) { *keys = 0, *n = translated; }
uint64_t gfx_shader_failures(void) { return failures; }
static int lines, notices, notes, note_on;
static char said[2048];
static UiTextId head, text;
void rt_log(const char *f, ...) { va_list a; va_start(a, f), vsnprintf(said, sizeof said, f, a), va_end(a), lines++; }
void menu_notice(UiTextId h, UiTextId t, unsigned seconds) { CHECK(seconds == 30); head = h, text = t, notices++; }
void gfx_window_note(const char *n) { notes++, note_on = n != NULL; }
const char *menu_text(UiTextId id) { (void)id; return "text"; }
''' + glue + r'''
static uint64_t frame;
static void play(double seconds, uint64_t drawn, uint64_t shader, uint64_t wait, uint64_t pipe, uint64_t mem) {   // a second
    for (int i = 0; i < seconds * 60; i++) {
        clock_ms += i % 3 ? 17 : 16, frame++;
        totals.draws += drawn / 60, totals.left_shader += shader / 60, totals.left_wait += wait / 60;
        totals.left_pipe += pipe / 60, totals.left_memory += mem / 60;
        picture_check(frame);
    }
}
int main(void) {
    // A good start: numbers, and nothing said.
    play(60, 6000, 0, 600, 0, 0), look.over = 1;
    CHECK(gfx_counters.draws_skipped == 0 && gfx_counters.draws_waiting == 60 * 600 && !lines && !notices && !notes);
    // The driver refuses everything: said within three looks, again every minute, in the log once.
    xlate.answers = 10, translated = 300, pipes.failures = 77;
    play(16, 0, 0, 0, 6000, 0);
    CHECK(gfx_counters.no_pipeline == 16 * 6000 && gfx_counters.draws_skipped == 16 * 6000);
    CHECK(lines == 1 && notices == 1 && note_on && notes == 1);
    CHECK(head == UI_MENU_BLACK_PIPELINES && text == UI_MENU_BLACK_PIPELINES_DO);
    CHECK(strstr(said, "picture: nothing is drawn, the driver refuses its pipelines") && strstr(said, "77 refused"));
    play(150, 0, 0, 0, 6000, 0);
    CHECK(lines == 1 && notices == 3 && notes == 1);       // half of every minute; the title keeps its note
    // Over: the title is the game's again, and the log says for how long it was.
    play(6, 6000, 0, 0, 0, 0);
    CHECK(lines == 2 && strstr(said, "picture: something is drawn again, after 1") && !note_on && notices == 3);
    // The translator does not start: its own words are in the line.
    memset(&totals, 0, sizeof totals), look.over = 0;      // as a run of its own
    play(6, 0, 0, 0, 0, 0);
    xlate = (GfxTranslator){.started = 4, .lost = 4, .down = 1, .why = "exit code 0x80131506; it said: Your Windows"};
    failures = 40;
    play(6, 0, 6000, 0, 0, 0);
    CHECK(gfx_counters.shader_failures == 40 && gfx_counters.no_shader == gfx_counters.draws_skipped && gfx_counters.no_shader);
    CHECK(lines == 3 && strstr(said, "no shader translator answers") && strstr(said, "0x80131506; it said: Your Windows"));
    CHECK(head == UI_MENU_BLACK_TRANSLATOR && note_on);
#ifdef _WIN32
    CHECK(text == UI_MENU_BLACK_TRANSLATOR_DO);
#else
    CHECK(text == UI_MENU_BLACK_REPORT);
#endif
    // For ten minutes only one effect now and then lacks its shader: one notice a minute, and the title is set once.
    int before = notices, titles = notes;
    for (int i = 0; i < 300; i++) play(2, 48000, i % 4 ? 0 : 60, 0, 0, 0);
    CHECK(lines == 3 && notices - before >= 9 && notices - before <= 10 && notes == titles && note_on);
    // It answers: that is what the log says, and what was missed meanwhile is no reason of its own.
    xlate.down = 0, xlate.answers = 9, translated = 9;
    play(6, 0, 6000, 0, 0, 0);
    CHECK(lines == 4 && strstr(said, "picture: the shader translator answers, after 6") && !note_on);
    play(30, 0, 6000, 0, 0, 0);
    CHECK(lines == 4 && !note_on);
    // Every reason has its texts.
    for (int i = 1; i < BLACK_REASONS; i++) CHECK(black_says[i].why && black_says[i].over && black_says[i].head && black_says[i].text);
    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''


def counts_source():
    draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    ex = (ROOT / "runtime/vk_exec.c").read_text(encoding="utf-8")
    prepare = function(draw, "static int prepare_draw(")
    a = prepare.index("    int oneshot = -1, skip = pipe_skip_mode();")
    middle = prepare[a:prepare.index("    draw_storage_writes = pipeline_storage_writes(info);", a)]
    a = ex.index("static VkExecFrame frames_logged;")
    totals = ex[a:ex.index("void vk_exec_frame_log(", a)]
    return r'''
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "host.h"
#include "vk.h"
#include "vk_exec.h"
#include "nvn_api.h"
''' + CHECK + r'''
#define MX_CPY(d, s, n) memcpy(d, s, n)
#define MX_EQ(a, b, n) (!memcmp(a, b, n))
#undef VK_MEM_USE
#undef VK_MEM_USE_UNSIZED
#undef VK_MEM_BOUND
#define VK_MEM_USE(s, n) do { (void)(n); if (no_buffer) (s).buffer = VK_NULL_HANDLE; } while (0)
#define VK_MEM_USE_UNSIZED(s, n) VK_MEM_USE(s, n)
#define VK_MEM_BOUND(s, n) do { (void)(n); } while (0)
enum { W_PROGRAM, W_INDEX, W_INDIRECT, W_PIPELINE, W_CS_TEST_SKIP };
unsigned rt_trace;
VkExecFrame vk_exec_frame;
GfxStats gfx_counters;
static int no_buffer, unbacked, runs_again;                // memory: what the command needs has no buffer; no pool; it runs again
static uint32_t c0_binst;
static int c0_dim[3], twin_dispatch, c0_lay, sent;
static struct { int c0_valid[6]; VkBuffer c0_buf[6]; VkDeviceSize c0_off[6]; } B;
int vk_exec_leave_out(void) { return runs_again; }
static int left_out(VkExec *ex) { (void)ex; return runs_again; }
static void left_out_note(const char *what) { (void)what; CHECK(0); }   // an indirect QUADS draw's, never here
static void warn_once(int key, const char *f, ...) { (void)key, (void)f; }
void rt_log(const char *f, ...) { (void)f; }
void rt_fatal(const char *f, ...) { fprintf(stderr, "fatal: %s\n", f); exit(3); }
int vk_mem_resolve(uint64_t addr, uint64_t size, VkMemSpan *out) {
    *out = (VkMemSpan){.buffer = (VkBuffer)(uintptr_t)1, .offset = addr & 3, .avail = 1 << 20};
    return (void)size, !unbacked;
}
void vk_mem_count(int c, int u, uint64_t n) { (void)c, (void)u, (void)n; }
void vk_exec_barrier(VkExec *ex) { (void)ex; }
int vk_sync_noting(void) { return 0; }
void vk_sync_note_args(uint64_t a) { (void)a; }
uint64_t nvn_buffer_reach(uint64_t a) { return (void)a, 64; }
int vk_crumbs_draws(void) { return 0; }
int vk_dump_armed;
void vk_dump_dispatch(VkExec *e, const GfxShader *c, VkPipeline p, const VkPipeInfo *i, const p_dispatch *d) { (void)e, (void)c, (void)p, (void)i, (void)d; }
static void note_work(const VkExec *ex, int kind, uint64_t work) { (void)ex, (void)kind, (void)work; }
static void cb_res(VkExec *ex) { (void)ex; }
static void dummies_init(void) {}
static void bind_pipeline(VkExec *ex, VkPipelineBindPoint b, VkPipeline p) { (void)ex, (void)b, (void)p; }
static void c0_lay_set(VkExec *ex, const GfxShader *cs) { (void)ex, (void)cs; }
static void bind_resources(VkExec *ex, const VkPipeInfo *i) { (void)ex, (void)i; }
static void dispatch_crumb(VkExec *ex, const int32_t *g) { (void)ex, (void)g; }
static int bind_index(VkExec *ex, const void *d, uint64_t n, VkIndexType t) { (void)ex, (void)d, (void)n, (void)t; return 1; }
static int restart_for(const VkExec *ex, int prim, int itype) { (void)ex, (void)prim, (void)itype; return 0; }
static uint64_t indirect_index_bytes(const p_draw_idx_ind *d, const VkMemSpan *a, const VkMemSpan *b) { (void)d, (void)a, (void)b; return 64; }
static int gpu_quads_draw(VkExec *ex, const p_draw_ind *d) { (void)ex, (void)d; return 0; }
int vk_exec_read_buffer(VkExec *ex, uint64_t a, uint64_t n, void *o) { (void)ex, (void)a, (void)n, (void)o; return 0; }
static void op_draw(VkExec *ex, const p_draw *d) { (void)ex, (void)d; }
static int indirect_batch_on(void) { return 0; }
static int indirect_can_stay_in_pass(VkExec *ex, uint64_t a, uint64_t n) { (void)ex, (void)a, (void)n; return 0; }
void rc_vkCmdBindIndexBuffer(VkCommandBuffer c, VkBuffer b, VkDeviceSize o, VkIndexType t) { (void)c, (void)b, (void)o, (void)t; }
void rc_vkCmdDrawIndexed(VkCommandBuffer c, uint32_t n, uint32_t i, uint32_t f, int32_t v, uint32_t b) { (void)c, (void)n, (void)i, (void)f, (void)v, (void)b, sent++; }
void rc_vkCmdDrawIndexedIndirect(VkCommandBuffer c, VkBuffer b, VkDeviceSize o, uint32_t n, uint32_t s) { (void)c, (void)b, (void)o, (void)n, (void)s, sent++; }
void rc_vkCmdDrawIndirect(VkCommandBuffer c, VkBuffer b, VkDeviceSize o, uint32_t n, uint32_t s) { (void)c, (void)b, (void)o, (void)n, (void)s, sent++; }
void rc_vkCmdDispatchIndirect(VkCommandBuffer c, VkBuffer b, VkDeviceSize o) { (void)c, (void)b, (void)o, sent++; }
void rc_vkCmdCopyBuffer(VkCommandBuffer c, VkBuffer a, VkBuffer b, uint32_t n, const VkBufferCopy *r) { (void)c, (void)a, (void)b, (void)n, (void)r; }

// prepare_draw from where its shaders are known to where it has its pipeline
enum { READY, WAITS, FAILS, NO_MEMORY };
static int shader_is, pipeline_is, recent = 1, budget = 0, os_fresh;
int vk_pipeline_no_memory(const VkPipeInfo *info) { (void)info; return pipeline_is == NO_MEMORY; }
static const char *shader = "", *pipeline = "";
#define SHADER ((const GfxShader *)(const void *)shader)
static const VkPipeInfo pipe_info = {.pipeline = (VkPipeline)(uintptr_t)1};
static int pipe_skip_mode(void) { return 1; }
int vk_exec_targets_recent(VkExec *ex, int any) { (void)ex, (void)any; return recent; }
static uint32_t oneshot_wait_ms(const VkExec *ex) { (void)ex; return (uint32_t)budget; }
static void oneshot_spent(const VkExec *ex, uint64_t ns) { (void)ex, (void)ns; }
static void oneshot_skip_note(VkExec *ex) { (void)ex; }
void perf_count(int kind) { (void)kind; }
uint64_t kern_now_ns(void) { return 1; }
static const GfxShader *shader_for(VkExec *ex, int st, int *present, int *pending, int await) {
    (void)ex, (void)st, (void)await, *present = 1;
    if (pending) *pending = shader_is == WAITS;
    return shader_is == READY || (await && shader_is == WAITS) ? SHADER : NULL;
}
static int light_quad_fault_skip(VkExec *ex, const GfxShader *v, const GfxShader *f) { (void)ex, (void)v, (void)f; return 0; }
static int geometry_feedback_safe(VkExec *ex, const GfxShader *v, const GfxShader *g) { (void)ex, (void)v, (void)g; return 1; }
static int g_tjit_dummy;
#define g_tjit g_tjit_dummy
#define vk_temporal_draw(ex, fs, n) 0
static uint32_t feedback_prepare(VkExec *ex, const GfxShader *fs) { (void)ex, (void)fs; return 0; }
int nvn_depth_minus_w(void) { return 0; }
static int pipe_memo_on(void) { return 0; }
static struct { int valid; VkPipeState s; const VkPipeInfo *info; } PM;
VkPipeline vk_pipeline_graphics_async(const VkPipeState *s, const VkPipeInfo **info, int *pending, uint32_t ms) {
    (void)s, (void)ms, (void)pipeline;
    *pending = pipeline_is == WAITS, *info = pipeline_is == READY ? &pipe_info : NULL;
    return pipeline_is == READY ? pipe_info.pipeline : VK_NULL_HANDLE;
}
void vk_exec_targets_describe(VkExec *ex, char *b, size_t n) { (void)ex, (void)n, b[0] = 0; }
VkPipeline vk_pipeline_compute(const GfxShader *cs, const VkPipeInfo **info) {
    int pending;
    return (void)cs, vk_pipeline_graphics_async(NULL, info, &pending, 0);
}
VkPipeline vk_pipeline_compute_test(const GfxShader *cs, unsigned test, const VkPipeInfo **i) { (void)cs, (void)test, (void)i; return VK_NULL_HANDLE; }
static unsigned cs_test(VkExec *ex) { (void)ex; return 0; }

static int prepare_draw(VkExec *ex, int prim, int32_t count, int restart) {
    int has_vs = 1, has_fs = 1, has_gs = 0, want_gs = 0, vs_wait, fs_wait, gs_wait = 0;
    const GfxShader *vs = shader_for(ex, NVN_STAGE_VS, &has_vs, &vs_wait, 0), *fs = shader_for(ex, NVN_STAGE_FS, &has_fs, &fs_wait, 0), *gs = NULL;
    VkRect2D sc = {{0, 0}, {64, 64}};
''' + middle + r'''
    return (void)crumb_after, (void)want_gs, 1;
}
''' + "\n".join(function(draw, f) for f in ("static void op_draw_idx(", "static void op_draw_idx_ind(", "static void op_draw_ind(",
                                              "static VkPipeline compute_ready(", "static void op_dispatch_ind(")) + "\n" + totals + r'''
static VkExec ex;
static uint32_t indices[64];
static void commands(int n) {                              // of each kind of draw and the indirect dispatch
    p_draw_idx i = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .itype = NVN_INDEX_TYPE_UNSIGNED_INT, .count = 3, .instances = 1, .ibuf = (uintptr_t)indices & ~3ull};
    p_draw_idx_ind j = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .itype = NVN_INDEX_TYPE_UNSIGNED_INT, .ibuf = 0x1000, .ind = 0x2000};
    p_draw_ind k = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .ind = 0x3000};
    p_dispatch_ind d = {.ind = 0x4000};
    static prog_t prog;
    ex.prog = &prog, ex.pass_w = ex.pass_h = 4096;
    while (n--) op_draw_idx(&ex, &i), op_draw_idx_ind(&ex, &j), op_draw_ind(&ex, &k), op_dispatch_ind(&ex, &d);
}
static int is(uint64_t draws, uint64_t shader_, uint64_t wait, uint64_t pipe, uint64_t memory) {
    VkExecFrame x;
    vk_exec_totals(&x);
    int ok = x.draws == draws && x.left_shader == shader_ && x.left_wait == wait && x.left_pipe == pipe && x.left_memory == memory;
    if (!ok) fprintf(stderr, "drawn %llu shader %llu wait %llu pipeline %llu memory %llu\n", (unsigned long long)x.draws,
                     (unsigned long long)x.left_shader, (unsigned long long)x.left_wait, (unsigned long long)x.left_pipe,
                     (unsigned long long)x.left_memory);
    vk_exec_totals(&frames_logged), memset(&vk_exec_frame, 0, sizeof vk_exec_frame);   // as TOTK_TRACE=gfx does at a present
    return ok;
}
int main(void) {
    commands(10);
    CHECK(sent == 40 && is(30, 0, 0, 0, 0));
    shader_is = FAILS, commands(10);
    CHECK(sent == 40 && is(30, 40, 0, 0, 0));
    shader_is = WAITS, commands(10);                       // the dispatch's shader is not there either: it is never "waiting"
    CHECK(sent == 40 && is(30, 50, 30, 0, 0));
    recent = 0, commands(10);                              // drawn once: its waiting time for this picture is spent
    CHECK(sent == 40 && is(30, 60, 60, 0, 0));
    recent = 1, shader_is = READY, pipeline_is = WAITS, commands(10);   // a dispatch waits for its pipeline inside: none is one refused
    CHECK(sent == 40 && is(30, 60, 90, 10, 0));
    pipeline_is = FAILS, commands(10);
    CHECK(sent == 40 && is(30, 60, 90, 50, 0));
    pipeline_is = NO_MEMORY, commands(10);                 // made again later: no pipeline the driver refuses
    CHECK(sent == 40 && is(30, 60, 90, 50, 40));
    pipeline_is = READY, no_buffer = 1, commands(10);
    CHECK(sent == 40 && is(30, 60, 90, 50, 80));
    runs_again = 1, commands(10);                          // the replay frees memory and runs them again: not lost
    CHECK(sent == 40 && is(30, 60, 90, 50, 80));
    runs_again = no_buffer = 0, commands(10);
    CHECK(sent == 80 && is(60, 60, 90, 50, 80));
    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class BlackPicture(unittest.TestCase):
    def build_and_run(self, source, *flags):
        with tempfile.TemporaryDirectory(prefix="aod-black-") as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(source, encoding="utf-8")
            exe = tmp / ("fixture" + aod_toolchain.EXE)
            built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wno-unused-function", "-Wno-unused-variable",
                                    "-Wno-unused-but-set-variable", "-I", str(ROOT / "runtime"), *flags,
                                    str(tmp / "fixture.c"), "-o", str(exe)], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr[-6000:])
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_each_failure_is_found_and_no_healthy_start(self):
        self.build_and_run(DECISION)

    @unittest.skipUnless((DEPS / "vulkan/vulkan.h").is_file(), "Vulkan headers required (aod_toolchain.GPU_DEPS)")
    def test_the_player_and_the_log_are_told(self):
        self.build_and_run(check_source(), "-I", str(DEPS), "-I", str(DEPS / "vma"))

    @unittest.skipUnless((DEPS / "vulkan/vulkan.h").is_file(), "Vulkan headers required (aod_toolchain.GPU_DEPS)")
    def test_what_is_left_out_is_counted_by_its_reason(self):
        self.build_and_run(counts_source(), "-I", str(DEPS), "-I", str(DEPS / "vma"))

    def test_the_counters_reach_the_log(self):
        backend = (ROOT / "runtime/vk_backend.c").read_text(encoding="utf-8")
        self.assertIn("    picture_check(frame);\n", function(backend, "static void present_image("))
        boot = (ROOT / "runtime/boot.c").read_text(encoding="utf-8")
        line = re.search(r'"HWAoI progress [^"]*"', boot)[0]
        self.assertRegex(line, r"skipped=%llu \(no shader %llu, no pipeline %llu, no memory %llu\) waiting=%llu")
        # tools/hwaoi_probe.py reads the line up to skipped=
        self.assertRegex(line, r"shader=%llu lowering=%llu validation=%llu unimplemented=%llu skipped=%llu")


if __name__ == "__main__":
    unittest.main()
