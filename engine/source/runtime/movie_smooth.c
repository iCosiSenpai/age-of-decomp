// Motion-compensated frame interpolation of the game's movies on the processor (GitHub #36). The movies are 1920x1080 at
// 30 fps, so 33 ms are there for each picture; this takes a few on four threads.
//
// 1. Motion, from each picture to the other: where does this block of the old one lie in the new one, and the other way.
//    Searched from 1/8 of the size up to the full one; each level starts from the vectors of the coarser one, of the
//    neighbours and of the picture before, and takes the best after a small search, where a vector unlike its
//    neighbours' costs more (a match by chance in a flat or repeating area loses).
// 2. A vector for each block of the picture in between, chosen among those that pass through it and no others: a block
//    searched freely there steps over what stands in its way, a flame say, finds the same wall on both sides and the
//    flame is gone. Vectors are whole pixels and an odd one is split unevenly, so nothing is ever filtered: a picture
//    softer than its neighbours would flicker at 30 Hz.
// 3. The picture. 16x16 blocks every 8 pixels, each the mean of its two ends, laid over each other with a window that
//    falls towards their edges. A pixel where the two ends differ counts less, so along the edge of something that moves
//    the block that has it right decides.
// 4. No picture where the scene changes: most blocks then find nothing alike.
#include <immintrin.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "movie_smooth.h"
#include "platform/platform.h"

enum { LEVELS = 4, STEP = 8, BLOCK = 16, MAX_THREADS = 8 };
enum { MAX_V = 136, PAD = MAX_V + BLOCK + STEP };   // longest vector, full size: it and a block stay inside the border
enum { THROUGH = 6 };   // vectors kept for a block of the picture in between
// What a pixel away from the neighbours' vector costs, per block of 256 pixels: at the coarsest to the second finest
// level, at the full size and for the picture in between. Measured on seven movies of the game with every second picture
// left out and made again: strong ties win in all but nearly still scenes, and they spare searching.
enum { TIE = 64, TIE_FULL = 128, TIE_BETWEEN = 128 };

typedef struct { int16_t x, y; } Vec;
typedef struct { uint8_t *mem, *at; int w, h, stride; } Plane;   // at: the pixel (0, 0), PAD pixels of border around
typedef struct { Plane y[LEVELS], uv; int have; } Picture;

struct MovieSmooth {
    int w, h, threads;
    Picture pic[2];
    int last;                            // index in pic of the picture given before
    int bx[LEVELS], by[LEVELS];          // blocks of each level
    // [0] from the old picture to the new one, [1] from the new one to the old one
    Vec *v[2][LEVELS], *old[2], *clean[2];   // old: the full size's vectors of the picture before
    uint32_t *sad[2];                    // the full size's, of the vector chosen
    uint32_t off;                        // movie_smooth_next: of the last pair, when measured
    int measured;
    int have_old, way;                   // way: the direction the job works on
    Vec (*through)[THROUGH];             // the vectors that pass through each block of the picture in between
    uint8_t *nthrough;
    Vec *mid;                            // the one chosen
    uint32_t *midsad;
    uint8_t window[2][STEP][BLOCK];      // how much a block counts: [its upper or lower half][row][column], 1..15
    const uint8_t *in;
    uint8_t *out;
    // the helpers: one job at a time, its parts taken from a counter
    void (*job)(MovieSmooth *, int part);
    int parts, quit, nhelp;
    volatile int32_t next_part;
    int left;
    uint64_t round;
    PlatMutex mu;
    PlatCond go, done;
    PlatThread *help[MAX_THREADS];
};

