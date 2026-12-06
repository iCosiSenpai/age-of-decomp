// Age of Decomp (GitHub #82): where HWAoI's scene ends for the temporal path (vk_temporal.c), named by the game's own
// shader and not by our translation of it.
//
// The scene ends at the bloom chain's first draw: one R11G11B10F target half the lighting target's width, no depth,
// fragment stage HWAOI_BLOOM_FS_ORIGIN. Up to 0.3.9 that stage was known by the FNV-1a hash of its SPIR-V (ea72...).
// 0.4.0's translator changes (KIL as a demote, zero-initialised locals, integer texel buffers) changed the SPIR-V of
// every shader, so the hash no longer matched, the scene's end was never met, and DLSS, DLAA, FSR 3/4 and frame
// generation did not run, with the game's own upscale shown instead: the picture was softer and frame generation off.
// The NVN 2 name of the stage (nvn2_origin: the game's code, as vk_dump.c and the scene sharpness hook use it) does not
// change with the translator. Two earlier half-width passes (a copy after the lighting, a DoF-like effect) also read the
// scene colour, so the shape alone does not end the scene.
#pragma once
#include <stdint.h>

// The bloom's first fragment stage. In frame dumps of 0.3.x (passes.txt, six of them at four scene sizes, 2026-11-19 to
// 11-30) it is the pass "vs 325a4be2afc76a78 fs ea720eaba64c5709 ... nvn2 92a6d9e3f171e42e nvn2 0df22c8c09b94a72": the
// second nvn2 is the fragment stage (the first, the vertex stage, is shared by the whole bloom chain). The two passes
// of the same shape that come earlier or later in the frame have other fragment stages: the copy after the lighting
// 5f811bd277d18501, the bloom's last step up 65e9b3d59a26cdf5.
#define HWAOI_BLOOM_FS_ORIGIN UINT64_C(0x0df22c8c09b94a72)

// 1 when a draw is the bloom chain's first: fs_origin its fragment stage's NVN 2 name, has_depth whether a depth
// target is bound, ncolor its colour targets, light whether target 0 has the lighting's format (R11G11B10F), width
// target 0's width and scene_width the lighting target's.
static inline int hwaoi_temporal_scene_end(uint64_t fs_origin, int has_depth, int ncolor, int light, uint32_t width,
                                           uint32_t scene_width) {
    return fs_origin == HWAOI_BLOOM_FS_ORIGIN && fs_origin && !has_depth && ncolor == 1 && light &&
           (uint64_t)width * 2 + 2 >= scene_width && (uint64_t)width * 2 <= (uint64_t)scene_width + 2;
}
