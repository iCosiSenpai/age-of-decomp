// FP32 denormals flushed to zero in a shader module, as the console's GPU does (vk_pipeline.c, vk_caps.c ftz32).
//
// The game's shaders are compiled for NVIDIA's GPU, whose 32-bit float instructions flush denormals (.FTZ). The
// translated SPIR-V says nothing about them, so a driver may keep them: Intel's Windows driver does (it offers both
// modes), and the sky's scattering shader, drawn into the environment cube at the map's load, then gave a blue of
// 39,936 where NVIDIA gives 80; through that cube every lit surface turned blue (an Arrow Lake iGPU, driver 101.9261;
// research/intel-igpu-2026-12-24.md). Declaring DenormFlushToZero for 32-bit floats makes the driver do what the game
// was written for.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// A copy of the SPIR-V module w (words long) with OpCapability DenormFlushToZero, OpExtension "SPV_KHR_float_controls"
// (only below SPIR-V 1.4, where the capability is core) and OpExecutionMode DenormFlushToZero 32 for every entry point
// that has no 32-bit denormal mode of its own; *out_n its length. NULL when w is not SPIR-V, its preamble cannot be
// read, or nothing needs adding: the caller then uses w as it is.
static inline uint32_t *spirv_ftz32(const uint32_t *w, uint64_t words, uint64_t *out_n) {
    enum { CAP = 4465, MODE = 4460, PRESERVE = 4459, MAX_ENTRIES = 16 };
    static const char ext[] = "SPV_KHR_float_controls";   // 22 bytes + NUL, 6 words
    if (!w || words < 5 || w[0] != 0x07230203u) return NULL;
    uint64_t after_caps = 0, after_modes = 0;
    uint32_t entry[MAX_ENTRIES];
    int n_entry = 0, has_cap = 0, has_ext = w[1] >= 0x00010400u, moded[MAX_ENTRIES] = {0};
    for (uint64_t i = 5; i < words;) {
        uint32_t wc = w[i] >> 16, op = w[i] & 0xffffu;
        if (!wc || i + wc > words) return NULL;
        if (op == 54) break;                                                   // OpFunction: past the preamble
        if (op == 17) {                                                        // OpCapability
            after_caps = i + wc;
            if (wc == 2 && w[i + 1] == CAP) has_cap = 1;
        } else if (op == 10 && wc >= 7 && !memcmp(&w[i + 1], ext, sizeof ext)) {   // OpExtension
            has_ext = 1;
        } else if (op == 15 && wc >= 3) {                                      // OpEntryPoint model %id name...
            if (n_entry == MAX_ENTRIES) return NULL;
            entry[n_entry++] = w[i + 2];
            after_modes = i + wc;
        } else if (op == 16 || op == 331) {                                    // OpExecutionMode(Id) %id mode ...
            after_modes = i + wc;
            if (wc == 4 && (w[i + 2] == MODE || w[i + 2] == PRESERVE) && w[i + 3] == 32)
                for (int e = 0; e < n_entry; e++)
                    if (entry[e] == w[i + 1]) moded[e] = 1;
        }
        i += wc;
    }
    int add_modes = 0;
    for (int e = 0; e < n_entry; e++) add_modes += !moded[e];
    if (!after_caps || !after_modes || after_modes < after_caps || !add_modes) return NULL;
    uint64_t extra = (has_cap ? 0 : 2) + (has_ext ? 0 : 7) + 4u * (uint64_t)add_modes;
    uint32_t *o = malloc((size_t)(words + extra) * 4);
    if (!o) return NULL;
    uint64_t k = after_caps;
    memcpy(o, w, (size_t)after_caps * 4);
    if (!has_cap) o[k++] = 2u << 16 | 17u, o[k++] = CAP;
    if (!has_ext) {
        o[k++] = 7u << 16 | 10u;
        memset(o + k, 0, 24);
        memcpy(o + k, ext, sizeof ext);
        k += 6;
    }
    memcpy(o + k, w + after_caps, (size_t)(after_modes - after_caps) * 4);
    k += after_modes - after_caps;
    for (int e = 0; e < n_entry; e++)
        if (!moded[e]) o[k++] = 4u << 16 | 16u, o[k++] = entry[e], o[k++] = MODE, o[k++] = 32;
    memcpy(o + k, w + after_modes, (size_t)(words - after_modes) * 4);
    *out_n = k + (words - after_modes);
    return o;
}
