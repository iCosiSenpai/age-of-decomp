// vk_known.c alone: what it hands to the workers when the game registers stages. The list is the test's own
// (VK_KNOWN_LIST), made of the hashes of four made-up stages; no game, GPU or translator.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cfg.h"
#include "gfx.h"
#include "host.h"
#include "platform/platform.h"
#include "vk.h"
#include "vk_known.h"
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
static const char *off;
const char *cfg_get(const char *name) { return !strcmp(name, "TOTK_KNOWN_SHADERS") ? off : NULL; }
const char *cfg_value(const char *name) { (void)name; return "1"; }
int vk_pipeline_async_on(void) { return 1; }
void rt_log(const char *fmt, ...) { (void)fmt; }
void plat_mutex_lock(PlatMutex *m) { (void)m; }
void plat_mutex_unlock(PlatMutex *m) { (void)m; }
int nvn2_lower(const uint8_t *c, const uint8_t *k, const uint8_t **oc, const uint8_t **ok) { (void)c, (void)k, (void)oc, (void)ok; return 0; }
int gfx_shader_code_hash(int s, const uint8_t *c, const uint8_t *k, uint64_t n, uint8_t o[32]) { (void)s, (void)c, (void)k, (void)n, (void)o; return 0; }
void gfx_shader_answers_unpack(const uint8_t p[GFX_ANSWERS_PACKED], GfxShaderAnswers *a) {
    memset(a, 0, sizeof *a);
    memcpy(a->tex_type, p, 32), a->geometry_input = p[GFX_ANSWERS_PACKED - 1];
}

enum { CONTROL = 0xd8, CODE = 1003 };
static uint8_t control[4][CONTROL], code[4][CODE];
static int n, got_n[16], got_stage[16][2], got_what[16][2], got_tex[16][2], got_tag[16];
static VkPipeState got_state;
void vk_pipeline_known(const VkPipeState *s) { got_state = *s; }
void gfx_shader_known(GfxAheadStage *s, int k, int tag) {
    got_tag[n] = tag;
    for (int i = 0; i < k; i++) {
        got_stage[n][i] = s[i].stage, got_what[n][i] = -1, got_tex[n][i] = s[i].a.tex_type[3];
        for (int j = 0; j < 4; j++)
            if (!memcmp(s[i].control, control[j], CONTROL) && !memcmp(s[i].code, code[j], CODE)) got_what[n][i] = j;
        free(s[i].control), free(s[i].code);
    }
    got_n[n++] = k;
}
static int reg(int i) { return vk_known_stage(control[i], CONTROL, code[i], CODE); }

int main(int argc, char **argv) {
    for (int i = 0; i < 4; i++) {
        for (int k = 0; k < CONTROL; k++) control[i][k] = (uint8_t)(k * 3 + i);
        for (int k = 0; k < CODE; k++) code[i][k] = (uint8_t)(k * 7 + (k == CODE - 1 ? i : 0));   // they differ in the last byte alone
    }
    if (argc > 1 && !strcmp(argv[1], "hashes")) {
        for (int i = 0; i < 4; i++) printf("%016llx\n", (unsigned long long)vk_known_hash(control[i], CONTROL, code[i], CODE));
        return 0;
    }
    if (argc > 1) {                                        // KNOWN_SHADERS=0
        off = "0";
        CHECK(!reg(0) && !reg(1) && !n);
        return puts("off"), 0;
    }
    // The list: vertex 0 with fragment 1, under two states; vertex 0 with fragment 2; compute 3.
    CHECK(reg(1) && n == 0);                               // nothing until its other half is there
    CHECK(reg(0) && n == 2);
    for (int i = 0; i < 2; i++)
        CHECK(got_n[i] == 2 && got_what[i][0] == 0 && got_what[i][1] == 1 && got_stage[i][0] == GFX_STAGE_VS && got_stage[i][1] == GFX_STAGE_FS);
    CHECK(got_tex[0][1] != got_tex[1][1] && got_tex[0][1] + got_tex[1][1] == GFX_TEX_BUFFER + GFX_TEX_2D);
    CHECK(reg(3) && n == 3 && got_n[2] == 1 && got_what[2][0] == 3 && got_stage[2][0] == GFX_STAGE_CS);
    CHECK(reg(0) && reg(1) && reg(3) && n == 3);           // registered again: prepared once
    CHECK(reg(2) && n == 4 && got_what[3][0] == 0 && got_what[3][1] == 2);
    code[2][5] ^= 1;
    CHECK(!reg(2) && n == 4);                              // another program
    CHECK(reg(0) && n == 4);
    // Vertex 0 with fragment 2 is a pass that samples its own depth: its whole pipeline is prepared, with the state of the list.
    CHECK(got_tag[0] == -1 && got_tag[1] == -1 && got_tag[2] == -1 && got_tag[3] == 0);
    const GfxShader *vs = (const void *)&control[0], *fs = (const void *)&control[1];
    vk_known_made(vs, fs, got_tag[3]);
    CHECK(got_state.vs == vs && got_state.fs == fs && !got_state.gs && got_state.feedback == 2 && got_state.depth_fmt == 0x82 && got_state.samples == 1);
    CHECK(got_state.vstream[15].stride == 0 && got_state.color_fmt[0] == 0x7a);
    got_state.vs = NULL, vk_known_made(vs, fs, 1);         // no such state
    CHECK(!got_state.vs);
    puts("known shaders checked");
    return 0;
}
