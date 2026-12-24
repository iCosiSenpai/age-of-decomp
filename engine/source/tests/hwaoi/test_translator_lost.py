"""A shader translator that does not start, dies, hangs or answers out of step (the black picture of comment 1945, audit of
2026-12-23).

Up to 0.4.5 a translator that could not start (a Windows 10 without the updates .NET 10 needs, an antivirus) was taken for
programs that cannot be translated: every program the game asked for was lost for the session after two more processes,
the reason went to NUL, and the game ran on with sound and a black picture. One that hung held the picture for ever, a
line too many on its output shifted every later answer, and on Linux one that had died while idle ended the game with
SIGPIPE.

This runs the real gfx_shader.c and platform layer against a small program that stands in for the translator and does each
of these things for real (its own process, pipes and exit code; no game, no GPU). The pauses and the time limit are
shortened. With the code of 0.4.5 every case fails (the hanging ones never end) but three: the restart in the middle of its
work, on Windows the one after an idle end, and the slow translator, which is there for the time limit itself.
"""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC

# The stand-in: AOD_STAND_IN is a folder; "mode" in it says what to do, read at each start and each request, and every
# process leaves a file in "starts". A program's first code byte is its name; the shader it gets is an empty module.
STAND_IN = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifdef _WIN32
#include <process.h>
#include <share.h>
#include <windows.h>
#define pid() _getpid()
static void nap(void) { Sleep(1000); }
static long long now_ms(void) { return (long long)GetTickCount64(); }
#else
#include <signal.h>
#include <sys/file.h>
#include <unistd.h>
#define pid() getpid()
static void nap(void) { sleep(1); }
static long long now_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000ll + t.tv_nsec / 1000000; }
#endif
static void work(long long ms) {                           // at work for so long, as a compiler is
    static volatile unsigned long long n;
    for (long long end = now_ms() + ms; now_ms() < end;) for (int i = 0; i < 100000; i++) n += (unsigned)i;
}
static char dir[1100], mode[64], line[1 << 17];
static int number;                                         // behind the mode's name
static void read_mode(void) {
    char p[1200];
    snprintf(p, sizeof p, "%s/mode", dir);
    FILE *f = fopen(p, "rb");
    if (!f || fscanf(f, "%63s %d", mode, &number) < 1) strcpy(mode, "good");
    if (f) fclose(f);
}
static void field(const char *name, char *out) {
    const char *p = strstr(line, name);
    if (p) for (p += strlen(name); *p && *p != '"';) *out++ = *p++;
    *out = 0;
}
static void put(const char *path, const void *d, size_t n) {
    FILE *f = fopen(path, "wb");
    if (f) fwrite(d, 1, n, f), fclose(f);
}
// Never comes back, idle or (busy) at work. Its file stays locked while the process lives (its number may be another's
// afterwards).
static void hang(int busy) {
    char p[1300];
    snprintf(p, sizeof p, "%s/hung/%d-%ld", dir, (int)pid(), (long)clock());
#ifdef _WIN32
    if (!_fsopen(p, "wb", _SH_DENYRW)) exit(9);
#else
    FILE *f = fopen(p, "wb");
    if (!f || flock(fileno(f), LOCK_EX)) exit(9);
#endif
    for (;;) if (busy) work(1000); else nap();
}
static void die(void) {
    fprintf(stderr, "Fatal error.\nYour Windows doesn't fully support CET.\nPlease install all available Windows updates.\n");
    fflush(stderr);
#ifdef _WIN32
    ExitProcess(0x80131506u);
#else
    kill(getpid(), SIGABRT);
#endif
}
int main(void) {
    char p[1300];
    FILE *f = NULL;
    snprintf(dir, sizeof dir, "%s", getenv("AOD_STAND_IN"));
    snprintf(p, sizeof p, "%s/starts/%d-%ld", dir, (int)pid(), (long)clock());
    put(p, "x", 1);
    read_mode();
    if (!strcmp(mode, "die")) die();
    if (!strcmp(mode, "hang-start")) hang(0);
    snprintf(p, sizeof p, "%s/hung/first", dir);
    if (!strcmp(mode, "hang-first") && !(f = fopen(p, "rb"))) put(p, "x", 1), hang(0);
    if (f) fclose(f);
    if (!strcmp(mode, "slow-start")) work(number);
    if (!strcmp(mode, "noise")) fprintf(stderr, "ERROR: ld.so: object 'overlay.so' from LD_PRELOAD cannot be preloaded: ignored.\n");
    for (int answered = 0; fgets(line, sizeof line, stdin); answered++) {
        char key[80], code[1200], out[1200], stage[8], js[400];
        read_mode();
        if (line[0] != '{') {
            printf("fail ? JsonReaderException: '?' is an invalid start of a value.\n"), fflush(stdout);
            continue;
        }
        field("\"key\":\"", key), field("\"code\":\"", code), field("\"out\":\"", out), field("\"stage\":\"", stage);
        unsigned char b[3] = {0};
        f = fopen(code, "rb");
        if (f) { if (fread(b, 1, 3, f) != 3) b[0] = 0; fclose(f); }
        snprintf(p, sizeof p, "%s/asked/%d-%d-%d", dir, b[0], (int)pid(), answered);
        put(p, "x", 1);
        if (!strcmp(mode, "hang") || (!strcmp(mode, "hang-on") && b[0] == number)) hang(0);
        if (!strcmp(mode, "spin")) hang(1);
        if (!strcmp(mode, "die-on") && b[0] == number) die();
        if (!strcmp(mode, "die-up-to") && b[0] <= number) die();
        if (!strcmp(mode, "die-late") && b[0] <= number) { if (b[0] > 4) work(1500); die(); }   // the first four at once
        if (!strcmp(mode, "die-after") && answered >= number) die();
        if (!strcmp(mode, "refuse")) {
            printf("fail %s NotSupportedException: no\n", key), fflush(stdout);
            continue;
        }
        if (!strcmp(mode, "twice")) nap();
        if (strcmp(mode, "no-output")) {
            uint32_t spv[7] = {0x07230203, 0x10500, 0, 8, 0, 2u << 16 | 17, 1};
            snprintf(p, sizeof p, "%s/%s.spv", out, key), put(p, spv, sizeof spv);
            int n = snprintf(js, sizeof js, "{\"stage\":\"%s\",\"cbufs\":[],\"sbufs\":[],\"textures\":[],\"images\":[],"
                             "\"tex_queried\":[],\"img_queried\":[]}", stage);
            snprintf(p, sizeof p, "%s/%s.res.json", out, key), put(p, js, (size_t)n);
        }
        if (!strcmp(mode, "noise")) printf("a line that is no reply\n");
        if (!strcmp(mode, "other-key")) key[0] = key[0] == 'f' ? '0' : 'f';
        if (!strcmp(mode, "twice")) printf("ok %s\n", key);
        printf("ok %s\n", key), fflush(stdout);
        if (!strcmp(mode, "die-idle")) return 0;
    }
    return 0;
}
'''

FIXTURE = r'''
#include "gfx_shader.c"
#include "sha256.h"
#ifndef _WIN32
#include <sys/file.h>
#endif
static int fails;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); fails++; } } while (0)