static void parts_run(MovieSmooth *s) {
    for (int p; (p = __atomic_fetch_add(&s->next_part, 1, __ATOMIC_ACQ_REL)) < s->parts;) s->job(s, p);
}
static void helper(void *arg) {
    MovieSmooth *s = arg;
    uint64_t seen = 0;
    plat_mutex_lock(&s->mu);
    for (;;) {
        while (!s->quit && s->round == seen) plat_cond_wait(&s->go, &s->mu);
        if (s->quit) break;
        seen = s->round;
        plat_mutex_unlock(&s->mu);
        parts_run(s);
        plat_mutex_lock(&s->mu);
        if (!--s->left) plat_cond_signal(&s->done);
    }
    plat_mutex_unlock(&s->mu);
}
static void run(MovieSmooth *s, void (*job)(MovieSmooth *, int), int parts) {
    plat_mutex_lock(&s->mu);
    s->job = job, s->parts = parts;
    __atomic_store_n(&s->next_part, 0, __ATOMIC_RELEASE);
    s->left = s->nhelp;
    s->round++;
    plat_cond_broadcast(&s->go);
    plat_mutex_unlock(&s->mu);
    parts_run(s);
    plat_mutex_lock(&s->mu);
    while (s->left) plat_cond_wait(&s->done, &s->mu);
    plat_mutex_unlock(&s->mu);
}

static int plane_new(Plane *p, int w, int h) {
    p->w = w, p->h = h, p->stride = (w + 2 * PAD + 63) & ~63;
    p->mem = malloc((size_t)p->stride * (size_t)(h + 2 * PAD) + 64);
    if (!p->mem) return 0;
    p->at = p->mem + (size_t)PAD * p->stride + PAD;
    return 1;
}
// The border repeats the picture's edge. unit: 2 for interleaved UV.
static void plane_pad_rows(Plane *p, int y0, int y1, int unit) {
    for (int y = y0; y < y1; y++) {
        uint8_t *r = p->at + (ptrdiff_t)y * p->stride;
        if (unit == 1) memset(r - PAD, r[0], PAD), memset(r + p->w, r[p->w - 1], PAD);
        else for (int x = 0; x < PAD; x += 2) memcpy(r - PAD + x, r, 2), memcpy(r + p->w + x, r + p->w - 2, 2);
    }
}
static void plane_pad_ends(Plane *p) {
    size_t n = (size_t)p->w + 2 * PAD;
    uint8_t *first = p->at - PAD, *end = first + (ptrdiff_t)(p->h - 1) * p->stride;
    for (int y = 1; y <= PAD; y++) memcpy(first - (ptrdiff_t)y * p->stride, first, n), memcpy(end + (ptrdiff_t)y * p->stride, end, n);
}

// Half the size, each pixel the mean of four.
static void halve_rows(const Plane *a, Plane *b, int y0, int y1) {
    const __m256i one = _mm256_set1_epi8(1), two = _mm256_set1_epi16(2);
    for (int y = y0; y < y1; y++) {
        const uint8_t *r = a->at + (ptrdiff_t)2 * y * a->stride, *t = r + a->stride;
        uint8_t *o = b->at + (ptrdiff_t)y * b->stride;
        for (int x = 0; x < b->w; x += 16) {   // past the width: into the border, which is written afterwards
            __m256i u = _mm256_maddubs_epi16(_mm256_loadu_si256((const __m256i *)(r + 2 * x)), one);
            __m256i v = _mm256_maddubs_epi16(_mm256_loadu_si256((const __m256i *)(t + 2 * x)), one);
            __m256i m = _mm256_srli_epi16(_mm256_add_epi16(_mm256_add_epi16(u, v), two), 2);
            _mm_storeu_si128((__m128i *)(o + x), _mm_packus_epi16(_mm256_castsi256_si128(m), _mm256_extracti128_si256(m, 1)));
        }
    }
}

// ---- motion

static inline uint32_t sad16(const uint8_t *a, ptrdiff_t as, const uint8_t *b, ptrdiff_t bs) {
    __m256i t = _mm256_setzero_si256();
    for (int y = 0; y < 16; y += 2, a += 2 * as, b += 2 * bs) {
        __m256i p = _mm256_inserti128_si256(_mm256_castsi128_si256(_mm_loadu_si128((const __m128i *)a)), _mm_loadu_si128((const __m128i *)(a + as)), 1);
        __m256i q = _mm256_inserti128_si256(_mm256_castsi128_si256(_mm_loadu_si128((const __m128i *)b)), _mm_loadu_si128((const __m128i *)(b + bs)), 1);
        t = _mm256_add_epi64(t, _mm256_sad_epu8(p, q));
    }
    __m128i h = _mm_add_epi64(_mm256_castsi256_si128(t), _mm256_extracti128_si256(t, 1));
    return (uint32_t)(_mm_cvtsi128_si32(h) + _mm_extract_epi16(h, 4));
}

