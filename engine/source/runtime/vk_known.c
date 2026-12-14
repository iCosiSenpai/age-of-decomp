// Shaders prepared before the game first draws with them: the ones it is known to use (Age of Decomp).
//
// The game registers about 15,000 shader stages, 11,500 of them before its title, and a battle uses a few hundred.
// Nothing at registration tells which, so an effect met for the first time was translated and built while the picture
// waited: 40 to 170 ms in a battle, a full-screen pass 50 ms a picture until the driver was done. vk_known_list.h names
// those that real play used: for each a hash of the stage as the game gives it, which other stage it was drawn with, and
// the state its translation asked for (texture types, vertex formats). No code of the game is in it, and the hash of a
// stage tells nothing about the stage. When the game registers one of them, its code goes from the player's own copy to
// the background workers with that state, behind everything a draw asks for; the stage libraries or the compute pipeline
// follow (gfx_shader_ahead_ready, gfx_shader_prefetched), and for a pass that samples its own attachment, which has no
// stage libraries, the whole pipeline, whose state the list holds too (vk_pipeline_known). That happens while the game
// loads its title.
//
// A stage the list does not know, or knows with other state, is made when it is drawn, as before. KNOWN_SHADERS=0 turns
// the list off. The list is made by tools/known_shaders.py from what the game recorded in play; KNOWN_MAP=<file> writes
// what that tool needs, every registered stage's hash beside the code hash of the recorded files.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "gfx.h"
#include "host.h"
#include "nvn_obj.h"
#include "platform/platform.h"
#include "vk.h"
#include "vk_known.h"

#ifndef VK_KNOWN_LIST
#define VK_KNOWN_LIST "vk_known_list.h"
#endif
#include VK_KNOWN_LIST   // known_id, known_kind, known_use, known_answers(_at), known_states(_at), KNOWN_STATE_SIZE

#define COUNT(a) ((int)(sizeof(a) / sizeof *(a)))
#define NONE 0xffffu

typedef struct { uint8_t *control, *code; uint32_t control_size, code_size, left; } Stage;

static PlatMutex lock = PLAT_MUTEX_INIT;
static Stage *stages;                                      // one per known_id, from its registration to its last use
static uint32_t *first_use, *use_of;                       // the uses of stage i: use_of[first_use[i] .. first_use[i + 1])
static int n_seen, n_asked, state;                         // state: 0 not looked at, 1 on, -1 off
static FILE *map;

uint64_t vk_known_hash(const uint8_t *control, uint32_t control_size, const uint8_t *code, uint32_t code_size) {
    uint64_t h = 0x9E3779B97F4A7C15ull ^ ((uint64_t)control_size << 32 | code_size);
    for (int part = 0; part < 2; part++) {
        const uint8_t *p = part ? code : control;
        uint32_t n = part ? code_size : control_size;
        for (uint32_t i = 0; i < n; i += 8) {
            uint64_t w = 0;
            memcpy(&w, p + i, n - i < 8 ? n - i : 8);
            h = (h ^ w) * 0x9FB21C651E98DF25ull;
            h ^= h >> 32;
        }
    }
    h ^= h >> 29, h *= 0xBF58476D1CE4E5B9ull, h ^= h >> 32;
    return h;
}

static int known_at(uint64_t id) {
    int lo = 0, hi = COUNT(known_id);
    while (lo < hi) {
        int mid = (lo + hi) / 2;
        if (known_id[mid] < id) lo = mid + 1;
        else hi = mid;
    }
    return lo < COUNT(known_id) && known_id[lo] == id ? lo : -1;
}

// The uses by stage. Caller holds lock.
static int open_list(void) {
    if (state) return state > 0;
    const char *path = cfg_get("TOTK_KNOWN_MAP"), *off = cfg_get("TOTK_KNOWN_SHADERS");
    state = -1;
    if (path && *path && !(map = fopen(path, "w"))) rt_log("vk_known: cannot write %s", path);
    if ((off && !strcmp(off, "0")) || !strcmp(cfg_value("TOTK_XLATE_PREFETCH"), "0")) return 0;
    int n = COUNT(known_id), uses = COUNT(known_use);
    stages = calloc((size_t)n, sizeof *stages);
    first_use = calloc((size_t)n + 1, sizeof *first_use), use_of = calloc((size_t)uses * 2 + 1, sizeof *use_of);
    if (!stages || !first_use || !use_of) return 0;
    for (int u = 0; u < uses; u++)
        for (int k = 0; k < 3; k += 2)
            if (known_use[u][k] != NONE) stages[known_use[u][k]].left++;
    for (int i = 0; i < n; i++) first_use[i + 1] = first_use[i] + stages[i].left;
    uint32_t *at = malloc((size_t)n * sizeof *at + 1);
    if (!at) return 0;
    memcpy(at, first_use, (size_t)n * sizeof *at);
    for (int u = 0; u < uses; u++)
        for (int k = 0; k < 3; k += 2)
            if (known_use[u][k] != NONE) use_of[at[known_use[u][k]]++] = (uint32_t)u;
    free(at);
    state = 1;
    return 1;
}

static void answers_of(int i, GfxShaderAnswers *a) {
    uint8_t packed[GFX_ANSWERS_PACKED] = {0};
    const uint8_t *p = known_answers + known_answers_at[i];
    for (int n = *p++; n > 0; n--, p += 2)
        if (p[0] < sizeof packed) packed[p[0]] = p[1];
    gfx_shader_answers_unpack(packed, a);
}