static char said[400][900];
static volatile int32_t n_said;
void rt_log(const char *format, ...) {
    char b[900];
    va_list a;
    va_start(a, format), vsnprintf(b, sizeof b, format, a), va_end(a);
    int n = plat_inc32(&n_said) - 1;
    if (n < 400) strcpy(said[n], b);
    fprintf(stderr, "%s\n", b);
}
static int lines(const char *with) {
    int n = 0;
    for (int i = 0; i < 400 && i < n_said; i++) n += strstr(said[i], with) != NULL;
    return n;
}
_Noreturn void rt_fatal(const char *format, ...) { fprintf(stderr, "fatal: %s\n", format); exit(3); }
const char *cfg_get(const char *name) {
    return !strcmp(name, "TOTK_SPIRV_TRIM") ? "0" : !strcmp(name, "TOTK_XLATE_PROCS") ? "2" : NULL;
}
void rt_sha256(const void *data, size_t size, uint8_t out[32]) { sha256(data, size, out); }
int kern_core_away(void) { return 0; }
void kern_core_back(int *away) { (void)away; }
uint64_t perf_begin(void) { return plat_now_ns(); }
void perf_end(int kind, uint64_t start) { (void)kind, (void)start; }
int nvn2_lower(const uint8_t *control, const uint8_t *code, const uint8_t **c, const uint8_t **k) { return *c = control, *k = code, 1; }

enum { LEN = 0x80, N = 40, CS = N };                       // N fragment programs, then compute ones
static uint8_t control[CONTROL_SIZE], code[N + 20][LEN];
static char folder[PATH_CAP], real_exe[PATH_CAP];
static GfxShaderAnswers answers;