static inline int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

typedef struct {
    const Plane *a, *b;
    int px, py;             // the block's corner
    int limit;              // longest vector at this level
    int between;            // unlike()
    Vec near;               // what its neighbours have
    int tie;                // price of a pixel away from it
    Vec best;
    uint32_t cost, sad;
} Search;

// The block at (px, py) of a against the one v away in b; between: both ends of v, whose middle is the block.
static inline uint32_t unlike(const Plane *a, const Plane *b, int px, int py, Vec v, int between) {
    int ax = between ? v.x >> 1 : 0, ay = between ? v.y >> 1 : 0;   // towards minus infinity: the odd pixel goes to the other end
    const uint8_t *p = a->at + (ptrdiff_t)(py - ay) * a->stride + (px - ax);
    const uint8_t *n = b->at + (ptrdiff_t)(py + v.y - ay) * b->stride + (px + v.x - ax);
    return sad16(p, a->stride, n, b->stride);
}
static inline void try_vec(Search *q, int x, int y) {
    Vec v = {(int16_t)clampi(x, -q->limit, q->limit), (int16_t)clampi(y, -q->limit, q->limit)};
    uint32_t sad = unlike(q->a, q->b, q->px, q->py, v, q->between);
    int away = abs(v.x - q->near.x) + abs(v.y - q->near.y);
    uint32_t cost = sad + (uint32_t)(q->tie * (away > 32 ? 32 : away));
    if (cost < q->cost) q->cost = cost, q->sad = sad, q->best = v;
}
static void around(Search *q, int reach) {
    for (int step = reach; step; step >>= 1)
        for (int again = 0; again < 3; again++) {
            Vec c = q->best;
            try_vec(q, c.x - step, c.y), try_vec(q, c.x + step, c.y), try_vec(q, c.x, c.y - step), try_vec(q, c.x, c.y + step);
            if (c.x == q->best.x && c.y == q->best.y) break;
        }
}
static inline int mid3(int a, int b, int c) { int lo = a < b ? a : b, hi = a < b ? b : a; return c < lo ? lo : c > hi ? hi : c; }

