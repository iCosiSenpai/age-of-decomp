// Uniform blocks as of the submit call. NVN starts the GPU when nvnQueueSubmitCommands returns and the GPU reads the
// constants soon after; here the replay records for several milliseconds, and the GPU reads a pool's bytes when it
// runs the part that uses them (the VRAM mirror's sync copies run then, vk_memory.c "VRAM mirror"). Meanwhile the game,
// having handed the frame over, rewrites per-object uniform blocks on other threads with no fence: late draws read
// another object's matrix (phantom rocks, a flat far field; TotK 1.2.1's producer f_70008c6460, 14-24 ms after the
// submit). So at the start of a submission's recording every uniform range it binds is copied into an arena of its own,
// and the uniform bindings of the replay use the copy.
// - Only ranges of imported pools (memory the CPU writes) are copied, aligned out to 256 bytes (the largest
//   minUniformBufferOffsetAlignment) and at most 64 KiB from the bound address, overlapping ones merged.
// - A range the GPU wrote in a submission that has not completed is left out: its bytes reach guest memory only with
//   that submission's write-back, the mirror holds them until then.
// - A GPU write within the submission (UpdateUniformBuffer, a storage buffer a shader writes, a buffer copy or fill,
//   an image-to-buffer copy: vk_usnap_drop) drops the copies it touches from then on, so later draws read the result.
// - The arena goes back to a free list once the submission's fence is done (completion thread).
// The design follows MacNativeGames' TOTK_UBO_SNAPSHOT (games/totk/third_party/d2r_gfx/gfx/nvn/nvn_mtl.m usnap_take,
// usnap_drop; MIT, Copyright (c) 2026 jhaizhou); the code is ours.
// The copy is taken at the submit call: where vk_exec_record starts when the replay runs on the submitting thread, which
// comes back to the game only after it; by vk_usnap_take before the submission is queued with TOTK_REPLAY_ASYNC, where the
// game goes on at once and the replay starts up to a frame later. HWAoI rewrites about 62 KiB of uniform blocks in every
// frame before the GPU is done with them (Ambush in the Depths, 2026-12-31: from 1 ms after the submit), so a copy taken
// at the replay's start had the next frame's bytes in it. TOTK_UBO_SNAPSHOT=0 binds live memory as before; =ab alternates
// (TOTK_AB).
#include <stdlib.h>
#include <string.h>

#include "host.h"
#include "nvn_api.h"
#include "vk.h"
#include "platform/platform.h"

#define ALIGN 256u
#define MAX_RANGE (64u << 10)
#define ARENA_MIN (4u << 20)
#define CALL_DEPTH 16

typedef struct Arena {
    struct Arena *next;
    VkBuffer buf;
    VmaAllocation alloc;
    uint8_t *map;
    uint64_t size;
    int coherent;
    uint8_t *cpu;               // the copy taken at the submit call, in ordinary memory: the replay reads some blocks
    uint64_t cpu_size;          // itself (the camera), and the map may be video memory
    int from_cpu;
} Arena;

typedef struct { uint64_t lo, hi; } Rng;
typedef struct { uint64_t lo, hi, off; int dropped; } Reg;
typedef struct { uint64_t lo, hi, fence; } Wrote;

// What a submission binds, as the ranges are collected: the replay's own, and the submitting thread's with the asynchronous
// replay, where both run at once.
typedef struct {
    Rng *col, *tmp;
    int ncol, ccol, ctmp;
} Gather;
struct VkUsnap {                // a copy taken at the submit call, on its way to the replay (vk_usnap_take)
    struct VkUsnap *next;
    Arena *arena;
    Reg *reg;
    int nreg, creg;
    uint64_t done, bytes, ns, refused;   // done: the submissions whose GPU writes were in guest memory then
};

static struct {
    int mode;                   // rt_knob: 0 off, 1 on, 2 ab
    int on;                     // this submission has a snapshot
    uint64_t fence, gen;
    Arena *arena;
    Gather g;
    Reg *reg;                   // merged, sorted by lo, disjoint
    int nreg, creg;
    int given;                  // the next submission's copy was taken at the submit call: gave (NULL: it has none)
    VkUsnap *gave;
    Wrote *wr;                  // GPU writes of submissions not known to be complete
    int nwr, cwr;
    // since the last summary
    uint64_t subs, regions, bytes, copy_ns, hits, drops, inflight, refused, off_subs;
} U;

