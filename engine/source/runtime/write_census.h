// What the write-backs of staged mirrors carry, per writer: a test switch, TOTK_WRITE_CENSUS=1 (vk_memory.c "staged
// mirror" includes this). A storage binding counts as written over its whole range when its shader may store anywhere in
// it, and the range goes back to guest memory at the end of the submission. At that moment guest memory still has the
// bytes from before: the ones that differ are what the GPU changed. Every 600 frames with TOTK_TRACE=perf one
// `write-census:` line for all of them and one per writer, the largest first. Ranges that overlap count for each of their
// writers, and once in the line for all.
#ifndef WRITE_CENSUS_H
#define WRITE_CENSUS_H
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint64_t origin;        // the NVN 2 name of the shader; a copy, fill or update: the caller's address in the program
    int32_t cbuf, handle;   // where the binding's address comes from (GfxShaderRes.cbuf_slot, .handle); -1: no binding
} WriteTag;
typedef struct { uint64_t addr, size; WriteTag tag; } WriteMark;
typedef struct { WriteMark *m; int n, cap; } WriteMarks;

typedef struct {
    WriteTag tag;
    uint64_t marks, bytes, words, pages, page_hits, largest, idle;   // idle: marks in which nothing differed
} WriteRow;
enum { WRITE_ROWS = 512 };
typedef struct { WriteRow all, row[WRITE_ROWS]; int n; } WriteCensus;

static void write_mark(WriteMarks *w, uint64_t addr, uint64_t size, WriteTag tag) {
    for (int i = w->n - 1; i >= 0 && i >= w->n - 64; i--)   // a dispatch repeated with the same buffers is one mark
        if (w->m[i].addr == addr && w->m[i].size == size && !memcmp(&w->m[i].tag, &tag, sizeof tag)) return;
    if (w->n == w->cap) {
        int cap = w->cap ? 2 * w->cap : 256;
        WriteMark *m = realloc(w->m, (size_t)cap * sizeof *m);
        if (!m) return;
        w->m = m, w->cap = cap;
    }
    w->m[w->n++] = (WriteMark){addr, size, tag};
}

// The words of [a, b) that differ between guest memory and src (the bytes for guest address base), the pages [a, b)
// touches and the ones of them with a difference.
static void write_diff(uint64_t a, uint64_t b, uint64_t base, const uint8_t *src, uint64_t *words, uint64_t *pages,
                       uint64_t *hits) {
    for (uint64_t p = a & ~4095ull; p < b; p += 4096) {
        uint64_t lo = p < a ? a : p, hi = p + 4096 > b ? b : p + 4096, n = 0;
        const uint8_t *g = (const uint8_t *)(uintptr_t)lo, *s = src + (lo - base);
        if (memcmp(g, s, hi - lo))
            for (uint64_t i = 0; i < hi - lo; i += 4) n += memcmp(g + i, s + i, hi - lo - i < 4 ? hi - lo - i : 4) != 0;
        *words += n, *pages += 1, *hits += n != 0;
    }
}

static WriteRow *write_row(WriteCensus *c, WriteTag tag) {
    for (int i = 0; i < c->n; i++)
        if (!memcmp(&c->row[i].tag, &tag, sizeof tag)) return &c->row[i];
    if (c->n == WRITE_ROWS) return &c->row[WRITE_ROWS - 1];
    c->row[c->n] = (WriteRow){.tag = tag};
    return &c->row[c->n++];
}

static void write_row_add(WriteRow *r, uint64_t bytes, uint64_t words, uint64_t pages, uint64_t hits) {
    r->marks++, r->bytes += bytes, r->words += words, r->pages += pages, r->page_hits += hits;
    r->idle += !words;
    if (bytes > r->largest) r->largest = bytes;
}

static int write_row_cmp(const void *x, const void *y) {
    const WriteRow *a = x, *b = y;
    return (a->bytes < b->bytes) - (a->bytes > b->bytes);
}

static void write_row_log(const char *name, const WriteRow *r, double frames) {
    rt_log("write-census: %s: %.4f MiB a frame marked in %.2f ranges (largest %llu), %.4f MiB differ; %.2f pages, %.2f "
           "of them with a difference; ranges without one %.1f %%", name, r->bytes / frames / 1048576.0, r->marks / frames,
           (unsigned long long)r->largest, r->words * 4 / frames / 1048576.0, r->pages / frames, r->page_hits / frames,
           r->marks ? 100.0 * (double)r->idle / (double)r->marks : 0.0);
}

static void write_census_log(WriteCensus *c, uint64_t frame, double frames, uint64_t exe_base) {
    if (!c->all.marks) return;
    char name[96];
    snprintf(name, sizeof name, "frame %llu, all", (unsigned long long)frame);
    write_row_log(name, &c->all, frames);
    qsort(c->row, (size_t)c->n, sizeof *c->row, write_row_cmp);
    for (int i = 0; i < c->n; i++) {
        const WriteTag *t = &c->row[i].tag;
        if (t->cbuf >= 0)
            snprintf(name, sizeof name, "frame %llu, %016llx c%d+%#x", (unsigned long long)frame,
                     (unsigned long long)t->origin, t->cbuf, (unsigned)t->handle * 4);
        else
            snprintf(name, sizeof name, "frame %llu, transfer at exe+%#llx", (unsigned long long)frame,
                     (unsigned long long)(t->origin - exe_base));
        write_row_log(name, &c->row[i], frames);
    }
    memset(c, 0, sizeof *c);
}
#endif