// Rows of blocks [j0, j1) of level l. A part knows no vectors of the parts beside it, so its result does not depend on
// which thread is first.
static void motion_rows(MovieSmooth *s, int l, int j0, int j1) {
    const Picture *a = &s->pic[s->way ? !s->last : s->last], *b = &s->pic[s->way ? s->last : !s->last];
    int nx = s->bx[l], step = l ? STEP / 2 : STEP;
    Vec *v = s->v[s->way][l];
    for (int j = j0; j < j1; j++)
        for (int i = 0; i < nx; i++) {
            Search q = {.a = &a->y[l], .b = &b->y[l], .px = i * step - BLOCK / 2, .py = j * step - BLOCK / 2,
                        .limit = MAX_V >> l, .tie = l ? TIE : TIE_FULL, .cost = UINT32_MAX};
            Vec left = i ? v[j * nx + i - 1] : (Vec){0, 0}, up = j > j0 ? v[(j - 1) * nx + i] : left;
            Vec corner = j > j0 && i + 1 < nx ? v[(j - 1) * nx + i + 1] : up;
            if (l < LEVELS - 1) {
                // Level 1 has a block for every block of the full size, the coarser ones one for four.
                int cx = s->bx[l + 1], cy = s->by[l + 1], ci = l ? i / 2 : i, cj = l ? j / 2 : j;
                if (ci >= cx) ci = cx - 1;
                if (cj >= cy) cj = cy - 1;
                static const int8_t beside[5][2] = {{0, 0}, {-1, 0}, {1, 0}, {0, -1}, {0, 1}};
                for (int k = 0; k < 5; k++) {
                    Vec c = s->v[s->way][l + 1][clampi(cj + beside[k][1], 0, cy - 1) * cx + clampi(ci + beside[k][0], 0, cx - 1)];
                    c.x = (int16_t)(c.x * 2), c.y = (int16_t)(c.y * 2);
                    if (!k) q.near = (Vec){(int16_t)mid3(left.x, up.x, c.x), (int16_t)mid3(left.y, up.y, c.y)};
                    try_vec(&q, c.x, c.y);
                }
            } else {
                q.near = (Vec){(int16_t)mid3(left.x, up.x, corner.x), (int16_t)mid3(left.y, up.y, corner.y)};
                for (int y = -8; y <= 8; y++)
                    for (int x = -12; x <= 12; x++) try_vec(&q, x, y);
            }
            try_vec(&q, 0, 0), try_vec(&q, left.x, left.y), try_vec(&q, up.x, up.y), try_vec(&q, corner.x, corner.y);
            if (s->have_old) {   // the picture before: its vectors go on
                int shift = l ? l - 1 : 0, oi = clampi(i << shift, 0, s->bx[0] - 1), oj = clampi(j << shift, 0, s->by[0] - 1);
                Vec o = s->old[s->way][oj * s->bx[0] + oi];
                try_vec(&q, o.x / (1 << l), o.y / (1 << l));
            }
            around(&q, l == 0 ? 1 : 2);
            v[j * nx + i] = q.best;
            if (!l) s->sad[s->way][j * nx + i] = q.sad;
        }
}
static void part_rows(int part, int parts, int n, int *a, int *b) { *a = n * part / parts, *b = n * (part + 1) / parts; }

enum { PARTS = 12 };
static void job_level(MovieSmooth *s, int part, int l) {
    int a, b;
    part_rows(part, PARTS, s->by[l], &a, &b);
    motion_rows(s, l, a, b);
}
static void job_level3(MovieSmooth *s, int p) { job_level(s, p, 3); }
static void job_level2(MovieSmooth *s, int p) { job_level(s, p, 2); }
static void job_level1(MovieSmooth *s, int p) { job_level(s, p, 1); }
static void job_level0(MovieSmooth *s, int p) { job_level(s, p, 0); }

// The vector among the nine around (i, j) that is nearest to all the others.
static Vec common(const Vec *v, int nx, int ny, int i, int j) {
    Vec n[9];
    int k = 0, best = 0;
    uint32_t least = UINT32_MAX;
    for (int y = -1; y <= 1; y++)
        for (int x = -1; x <= 1; x++) n[k++] = v[clampi(j + y, 0, ny - 1) * nx + clampi(i + x, 0, nx - 1)];
    for (int a = 0; a < 9; a++) {
        uint32_t sum = 0;
        for (int b = 0; b < 9; b++) sum += (uint32_t)(abs(n[a].x - n[b].x) + abs(n[a].y - n[b].y));
        if (sum < least) least = sum, best = a;
    }
    return n[best];
}
// A vector that stands alone among its neighbours gives way to theirs where that matches about as well.
static void job_clean(MovieSmooth *s, int part) {
    int j0, j1, nx = s->bx[0], ny = s->by[0], w = s->way;
    part_rows(part, PARTS, ny, &j0, &j1);
    const Plane *a = &s->pic[w ? !s->last : s->last].y[0], *b = &s->pic[w ? s->last : !s->last].y[0];
    for (int j = j0; j < j1; j++)
        for (int i = 0; i < nx; i++) {
            Vec me = s->v[w][0][j * nx + i], m = common(s->v[w][0], nx, ny, i, j);
            uint32_t was = s->sad[w][j * nx + i];
            if ((m.x != me.x || m.y != me.y) &&
                unlike(a, b, i * STEP - STEP, j * STEP - STEP, m, 0) <= was + was / 4 + 256) me = m;
            s->clean[w][j * nx + i] = me;
        }
}