static Arena *free_arenas;
static VkUsnap *free_snaps;
static PlatMutex free_lock = PLAT_MUTEX_INIT;   // both lists

static void *grow(void *p, int *cap, size_t elem) {
    int n = *cap ? *cap * 2 : 1024;
    void *q = realloc(p, (size_t)n * elem);
    if (!q) rt_fatal("vk_usnap: out of memory");
    *cap = n;
    return q;
}

static Arena *arena_get(uint64_t need) {
    plat_mutex_lock(&free_lock);
    Arena **pp = &free_arenas, *a = NULL;
    for (; *pp; pp = &(*pp)->next)
        if ((*pp)->size >= need) {
            a = *pp, *pp = a->next;
            break;
        }
    plat_mutex_unlock(&free_lock);
    if (a) return a->from_cpu = 0, a;
    a = calloc(1, sizeof *a);
    if (!a) rt_fatal("vk_usnap: out of memory");
    a->size = need < ARENA_MIN ? ARENA_MIN : (need + (1u << 20) - 1) & ~(uint64_t)((1u << 20) - 1);
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = a->size,
                             // A verified scene-quality override clones the resolved
                             // uniform on the GPU without reading/changing this snapshot.
                             .usage = VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT};
    // Device-local through the BAR when the device has it (the GPU reads constants on every draw), else host memory.
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE,
                                  .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_SEQUENTIAL_WRITE_BIT |
                                           VMA_ALLOCATION_CREATE_MAPPED_BIT};
    VmaAllocationInfo info;
    VkResult res = vk_mem_refused(vmaCreateBuffer(vk_ctx()->vma, &bi, &ai, &a->buf, &a->alloc, &info));
    if (res != VK_SUCCESS) {
        rt_log("vk_usnap: arena of %llu bytes failed (%d): this submission binds live memory",
               (unsigned long long)a->size, (int)res);
        free(a);
        return NULL;
    }
    a->map = info.pMappedData;
    VkMemoryPropertyFlags mp;
    vmaGetAllocationMemoryProperties(vk_ctx()->vma, a->alloc, &mp);
    a->coherent = (mp & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) != 0;
    rt_log("vk_usnap: new arena of %.1f MiB", a->size / 1048576.0);
    return a;
}

static void arena_done(void *arg) {   // completion thread: the GPU has read it
    Arena *a = arg;
    plat_mutex_lock(&free_lock);
    a->next = free_arenas, free_arenas = a;
    plat_mutex_unlock(&free_lock);
}

static void collect(Gather *g, const op_hdr *h, int depth) {
    for (;;) {
        if (h->size < sizeof *h || (h->size & 7) || h->op >= OP_COUNT_)
            rt_fatal("vk_usnap: corrupt command record at %p: op %u size %u", (const void *)h, h->op, h->size);
        const void *a = nvn_op_payload(h);
        if (h->op == OP_END) return;
        if (h->op == OP_JUMP) {
            h = (const op_hdr *)(uintptr_t)((const p_jump *)a)->target;
            continue;
        }
        if (h->op == OP_CALL && depth < CALL_DEPTH) collect(g, nvn_op_first(((const p_jump *)a)->target), depth + 1);
        if (h->op == OP_BIND_UBO) {
            const p_bind_buf *b = a;
            if (b->addr && b->size) {
                if (g->ncol == g->ccol) g->col = grow(g->col, &g->ccol, sizeof *g->col);
                uint64_t n = b->size < MAX_RANGE ? b->size : MAX_RANGE;
                g->col[g->ncol++] = (Rng){b->addr & ~(uint64_t)(ALIGN - 1), b->addr + n};
            }
        }
        h = nvn_op_next(h);
    }
}

static int by_lo(const void *a, const void *b) {
    uint64_t x = ((const Rng *)a)->lo, y = ((const Rng *)b)->lo;
    return x < y ? -1 : x > y;
}
static int wr_by_lo(const void *a, const void *b) {
    uint64_t x = ((const Wrote *)a)->lo, y = ((const Wrote *)b)->lo;
    return x < y ? -1 : x > y;
}

