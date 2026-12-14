"""Pictures made between the movies' own (MOVIE_SMOOTH, GitHub #36): runtime/movie_smooth.c on drawn pictures.

Compiles it with a few threads of the system's and gives it pictures whose motion is known: what it makes in between must
be the picture drawn at half the way, closer by far than the mean of the two; a small bright thing over a still wall must
not vanish (a free search at the middle steps over it); nothing is made at the first picture, at a change of scene and
after a reset. Also checks how ov_movie.c uses it. No game and no game data.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


FIXTURE = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "movie_smooth.h"
#include "platform/platform.h"

// ---- the few calls of platform.h it makes
#ifdef _WIN32
#include <windows.h>
struct PlatThread { HANDLE h; PlatThreadFn fn; void *arg; };
static DWORD WINAPI enter(void *p) { PlatThread *t = p; t->fn(t->arg); return 0; }
PlatThread *plat_thread_new(PlatThreadFn fn, void *arg, const char *name) {
    (void)name;
    PlatThread *t = calloc(1, sizeof *t);
    t->fn = fn, t->arg = arg, t->h = CreateThread(NULL, 0, enter, t, 0, NULL);
    return t;
}
void plat_thread_join(PlatThread *t) { WaitForSingleObject(t->h, INFINITE), CloseHandle(t->h), free(t); }
void plat_mutex_init(PlatMutex *m) { InitializeSRWLock((SRWLOCK *)m); }
void plat_mutex_lock(PlatMutex *m) { AcquireSRWLockExclusive((SRWLOCK *)m); }
void plat_mutex_unlock(PlatMutex *m) { ReleaseSRWLockExclusive((SRWLOCK *)m); }
void plat_cond_init(PlatCond *c) { InitializeConditionVariable((CONDITION_VARIABLE *)c); }
void plat_cond_wait(PlatCond *c, PlatMutex *m) { SleepConditionVariableSRW((CONDITION_VARIABLE *)c, (SRWLOCK *)m, INFINITE, 0); }
void plat_cond_signal(PlatCond *c) { WakeConditionVariable((CONDITION_VARIABLE *)c); }
void plat_cond_broadcast(PlatCond *c) { WakeAllConditionVariable((CONDITION_VARIABLE *)c); }
#else
#include <pthread.h>
struct PlatThread { pthread_t h; PlatThreadFn fn; void *arg; };
static void *enter(void *p) { PlatThread *t = p; t->fn(t->arg); return NULL; }
PlatThread *plat_thread_new(PlatThreadFn fn, void *arg, const char *name) {
    (void)name;
    PlatThread *t = calloc(1, sizeof *t);
    t->fn = fn, t->arg = arg, pthread_create(&t->h, NULL, enter, t);
    return t;
}
void plat_thread_join(PlatThread *t) { pthread_join(t->h, NULL), free(t); }
void plat_mutex_init(PlatMutex *m) { m->p = malloc(sizeof(pthread_mutex_t)), pthread_mutex_init(m->p, NULL); }
void plat_mutex_lock(PlatMutex *m) { pthread_mutex_lock(m->p); }
void plat_mutex_unlock(PlatMutex *m) { pthread_mutex_unlock(m->p); }
void plat_cond_init(PlatCond *c) { c->p = malloc(sizeof(pthread_cond_t)), pthread_cond_init(c->p, NULL); }
void plat_cond_wait(PlatCond *c, PlatMutex *m) { pthread_cond_wait(c->p, m->p); }
void plat_cond_signal(PlatCond *c) { pthread_cond_signal(c->p); }
void plat_cond_broadcast(PlatCond *c) { pthread_cond_broadcast(c->p); }
#endif

// ---- pictures: a wall of soft random patches, seen from x, y; a ball; where the scene is another one, another wall
enum { W = 640, H = 360, N = W * H * 3 / 2 };
static uint32_t noise(uint32_t v) { v ^= v >> 15, v *= 0x2c1b3c6du, v ^= v >> 12, v *= 0x297a2d39u; return v ^ v >> 15; }
static int wall(int scene, int x, int y, int grain) {   // between the values at the corners of its patch
    int gx = x >> grain, gy = y >> grain, fx = x & ((1 << grain) - 1), fy = y & ((1 << grain) - 1), one = 1 << grain;
#define AT(i, j) (int)(noise((uint32_t)((gx + i) * 7919 + (gy + j) * 104729 + scene * 1299709)) & 127)
    return ((AT(0, 0) * (one - fx) + AT(1, 0) * fx) * (one - fy) + (AT(0, 1) * (one - fx) + AT(1, 1) * fx) * fy) >> (2 * grain);
}
static void draw(uint8_t *p, int scene, int x, int y, int bx, int by, int r) {   // r 0: no ball
    for (int j = 0; j < H; j++)
        for (int i = 0; i < W; i++) {
            int in = (i - bx) * (i - bx) + (j - by) * (j - by) < r * r;
            p[j * W + i] = (uint8_t)(in ? 235 - wall(9, i - bx, j - by, 3) / 4 : 30 + wall(scene, i + x + 4096, j + y + 4096, 4));
        }
    for (int j = 0; j < H / 2; j++)
        for (int i = 0; i < W / 2; i++) {
            int in = (2 * i - bx) * (2 * i - bx) + (2 * j - by) * (2 * j - by) < r * r;
            p[W * H + j * W + 2 * i] = (uint8_t)(in ? 60 : 100 + wall(scene + 20, 2 * i + x + 4096, 2 * j + y + 4096, 5) / 4);
            p[W * H + j * W + 2 * i + 1] = (uint8_t)(in ? 200 : 120);
        }
}
static double off(const uint8_t *a, const uint8_t *b, int from, int n) {   // mean square difference
    double e = 0;
    for (int i = from; i < from + n; i++) e += (a[i] - b[i]) * (a[i] - b[i]);
    return e / n;
}
static uint8_t a[N], b[N], half[N], mid[N], mean[N];
static int fails;
#define CHECK(x) do { if (!(x)) printf("line %d: %s\n", __LINE__, #x), fails++; } while (0)

// The pair (a, b) after a fresh start; the true picture is in half.
static void between(MovieSmooth *s, const char *what, double least) {
    movie_smooth_reset(s);
    memset(mid, 77, N);
    CHECK(!movie_smooth_next(s, a, mid));       // the first picture has none before it
    CHECK(movie_smooth_next(s, b, mid));
    for (int i = 0; i < N; i++) mean[i] = (uint8_t)((a[i] + b[i] + 1) >> 1);
    double made = off(mid, half, 0, W * H), blend = off(mean, half, 0, W * H), tint = off(mid, half, W * H, W * H / 2);
    printf("%s: off by %.2f, the mean of the two by %.2f, colour %.2f\n", what, made, blend, tint);
    CHECK(made * least < blend);
    CHECK(tint < 30);
}
int main(void) {
    CHECK(!movie_smooth_new(100, 100, 1) && !movie_smooth_new(1000, 560, 1) && !movie_smooth_new(1920, 8192, 1));
    for (int threads = 1; threads <= 4; threads += 3) {
        MovieSmooth *s = movie_smooth_new(W, H, threads);
        if (!s) return 2;
        draw(a, 1, 0, 0, 0, 0, 0), draw(half, 1, 12, -4, 0, 0, 0), draw(b, 1, 24, -8, 0, 0, 0);
        between(s, "a camera that turns", 20);
        draw(a, 1, 0, 0, 200, 150, 40), draw(half, 1, 0, 0, 216, 158, 40), draw(b, 1, 0, 0, 232, 166, 40);
        between(s, "a ball over a wall that stands still", 3);
        draw(a, 1, 0, 0, 200, 150, 40), draw(half, 1, 10, 0, 212, 150, 40), draw(b, 1, 20, 0, 224, 150, 40);
        between(s, "a ball and the camera the other way", 4);
        int lit = 0, want = 0;   // the ball is there: as many bright pixels as there should be
        for (int i = 0; i < W * H; i++) lit += mid[i] > 190, want += half[i] > 190;
        CHECK(want > 4000 && lit > want * 9 / 10 && lit < want * 11 / 10);
        // the same whatever the number of threads
        static uint8_t first[N];
        if (threads == 1) memcpy(first, mid, N);
        else CHECK(!memcmp(first, mid, N));
        // another scene: nothing to show in between, and the one after it goes on
        draw(half, 5, 300, 90, 0, 0, 0);
        CHECK(!movie_smooth_next(s, half, mid));
        draw(half, 5, 306, 90, 0, 0, 0);
        CHECK(movie_smooth_next(s, half, mid));
        CHECK(!movie_smooth_next(s, half, mid));   // a picture twice: nothing moved
        movie_smooth_free(s);
    }
    movie_smooth_free(NULL);
    puts(fails ? "failed" : "movie smooth fixture passed");
    return fails != 0;
}
'''


# ov_movie.c's own pacing, with a game like HWAoI's: it takes every picture it gets, holds up to KEEP of them and shows
# each at its time, two seconds after it took the first.
PACING = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
enum { OUT_MAX = 12, MOVIE_FLAG_EOS = 4, MOVIE_EV_OUTPUT = 1, KEEP = 10 };
typedef struct { int index; unsigned flags; int64_t time; } Ready;
typedef struct { uint64_t handed, dropped; } MovieStats;
typedef struct { int nout, out_held[OUT_MAX], ndecoded, nready, busy; void *smooth; Ready decoded[OUT_MAX], ready[OUT_MAX];
                 unsigned owed; uint64_t t0; int64_t pts0; MovieStats st; int work; } Movie;
static int pace_on(void) { return 1; }
static void plat_cond_signal(int *c) { (void)c; }
%s
int main(void) {
    static Movie m = {.nout = OUT_MAX};
    Ready game[OUT_MAX];
    int ngame = 0, shown = 0, next = 0;
    int64_t start = -1;
    for (uint64_t tick = 1; tick < 900; tick++) {
        uint64_t now = tick * 16666667ull;
        for (int i = 0; i < m.nout && m.ndecoded < 2; i++)   // the decoder: 60 pictures a second, as many as there is room for
            if (!m.out_held[i]) m.out_held[i] = 1, m.decoded[m.ndecoded++] = (Ready){i, 0, (int64_t)next++ * 16683};
        release_due(&m, now);
        while (m.nready && ngame < KEEP) {
            if (start < 0) start = (int64_t)now / 1000 + 2000000;
            game[ngame++] = m.ready[0], memmove(m.ready, m.ready + 1, (size_t)--m.nready * sizeof *m.ready);
        }
        while (ngame && start >= 0 && (int64_t)now / 1000 >= start + game[0].time)
            shown++, m.out_held[game[0].index] = 0, memmove(game, game + 1, (size_t)--ngame * sizeof *game);
    }
    printf("%%d shown, %%d dropped\n", shown, (int)m.st.dropped);
    return !(m.st.dropped == 0 && shown > 750);
}
'''


class MovieSmooth(unittest.TestCase):
    def test_none_is_dropped_while_the_game_has_pictures_to_show(self):
        cc = compiler()
        if not cc:
            self.skipTest("no clang (set AOD_TEST_CC)")
        movie = (ROOT / "runtime/ov_movie.c").read_text(encoding="utf-8")
        part = movie[movie.index("static uint64_t due_at("):movie.index("void movie_tick(Cpu *c) {")]
        with tempfile.TemporaryDirectory(prefix="aod-movie-pace-") as temp:
            src, exe = Path(temp) / "pace.c", Path(temp) / ("pace" + (".exe" if os.name == "nt" else ""))
            src.write_text(PACING % part, encoding="utf-8")
            subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Wno-unused-parameter", str(src), "-o", str(exe)], check=True)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_the_picture_in_between(self):
        cc = compiler()
        if not cc:
            self.skipTest("no clang (set AOD_TEST_CC)")
        with tempfile.TemporaryDirectory(prefix="aod-movie-smooth-") as temp:
            src, exe = Path(temp) / "fixture.c", Path(temp) / ("fixture" + (".exe" if os.name == "nt" else ""))
            src.write_text(FIXTURE, encoding="utf-8")
            extra = [] if os.name == "nt" else ["-pthread", "-D_GNU_SOURCE"]
            subprocess.run([cc, "-O2", "-march=x86-64-v3", "-Wall", "-Wextra", "-Wno-unused-parameter", "-I", str(ROOT / "runtime"),
                            str(ROOT / "runtime/movie_smooth.c"), str(src), "-o", str(exe), *extra], check=True)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)
            print(run.stdout, end="")
            if run.returncode < 0 or run.returncode == 0xC000001D:   # an old processor without AVX2
                self.skipTest("the processor has no AVX2")
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_the_movie_player_uses_it(self):
        movie = (ROOT / "runtime/ov_movie.c").read_text(encoding="utf-8")
        worker = movie[movie.index("static void worker(void *arg) {"):movie.index("static int quiesce(Movie *m) {")]
        # The picture in between goes into the queue before the one it leads to, at the time halfway.
        first = worker.index("push_decoded(m, between, 0, m->smooth_time + (p.time - m->smooth_time) / 2, frame_bytes(m));")
        self.assertLess(first, worker.index("push_decoded(m, slot, 0, p.time, frame_bytes(m));"))
        # Both pictures need a buffer before the worker takes the input that gives them, or the queue could stand still.
        self.assertIn("int want = (p->size > 0 ? m->smooth ? 2 : 1 : 0) +", movie)
        self.assertIn("m->smooth_fresh = 1;", movie[movie.index("static void reset_queues(Movie *m) {"):])
        config = (ROOT / "runtime/cfg.c").read_text(encoding="utf-8")
        self.assertIn('{"MOVIE_SMOOTH", "0", "0|1", LIVE}', config)


if __name__ == "__main__":
    unittest.main()