// Every vector goes to the blocks of the picture in between that it passes through, the nearest four.
static void pass_through(MovieSmooth *s) {
    int nx = s->bx[0], ny = s->by[0];
    memset(s->nthrough, 0, (size_t)nx * ny);
    for (int w = 0; w < 2; w++)
        for (int j = 0; j < ny; j++)
            for (int i = 0; i < nx; i++) {
                Vec v = s->clean[w][j * nx + i];
                int x = i * STEP + v.x / 2, y = j * STEP + v.y / 2;
                if (w) v.x = (int16_t)-v.x, v.y = (int16_t)-v.y;
                int ci = x >> 3, cj = y >> 3;
                for (int k = 0; k < 4; k++) {
                    int mi = ci + (k & 1), mj = cj + (k >> 1);
                    if ((k & 1 && !(x & 7)) || (k >> 1 && !(y & 7)) || mi < 0 || mi >= nx || mj < 0 || mj >= ny) continue;
                    Vec *t = s->through[mj * nx + mi];
                    int n = s->nthrough[mj * nx + mi], e = 0;
                    while (e < n && (t[e].x != v.x || t[e].y != v.y)) e++;
                    if (e == n && n < THROUGH) t[n] = v, s->nthrough[mj * nx + mi]++;
                }
            }
}
static void job_choose(MovieSmooth *s, int part) {
    int j0, j1, nx = s->bx[0], ny = s->by[0];
    part_rows(part, PARTS, ny, &j0, &j1);
    for (int j = j0; j < j1; j++)
        for (int i = 0; i < nx; i++) {
            Vec left = i ? s->mid[j * nx + i - 1] : (Vec){0, 0}, up = j > j0 ? s->mid[(j - 1) * nx + i] : left;
            Vec f = s->clean[0][j * nx + i];
            Search q = {.a = &s->pic[s->last].y[0], .b = &s->pic[!s->last].y[0], .px = i * STEP - STEP, .py = j * STEP - STEP,
                        .limit = MAX_V, .between = 1, .tie = TIE_BETWEEN, .cost = UINT32_MAX,
                        .near = {(int16_t)mid3(left.x, up.x, f.x), (int16_t)mid3(left.y, up.y, f.y)}};
            const Vec *t = s->through[j * nx + i];
            for (int k = 0; k < s->nthrough[j * nx + i]; k++) try_vec(&q, t[k].x, t[k].y);
            if (!s->nthrough[j * nx + i]) try_vec(&q, left.x, left.y), try_vec(&q, up.x, up.y);
            try_vec(&q, 0, 0);
            s->mid[j * nx + i] = q.best, s->midsad[j * nx + i] = q.sad;
        }
}

// ---- the picture

static void window_init(MovieSmooth *s) {
    for (int y = 0; y < BLOCK; y++)
        for (int x = 0; x < BLOCK; x++) {
            int a = y < STEP ? 2 * y + 1 : 2 * (BLOCK - 1 - y) + 1, b = x < STEP ? 2 * x + 1 : 2 * (BLOCK - 1 - x) + 1;   // 1..15
            s->window[y / STEP][y % STEP][x] = (uint8_t)(1 + a * b / 16);   // 1..15
        }
}