// Sorts the collected ranges by lo. A town frame binds about 10,000 uniform ranges and qsort took half a millisecond
// of the copy's 0.96 ms on the game thread, so they go through an LSD radix sort on (lo - lowest) / ALIGN, three
// passes of 11 bits; qsort is left for a span that does not fit in 33 bits (2 TiB).
#define RADIX_BITS 11
static void sort_col(Gather *g) {
    int n = g->ncol;
    if (n < 2) return;
    uint64_t lo = UINT64_MAX, hi = 0;
    for (int i = 0; i < n; i++) {
        if (g->col[i].lo < lo) lo = g->col[i].lo;
        if (g->col[i].lo > hi) hi = g->col[i].lo;
    }
    if ((hi - lo) / ALIGN >> (3 * RADIX_BITS)) {
        qsort(g->col, (size_t)n, sizeof *g->col, by_lo);
        return;
    }
    if (g->ctmp < n) {
        free(g->tmp);
        g->ctmp = g->ccol;
        if (!(g->tmp = malloc((size_t)g->ctmp * sizeof *g->tmp))) rt_fatal("vk_usnap: out of memory");
    }
    Rng *src = g->col, *dst = g->tmp;
    for (int pass = 0; pass < 3; pass++) {
        int shift = pass * RADIX_BITS, count[1 << RADIX_BITS] = {0};
        for (int i = 0; i < n; i++) count[(src[i].lo - lo) / ALIGN >> shift & ((1 << RADIX_BITS) - 1)]++;
        for (int k = 0, sum = 0; k < 1 << RADIX_BITS; k++) {
            int c = count[k];
            count[k] = sum, sum += c;
        }
        for (int i = 0; i < n; i++) dst[count[(src[i].lo - lo) / ALIGN >> shift & ((1 << RADIX_BITS) - 1)]++] = src[i];
        Rng *t = src;
        src = dst, dst = t;
    }
    if (src != g->col) memcpy(g->col, src, (size_t)n * sizeof *src);   // three passes end in tmp
}

// Keeps the GPU writes of submissions that are not done, merged into disjoint ranges sorted by lo (the terrain rewrites
// one block before every draw: hundreds of equal entries), each with the newest fence among its parts.
static void wr_prune(uint64_t done) {
    int n = 0;
    for (int i = 0; i < U.nwr; i++)
        if (U.wr[i].fence > done) U.wr[n++] = U.wr[i];
    qsort(U.wr, (size_t)n, sizeof *U.wr, wr_by_lo);
    int m = 0;
    for (int i = 0; i < n; i++) {
        if (m && U.wr[i].lo <= U.wr[m - 1].hi) {
            if (U.wr[i].hi > U.wr[m - 1].hi) U.wr[m - 1].hi = U.wr[i].hi;
            if (U.wr[i].fence > U.wr[m - 1].fence) U.wr[m - 1].fence = U.wr[i].fence;
        } else {
            U.wr[m++] = U.wr[i];
        }
    }
    U.nwr = m;
}
static int wr_hits(uint64_t lo, uint64_t hi) {   // wr_prune ran: disjoint, sorted
    int a = 0, b = U.nwr;
    while (a < b) {
        int k = (a + b) / 2;
        if (U.wr[k].hi <= lo) a = k + 1;
        else b = k;
    }
    return a < U.nwr && U.wr[a].lo < hi;
}

static void summary(void) {
    if (U.subs + U.off_subs < 3600) return;
    double s = U.subs ? (double)U.subs : 1.0;
    rt_log("vk_usnap: %llu submissions with a snapshot, %llu without; per submission %.0f ranges, %.1f KiB copied in "
           "%.3f ms, %.0f uniform bindings from the copy, %.1f dropped by GPU writes, %.1f left out (GPU writes in "
           "flight), %.1f refused (not an imported pool)",
           (unsigned long long)U.subs, (unsigned long long)U.off_subs, U.regions / s, U.bytes / s / 1024.0,
           U.copy_ns / s / 1e6, U.hits / s, U.drops / s, U.inflight / s, U.refused / s);
    U.subs = U.off_subs = U.regions = U.bytes = U.copy_ns = U.hits = U.drops = U.inflight = U.refused = 0;
}

