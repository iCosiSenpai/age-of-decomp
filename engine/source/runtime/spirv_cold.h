// A shader module no cache has seen, for TOTK_PIPELINE_COLD (vk_pipeline.c, GitHub #83 and #85).
//
// On a player's first start after an update every shader the game meets is new to the graphics driver, and some of the
// game's compute shaders then take the driver seconds to build. A developer PC has them in its driver's disk cache, so
// TOTK_PIPELINE_COLD gives every module the driver gets one more constant, unused, of a value new to the process: the
// driver drops it and compiles the same code, but its caches, keyed on the module's bytes, have not seen it.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// A copy of the SPIR-V module w (words long) with OpConstant value as a new id right after its first 32-bit OpTypeInt
// (types and constants may interleave, and the constant follows its type), and the id bound one higher; *out_n its
// length (words + 4). NULL when w is not SPIR-V or has no such type before its first function: the caller then uses w.
static inline uint32_t *spirv_cold(const uint32_t *w, uint64_t words, uint32_t value, uint64_t *out_n) {
    if (!w || words < 5 || w[0] != 0x07230203u) return NULL;
    for (uint64_t i = 5; i < words;) {
        uint32_t wc = w[i] >> 16, op = w[i] & 0xffffu;
        if (!wc || i + wc > words || op == 54) return NULL;   // 54: OpFunction, past the types and constants
        if (op == 21 && wc == 4 && w[i + 2] == 32) {            // 21: OpTypeInt result width signedness
            uint64_t at = i + wc;
            uint32_t *o = malloc((size_t)(words + 4) * 4);
            if (!o) return NULL;
            memcpy(o, w, (size_t)at * 4);
            o[at] = 4u << 16 | 43u, o[at + 1] = w[i + 1], o[at + 2] = w[3], o[at + 3] = value;   // 43: OpConstant
            memcpy(o + at + 4, w + at, (size_t)(words - at) * 4);
            o[3] = w[3] + 1;
            *out_n = words + 4;
            return o;
        }
        i += wc;
    }
    return NULL;
}