static void mode(const char *m) {
    char p[PATH_CAP + 16];
    snprintf(p, sizeof p, "%s/mode", folder);
    CHECK(plat_file_write_atomic(p, m, strlen(m)));
}
static int count_cb(void *ctx, const char *name, int is_dir) { (void)name, (void)is_dir, ++*(int *)ctx; return 1; }
static int starts(void) {
    char p[PATH_CAP + 16];
    int n = 0;
    snprintf(p, sizeof p, "%s/starts", folder);
    plat_dir_list(p, count_cb, &n);
    return n;
}
typedef struct { int name, n; } Asked;
static int asked_cb(void *ctx, const char *name, int is_dir) { (void)is_dir, ((Asked *)ctx)->n += atoi(name) == ((Asked *)ctx)->name; return 1; }
static int asked(int name) {                               // the requests the stand-in got for a program
    char p[PATH_CAP + 16];
    Asked a = {name, 0};
    snprintf(p, sizeof p, "%s/asked", folder);
    plat_dir_list(p, asked_cb, &a);
    return a.n;
}
static int hung_cb(void *ctx, const char *name, int is_dir) {
    char p[PATH_CAP + 300];
    snprintf(p, sizeof p, "%s/hung/%s", folder, name);
    FILE *f = fopen(p, "rb");                              // Windows: not while its process has it open
    int free = f != NULL;
#ifndef _WIN32
    free = free && !flock(fileno(f), LOCK_EX | LOCK_NB);
#endif
    if (f) fclose(f);
    *(int *)ctx += !free;
    return (void)is_dir, 1;
}
static int hung(void) {                                    // processes that never answer and still run
    char p[PATH_CAP + 16];
    int n = 0;
    snprintf(p, sizeof p, "%s/hung", folder);
    plat_dir_list(p, hung_cb, &n);
    return n;
}
// As the draws of one picture: every program asked for, none waited for.
static int draws(int from, int to, int *pending) {
    int have = 0;
    *pending = 0;
    for (int i = from; i < to; i++) {
        int p;
        have += gfx_shader_get_async(GFX_STAGE_FS, control, code[i], LEN, &answers, &p) != NULL, *pending += p;
    }
    return have;
}
// Whether a worker tries the translator again: its program is missing, not on its way, but its end is still to come.
static int trying(void) {
#if HAS_LIMITS
    return __atomic_load_n(&S.trier, __ATOMIC_ACQUIRE) != NULL;
#else
    return 0;
#endif
}
// Pictures until every program is there, or none is on its way, or ms are over.
static int play(int from, int to, uint32_t ms, int all) {
    uint64_t end = plat_now_ms() + ms;
    for (int have, pending;; plat_sleep_ms(5)) {
        have = draws(from, to, &pending);
        if (have == to - from || (!all && !pending && !trying()) || plat_now_ms() >= end) return have;
    }
}
static const GfxShader *dispatch(int i) { return gfx_shader_get(GFX_STAGE_CS, control, code[CS + i], LEN, NULL, &answers); }
static int dispatch_until(int i, uint32_t ms) {
    uint64_t end = plat_now_ms() + ms;
    while (!dispatch(i))
        if (plat_now_ms() >= end) return 0;
        else plat_sleep_ms(5);
    return 1;
}

// The translator does not start: few processes, the reason in the log, nothing waits, and all of it comes back.
static void dead(int gone) {
    char away[PATH_CAP + 8];
    snprintf(away, sizeof away, "%s.away", real_exe);
    if (gone) CHECK(!plat_fs_rename(real_exe, away, 0));   // an antivirus took it
    else mode("die");
    CHECK(play(0, N, 20000, 0) == 0);
    int32_t pending;
    CHECK(draws(0, N, &pending) == 0 && !pending);         // missing, not on their way
    uint64_t t0 = plat_now_ms();
    CHECK(!dispatch(0));
    CHECK(plat_now_ms() - t0 < 1000);
    while (trying()) plat_sleep_ms(1);
    int first = starts();
    CHECK(gone ? !first : first >= 2 && first <= 8);       // 0.4.5: two for each program
    CHECK(gfx_shader_failures() == N + 1);
#if HAS_LIMITS
    GfxTranslator t;
    gfx_shader_translator(&t);
    CHECK(t.down && !t.answers && t.started == t.lost && (gone || t.lost >= 2));
#endif
    if (gone) CHECK(lines("not found") >= 1);
    else {
        CHECK(lines("Your Windows doesn't fully support CET") >= 1);
#ifdef _WIN32
        CHECK(lines("exit code 0x80131506") >= 1);
#else
        CHECK(lines("exit code 134") >= 1);
#endif
    }
    CHECK(play(0, N, 3000, 1) == 0 && !dispatch(0));       // the pauses: 0.3, 0.6, then 1.2 s
    CHECK(starts() - first <= 5);
    CHECK(gfx_shader_failures() == N + 1);                 // each program counted once
    if (gone) CHECK(!plat_fs_rename(away, real_exe, 0));
    else mode("good");
    CHECK(play(0, 1, 15000, 1) == 1);
    CHECK(lines("answers again") == 1);
    // It is over: what is drawn or dispatched only once waits for its shader again.
    CHECK(gfx_shader_await(GFX_STAGE_FS, control, code[N - 1], LEN, &answers) != NULL && dispatch(0) != NULL);
    CHECK(play(0, N, 15000, 1) == N);
    CHECK(lines("gives no answer") <= 4 && n_said <= 12);
    CHECK(!lines("saved failed translation"));             // nothing is wrong with the programs
}