// The shaders of a use with a state of its own are made. The state is a recorded pipeline's (vk_pipeline.c KeyRec) without
// its two pointers; a VkPipeState that changed since the list was written is not filled from it.
void vk_known_made(const GfxShader *vs, const GfxShader *fs, int tag) {
    enum { SKIP = offsetof(VkPipeState, color_fmt), SIZE = offsetof(VkPipeState, gs) - offsetof(VkPipeState, color_fmt) };
    if (tag < 0 || tag >= COUNT(known_states_at) || KNOWN_STATE_SIZE != SIZE) return;
    VkPipeState s;
    memset(&s, 0, sizeof s);
    const uint8_t *p = known_states + known_states_at[tag];
    for (int n = *p++; n > 0; n--, p += 3) {
        int at = p[0] | p[1] << 8;
        if (at < SIZE) ((uint8_t *)&s)[SKIP + at] = p[2];
    }
    s.vs = vs, s.fs = fs;
    vk_pipeline_known(&s);
}

// A copy of stage i for the workers, which free it. Caller holds lock.
static int stage_copy(int i, int answers, GfxAheadStage *out) {
    const Stage *s = &stages[i];
    memset(out, 0, sizeof *out);
    out->stage = known_kind[i];
    out->control = malloc(s->control_size), out->code = malloc(s->code_size);
    if (!out->control || !out->code) return free(out->control), free(out->code), 0;
    memcpy(out->control, s->control, s->control_size), memcpy(out->code, s->code, s->code_size);
    answers_of(answers, &out->a);
    return 1;
}

static void stage_used(int i) {
    Stage *s = &stages[i];
    if (--s->left) return;
    free(s->control), free(s->code);
    s->control = s->code = NULL;
}

// The stage (GFX_STAGE_*) and the code hash of the program as the recorded files know it: lowered. -1 when it is none.
static int code_hash_of(const uint8_t *control, const uint8_t *code, uint8_t sha[32]) {
    const uint8_t *ctl, *low;
    uint32_t nvn, length;
    if (!nvn2_lower(control, code, &ctl, &low)) return -1;
    memcpy(&length, ctl + 0x704, 4), memcpy(&nvn, ctl + 0x714, 4);
    int stage = nvn == NVN_STAGE_VS ? GFX_STAGE_VS : nvn == NVN_STAGE_FS ? GFX_STAGE_FS : nvn == NVN_STAGE_CS ? GFX_STAGE_CS : -1;
    return stage >= 0 && gfx_shader_code_hash(stage, ctl, low, length, sha) ? stage : -1;
}

int vk_known_stage(const uint8_t *control, uint32_t control_size, const uint8_t *code, uint32_t code_size) {
    if (!vk_pipeline_async_on()) return 0;
    plat_mutex_lock(&lock);
    int on = open_list();
    plat_mutex_unlock(&lock);
    if (!on && !map) return 0;
    uint64_t id = vk_known_hash(control, control_size, code, code_size);
    if (map) {
        uint8_t sha[32];
        int stage = code_hash_of(control, code, sha);
        plat_mutex_lock(&lock);
        if (stage >= 0) {
            fprintf(map, "%016llx %d ", (unsigned long long)id, stage);
            for (int i = 0; i < 32; i++) fprintf(map, "%02x", sha[i]);
            fputc('\n', map), fflush(map);
        }
        plat_mutex_unlock(&lock);
    }
    int i = on ? known_at(id) : -1;
    if (i < 0) return 0;
    GfxAheadStage (*ask)[GFX_AHEAD_STAGES] = NULL;
    int (*asks)[2] = NULL, n = 0;                          // how many stages, the use's state
    plat_mutex_lock(&lock);
    Stage *s = &stages[i];
    uint32_t uses = first_use[i + 1] - first_use[i];
    if (!s->control && s->left == uses && uses) {          // not registered before
        s->control = malloc(control_size), s->code = malloc(code_size);
        ask = calloc(uses, sizeof *ask), asks = calloc(uses, sizeof *asks);
        if (s->control && s->code && ask && asks) {
            memcpy(s->control, control, control_size), memcpy(s->code, code, code_size);
            s->control_size = control_size, s->code_size = code_size;
            n_seen++;
            for (uint32_t k = first_use[i]; k < first_use[i + 1]; k++) {
                const uint16_t *u = known_use[use_of[k]];
                int a = u[0], b = u[2] == NONE ? -1 : u[2];
                if (!stages[a].control || (b >= 0 && !stages[b].control)) continue;   // the other half is still to come
                int got = stage_copy(a, u[1], &ask[n][0]);
                if (got && b >= 0) got += stage_copy(b, u[3], &ask[n][1]);
                if (got == (b >= 0 ? 2 : 1)) asks[n][0] = got, asks[n++][1] = u[4] == NONE ? -1 : u[4], n_asked++;
                else if (got) free(ask[n][0].control), free(ask[n][0].code);
            }
            // Only now: a use freed its stages above while another still needed one.
            for (uint32_t k = first_use[i]; k < first_use[i + 1]; k++) {
                const uint16_t *u = known_use[use_of[k]];
                int b = u[2] == NONE ? -1 : u[2];
                if (!stages[u[0]].control || (b >= 0 && !stages[b].control)) continue;
                stage_used(u[0]);
                if (b >= 0) stage_used(b);
            }
        } else free(s->control), free(s->code), s->control = s->code = NULL;
    }
    int seen = n_seen, asked = n_asked;
    plat_mutex_unlock(&lock);
    for (int k = 0; k < n; k++) gfx_shader_known(ask[k], asks[k][0], asks[k][1]);
    if (n && (asked / 100 != (asked - n) / 100 || seen == COUNT(known_id)))
        rt_log("vk_known: %d of %d known shader stages registered, %d of %d draws and dispatches being prepared", seen,
               COUNT(known_id), asked, COUNT(known_use));
    free(ask), free(asks);
    return 1;
}
