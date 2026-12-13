"""The shaders of a command list that is recorded but not replayed yet (runtime/vk_ahead.c).

When a recording ends that binds a program for the first time, its draws and dispatches are read and the stages of the
new programs go to the background translators with the state the recording gives them: the vertex formats, the colour
targets, the textures. This compiles the real vk_ahead.c, reads recordings made with the runtime's own record encoding,
and checks what it hands over: each program once, at the draw that uses it, with that draw's state and not a later
one's.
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
#include <stdio.h>
#include "vk_ahead.c"

static int fails;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); fails++; } } while (0)

// ---- what vk_ahead.c calls. A program's stages: sd[i].control points at {stage, name}.
typedef struct { int stage, name; } Stage;
static GfxAheadStage got[16][GFX_AHEAD_STAGES];
static int got_n[16], calls;
void gfx_shader_ahead(GfxAheadStage *st, int n) {
    memcpy(got[calls], st, (size_t)n * sizeof *st), got_n[calls++] = n;
}
const char *cfg_value(const char *name) { return (void)name, "1"; }
const char *cfg_get(const char *name) { return (void)name, NULL; }
int vk_pipeline_async_on(void) { return 1; }
int gfx_shader_is_nvn2(const uint8_t *control) { return control != NULL; }
int gfx_shader_nvn2_sizes(const uint8_t *control, uint32_t *c, uint32_t *n) { return (void)control, *c = sizeof(Stage), *n = 8, 1; }
const uint8_t *nvn_program_source(const uint8_t *source) { return source; }
int vk_exec_program_stage(const prog_t *p, int stage, const uint8_t **control, const uint8_t **code) {
    for (uint32_t i = 0; i < p->nstage; i++)
        if (((const Stage *)p->sd[i].control)->stage == stage)
            return *control = p->sd[i].control, *code = (const uint8_t *)(uintptr_t)p->sd[i].data, 1;
    return 0;
}
// A handle's type is its low byte; the vertex format goes over as the type, the target's format too.
void vk_exec_handle_types(const dpool_ref *pool, const uint64_t h[32], uint8_t type[32]) {
    for (int i = 0; i < 32; i++) type[i] = pool->addr ? (uint8_t)h[i] : 0;
}
void vk_pipeline_answers(const VkPipeState *s, GfxShaderAnswers *vs, GfxShaderAnswers *fs) {
    for (int i = 0; vs && i < 16; i++) vs->attr_type[i] = (uint8_t)((const uint32_t *)&s->vattr[0])[i];
    for (int i = 0; fs && i < 8; i++) fs->frag_out_type[i] = (uint8_t)s->color_fmt[i];
}

// ---- recordings
static uint8_t rec[1 << 16];
static size_t n_rec;
static void *put(uint32_t op, size_t payload) {
    op_hdr *h = (op_hdr *)(rec + n_rec);
    h->op = op, h->size = (uint32_t)((8 + payload + 7) & ~(size_t)7);
    memset(h + 1, 0, h->size - 8), n_rec += h->size;
    return h + 1;
}
static void begin(void) { n_rec = 0, put(OP_BEGIN, 0); }
static void bind(const prog_t *p, int mask) { *(p_bind_program *)put(OP_BIND_PROGRAM, sizeof(p_bind_program)) = (p_bind_program){p, mask}; }
static void vattr(uint32_t fmt) {
    uint32_t v[2] = {fmt, fmt + 1};
    nvn_array_pack(put(OP_BIND_VATTR, nvn_array_pack(NULL, 0, 2, v, 4)), 0, 2, v, 4);
}
static tex_t target[8];                                    // by format: a recording keeps the pointer
static void targets(int format) {
    static p_set_rt r;
    target[format].d.format = format, r.n = 1, r.color[0] = &target[format];
    nvn_rt_pack(put(OP_SET_RT, nvn_rt_pack(NULL, &r)), &r);
}
static void texture(int stage, int slot, uint64_t h) { nvn_handle_pack_one(put(OP_BIND_TEX, 16), stage, slot, h); }
static void textures_deferred(int stage, const uint64_t *src, int n) {
    p_bind_handles *b = put(OP_BIND_TEX, offsetof(p_bind_handles, h) + 8 * (size_t)n);
    b->stage = stage, b->n = n, b->src = (uintptr_t)src;
}
static void pool(void) { ((p_set_pool *)put(OP_SET_TEX_POOL, sizeof(p_set_pool)))->pool = (dpool_ref){1, 1, 0}; }
static void draw(void) { ((p_draw *)put(OP_DRAW, sizeof(p_draw)))->count = 3; }
static void dispatch(void) { put(OP_DISPATCH, sizeof(p_dispatch)); }
static void end(void) { put(OP_END, 0), vk_ahead_recording(rec, n_rec); }

static Stage stages[32];
static uint8_t code[32][8];
static prog_t program(uint64_t serial, int a, int b) {   // one or two stages, named by the serial
    static int k;
    prog_t p = {.magic = 1, .serial = serial};
    for (int st = a, i = 0; i < 2 && st >= 0; st = b, i++, k++) {
        stages[k] = (Stage){st, (int)serial}, code[k][0] = (uint8_t)serial;
        p.sd[p.nstage++] = (NVNshaderData){(uintptr_t)code[k], (const uint8_t *)&stages[k]};
    }
    return p;
}
static int name_of(const GfxAheadStage *s) { return ((const Stage *)s->control)->name; }

int main(void) {
    prog_t both = program(10, NVN_STAGE_VS, NVN_STAGE_FS), vs = program(11, NVN_STAGE_VS, -1), fs = program(12, NVN_STAGE_FS, -1),
           fs2 = program(13, NVN_STAGE_FS, -1), cs = program(14, NVN_STAGE_CS, -1), undrawn = program(15, NVN_STAGE_VS, NVN_STAGE_FS);
    CHECK(vk_ahead_new(&both) && vk_ahead_new(&cs) && !vk_ahead_new(NULL));

    // 1. Each draw's new programs, with the state at that draw; textures no bind names count as buffers.
    begin(), pool(), targets(5), vattr(1), texture(NVN_STAGE_FS, 3, GFX_TEX_CUBE), bind(&both, 3), draw();
    vattr(2), targets(6), draw();                          // the same program again: nothing new
    bind(&vs, 1), bind(&fs, 2), texture(NVN_STAGE_VS, 0, GFX_TEX_2D), draw();
    bind(&fs2, 2), draw();                                 // a seen vertex shader with a new fragment shader: the pair
    bind(&cs, 32), texture(NVN_STAGE_CS, 1, GFX_TEX_BUFFER_UINT), dispatch(), dispatch();
    end();
    CHECK(calls == 4);
    CHECK(got_n[0] == 2 && got[0][0].stage == GFX_STAGE_VS && got[0][1].stage == GFX_STAGE_FS && name_of(&got[0][0]) == 10);
    CHECK(got[0][0].code[0] == 10 && got[0][0].code != code[0]);   // a copy: the game may free its own
    CHECK(got[0][0].a.attr_type[0] == 1 && got[0][0].a.attr_type[1] == 2 && got[0][1].a.frag_out_type[0] == 5);
    CHECK(got[0][1].a.tex_type[3] == GFX_TEX_CUBE && got[0][1].a.tex_type[0] == GFX_TEX_BUFFER && got[0][0].a.tex_type[3] == GFX_TEX_BUFFER);
    CHECK(got_n[1] == 2 && name_of(&got[1][0]) == 11 && name_of(&got[1][1]) == 12 && got[1][0].a.attr_type[0] == 2);
    CHECK(got[1][0].a.tex_type[0] == GFX_TEX_2D && got[1][1].a.frag_out_type[0] == 6);
    CHECK(got_n[2] == 2 && name_of(&got[2][0]) == 11 && name_of(&got[2][1]) == 13);
    CHECK(got_n[3] == 1 && got[3][0].stage == GFX_STAGE_CS && got[3][0].a.tex_type[1] == GFX_TEX_BUFFER_UINT);

    // 2. Read once: the same programs in later recordings need no look.
    CHECK(!vk_ahead_new(&both) && !vk_ahead_new(&vs) && !vk_ahead_new(&fs) && !vk_ahead_new(&cs));
    begin(), bind(&both, 3), draw(), bind(&cs, 32), dispatch(), end();
    CHECK(calls == 4);
    both.serial = 20;                                      // new shaders in the same program object
    CHECK(vk_ahead_new(&both));

    // 3. Bound without a draw (a list that another one calls), with a deferred texture bind: the state at the end.
    const uint64_t handles[2] = {GFX_TEX_3D, GFX_TEX_2D};
    begin(), pool(), bind(&undrawn, 3), textures_deferred(NVN_STAGE_FS, handles, 2), end();
    CHECK(calls == 5 && got_n[4] == 2 && got[4][1].a.tex_type[0] == GFX_TEX_3D && got[4][1].a.tex_type[1] == GFX_TEX_2D);
    CHECK(!vk_ahead_new(&undrawn));

    // A program replaced before any draw is prepared too, and one bound to other stages alone is not read for again.
    prog_t passed = program(16, NVN_STAGE_VS, NVN_STAGE_FS), geometry = program(17, NVN_STAGE_GS, -1);
    begin(), bind(&passed, 3), bind(&geometry, 4), bind(&undrawn, 3), draw(), end();
    CHECK(calls == 6 && name_of(&got[5][0]) == 16 && !vk_ahead_new(&passed) && !vk_ahead_new(&geometry));

    // 4. Many programs: every one is new once, also past the point where the table is emptied.
    static prog_t p;
    p = program(1000, NVN_STAGE_CS, -1);
    int again = 0;
    for (uint64_t s = 1000; s < 1000 + SEEN_CAP * 2; s++) {
        p.serial = s;
        if (!vk_ahead_new(&p)) again++;
        seen_add(s);
        if (vk_ahead_new(&p)) again++;
    }
    CHECK(!again && seen_n <= SEEN_CAP / 4 * 3);

    // 5. A record cut short ends the reading.
    p = program(900000000, NVN_STAGE_CS, -1);
    begin(), bind(&p, 32), dispatch(), put(OP_END, 0);
    ((op_hdr *)(rec + 8))->size = 12;
    calls = 0, vk_ahead_recording(rec, n_rec);
    CHECK(calls == 0);
    printf("%s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}
'''


@unittest.skipUnless(CC.is_file() and (aod_toolchain.GPU_DEPS / "include/vulkan/vulkan.h").is_file(),
                     "C compiler and Vulkan headers required")
class RecordedDrawsAhead(unittest.TestCase):
    def test_new_programs_go_to_the_translators_with_their_draws_state(self):
        with tempfile.TemporaryDirectory(prefix="aod-ahead-") as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(FIXTURE, encoding="utf-8")
            exe = tmp / ("fixture" + aod_toolchain.EXE)
            runtime = ROOT / "runtime"
            command = [str(CC), "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections",
                       *aod_toolchain.platform_include(tmp / "include"), "-I", str(runtime),
                       "-I", str(aod_toolchain.GPU_DEPS / "include"), "-I", str(aod_toolchain.GPU_DEPS / "include/vma"),
                       str(tmp / "fixture.c"),
                       str(runtime / "platform" / aod_toolchain.PLATFORM_C), str(runtime / "platform/common.c"),
                       "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)]
            built = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=180)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_a_recording_is_read_when_it_bound_a_new_program(self):
        cmd = (ROOT / "runtime/nvn_api_cmd.c").read_text(encoding="utf-8")
        bind = cmd[cmd.index("NVN_API(nvnCommandBufferBindProgram) {"):]
        self.assertIn("if (o->recording && vk_ahead_new(p)) o->recording |= RECORDING_NEW_PROGRAM;", bind[:400])
        end = cmd[cmd.index("NVN_API(nvnCommandBufferEndRecording) {"):]
        end = end[:end.index("\n}\n")]
        self.assertIn("int ahead = o->recording & RECORDING_NEW_PROGRAM;", end)
        self.assertLess(end.index("if (ahead) {"), end.index("vk_ahead_recording(o->seg,"))


if __name__ == "__main__":
    unittest.main()
