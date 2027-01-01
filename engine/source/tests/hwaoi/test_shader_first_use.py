"""A shader met for the first time must not hold the picture up (RecompLauncher report 171357, GitHub #129).

On a player's PC each shader of a new effect took 1.3 to 3.2 seconds, one after the other, while the picture stood still.
The translation itself takes milliseconds; what took the time around it:

- The translator ran below normal priority also while the game waited for it: with every processor busy (a recorder
  encoding on them) it got no time.
- The shader was handed over only after its cache files were flushed and renamed on the disk, eight waits for the disk:
  7 ms on an idle NVMe disk, 2 seconds with another program writing to it.
- A translator process that just started takes 0.2 s for its first shader.
- Nothing was prepared before the draw that needed it, and a shader prepared under answers that only differ in name was
  translated again.

This compiles the real gfx_shader.c and vk_ahead.c with a translator of its own (no game, no GPU) and a disk and a
priority call it can watch. Each case below fails with the code of 0.4.4.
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

SHADERS = r'''
#define plat_child_start fixture_child_start
#define plat_child_stop fixture_child_stop
#define plat_child_write fixture_child_write
#define plat_child_read fixture_child_read
#define plat_child_priority fixture_child_priority
#define plat_file_flush fixture_flush
#define plat_file_replace fixture_replace
#define plat_file_write_atomic fixture_write_atomic
#include "gfx_shader.c"
#undef plat_file_flush
#undef plat_file_replace
#undef plat_file_write_atomic
int plat_file_flush(const char *path);
int plat_file_replace(const char *from, const char *to);
int plat_file_write_atomic(const char *path, const void *data, size_t n);
#include "sha256.h"

static int fails;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); fails++; } } while (0)

// ---- the disk: every call that waits for it takes disk_ms
static volatile int32_t disk_ms, disk_waits;
static void disk(void) { plat_inc32(&disk_waits); if (disk_ms) plat_sleep_ms((uint32_t)disk_ms); }
int fixture_flush(const char *path) { disk(); return plat_file_flush(path); }
int fixture_replace(const char *from, const char *to) { disk(); return plat_file_replace(from, to); }
int fixture_write_atomic(const char *path, const void *data, size_t n) { disk(), disk(); return plat_file_write_atomic(path, data, n); }

// ---- the translator: a program's first code byte is its name; the SPIR-V is an empty module. Its reflection says the
// program reads texture slot 0, declared with the type the program's second byte names (Ryujinx SamplerType: 2 a buffer,
// 3 2D); with a third byte of 1 the module asks an image for its size.
struct PlatChild { int prio; int n; char in[70000], out[256]; int out_n; };
static struct PlatChild kids[8];
static volatile int32_t n_kids, gate, inside, n_order;     // gate 1: a translation waits until it is opened
static volatile int32_t order[64], prio_at[64];
PlatChild *fixture_child_start(const char *exe, const char *arg, uint32_t *err) {
    (void)exe, (void)arg, (void)err;
    PlatChild *c = &kids[plat_inc32(&n_kids) - 1];
    c->prio = PLAT_PRIO_BELOW_NORMAL;
    return c;
}
void fixture_child_stop(PlatChild *c) { (void)c; }
void fixture_child_priority(PlatChild *c, int prio) { plat_xchg32(&c->prio, prio); }
static void field(const char *line, const char *name, char *out) {
    const char *p = strstr(line, name) + strlen(name);
    while (*p != '"') *out++ = *p++;
    *out = 0;
}
int fixture_child_write(PlatChild *c, const void *d, size_t n) {
    memcpy(c->in + c->n, d, n), c->n += (int)n, c->in[c->n] = 0;
    if (c->in[c->n - 1] != '\n') return 1;
    char key[80], code[1200], out[1200], stage[8], path[1400], js[400];
    field(c->in, "\"key\":\"", key), field(c->in, "\"code\":\"", code), field(c->in, "\"out\":\"", out);
    field(c->in, "\"stage\":\"", stage);
    c->n = 0;
    uint64_t size = 0;
    uint8_t *b = plat_file_read(code, &size);
    int32_t at = plat_inc32(&n_order) - 1;
    if (at < 64) order[at] = b ? b[0] : -1;
    plat_inc32(&inside);
    while (gate) plat_sleep_ms(1);
    plat_dec32(&inside);
    if (at < 64) prio_at[at] = c->prio;
    uint32_t spv[8] = {0x07230203, 0x10500, 0, 8, 0, 2u << 16 | 17, 1, 0}, words = 7;
    if (b && b[2] == 1) spv[5] = 2u << 16 | 104;
    snprintf(path, sizeof path, "%s/%s.spv", out, key), plat_file_write(path, spv, words * 4);
    snprintf(js, sizeof js, "{\"stage\":\"%s\",\"cbufs\":[],\"sbufs\":[],\"textures\":[{\"binding\":1,\"type\":%d,\"format\":"
             "\"Unknown\",\"cbuf_slot\":2,\"handle\":8,\"array\":1,\"separate\":false,\"flags\":0}],\"images\":[],"
             "\"tex_queried\":[0],\"img_queried\":[]}", stage, b ? b[1] : 0);
    snprintf(path, sizeof path, "%s/%s.res.json", out, key), plat_file_write(path, js, strlen(js));
    free(b);
    c->out_n = snprintf(c->out, sizeof c->out, "ok %s\n", key);
    return 1;
}
long fixture_child_read(PlatChild *c, void *buf, size_t cap) {
    (void)cap;
    int n = c->out_n;
    memcpy(buf, c->out, (size_t)n), c->out_n = 0;
    return n;
}

const char *cfg_get(const char *name) {
    return !strcmp(name, "TOTK_SPIRV_TRIM") ? "0" : !strcmp(name, "TOTK_XLATE_PROCS") ? "1" : NULL;
}
void rt_log(const char *format, ...) { va_list a; va_start(a, format), vfprintf(stderr, format, a), va_end(a), fputc('\n', stderr); }
_Noreturn void rt_fatal(const char *format, ...) { fprintf(stderr, "fatal: %s\n", format); exit(3); }
void rt_sha256(const void *data, size_t size, uint8_t out[32]) { sha256(data, size, out); }
int kern_core_away(void) { return 0; }
void kern_core_back(int *away) { (void)away; }
uint64_t perf_begin(void) { return plat_now_ns(); }
void perf_end(int kind, uint64_t start) { (void)kind, (void)start; }
// The lowering: the NVN 2 stage these tests make holds the finished control block and code.
int nvn2_lower(const uint8_t *control, const uint8_t *code, const uint8_t **c, const uint8_t **k) { return *c = control, *k = code, 1; }

extern const GfxShader *ready_vs, *ready_fs, *ready_cs;    // hook.c: what the pipeline side was given
extern int n_ready;

static uint8_t control[CONTROL_SIZE];
enum { LEN = 0x80 };
static void program(uint8_t code[LEN], int stage, int name, int declared, int query) {
    uint8_t *p = code + (stage == GFX_STAGE_CS ? 0 : CODE_SKIP);
    memset(code, 0, LEN);
    p[0] = (uint8_t)name, p[1] = (uint8_t)declared, p[2] = (uint8_t)query;
}
static GfxShaderAnswers texture(int type) {
    GfxShaderAnswers a;
    memset(&a, 0, sizeof a);
    a.local[0] = a.local[1] = a.local[2] = 1;
    memset(a.tex_type, GFX_TEX_BUFFER, sizeof a.tex_type);
    a.tex_type[0] = (uint8_t)type;
    return a;
}
static int files(const char *ext) {
    int n = 0;
    struct { const char *ext; int *n; } unused = {ext, &n};
    (void)unused;
    return n;
}
static int count_cb(const char *name, void *ctx) { (void)name, ++*(int *)ctx; return 1; }
static int count_files(const char *sub, const char *ext) {
    char dir[PATH_CAP + 16];
    int n = 0;
    snprintf(dir, sizeof dir, "%s%s", cache_dir, sub);
    plat_file_list(dir, ext, count_cb, &n);
    return n;
}
static void wait_for(volatile int32_t *v, int32_t want) {
    for (int i = 0; i < 5000 && __atomic_load_n(v, __ATOMIC_ACQUIRE) < want; i++) plat_sleep_ms(1);
}

// 1. The shader is handed over without a wait for the disk, and its files are there afterwards.
static void slow_disk(void) {
    uint8_t code[LEN];
    GfxShaderAnswers a = texture(GFX_TEX_BUFFER);
    program(code, GFX_STAGE_FS, 1, 3, 0);
    disk_ms = 800;
    uint64_t t0 = plat_now_ms();
    const GfxShader *s = gfx_shader_get(GFX_STAGE_FS, control, code, LEN, NULL, &a);
    uint64_t ms = plat_now_ms() - t0;
    CHECK(s && ms < 700);
    if (ms >= 700) fprintf(stderr, "the shader took %llu ms with a disk that takes 800 ms a write\n", (unsigned long long)ms);
    gfx_shader_files_flush(30000);
    CHECK(disk_waits >= 8);
    CHECK(count_files("", ".spv") == 1 && count_files("", ".json") == 1 && count_files("", ".use") == 1 && count_files("/in", ".in") == 1);
    // The next start reads them back: no translation.
    int32_t asked = n_order;
    disk_ms = 0;
    gfx_shader_drop_memory();
    CHECK(gfx_shader_get(GFX_STAGE_FS, control, code, LEN, NULL, &a) && n_order == asked);
    // The process ends on a disk that is too slow: the rest is written without waiting for it. Only the one the thread has
    // begun may still be missing: one shader's eight waits take longer here than both of the flush's limits together, so
    // that this does not hang on how fast the PC's own disk is (on 2027-01-01 CI's needed more than the 1.2 s left to it).
    disk_ms = 400;
    for (int i = 0; i < 4; i++) {
        program(code, GFX_STAGE_FS, 10 + i, 3, 0);
        CHECK(gfx_shader_get(GFX_STAGE_FS, control, code, LEN, NULL, &a) != NULL);
    }
    t0 = plat_now_ms();
    gfx_shader_files_flush(1200);
    CHECK(plat_now_ms() - t0 < 8000);                      // all of them flushed: 12.8 s
    CHECK(count_files("", ".spv") >= 4 && count_files("", ".use") >= 4 && count_files("/in", ".in") >= 4);
    disk_ms = 0;
    gfx_shader_files_flush(30000);
    CHECK(count_files("", ".spv") == 5 && count_files("", ".use") == 5 && count_files("/in", ".in") == 5);
    asked = n_order;
    gfx_shader_drop_memory();
    for (int i = 0; i < 4; i++) {
        program(code, GFX_STAGE_FS, 10 + i, 3, 0);
        CHECK(gfx_shader_get(GFX_STAGE_FS, control, code, LEN, NULL, &a) != NULL);
    }
    CHECK(n_order == asked);
}

// 2. A translation the game waits for runs at normal priority, also one a background worker began; others below it.
static const uint8_t *awaited;
static void await_main(void *arg) {
    GfxShaderAnswers a = texture(GFX_TEX_BUFFER);
    *(const GfxShader **)arg = gfx_shader_await(GFX_STAGE_FS, control, awaited, LEN, &a);
}
static void priority(void) {
    uint8_t code[LEN], two[LEN];
    GfxShaderAnswers a = texture(GFX_TEX_BUFFER);
    int pending;
    program(code, GFX_STAGE_FS, 1, 3, 0);
    CHECK(gfx_shader_get(GFX_STAGE_FS, control, code, LEN, NULL, &a) && prio_at[0] == PLAT_PRIO_NORMAL);
    program(code, GFX_STAGE_FS, 2, 3, 0);
    gfx_shader_get_async(GFX_STAGE_FS, control, code, LEN, &a, &pending);
    for (int i = 0; i < 5000 && pending; i++) plat_sleep_ms(1), gfx_shader_get_async(GFX_STAGE_FS, control, code, LEN, &a, &pending);
    CHECK(!pending && prio_at[1] == PLAT_PRIO_BELOW_NORMAL);
    program(two, GFX_STAGE_FS, 3, 3, 0);
    plat_xchg32(&gate, 1);
    gfx_shader_get_async(GFX_STAGE_FS, control, two, LEN, &a, &pending);
    wait_for(&inside, 1);                                  // the worker's translator has it, below normal
    const GfxShader *got = NULL;
    awaited = two;
    PlatThread *t = plat_thread_new(await_main, &got, "await");
    plat_sleep_ms(100);                                    // now a draw waits for it
    plat_xchg32(&gate, 0);
    plat_thread_join(t);
    CHECK(got && prio_at[2] == PLAT_PRIO_NORMAL);
}

// 3. What a draw asks for goes first, then the recorded draws, then the guesses at registration.
static void queues(void) {
    uint8_t code[6][LEN];
    GfxShaderAnswers a = texture(GFX_TEX_BUFFER);
    int pending;
    for (int i = 0; i < 6; i++) program(code[i], i == 1 || i == 2 ? GFX_STAGE_CS : GFX_STAGE_FS, 20 + i, 3, 0);
    plat_xchg32(&gate, 1);
    gfx_shader_get_async(GFX_STAGE_FS, control, code[0], LEN, &a, &pending);
    wait_for(&inside, 1);                                  // the one worker is busy
    gfx_shader_prefetch(GFX_STAGE_CS, control, code[1], LEN, &a, NULL);
    gfx_shader_prefetch(GFX_STAGE_CS, control, code[2], LEN, &a, NULL);
    GfxAheadStage st = {GFX_STAGE_FS, malloc(CONTROL_SIZE), malloc(LEN), a};
    memcpy(st.control, control, CONTROL_SIZE), memcpy(st.code, code[3], LEN);
    gfx_shader_ahead(&st, 1);
    gfx_shader_get_async(GFX_STAGE_FS, control, code[4], LEN, &a, &pending);
    plat_xchg32(&gate, 0);
    wait_for(&n_order, 5);
    CHECK(n_order == 5 && order[0] == 20 && order[1] == 24 && order[2] == 23 && order[3] == 21 && order[4] == 22);

    // A draw that asks for what is already queued behind others takes it forward.
    for (int i = 0; i < 4; i++) program(code[i], i ? GFX_STAGE_CS : GFX_STAGE_FS, 25 + i, 3, 0);
    plat_xchg32(&gate, 1);
    gfx_shader_get_async(GFX_STAGE_FS, control, code[0], LEN, &a, &pending);
    wait_for(&inside, 1);
    for (int i = 1; i < 4; i++) gfx_shader_prefetch(GFX_STAGE_CS, control, code[i], LEN, &a, NULL);
    CHECK(!gfx_shader_get_async(GFX_STAGE_CS, control, code[3], LEN, &a, &pending) && pending);
    plat_xchg32(&gate, 0);
    wait_for(&n_order, 9);
    CHECK(n_order == 9 && order[6] == 28 && order[7] == 26 && order[8] == 27);
}

// 4. The two stages of a recorded draw are ready when the replay asks, under answers that differ only in name, and what
// is recorded as met in play makes the same shader again.
static void ahead(const char *keys) {
    gfx_shader_record_at(keys);
    uint8_t vs[LEN], fs[LEN], cs[LEN];
    GfxShaderAnswers guess = texture(GFX_TEX_BUFFER), real = texture(GFX_TEX_2D);
    program(vs, GFX_STAGE_VS, 30, 2, 0), program(fs, GFX_STAGE_FS, 31, 3, 0), program(cs, GFX_STAGE_CS, 32, 3, 0);
    GfxAheadStage st[2] = {{GFX_STAGE_VS, malloc(CONTROL_SIZE), malloc(LEN), guess}, {GFX_STAGE_FS, malloc(CONTROL_SIZE), malloc(LEN), guess}};
    for (int i = 0; i < 2; i++) memcpy(st[i].control, control, CONTROL_SIZE), memcpy(st[i].code, i ? fs : vs, LEN);
    gfx_shader_ahead(st, 2);
    wait_for(&n_ready, 1);
    CHECK(n_ready == 1 && ready_vs && ready_fs && gfx_shader_stage(ready_vs) == GFX_STAGE_VS && gfx_shader_stage(ready_fs) == GFX_STAGE_FS);
    GfxAheadStage one = {GFX_STAGE_CS, malloc(CONTROL_SIZE), malloc(LEN), guess};
    memcpy(one.control, control, CONTROL_SIZE), memcpy(one.code, cs, LEN);
    gfx_shader_ahead(&one, 1);
    wait_for(&n_order, 3);
    for (int i = 0; i < 5000 && !__atomic_load_n(&ready_cs, __ATOMIC_ACQUIRE); i++) plat_sleep_ms(1);
    CHECK(ready_cs && gfx_shader_stage(ready_cs) == GFX_STAGE_CS);
    int pending = 0;
    const GfxShader *first_fs = ready_fs;
    // Two more draws share a vertex shader that is still being translated: both get their pair.
    uint8_t shared[LEN], other[2][LEN];
    program(shared, GFX_STAGE_VS, 33, 2, 0);
    plat_xchg32(&gate, 1);
    for (int d = 0; d < 2; d++) {
        program(other[d], GFX_STAGE_FS, 34 + d, 3, 0);
        GfxAheadStage pair[2] = {{GFX_STAGE_VS, malloc(CONTROL_SIZE), malloc(LEN), guess}, {GFX_STAGE_FS, malloc(CONTROL_SIZE), malloc(LEN), guess}};
        for (int i = 0; i < 2; i++) memcpy(pair[i].control, control, CONTROL_SIZE), memcpy(pair[i].code, i ? other[d] : shared, LEN);
        gfx_shader_ahead(pair, 2);
    }
    plat_xchg32(&gate, 0);
    wait_for(&n_ready, 3);
    CHECK(n_ready == 3 && n_order == 6);
    n_order = 3, ready_fs = first_fs;
    ready_vs = gfx_shader_get_async(GFX_STAGE_VS, control, vs, LEN, &guess, &pending);
    CHECK(gfx_shader_get_async(GFX_STAGE_VS, control, vs, LEN, &guess, &pending) == ready_vs && ready_vs && !pending);
    CHECK(gfx_shader_get_async(GFX_STAGE_FS, control, fs, LEN, &real, &pending) == ready_fs && !pending);
    CHECK(gfx_shader_get(GFX_STAGE_CS, control, cs, LEN, NULL, &real) == ready_cs);
    CHECK(n_order == 3);                                   // nothing was translated again
    CHECK(RC.pairs.n == 3);
    for (size_t at = 0; at < RC.ans.n; at += ANS_REC) {    // each record's answers name the input id beside them
        uint8_t key[32], iid[32];
        GfxShaderAnswers a;
        UseMask m;
        unpack_geometry_answers(RC.ans.p + at + 68, &a);
        CHECK(use_find(RC.ans.p + at + 4, &m));
        build_key(RC.ans.p + at + 4, &a, &m, key, iid);
        CHECK(!memcmp(iid, RC.ans.p + at + 36, 32));
    }
}

// 5. When answers of another name serve: never across a buffer and a texture the shader declared as a buffer, a number
// type, a one-dimensional texture or a size query.
static void agreement(void) {
    static const struct { int declared, query, have, want, same; } t[] = {
        {3, 0, GFX_TEX_BUFFER, GFX_TEX_2D, 1},      {3, 0, GFX_TEX_BUFFER, GFX_TEX_CUBE, 1}, {3, 0, GFX_TEX_BUFFER, 0, 1},
        {3, 0, GFX_TEX_2D, GFX_TEX_2D_ARRAY, 1},    {2, 0, GFX_TEX_BUFFER, GFX_TEX_2D, 0},   {2, 0, GFX_TEX_BUFFER, GFX_TEX_BUFFER, 1},
        {2, 0, GFX_TEX_BUFFER, GFX_TEX_BUFFER_UINT, 0}, {2, 0, GFX_TEX_BUFFER_UINT, GFX_TEX_BUFFER_SINT, 0},
        {3, 0, GFX_TEX_2D, GFX_TEX_BUFFER, 0},      {3, 0, GFX_TEX_BUFFER, GFX_TEX_1D, 0},   {3, 1, GFX_TEX_BUFFER, GFX_TEX_2D, 0},
        {3, 1, GFX_TEX_2D, GFX_TEX_2D, 1},          {3, 0, GFX_TEX_BUFFER_UINT, GFX_TEX_2D, 0},
    };
    for (int i = 0; i < COUNT(t); i++) {
        uint8_t code[LEN];
        GfxShaderAnswers have = texture(t[i].have), want = texture(t[i].want);
        program(code, GFX_STAGE_CS, 40 + i, t[i].declared, t[i].query);
        gfx_shader_prefetch(GFX_STAGE_CS, control, code, LEN, &have, NULL);
        wait_for(&n_order, i + 1);
        Req r;
        CHECK(req_init(&r, GFX_STAGE_CS, control, code, LEN, NULL, &want));
        const GfxShader *s = NULL;
        for (int k = 0; k < 200 && !s; k++) plat_sleep_ms(1), s = alt_get(&r, &want);
        if ((s != NULL) != t[i].same) fprintf(stderr, "row %d\n", i), fails++;
    }
}

// Where no texture is known the image's type stands in, but not its number type.
static void image_types(void) {
    GfxShader s = {.stage = GFX_STAGE_CS};
    GfxShaderAnswers want = texture(0), have = texture(GFX_TEX_BUFFER_UINT);
    want.img_type[0] = GFX_TEX_BUFFER_UINT;
    CHECK(!types_agree(&s, 0, &want, &have));
    have = texture(GFX_TEX_BUFFER);
    CHECK(types_agree(&s, 0, &want, &have));
    want.img_type[0] = GFX_TEX_1D;
    CHECK(!types_agree(&s, 0, &want, &have));
}

// 6. A translator has started and worked before a draw waits for one: in the first session with the first programs the
// game registers, later with those of earlier sessions.
enum { BIG = 4096 };
static void ready(const char *keys) {
    static uint8_t code[8][BIG], big_control[CONTROL_SIZE];
    uint32_t c1_off = BIG - 16, length = BIG;
    memcpy(big_control, control, CONTROL_SIZE), memcpy(big_control + 0x700, &c1_off, 4), memcpy(big_control + 0x704, &length, 4);
    GfxShaderAnswers a = texture(GFX_TEX_BUFFER);
    for (int i = 0; i < 8; i++) code[i][i < 6 ? 0 : CODE_SKIP] = (uint8_t)(60 + i), code[i][i < 6 ? 1 : CODE_SKIP + 1] = 3;
    gfx_shader_record_at(keys);
    gfx_shader_ready_start();
    while (!__atomic_load_n(&RO.want, __ATOMIC_ACQUIRE)) plat_sleep_ms(1);
    for (int i = 0; i < 6; i++) gfx_shader_prefetch(GFX_STAGE_CS, big_control, code[i], BIG, &a, NULL);
    wait_for(&n_order, 6 + READY_SHADERS);                 // six guesses, and three of them again on the spare translator
    CHECK(n_order == 6 + READY_SHADERS && n_kids == 2);
    for (int i = 0; i < 5000 && S.warming; i++) plat_sleep_ms(1);
    // The guesses' own inputs go too, but their workers delete them after the answers that n_order counts.
    for (int i = 0; i < 5000 && count_files("", ".code"); i++) plat_sleep_ms(1);
    CHECK(!S.warming && count_files("", ".code") == 0);
    plat_xchg32(&gate, 1);                                 // the one worker's translator is busy
    uint8_t late[BIG];
    memcpy(late, code[0], BIG), late[0] = 70;
    gfx_shader_prefetch(GFX_STAGE_CS, big_control, late, BIG, &a, NULL);
    wait_for(&inside, 1);
    plat_xchg32(&gate, 0);
    CHECK(gfx_shader_get(GFX_STAGE_FS, big_control, code[6], BIG, NULL, &a) && n_kids == 2);   // no new process
    CHECK(gfx_shader_get(GFX_STAGE_FS, big_control, code[7], BIG, NULL, &a) && n_kids == 2);
    // The workers' jobs never take the spare one, though it is idle.
    for (int i = 0; i < MAX_SVC; i++) CHECK(!S.s[i].spare || S.s[i].child);
    CHECK(svc_spares() == 1);
    t_background = 1;
    Svc *own = svc_get(0);
    CHECK(own && !own->spare);
    t_background = 0;
    Svc *waiting = svc_get(0);
    CHECK(waiting && waiting->spare && n_kids == 2);
    svc_put(own), svc_put(waiting);
    gfx_shader_record_flush(1);
}
static void ready_later(const char *keys) {
    gfx_shader_record_at(keys);
    gfx_shader_ready_start();
    wait_for(&n_order, 4);                                 // two recorded programs on each of two translators
    for (int i = 0; i < 5000 && (S.warming || n_order < 4); i++) plat_sleep_ms(1);
    CHECK(n_kids == 2 && n_order == 4 && order[0] == 66 && order[1] == 67 && order[2] == 66 && order[3] == 67);
    CHECK(prio_at[0] == PLAT_PRIO_BELOW_NORMAL && count_files("", ".code") == 0);
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    strcpy(cache_dir, argv[1]), strcpy(xlate_exe, argv[0]);
    paths_once.state = 2;                                  // no configuration lookup
    memset(xlate_id, 0x80, sizeof xlate_id);
    plat_file_mkdir_p(cache_dir);
    uint32_t c1_off = LEN - 16, length = LEN, local = 1;
    memcpy(control + 0x700, &c1_off, 4), memcpy(control + 0x704, &length, 4);
    for (int i = 0; i < 3; i++) memcpy(control + 0x748 + 4 * i, &local, 4);
    char keys[PATH_CAP + 32];
    snprintf(keys, sizeof keys, "%s/pipeline-keys.bin", cache_dir);
    if (!strcmp(argv[2], "disk")) slow_disk();
    else if (!strcmp(argv[2], "priority")) priority();
    else if (!strcmp(argv[2], "queues")) queues();
    else if (!strcmp(argv[2], "ahead")) ahead(keys);
    else if (!strcmp(argv[2], "ready")) ready(keys);
    else if (!strcmp(argv[2], "later")) ready_later(keys);
    else agreement(), image_types();
    gfx_shader_files_flush(30000);
    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''
SHADERS = SHADERS.replace('''static int files(const char *ext) {
    int n = 0;
    struct { const char *ext; int *n; } unused = {ext, &n};
    (void)unused;
    return n;
}
''', "")

HOOK = r'''
typedef struct GfxShader GfxShader;
const GfxShader *ready_vs, *ready_fs, *ready_cs;
int n_ready;
void gfx_shader_prefetched(const GfxShader *s, int soon) { if (soon) __atomic_store_n(&ready_cs, s, __ATOMIC_RELEASE); }
void gfx_shader_ahead_ready(const GfxShader *vs, const GfxShader *fs) {
    ready_vs = vs, ready_fs = fs;
    __atomic_add_fetch(&n_ready, 1, __ATOMIC_RELEASE);
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class ShaderFirstUse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-first-use-", ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        (tmp / "fixture.c").write_text(SHADERS, encoding="utf-8")
        (tmp / "hook.c").write_text(HOOK, encoding="utf-8")
        cls.exe = tmp / ("fixture" + aod_toolchain.EXE)
        runtime = ROOT / "runtime"
        command = [str(CC), "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections",
                   *aod_toolchain.platform_include(tmp / "include"), "-I", str(runtime), str(tmp / "fixture.c"),
                   str(tmp / "hook.c"), str(runtime / "sha256.c"),
                   str(runtime / "platform" / aod_toolchain.PLATFORM_C), str(runtime / "platform/common.c"),
                   "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(cls.exe)]
        built = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        assert built.returncode == 0, built.stdout + built.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def case(self, name, folder=None):
        run = subprocess.run([str(self.exe), str(Path(self.tmp.name) / (folder or name)), name], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_the_picture_does_not_wait_for_the_disk(self):
        self.case("disk")

    def test_an_awaited_translation_runs_at_normal_priority(self):
        self.case("priority")

    def test_a_draw_goes_before_what_is_prepared(self):
        self.case("queues")

    def test_a_recorded_draw_is_ready_at_its_replay(self):
        self.case("ahead")

    def test_a_translator_is_warm_before_a_draw_waits_for_it(self):
        self.case("ready")
        self.case("later", "ready")

    def test_answers_that_differ_only_in_name_agree(self):
        self.case("agreement")


if __name__ == "__main__":
    unittest.main()