// Adds rows lines of 16 bytes of the block whose ends are p and n to the sums (their start at column 0 of the block).
static inline void lay(uint16_t *sum, uint16_t *weight, ptrdiff_t width, const uint8_t *p, ptrdiff_t ps, const uint8_t *n, ptrdiff_t ns,
                       const uint8_t (*win)[BLOCK], int rows, int trust) {
    const __m256i full = _mm256_set1_epi16(16), low = _mm256_set1_epi16(1);
    for (int y = 0; y < rows; y++) {
        __m256i a = _mm256_cvtepu8_epi16(_mm_loadu_si128((const __m128i *)(p + y * ps)));
        __m256i b = _mm256_cvtepu8_epi16(_mm_loadu_si128((const __m128i *)(n + y * ns)));
        __m256i off = _mm256_srli_epi16(_mm256_abs_epi16(_mm256_sub_epi16(a, b)), 1);
        __m256i like = _mm256_max_epi16(_mm256_sub_epi16(full, off), low);   // 16 where the ends agree, 1 from 30 apart
        __m256i w = _mm256_mullo_epi16(like, _mm256_cvtepu8_epi16(_mm_loadu_si128((const __m128i *)win[y])));   // 1..240
        w = _mm256_srli_epi16(_mm256_add_epi16(_mm256_mullo_epi16(w, _mm256_set1_epi16((short)trust)), _mm256_set1_epi16(31)), 5);   // 1..60, 80 at most in all, so sums of 510 fit
        __m256i *so = (__m256i *)(sum + y * width), *wo = (__m256i *)(weight + y * width);
        _mm256_storeu_si256(so, _mm256_add_epi16(_mm256_loadu_si256(so), _mm256_mullo_epi16(w, _mm256_add_epi16(a, b))));
        _mm256_storeu_si256(wo, _mm256_add_epi16(_mm256_loadu_si256(wo), w));
    }
}
static void divide(uint8_t *o, const uint16_t *sum, const uint16_t *weight, int w) {
    const __m256 half = _mm256_set1_ps(0.5f);
    for (int x = 0; x < w; x += 16) {
        __m256i r[2];
        for (int k = 0; k < 2; k++) {
            __m256 n = _mm256_cvtepi32_ps(_mm256_cvtepu16_epi32(_mm_loadu_si128((const __m128i *)(sum + x + 8 * k))));
            __m256 d = _mm256_cvtepi32_ps(_mm256_cvtepu16_epi32(_mm_loadu_si128((const __m128i *)(weight + x + 8 * k))));
            r[k] = _mm256_cvttps_epi32(_mm256_add_ps(_mm256_mul_ps(_mm256_div_ps(n, d), half), half));   // n holds both ends
        }
        __m256i t = _mm256_permute4x64_epi64(_mm256_packus_epi32(r[0], r[1]), 0xd8);
        _mm_storeu_si128((__m128i *)(o + x), _mm_packus_epi16(_mm256_castsi256_si128(t), _mm256_extracti128_si256(t, 1)));
    }
}

// The strip of 8 lines (4 of colour) at 8 * k: the lower halves of the blocks of row k, the upper ones of row k + 1.
static void strip(MovieSmooth *s, int k) {
    const Picture *a = &s->pic[s->last], *b = &s->pic[!s->last];
    enum { EDGE = 16 };
    int w = s->w, nx = s->bx[0], width = w + 2 * EDGE;
    uint16_t buf[2][STEP * (4096 + 2 * EDGE)];
    for (int colour = 0; colour < 2; colour++) {
        const Plane *pa = colour ? &a->uv : &a->y[0], *pb = colour ? &b->uv : &b->y[0];
        int tall = colour ? STEP / 2 : STEP, top = k * tall, rows = (colour ? s->h / 2 : s->h) - top;
        if (rows > tall) rows = tall;
        if (rows <= 0) continue;
        memset(buf[0], 0, (size_t)rows * width * 2), memset(buf[1], 0, (size_t)rows * width * 2);
        uint8_t win[STEP][BLOCK];
        for (int half = 0; half < 2; half++) {
            const uint8_t (*use)[BLOCK] = (const uint8_t (*)[BLOCK])s->window[!half];
            if (colour) {   // every second line, and a U and its V alike
                for (int y = 0; y < tall; y++)
                    for (int x = 0; x < BLOCK; x++) win[y][x] = s->window[!half][2 * y][(x / 2) * 2];
                use = (const uint8_t (*)[BLOCK])win;
            }
            const Vec *row = s->mid + (size_t)(k + half) * nx;
            for (int i = 0; i < nx; i++) {
                int x = i * STEP - STEP, ax = row[i].x >> 1, ay = row[i].y >> 1, bx = row[i].x - ax, by = row[i].y - ay;
                const uint8_t *p, *n;
                uint32_t sad = s->midsad[(size_t)(k + half) * nx + i] >> 8;   // in quarters of a step a pixel
                int trust = sad >= 7 ? 1 : 8 - (int)sad;
                if (colour) {
                    p = pa->at + (ptrdiff_t)(top - (ay >> 1)) * pa->stride + x - 2 * (ax >> 1);
                    n = pb->at + (ptrdiff_t)(top + ((by + 1) >> 1)) * pb->stride + x + 2 * ((bx + 1) >> 1);
                } else {
                    p = pa->at + (ptrdiff_t)(top - ay) * pa->stride + x - ax;
                    n = pb->at + (ptrdiff_t)(top + by) * pb->stride + x + bx;
                }
                lay(buf[0] + EDGE + x, buf[1] + EDGE + x, width, p, pa->stride, n, pb->stride, use, rows, trust);
            }
        }
        uint8_t *o = s->out + (colour ? (size_t)w * s->h : 0) + (size_t)top * w;
        for (int y = 0; y < rows; y++) divide(o + (size_t)y * w, buf[0] + EDGE + y * width, buf[1] + EDGE + y * width, w);
    }
}
static void job_strips(MovieSmooth *s, int part) {
    int a, b;
    part_rows(part, PARTS, (s->h + STEP - 1) / STEP, &a, &b);
    for (int k = a; k < b; k++) strip(s, k);
}

