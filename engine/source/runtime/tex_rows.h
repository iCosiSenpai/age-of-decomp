// The rows of a texture that lie in the storage pages written since its last upload, so that a large texture the game
// changes a little in every frame (its 1024x1600 text texture) is not uploaded whole each time. For one level and one
// layer of an uncompressed 2D texture; anything else is uploaded whole (vk_texture.c upload_rows).
#pragma once
#include <stdint.h>
#include <string.h>

#include "nvn_tex.h"
#include "tex.h"

typedef struct { uint32_t y0, y1; } TexRows;

typedef struct {
    int linear;
    uint32_t row_bytes, rows;
    uint32_t step;        // rows of one unit of the storage: 1, or the 8 << th of a block row
    uint64_t step_bytes;  // its bytes
    unsigned th;
} TexRowGeom;

// 0: not a texture for it.
static inline int tex_rows_geom(const nvn_texdesc *d, TexRowGeom *g) {
    int bw, bh, bpb = nvn_fmt_bpb(d->format, &bw, &bh);
    if (bpb <= 0 || bw != 1 || bh != 1 || d->target != 1 || d->samples > 1 || d->levels > 1 || d->width <= 0 || d->height <= 0) return 0;
    *g = (TexRowGeom){.linear = nvn_tex_is_linear(d), .row_bytes = (uint32_t)d->width * (uint32_t)bpb, .rows = (uint32_t)d->height, .step = 1};
    if (g->linear) return g->step_bytes = nvn_tex_linear_stride(d), g->step_bytes >= g->row_bytes;
    uint32_t rb, rows, slices, b;
    uint64_t base;
    unsigned td;
    if (nvn_deswizzle_geom(d, 0, 0, &rb, &rows, &slices, &base, &g->th, &td, &b) || base || td || slices != 1 || rb != g->row_bytes) return 0;
    g->step = 8u << g->th, g->step_bytes = (uint64_t)((rb + 63) / 64) * (512ull << g->th);
    return 1;
}

// The rows the n spans touch, merged, into out[n] at most; how many.
static inline int tex_rows_of(const TexRowGeom *g, const TexSpan *s, int n, TexRows *out) {
    int m = 0;
    for (int i = 0; i < n; i++) {
        uint64_t a = s[i].lo / g->step_bytes * g->step, b = (s[i].hi + g->step_bytes - 1) / g->step_bytes * g->step;
        if (b > g->rows) b = g->rows;
        if (a >= b) continue;   // the storage's end past the last row
        if (m && a <= out[m - 1].y1) { if (b > out[m - 1].y1) out[m - 1].y1 = (uint32_t)b; }
        else out[m++] = (TexRows){(uint32_t)a, (uint32_t)b};
    }
    return m;
}

// Rows r of the storage into dst, row_bytes apart. r begins at a multiple of g->step.
static inline void tex_rows_read(const TexRowGeom *g, const void *storage, TexRows r, uint8_t *dst) {
    uint8_t *from = (uint8_t *)storage + r.y0 / g->step * g->step_bytes;
    if (g->linear)
        for (uint32_t y = r.y0; y < r.y1; y++, from += g->step_bytes, dst += g->row_bytes) memcpy(dst, from, g->row_bytes);
    else tex_bl_copy(from, dst, g->row_bytes, g->row_bytes, r.y1 - r.y0, 1, g->th, 0, 1);
}