// It takes requests and never answers: the picture goes on, the process is ended, and the shaders come later.
static volatile int32_t returned;
static void dispatch_main(void *arg) { (void)arg; dispatch(0); plat_xchg32(&returned, 1); }
static void hang(const char *how) {
    mode(how);
    int pending;
    draws(0, 2, &pending);
    uint64_t t0 = plat_now_ms();
    plat_thread_spawn(dispatch_main, NULL, "dispatch", 0);
    while (!returned && plat_now_ms() - t0 < 30000) plat_sleep_ms(5);
    CHECK(returned);                                       // 3 s (9 s at work), and as long again for a process that never answers
    if (!returned) return;
    CHECK(play(0, 2, 30000, 0) == 0);
    CHECK(lines("no answer in ") >= 1);
#if HAS_LIMITS
    CHECK(lines(!strcmp(how, "spin") ? "and still at work" : "and it did nothing at the end") >= 1);
#endif
    for (int i = 0; i < 3000 && hung(); i++) plat_sleep_ms(5);
    CHECK(!hung());                                        // nobody asks meanwhile: the last one has had its time
    CHECK(starts() <= 3 * 4 * 2);                          // three programs, four times each, two processes at most
    mode("good");
    CHECK(play(0, 2, 15000, 1) == 2 && dispatch_until(0, 15000));
}

// A request larger than the pipe, to a process that never reads: the write waits, and ends with the process as a read does.
static void hang_write(void) {
    enum { BIG = 60000 };
    static uint8_t big[BIG], ctl[CONTROL_SIZE];
    uint32_t c1_off = 0x40, length = BIG;
    memcpy(ctl, control, CONTROL_SIZE), memcpy(ctl + 0x700, &c1_off, 4), memcpy(ctl + 0x704, &length, 4);
    big[0] = 200;
    mode("hang-first");
    uint64_t t0 = plat_now_ms();
    CHECK(!gfx_shader_get(GFX_STAGE_CS, ctl, big, BIG, NULL, &answers));
    CHECK(plat_now_ms() - t0 < 12000 && !hung());
#if HAS_LIMITS
    CHECK(lines("no answer in 3 s, and it did nothing at the end; asked for again in 0.3 s") == 1);   // the program was slow or stuck
#endif
    const GfxShader *g = NULL;
    for (int i = 0; i < 2000 && !g; i++) plat_sleep_ms(5), g = gfx_shader_get(GFX_STAGE_CS, ctl, big, BIG, NULL, &answers);
    CHECK(g && !lines("gives no answer"));
}

// A slow PC: it needs longer than its time, but it is at work. Nothing is lost, and no second process is started for it.
static void slow(void) {
    mode("slow-start 4500");
    uint64_t t0 = plat_now_ms();
    CHECK(dispatch(0) != NULL);
    CHECK(plat_now_ms() - t0 >= 4000);
    CHECK(starts() == 1 && !gfx_shader_failures() && !lines("no answer") && !lines("translation failed"));
}

// It dies on one program: that one alone is lost, asked for a few times more, then given up.
static void guilty(const char *how) {
    char m[32];
    snprintf(m, sizeof m, "%s %d", how, 1 + 5);
    mode(m);
    CHECK(play(0, 5, 15000, 1) == 5);
    draws(5, 6, &(int){0});
    CHECK(play(6, N, 20000, 1) == N - 6);
    uint64_t end = plat_now_ms() + 30000;
    for (int p; plat_now_ms() < end && !lines("given up"); plat_sleep_ms(5)) CHECK(!draws(5, 6, &p));
    int n = asked(1 + 5);
    CHECK(n >= 4 && n <= 8);                               // the first time and after three pauses, two processes at most
    CHECK(gfx_shader_failures() == 1);
    CHECK(!lines("gives no answer") && lines("translation failed") == 1 && lines("given up") == 1);
    draws(5, 6, &(int){0}), plat_sleep_ms(1500), draws(5, 6, &(int){0});
    CHECK(asked(1 + 5) == n);
    CHECK(lines("saved failed translation") == 1);         // SHADER_FAILURE_DUMP: one copy of it is enough
}

// Pictures with those four first, until every other program is there.
static void others_come(void) {
    int have = 0;
    for (uint64_t end = plat_now_ms() + 15000; have < N - 4 && plat_now_ms() < end; plat_sleep_ms(5)) have = draws(0, N, &(int){0});
    CHECK(have == N - 4);
    CHECK(lines("gives no answer") == 1 && lines("answers again") == 1);
}

// It dies on four programs in a row, which come first in every picture: taken for an outage, but the others do not wait
// behind them. One of the others is asked for first when the pause is over, and ends it.
static void guilty_row(void) {
    mode("die-up-to 4");
    play(0, 4, 15000, 0);
    CHECK(lines("gives no answer") == 1);
    others_come();
}

