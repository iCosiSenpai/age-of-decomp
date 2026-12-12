// The game's live NVNbuffer objects by GPU address (nvn_api_core.c nvn_buffer_reach), for the accesses that name no
// length: the index buffer of an indirect draw, whose count is the GPU's, and a storage or vertex buffer bound with
// size 0. The game places every vertex, index, uniform and storage buffer as an NVNbuffer of its exact size inside one
// 4.6 GiB pool (about 8,000 of them at the title), so the buffer an address lies in says how far an access that starts
// there can reach. The end of the pool says nothing.
// Not thread-safe: the caller holds its own lock for every call.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "nvn_hmap.h"

typedef struct { uint64_t lo, hi; } nvn_buf_range;
typedef struct {
    nvn_buf_range *r;     // by slot, apart from the objects: a search reads every range
    const void **obj;     // the NVNbuffer of each slot
    int n, cap;
    uint64_t gen;         // changes with the table: an answer the caller keeps holds while it stays the same
    nvn_hmap slot;        // object -> slot + 1
} nvn_live_bufs;

static inline int nvn_bufs_del(nvn_live_bufs *x, const void *obj) {
    if (!x->slot.klen) return 0;
    int i = (int)(intptr_t)nvn_hm_del(&x->slot, &obj) - 1;
    if (i < 0) return 0;
    x->gen++;
    int last = --x->n;
    if (i != last) {   // the last one takes the slot
        x->r[i] = x->r[last], x->obj[i] = x->obj[last];
        nvn_hm_put(&x->slot, &x->obj[i], (void *)(intptr_t)(i + 1));
    }
    return 1;
}

// obj now names [lo, lo + size); what it named before is gone (an object initialized again without Finalize). Returns 0
// when memory runs out: the buffer is then unknown.
static inline int nvn_bufs_put(nvn_live_bufs *x, const void *obj, uint64_t lo, uint64_t size) {
    if (!x->slot.klen) nvn_hm_init(&x->slot, sizeof obj);
    nvn_bufs_del(x, obj);
    if (!size || lo > UINT64_MAX - size) return 1;
    if (x->n == x->cap) {
        int cap = x->cap ? x->cap * 2 : 1024;
        nvn_buf_range *r = realloc(x->r, (size_t)cap * sizeof *r);
        if (!r) return 0;
        x->r = r;
        const void **o = realloc(x->obj, (size_t)cap * sizeof *o);
        if (!o) return 0;
        x->obj = o, x->cap = cap;
    }
    x->r[x->n] = (nvn_buf_range){lo, lo + size}, x->obj[x->n] = obj;
    nvn_hm_put(&x->slot, &obj, (void *)(intptr_t)++x->n);
    x->gen++;
    return 1;
}

// The bytes from addr to the end of the buffer that holds it, 0 when none does. Where several do (a buffer made inside
// a larger one, or one left behind without Finalize) the end furthest away counts: too far only costs, too near would
// cut an access short.
static inline uint64_t nvn_bufs_reach(const nvn_live_bufs *x, uint64_t addr) {
    uint64_t hi = addr;
    for (int i = 0; i < x->n; i++)
        if (x->r[i].lo <= addr && x->r[i].hi > hi) hi = x->r[i].hi;
    return hi - addr;
}