// The uniform ranges the submission binds into reg: merged, and only what lies wholly in one imported pool. Returns the bytes
// of their copy.
static uint64_t gather(Gather *g, const uint64_t *handles, int n, Reg **reg, int *nreg, int *creg, uint64_t *refused) {
    g->ncol = 0;
    for (int i = 0; i < n; i++)
        if (handles[i]) collect(g, nvn_op_first(handles[i]), 0);
    sort_col(g);
    *nreg = 0;
    uint64_t total = 0;
    for (int i = 0; i < g->ncol;) {
        uint64_t lo = g->col[i].lo, hi = g->col[i].hi;
        for (i++; i < g->ncol && g->col[i].lo <= hi; i++)
            if (g->col[i].hi > hi) hi = g->col[i].hi;
        VkMemSpan sp;
        if (!vk_mem_resolve(lo, hi - lo, &sp) || sp.alloc || !sp.pool || sp.avail < hi - lo ||
            (sp.cls != VK_MCLS_HOST_CACHED && sp.cls != VK_MCLS_HOST_UNC)) {
            ++*refused;
            continue;
        }
        if (*nreg == *creg) *reg = grow(*reg, creg, sizeof **reg);
        (*reg)[(*nreg)++] = (Reg){lo, hi, total, 0};
        total += (hi - lo + ALIGN - 1) & ~(uint64_t)(ALIGN - 1);
    }
    return total;
}

static int snapshot_mode(void) {   // stored +1: 0 is "not read yet"
    int m = __atomic_load_n(&U.mode, __ATOMIC_RELAXED);
    if (!m) __atomic_store_n(&U.mode, m = rt_knob("UBO_SNAPSHOT", "1") + 1, __ATOMIC_RELAXED);
    return m - 1;
}

// The copy of a submission that is about to be queued (vk_backend.c, under the front end's submit lock); NULL: none, and its
// bindings read live memory. Which ranges a GPU write still in flight touches is only known when its turn comes.
VkUsnap *vk_usnap_take(const uint64_t *handles, int n) {
    static Gather g;
    int mode = snapshot_mode();
    if (!RT_KNOB_ON(mode)) return NULL;
    plat_mutex_lock(&free_lock);
    VkUsnap *s = free_snaps;
    if (s) free_snaps = s->next;
    plat_mutex_unlock(&free_lock);
    if (!s && !(s = calloc(1, sizeof *s))) rt_fatal("vk_usnap: out of memory");
    uint64_t t0 = kern_now_ns();
    s->arena = NULL, s->refused = 0;
    s->done = vk_sync_fence_done();   // before the copy
    s->bytes = gather(&g, handles, n, &s->reg, &s->nreg, &s->creg, &s->refused);
    if (s->nreg && !(s->arena = arena_get(s->bytes))) s->nreg = 0;
    Arena *a = s->arena;
    if (a && a->cpu_size < s->bytes) {
        free(a->cpu);
        a->cpu_size = a->size;
        if (!(a->cpu = malloc(a->cpu_size))) rt_fatal("vk_usnap: out of memory");
    }
    for (int i = 0; i < s->nreg; i++)
        memcpy(a->cpu + s->reg[i].off, (const void *)(uintptr_t)s->reg[i].lo, s->reg[i].hi - s->reg[i].lo);
    if (a) a->from_cpu = 1;
    s->ns = kern_now_ns() - t0;
    return s;
}

static void recycle(VkUsnap *s) {
    s->nreg = 0, s->arena = NULL;
    plat_mutex_lock(&free_lock);
    s->next = free_snaps, free_snaps = s;
    plat_mutex_unlock(&free_lock);
}

// The replay thread, before it records that submission: vk_usnap_begin takes this copy instead of making one. A submission
// without a recording never gets there, and its copy goes back here.
void vk_usnap_given(VkUsnap *s) {
    if (U.gave) {
        if (U.gave->arena) arena_done(U.gave->arena);
        recycle(U.gave);
    }
    U.given = 1, U.gave = s;
}

static void adopt(VkUsnap *s) {
    Reg *reg = U.reg;
    int creg = U.creg;
    U.reg = s->reg, U.creg = s->creg, U.nreg = s->nreg, U.arena = s->arena;
    U.refused += s->refused, U.copy_ns += s->ns;
    s->reg = reg, s->creg = creg;
    recycle(s);
}

