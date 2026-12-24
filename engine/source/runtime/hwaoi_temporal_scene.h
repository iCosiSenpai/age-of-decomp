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
#include <math.h>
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

// Where a scene's camera stands and looks, from its position and view-projection (row vectors: the last column is the
// view direction, the second one is as long as 1 / tan(fov / 2)). 0: no perspective camera.
typedef struct { double fwd[3], tan_half; float pos[3]; } HwaoiView;
static inline int hwaoi_view(const double vp[16], const float pos[3], HwaoiView *v) {
    double f = 0, y = 0;
    for (int i = 0; i < 3; i++) f += vp[i * 4 + 3] * vp[i * 4 + 3], y += vp[i * 4 + 1] * vp[i * 4 + 1];
    if (!(f > 0 && y > 0)) return 0;
    for (int i = 0; i < 3; i++) v->fwd[i] = vp[i * 4 + 3] / sqrt(f), v->pos[i] = pos[i];
    v->tan_half = 1 / sqrt(y);
    return 1;
}

// A camera that is not the last scene's moved on but another one (a cut in a film, a reverse shot, a close-up, a
// teleport): the last picture and the motion between the two cameras mean nothing for it, and the upscalers ask to be
// told (their reset flag). Each limit is 1.5 times the fastest a battle's camera was seen to go, as the motion vectors
// follow such a camera and its history is good; a camera wrongly taken for a cut costs one scene without history. From
// the cameras of 59,008 scenes logged in battles and in the training field on 2026-11-30 (units are about centimetres):
// - turn: the right stick held over turns it 200 degrees a second, and CAMERA_SPEED makes that up to 600. So 30 degrees
//   a scene at 30 FPS; turned that far, nearly half of the picture is new.
// - move: it follows the hero's lunge in an attack at up to 43,300 units a second (481 in one scene at 90 FPS). Turning
//   around him, 783 units away, it makes 8,200 at most. So 2,167 units a scene at 30 FPS. The cuts inside those battles
//   were 334 to 665 units: one as short as that, which neither turns nor zooms, is not told from a lunge.
// - zoom: a special attack's close-up goes up to 1.22 times a scene, two scenes in a row (training field, 2026-12-24: with
//   an estimate of 1.15 it lost its history there).
// A scene counts as 1/30 s at least (at a higher rate the replay's own timing is too uneven to go by), and as 1/10 s at
// most. TEMPORAL_LOG=1 says each new history with its reason, and how near to the limits the camera came.
#define HWAOI_CUT_TURN 900.0        // degrees a second
#define HWAOI_CUT_MOVE 65000.0      // units a second
#define HWAOI_CUT_ZOOM 1.8          // times the last field of view, or its inverse
#define HWAOI_CUT_MIN_S (1 / 30.0)
#define HWAOI_CUT_MAX_S (1 / 10.0)
// Presents without a scene (a film, a loading screen, a menu of its own) after which the last picture is old. One or two
// lie between two scenes in play.
#define HWAOI_CUT_PRESENTS 6

typedef struct { double turn, move, zoom, turn_max, move_max; } HwaoiCut;   // degrees, units, times; and the limits
static inline int hwaoi_temporal_cut(const HwaoiView *now, const HwaoiView *last, double seconds, HwaoiCut *c) {
    double dot = 0, d2 = 0, s = seconds;
    for (int i = 0; i < 3; i++) {
        double d = (double)now->pos[i] - last->pos[i];
        dot += now->fwd[i] * last->fwd[i], d2 += d * d;
    }
    s = s > HWAOI_CUT_MAX_S ? HWAOI_CUT_MAX_S : s > HWAOI_CUT_MIN_S ? s : HWAOI_CUT_MIN_S;
    c->turn = acos(dot > 1 ? 1 : dot < -1 ? -1 : dot) * (180 / 3.14159265358979), c->move = sqrt(d2);
    c->zoom = now->tan_half > last->tan_half ? now->tan_half / last->tan_half : last->tan_half / now->tan_half;
    c->turn_max = HWAOI_CUT_TURN * s, c->move_max = HWAOI_CUT_MOVE * s;
    return !(c->turn <= c->turn_max && c->move <= c->move_max && c->zoom <= HWAOI_CUT_ZOOM);
}