#if HAS_LIMITS
// The same four, and one of them is what the translator is tried with after the pause: nothing else is asked for (alone), or
// the first picture comes long after the pause and has them first (late). The new process answers and ends on it as before,
// and no other program waits for that: every pause after the first one is longer here than this test lasts.
static void guilty_trial(int late) {
    pause_ms[1] = pause_ms[2] = 600000;
    mode("die-up-to 4");
    uint64_t end = plat_now_ms() + 30000;
    for (; !lines("gives no answer") && plat_now_ms() < end; plat_sleep_ms(5)) draws(0, 4, &(int){0});
    CHECK(lines("gives no answer") == 1);
    if (late) while (plat_now_ms() < S.again_ms + pause_ms[0]) plat_sleep_ms(5);
    else for (int tried = 0; !tried && plat_now_ms() < end; plat_sleep_ms(5)) {
        draws(0, 4, &(int){0});
        for (int i = 1; i <= 4; i++) tried |= asked(i) % 2;   // a program ends two processes when it is asked for, one in a trial
        tried = tried && !trying();
    }
    others_come();
}

// An outage that four programs in a row began. The program of the trial after it ends its translator too, and meanwhile the
// translator kept for the picture's threads has answered one of them: the trial is over all the same.
static void trial_spare(void) {
    char keys[PATH_CAP + 40];
    int p;
    mode("good");
    snprintf(keys, sizeof keys, "%s/pipeline-keys.bin", folder);
    gfx_shader_record_at(keys);
    CHECK(play(20, 28, 15000, 1) == 8);
    gfx_shader_record_flush(1);
    for (int i = 0; i < MAX_SVC; i++) child_stop(&S.s[i]);
    gfx_shader_ready_start();
    for (int i = 0; i < 3000 && !(svc_spares() && !S.warming); i++) plat_sleep_ms(5);
    CHECK(svc_spares() == 1);
    for (int i = 0; i < MAX_SVC; i++) if (!S.s[i].spare) child_stop(&S.s[i]);
    mode("die-late 11");
    play(0, 4, 15000, 0);
    CHECK(S.outage == 1 && S.row >= ROW);
    for (uint64_t end = plat_now_ms() + 10000; !asked(11) && plat_now_ms() < end; plat_sleep_ms(2)) draws(10, 11, &p);
    CHECK(asked(11) && S.trier);
    CHECK(dispatch(0) != NULL && S.trier);                 // the spare one, while the trial's program runs
    for (int i = 0; i < 2000 && S.trier; i++) plat_sleep_ms(5);
    CHECK(!S.trier);
    mode("good");
    CHECK(play(32, N, 15000, 1) == N - 32);
}

// It hangs. When the pause is over a worker tries it with a program nobody has asked for before, and the picture's thread
// needs that very one: it is missing, as every other one is, whether that thread comes later or waits already.
static void hang_trial(void) {
    int p;
    mode("hang-start");
    play(0, 2, 30000, 0);
    CHECK(S.outage);
    for (int kind = 0; kind < 4; kind++) {                 // a draw, a dispatch; then both at the moment the trial begins
        for (int i = 0; i < 4000 && !svc_reachable(0); i++) plat_sleep_ms(5);
        CHECK(svc_reachable(0));
        if (kind % 2) gfx_shader_prefetch(GFX_STAGE_CS, control, code[CS + kind], LEN, &answers, NULL);
        else gfx_shader_get_async(GFX_STAGE_FS, control, code[10 + kind], LEN, &answers, &p);
        for (int i = 0; kind < 2 && i < 2000 && !S.trier; i++) plat_sleep_ms(1);
        if (kind < 2) CHECK(S.trier);
        uint64_t t0 = plat_now_ms();
        CHECK(!(kind % 2 ? dispatch(kind) : gfx_shader_await(GFX_STAGE_FS, control, code[10 + kind], LEN, &answers)));
        CHECK(plat_now_ms() - t0 < 1000);
        t0 = plat_now_ms();                                // the same code with other answers: its translation would wait
        GfxShaderAnswers other = answers;
        other.local[0] = 2, other.tex_type[0] = GFX_TEX_BUFFER;
        if (kind % 2) CHECK(!gfx_shader_get(GFX_STAGE_CS, control, code[CS + kind], LEN, NULL, &other));
        else CHECK(!gfx_shader_await(GFX_STAGE_FS, control, code[10 + kind], LEN, &other));   // a worker's, turned away
        CHECK(plat_now_ms() - t0 < 1000);
    }
    mode("good");
    CHECK(play(0, 16, 20000, 1) == 16);
    for (int i = 0; i < 4; i++) CHECK(dispatch_until(i, 10000));
}
#endif