// ---- taking a picture in

static void job_copy(MovieSmooth *s, int part) {
    Picture *p = &s->pic[!s->last];
    int a, b;
    part_rows(part, PARTS, s->h, &a, &b);
    for (int y = a; y < b; y++) memcpy(p->y[0].at + (ptrdiff_t)y * p->y[0].stride, s->in + (size_t)y * s->w, (size_t)s->w);
    plane_pad_rows(&p->y[0], a, b, 1);
    part_rows(part, PARTS, s->h / 2, &a, &b);
    const uint8_t *uv = s->in + (size_t)s->w * s->h;
    for (int y = a; y < b; y++) memcpy(p->uv.at + (ptrdiff_t)y * p->uv.stride, uv + (size_t)y * s->w, (size_t)s->w);
    plane_pad_rows(&p->uv, a, b, 2);
}
static void job_halve(MovieSmooth *s, int part) {
    Picture *p = &s->pic[!s->last];
    int a, b;
    part_rows(part, PARTS, p->y[1].h, &a, &b);
    halve_rows(&p->y[0], &p->y[1], a, b);
    plane_pad_rows(&p->y[1], a, b, 1);
}

MovieSmooth *movie_smooth_new(int w, int h, int threads) {
    if (w < 128 || w > 4096 || h < 128 || h > 4096 || w % 16 || h % 2) return NULL;
    MovieSmooth *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    s->w = w, s->h = h;
    window_init(s);
    plat_mutex_init(&s->mu), plat_cond_init(&s->go), plat_cond_init(&s->done);
    int ok = 1;
    for (int k = 0; k < 2; k++) {
        for (int l = 0; l < LEVELS; l++) ok &= plane_new(&s->pic[k].y[l], w >> l, h >> l);
        ok &= plane_new(&s->pic[k].uv, w, h / 2);
    }
    for (int l = 0; l < LEVELS; l++) {
        int step = l ? 4 : STEP;
        s->bx[l] = ((w >> l) + step - 1) / step + 1, s->by[l] = ((h >> l) + step - 1) / step + 1;
        for (int w = 0; w < 2; w++) ok &= (s->v[w][l] = calloc((size_t)s->bx[l] * s->by[l], sizeof(Vec))) != NULL;
    }
    size_t n = (size_t)s->bx[0] * s->by[0];
    for (int w = 0; w < 2; w++) {
        ok &= (s->old[w] = calloc(n, sizeof(Vec))) != NULL;
        ok &= (s->clean[w] = calloc(n, sizeof(Vec))) != NULL;
        ok &= (s->sad[w] = calloc(n, sizeof(uint32_t))) != NULL;
    }
    ok &= (s->through = calloc(n, sizeof *s->through)) != NULL;
    ok &= (s->nthrough = calloc(n, 1)) != NULL;
    ok &= (s->mid = calloc(n, sizeof(Vec))) != NULL;
    ok &= (s->midsad = calloc(n, sizeof(uint32_t))) != NULL;
    if (!ok) { movie_smooth_free(s); return NULL; }
    for (int k = 1; k < threads && k < MAX_THREADS; k++) {
        PlatThread *t = plat_thread_new(helper, s, "movie smooth");
        if (!t) break;
        s->help[s->nhelp++] = t;
    }
    return s;
}