void vk_usnap_begin(const uint64_t *handles, int n, uint64_t fence) {
    int mode = snapshot_mode(), given = U.given;
    VkUsnap *gave = U.gave;
    U.given = 0, U.gave = NULL;
    U.on = 0, U.fence = fence, U.gen++, U.nreg = 0;
    summary();
    if (given ? !gave : !RT_KNOB_ON(mode)) {
        U.off_subs++;
        return;
    }
    uint64_t t0 = kern_now_ns(), total;
    if (given) {
        total = gave->bytes;
        wr_prune(gave->done);   // and the writes of every submission queued before it, done since or not
        adopt(gave);
    } else {
        wr_prune(vk_sync_fence_done());
        total = gather(&U.g, handles, n, &U.reg, &U.nreg, &U.creg, &U.refused);
    }
    // left out: what a GPU write in flight touches
    int left = 0;
    for (int i = 0; i < U.nreg; i++)
        if (wr_hits(U.reg[i].lo, U.reg[i].hi)) U.reg[i].dropped = 1, U.inflight++;
        else left++;
    if (!left) return;
    if (!given && !(U.arena = arena_get(total))) return;
    // By the recorder (vk_rec.c), which has nothing to do yet: it starts at once, and ends before the part that reads the
    // copy is submitted. Here it was a tenth of the replay in a crowded battle (3 to 4 MiB a submission). Memory that wants a
    // flush after the copy is copied at once. The copy of the submit call stays with the arena until the GPU is done.
    for (int i = 0; i < U.nreg; i++) {
        void *to = U.arena->map + U.reg[i].off;
        const void *from = given ? U.arena->cpu + U.reg[i].off : (const void *)(uintptr_t)U.reg[i].lo;
        if (U.reg[i].dropped) continue;
        if (U.arena->coherent) rec_copy(to, from, U.reg[i].hi - U.reg[i].lo);
        else memcpy(to, from, U.reg[i].hi - U.reg[i].lo);
    }
    if (!U.arena->coherent) vmaFlushAllocation(vk_ctx()->vma, U.arena->alloc, 0, total);
    U.on = 1;
    U.subs++, U.regions += (uint64_t)U.nreg, U.bytes += total, U.copy_ns += kern_now_ns() - t0;
}

void vk_usnap_end(uint64_t fence) {
    if (U.arena) vk_completion_add(fence, arena_done, U.arena), U.arena = NULL;
    U.on = 0, U.gen++;
}

// First region whose end is above a.
static int first_above(uint64_t a) {
    int lo = 0, hi = U.nreg;
    while (lo < hi) {
        int m = (lo + hi) / 2;
        if (U.reg[m].hi <= a) lo = m + 1;
        else hi = m;
    }
    return lo;
}

int vk_usnap_find(uint64_t addr, uint64_t n, uint64_t align, VkDescriptorBufferInfo *out) {
    if (!U.on || !n) return 0;
    int i = first_above(addr);
    if (i >= U.nreg) return 0;
    const Reg *r = &U.reg[i];
    if (r->dropped || addr < r->lo || addr + n > r->hi) return 0;
    uint64_t off = r->off + (addr - r->lo);
    if (off % align) return 0;
    *out = (VkDescriptorBufferInfo){U.arena->buf, off, n};
    U.hits++;
    return 1;
}

// Without the asynchronous replay live memory is as of the submit call: the game waits in it.
int vk_usnap_read(uint64_t addr, void *out, uint64_t n) {
    if (!U.on || !n || !U.arena->from_cpu) return 0;
    int i = first_above(addr);
    if (i >= U.nreg) return 0;
    const Reg *r = &U.reg[i];
    if (r->dropped || addr < r->lo || addr + n > r->hi) return 0;
    memcpy(out, U.arena->cpu + r->off + (addr - r->lo), n);
    return 1;
}

void vk_usnap_drop(uint64_t addr, uint64_t n) {
    if (!U.mode || !n) return;
    if (U.nwr == U.cwr) U.wr = grow(U.wr, &U.cwr, sizeof *U.wr);
    U.wr[U.nwr++] = (Wrote){addr, addr + n, U.fence};
    if (!U.on) return;
    for (int i = first_above(addr); i < U.nreg && U.reg[i].lo < addr + n; i++)
        if (!U.reg[i].dropped) U.reg[i].dropped = 1, U.drops++, U.gen++;
}

uint64_t vk_usnap_gen(void) { return U.gen; }

// The arenas back on the free list (vk_exec_draw_shutdown: the device is idle, every completion ran).
void vk_usnap_shutdown(void) {
    plat_mutex_lock(&free_lock);
    for (Arena *a = free_arenas, *next; a; a = next) next = a->next, vmaDestroyBuffer(vk_ctx()->vma, a->buf, a->alloc), free(a->cpu), free(a);
    free_arenas = NULL;
    for (VkUsnap *p = free_snaps, *next; p; p = next) next = p->next, free(p->reg), free(p);
    free_snaps = NULL;
    plat_mutex_unlock(&free_lock);
}
