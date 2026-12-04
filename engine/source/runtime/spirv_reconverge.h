// Maximal reconvergence for one compute module, a test switch for GitHub #64 (vk_pipeline.c, CS_TEST_MODE=reconverge).
//
// The game's compute code was written for a GPU whose compiler marks where a warp's threads meet again (BSSY/BSYNC);
// the lowering drops those marks, and a SPIR-V module promises nothing about where its invocations reconverge. With
// VK_KHR_shader_maximal_reconvergence on, the execution mode MaximallyReconvergesKHR asks the driver to keep the
// invocations of a subgroup together wherever the module's structured control flow lets them, which is what the
// native code's ballots and shuffles took for granted. Whether that ends the hang of cs e697777647454fab on NVIDIA's
// 591 drivers is what the switch is for.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// A copy of the SPIR-V module w (words long) with OpExtension "SPV_KHR_maximal_reconvergence" after its capabilities
// and extensions and OpExecutionMode <entry> MaximallyReconvergesKHR (6023) after its last entry point or execution
// mode, one per entry point; *out_n its length. NULL when w is not SPIR-V, is malformed, has no entry point or has
// the execution mode already: the caller then uses w.
static inline uint32_t *spirv_reconverge(const uint32_t *w, uint64_t words, uint64_t *out_n) {
    static const char ext[] = "SPV_KHR_maximal_reconvergence";
    enum { EXT_WORDS = (sizeof ext + 3) / 4, MODE = 6023 };
    if (!w || words < 5 || w[0] != 0x07230203u) return NULL;
    uint64_t ext_at = 0, mode_at = 0;
    uint32_t entries[16];
    int n_entries = 0;
    for (uint64_t i = 5; i < words;) {
        uint32_t wc = w[i] >> 16, op = w[i] & 0xffffu;
        if (!wc || i + wc > words) return NULL;
        if (op == 17 || op == 10) ext_at = i + wc;                           // OpCapability, OpExtension
        else if (op == 15 && wc >= 3) {                                      // OpEntryPoint model id name...
            if (n_entries == 16) return NULL;
            entries[n_entries++] = w[i + 2];
            mode_at = i + wc;
        } else if (op == 16 || op == 331) {                                  // OpExecutionMode(Id) entry mode...
            if (op == 16 && wc >= 3 && w[i + 2] == MODE) return NULL;
            mode_at = i + wc;
        } else if (op == 54) break;                                          // OpFunction: past every section above
        i += wc;
    }
    if (!n_entries || !ext_at || mode_at < ext_at) return NULL;
    uint64_t add = 1 + EXT_WORDS + 3u * (uint64_t)n_entries, n = words + add;
    uint32_t *o = calloc((size_t)n, 4);
    if (!o) return NULL;
    memcpy(o, w, (size_t)ext_at * 4);
    o[ext_at] = (uint32_t)(1 + EXT_WORDS) << 16 | 10u;                      // OpExtension "..."
    memcpy(o + ext_at + 1, ext, sizeof ext);                                 // zero padded by calloc
    uint64_t at = ext_at + 1 + EXT_WORDS;
    memcpy(o + at, w + ext_at, (size_t)(mode_at - ext_at) * 4);
    at += mode_at - ext_at;
    for (int k = 0; k < n_entries; k++, at += 3) o[at] = 3u << 16 | 16u, o[at + 1] = entries[k], o[at + 2] = MODE;
    memcpy(o + at, w + mode_at, (size_t)(words - mode_at) * 4);
    *out_n = n;
    return o;
}
