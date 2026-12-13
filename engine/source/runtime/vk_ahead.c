// Shaders prepared from command lists that are recorded but not replayed yet.
//
// The replay needs a draw's shaders at the draw. A draw into a target no earlier frame drew (a new effect's textures, a
// volume generated once) cannot be left out while they are made, so the picture stood still for each of them in turn:
// its translation, then the driver's work, then the next one. The game registers about 15,000 programs, most of them
// before its title, and a battle uses a few hundred: preparing all of them would take minutes of every processor and a
// gigabyte of disk. But it names the program in a command list before the replay gets there, and most of the state the
// translation asks for is in that list. So when a recording that binds a program for the first time ends, it is read
// once, and the stages of the draws and dispatches with such a program go to the background workers (gfx_shader_ahead)
// with that state; their stage libraries or compute pipeline follow (vk_pipeline.c). The replay then finds them made, or
// on the way on several threads at once instead of one after the other.
//
// What the list does not say is guessed: a texture handle bound elsewhere counts as a buffer texture, which the
// translator only looks at where an instruction may read one (gfx_shader.c types_agree). A wrong guess costs that
// background work and nothing else. The setting xlate_prefetch = 0 turns it off with the translation at registration
// (vk_exec_draw.c vk_exec_program_registered), XLATE_AHEAD=0 alone.
//
// Cost while nothing is new: one table lookup per nvnCommandBufferBindProgram.
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "gfx.h"
#include "nvn_api.h"
#include "nvn_program_source.h"
#include "platform/platform.h"
#include "vk.h"

// Programs already prepared, by their serial (new at every nvnProgramSetShaders). Open addressing, read without a lock.
// A full table is emptied: every program still in use is then read once more, and found made.
#define SEEN_CAP (1u << 17)
static uint64_t seen[SEEN_CAP];
static uint32_t seen_n;
static PlatMutex seen_lock = PLAT_MUTEX_INIT;              // writers

static uint32_t seen_at(uint64_t serial) { return (uint32_t)(serial * 0x9E3779B97F4A7C15ull >> 47); }

static int seen_has(uint64_t serial) {
    for (uint32_t i = seen_at(serial), n = 0; n < SEEN_CAP; i = (i + 1) & (SEEN_CAP - 1), n++) {
        uint64_t v = __atomic_load_n(&seen[i], __ATOMIC_RELAXED);
        if (v == serial) return 1;
        if (!v) return 0;
    }
    return 0;
}

static int seen_add(uint64_t serial) {                     // 1 when it was new
    plat_mutex_lock(&seen_lock);
    int fresh = !seen_has(serial);
    if (fresh) {
        if (++seen_n > SEEN_CAP / 4 * 3) {
            for (uint32_t i = 0; i < SEEN_CAP; i++) __atomic_store_n(&seen[i], 0, __ATOMIC_RELAXED);
            seen_n = 1;
        }
        uint32_t i = seen_at(serial);
        while (seen[i]) i = (i + 1) & (SEEN_CAP - 1);
        __atomic_store_n(&seen[i], serial, __ATOMIC_RELAXED);
    }
    plat_mutex_unlock(&seen_lock);
    return fresh;
}

int vk_ahead_new(const prog_t *p) {
    static int on = -1;
    if (on < 0) {
        const char *e = cfg_get("TOTK_XLATE_AHEAD");
        on = strcmp(cfg_value("TOTK_XLATE_PREFETCH"), "0") != 0 && !(e && !strcmp(e, "0"));
    }
    return on && p && p->serial && vk_pipeline_async_on() && !seen_has(p->serial);
}

typedef struct {                                           // the state of the recording at the record being read
    const prog_t *prog[6];
    uint32_t vattr[16];
    int32_t color[8];                                      // the colour targets' formats
    dpool_ref pool;
    uint64_t tex[6][32], img[6][32];
} Ahead;

static int is_new(const prog_t *p) { return p && p->serial && !seen_has(p->serial); }

// The stage of p as the game gave it, copied, with the answers the recording's state implies. 0 when p has none.
static int stage_of(const Ahead *st, const prog_t *p, int stage, GfxAheadStage *out) {
    const uint8_t *control, *code;
    uint32_t control_size, length;
    if (!p || !vk_exec_program_stage(p, stage, &control, &code) || !gfx_shader_is_nvn2(control) ||
        !gfx_shader_nvn2_sizes(control, &control_size, &length)) return 0;
    code = nvn_program_source(code);
    memset(out, 0, sizeof *out);
    out->stage = stage == NVN_STAGE_VS ? GFX_STAGE_VS : stage == NVN_STAGE_FS ? GFX_STAGE_FS : GFX_STAGE_CS;
    out->control = malloc(control_size), out->code = malloc(length);
    if (!out->control || !out->code) return free(out->control), free(out->code), 0;
    memcpy(out->control, control, control_size), memcpy(out->code, code, length);
    GfxShaderAnswers *a = &out->a;
    VkPipeState s;
    memset(&s, 0, sizeof s);
    if (stage == NVN_STAGE_VS) memcpy(s.vattr, st->vattr, sizeof st->vattr), vk_pipeline_answers(&s, a, NULL);
    if (stage == NVN_STAGE_FS) {
        for (int i = 0; i < 8; i++) s.color_fmt[i] = st->color[i];
        vk_pipeline_answers(&s, NULL, a);
    }
    vk_exec_handle_types(&st->pool, st->tex[stage], a->tex_type);
    vk_exec_handle_types(&st->pool, st->img[stage], a->img_type);
    for (int k = 0; k < 32; k++)
        if (!a->tex_type[k]) a->tex_type[k] = GFX_TEX_BUFFER;
    return 1;
}