void movie_smooth_free(MovieSmooth *s) {
    if (!s) return;
    plat_mutex_lock(&s->mu);
    s->quit = 1;
    plat_cond_broadcast(&s->go);
    plat_mutex_unlock(&s->mu);
    for (int k = 0; k < s->nhelp; k++) plat_thread_join(s->help[k]);
    for (int k = 0; k < 2; k++) {
        for (int l = 0; l < LEVELS; l++) free(s->pic[k].y[l].mem);
        free(s->pic[k].uv.mem);
    }
    for (int w = 0; w < 2; w++) {
        for (int l = 0; l < LEVELS; l++) free(s->v[w][l]);
        free(s->old[w]), free(s->clean[w]), free(s->sad[w]);
    }
    free(s->through), free(s->nthrough), free(s->mid), free(s->midsad);
    free(s);
}

void movie_smooth_reset(MovieSmooth *s) {
    s->pic[0].have = s->pic[1].have = s->have_old = s->measured = 0;
}

int movie_smooth_next(MovieSmooth *s, const uint8_t *nv12, uint8_t *mid) {
    Picture *now = &s->pic[!s->last];
    s->in = nv12, s->out = mid;
    run(s, job_copy, PARTS);
    plane_pad_ends(&now->y[0]), plane_pad_ends(&now->uv);
    run(s, job_halve, PARTS);
    plane_pad_ends(&now->y[1]);
    for (int l = 2; l < LEVELS; l++) {
        halve_rows(&now->y[l - 1], &now->y[l], 0, now->y[l].h);
        plane_pad_rows(&now->y[l], 0, now->y[l].h, 1), plane_pad_ends(&now->y[l]);
    }
    now->have = 1;
    int good = 0;
    if (s->pic[s->last].have) {
        size_t n = (size_t)s->bx[0] * s->by[0], moved = 0;
        for (s->way = 0; s->way < 2; s->way++) {
            run(s, job_level3, PARTS), run(s, job_level2, PARTS), run(s, job_level1, PARTS);
            run(s, job_level0, PARTS);
            run(s, job_clean, PARTS);
        }
        uint64_t sum = 0;
        for (size_t k = 0; k < n; k++) {
            sum += s->sad[0][k];
            moved += s->v[0][0][k].x || s->v[0][0][k].y || s->sad[0][k] > BLOCK * BLOCK;
        }
        // How far a pixel is from the one it was matched with, on average, in 1/256. In 4 minutes of seven movies every cut
        // is 4.4 times the picture before it or more, and 10 to 48 times in most; inside a scene it grows 1.5 times at
        // most, to 8.8, and to 13.6 in three pictures of an explosion, which show better as they are.
        uint32_t off = (uint32_t)(sum / n);
        good = off <= 9 * 256 && !(s->measured && off > 2 * 256 && off > 3 * s->off) && moved;
        s->measured = 1;
        s->off = off;
        if (good) {
            pass_through(s);
            run(s, job_choose, PARTS);
            run(s, job_strips, PARTS);
            for (int w = 0; w < 2; w++) memcpy(s->old[w], s->clean[w], n * sizeof(Vec));
        }
        s->have_old = good;
    }
    s->last = !s->last;
    return good;
}
