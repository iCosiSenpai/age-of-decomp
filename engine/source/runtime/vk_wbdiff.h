// Age of Decomp: the write-back of a VRAM mirror's large written ranges by changed pages (GitHub #167). Original code.
// vk_memory.c decides which ranges go this way and keeps a pool's tracks; this file has the GPU side and the planning.
#pragma once
#include <stdint.h>
#include "vk.h"

#define WBD_PAGE_SHIFT 12
#define WBD_PAGE (1ull << WBD_PAGE_SHIFT)
#define WBD_RANGES 4   // byte ranges one pass copies (the shader's push constants)

typedef struct { uint64_t lo, hi; } WbdRange;   // bytes [lo, hi) from the mirror's start
typedef struct { uint64_t p0, p1; int n; WbdRange r[WBD_RANGES]; } WbdSpan;   // pages [p0, p1) and the ranges in them

// The sums of a run of a mirror's pages, [p0, p1), as the last pass over each page left them, and which are valid.
typedef struct WbdTrack {
    uint64_t p0, p1;
    VkBuffer buf;              // sums (16 bytes a page), then valid words (4 bytes a page) from valid_off
    VmaAllocation alloc;
    uint64_t valid_off;
    int fresh;                 // no valid word written yet: the next pass zeroes them first (vk_wbd_prepare)
} WbdTrack;

// Planning, no GPU: sorts r (n ranges, clipped to lim), merges those that overlap or touch, and puts the ones that share
// a page into one span. A span holds up to WBD_RANGES ranges; one more that shares its page goes to rest, to be copied
// whole. out and rest need room for n each. Returns the spans.
int vk_wbd_spans(WbdRange *r, int n, uint64_t lim, WbdSpan *out, WbdRange *rest, int *nrest);
// Splits s into windows that one dispatch covers: at most maxw pages, none across a multiple of part pages (0: no parts).
int vk_wbd_windows(const WbdSpan *s, uint64_t maxw, uint64_t part, WbdSpan *out, int cap);

// GPU side, replay thread.
int vk_wbd_ready(void);                     // makes the pipeline the first time; 0: there is none (copy whole ranges)
uint64_t vk_wbd_max_pages(void);            // the most pages one window may have (the device's storage buffer range)
WbdTrack *vk_wbd_track_new(uint64_t p0, uint64_t p1);   // NULL when there is no memory for it
void vk_wbd_track_free(WbdTrack *t);        // once the GPU work recorded so far is done
void vk_wbd_track_destroy(WbdTrack *t);     // now: the GPU is done with it (a pool's destroy_rec)
// Records into cb, before the write-back's first barrier: a fresh track's valid words zeroed.
int vk_wbd_prepare(VkCommandBuffer cb, WbdTrack *t);
// Records into cb: the pages of t that lie in [lo, hi) (mirror offsets) are no longer valid (the CPU's bytes went into the
// mirror over them). Before a barrier that makes transfer writes visible.
int vk_wbd_invalidate(VkCommandBuffer cb, WbdTrack *t, uint64_t lo, uint64_t hi);
// Records into cb, before the write-back's first barrier: this submission's slot of the copied-page counters, zeroed, and
// its count taken at the fence (vk_wbd_copied).
int vk_wbd_begin(VkCommandBuffer cb, uint64_t fence);
// Records one pass: window w of track t (w->p0..p1 inside t), mirror -> dst, where dst_off is the offset in dst of the
// window's first byte. vk_wbd_begin first; the caller binds nothing else in between. sums_only: the pass writes the sums
// and nothing into dst (a fresh track, whose ranges the caller copies whole: a buffer copy is far faster than a shader's
// writes over PCIe for all of them). Returns the commands recorded.
int vk_wbd_record(VkCommandBuffer cb, WbdTrack *t, const WbdSpan *w, VkBuffer mirror, VkBuffer dst, uint64_t dst_off,
                  int first, int sums_only);
uint64_t vk_wbd_copied(void);               // pages copied by the passes whose fence was reached since the last call
void vk_wbd_shutdown(void);                 // after submission completion callbacks have drained