// A draw (or a dispatch) with the programs bound now: prepared when one of them is new.
static int ahead_use(const Ahead *st, int compute) {
    const prog_t *a = st->prog[compute ? NVN_STAGE_CS : NVN_STAGE_VS], *b = compute ? NULL : st->prog[NVN_STAGE_FS];
    if (!is_new(a) && !is_new(b)) return 0;
    GfxAheadStage s[GFX_AHEAD_STAGES];
    int n = 0, fresh = 0;
    if (a) fresh |= seen_add(a->serial);
    if (b) fresh |= seen_add(b->serial);
    if (!fresh) return 0;                                  // another thread's recording came first
    if (compute) {
        n += stage_of(st, a, NVN_STAGE_CS, &s[n]);
    } else {
        n += stage_of(st, a, NVN_STAGE_VS, &s[n]);
        n += stage_of(st, b, NVN_STAGE_FS, &s[n]);
    }
    if (n) gfx_shader_ahead(s, n);
    return n;
}

void vk_ahead_recording(const uint8_t *rec, size_t size) {
    Ahead st;
    NvnOpScratch norm;
    memset(&st, 0, sizeof st);
    for (size_t at = 0; at + sizeof(op_hdr) <= size;) {
        const op_hdr *h = (const op_hdr *)(const void *)(rec + at);
        const void *payload;
        if (h->size < sizeof *h || (h->size & 7) || h->size > size - at || h->op == OP_END) break;
        at += h->size;
        switch (h->op) {
        case OP_BIND_PROGRAM: {
            const p_bind_program *b = nvn_op_payload(h);
            // One replaced before any draw used it is prepared all the same, or the next recording would be read for it
            // again; one bound to stages nothing here is made for is only marked.
            for (int i = 0; i < 6; i++) {
                if (!(b->stages >> i & 1) || st.prog[i] == b->prog) continue;
                if (is_new(st.prog[i]) && (i == NVN_STAGE_VS || i == NVN_STAGE_FS || i == NVN_STAGE_CS))
                    ahead_use(&st, i == NVN_STAGE_CS);
            }
            for (int i = 0; i < 6; i++)
                if (b->stages >> i & 1) st.prog[i] = b->prog;
            if (is_new(b->prog) && !(b->stages & (1 << NVN_STAGE_VS | 1 << NVN_STAGE_FS | 1 << NVN_STAGE_CS)))
                seen_add(b->prog->serial);
            break;
        }
        case OP_BIND_VATTR:
            if ((payload = nvn_op_normalize(h, &norm))) {
                const p_bind_vattr *b = payload;
                if (b->first < 0 || b->n < 0 || b->first + b->n > 16) break;
                memset(st.vattr, 0, sizeof st.vattr);      // the new list replaces the old one, as in the replay
                memcpy(&st.vattr[b->first], b->st, sizeof(uint32_t) * (size_t)b->n);
            }
            break;
        case OP_SET_RT:
            if ((payload = nvn_op_normalize(h, &norm))) {
                const p_set_rt *r = payload;
                for (int i = 0; i < 8; i++) st.color[i] = i < r->n && r->color[i] ? r->color[i]->d.format : 0;
            }
            break;
        case OP_SET_TEX_POOL: st.pool = ((const p_set_pool *)nvn_op_payload(h))->pool; break;
        case OP_BIND_TEX:
        case OP_BIND_IMG:
            if ((payload = nvn_op_normalize(h, &norm))) {
                const p_bind_handles *b = payload;
                if (b->stage < 0 || b->stage >= 6 || b->first < 0 || b->n < 0 || b->first + b->n > 32) break;
                uint64_t *to = &(h->op == OP_BIND_TEX ? st.tex : st.img)[b->stage][b->first];
                size_t bytes = sizeof(uint64_t) * (size_t)b->n;
                // A deferred bind's handles are read from the game's array at the submit; it has them by now or not.
                if (!b->src) memcpy(to, b->h, bytes);
                else if (!plat_mem_read((uintptr_t)b->src, to, bytes)) memset(to, 0, bytes);
            }
            break;
        case OP_DRAW: case OP_DRAW_IDX: case OP_DRAW_IND: case OP_DRAW_IDX_IND: ahead_use(&st, 0); break;
        case OP_DISPATCH: case OP_DISPATCH_IND: ahead_use(&st, 1); break;
        default: break;
        }
    }
    ahead_use(&st, 0), ahead_use(&st, 1);                  // bound here, used by a list that calls this one
}
