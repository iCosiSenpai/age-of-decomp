// Loads of one fixed word of a compute shader's shared memory, made values of the whole subgroup (GitHub #81).
//
// AMD's driver for RDNA 3 and 4 (LLPC) is built with an LLVM that loses a condition: its SIPreEmitPeephole took out the
// `s_and vcc, exec, vcc` between a vector compare and the branch on it without looking whether SCC, which that
// instruction sets too, is read (llvm/llvm-project#215745, corrected there on 2026-08-13 by #215829). The choice made
// on the same condition then goes by whatever an earlier instruction left in SCC:
//
//     s_lshr_b32 s3, s1, 2 ; v_cmp_lt_i32 vcc, -1, v0 ; s_cselect_b32 s1, 0, s3 ; s_cbranch_vccnz ...
//
// That is the game's compute shader 68d5a4a7d11492b9, which ages its effects' particles, in amdllpc's output for RDNA 3
// and 4. It read a particle's lifetime from entry 0 of a table instead of entry 303, got zero and let the particle die
// in its first frame; the characters' lamps are such particles, and gave no light on an RX 9070 XT and an RX 9070 GRE.
//
// It takes a value every lane shares that sits in a vector register, which is where a load from shared memory puts it.
// Behind OpGroupNonUniformBroadcastFirst it is in a scalar register and the compare sets SCC itself. No result changes:
// AMD's lanes run the load together, at one address. Of 1,029 shaders recorded in play, translated for these cards and
// compiled with amdllpc, only that program loses a condition, in each of its variants, and none does with this. The
// RDNA 4 code of the whole particle update, run in an emulator, gives a GeForce's results with it.
//
// For LLPC alone. On an RTX 5070 Ti one such broadcast in cs 3b81ab5e452ec035 (64 invocations a workgroup, loops in
// loops) loses the device: lanes there go their own ways, and a group operation may wait for the others.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// A copy of the module with that instruction after each 32-bit load from Workgroup memory whose indices are all constants
// (or the minimum of two constants, the translator's bound on them); NULL (the caller keeps the module) when there is
// none or the module cannot be read. *out_n: its length in words.
static inline uint32_t *spirv_shared_uniform(const uint32_t *w, uint64_t words, uint64_t *out_n) {
    enum { OP_EXTINST = 12, OP_CAPABILITY = 17, OP_TYPE_INT = 21, OP_TYPE_POINTER = 32, OP_CONSTANT = 43, OP_VARIABLE = 59, OP_LOAD = 61,
           OP_ACCESS_CHAIN = 65, OP_BROADCAST_FIRST = 338, CAP_BALLOT = 64, STORAGE_WORKGROUP = 4, UMIN = 38, SCOPE_SUBGROUP = 3 };
    // a constant; a fixed word of it; a pointer type to it; a 32-bit integer type; a variable in it
    enum { IS_CONST = 1, IS_FIXED = 2, IS_SHARED = 4, IS_INT = 8, IS_VARIABLE = 16 };
    if (!w || words < 6 || w[0] != 0x07230203u || w[1] < 0x00010300u || !w[3] || w[3] > (1u << 26)) return NULL;
    uint32_t bound = w[3], loads = 0, scope_type = 0;
    uint64_t caps = 5, type_end = 0;
    int ballot = 0;
    uint8_t *is = calloc(bound, 1);
    if (!is) return NULL;
    for (uint64_t i = 5; i < words; i += w[i] >> 16) {
        uint32_t n = w[i] >> 16, op = w[i] & 0xffff;
        const uint32_t *a = w + i;
        if (!n || i + n > words) goto none;
        if (op == OP_CAPABILITY && n == 2) caps = i + n, ballot |= a[1] == CAP_BALLOT;
        else if (op == OP_TYPE_INT && n == 4 && a[1] < bound && a[2] == 32) {
            is[a[1]] |= IS_INT;
            if (!type_end) type_end = i + n, scope_type = a[1];
        } else if (op == OP_TYPE_POINTER && n == 4 && a[1] < bound && a[2] == STORAGE_WORKGROUP) is[a[1]] |= IS_SHARED;
        else if (op == OP_CONSTANT && n >= 4 && a[2] < bound) is[a[2]] |= IS_CONST;
        else if (op == OP_VARIABLE && n >= 4 && a[2] < bound && a[3] == STORAGE_WORKGROUP) is[a[2]] |= IS_VARIABLE;
        else if (op == OP_EXTINST && n == 7 && a[2] < bound && a[4] == UMIN && a[5] < bound && a[6] < bound &&
                 is[a[5]] & is[a[6]] & IS_CONST) is[a[2]] |= IS_CONST;
        else if (op == OP_ACCESS_CHAIN && n >= 5 && a[1] < bound && a[2] < bound && (is[a[1]] & IS_SHARED)) {
            int fixed = a[3] < bound && (is[a[3]] & IS_VARIABLE);   // not a pointer that another chain made: its index may differ
            for (uint32_t k = 4; k < n; k++) fixed &= a[k] < bound && (is[a[k]] & IS_CONST);
            if (fixed) is[a[2]] |= IS_FIXED;
        } else if (op == OP_LOAD && n >= 4 && a[1] < bound && a[3] < bound && (is[a[1]] & IS_INT) && (is[a[3]] & IS_FIXED)) loads++;
    }
    if (!loads || !type_end) goto none;
    uint64_t total = words + (ballot ? 0 : 2) + 4 + 5ull * loads, o = 0;
    uint32_t *out = malloc((size_t)total * 4);
    if (!out) goto none;
    uint32_t scope = bound, next = bound + 1;   // the Subgroup scope's constant; then an id for each load
    memcpy(out, w, (size_t)caps * 4), o = caps;
    if (!ballot) out[o++] = 2u << 16 | OP_CAPABILITY, out[o++] = CAP_BALLOT;
    for (uint64_t i = caps; i < words; i += w[i] >> 16) {
        uint32_t n = w[i] >> 16, op = w[i] & 0xffff;
        memcpy(out + o, w + i, (size_t)n * 4);
        if (op == OP_LOAD && n >= 4 && w[i + 1] < bound && w[i + 3] < bound && (is[w[i + 1]] & IS_INT) && (is[w[i + 3]] & IS_FIXED)) {
            out[o + 2] = next, o += n;   // the load gets the new id, and its own goes to the broadcast
            out[o++] = 5u << 16 | OP_BROADCAST_FIRST, out[o++] = w[i + 1], out[o++] = w[i + 2], out[o++] = scope, out[o++] = next++;
        } else o += n;
        if (i + n == type_end)
            out[o++] = 4u << 16 | OP_CONSTANT, out[o++] = scope_type, out[o++] = scope, out[o++] = SCOPE_SUBGROUP;
    }
    out[3] = next;
    free(is);
    *out_n = o;
    return out;
none:
    free(is);
    return NULL;
}
