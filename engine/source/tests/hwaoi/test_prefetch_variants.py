"""Two prefetched shaders per compute program (GitHub #83 and #85).

A compute program is translated when the game registers it, with guessed answers, so that its pipeline is built before
its first dispatch (vk_exec_draw.c vk_exec_program_registered). 26 of the game's compute programs are also dispatched
with a typed answer set, among them 11 of the 30 largest shaders, which take the driver seconds each: with one guess
those were built on the drawing thread at a battle's first frame. This compiles the real gfx_shader.c with a fixture
whose shaders are already in the memory cache (no translator, no worker thread, no game) and checks that the second
guess is prefetched after the first, from gfx_shader_prefetch and from a queued job alike, only when the first
translation read a slot where the two differ, and that a dispatch finds either shader in the alternate table.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC

FIXTURE = r'''
#define plat_child_start fixture_child_start
#define plat_child_stop fixture_child_stop
#define plat_child_write fixture_child_write
#define plat_child_read fixture_child_read
#define plat_thread_new fixture_thread_new
#define plat_thread_spawn fixture_thread_spawn
#include "gfx_shader.c"
#include "sha256.h"

static void forbidden(const char *name) { fprintf(stderr, "forbidden in this fixture: %s\n", name); abort(); }
PlatChild *fixture_child_start(const char *a, const char *b, uint32_t *e) {
    (void)a; (void)b; (void)e; forbidden("translator process"); return NULL;
}
void fixture_child_stop(PlatChild *p) { (void)p; forbidden("translator stop"); }
int fixture_child_write(PlatChild *p, const void *d, size_t n) { (void)p; (void)d; (void)n; forbidden("translator write"); return 0; }
long fixture_child_read(PlatChild *p, void *d, size_t n) { (void)p; (void)d; (void)n; forbidden("translator read"); return 0; }
PlatThread *fixture_thread_new(PlatThreadFn fn, void *arg, const char *name) { (void)fn; (void)arg; (void)name; return NULL; }
int fixture_thread_spawn(PlatThreadFn fn, void *arg, const char *name, size_t size) {
    (void)fn; (void)arg; (void)name; (void)size; forbidden("background thread"); return 0;
}
const char *cfg_get(const char *name) { return !strcmp(name, "TOTK_SPIRV_TRIM") ? "0" : NULL; }
void rt_log(const char *format, ...) { (void)format; }
_Noreturn void rt_fatal(const char *format, ...) { (void)format; forbidden("runtime fatal"); abort(); }
void rt_sha256(const void *data, size_t size, uint8_t out[32]) { sha256(data, size, out); }
int kern_core_away(void) { return 0; }
void kern_core_back(int *away) { (void)away; }
uint64_t perf_begin(void) { forbidden("translation timing"); return 0; }
void perf_end(int kind, uint64_t start) { (void)kind; (void)start; forbidden("translation timing"); }

extern const GfxShader *hooked[16];   // hook.c: gfx_shader_prefetched's calls, in order
extern int n_hooked;

static int fails;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); fails++; } } while (0)

static uint8_t control[CONTROL_SIZE];

static void program(uint8_t code[64], uint8_t seed) {
    for (int i = 0; i < 64; i++) code[i] = (uint8_t)(seed + i);
}

static Req request(const uint8_t code[64], const GfxShaderAnswers *a) {
    Req r;
    if (!req_init(&r, GFX_STAGE_CS, control, code, 64, NULL, a)) forbidden("req_init");
    return r;
}

static void learn(const uint8_t code[64], uint32_t slots) {   // the use mask a translation of the code recorded
    Req r = request(code, NULL);
    UseMask m = {slots, 0, 0};
    plat_mutex_lock(&cache_lock);
    use_put(r.code_hash, 1, &m);
    plat_mutex_unlock(&cache_lock);
}

static GfxShader *translated(const uint8_t code[64], const GfxShaderAnswers *a, const char *queried) {
    Req r = request(code, a);
    if (!r.final) forbidden("use mask not learned");
    GfxShader *s = calloc(1, sizeof *s);
    char js[128];
    snprintf(js, sizeof js, "{\"tex_queried\":[%s],\"img_queried\":[]}", queried);
    memcpy(s->key, r.key, 32), memcpy(s->iid, r.iid, 32);
    s->stage = GFX_STAGE_CS, s->reflection = strdup(js), s->reflection_size = strlen(js);
    s->res[GFX_RES_TEX] = calloc(1, sizeof(GfxShaderRes)), s->nres[GFX_RES_TEX] = 1;   // it reads buffer textures
    s->res[GFX_RES_TEX][0].type = SAMPLER_BUFFER, s->res[GFX_RES_TEX][0].slot = -1;
    return mem_insert(s);
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    strcpy(cache_dir, argv[1]);
    paths_once.state = 2;                                  // no executable or configuration lookup
    for (unsigned i = 0; i < sizeof xlate_id; i++) xlate_id[i] = (uint8_t)(0x80 + i);
    for (unsigned i = 0; i < sizeof host_sg / sizeof *host_sg; i++) host_sg[i] = 32;
    plat_file_mkdir_p(cache_dir);
    uint32_t c1_off = 48, length = 64;
    memcpy(control + 0x700, &c1_off, 4), memcpy(control + 0x704, &length, 4);

    GfxShaderAnswers buffers, typed;                       // vk_exec_program_registered's two guesses
    memset(&buffers, 0, sizeof buffers);
    buffers.local[0] = 64, buffers.local[1] = buffers.local[2] = 1;
    memset(buffers.tex_type, GFX_TEX_BUFFER, sizeof buffers.tex_type);
    typed = buffers;
    typed.tex_type[0] = typed.tex_type[1] = GFX_TEX_BUFFER_UINT;
    typed.tex_type[2] = GFX_TEX_3D, typed.tex_type[29] = GFX_TEX_BUFFER_SINT;

    // 1. A large program that reads slots 0 and 29: both shaders are prefetched, the typed one after the first.
    uint8_t big[64];
    program(big, 1);
    learn(big, 1u << 0 | 1u << 29);
    GfxShader *plain = translated(big, &buffers, "0,29"), *twin = translated(big, &typed, "0,29");
    CHECK(plain != twin);
    CHECK(gfx_shader_prefetch(GFX_STAGE_CS, control, big, 64, &buffers, &typed) == 0);
    CHECK(n_hooked == 2 && hooked[0] == plain && hooked[1] == twin);

    // A dispatch's answers name another key than either guess (a 2D image at slot 0, a 2D texture at an unread slot),
    // and take the shader whose guess agrees on what it read.
    GfxShaderAnswers seen = typed;
    seen.img_type[0] = GFX_TEX_2D, seen.img_format[0] = 1, seen.tex_type[5] = GFX_TEX_2D;
    Req r = request(big, &seen);
    CHECK(!mem_find(r.key));
    CHECK(alt_get(&r, &seen) == twin);
    seen = buffers;
    seen.img_type[0] = GFX_TEX_2D, seen.img_format[0] = 1;
    r = request(big, &seen);
    CHECK(alt_get(&r, &seen) == plain);
    seen.tex_type[0] = GFX_TEX_2D;                         // neither guess: the dispatch translates it
    r = request(big, &seen);
    CHECK(alt_get(&r, &seen) == NULL);

    // 2. A program that reads only slot 5, where the guesses agree: the second guess is not prefetched.
    uint8_t small[64];
    program(small, 100);
    learn(small, 1u << 5);
    GfxShader *one = translated(small, &buffers, "5");
    n_hooked = 0;
    CHECK(gfx_shader_prefetch(GFX_STAGE_CS, control, small, 64, &buffers, &typed) == 0);
    CHECK(n_hooked == 1 && hooked[0] == one);
    CHECK(!also_needed(one, &typed, &buffers) && also_needed(plain, &typed, &buffers));

    // 3. A queued prefetch job with a second guess (job_run, as a worker runs it) queues the typed one after it.
    uint8_t mid[64];
    program(mid, 200);
    learn(mid, 1u << 1);
    GfxShader *mid_plain = translated(mid, &buffers, "1"), *mid_twin = translated(mid, &typed, "1");
    XJob *j = calloc(1, sizeof *j);
    j->stage = GFX_STAGE_CS, j->r = request(mid, &buffers), j->a = buffers, j->queue = XQ_GUESS;
    j->has_also = 1, j->also = typed;
    j->control = malloc(CONTROL_SIZE), j->code = malloc(64);
    memcpy(j->control, control, CONTROL_SIZE), memcpy(j->code, mid, 64);
    j->r.c1 = j->code + 48;
    n_hooked = 0;
    job_run(j);
    CHECK(n_hooked == 2 && hooked[0] == mid_plain && hooked[1] == mid_twin);
    seen = typed;
    seen.img_type[0] = GFX_TEX_2D, seen.img_format[0] = 1;
    r = request(mid, &seen);
    CHECK(alt_get(&r, &seen) == mid_twin);

    // 4. The table: one shader more than it holds of a code replaces the oldest; another code in the same bucket keeps
    // its own entry.
    GfxShaderAnswers third = buffers, more = buffers;
    third.tex_type[0] = GFX_TEX_2D;
    for (int i = 0; i < ALT_WAYS - 2; i++) {               // these two answer sets no request below has
        more.tex_type[0] = more.tex_type[1] = more.tex_type[29] = (uint8_t)(GFX_TEX_1D + i);
        alt_put(r.code_hash, &more, i ? plain : twin);     // any shader that reads slot 0 serves here
    }
    uint8_t last[64];
    program(last, 150);
    learn(last, 1u << 0);
    GfxShader *fifth = translated(last, &third, "0");
    alt_put(r.code_hash, &third, fifth);
    Req q = r;
    CHECK(alt_get(&q, &buffers) == NULL);                  // mid_plain went
    CHECK(alt_get(&q, &typed) == mid_twin);
    CHECK(alt_get(&q, &third) == fifth);
    uint8_t other[32];
    memcpy(other, r.code_hash, 32), other[31] ^= 1;        // same bucket (bytes 0 and 1), another code
    alt_put(other, &buffers, one);
    CHECK(alt_get(&q, &typed) == mid_twin);
    memcpy(q.code_hash, other, 32);
    CHECK(alt_get(&q, &buffers) == one);

    // 5. A program the game is known to use is queued by vk_known.c, before the guesses. A guess for the same answers is
    // that job, and its second guess goes with it; when a worker has the job in hand already, the second one is queued.
    X.started = 1;                                         // workers that never come: the jobs stay where they are
    uint8_t known[64];
    program(known, 50);
    learn(known, 1u << 0);
    Req k = request(known, &buffers);
    int pending = 0;
    t_queue = XQ_KNOWN;
    CHECK(get_async_one(k, GFX_STAGE_CS, control, known, &buffers, &pending) == NULL && pending == 1);
    t_queue = XQ_DEMAND;
    XJob *kj = X.head[XQ_KNOWN];
    CHECK(kj && !kj->has_also && !X.head[XQ_GUESS]);
    CHECK(gfx_shader_prefetch(GFX_STAGE_CS, control, known, 64, &buffers, &typed) == 1);
    CHECK(X.head[XQ_KNOWN] == kj && kj->has_also && !memcmp(&kj->also, &typed, sizeof typed) && !X.head[XQ_GUESS]);
    kj->has_also = 0;
    plat_mutex_lock(&X.lock);                              // as a worker takes it
    queue_cut(XQ_KNOWN, NULL), (*wait_slot(k.key))->job = NULL;
    plat_mutex_unlock(&X.lock);
    CHECK(gfx_shader_prefetch(GFX_STAGE_CS, control, known, 64, &buffers, &typed) == 1);
    XJob *second = X.head[XQ_GUESS];
    CHECK(second && !second->has_also && !memcmp(&second->a, &typed, sizeof typed) && !second->next && !t_also);

    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''

HOOK = r'''
typedef struct GfxShader GfxShader;
const GfxShader *hooked[16];
int n_hooked;
void gfx_shader_prefetched(const GfxShader *s, int soon) { (void)soon; if (n_hooked < 16) hooked[n_hooked++] = s; }
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class PrefetchVariants(unittest.TestCase):
    def test_both_guesses_are_prefetched_and_found(self):
        with tempfile.TemporaryDirectory(prefix="aod-prefetch-") as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(FIXTURE, encoding="utf-8")
            (tmp / "hook.c").write_text(HOOK, encoding="utf-8")
            exe = tmp / ("fixture" + aod_toolchain.EXE)
            runtime = ROOT / "runtime"
            command = [str(CC), "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections",
                       *aod_toolchain.platform_include(tmp / "include"), "-I", str(runtime), str(tmp / "fixture.c"),
                       str(tmp / "hook.c"), str(runtime / "sha256.c"),
                       str(runtime / "platform" / aod_toolchain.PLATFORM_C), str(runtime / "platform/common.c"),
                       "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)]
            built = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe), str(tmp / "cache")], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_program_registration_passes_the_typed_guess(self):
        draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
        start = draw.index("void vk_exec_program_registered(const prog_t *p) {")
        body = draw[start:draw.index("\n}\n", start)]
        self.assertIn("typed.tex_type[0] = typed.tex_type[1] = GFX_TEX_BUFFER_UINT;", body)
        self.assertIn("typed.tex_type[2] = GFX_TEX_3D, typed.tex_type[29] = GFX_TEX_BUFFER_SINT;", body)
        self.assertIn("gfx_shader_prefetch(GFX_STAGE_CS, ctl, code, len, &a, &typed)", body)


if __name__ == "__main__":
    unittest.main()