// It starts and answers, but dies on every program: no program's own fault either, also for those lost before in an outage
// that is over. All of them come back.
static void no_work(void) {
    enum { FEW = 6 };
    mode("die");
    for (int i = 0; i < FEW; i++) CHECK(!dispatch(i));
    CHECK(lines("gives no answer") >= 1);
    mode("die-up-to 255");
    uint64_t end = plat_now_ms() + 20000;
    while (!lines("answers again") && plat_now_ms() < end) dispatch(0), plat_sleep_ms(5);
    int before = lines("gives no answer");
    while (lines("gives no answer") == before && plat_now_ms() < end)
        for (int i = 0; i < FEW; i++) CHECK(!dispatch(i));
    CHECK(lines("gives no answer") > before && !lines("given up"));
    mode("good");
    for (int i = 0; i < FEW; i++) CHECK(dispatch_until(i, 10000));
}

// It dies while nobody asks, or in the middle of its work: asked again at once, nothing is lost.
static void restart(const char *how) {
    mode(how);
    CHECK(play(0, N, 30000, 1) == N && dispatch_until(0, 10000));
    for (int i = 1; i < 6; i++) {
        plat_sleep_ms(150);                                // the process of the last answer has ended by now
        CHECK(dispatch(i) != NULL);
    }
    CHECK(!gfx_shader_failures() && !lines("gives no answer") && !lines("translation failed"));
}

// Lines that are no reply, and a reply that names another shader: no answer is taken for the wrong request.
static void out_of_step(void) {
    mode("noise");
    CHECK(play(0, N, 15000, 1) == N && !gfx_shader_failures());
    CHECK(starts() <= 3);
    int pending;
    for (int i = 0; i < N; i++) {                          // each under its own name in the cache
        const GfxShader *s = gfx_shader_get_async(GFX_STAGE_FS, control, code[i], LEN, &answers, &pending);
        Req r;
        CHECK(req_init(&r, GFX_STAGE_FS, control, code[i], LEN, NULL, &answers));
        CHECK(s && !memcmp(gfx_shader_key(s), r.key, 32));
    }
    mode("twice");                                         // each answer comes twice: the second one is not the next's
    for (int i = 0; i < 4; i++) CHECK(dispatch(i) != NULL);
    CHECK(!gfx_shader_failures());
    mode("other-key");
    CHECK(!dispatch(4) && lines("it answered for another shader") == 1);
    mode("good");
    CHECK(dispatch_until(4, 10000));
}

// What the translator itself says of a program is final; a missing file is not.
static void said_no(void) {
    mode("refuse");
    CHECK(play(0, 3, 10000, 0) == 0);
    mode("good");
    uint64_t end = plat_now_ms() + 2500;
    for (int p; plat_now_ms() < end; plat_sleep_ms(5)) CHECK(!draws(0, 3, &p) && !p);
    CHECK(asked(1) == 1 && gfx_shader_failures() == 3 && lines("NotSupportedException") == 3);
    mode("no-output");
    CHECK(play(3, 6, 10000, 0) == 0 && !dispatch(0) && gfx_shader_failures() == 7);
    mode("good");
    CHECK(play(3, 6, 10000, 1) == 3 && dispatch_until(0, 10000));
}

// hwaoi --prepare-shaders with the programs met in play as its seed.
static int put(const char *name, const void *head, size_t hn, const void *body, size_t n) {
    char p[PATH_CAP + 40];
    snprintf(p, sizeof p, "%s/%s", folder, name);
    FILE *f = fopen(p, "wb");
    int ok = f && fwrite(head, 1, hn, f) == hn && fwrite(body, 1, n, f) == n;
    return f && !fclose(f) && ok;
}
static void prepare(const char *how) {
    char keys[PATH_CAP + 120], hex[65];
    mode("good");
    snprintf(keys, sizeof keys, "%s/pipeline-keys.bin", folder);
    gfx_shader_record_at(keys);
    CHECK(play(0, 8, 15000, 1) == 8);
    RecHeader ans = {{'T','O','T','K','S','A','N','S'}, ANS_VERSION, ANS_REC}, prg = {{'T','O','T','K','S','P','R','G'}, PRG_VERSION, 0};
    CHECK(put("seed-answers.bin", &ans, sizeof ans, RC.ans.p, RC.ans.n) && put("seed-programs.bin", &prg, sizeof prg, RC.prg.p, RC.prg.n));
    int one = !strcmp(how, "prepare-one"), pending;
    key_hex(gfx_shader_key(gfx_shader_get_async(GFX_STAGE_FS, control, code[0], LEN, &answers, &pending)), hex);
    gfx_shader_drop_memory();
    if (one) snprintf(keys, sizeof keys, "%s/%s.spv", cache_dir, hex), plat_file_delete(keys);   // the rest is cached
    else strcat(cache_dir, "-2"), plat_file_mkdir_p(cache_dir);   // a new translator: nothing of it is cached
    for (int i = 0; i < MAX_SVC; i++) child_stop(&S.s[i]);
    mode(one ? "refuse" : !strcmp(how, "prepare-dead") ? "die" : "good");
    int rc = gfx_shader_prepare_seed(folder, 4, 2);
    CHECK(rc == !strcmp(how, "prepare-dead"));
    CHECK(gfx_shader_failures() == (uint64_t)(one ? 1 : rc ? 8 : 0));
}

// The translators kept ready: one that does not start is not started again for each of their programs.
static void ready(void) {
    char keys[PATH_CAP + 40];
    mode("good");
    snprintf(keys, sizeof keys, "%s/pipeline-keys.bin", folder);
    gfx_shader_record_at(keys);
    CHECK(play(0, 8, 15000, 1) == 8);
    gfx_shader_record_flush(1);
    for (int i = 0; i < MAX_SVC; i++) child_stop(&S.s[i]);
    int before = starts();
    mode("die");
    gfx_shader_ready_start();
    for (int i = 0; i < 3000 && starts() - before < 2; i++) plat_sleep_ms(5);
    plat_sleep_ms(1500);                                   // 0.4.5: one for each of up to nine programs
    CHECK(starts() - before == 2);
}

// An outage while the translator kept for the waiting threads still runs: the workers may not use it, and do not wait for
// it either.
static void spare(void) {
    char keys[PATH_CAP + 40], away[PATH_CAP + 8];
    mode("good");
    snprintf(away, sizeof away, "%s.away", real_exe);
    snprintf(keys, sizeof keys, "%s/pipeline-keys.bin", folder);
    gfx_shader_record_at(keys);
    CHECK(play(0, 8, 15000, 1) == 8);
    gfx_shader_record_flush(1);
    for (int i = 0; i < MAX_SVC; i++) child_stop(&S.s[i]);
    gfx_shader_ready_start();
    for (int i = 0; i < 3000 && !(svc_spares() && !S.warming); i++) plat_sleep_ms(5);
    CHECK(svc_spares() == 1);
    for (int i = 0; i < MAX_SVC; i++) if (!S.s[i].spare) child_stop(&S.s[i]);
#ifdef _WIN32
    strcpy(xlate_exe, away);                               // a running program's file stays where it is
#else
    CHECK(!plat_fs_rename(real_exe, away, 0));
#endif
    CHECK(play(8, 16, 15000, 0) == 0 && lines("not found") >= 1);
    CHECK(dispatch(0) != NULL);                            // the picture's threads still have theirs
#ifdef _WIN32
    strcpy(xlate_exe, real_exe);
#else
    CHECK(!plat_fs_rename(away, real_exe, 0));
#endif
    CHECK(play(8, 16, 15000, 1) == 8);
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    strcpy(folder, argv[1]), strcpy(xlate_exe, argv[2]), strcpy(real_exe, argv[2]);
    snprintf(cache_dir, sizeof cache_dir, "%s/cache", folder);
    const char *what = argv[3];
#if HAS_LIMITS
    // Short where a process hangs; elsewhere no slow start of one may be taken for that.
    answer_ms = hello_ms = strstr(what, "hang") || !strcmp(what, "spin") || !strcmp(what, "slow") ? 3000 : 15000;
    pause_ms[0] = 300, pause_ms[1] = 600, pause_ms[2] = 1200;
#endif
    paths_once.state = 2;                                  // no configuration lookup
    memset(xlate_id, 0x80, sizeof xlate_id);
    char p[PATH_CAP + 16];
    snprintf(p, sizeof p, "%s/starts", folder), plat_file_mkdir_p(p);
    snprintf(p, sizeof p, "%s/asked", folder), plat_file_mkdir_p(p);
    snprintf(p, sizeof p, "%s/hung", folder), plat_file_mkdir_p(p);
    plat_file_mkdir_p(cache_dir);
    CHECK(plat_setenv("AOD_STAND_IN", folder));
    uint32_t c1_off = LEN - 16, length = LEN, local = 1;
    memcpy(control + 0x700, &c1_off, 4), memcpy(control + 0x704, &length, 4);
    for (int i = 0; i < 3; i++) memcpy(control + 0x748 + 4 * i, &local, 4);
    for (int i = 0; i < N + 20; i++) code[i][i < N ? CODE_SKIP : 0] = (uint8_t)(1 + i);
    answers.local[0] = answers.local[1] = answers.local[2] = 1;
    if (!strcmp(what, "dead")) dead(0);
    else if (!strcmp(what, "gone")) dead(1);
    else if (!strcmp(what, "hang") || !strcmp(what, "hang-start") || !strcmp(what, "spin")) hang(what);
    else if (!strcmp(what, "slow")) slow();
    else if (!strcmp(what, "hang-write")) hang_write();
    else if (!strcmp(what, "die-on") || !strcmp(what, "hang-on")) guilty(what);
    else if (!strcmp(what, "die-row")) guilty_row();
    else if (!strcmp(what, "die-work")) no_work();
#if HAS_LIMITS
    else if (!strcmp(what, "die-row-alone")) guilty_trial(0);
    else if (!strcmp(what, "die-row-late")) guilty_trial(1);
    else if (!strcmp(what, "trial-spare")) trial_spare();
    else if (!strcmp(what, "hang-trial")) hang_trial();
#endif
    else if (!strcmp(what, "die-idle")) restart(what);
    else if (!strcmp(what, "die-after")) restart("die-after 3");
    else if (!strcmp(what, "step")) out_of_step();
    else if (!strcmp(what, "no")) said_no();
    else if (!strncmp(what, "prepare", 7)) prepare(what);
    else if (!strcmp(what, "ready")) ready();
    else if (!strcmp(what, "spare")) spare();
    else return 2;
    fflush(stderr);
    printf("%s\n", fails ? "FAIL" : "ok"), fflush(stdout);
    plat_exit(fails ? 1 : 0);                              // whatever a thread still waits for
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class TranslatorLost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-xlate-lost-", ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        runtime = ROOT / "runtime"
        limits = "static uint32_t answer_ms" in (runtime / "gfx_shader.c").read_text(encoding="utf-8")
        (tmp / "fixture.c").write_text(f"#define HAS_LIMITS {int(limits)}\n" + FIXTURE, encoding="utf-8")
        (tmp / "stand_in.c").write_text(STAND_IN, encoding="utf-8")
        cls.exe, cls.stand_in = (tmp / (name + aod_toolchain.EXE) for name in ("fixture", "stand_in"))
        for command in ([str(CC), "-O1", str(tmp / "stand_in.c"), "-o", str(cls.stand_in)],
                        [str(CC), "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections",
                         *aod_toolchain.platform_include(tmp / "include"), "-I", str(runtime), str(tmp / "fixture.c"),
                         str(runtime / "sha256.c"), str(runtime / "platform" / aod_toolchain.PLATFORM_C),
                         str(runtime / "platform/common.c"), "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS,
                         "-o", str(cls.exe)]):
            built = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            assert built.returncode == 0, built.stdout + built.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def case(self, name):
        folder = Path(self.tmp.name) / name
        folder.mkdir()
        exe = folder / ("totk_xlate" + aod_toolchain.EXE)  # its own: one case takes it away
        exe.write_bytes(self.stand_in.read_bytes())
        os.chmod(exe, 0o755)
        env = dict(os.environ, DKB_SHADER_FAILURE_DUMP=str(folder / "dump"))   # as the launcher starts the game
        run = subprocess.run([str(self.exe), str(folder), str(exe), name], env=env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr[-6000:])

    def test_one_that_dies_at_its_start(self):
        self.case("dead")

    def test_one_that_is_gone(self):
        self.case("gone")

    def test_one_that_never_answers(self):
        self.case("hang")

    def test_one_that_never_reads(self):
        self.case("hang-start")

    def test_one_that_never_reads_a_large_request(self):
        self.case("hang-write")

    def test_one_that_works_for_ever(self):
        self.case("spin")

    def test_one_that_is_slow_is_waited_for(self):
        self.case("slow")

    def test_a_program_it_dies_on_costs_only_that_program(self):
        self.case("die-on")

    def test_a_program_it_hangs_on_costs_only_that_program(self):
        self.case("hang-on")

    def test_programs_it_dies_on_in_a_row_do_not_hold_up_the_others(self):
        self.case("die-row")

    def test_a_trial_that_one_of_them_ends_does_not_either(self):
        for name in ("die-row-alone", "die-row-late"):
            with self.subTest(name):
                self.case(name)

    def test_one_that_dies_on_every_program_loses_none(self):
        self.case("die-work")

    def test_a_trial_ends_whatever_else_was_answered_meanwhile(self):
        self.case("trial-spare")

    def test_the_picture_does_not_wait_for_a_trial(self):
        self.case("hang-trial")

    def test_one_that_dies_while_idle_is_started_again(self):
        self.case("die-idle")

    def test_one_that_dies_after_some_answers_is_started_again(self):
        self.case("die-after")

    def test_no_answer_is_taken_for_another_request(self):
        self.case("step")

    def test_its_own_no_is_final_and_a_missing_file_is_not(self):
        self.case("no")

    def test_the_preparation_says_when_nothing_was_translated(self):
        self.case("prepare")
        self.case("prepare-dead")
        self.case("prepare-one")   # one program it refuses, the others cached: they are prepared

    def test_the_translators_kept_ready_do_not_try_again_and_again(self):
        self.case("ready")

    def test_an_outage_ends_while_the_spare_translator_runs(self):
        self.case("spare")


if __name__ == "__main__":
    unittest.main()
