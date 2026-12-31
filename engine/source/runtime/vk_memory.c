// Vulkan memory of the graphics layer: NVN memory pools as Vulkan
// buffers, the virtual-pool page table, GPU address resolution, page write generations for re-uploads, and the
// upload batch (command buffer, staging buffers, deferred destruction) that vk_texture.c records into.
//
// Behaviour ported from MacNativeGames games/totk/third_party/d2r_gfx/gfx/nvn/totk_vpool.c (request checks, unmap
// semantics, 64 KiB pages) and nvn_dirty.c (generation stamps: a texture is stale when a covered page carries a
// generation newer than its upload), @ b75be8cf (MIT, Copyright (c) 2026 jhaizhou; origin d2r-mobile); and from LAS
// Recomp runtime/nvn/vulkan/exec.c:2094-2131 (vk_pages_changed: every write-watch query resets the OS bits, so each
// query stamps the pages it saw with a new generation shared by all users) and textures.c:240-270 (deferred
// destruction) @ da35b83a (MIT, Copyright (c) 2026 Peiikai). MNG aliases host VM (mach_vm_remap) and protects pages
// (fault handler); here virtual pools are a GPU-side page table over device-local memory and dirty pages come from
// GetWriteWatch (mem_written_pages), so neither is needed.
#include <stdio.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#if defined(__SSE4_1__)
#include <smmintrin.h>
#endif

#include "cfg.h"
#include "gfx.h"
#include "game_target.h"
#include "host.h"
#include "nvn_api.h"
#include "nvn_pool_index.h"
#include "vk.h"
#include "write_census.h"
#include "vk_vertex_cache.h"
#include "vk_wbdiff.h"
#include "platform/platform.h"
#include "ui/menu.h"

// Timestamps for the tracking cost, in ns; qpc_ms converts.
static uint64_t qpc(void) { return plat_now_ns(); }

static double qpc_ms(uint64_t ticks) { return (double)ticks / 1e6; }

// ---------------------------------------------------------------- pools
enum { POOL_IMPORT = 1, POOL_PHYS, POOL_VIRT };
enum { MS_NONE, MS_ON, MS_REFUSED };
enum { ST_NONE, ST_WAIT, ST_ON };

typedef struct { struct PoolRec *phys; uint64_t off; } VPage;   // virtual page -> physical pool and offset
typedef struct { uint64_t lo, hi; } MirrorFlush;

typedef struct PoolRec {
    const pool_t *key;
    uint64_t storage_serial;          // unique backing lifetime; virtual aliases use their physical record's serial
    int kind;
    uint32_t flags;
    uint64_t lo, size;                 // GPU address range of the pool
    uint64_t import_lo, import_hi;     // POOL_IMPORT: the imported host range (aligned outwards)
    VkBuffer buf;
    VkDeviceMemory mem;                // POOL_IMPORT
    // An import larger than the device's largest allocation is made in nx parts (import_pool, GitHub #94): part k is
    // [k * xstride, k * xstride + xlen) of the range (the last one shorter), each its own buffer and memory, and they
    // overlap, by half or by IMPORT_OVERLAP, so that an access of up to xlen - xstride bytes lies in one part
    // (import_part). buf and mem are part 0's. nx is 0 for a pool imported whole.
    uint32_t nx;
    uint64_t xstride, xlen;
    VkBuffer *xbuf;
    VkDeviceMemory *xmem;
    VmaAllocation alloc;               // POOL_PHYS
    VPage *pt;                         // POOL_VIRT: size / 64 KiB entries
    uint64_t npages;
    volatile int32_t used;                // resolved at least once: the GPU may still read it at finalize
    // TOTK_TRACE=...,mem dirty census (vk_mem_dirty_submit), replay thread under the submit lock only:
    uint32_t bound_sub;                // last submit that bound it as a buffer (dirty_sub), 0 never
    uint32_t synced_gen;               // page generation its lazy-mirror count covers; DIRTY_UNSYNCED until scanned
    uint8_t bufbound;                  // ever bound as a vertex, index, uniform, storage or indirect buffer
    uint8_t untracked;                 // the last dirty scan found no write watch over it
    // VRAM mirror (POOL_IMPORT, "VRAM mirror" below). mstate and mbuf change on the replay thread only.
    uint8_t mstate;                    // MS_NONE until the first buffer use, then MS_ON or MS_REFUSED
    VkBuffer mbuf;                     // MS_ON: device-local copy of [import_lo, import_hi), same offsets as buf
    VmaAllocation malloc_;
    uint32_t acc_sub;                  // replay: the last submission that synced the mirror (mirror_sync)
    uint32_t wb_sub;                   // replay: the last submission that wrote mirror bytes back to guest memory
    uint32_t mgen;                     // gen_lock: every page write stamped up to this generation is in the mirror
                                       // (or in a copy queued before its next use)
    MirrorFlush *flush;                // flush_lock: sorted disjoint refresh intervals; never fill gaps between them
    int nflush, cflush;
    // Partial mirror (GitHub #74, "partial mirror" below): mbuf is a sparse buffer over the whole range with
    // device-local pages bound only where the replay used it. Replay thread only, but for destroy_rec.
    uint8_t partial;
    uint32_t pgshift;                  // log2 of the sparse page size (the buffer's alignment, 64 KiB on desktop GPUs)
    uint32_t ptypes;                   // memory types its pages may come from
    struct PPage *pg;                  // one per sparse page
    uint64_t npg;
    uint64_t psize;                    // the sparse buffer's size (its memory requirements')
    VkSparseMemoryBind *pb;            // binds and unbinds for the next vkQueueBindSparse
    int npb, cpb;
    // Shadow storage (POOL_IMPORT in shadow mode, "shadow storage" below): buf is a host-visible copy of the guest pages.
    VmaAllocation salloc;
    uint8_t *smap;                     // its mapping; offsets as in buf (from import_lo). Chunked: the first chunk's
    // A shadow that one allocation cannot hold (shadow_chunked): buf is a sparse buffer bound to allocations of
    // shadow_chunk bytes each (the last smaller), each mapped on its own; salloc is then NULL.
    VmaAllocation *schunk;
    uint8_t **schunk_map;
    uint32_t nschunk;
    uint8_t swc;                       // some of it is uncached (write-combined) memory: read with streaming loads
    uint32_t sgen;                     // gen_lock: every page write stamped up to this generation is in the shadow
    volatile uint8_t stouched;         // on the touched list: the GPU may use it in the submission being recorded
    // A pool that would need shadow storage and gets a device-local mirror instead has no host buffer over its range at
    // all ("staged mirror" below): ST_WAIT until its first GPU use decides, ST_ON while the mirror is all it has.
    // ST_NONE: an import, shadow storage or nothing. Changes on the replay thread, under pool_lock.
    uint8_t staged;
    uint8_t blank;                     // replay: the staged mirror is new, zeros go in before its first copies
    uint8_t gone;                      // pool_lock: finalized, its guest memory is the game's again
    uint8_t no_shadow;                 // replay: there was no memory for its shadow storage, the partial mirror stays alone
    uint32_t back_part;                // shadow_lock: guest memory has the GPU's writes up to this part (stage_bring)
    uint8_t held, orphan;              // pool_lock: vk_mem_give_back works on it; finalized meanwhile, it lets it go
    const char *not_imported;          // why it is not (pool_way), NULL for an imported pool
    uint32_t imp_part;                 // replay: the last part that wrote into the import while there was no mirror
    uint8_t due;                       // replay: a mirror put off for that (first_use)
    uint8_t apart;                     // replay: its partial mirror could not hold an access (partial_refused)
    uint32_t rest;                     // replay: up to this submission (msub) the partial mirror is not used (mirror_rest)
    struct WbdTrack *wbt[4];           // replay: runs of mirror pages whose write-back goes by changed pages (wbd_plan)
    uint8_t nwbt;
} PoolRec;

static void mirror_forget(PoolRec *r);   // pool_lock exclusive: off the mirrored list
static int shadow_on;                    // shadow mode: imported pools get shadow storage instead (vk_mem_class_log)
static volatile int32_t shadow_any;      // some pool has shadow storage: shadow_on, or a pool whose import failed
static int no_watch;                     // nobody can tell the pages the CPU wrote (plat_mem_watch: Linux before 6.7)
static int mirror_uma;                   // device-local memory is the system's own: large pools get partial mirrors
static int staged_only;                  // imported pools get no mirror, the ones the driver does not take do (mirror_mode)
static volatile int32_t n_staged;        // pools with ST_WAIT or ST_ON
static int shadow_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size);
static int shadow_or_wait(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size);
static void shadow_touch(PoolRec *r);
static void shadow_forget(PoolRec *r);
static void mirror_retiring(PoolRec *r);  // vk_pool_fini: kept until mirror_retire (or vk_mem_shutdown)
static void mirror_retire(void *arg);    // completion thread: destroys a finalized mirrored pool's record
static void pool_let_go(VkCtx *c, PoolRec *r);
static void limits_log(VkCtx *c);
static void pool_way(const PoolRec *r, const char *why);
static void freeze_off(void);
static void grow(void **arr, int *cap, size_t elem);

static PlatMutex pool_lock = PLAT_MUTEX_INIT;
// Bumped under pool_lock (exclusive) by every change to the index or a page table: vk_mem_resolve's per-thread hits
// stay valid while it is unchanged.
static uint64_t pool_gen = 1;
static uint64_t storage_serial;
// Bumped when a buffer use may get another buffer for the same span (a mirror created, refused or forgotten) and at
// every submission's start (mirror syncs are per submission). vk_mem_gen: both together.
static uint64_t mirror_gen;
static pidx pool_index;                // POOL_IMPORT, POOL_PHYS and POOL_VIRT records by GPU address
static PoolRec **phys_list;            // physical pools by key, for MapVirtual requests
static int nphys, cap_phys;
static int32_t n_imports, n_import_failures;
static PFN_vkGetMemoryHostPointerPropertiesEXT p_host_props;

static VkBufferUsageFlags pool_usage(const VkCtx *c) {
    VkBufferUsageFlags u = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT |
                           VK_BUFFER_USAGE_UNIFORM_TEXEL_BUFFER_BIT | VK_BUFFER_USAGE_STORAGE_TEXEL_BUFFER_BIT |
                           VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT |
                           VK_BUFFER_USAGE_INDEX_BUFFER_BIT | VK_BUFFER_USAGE_VERTEX_BUFFER_BIT |
                           VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT;
    if (c->has_transform_feedback)
        u |= VK_BUFFER_USAGE_TRANSFORM_FEEDBACK_BUFFER_BIT_EXT | VK_BUFFER_USAGE_TRANSFORM_FEEDBACK_COUNTER_BUFFER_BIT_EXT;
    if (c->has_conditional_rendering) u |= VK_BUFFER_USAGE_CONDITIONAL_RENDERING_BIT_EXT;
    return u;
}

static int memory_type(const VkCtx *c, uint32_t bits, VkMemoryPropertyFlags want) {
    for (uint32_t i = 0; i < c->mem_props.memoryTypeCount; i++)
        if ((bits >> i & 1) && (c->mem_props.memoryTypes[i].propertyFlags & want) == want) return (int)i;
    for (uint32_t i = 0; i < c->mem_props.memoryTypeCount; i++)
        if (bits >> i & 1) return (int)i;
    return -1;
}

// A pool imported in parts (GitHub #94): the part an access at off (from import_lo) uses, the last one that starts at
// or before off, which reaches furthest past it. 0 for a pool imported whole.
static uint32_t import_part(const PoolRec *r, uint64_t off) {
    if (!r->nx) return 0;
    uint64_t k = off / r->xstride;
    return k < r->nx ? (uint32_t)k : r->nx - 1;
}

// Where part k of the import ends, from import_lo (the whole range for a pool imported whole).
static uint64_t import_part_end(const PoolRec *r, uint32_t k) {
    uint64_t n = r->import_hi - r->import_lo, e = r->nx ? (uint64_t)k * r->xstride + r->xlen : n;
    return e < n ? e : n;
}

// 1 when the span is on one of the pool's own buffers (its import, one of its parts, or its shadow storage), with *off
// its offset from import_lo: a part's offsets start at the part.
static int import_span(const PoolRec *r, const VkMemSpan *sp, uint64_t *off) {
    if (sp->buffer == r->buf) return *off = sp->offset, 1;
    for (uint32_t k = 1; k < r->nx; k++)
        if (sp->buffer == r->xbuf[k]) return *off = (uint64_t)k * r->xstride + sp->offset, 1;
    return 0;
}

// The largest allocation the device takes (VkPhysicalDeviceMaintenance3Properties::maxMemoryAllocationSize): a pool
// larger than that is imported in parts (import_pool) and gets a partial mirror (mirror_create). NVIDIA's drivers up to
// 590 say 4 GiB less 2 MiB, 595 and newer no limit. TOTK_IMPORT_PART_MB=<n> (a test switch) takes n MiB instead, and 0
// no limit, as up to 0.4.1.
// AMD's drivers say 2 GiB on Windows, and the same holds for them. 0.4.3 took no limit there, so that a Radeon imported
// and mirrored the game's pool whole again as up to 0.4.1, and an RX 6750 XT stopped with every allocation refused
// (GitHub #71). In each of the player's eight logs with the whole mirror (0.4.1 and 0.4.3) the driver's budget for the
// game falls from 11,474 MiB to about 6,000, in seven of them to what the game has in use. With the parts and the partial
// mirror (0.4.2, seven logs, 300,000 frames) it fell in three, twice as 1 to 2 GB of pages were bound at once (the length
// guess of op_draw_idx_ind, gone since 0.4.4), and nothing was ever refused.
static uint64_t import_limit(VkCtx *c) {
    const char *e = cfg_get("TOTK_IMPORT_PART_MB");
    if (e && *e) {
        uint64_t mb = strtoull(e, NULL, 10);
        return mb && mb < (UINT64_MAX >> 20) ? mb << 20 : UINT64_MAX;
    }
    VkPhysicalDeviceMaintenance3Properties m3 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES};
    VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &m3};
    vkGetPhysicalDeviceProperties2(c->phys, &p2);
    return m3.maxMemoryAllocationSize ? m3.maxMemoryAllocationSize : UINT64_MAX;
}

// The parts of an import of n bytes larger than limit: each *xlen bytes (the last one shorter), the largest multiple of
// 64 KiB and of the import alignment al within limit, one every *xstride bytes in the same steps, so that every Vulkan
// offset alignment a pool's buffer had holds in each part too. Two parts side by side have at least overlap bytes in
// common, or half a part when that is less. The number of parts, 0 when the import fits in one allocation (or limit is
// too small to split it: it is then imported whole, as before).
static uint32_t import_layout(uint64_t n, uint64_t limit, uint64_t al, uint64_t overlap, uint64_t *xlen, uint64_t *xstride) {
    uint64_t g = al > 0x10000 ? al : 0x10000;
    if (n <= limit) return 0;
    uint64_t len = limit / g * g, stride = len / 2 / g * g;
    if (!stride) return 0;
    if (overlap < len - stride) stride = (len - overlap) / g * g;
    *xlen = len, *xstride = stride;
    return (uint32_t)(1 + (n - len + stride - 1) / stride);
}

// The system memory those parts count for: what two of them share counts twice.
static uint64_t import_total(uint64_t n, uint32_t nx, uint64_t xlen, uint64_t xstride) {
    return nx ? (nx - 1) * xlen + (n - (nx - 1) * xstride) : n;
}

// A graphics card may use about half of the PC's memory, and every import counts in full. Parts that overlap by half make
// 7,727 MiB of the game's 4,655 MiB pool where the largest allocation is 2 GiB (AMD's driver for Windows): on a PC with 16
// GB (8,153 MiB for the card) an RX 9070 GRE's driver refused the last of them, and the pool got shadow storage, another
// 4.7 GB of memory and 16 to 35 fps in battle (RecompLauncher, 171357). With IMPORT_OVERLAP in common they count for 5,167.
// The half stays the first choice where it leaves IMPORT_LEAVES for what the card gets of the system memory after it: the
// game's 350 MiB shader pool and the staging memory (160 MiB in the logs), and half as much again to spare. Where not even
// the small overlap leaves that much (a PC with 12 GB), nothing is imported: an import that just fits would take the
// memory from those, and a staging buffer that is refused ends the game.
// IMPORT_OVERLAP: the longest access that is sure to lie in one part wherever it starts. The largest of the 21,000 buffers
// the game made in a battle, and the largest access, had 17.65 MiB.
#define IMPORT_OVERLAP (256ull << 20)
#define IMPORT_LEAVES (768ull << 20)
static volatile int64_t import_bytes;    // in all live imports

// TOTK_HOST_BUDGET=<MiB> (a test switch): the card may use that much system memory, as on a PC with twice as much: an
// import that would take all imports over it is refused, as AMD's driver refuses it.
static uint64_t host_budget_test(void) {
    const char *e = cfg_get("TOTK_HOST_BUDGET");
    uint64_t mb = e && *e ? strtoull(e, NULL, 10) : 0;
    return mb && mb < (UINT64_MAX >> 20) ? mb << 20 : UINT64_MAX;
}

// The bytes the heap that holds an import of the guest pages at lo still takes; UINT64_MAX when the driver does not say.
// An integrated GPU has all of its heaps in the same RAM: AMD's drivers call a third of it system memory and two thirds
// the GPU's own. An import may take of both where there is nothing else for the pool (no_watch). Everywhere else the
// third alone counts: textures come out of the same RAM, and a partial mirror takes 100 MiB where an import takes 5 GiB.
static uint64_t import_room(VkCtx *c, uint64_t lo) {
    uint64_t test = host_budget_test(), have = (uint64_t)import_bytes;
    uint64_t room = test == UINT64_MAX ? UINT64_MAX : test > have ? test - have : 0;
    VkMemoryHostPointerPropertiesEXT hp = {.sType = VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT};
    if (!c->has_memory_budget || !p_host_props ||
        p_host_props(c->device, VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT, (void *)(uintptr_t)lo, &hp) != VK_SUCCESS)
        return room;
    int type = memory_type(c, hp.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    if (type < 0) return room;
    uint32_t heap = c->mem_props.memoryTypes[type].heapIndex;
    VkPhysicalDeviceMemoryBudgetPropertiesEXT b = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT};
    VkPhysicalDeviceMemoryProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2, .pNext = &b};
    vkGetPhysicalDeviceMemoryProperties2(c->phys, &p2);
    uint64_t left = 0;
    for (uint32_t h = 0; h < c->mem_props.memoryHeapCount; h++)
        if ((h == heap || (mirror_uma && no_watch)) && b.heapBudget[h] > b.heapUsage[h]) left += b.heapBudget[h] - b.heapUsage[h];
    return left < room ? left : room;
}

static void import_free(VkCtx *c, VkBuffer buf, VkDeviceMemory mem, uint64_t n) {
    vkDestroyBuffer(c->device, buf, NULL);
    vkFreeMemory(c->device, mem, NULL);
    plat_add64(&import_bytes, -(int64_t)n);
}

// One import: the guest pages [lo, lo + n) as the memory of a buffer of their own. 1, or -1 when the driver refused it
// (logged; nothing is left made). addr and size: the pool's, for the log.
static int import_range(VkCtx *c, uint64_t addr, uint64_t size, uint64_t lo, uint64_t n, VkBuffer *buf,
                        VkDeviceMemory *mem) {
    *buf = VK_NULL_HANDLE, *mem = VK_NULL_HANDLE;
    VkMemoryHostPointerPropertiesEXT hp = {.sType = VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT};
    VkResult res = p_host_props ? p_host_props(c->device, VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT,
                                               (void *)(uintptr_t)lo, &hp)
                                : VK_ERROR_EXTENSION_NOT_PRESENT;
    if (res != VK_SUCCESS || !hp.memoryTypeBits) {
        rt_log("vk: pool %#llx+%#llx: host pointer not importable (%d)", (unsigned long long)addr, (unsigned long long)size, (int)res);
        return -1;
    }
    VkExternalMemoryBufferCreateInfo eb = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO,
                                           .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT};
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .pNext = &eb, .size = n,
                             .usage = pool_usage(c), .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    if ((res = vkCreateBuffer(c->device, &bi, NULL, buf)) != VK_SUCCESS) {
        rt_log("vk: pool %#llx: vkCreateBuffer for the import failed (%d)", (unsigned long long)addr, (int)res);
        *buf = VK_NULL_HANDLE;
        return -1;
    }
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(c->device, *buf, &req);
    int type = memory_type(c, req.memoryTypeBits & hp.memoryTypeBits,
                           VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    if (type < 0 || req.size > n) {
        rt_log("vk: pool %#llx: no memory type for the import (buffer %#x, host %#x, size %#llx of %#llx)",
               (unsigned long long)addr, req.memoryTypeBits, hp.memoryTypeBits, (unsigned long long)req.size,
               (unsigned long long)n);
        vkDestroyBuffer(c->device, *buf, NULL);
        *buf = VK_NULL_HANDLE;
        return -1;
    }
    VkImportMemoryHostPointerInfoEXT im = {.sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT,
                                           .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT,
                                           .pHostPointer = (void *)(uintptr_t)lo};
    VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &im, .allocationSize = n,
                               .memoryTypeIndex = (uint32_t)type};
    uint64_t test = host_budget_test(), have = (uint64_t)import_bytes;
    res = have > test || n > test - have ? VK_ERROR_INVALID_EXTERNAL_HANDLE : vkAllocateMemory(c->device, &ai, NULL, mem);
    if (res != VK_SUCCESS || (res = vkBindBufferMemory(c->device, *buf, *mem, 0)) != VK_SUCCESS) {
        rt_log("vk: pool %#llx+%#llx: host memory import failed (%d)", (unsigned long long)addr, (unsigned long long)size, (int)res);
        if (*mem) vkFreeMemory(c->device, *mem, NULL);
        vkDestroyBuffer(c->device, *buf, NULL);
        *buf = VK_NULL_HANDLE;
        *mem = VK_NULL_HANDLE;
        return -1;
    }
    plat_add64(&import_bytes, (int64_t)n);
    return 1;
}

// The import of r's range in nx parts (import_layout). 1, or 0 when the driver refused one of them (logged): those made
// before it are given back.
static int import_parts(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size, uint32_t nx, uint64_t xlen, uint64_t xstride) {
    uint64_t n = r->import_hi - r->import_lo;
    VkBuffer *xb = calloc(nx, sizeof *xb);
    VkDeviceMemory *xm = calloc(nx, sizeof *xm);
    if (!xb || !xm) rt_fatal("vk: out of memory for the parts of an import");
    uint32_t k = 0;
    for (; k < nx; k++) {
        uint64_t at = (uint64_t)k * xstride, len = n - at < xlen ? n - at : xlen;
        if (import_range(c, addr, size, r->import_lo + at, len, &xb[k], &xm[k]) < 0) break;
    }
    if (k < nx) {
        rt_log("vk: pool %#llx+%#llx: part %u of %u of its import was refused (%.0f MiB of system memory in all, %.0f MiB in "
               "other imports)", (unsigned long long)addr, (unsigned long long)size, k + 1, nx,
               (double)import_total(n, nx, xlen, xstride) / 1048576.0, (double)(import_bytes - (int64_t)(k * xlen)) / 1048576.0);
        while (k--) import_free(c, xb[k], xm[k], xlen);   // each a whole part: the last one was not made
        free(xb), free(xm);
        return 0;
    }
    r->nx = nx, r->xlen = xlen, r->xstride = xstride, r->xbuf = xb, r->xmem = xm, r->buf = xb[0], r->mem = xm[0];
    return 1;
}

// CPU-visible storage: the guest pages themselves become the buffer's memory (VK_EXT_external_memory_host).
// 1 imported, 0 when the range is not valid guest memory, -1 when the driver refused it (vk_pool_init then gives the
// pool shadow storage).
// A pool larger than the device's largest allocation is imported in parts, each at most that size (GitHub #94: on a
// GTX 1070 Ti with driver 580.88 the game's 4.6 GiB pool, imported whole, lost the device at the first copy into its
// mirror, and on a GTX 1060 (GitHub #26) the GPU wrote to an invalid address before its first draw; NVIDIA's Windows
// driver has been seen to take a host import over 4 GiB and keep only its size modulo 4 GiB, and an Arc B580 and an
// RX 6800 XT refused the whole one, GitHub #93). The parts overlap, so an access lies in one of them: by half, or by
// IMPORT_OVERLAP where the halves take too much of the system memory the card may use, before the pool gets shadow storage.
// last: there is nothing else for the pool, so only the driver says no.
static int import_memory(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size, int last) {
    if (!p_host_props)
        p_host_props = (PFN_vkGetMemoryHostPointerPropertiesEXT)vkGetDeviceProcAddr(c->device, "vkGetMemoryHostPointerPropertiesEXT");
    uint64_t al = c->min_imported_host_alignment ? c->min_imported_host_alignment : 0x1000;
    r->import_lo = addr & ~(al - 1);
    r->import_hi = (addr + size + al - 1) & ~(al - 1);
    uint64_t n = r->import_hi - r->import_lo;
    if (!mem_prepare_range(r->import_lo, n)) {
        rt_log("vk: host import range %#llx+%#llx is not valid guest memory", (unsigned long long)r->import_lo,
               (unsigned long long)n);
        return 0;
    }
    // TOTK_IMPORT_REFUSE_MB (a test switch): a pool of this many MiB or more (lo-hi: from lo up to, not including, hi)
    // is refused as the driver refused the game's 4.6 GiB pool on an RX 6800 XT with 8 GB of system memory and on an Arc
    // B580 (GitHub #93).
    const char *refuse_mb = cfg_get("TOTK_IMPORT_REFUSE_MB");
    char *dash = NULL;
    uint64_t refuse_lo = refuse_mb && *refuse_mb ? strtoull(refuse_mb, &dash, 10) << 20 : UINT64_MAX;
    if (dash && dash == refuse_mb) {   // no number at all would be 0, every pool
        rt_log("vk: TOTK_IMPORT_REFUSE_MB=%s is no number of MiB: not used", refuse_mb);
        refuse_lo = UINT64_MAX, dash = NULL;
    }
    uint64_t refuse_hi = dash && *dash == '-' ? strtoull(dash + 1, NULL, 10) << 20 : UINT64_MAX;
    if (size >= refuse_lo && size < refuse_hi) {
        rt_log("vk: pool %#llx+%#llx: host memory import refused (TOTK_IMPORT_REFUSE_MB)", (unsigned long long)addr,
               (unsigned long long)size);
        r->not_imported = "TOTK_IMPORT_REFUSE_MB refuses its import";
        return -1;
    }
    r->not_imported = "the driver refuses its import";
    uint64_t limit = import_limit(c), xlen = 0, xstride = 0;
    uint32_t nx = import_layout(n, limit, al, UINT64_MAX, &xlen, &xstride);
    if (!nx) {
        if (import_range(c, addr, size, r->import_lo, n, &r->buf, &r->mem) < 0) return -1;
        r->not_imported = NULL;
        plat_inc32(&n_imports);
        return 1;
    }
    uint64_t slen = 0, sstride = 0, total = import_total(n, nx, xlen, xstride), room = import_room(c, r->import_lo);
    uint32_t snx = import_layout(n, limit, al, IMPORT_OVERLAP, &slen, &sstride);
    uint64_t stotal = import_total(n, snx, slen, sstride);
    // Without a write watch the pool would get shadow storage, which takes as much of that memory: nothing more is left
    // for what comes after it then either.
    uint64_t leaves = no_watch ? 0 : IMPORT_LEAVES;
    if (!last && (room < leaves || stotal > room - leaves)) {
        rt_log("vk: pool %#llx+%#llx: not imported: its parts would count for %.0f MiB at least, and the card may use %.0f MiB "
               "more of the system memory", (unsigned long long)addr, (unsigned long long)size, stotal / 1048576.0,
               room / 1048576.0);
        r->not_imported = "its import would take too much of the system memory the card may use";
        return -1;
    }
    // Where the textures come out of the same memory (mirror_uma) the parts share as little as they can.
    int small = stotal < total && (last || (mirror_uma && no_watch) || room < IMPORT_LEAVES || total > room - IMPORT_LEAVES);
    if (small)
        rt_log("vk: pool %#llx+%#llx: parts that overlap by half would count for %.0f MiB, and the card may use %.0f MiB more of "
               "the system memory: they overlap by %.0f MiB", (unsigned long long)addr, (unsigned long long)size,
               total / 1048576.0, room / 1048576.0, (slen - sstride) / 1048576.0);
    if (small || !import_parts(c, r, addr, size, nx, xlen, xstride)) {
        if (stotal >= total || !import_parts(c, r, addr, size, snx, slen, sstride)) return -1;
        nx = snx, xlen = slen, xstride = sstride, total = stotal;
    }
    rt_log("vk: pool %#llx+%#llx: imported in %u parts of up to %.0f MiB, one every %.0f MiB (%.0f MiB in all): the device's "
           "largest allocation is %.0f MiB", (unsigned long long)addr, (unsigned long long)size, nx, xlen / 1048576.0,
           xstride / 1048576.0, total / 1048576.0, limit / 1048576.0);
    r->not_imported = NULL;
    plat_inc32(&n_imports);
    return 1;
}

static int import_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {
    if (!shadow_on) return import_memory(c, r, addr, size, 0);
    r->not_imported = "imports are off (Linux, or TOTK_SHADOW)";
    return shadow_or_wait(c, r, addr, size);
}

// There is no memory for shadow storage, or the driver makes no buffer that large (lavapipe: 4 GiB less a byte, so no
// mirror either): without a buffer every draw that reads the pool is left out, the 3D picture black. Its parts are
// buffers the driver takes, so the pool is imported whatever spoke against it. 1 when it is.
static int import_last(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {
    uint64_t al = c->min_imported_host_alignment ? c->min_imported_host_alignment : 0x1000;
    if (r->mbuf && ((r->import_lo | r->import_hi) & (al - 1))) return 0;   // a partial mirror's offsets stay as they are
    mem_thaw(addr, size);   // and held so for a while: nothing is frozen before freeze_off
    if (import_memory(c, r, addr, size, 1) <= 0) return 0;
    freeze_off();
    return 1;
}

// Physical pool: device-local memory of the pool size that both buffers and optimal-tiling images can be bound to.
static int alloc_physical(VkCtx *c, PoolRec *r) {
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = r->size, .usage = pool_usage(c),
                             .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VkResult res = vkCreateBuffer(c->device, &bi, NULL, &r->buf);
    if (res != VK_SUCCESS) { rt_log("vk: physical pool: vkCreateBuffer failed (%d)", (int)res); return 0; }
    VkMemoryRequirements rb;
    vkGetBufferMemoryRequirements(c->device, r->buf, &rb);
    VkImageCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D,
                            .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = {256, 256, 1}, .mipLevels = 1, .arrayLayers = 1,
                            .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
                            .usage = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT};
    VkDeviceImageMemoryRequirements di = {.sType = VK_STRUCTURE_TYPE_DEVICE_IMAGE_MEMORY_REQUIREMENTS, .pCreateInfo = &ii};
    VkMemoryRequirements2 ri = {.sType = VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2};
    vkGetDeviceImageMemoryRequirements(c->device, &di, &ri);
    uint32_t bits = rb.memoryTypeBits & ri.memoryRequirements.memoryTypeBits;
    if (!bits) bits = rb.memoryTypeBits;
    VkDeviceSize align = NVN_VPOOL_PAGE;
    if (rb.alignment > align) align = rb.alignment;
    if (ri.memoryRequirements.alignment > align) align = ri.memoryRequirements.alignment;
    VkMemoryRequirements req = {.size = (rb.size + align - 1) & ~(align - 1), .alignment = align, .memoryTypeBits = bits};
    VmaAllocationCreateInfo aci = {.flags = VMA_ALLOCATION_CREATE_DEDICATED_MEMORY_BIT,
                                   .requiredFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT};
    if ((res = vmaAllocateMemory(c->vma, &req, &aci, &r->alloc, NULL)) != VK_SUCCESS ||
        (res = vmaBindBufferMemory(c->vma, r->alloc, r->buf)) != VK_SUCCESS) {
        rt_log("vk: physical pool of %#llx bytes: device-local allocation failed (%d)", (unsigned long long)r->size, (int)res);
        if (r->alloc) vmaFreeMemory(c->vma, r->alloc);
        vkDestroyBuffer(c->device, r->buf, NULL);
        r->buf = VK_NULL_HANDLE;
        r->alloc = NULL;
        return 0;
    }
    if (vk_fix_zero()) {   // Switch pool memory starts zeroed; once per pool, not per image placed in it
        VkCommandBuffer cb = vk_upload_begin();
        vkCmdFillBuffer(cb, r->buf, 0, VK_WHOLE_SIZE, 0);
        VkMemoryBarrier2 mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2, .srcStageMask = VK_PIPELINE_STAGE_2_ALL_TRANSFER_BIT,
                               .srcAccessMask = VK_ACCESS_2_TRANSFER_WRITE_BIT, .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                               .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT};
        VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &mb};
        vkCmdPipelineBarrier2(cb, &di);
        vk_upload_end();
    }
    return 1;
}

int vk_fix_zero(void) {
    static int on = -1;
    if (on < 0) {
        on = cfg_bool("TOTK_FIX_ZERO");
    }
    return on;
}

// What the driver allows and what is free, once, with the first pool: the ways below follow from it.
static void limits_log(VkCtx *c) {
    static volatile int32_t told;
    if (plat_inc32(&told) > 1) return;
    VkPhysicalDeviceMaintenance4Properties m4 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_4_PROPERTIES};
    VkPhysicalDeviceMaintenance3Properties m3 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES, .pNext = &m4};
    VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &m3};
    vkGetPhysicalDeviceProperties2(c->phys, &p2);
    VkPhysicalDeviceFeatures f;
    vkGetPhysicalDeviceFeatures(c->phys, &f);
    char line[512];
    size_t k = (size_t)snprintf(line, sizeof line, "mem: limits: largest buffer %.0f MiB, largest allocation %.0f MiB, sparse "
                                "buffers %s", m4.maxBufferSize / 1048576.0, m3.maxMemoryAllocationSize / 1048576.0,
                                f.sparseBinding && f.sparseResidencyBuffer ? "yes" : "no");
    if (c->has_memory_budget) {
        VkPhysicalDeviceMemoryBudgetPropertiesEXT b = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT};
        VkPhysicalDeviceMemoryProperties2 m2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2, .pNext = &b};
        vkGetPhysicalDeviceMemoryProperties2(c->phys, &m2);
        for (uint32_t h = 0; h < c->mem_props.memoryHeapCount && k < sizeof line; h++)
            k += (size_t)snprintf(line + k, sizeof line - k, "; heap %u: %.0f of %.0f MiB in use", h,
                                  b.heapUsage[h] / 1048576.0, b.heapBudget[h] / 1048576.0);
    }
    rt_log("%s", line);
}

// One line for each large pool, and one more when its way changes: how its bytes reach the GPU, and why so. It is the
// first question about a slow game or a black picture, on PCs nobody here has.
#define WHOLE_LARGE (64ull << 20)      // a pool, or a whole mirror, of this size or more is a large one
static void pool_way(const PoolRec *r, const char *why) {
    if (r->size < WHOLE_LARGE) return;
    char own[64] = "";
    if (r->nx) snprintf(own, sizeof own, "imported in %u parts", r->nx);
    else if (r->mem) snprintf(own, sizeof own, "imported whole");
    else if (r->smap) snprintf(own, sizeof own, "shadow storage, a copy of all of it");
    else if (!r->mbuf) snprintf(own, sizeof own, "no GPU buffer, what is drawn from it is left out");
    if (!why && *own && !r->not_imported)
        why = no_watch ? "nobody tells which pages were written, so a copy would have to be made anew for every submission"
              : mirror_uma ? "an integrated GPU reads system memory as its own" : "TOTK_MEMORY=import";
    rt_log("mem: the pool of %.0f MiB at %#llx: %s%s%s%s%s%s%s", r->size / 1048576.0, (unsigned long long)r->lo,
           !r->mbuf ? "" : r->partial ? "a partial mirror, the pages in use in the graphics card's memory" :
                                        "a whole mirror in the graphics card's memory",
           !r->mbuf ? "" : *own ? ", and " : ", no other copy", own, why ? "; because: " : "", why ? why : "",
           r->not_imported ? "; not imported: " : "", r->not_imported ? r->not_imported : "");
}

static void index_put(PoolRec *r) {
    __atomic_add_fetch(&pool_gen, 1, __ATOMIC_RELEASE);
    pidx_ent e = {.lo = r->lo, .hi = r->lo + r->size, .base = r->lo, .buf = r, .gpu = r->lo, .key = r->key};
    pidx_remove(&pool_index, r->key, NULL);   // an object initialized again without Finalize
    if (!pidx_insert(&pool_index, &e)) rt_fatal("vk: out of memory for the pool index");
}

static PoolRec *phys_find(const pool_t *key) {
    for (int i = 0; i < nphys; i++) if (phys_list[i]->key == key) return phys_list[i];
    return NULL;
}

static void partial_free(VkCtx *c, PoolRec *r);   // "partial mirror": its pages, its buffer

static void wbd_untrack_all(PoolRec *r, int now);

static void destroy_rec(VkCtx *c, PoolRec *r) {
    wbd_untrack_all(r, 1);
    if (r->partial) partial_free(c, r);
    else if (r->mbuf) vmaDestroyBuffer(c->vma, r->mbuf, r->malloc_);
    if (r->salloc) vmaDestroyBuffer(c->vma, r->buf, r->salloc), r->buf = VK_NULL_HANDLE;
    for (uint32_t k = 1; k < r->nx; k++)
        import_free(c, r->xbuf[k], r->xmem[k], import_part_end(r, k) - (uint64_t)k * r->xstride);
    if (r->mem) import_free(c, r->buf, r->mem, import_part_end(r, 0)), r->buf = VK_NULL_HANDLE, r->mem = VK_NULL_HANDLE;
    free(r->xbuf);
    free(r->xmem);
    if (r->buf) vkDestroyBuffer(c->device, r->buf, NULL);
    for (uint32_t k = 0; k < r->nschunk; k++) vmaFreeMemory(c->vma, r->schunk[k]);
    free(r->schunk);
    free(r->schunk_map);
    if (r->alloc) vmaFreeMemory(c->vma, r->alloc);
    free(r->pt);
    free(r->flush);
    free(r);
}

int vk_pool_init(pool_t *p) {
    VkCtx *c = vk_ctx();
    if (!c) { rt_log("vk: MemoryPoolInitialize before vk_init"); return 0; }
    // Reinitializing the same object retires its old backing before installing the new mapping. In particular,
    // descriptors at a reused address must not inherit registrations from a previous storage lifetime.
    int reinit = 0;
    plat_mutex_lock_shared(&pool_lock);
    for (int i = 0; i < pool_index.n; i++) if (pool_index.e[i].key == p) { reinit = 1; break; }
    plat_mutex_unlock_shared(&pool_lock);
    if (reinit) vk_pool_fini(p);
    // The GPU never sees a GPU_NO_ACCESS pool, except a physical one (0x189; 1.4.3 also 0x18c, CPU-visible) through the
    // virtual pools that map it. Either gets device-local memory: 1.4.3's CPU never writes its 0x18c pool's storage
    // (unchanged over 3600 frames of the intro), so the guest storage and the GPU copy need no sync.
    if ((p->flags & NVN_MEMORY_POOL_FLAGS_GPU_NO_ACCESS) && !(p->flags & NVN_MEMORY_POOL_FLAGS_PHYSICAL)) return 1;
    PoolRec *r = calloc(1, sizeof *r);
    if (!r) rt_fatal("vk: out of memory for a pool record");
    r->key = p;
    r->flags = p->flags;
    r->lo = (uintptr_t)p->mem;
    r->size = p->size;
    int ok;
    if (p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) {
        r->kind = POOL_VIRT;
        r->npages = p->size / NVN_VPOOL_PAGE;
        r->pt = calloc(r->npages ? r->npages : 1, sizeof *r->pt);
        ok = r->pt != NULL;
    } else if (p->flags & NVN_MEMORY_POOL_FLAGS_PHYSICAL) {
        r->kind = POOL_PHYS;
        ok = alloc_physical(c, r);
    } else {
        r->kind = POOL_IMPORT;
        limits_log(c);
        mem_thaw((uintptr_t)p->mem, p->size);   // the import may need write access to the pages
        ok = import_pool(c, r, (uintptr_t)p->mem, p->size);
        int valid = ok || shadow_on;   // 0: no guest memory
        // The driver refused the import (GitHub #93: the game's 4.6 GiB pool on an RX 6800 XT with 8 GB of system memory,
        // VK_ERROR_INVALID_EXTERNAL_HANDLE): the pool gets shadow storage of its own, a host-visible copy kept in step as
        // in shadow mode, which VMA places wherever a host-visible type has the room (system memory or, with Resizable
        // BAR, video memory). Without it every draw that reads the pool was skipped and the 3D picture stayed black.
        if (ok < 0 && !shadow_on) {
            ok = shadow_or_wait(c, r, (uintptr_t)p->mem, p->size);
            if (ok) __atomic_store_n(&shadow_any, 1, __ATOMIC_RELEASE);   // before the pool is in the index
            if (ok && r->staged) {
                rt_log("vk: pool %p (flags %#x, %#llx bytes): the import was refused: at its first GPU use it gets a "
                       "device-local copy fed with the pages written, or shadow storage", (void *)p->mem, p->flags,
                       (unsigned long long)p->size);
            } else if (ok && r->salloc) {
                VmaAllocationInfo si;
                vmaGetAllocationInfo(c->vma, r->salloc, &si);
                const VkMemoryType *t = &c->mem_props.memoryTypes[si.memoryType];
                rt_log("vk: pool %p (flags %#x, %#llx bytes): the import was refused, so it has shadow storage instead "
                       "(memory type %u, heap %u, flags %#x)", (void *)p->mem, p->flags, (unsigned long long)p->size,
                       si.memoryType, t->heapIndex, (unsigned)t->propertyFlags);
            } else if (ok) {
                rt_log("vk: pool %p (flags %#x, %#llx bytes): the import was refused, so it has shadow storage instead "
                       "(%u chunks)", (void *)p->mem, p->flags, (unsigned long long)p->size, r->nschunk);
            }
        }
        if (ok <= 0 && valid) ok = import_last(c, r, (uintptr_t)p->mem, p->size);
        if (ok <= 0) {
            // Not fatal for the game: the pool works for the CPU, and vk_mem_resolve reports its addresses as unbacked.
            long n = plat_inc32(&n_import_failures);
            if (n <= 8) rt_log("vk: pool %p (flags %#x, %#llx bytes) has no GPU buffer (%ld so far)", (void *)p->mem,
                               p->flags, (unsigned long long)p->size, n);
            r->buf = VK_NULL_HANDLE;
            ok = 1;
        }
        if (!r->staged && (!vk_mirror_on || staged_only || !r->buf)) pool_way(r, NULL);   // else its first GPU use decides
    }
    if (!ok) { free(r->pt); free(r); return 0; }
    plat_mutex_lock(&pool_lock);
    if (!++storage_serial) ++storage_serial;
    r->storage_serial = storage_serial;
    index_put(r);
    if (r->kind == POOL_PHYS) {
        if (nphys == cap_phys) {
            cap_phys = cap_phys ? cap_phys * 2 : 16;
            phys_list = realloc(phys_list, (size_t)cap_phys * sizeof *phys_list);
            if (!phys_list) rt_fatal("vk: out of memory for the physical pool list");
        }
        phys_list[nphys++] = r;
    }
    plat_mutex_unlock(&pool_lock);
    return 1;
}

void vk_pool_fini(pool_t *p) {
    VkCtx *c = vk_ctx();
    if (!c) return;
    pidx_ent e;
    plat_mutex_lock(&pool_lock);
    int had = pidx_remove(&pool_index, p, &e);
    __atomic_add_fetch(&pool_gen, 1, __ATOMIC_RELEASE);
    PoolRec *r = had ? e.buf : NULL;
    if (r) r->gone = 1;
    if (r && r->mstate == MS_ON) mirror_forget(r);
    if (r && r->kind == POOL_PHYS) {
        for (int i = 0; i < nphys; i++)
            if (phys_list[i] == r) { phys_list[i] = phys_list[--nphys]; break; }
        for (int i = 0; i < pool_index.n; i++) {   // virtual pages that still map it become unmapped
            PoolRec *v = pool_index.e[i].buf;
            if (v->kind != POOL_VIRT) continue;
            for (uint64_t k = 0; k < v->npages; k++)
                if (v->pt[k].phys == r) v->pt[k].phys = NULL;
        }
    }
    plat_mutex_unlock(&pool_lock);
    if (!r) return;
    // Texture lock is acquired only after releasing pool_lock. Descriptor lookup takes them in the other direction
    // (texture, then pool), just as normal image creation does. Imported aliases still alive preserve shared bytes.
    if (r->kind == POOL_IMPORT) vk_texture_descriptors_retire(r->lo, r->size, 0);
    else if (r->kind == POOL_PHYS) vk_texture_descriptors_retire(0, 0, r->storage_serial);
    if (r->smap) shadow_forget(r);
    if (r->staged) plat_dec32(&n_staged);
    if (r->kind == POOL_IMPORT) mem_thaw(r->lo, r->size);   // the storage goes back to the guest writable
    // Images cut from this range go first; a used buffer or memory waits until the GPU is done with it, since the
    // guest gets the storage back when this returns.
    vk_texture_range_gone(r->lo, r->size, r->alloc);
    if (r->used && r->kind != POOL_VIRT) {
        vk_upload_flush(1);
        vk_queue_lock();
        vkQueueWaitIdle(c->gfx_queue);
        vk_queue_unlock();
    }
    vk_mem_collect();
    plat_mutex_lock(&pool_lock);
    int held = r->held;
    r->orphan = 1;
    plat_mutex_unlock(&pool_lock);
    if (!held) pool_let_go(c, r);
}

// A mirrored pool's record and buffers outlive the submission being recorded, whose sync copies and write-backs may
// name them (the game frees a pool only once the GPU is done with it, but its CPU writes may still be queued).
static void pool_let_go(VkCtx *c, PoolRec *r) {
    if (r->mbuf) mirror_retiring(r), vk_completion_add(vk_sync_issued() + 1, mirror_retire, r);
    else destroy_rec(c, r);
}

// Requests were checked by the front end (nvn_api_core.c, MNG totk_vpool.c); apply them in order.
int vk_pool_map_virtual(pool_t *v, int n, const void *requests) {
    const nvn_mapping_t *rq = requests;
    plat_mutex_lock(&pool_lock);
    const pidx_ent *e = pidx_find(&pool_index, (uintptr_t)v->mem, 0);
    PoolRec *r = e && e->key == v ? e->buf : NULL;
    int ok = r && r->kind == POOL_VIRT;
    __atomic_add_fetch(&pool_gen, 1, __ATOMIC_RELEASE);
    for (int i = 0; ok && i < n; i++) {
        PoolRec *ph = rq[i].physical_pool ? phys_find((const pool_t *)(const void *)rq[i].physical_pool) : NULL;
        if (rq[i].physical_pool && !ph) {
            rt_log("vk: MapVirtual request %d names physical pool %p that has no Vulkan memory", i,
                   (const void *)rq[i].physical_pool);
            ok = 0;
            break;
        }
        uint64_t first = (uint64_t)rq[i].virtual_offset / NVN_VPOOL_PAGE, count = rq[i].size / NVN_VPOOL_PAGE;
        if (first + count > r->npages) { ok = 0; break; }
        for (uint64_t k = 0; k < count; k++)
            r->pt[first + k] = (VPage){ph, ph ? (uint64_t)rq[i].physical_offset + k * NVN_VPOOL_PAGE : 0};
    }
    plat_mutex_unlock(&pool_lock);
    if (!ok) rt_log("vk: MapVirtual on pool %p failed", (void *)v->mem);
    return ok;
}

// Per-thread copies of resolved import and physical pools that overlap no other index entry (so pidx_find picks them for
// any range inside), valid while pool_gen is unchanged: the replay resolves a few dozen pools thousands of times per
// frame (16 vertex streams and every buffer binding of each draw). Direct-mapped by the 4 KiB page of the address, so
// a hit is one compare however many pools a frame touches. TOTK_RESOLVE_CHECK=1 compares every hit with the locked
// lookup and stops on a difference.
static int rec_class(const PoolRec *r) {
    if (r->kind != POOL_IMPORT) return VK_MCLS_DEVICE;
    return r->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS ? VK_MCLS_HOST_NOACC
         : r->flags & NVN_MEMORY_POOL_FLAGS_CPU_CACHED ? VK_MCLS_HOST_CACHED : VK_MCLS_HOST_UNC;
}

// top: the address from which a pool imported in parts resolves to its next part (UINT64_MAX otherwise).
typedef struct { uint64_t gen, lo, hi, top, base, end; VkBuffer buf; VmaAllocation alloc; int cls; void *pool; } ResolveHit;
#define RHIT_SLOTS 512
static _Thread_local ResolveHit rhit[RHIT_SLOTS];

static ResolveHit *rhit_slot(uint64_t addr) { return &rhit[(addr >> 12 ^ addr >> 21) & (RHIT_SLOTS - 1)]; }

static int resolve_check_on(void) {
    static int on = -1;
    if (on < 0) {
        const char *e = cfg_get("TOTK_RESOLVE_CHECK");
        on = e && *e && strcmp(e, "0");
    }
    return on;
}

static int resolve_locked(uint64_t addr, uint64_t size, VkMemSpan *out);

int vk_mem_inspect(uint64_t addr, uint64_t size, VkMemInspect *out) {
    if (!out) return 0;
    memset(out, 0, sizeof *out);
    if (!addr || !size || addr > UINT64_MAX - size) return 0;
    int ok = 0;
    VkMemInspect result = {0};
    plat_mutex_lock_shared(&pool_lock);
    // Match bind_range's one-byte resolver candidate, then check the whole request against that same backing.
    const pidx_ent *e = pidx_find(&pool_index, addr, 1);
    const PoolRec *r = e ? e->buf : NULL;
    if (!r || !r->size || r->lo > UINT64_MAX - r->size || addr < r->lo) goto done;
    uint64_t rel = addr - r->lo;
    if (rel >= r->size || size > r->size - rel) goto done;
    uint64_t remaining = r->size - rel;
    result.pool_flags = r->flags;
    if (r->kind == POOL_IMPORT) {
        if ((!r->buf && !(r->staged && r->mbuf)) || addr < r->import_lo || addr + size > r->import_hi) goto done;
        result.pool_kind = VK_MEM_INSPECT_POOL_IMPORT;
        result.offset = addr - r->import_lo;
        result.avail = r->import_hi - addr;
        if (r->nx) {   // imported in parts (GitHub #94): the part vk_mem_resolve takes, as import_part picks it
            uint64_t k = result.offset / r->xstride, at, to;
            if (k >= r->nx) k = r->nx - 1;
            at = k * r->xstride, to = at + r->xlen;
            if (to < r->import_hi - r->import_lo) result.avail = r->import_lo + to - addr;
            result.offset -= at;
        }
        if (result.avail > remaining) result.avail = remaining;
        result.cls = rec_class(r);
        _Static_assert(MS_NONE == VK_MEM_INSPECT_MIRROR_NONE && MS_ON == VK_MEM_INSPECT_MIRROR_ON &&
                       MS_REFUSED == VK_MEM_INSPECT_MIRROR_REFUSED, "inspection mirror-state schema");
        result.mirror_state = r->mstate;
        result.mirror_present = r->mbuf != VK_NULL_HANDLE;
        result.shadow_storage = r->smap != NULL;
        result.storage_serial = r->storage_serial;
    } else if (r->kind == POOL_PHYS) {
        if (!r->buf) goto done;
        result.pool_kind = VK_MEM_INSPECT_POOL_PHYSICAL;
        result.offset = rel;
        result.avail = remaining;
        result.cls = VK_MCLS_DEVICE;
    } else if (r->kind == POOL_VIRT) {
        uint64_t k = rel / NVN_VPOOL_PAGE, in_page = rel % NVN_VPOOL_PAGE;
        uint64_t pages = r->size / NVN_VPOOL_PAGE;
        if (pages > r->npages) pages = r->npages;
        if (!r->pt || k >= pages) goto done;
        const PoolRec *ph = r->pt[k].phys;
        uint64_t start = r->pt[k].off;
        if (!ph || ph->kind != POOL_PHYS || !ph->buf || start % NVN_VPOOL_PAGE ||
            start > ph->size || NVN_VPOOL_PAGE > ph->size - start) goto done;
        uint64_t end = start + NVN_VPOOL_PAGE;
        for (uint64_t j = k + 1; j < pages && r->pt[j].phys == ph && r->pt[j].off == end; j++) {
            if (NVN_VPOOL_PAGE > ph->size - end) break;
            end += NVN_VPOOL_PAGE;
        }
        result.pool_kind = VK_MEM_INSPECT_POOL_VIRTUAL;
        result.offset = start + in_page;
        result.avail = end - result.offset;
        if (result.avail > remaining) result.avail = remaining;
        result.cls = VK_MCLS_DEVICE;
    } else {
        goto done;
    }
    if (result.avail < size) goto done;
    result.buffer_present = 1;
    *out = result;
    ok = 1;
done:
    plat_mutex_unlock_shared(&pool_lock);
    return ok;
}

int vk_mem_descriptor_key(uint64_t addr, uint64_t size, VkDescKey *out) {
    memset(out, 0, sizeof *out);
    if (!addr || !size || addr > UINT64_MAX - size) return 0;
    int ok = 0;
    plat_mutex_lock_shared(&pool_lock);
    const pidx_ent *e = pidx_find(&pool_index, addr, size);
    const PoolRec *r = e ? e->buf : NULL;
    if (r && r->kind == POOL_IMPORT) {
        *out = (VkDescKey){0, addr};
        ok = 1;
    } else if (r && r->kind == POOL_PHYS) {
        *out = (VkDescKey){r->storage_serial, addr - r->lo};
        ok = 1;
    } else if (r && r->kind == POOL_VIRT) {
        uint64_t rel = addr - r->lo, k = rel / NVN_VPOOL_PAGE;
        const PoolRec *ph = k < r->npages ? r->pt[k].phys : NULL;
        if (ph) {
            uint64_t off = r->pt[k].off + rel % NVN_VPOOL_PAGE;
            uint64_t end = r->pt[k].off + NVN_VPOOL_PAGE;
            for (uint64_t j = k + 1; end - off < size && j < r->npages && r->pt[j].phys == ph &&
                 r->pt[j].off == end; j++) end += NVN_VPOOL_PAGE;
            if (end - off >= size && off <= ph->size && size <= ph->size - off) {
                *out = (VkDescKey){ph->storage_serial, off};
                ok = 1;
            }
        }
    }
    plat_mutex_unlock_shared(&pool_lock);
    return ok;
}

int vk_mem_resolve(uint64_t addr, uint64_t size, VkMemSpan *out) {
    memset(out, 0, sizeof *out);
    uint64_t g = __atomic_load_n(&pool_gen, __ATOMIC_ACQUIRE), end = addr + size;
    const ResolveHit *h = rhit_slot(addr);
    if (end >= addr && h->gen == g && addr >= h->lo && end <= h->hi && addr < h->top) {
        out->buffer = h->buf;
        out->offset = addr - h->base;
        out->avail = h->end - addr;
        out->alloc = h->alloc;
        out->cls = h->cls;
        out->pool = h->pool;
        if (h->alloc) out->alloc_offset = out->offset;
        if (shadow_any && h->pool && ((PoolRec *)h->pool)->smap && !((PoolRec *)h->pool)->stouched) shadow_touch(h->pool);
        if (resolve_check_on()) {
            VkMemSpan s;
            if (!resolve_locked(addr, size, &s) || memcmp(&s, out, sizeof s))
                rt_fatal("vk: resolve cache of 0x%llx differs from the pool index", (unsigned long long)addr);
        }
        return 1;
    }
    return resolve_locked(addr, size, out);
}

// The pool index lookup under the lock; a non-overlapped import or physical pool goes into the address's cache slot.
static int resolve_locked(uint64_t addr, uint64_t size, VkMemSpan *out) {
    memset(out, 0, sizeof *out);
    plat_mutex_lock_shared(&pool_lock);
    const pidx_ent *e = pidx_find(&pool_index, (uintptr_t)addr, size);
    PoolRec *r = e ? e->buf : NULL;
    int ok = 0;
    if (r && (r->kind == POOL_IMPORT ? r->buf != VK_NULL_HANDLE || r->staged : r->kind == POOL_PHYS)) {
        int i = (int)(e - pool_index.e);
        if ((i == 0 || pool_index.maxhi[i - 1] <= e->lo) && (i + 1 == pool_index.n || pool_index.e[i + 1].lo >= e->hi)) {
            ResolveHit *h = rhit_slot(addr);
            h->gen = __atomic_load_n(&pool_gen, __ATOMIC_RELAXED);   // stable: changed only under the exclusive lock
            h->lo = e->lo, h->hi = e->hi, h->top = UINT64_MAX, h->buf = r->buf, h->cls = rec_class(r);
            if (r->kind == POOL_IMPORT) h->base = r->import_lo, h->end = r->import_hi, h->alloc = NULL, h->pool = r;
            else h->base = r->lo, h->end = r->lo + r->size, h->alloc = r->alloc, h->pool = NULL;
            if (r->kind == POOL_IMPORT && r->nx) {   // imported in parts: the part of addr, while addr picks it
                uint32_t k = import_part(r, addr - r->import_lo);
                uint64_t at = r->import_lo + (uint64_t)k * r->xstride, to = r->import_lo + import_part_end(r, k);
                h->buf = r->xbuf[k], h->base = at, h->end = to;
                if (h->lo < at) h->lo = at;
                if (h->hi > to) h->hi = to;
                if (k + 1 < r->nx) h->top = at + r->xstride;
            }
        }
    }
    if (r && r->kind == POOL_IMPORT && (r->buf || r->staged)) {   // staged: no buffer of its own (VK_MEM_USE / PICK)
        uint64_t off = addr - r->import_lo;
        uint32_t k = import_part(r, off);
        uint64_t at = r->nx ? (uint64_t)k * r->xstride : 0, to = import_part_end(r, k);
        out->cls = rec_class(r);
        out->pool = r;
        out->buffer = r->nx ? r->xbuf[k] : r->buf;
        out->offset = off - at;
        out->avail = to - off;
        if (r->smap && !r->stouched) shadow_touch(r);
        ok = 1;
        // A pool imported in parts: an access its part cannot hold (longer than what two parts share: IMPORT_OVERLAP, or
        // half the device's largest allocation) has no buffer, as an unbacked address (GitHub #94).
        if (out->avail < size) {
            static volatile int32_t told;
            if (plat_inc32(&told) <= 4)
                rt_log("vk: an access of %#llx bytes at %#llx crosses the end of part %u of pool %#llx's import",
                       (unsigned long long)size, (unsigned long long)addr, k, (unsigned long long)r->lo);
            ok = 0;
        }
    } else if (r && r->kind == POOL_PHYS) {
        out->buffer = r->buf;
        out->offset = out->alloc_offset = addr - r->lo;
        out->avail = r->size - out->offset;
        out->alloc = r->alloc;
        out->cls = VK_MCLS_DEVICE;
        ok = 1;
    } else if (r && r->kind == POOL_VIRT) {
        uint64_t rel = addr - r->lo, k = rel / NVN_VPOOL_PAGE;
        if (k < r->npages && r->pt[k].phys) {
            PoolRec *ph = r->pt[k].phys;
            uint64_t off = r->pt[k].off + rel % NVN_VPOOL_PAGE, end = r->pt[k].off + NVN_VPOOL_PAGE;
            for (uint64_t j = k + 1; j < r->npages && r->pt[j].phys == ph && r->pt[j].off == end; j++) end += NVN_VPOOL_PAGE;
            out->buffer = ph->buf;
            out->offset = out->alloc_offset = off;
            out->avail = end - off;
            out->alloc = ph->alloc;
            out->cls = VK_MCLS_DEVICE;
            ok = out->avail >= size;
            if (ok && !ph->used) plat_xchg32(&ph->used, 1);   // read first: the flag is only ever set
        }
    }
    if (ok && !r->used) plat_xchg32(&r->used, 1);
    plat_mutex_unlock_shared(&pool_lock);
    if (!ok) memset(out, 0, sizeof *out);
    return ok;
}

uint64_t vk_mem_gen(void) {
    return __atomic_load_n(&pool_gen, __ATOMIC_ACQUIRE) + __atomic_load_n(&mirror_gen, __ATOMIC_ACQUIRE);
}

uint64_t vk_mem_pool_gen(void) { return __atomic_load_n(&pool_gen, __ATOMIC_ACQUIRE); }

int vk_mem_class_of(uint64_t addr) {
    VkMemSpan m;
    return vk_mem_resolve(addr, 1, &m) ? m.cls : VK_MCLS_NONE;
}

// ---------------------------------------------------------------- census
static volatile int64_t traffic[VK_MCLS_N][VK_MUSE_N];

// Every caller is the replay (vk_exec*, under vk_sync_submit's lock), about ten adds per draw: one writer at a time, so
// a plain add, not a locked one. An add racing the census's reset may be lost.
void vk_mem_count(int cls, int use, uint64_t bytes) {
    if ((unsigned)cls < VK_MCLS_N && (unsigned)use < VK_MUSE_N)
        __atomic_store_n(&traffic[cls][use], __atomic_load_n(&traffic[cls][use], __ATOMIC_RELAXED) + (int64_t)bytes,
                         __ATOMIC_RELAXED);
}

static void flag_names(uint32_t f, char *buf, size_t n) {
    static const char *const names[] = {"CPU_NO_ACCESS", "CPU_UNCACHED", "CPU_CACHED", "GPU_NO_ACCESS", "GPU_UNCACHED",
                                        "GPU_CACHED", "SHADER_CODE", "COMPRESSIBLE", "PHYSICAL", "VIRTUAL"};
    size_t k = 0;
    buf[0] = 0;
    for (int i = 0; i < 10; i++)
        if (f >> i & 1) k += (size_t)snprintf(buf + k, k < n ? n - k : 0, "%s%s", k ? "|" : "", names[i]);
    if (!k) snprintf(buf, n, "none");
}

// One line per (kind, flags) group of the live pools, then the bytes the replay bound or copied per frame by pool
// class since the previous census (the first one: since frame 1200). Logged at frame 1800 (in the world from the
// run-game saves), at frame 600, and with TOTK_TRACE=perf every 1800 frames.
static void dirty_frame(uint64_t frame);

static void mirror_log(uint64_t frame);
static void shadow_log(uint64_t frame);
static void staged_log(uint64_t frame);
static int dead_pending(void);

static void vram_log(uint64_t frame);
static void hot_window(int clear);

void vk_mem_census(uint64_t frame) {
    static uint64_t window_start;
    if (frame == 300 && plat_mem_watch() == PLAT_WATCH_OLD)   // the player would think the game slow, not the system old
        menu_notice(UI_MENU_OLD_KERNEL, UI_MENU_OLD_KERNEL_DO, 12);
    if ((rt_trace & RT_TRACE_PERF) && frame % 600 == 0) vram_log(frame);
    if ((rt_trace & RT_TRACE_MEM) && !vk_mirror_on) dirty_frame(frame);
    // Averages since the last line, so every 600 frames with perf as the VRAM lines: every 60 they were a quarter of
    // a player's log (GitHub #43).
    if ((rt_trace & RT_TRACE_PERF) ? frame % 600 == 0 : frame == 600 || frame == 1800)
        mirror_log(frame), shadow_log(frame), staged_log(frame);   // mirror_log also logs the write-watch line
    if (frame == 1200) {   // loading is over: the first window starts here
        for (int c = 0; c < VK_MCLS_N; c++)
            for (int u = 0; u < VK_MUSE_N; u++) plat_xchg64(&traffic[c][u], 0);
        window_start = frame;
        hot_window(1);
        return;
    }
    // Frame 600 as well: runs on slow machines end before 1800.
    if (frame != 600 && (frame % 1800 || !(frame == 1800 || (rt_trace & RT_TRACE_PERF)))) return;
    typedef struct { int kind; uint32_t flags; uint64_t n, bytes; } Group;
    Group g[64];
    int ng = 0;
    uint64_t total[4] = {0}, count[4] = {0};
    plat_mutex_lock_shared(&pool_lock);
    for (int i = 0; i < pool_index.n; i++) {
        const PoolRec *r = pool_index.e[i].buf;
        int j = 0;
        while (j < ng && (g[j].kind != r->kind || g[j].flags != r->flags)) j++;
        if (j == ng && ng < 64) g[ng++] = (Group){r->kind, r->flags, 0, 0};
        if (j < ng) g[j].n++, g[j].bytes += r->size;
        total[r->kind] += r->size, count[r->kind]++;
    }
    plat_mutex_unlock_shared(&pool_lock);
    rt_log("mem: census at frame %llu: import %llu pools %.1f MiB (%d without a GPU buffer), physical %llu pools %.1f MiB, "
           "virtual %llu pools %.1f MiB of address space",
           (unsigned long long)frame, (unsigned long long)count[POOL_IMPORT], total[POOL_IMPORT] / 1048576.0,
           n_import_failures, (unsigned long long)count[POOL_PHYS], total[POOL_PHYS] / 1048576.0,
           (unsigned long long)count[POOL_VIRT], total[POOL_VIRT] / 1048576.0);
    static const char *const kinds[] = {"", "import", "physical", "virtual"};
    for (int j = 0; j < ng; j++) {
        char f[160];
        flag_names(g[j].flags, f, sizeof f);
        rt_log("mem:   %s %#x %s: %llu pools, %.1f MiB", kinds[g[j].kind], g[j].flags, f, (unsigned long long)g[j].n,
               g[j].bytes / 1048576.0);
    }
    uint64_t frames = window_start && frame > window_start ? frame - window_start : frame;
    static const char *const cls[] = {"", "host CPU_NO_ACCESS", "host CPU_UNCACHED", "host CPU_CACHED", "device", "scratch"};
    rt_log("mem: traffic per frame over %llu frames, MiB (bound ranges, not bytes read): class: vertex index uniform "
           "storage indirect copy-src gpu-write cpu-read", (unsigned long long)frames);
    for (int c = 1; c < VK_MCLS_N; c++) {
        double v[VK_MUSE_N];
        for (int u = 0; u < VK_MUSE_N; u++) v[u] = plat_xchg64(&traffic[c][u], 0) / 1048576.0 / (double)(frames ? frames : 1);
        rt_log("mem:   %s: %.2f %.2f %.2f %.2f %.3f %.2f %.2f %.3f", cls[c], v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]);
    }
    int live;
    uint64_t made, gone;
    nvn_buffer_stats(&live, &made, &gone);
    rt_log("mem: NVN buffers: %d live, %llu made and %llu finalized so far", live, (unsigned long long)made,
           (unsigned long long)gone);
    hot_window(0);
    window_start = frame;
}

// <MiB>@<frame> of a test switch, in bytes: UINT64_MAX before that frame and without the switch.
uint64_t vk_mem_test_limit(const char *name) {
    const char *e = cfg_get(name);
    unsigned long long mb, frame = 0;
    if (!e || sscanf(e, "%llu@%llu", &mb, &frame) < 1 || __atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED) < frame)
        return UINT64_MAX;
    return (uint64_t)mb << 20;
}

int vk_mem_vram(uint64_t *used, uint64_t *budget, int *exact) {
    VkCtx *c = vk_ctx();
    *used = *budget = 0, *exact = 0;
    if (!c) return 0;
    const VkPhysicalDeviceMemoryProperties *mp = &c->mem_props;
    if (c->has_memory_budget) {
        VkPhysicalDeviceMemoryBudgetPropertiesEXT b = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT};
        VkPhysicalDeviceMemoryProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2, .pNext = &b};
        vkGetPhysicalDeviceMemoryProperties2(c->phys, &p2);
        for (uint32_t h = 0; h < p2.memoryProperties.memoryHeapCount && h < VK_MAX_MEMORY_HEAPS; h++)
            if (p2.memoryProperties.memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)
                *used += b.heapUsage[h], *budget += b.heapBudget[h];
        *exact = 1;
        // TOTK_VRAM_BUDGET=<MiB>@<frame> (a test switch): from that frame on the budget is that much at most and no less
        // than what is in use, as an RX 6750 XT's driver reported it beside a whole mirror (GitHub #71).
        uint64_t most = vk_mem_test_limit("TOTK_VRAM_BUDGET");
        if (most < *budget) *budget = most > *used ? most : *used;
        return *budget != 0;
    }
    VmaBudget vb[VK_MAX_MEMORY_HEAPS];
    vmaGetHeapBudgets(c->vma, vb);
    for (uint32_t h = 0; h < mp->memoryHeapCount && h < VK_MAX_MEMORY_HEAPS; h++)
        if (mp->memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)
            *used += vb[h].statistics.blockBytes, *budget += mp->memoryHeaps[h].size;
    return *budget != 0;
}

// ---------------------------------------------------------------- page write generations
// Two-level table over the guest address space (below 2^39): 256 MiB chunks of 65,536 page generations, allocated
// when a page of the chunk is first stamped. 0 = never stamped.
#define GEN_CHUNK_SHIFT 28
#define GEN_PAGE_SHIFT 12
#define GEN_CHUNKS (RT_ADDRESS_LIMIT >> GEN_CHUNK_SHIFT)
#define GEN_PER_CHUNK (1u << (GEN_CHUNK_SHIFT - GEN_PAGE_SHIFT))
static uint32_t *gen_chunk[GEN_CHUNKS];
static uint32_t gen_now;                 // last generation handed out
static PlatMutex gen_lock = PLAT_MUTEX_INIT;
static uint64_t gen_pages[1024];
// The newest generation stamped on any page of each 2 MiB region (the write-watch snapshot regions below): the mirror
// sync skips regions with nothing newer than its pool's mirror.
#define REG_SHIFT 21
static uint32_t reg_max[RT_ADDRESS_LIMIT >> REG_SHIFT];
// The same for the ranges the GPU wrote in a staged mirror, for who asks whether memory changed (vk_mem_changed: the
// texture cache). Its mirror has those bytes, so the syncs do not look here, and guest memory may have had the same ones
// before: a texture rendered at that address and not written back is out of date all the same.
static uint32_t *told_chunk[GEN_CHUNKS];
static uint32_t told_max[RT_ADDRESS_LIMIT >> REG_SHIFT];

// Every write-watch query of the generation table (gen_lock held exclusively): calls, bytes and time since the last
// mirror summary, all consumers together; the queries that found written pages (they also flush TLBs) apart.
static uint64_t ww_calls, ww_bytes, ww_ticks, ww_dirty_calls, ww_dirty_ticks, ww_pages;

static uint64_t ww_query(uint64_t addr, uint64_t size) {
    uint64_t t0 = qpc();
    uint64_t n = mem_written_pages(addr, size, gen_pages, sizeof gen_pages / sizeof *gen_pages);
    uint64_t dt = qpc() - t0;
    ww_ticks += dt, ww_calls++, ww_bytes += size;
    if (n && n != UINT64_MAX) ww_dirty_calls++, ww_dirty_ticks += dt, ww_pages += n;
    return n;
}

// Frozen regions: a 2 MiB region whose pages nothing wrote for freeze_idle submissions is made read-only
// (memory.c mem_freeze), and write-watch queries skip it until a write or a file read thaws it. Most of the pool memory
// the mirror and the texture checks cover is static (meshes, textures), and a query costs about 1 us per MiB (4-5 on an
// 8th-gen i7), so this keeps the queries to the regions the CPU writes. The region need not lie wholly in pools: NVN
// pools are small and not 2 MiB aligned, so most regions also hold other guest memory, and a rule that refused those
// left 340 of 436 queried MiB a frame unfrozen in town although nothing had written them for 300 submissions. The
// other memory is safe to freeze for the same reason pools are: the only kernel writes into guest memory are file
// reads, which thaw their buffer first (fs_host.c, romfs.c), and every user-mode write faults and thaws.
#define FREEZE_PER_SUB 32
static int freeze_idle;                       // 0: off
static uint32_t ww_ep = 1;                    // gen_lock: the submission being recorded (vk_mem_mirror_begin)
static uint32_t reg_last[RT_ADDRESS_LIMIT >> REG_SHIFT];    // gen_lock: ww_ep of the region's last stamp
static uint32_t reg_tried[RT_ADDRESS_LIMIT >> REG_SHIFT];   // gen_lock: ww_ep of its last freeze candidacy
static uint32_t *fcand;                       // gen_lock: regions to try at the next freeze pass
static int nfcand, cfcand;
static uint64_t n_frz_refused;                // gen_lock: candidates mem_freeze refused

// A pool is imported although its pages are watched (import_last). On Linux the kernel gives a driver no write access to a
// page that is read-only, as a frozen region's are: a submission that needs it would be refused.
static void freeze_off(void) {
#ifndef _WIN32
    plat_mutex_lock(&gen_lock);
    freeze_idle = 0;
    plat_mutex_unlock(&gen_lock);
#endif
}

static uint32_t *slot_in(uint32_t **chunks, uint64_t page_addr, int create) {
    uint64_t ci = page_addr >> GEN_CHUNK_SHIFT;
    if (ci >= GEN_CHUNKS) return NULL;
    if (!chunks[ci]) {
        if (!create) return NULL;
        chunks[ci] = calloc(GEN_PER_CHUNK, sizeof(uint32_t));
        if (!chunks[ci]) rt_fatal("vk: out of memory for page generations");
    }
    return &chunks[ci][(page_addr >> GEN_PAGE_SHIFT) & (GEN_PER_CHUNK - 1)];
}

static uint32_t *gen_slot(uint64_t page_addr, int create) { return slot_in(gen_chunk, page_addr, create); }

static int page_newer(uint64_t page_addr, uint32_t since) {   // written by the CPU or by the GPU after since
    const uint32_t *s = gen_slot(page_addr, 0), *t = slot_in(told_chunk, page_addr, 0);
    return (s && *s > since) || (t && *t > since);
}

// gen_lock held exclusively; g is the newest generation handed out.
static void stamp_page(uint64_t a, uint32_t g) {
    uint32_t *s = gen_slot(a, 1);
    if (!s) return;
    *s = g;
    reg_max[a >> REG_SHIFT] = g;
    reg_last[a >> REG_SHIFT] = ww_ep;
}

static void stamp_range(uint64_t lo, uint64_t hi, uint32_t g) {
    for (uint64_t a = lo; a < hi; a += 1ull << GEN_PAGE_SHIFT) stamp_page(a, g);
}

void vk_guest_written(uint64_t addr, uint64_t size) {
    if (!size || nvn_gpu_only(addr)) return;
    uint64_t lo = addr & ~0xfffull, hi = (addr + size + 0xfff) & ~0xfffull;
    plat_mutex_lock(&gen_lock);
    stamp_range(lo, hi, ++gen_now);
    plat_mutex_unlock(&gen_lock);
}

static void gpu_told(uint64_t addr, uint64_t size) {
    if (nvn_gpu_only(addr)) return;
    plat_mutex_lock(&gen_lock);
    uint32_t g = ++gen_now;
    for (uint64_t a = addr & ~0xfffull; a < addr + size; a += 1ull << GEN_PAGE_SHIFT) {
        uint32_t *s = slot_in(told_chunk, a, 1);
        if (s) *s = g, told_max[a >> REG_SHIFT] = g;
    }
    plat_mutex_unlock(&gen_lock);
}

int vk_mem_changed(uint64_t addr, uint64_t size, uint32_t since, uint32_t *now) {
    if (!size) { *now = since; return 0; }
    uint64_t lo = addr & ~0xfffull, hi = (addr + size + 0xfff) & ~0xfffull;
    plat_mutex_lock(&gen_lock);
    uint32_t g = ++gen_now;
    int tracked = 1, frozen = 1;
    for (uint64_t a = lo & ~((1ull << REG_SHIFT) - 1); a < hi && frozen; a += 1ull << REG_SHIFT) frozen = mem_frozen(a);
    while (!frozen) {
        uint64_t n = ww_query(lo, hi - lo);
        if (n == UINT64_MAX) { tracked = 0; break; }
        for (uint64_t k = 0; k < n; k++) stamp_page(gen_pages[k], g);
        if (n < sizeof gen_pages / sizeof *gen_pages) break;   // a full answer may have left pages for the next call
    }
    int changed = 0;
    for (uint64_t a = lo; tracked && a < hi && !changed; a += 1ull << GEN_PAGE_SHIFT) changed = page_newer(a, since);
    plat_mutex_unlock(&gen_lock);
    *now = g;
    return tracked ? changed : -1;
}

// Write-watch snapshots per submission: the guest address space in 2 MiB regions, each queried at most once per epoch
// (a guest submission), at the first check that covers it. A query costs about 1.3 us plus 0.55 us per MiB, so one per
// region instead of one per texture. The snapshot only adds observations to the generation table: a page written
// before it carries a generation newer than any check before it, and a page written after it keeps its OS bit until
// the next query over it (at the latest the next epoch's snapshot).
#define SNAP_SHIFT 21
#define SNAP_REGIONS (RT_ADDRESS_LIMIT >> SNAP_SHIFT)
static uint32_t snap_at[SNAP_REGIONS];      // epoch of the region's last snapshot; 0 never
static uint8_t snap_untracked[SNAP_REGIONS];
static uint64_t n_snap_checks, n_snap_calls, n_snap_untracked;

// gen_lock held exclusively. Queries the regions r0..r1 that were not snapped in epoch, one query per run of them;
// returns the number of queries.
static uint64_t snap_regions(uint64_t r0, uint64_t r1, uint32_t epoch) {
    uint32_t g = 0;
    uint64_t calls = 0;
    for (uint64_t r = r0; r <= r1;) {
        if (snap_at[r] == epoch) { r++; continue; }
        if (mem_frozen(r << SNAP_SHIFT)) {   // nothing in it changed since its freeze
            snap_at[r] = epoch, snap_untracked[r] = 0;
            r++;
            continue;
        }
        uint64_t k = r;   // one query over a run of regions not seen in this epoch
        while (k + 1 <= r1 && snap_at[k + 1] != epoch && !mem_frozen((k + 1) << SNAP_SHIFT)) k++;
        uint64_t a = r << SNAP_SHIFT, b = (k + 1) << SNAP_SHIFT;
        int tracked = 1;
        if (!g) g = ++gen_now;
        for (;;) {
            uint64_t n = ww_query(a, b - a);
            if (n == UINT64_MAX) { tracked = 0; break; }
            for (uint64_t j = 0; j < n; j++) stamp_page(gen_pages[j], g);
            if (n < sizeof gen_pages / sizeof *gen_pages) break;
        }
        calls++;
        for (uint64_t j = r; j <= k; j++) {
            snap_at[j] = epoch, snap_untracked[j] = (uint8_t)!tracked;
            if (tracked && freeze_idle && ww_ep - reg_last[j] >= (uint32_t)freeze_idle &&
                ww_ep - reg_tried[j] >= (uint32_t)freeze_idle) {
                reg_tried[j] = ww_ep;
                if (nfcand == cfcand) grow((void **)&fcand, &cfcand, sizeof *fcand);
                fcand[nfcand++] = (uint32_t)j;
            }
        }
        r = k + 1;
    }
    return calls;
}

int vk_mem_changed_snap(uint64_t addr, uint64_t size, uint32_t since, uint32_t epoch, uint32_t *now) {
    if (!size) { *now = since; return 0; }
    uint64_t lo = addr & ~0xfffull, hi = (addr + size + 0xfff) & ~0xfffull;
    uint64_t r0 = lo >> SNAP_SHIFT, r1 = (hi - 1) >> SNAP_SHIFT;
    if (!epoch || r1 >= SNAP_REGIONS) return vk_mem_changed(addr, size, since, now);
    int excl = 0;
    plat_mutex_lock_shared(&gen_lock);
    for (uint64_t r = r0; r <= r1; r++)
        if (snap_at[r] != epoch) { excl = 1; break; }
    if (excl) {
        plat_mutex_unlock_shared(&gen_lock);
        plat_mutex_lock(&gen_lock);
        n_snap_calls += snap_regions(r0, r1, epoch);
    }
    int untracked = 0, changed = 0;
    for (uint64_t r = r0; r <= r1; r++) untracked |= snap_untracked[r];
    // Pages only in regions stamped after since (reg_max; REG_SHIFT is SNAP_SHIFT): an unchanged texture of 4 MiB was
    // 1,024 page reads, at about 1,100 texture checks a frame.
    for (uint64_t r = r0; !untracked && r <= r1 && !changed; r++) {
        if (reg_max[r] <= since && told_max[r] <= since) continue;
        uint64_t a = r << REG_SHIFT > lo ? r << REG_SHIFT : lo, b = (r + 1) << REG_SHIFT < hi ? (r + 1) << REG_SHIFT : hi;
        for (; a < b && !changed; a += 1ull << GEN_PAGE_SHIFT) changed = page_newer(a, since);
    }
    *now = gen_now;   // every observation so far is in the table
    __atomic_add_fetch(&n_snap_checks, 1, __ATOMIC_RELAXED);
    if (untracked) __atomic_add_fetch(&n_snap_untracked, 1, __ATOMIC_RELAXED);
    if (excl) plat_mutex_unlock(&gen_lock);
    else plat_mutex_unlock_shared(&gen_lock);
    return untracked ? -1 : changed;
}

// Which pages of [addr, addr + size) were written after generation since, as spans of bytes from addr, by what the last
// vk_mem_changed_snap over the range observed (call it first: it makes the snapshot). Spans less than four pages apart are
// one. How many, 0 for none; -1 when the range is not tracked or has more than max.
int vk_mem_changed_spans(uint64_t addr, uint64_t size, uint32_t since, TexSpan *out, int max) {
    uint64_t lo = addr & ~0xfffull, hi = (addr + size + 0xfff) & ~0xfffull, near = 4ull << GEN_PAGE_SHIFT;
    if (!size || (hi - 1) >> SNAP_SHIFT >= SNAP_REGIONS) return size ? -1 : 0;
    int n = 0;
    plat_mutex_lock_shared(&gen_lock);
    for (uint64_t r = lo >> SNAP_SHIFT; n >= 0 && r <= (hi - 1) >> SNAP_SHIFT; r++) {
        if (snap_untracked[r]) { n = -1; break; }
        if (reg_max[r] <= since && told_max[r] <= since) continue;
        uint64_t a = r << REG_SHIFT > lo ? r << REG_SHIFT : lo, b = (r + 1) << REG_SHIFT < hi ? (r + 1) << REG_SHIFT : hi;
        for (; a < b; a += 1ull << GEN_PAGE_SHIFT) {
            if (!page_newer(a, since)) continue;
            uint64_t s = a > addr ? a - addr : 0, e = a + (1ull << GEN_PAGE_SHIFT) - addr;
            if (e > size) e = size;
            if (n && s <= out[n - 1].hi + near) out[n - 1].hi = e;
            else if (n == max) { n = -1; break; }
            else out[n++] = (TexSpan){s, e};
        }
    }
    plat_mutex_unlock_shared(&gen_lock);
    return n;
}

void vk_mem_snap_stats(uint64_t *checks, uint64_t *calls, uint64_t *untracked) {
    *checks = __atomic_exchange_n(&n_snap_checks, 0, __ATOMIC_RELAXED);
    *calls = __atomic_exchange_n(&n_snap_calls, 0, __ATOMIC_RELAXED);
    *untracked = __atomic_exchange_n(&n_snap_untracked, 0, __ATOMIC_RELAXED);
}

// ---------------------------------------------------------------- dirty census (TOTK_TRACE=...,mem)
// What a device-local mirror of the buffer-bound pools would upload. The replay notes every
// imported pool it binds as a vertex, index, uniform, storage or indirect buffer (vk_mem_bound_note). At the start of
// each submit one write-watch query per run of such pools stamps the pages written since with a new generation, in the
// shared generation table (no second consumer of the OS bits: texture checks see the stamps), and the pages of those
// pools are counted:
// - eager: pages stamped after the previous submit's scan, in every buffer-bound pool (upload at every submit);
// - lazy: pages stamped after the pool's previous count, in pools the previous submit bound (upload when bound);
// - first use: the size of a pool the first time it is bound (a mirror copies the whole pool then).
// Classes: CPU_CACHED, CPU_UNCACHED, other (CPU_NO_ACCESS). Logged as `mem: dirty` for the 60 frames before every 600th
// (every 60 frames, it filled a player's log: GitHub #43).
#define DIRTY_UNSYNCED UINT32_MAX
#define DIRTY_GAP 0x100000ull   // pools closer than this share one query (the gap's pages are stamped too)
#define DIRTY_WIN 60
enum { DC_CACHED, DC_UNC, DC_OTHER, DC_N };
typedef struct {
    uint64_t eager[DC_N], lazy[DC_N], first[DC_N];
    uint64_t submits, queries, scan_ns, sub_max, frames;
} DirtyAcc;
static uint32_t dirty_sub = 1, dirty_gen;   // submit lock: the current submit number, generation of the last scan
static uint64_t first_pending[DC_N], ever_n[DC_N], ever_bytes[DC_N];   // submit lock
static PoolRec **dlist;                     // submit lock: the buffer-bound pools of a scan
static int dcap;
static PlatMutex dirty_lock = PLAT_MUTEX_INIT;   // everything below
static DirtyAcc dfr, dwin;                  // this frame, this window
static uint32_t dwin_kib[DIRTY_WIN][DC_N];  // eager KiB of each frame of the window
static uint64_t live_n[DC_N], live_bytes[DC_N], live_untracked, ever_snap_n[DC_N], ever_snap_bytes[DC_N];

static int dc_class(const PoolRec *r) {
    int c = rec_class(r);
    return c == VK_MCLS_HOST_CACHED ? DC_CACHED : c == VK_MCLS_HOST_UNC ? DC_UNC : DC_OTHER;
}

// ---------------------------------------------------------------- hot set (TOTK_TRACE=...,mem)
// Which parts of the large imported pools the replay binds (GitHub #74: a 4.6 GB pool whose whole mirror cannot fit
// a 6 GB card's budget; a mirror of the parts that are bound might). vk_mem_bound_note marks the 64 KiB pages of every
// bound range of an imported pool of HOT_MIN or more; vk_mem_census logs, with its traffic lines: the pages bound in
// the window (the first one starts at frame 1200, loading over), those bound since the first note, those first bound
// in the window, and the runs (stretches of adjacent pages) of the window's set. Bound ranges, not bytes read: a
// binding may read less than its range. A descriptor build the replay reuses from its cache (and a vertex binding the
// same as the draw before's) adds no note, so a window can miss pages a reused build reads; the set since the first
// note has them. hot_lock: notes come from the replay, the census from the present path.
#define HOT_PAGE 0x10000ull
#define HOT_MIN (64ull << 20)
#define HOT_POOLS 32
typedef struct { uint64_t serial, size, npages, *win, *ever; uint32_t idle; } HotPool;
static HotPool hot[HOT_POOLS];
static int nhot;
static PlatMutex hot_lock = PLAT_MUTEX_INIT;

static void hot_note(const PoolRec *r, uint64_t offset, uint64_t bytes) {
    if (r->kind != POOL_IMPORT || r->import_hi - r->import_lo < HOT_MIN) return;
    uint64_t size = r->import_hi - r->import_lo;
    if (offset >= size) return;
    if (!bytes) bytes = 1;   // a length only the GPU knows (an indirect draw's indices): the page of its start
    if (bytes > size - offset) bytes = size - offset;
    plat_mutex_lock(&hot_lock);
    HotPool *h = NULL;
    for (int i = 0; i < nhot && !h; i++)
        if (hot[i].serial == r->storage_serial) h = &hot[i];
    if (!h && nhot < HOT_POOLS) {
        uint64_t np = (size + HOT_PAGE - 1) / HOT_PAGE, words = (np + 63) / 64;
        uint64_t *w = calloc(words, 8), *e = calloc(words, 8);
        if (w && e) h = &hot[nhot++], *h = (HotPool){r->storage_serial, size, np, w, e, 0};
        else free(w), free(e);
    }
    if (h)
        for (uint64_t p = offset / HOT_PAGE, last = (offset + bytes - 1) / HOT_PAGE; p <= last; p++)
            h->win[p >> 6] |= 1ull << (p & 63);
    plat_mutex_unlock(&hot_lock);
}

// clear: frame 1200, the window starts again (loading is over); otherwise logs and starts a new window. A pool with no note in three
// windows in a row is dropped (finalized, or no longer bound).
static void hot_window(int clear) {
    if (!(rt_trace & RT_TRACE_MEM)) return;   // no notes without it (VK_MEM_BOUND)
    plat_mutex_lock(&hot_lock);
    uint64_t all_size = 0, all_win = 0, all_ever = 0;
    int logged = 0;
    for (int i = 0; i < nhot; i++) {
        HotPool *h = &hot[i];
        uint64_t words = (h->npages + 63) / 64, win = 0, fresh = 0, ever = 0, runs = 0;
        if (clear) {
            for (uint64_t k = 0; k < words; k++) h->ever[k] |= h->win[k];
            memset(h->win, 0, words * 8);
            continue;
        }
        for (uint64_t k = 0; k < words; k++) {
            win += (uint64_t)__builtin_popcountll(h->win[k]);
            fresh += (uint64_t)__builtin_popcountll(h->win[k] & ~h->ever[k]);
            h->ever[k] |= h->win[k];
            ever += (uint64_t)__builtin_popcountll(h->ever[k]);
            // runs: each set bit whose lower neighbour is clear starts one
            uint64_t below = h->win[k] << 1 | (k && h->win[k - 1] >> 63);
            runs += (uint64_t)__builtin_popcountll(h->win[k] & ~below);
        }
        double M = 1048576.0 / (double)HOT_PAGE;
        rt_log("mem: hot pool %d: %.0f MiB; bound in this window %.1f MiB in %llu runs, since the first note %.1f MiB, "
               "first bound in this window %.1f MiB (64 KiB pages of bound ranges, not bytes read)", i,
               h->size / 1048576.0, win / M, (unsigned long long)runs, ever / M, fresh / M);
        all_size += h->size, all_win += win, all_ever += ever, logged++;
        memset(h->win, 0, words * 8);
        h->idle = win ? 0 : h->idle + 1;
    }
    if (logged)
        rt_log("mem: hot set of %d imported pools of %llu MiB or more (%.0f MiB): bound in this window %.1f MiB, since "
               "the first note %.1f MiB", logged, (unsigned long long)(HOT_MIN >> 20), all_size / 1048576.0,
               all_win * (double)HOT_PAGE / 1048576.0, all_ever * (double)HOT_PAGE / 1048576.0);
    int n = 0;
    for (int i = 0; i < nhot; i++) {
        if (hot[i].idle >= 3) free(hot[i].win), free(hot[i].ever);
        else hot[n++] = hot[i];
    }
    nhot = n;
    plat_mutex_unlock(&hot_lock);
}

void vk_mem_bound_note(void *pool, uint64_t offset, uint64_t bytes) {
    PoolRec *r = pool;
    hot_note(r, offset, bytes);
    if (r->bound_sub == dirty_sub) return;
    r->bound_sub = dirty_sub;
    if (r->bufbound) return;
    r->bufbound = 1, r->synced_gen = DIRTY_UNSYNCED;
    int k = dc_class(r);
    ever_n[k]++, ever_bytes[k] += r->size, first_pending[k] += r->size;
}

static uint64_t page_lo(const PoolRec *r) { return r->lo & ~0xfffull; }
static uint64_t page_hi(const PoolRec *r) { return (r->lo + r->size + 0xfff) & ~0xfffull; }

// gen_lock held exclusively. 0: the range is not write-watched.
static int query_stamp(uint64_t lo, uint64_t hi, uint32_t g) {
    for (;;) {
        uint64_t n = ww_query(lo, hi - lo);
        if (n == UINT64_MAX) return 0;
        for (uint64_t k = 0; k < n; k++) stamp_page(gen_pages[k], g);
        if (n < sizeof gen_pages / sizeof *gen_pages) return 1;
    }
}

// ---------------------------------------------------------------- shadow storage
// Where importing guest memory costs too much (Linux: re-protecting pages that amdgpu imported as a userptr
// invalidates the buffer, about 1.3 ms per 16 MiB at the next submit, and the import's write pinning clears the
// write watch), a CPU-visible pool gets a host-visible buffer of its own instead, at the offsets the import would have:
// - CPU -> shadow: right before each submit (vk_mem_shadow_sync), the pools the replay resolved since the last one are
//   queried for written pages; pages stamped after a pool's sgen are copied in by the CPU.
// - GPU -> guest: the replay notes each GPU write into CPU-visible memory at record time (vk_mem_gpu_pending) and
//   reports it at the fence (vk_gpu_written), which copies those bytes back into guest memory. Until then the CPU
//   copies skip them: a page the CPU and the GPU both write keeps the GPU's bytes. The writes of the part a copy is
//   made for are not skipped: the GPU makes them after the copy. Up to 0.4.3 they were, so what the CPU had put into a
//   buffer that the same submission binds as writable (most of the game's compute buffers are bound so) never reached
//   the GPU, and the write-back at the fence then put the old bytes over it in guest memory.
// TOTK_SHADOW=1/0 forces the mode on or off; the default is on for Linux with a write watch (mirror_mode). Without the
// mode, a pool whose import the driver refuses gets shadow storage alone (vk_pool_init, GitHub #93).
typedef struct { uint64_t lo, hi; uint32_t part; } SRange;   // part: the one that records the write (spend_part)
static PlatMutex shadow_lock = PLAT_MUTEX_INIT;   // after pool_lock; before gen_lock
static PoolRec **stouch;                          // shadow_lock: pools resolved since the last sync
static int nstouch, cstouch;
static SRange *spend;                             // shadow_lock: GPU writes recorded and not copied back yet
static int nspend, cspend;
static uint32_t spend_part = 1;                    // replay: the part being recorded (vk_mem_part_sent)
static uint32_t sub_part = 1;                      // replay: the first part of the submission being recorded
static uint64_t shadow_chunk = 1ull << 30;        // a chunked shadow's allocations (shadow_chunked)
static int64_t s_live_n, s_live_bytes;            // shadow_lock
static uint64_t s_syncs, s_copied, s_queries, s_untracked, s_wb_bytes, s_ticks;   // shadow_lock: since the last log

// The shadow's bytes at offset off, and how many follow in the same mapping.
static uint8_t *shadow_at(const PoolRec *r, uint64_t off, uint64_t *run) {
    if (!r->nschunk) {
        *run = r->import_hi - r->import_lo - off;
        return r->smap + off;
    }
    uint64_t k = off / shadow_chunk, in = off % shadow_chunk;
    *run = shadow_chunk - in;   // the last chunk is mapped to the buffer's end or beyond
    return r->schunk_map[k] + in;
}

// A copy out of uncached, write-combined memory. Plain loads read it a few bytes at a time across the bus: GitHub #93,
// a shadow in uncached system memory (type 2 on an RTX 5070 Ti, whose cached type maps it short) under a device-local
// mirror, whose 3.9 MiB of GPU writes a frame came back through it at about 350 MB/s, 12 ms of CPU time a frame (41
// fps instead of 60). SSE4.1's streaming loads (MOVNTDQA) read whole 64-byte lines from such memory, the technique of
// Mesa's util_streaming_load_memcpy (src/util/streaming-load-memcpy.c, Intel, MIT): a fence first, so that no line
// left in the streaming load buffers from an earlier read is used, then four loads and four stores a line, the
// unaligned head and the tail with memcpy. The runtime is built for x86-64-v3, which has SSE4.1.
static void copy_from_wc(void *dst, const void *src, uint64_t n) {
#if defined(__SSE4_1__)
    uint8_t *d = dst;
    const uint8_t *s = src;
    if (n >= 128 && ((uintptr_t)d & 15) == ((uintptr_t)s & 15)) {
        uint64_t head = (16 - ((uintptr_t)d & 15)) & 15;
        memcpy(d, s, head);
        d += head, s += head, n -= head;
        _mm_mfence();
        for (; n >= 64; d += 64, s += 64, n -= 64) {
            __m128i *v = (__m128i *)(uintptr_t)s;
            __m128i x0 = _mm_stream_load_si128(v), x1 = _mm_stream_load_si128(v + 1);
            __m128i x2 = _mm_stream_load_si128(v + 2), x3 = _mm_stream_load_si128(v + 3);
            __m128i *w = (__m128i *)(uintptr_t)d;
            _mm_store_si128(w, x0), _mm_store_si128(w + 1, x1), _mm_store_si128(w + 2, x2), _mm_store_si128(w + 3, x3);
        }
    }
    memcpy(d, s, n);
#else
    memcpy(dst, src, n);
#endif
}

// Guest [a, a+n) into the shadow, or the shadow into the guest.
static void shadow_move(const PoolRec *r, uint64_t a, uint64_t n, int to_guest) {
    while (n) {
        uint64_t run;
        uint8_t *p = shadow_at(r, a - r->import_lo, &run);
        if (run > n) run = n;
        if (to_guest && r->swc) copy_from_wc((void *)(uintptr_t)a, p, run);
        else if (to_guest) memcpy((void *)(uintptr_t)a, p, run);
        else memcpy(p, (const void *)(uintptr_t)a, run);
        a += run, n -= run;
    }
}

static int type_uncached(const VkCtx *c, uint32_t type) {
    return !(c->mem_props.memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_HOST_CACHED_BIT);
}

// The memory types of a pool's shadow: host-visible and coherent, cached where the device has it (the fence copies
// read it back on the CPU).
static const VmaAllocationCreateInfo shadow_ai = {
    .flags = VMA_ALLOCATION_CREATE_MAPPED_BIT,
    .requiredFlags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
    .preferredFlags = VK_MEMORY_PROPERTY_HOST_CACHED_BIT};

static void shadow_placement(VkCtx *c, uint64_t addr, uint64_t n, uint32_t type, const void *map, uint64_t writable,
                             const char *what) {
    VkPhysicalDeviceMaintenance3Properties m3 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES};
    VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &m3};
    vkGetPhysicalDeviceProperties2(c->phys, &p2);
    const VkMemoryType *t = &c->mem_props.memoryTypes[type];
    rt_log("vk: pool %#llx: shadow storage%s%s of %.1f MiB in memory type %u (heap %u, flags %#x), mapped at %p, %.1f MiB "
           "of it writable; the device's largest allocation is %.1f MiB", (unsigned long long)addr, *what ? " " : "", what,
           n / 1048576.0,
           type, t->heapIndex, (unsigned)t->propertyFlags, map, writable / 1048576.0,
           m3.maxMemoryAllocationSize / 1048576.0);
}

// One buffer, one allocation, one mapping. A mapping shorter than the buffer would fault in the first copy (GitHub #93:
// on an RTX 5070 Ti with driver 621.47 a 5306 MiB shadow in cached system memory, type 3, was mapped with only its first
// 4314 to 4794 MiB writable, varying run to run, and faulted; in uncached system memory, type 2, all of it was
// writable): the shadow is then made again in each other host-visible type in turn.
static int shadow_single(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t n) {
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = n, .usage = pool_usage(c),
                             .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VmaAllocationCreateInfo ai = shadow_ai;
    // TOTK_SHADOW_DEVICE=1 (a test switch): video memory the CPU can map is preferred, as on a Radeon with Smart Access
    // Memory whose system memory has no room for the pool (GitHub #93).
    const char *dev = cfg_get("TOTK_SHADOW_DEVICE");
    if (dev && !strcmp(dev, "1")) ai.preferredFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    // TOTK_SHADOW_TYPE=<n> (a test switch): memory type n alone, to see what the driver answers for it.
    const char *only = cfg_get("TOTK_SHADOW_TYPE");
    uint32_t types = only && *only ? 1u << (strtoul(only, NULL, 10) & 31) : ~0u;
    uint32_t short_types = 0;   // types whose mapping came up short
    for (int tries = 0; tries < 32; tries++) {
        ai.memoryTypeBits = types & ~short_types;
        if (!ai.memoryTypeBits) break;   // 0 would mean any type to VMA
        VmaAllocationInfo info;
        VkResult res = vmaCreateBuffer(c->vma, &bi, &ai, &r->buf, &r->salloc, &info);
        if (res != VK_SUCCESS) {
            rt_log("vk: pool %#llx+%#llx: shadow allocation failed (%d) in memory types %#x", (unsigned long long)addr,
                   (unsigned long long)n, (int)res, ai.memoryTypeBits);
            r->buf = VK_NULL_HANDLE, r->salloc = NULL;
            return 0;
        }
        r->smap = info.pMappedData;
        uint64_t writable = r->smap ? plat_mem_writable((uintptr_t)r->smap, n) : 0;
        if (n >= (256ull << 20) || writable < n) shadow_placement(c, addr, n, info.memoryType, r->smap, writable, "");
        if (writable == n) {
            r->swc = (uint8_t)type_uncached(c, info.memoryType);
            return 1;
        }
        rt_log("vk: pool %#llx: the shadow storage's mapping is shorter than the buffer: not used",
               (unsigned long long)addr);
        vmaDestroyBuffer(c->vma, r->buf, r->salloc);
        r->buf = VK_NULL_HANDLE, r->salloc = NULL, r->smap = NULL;
        short_types |= 1u << info.memoryType;
    }
    rt_log("vk: pool %#llx+%#llx: no memory type left for the shadow storage", (unsigned long long)addr,
           (unsigned long long)n);
    return 0;
}

// The host-visible types a shadow chunk of len bytes may take: those whose heap keeps room after it, a quarter of a system
// memory heap but at least 1 GiB (the staging pool and the game's other host allocations live there) and 2 GiB of a video
// memory heap, when any type does; otherwise every one, as before. GitHub #93: on an RX 6800 XT with 8 GB of RAM the
// chunks filled the 4050 MiB system heap first (cached memory is preferred) and the staging pool, which lives there, had
// no room left: the game stopped right after a movie. The card's 16 GB has a host-visible type (Smart Access Memory) that
// holds the rest.
static uint32_t shadow_room_types(VkCtx *c, uint32_t host, uint64_t len) {
    VmaBudget b[VK_MAX_MEMORY_HEAPS];
    vmaGetHeapBudgets(c->vma, b);
    uint32_t ok = 0;
    for (uint32_t i = 0; i < c->mem_props.memoryTypeCount; i++) {
        if (!(host >> i & 1)) continue;
        uint32_t h = c->mem_props.memoryTypes[i].heapIndex;
        const VkMemoryHeap *heap = &c->mem_props.memoryHeaps[h];
        uint64_t reserve = heap->flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT ? 2ull << 30
                           : heap->size / 4 > (1ull << 30)              ? heap->size / 4
                                                                         : 1ull << 30;
        if (b[h].usage + len + reserve <= b[h].budget) ok |= 1u << i;
    }
    return ok ? ok : host;
}

// A sparse buffer bound to allocations of shadow_chunk bytes side by side, each mapped on its own: for a shadow that
// one allocation cannot hold or map (GitHub #93: the 4.6 GiB pool on an Arc B580, whose driver refused its import,
// and NVIDIA's short mapping above; NVIDIA's sparse buffers take only device-local memory, so not there). The binds
// are done once, here, and waited for.
static int shadow_chunked(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t n) {
    VkPhysicalDeviceFeatures f;
    vkGetPhysicalDeviceFeatures(c->phys, &f);   // vk_device.c enables every supported feature
    VkQueueFamilyProperties qp[32];
    uint32_t nq = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(c->phys, &nq, qp);
    if (!f.sparseBinding || c->gfx_family >= nq || !(qp[c->gfx_family].queueFlags & VK_QUEUE_SPARSE_BINDING_BIT)) {
        rt_log("vk: pool %#llx: no chunked shadow either: sparseBinding %d, sparse binds on the graphics queue %d",
               (unsigned long long)addr, (int)f.sparseBinding,
               c->gfx_family < nq && (qp[c->gfx_family].queueFlags & VK_QUEUE_SPARSE_BINDING_BIT));
        return 0;
    }
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .flags = VK_BUFFER_CREATE_SPARSE_BINDING_BIT,
                             .size = n, .usage = pool_usage(c), .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VkBuffer b;
    VkResult res = vkCreateBuffer(c->device, &bi, NULL, &b);
    if (res != VK_SUCCESS) {
        rt_log("vk: pool %#llx: no chunked shadow: a sparse buffer of %.1f MiB could not be made (%d)",
               (unsigned long long)addr, n / 1048576.0, (int)res);
        return 0;
    }
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(c->device, b, &req);
    uint32_t host = 0;   // the host-visible coherent types among those the sparse buffer takes
    for (uint32_t i = 0; i < c->mem_props.memoryTypeCount; i++)
        if ((req.memoryTypeBits >> i & 1) && (c->mem_props.memoryTypes[i].propertyFlags & shadow_ai.requiredFlags) ==
                                                 shadow_ai.requiredFlags)
            host |= 1u << i;
    if (!host || !req.alignment || shadow_chunk % req.alignment || req.size < n) {
        rt_log("vk: pool %#llx: no chunked shadow: the sparse buffer takes memory types %#x (host-visible %#x) in pages "
               "of %llu bytes, %llu in all", (unsigned long long)addr, req.memoryTypeBits, host,
               (unsigned long long)req.alignment, (unsigned long long)req.size);
        vkDestroyBuffer(c->device, b, NULL);
        return 0;
    }
    uint32_t nk = (uint32_t)((req.size + shadow_chunk - 1) / shadow_chunk);
    VmaAllocation *al = calloc(nk, sizeof *al);
    uint8_t **map = calloc(nk, sizeof *map);
    VkSparseMemoryBind *bind = calloc(nk, sizeof *bind);
    if (!al || !map || !bind) rt_fatal("vk: out of memory for a chunked shadow");
    uint32_t k = 0;
    int swc = 0;
    VmaAllocationCreateInfo ai = shadow_ai;
    const char *dev = cfg_get("TOTK_SHADOW_DEVICE");   // as in shadow_single: video memory the CPU can map first
    if (dev && !strcmp(dev, "1")) ai.preferredFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    for (; k < nk; k++) {
        uint64_t off = (uint64_t)k * shadow_chunk, len = req.size - off < shadow_chunk ? req.size - off : shadow_chunk;
        VkMemoryRequirements cr = {.size = len, .alignment = req.alignment,
                                   .memoryTypeBits = shadow_room_types(c, host, len)};
        VmaAllocationInfo info;
        res = vmaAllocateMemory(c->vma, &cr, &ai, &al[k], &info);
        if (res != VK_SUCCESS && cr.memoryTypeBits != host) {   // the types with room refused it: any host type
            cr.memoryTypeBits = host;
            res = vmaAllocateMemory(c->vma, &cr, &ai, &al[k], &info);
        }
        if (res != VK_SUCCESS) {
            rt_log("vk: pool %#llx: no chunked shadow: chunk %u of %u (%.1f MiB) could not be allocated (%d)",
                   (unsigned long long)addr, k, nk, len / 1048576.0, (int)res);
            break;
        }
        map[k] = info.pMappedData;
        uint64_t writable = map[k] ? plat_mem_writable((uintptr_t)map[k], len) : 0;
        if (k == 0 || writable < len) {
            char what[48];
            snprintf(what, sizeof what, "chunk %u of %u", k, nk);
            shadow_placement(c, addr, len, info.memoryType, map[k], writable, what);
        }
        if (writable < len) {
            vmaFreeMemory(c->vma, al[k]);
            break;
        }
        bind[k] = (VkSparseMemoryBind){.resourceOffset = off, .size = len, .memory = info.deviceMemory,
                                       .memoryOffset = info.offset};
        swc |= type_uncached(c, info.memoryType);
    }
    if (k == nk) {
        VkSparseBufferMemoryBindInfo bb = {.buffer = b, .bindCount = nk, .pBinds = bind};
        VkBindSparseInfo si = {.sType = VK_STRUCTURE_TYPE_BIND_SPARSE_INFO, .bufferBindCount = 1, .pBufferBinds = &bb};
        VkFenceCreateInfo fi = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        VkFence fence = VK_NULL_HANDLE;
        res = vkCreateFence(c->device, &fi, NULL, &fence);
        if (res == VK_SUCCESS) {
            vk_queue_lock();
            res = vkQueueBindSparse(c->gfx_queue, 1, &si, fence);
            vk_queue_unlock();
        }
        if (res == VK_SUCCESS) res = vkWaitForFences(c->device, 1, &fence, VK_TRUE, UINT64_MAX);
        if (fence) vkDestroyFence(c->device, fence, NULL);
        if (res != VK_SUCCESS) {
            rt_log("vk: pool %#llx: no chunked shadow: its sparse binds failed (%d)", (unsigned long long)addr, (int)res);
            if (res == VK_ERROR_DEVICE_LOST) vk_device_fault_report(res);
        }
    }
    free(bind);
    if (k < nk || res != VK_SUCCESS) {
        vkDestroyBuffer(c->device, b, NULL);
        for (uint32_t i = 0; i < k && i < nk; i++) vmaFreeMemory(c->vma, al[i]);
        free(al), free(map);
        return 0;
    }
    r->buf = b, r->schunk = al, r->schunk_map = map, r->nschunk = nk, r->smap = map[0], r->swc = (uint8_t)swc;
    rt_log("vk: pool %#llx: shadow storage of %.1f MiB in %u chunks of %.0f MiB bound to one sparse buffer",
           (unsigned long long)addr, n / 1048576.0, nk, shadow_chunk / 1048576.0);
    return 1;
}

static int shadow_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {
    r->import_lo = addr & ~0xfffull;
    r->import_hi = (addr + size + 0xfff) & ~0xfffull;
    uint64_t n = r->import_hi - r->import_lo;
    if (!shadow_single(c, r, addr, n) && !(n > shadow_chunk && shadow_chunked(c, r, addr, n))) return 0;
    plat_mutex_lock(&gen_lock);
    r->sgen = gen_now;   // the copy below holds every write stamped so far; later stamps are copied again
    plat_mutex_unlock(&gen_lock);
    shadow_move(r, r->import_lo, n, 0);
    plat_mutex_lock(&shadow_lock);
    s_live_n++, s_live_bytes += (int64_t)n;
    plat_mutex_unlock(&shadow_lock);
    plat_inc32(&n_imports);
    return 1;
}

// A pool that cannot be imported: shadow storage, or with mirrors nothing until its first GPU use tells whether it can
// do without ("staged mirror").
static int shadow_or_wait(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {
    const char *e = cfg_get("TOTK_STAGED_MIRROR");
    if (!(vk_mirror_on || staged_only) || (e && !strcmp(e, "0"))) return shadow_pool(c, r, addr, size);
    r->import_lo = addr & ~0xfffull;
    r->import_hi = (addr + size + 0xfff) & ~0xfffull;
    r->staged = ST_WAIT;
    plat_inc32(&n_staged);
    plat_inc32(&n_imports);
    return 1;
}

static void shadow_touch(PoolRec *r) {
    plat_mutex_lock(&shadow_lock);
    if (!r->stouched) {
        if (nstouch == cstouch) grow((void **)&stouch, &cstouch, sizeof *stouch);
        stouch[nstouch++] = r;
        r->stouched = 1;
    }
    plat_mutex_unlock(&shadow_lock);
}

// vk_pool_fini, after the pool left the index: off the touched list before its record goes.
static void shadow_forget(PoolRec *r) {
    plat_mutex_lock(&shadow_lock);
    for (int i = 0; i < nstouch; i++)
        if (stouch[i] == r) { stouch[i] = stouch[--nstouch]; break; }
    s_live_n--, s_live_bytes -= (int64_t)(r->import_hi - r->import_lo);
    plat_mutex_unlock(&shadow_lock);
}

// shadow_lock held: copies guest [a, b) into the shadow, leaving out the bytes of GPU writes not copied back yet
// (spend from index i on).
static void shadow_copy(PoolRec *r, uint64_t a, uint64_t b, int i) {
    for (; i < nspend; i++)
        if (spend[i].lo < b && spend[i].hi > a && spend[i].part != spend_part && (int32_t)(spend[i].part - r->back_part) > 0) {
            if (spend[i].lo > a) shadow_copy(r, a, spend[i].lo, i + 1);
            if (spend[i].hi < b) shadow_copy(r, spend[i].hi, b, i + 1);
            return;
        }
    shadow_move(r, a, b - a, 0);
    s_copied += b - a;
}

// shadow_lock and gen_lock held: copies the pool's pages written since its shadow's last copy into it. Which ones comes
// from the submission's write-watch snapshots (snap_regions, as for a mirror): one query per region and submission,
// shared with the texture checks, and a region nothing writes is frozen and asked no more. Up to 0.4.3 every sync of
// every part asked the whole pool again: in import mode, where no mirror made snapshots of it, 3.8 GiB of the game's
// 4.6 GiB pool were never frozen, and on a Steam Deck that took 31 to 64 ms a frame (GitHub #92).
static void shadow_sync_pool(PoolRec *r, uint32_t epoch) {
    uint64_t lo = r->import_lo, hi = r->import_hi, r0 = lo >> SNAP_SHIFT, r1 = (hi - 1) >> SNAP_SHIFT, run = 0;
    s_queries += snap_regions(r0, r1, epoch);
    uint32_t since = r->sgen;
    r->sgen = gen_now;
    int untracked = 0;
    for (uint64_t k = r0; k <= r1; k++) {
        uint64_t a = k << SNAP_SHIFT, b = a + (1ull << SNAP_SHIFT);
        if (a < lo) a = lo;
        if (b > hi) b = hi;
        if (snap_untracked[k]) {   // nothing tells which of its pages changed: all of them
            if (!run) run = a;
            untracked = 1;
            continue;
        }
        const uint32_t *ch = gen_chunk[a >> GEN_CHUNK_SHIFT];   // a 2 MiB region lies in one chunk
        if (reg_max[k] <= since || !ch) {
            if (run) shadow_copy(r, run, a, 0), run = 0;
            continue;
        }
        for (uint64_t x = a; x < b; x += 1ull << GEN_PAGE_SHIFT) {
            int dirty = ch[(x >> GEN_PAGE_SHIFT) & (GEN_PER_CHUNK - 1)] > since;
            if (dirty && !run) run = x;
            else if (!dirty && run) shadow_copy(r, run, x, 0), run = 0;
        }
    }
    if (run) shadow_copy(r, run, hi, 0);
    s_untracked += (uint64_t)untracked;
}

void vk_mem_shadow_sync(void) {
    if (!__atomic_load_n(&shadow_any, __ATOMIC_ACQUIRE)) return;
    uint64_t t0 = qpc();
    plat_mutex_lock(&shadow_lock);
    if (nstouch) {
        plat_mutex_lock(&gen_lock);
        uint32_t epoch = vk_texture_epoch();   // this submission's snapshots (vk_texture_new_submit)
        for (int i = 0; i < nstouch; i++) shadow_sync_pool(stouch[i], epoch), stouch[i]->stouched = 0;
        plat_mutex_unlock(&gen_lock);
        s_syncs += (uint64_t)nstouch;
        nstouch = 0;
    }
    s_ticks += qpc() - t0;
    plat_mutex_unlock(&shadow_lock);
}

void vk_mem_gpu_pending(uint64_t addr, uint64_t size) {
    if (!__atomic_load_n(&shadow_any, __ATOMIC_ACQUIRE) || !size) return;
    plat_mutex_lock(&shadow_lock);
    if (nspend == cspend) grow((void **)&spend, &cspend, sizeof *spend);
    spend[nspend++] = (SRange){addr, addr + size, spend_part};
    plat_mutex_unlock(&shadow_lock);
}

// The CPU's copies for the part just recorded are made: the GPU writes noted from now on belong to the next one, and the
// ones noted so far are on their way.
void vk_mem_part_sent(void) { spend_part++; }

// back: the bytes came from a mirror's write-back (vk_mem_gpu_wrote returned 1), and the mirror has them already.
static void gpu_written(uint64_t addr, uint64_t size, int back) {
    int brought = 0;   // by a staged mirror: bring_changed has stamped the pages that changed, the mirror needs no more
    if (__atomic_load_n(&shadow_any, __ATOMIC_ACQUIRE) && size) {
        plat_mutex_lock_shared(&pool_lock);
        const pidx_ent *e = pidx_find(&pool_index, addr, size);
        PoolRec *r = e ? e->buf : NULL;
        brought = r && r->staged == ST_ON && addr >= r->import_lo && addr + size <= r->import_hi;
        plat_mutex_lock(&shadow_lock);
        if (r && r->smap && addr >= r->import_lo && addr + size <= r->import_hi) {
            mem_thaw(addr, size);
            shadow_move(r, addr, size, 1);
            s_wb_bytes += size;
        }
        int at = -1;   // the oldest note of this range: a later submission may have made the same one meanwhile
        for (int i = 0; i < nspend; i++)
            if (spend[i].lo == addr && spend[i].hi == addr + size && (at < 0 || (int32_t)(spend[i].part - spend[at].part) < 0)) at = i;
        if (at >= 0) spend[at] = spend[--nspend];
        plat_mutex_unlock(&shadow_lock);
        plat_mutex_unlock_shared(&pool_lock);
    }
    // The texture cache hears of every GPU write (gpu_told's table, which page_newer reads too). The generation table
    // that the mirrors' syncs read (mirror_sync, partial pages alike) says what guest memory has that a mirror may not:
    // bytes a mirror wrote back it has already. Stamped there, a sky battle's compute shaders, which write into a storage
    // buffer of 400 MB declared size every frame, had those 400 MB written back and copied into the mirror again a frame
    // later (GitHub #167: 64 MiB a frame each way over 600 frames, the frames at 77 to 118 ms).
    if (brought) gpu_told(addr, size);
    else if (back) gpu_told(addr, size);
    else vk_guest_written(addr, size);
}

void vk_gpu_written(uint64_t addr, uint64_t size) { gpu_written(addr, size, 0); }
void vk_gpu_wrote_back(uint64_t addr, uint64_t size) { gpu_written(addr, size, 1); }

static void shadow_log(uint64_t frame) {
    if (!__atomic_load_n(&shadow_any, __ATOMIC_ACQUIRE)) return;
    plat_mutex_lock(&shadow_lock);
    rt_log("mem: shadow at frame %llu: %lld pools %.1f MiB; since the last: %llu pool syncs, %llu queries, %.1f MiB "
           "copied in (%llu untracked), %.1f MiB written back, %.2f ms, %d GPU writes pending",
           (unsigned long long)frame, (long long)s_live_n, s_live_bytes / 1048576.0, (unsigned long long)s_syncs,
           (unsigned long long)s_queries, s_copied / 1048576.0, (unsigned long long)s_untracked, s_wb_bytes / 1048576.0,
           qpc_ms(s_ticks), nspend);
    s_syncs = s_queries = s_copied = s_untracked = s_wb_bytes = s_ticks = 0;
    plat_mutex_unlock(&shadow_lock);
}

void vk_mem_dirty_submit(void) {
    // TOTK_TRACE=...,mem only (vk.h VK_MEM_BOUND): a write-watch query and a page walk over every buffer-bound pool at
    // every submit; the mirror's own line replaces the census
    if (!(rt_trace & RT_TRACE_MEM) || vk_mirror_on) return;
    uint64_t t0 = kern_now_ns();
    uint32_t prev = dirty_sub;   // the submit whose replay noted the bindings
    dirty_sub = prev + 1 ? prev + 1 : 1;
    uint64_t eager[DC_N] = {0}, lazy[DC_N] = {0}, ln[DC_N] = {0}, lb[DC_N] = {0}, untracked = 0, queries = 0;
    plat_mutex_lock_shared(&pool_lock);
    if (dcap < pool_index.n) {
        dcap = pool_index.n * 2;
        dlist = realloc(dlist, (size_t)dcap * sizeof *dlist);
        if (!dlist) rt_fatal("vk: out of memory for the dirty census");
    }
    int n = 0;
    for (int i = 0; i < pool_index.n; i++) {
        PoolRec *r = pool_index.e[i].buf;
        if (r->kind == POOL_IMPORT && r->bufbound) dlist[n++] = r;
    }
    plat_mutex_lock(&gen_lock);
    uint32_t g = ++gen_now, since = dirty_gen;
    dirty_gen = g;
    for (int i = 0; i < n;) {   // one query per run of pools (sorted by address)
        uint64_t lo = page_lo(dlist[i]), hi = page_hi(dlist[i]);
        int j = i + 1;
        for (; j < n && page_lo(dlist[j]) <= hi + DIRTY_GAP; j++)
            if (page_hi(dlist[j]) > hi) hi = page_hi(dlist[j]);
        queries++;
        int ok = query_stamp(lo, hi, g);
        for (int k = i; k < j; k++) {
            dlist[k]->untracked = 0;
            if (!ok) queries++, dlist[k]->untracked = (uint8_t)!query_stamp(page_lo(dlist[k]), page_hi(dlist[k]), g);
        }
        i = j;
    }
    uint64_t covered = 0;
    for (int i = 0; i < n; i++) {
        PoolRec *r = dlist[i];
        int k = dc_class(r);
        ln[k]++, lb[k] += r->size;
        int fresh = r->synced_gen == DIRTY_UNSYNCED, lz = !fresh && r->bound_sub == prev;
        uint32_t ls = r->synced_gen;
        if (fresh || r->bound_sub == prev) r->synced_gen = g;
        if (r->untracked) { untracked += r->size; continue; }
        if (fresh) continue;   // counted as first use
        uint64_t lo = page_lo(r), hi = page_hi(r), ne = 0, nl = 0;
        if (lo < covered) lo = covered;   // overlapping pools: each page once
        if (lo >= hi) continue;
        covered = hi;
        for (uint64_t a = lo; a < hi;) {
            uint64_t ci = a >> GEN_CHUNK_SHIFT, ce = (ci + 1) << GEN_CHUNK_SHIFT;
            if (ce > hi) ce = hi;
            const uint32_t *ch = ci < GEN_CHUNKS ? gen_chunk[ci] : NULL;
            if (ch)
                for (uint64_t x = a; x < ce; x += 1ull << GEN_PAGE_SHIFT) {
                    uint32_t v = ch[(x >> GEN_PAGE_SHIFT) & (GEN_PER_CHUNK - 1)];
                    ne += v > since;
                    nl += lz && v > ls;
                }
            a = ce;
        }
        eager[k] += ne << GEN_PAGE_SHIFT, lazy[k] += nl << GEN_PAGE_SHIFT;
    }
    plat_mutex_unlock(&gen_lock);
    plat_mutex_unlock_shared(&pool_lock);
    uint64_t tot = 0;
    for (int k = 0; k < DC_N; k++) tot += eager[k];
    plat_mutex_lock(&dirty_lock);
    for (int k = 0; k < DC_N; k++) {
        dfr.eager[k] += eager[k], dfr.lazy[k] += lazy[k], dfr.first[k] += first_pending[k];
        first_pending[k] = 0;
        live_n[k] = ln[k], live_bytes[k] = lb[k], ever_snap_n[k] = ever_n[k], ever_snap_bytes[k] = ever_bytes[k];
    }
    live_untracked = untracked;
    dfr.submits++, dfr.queries += queries;
    if (tot > dfr.sub_max) dfr.sub_max = tot;
    dfr.scan_ns += kern_now_ns() - t0;
    plat_mutex_unlock(&dirty_lock);
}

static void dirty_frame(uint64_t frame) {
    plat_mutex_lock(&dirty_lock);
    if (dwin.frames < DIRTY_WIN)
        for (int k = 0; k < DC_N; k++) dwin_kib[dwin.frames][k] = (uint32_t)(dfr.eager[k] >> 10);
    for (int k = 0; k < DC_N; k++) dwin.eager[k] += dfr.eager[k], dwin.lazy[k] += dfr.lazy[k], dwin.first[k] += dfr.first[k];
    dwin.submits += dfr.submits, dwin.queries += dfr.queries, dwin.scan_ns += dfr.scan_ns, dwin.frames++;
    if (dfr.sub_max > dwin.sub_max) dwin.sub_max = dfr.sub_max;
    memset(&dfr, 0, sizeof dfr);
    if (frame % DIRTY_WIN) { plat_mutex_unlock(&dirty_lock); return; }
    if (frame % 600) {   // one window in ten is logged
        memset(&dwin, 0, sizeof dwin);
        plat_mutex_unlock(&dirty_lock);
        uint64_t skipped[2][3][2];
        nvn_flush_stats(skipped);   // the flush counts, which reading resets, start again with the window too
        return;
    }
    DirtyAcc w = dwin;
    uint32_t kib[DIRTY_WIN][DC_N];
    memcpy(kib, dwin_kib, sizeof kib);
    uint64_t lv[DC_N], lvb[DC_N], ev[DC_N], evb[DC_N], unt = live_untracked;
    for (int k = 0; k < DC_N; k++) lv[k] = live_n[k], lvb[k] = live_bytes[k], ev[k] = ever_snap_n[k], evb[k] = ever_snap_bytes[k];
    memset(&dwin, 0, sizeof dwin);
    plat_mutex_unlock(&dirty_lock);
    if (!w.frames) return;
    uint64_t fl[2][3][2];
    nvn_flush_stats(fl);
    double f = (double)w.frames, M = 1048576.0;
    uint64_t sub_tot = 0;
    for (int k = 0; k < DC_N; k++) sub_tot += w.eager[k];
#define C3(a, d) (a)[0] / (d), (a)[1] / (d), (a)[2] / (d)
    rt_log("mem: dirty frame %llu: frames %llu submits_per_frame %.2f; per frame, cached/uncached/other: eager_mib "
           "%.3f/%.3f/%.3f lazy_mib %.3f/%.3f/%.3f first_mib %.3f/%.3f/%.3f flush_pool_calls %.1f/%.1f/%.1f "
           "flush_pool_mib %.3f/%.3f/%.3f flush_buf_calls %.1f/%.1f/%.1f flush_buf_mib %.3f/%.3f/%.3f; per submit: "
           "avg_mib %.3f max_mib %.3f; mirror: live_pools %llu/%llu/%llu live_mib %.1f/%.1f/%.1f ever_pools %llu/%llu/%llu "
           "ever_mib %.1f/%.1f/%.1f untracked_mib %.1f; cost: queries_per_frame %.1f scan_ms_per_frame %.3f",
           (unsigned long long)frame, (unsigned long long)w.frames, w.submits / f,
           C3(w.eager, f * M), C3(w.lazy, f * M), C3(w.first, f * M),
           fl[0][0][0] / f, fl[0][1][0] / f, fl[0][2][0] / f, fl[0][0][1] / f / M, fl[0][1][1] / f / M, fl[0][2][1] / f / M,
           fl[1][0][0] / f, fl[1][1][0] / f, fl[1][2][0] / f, fl[1][0][1] / f / M, fl[1][1][1] / f / M, fl[1][2][1] / f / M,
           w.submits ? sub_tot / (double)w.submits / M : 0.0, w.sub_max / M,
           (unsigned long long)lv[0], (unsigned long long)lv[1], (unsigned long long)lv[2], C3(lvb, M),
           (unsigned long long)ev[0], (unsigned long long)ev[1], (unsigned long long)ev[2], C3(evb, M), unt / M,
           w.queries / f, w.scan_ns / 1e6 / f);
#undef C3
    char line[DIRTY_WIN * 36 + 64];
    size_t k = (size_t)snprintf(line, sizeof line, "mem: dirty frames KiB cached/uncached/other:");
    for (uint64_t i = 0; i < w.frames && i < DIRTY_WIN; i++)
        k += (size_t)snprintf(line + k, k < sizeof line ? sizeof line - k : 0, " %u/%u/%u", kib[i][0], kib[i][1], kib[i][2]);
    rt_log("%s", line);
}

// ---------------------------------------------------------------- VRAM mirror of buffer-bound pools
// An imported pool keeps vertices, indices, constants
// and storage buffers in system memory, so a discrete GPU reads them over PCIe on every draw (GTX 1050 Ti and RTX
// 3090 Ti: about 110 ms of GPU time per frame in the field). In mirror mode (device class discrete, TOTK_MEMORY) an
// imported pool gets a device-local buffer over its imported range the first time the replay uses it as a vertex,
// index, uniform, storage or indirect buffer (vk_mem_use). From then on those bindings, and the buffer copies, fills
// and uniform updates that touch the pool (vk_mem_pick), use the mirror at the same offsets. Guest memory stays what
// the CPU reads and writes; textures and every host path that reads or writes pool bytes keep using it.
// - CPU -> mirror: the first access of a submission to a mirror syncs it (mirror_sync): the 2 MiB write-watch
//   snapshots of its regions for this epoch (snap_regions, shared with the texture checks: the OS bits keep one
//   consumer, the shared page generations) and every page stamped after the mirror's mgen goes into a copy; so do the
//   nvnMemoryPoolFlushMappedRange ranges. The first use copies the whole range. The copies run in a prologue command
//   buffer that vk_sync.c submits right before the part that accessed the mirror first, between full barriers.
//   vk_mem_mirror_begin snaps the regions of the pools the previous submission accessed in a few merged queries.
// - GPU -> guest: what the replay writes into a mirror (storage buffers its shaders write, buffer copies, fills,
//   uniform updates, texture-to-buffer copies: vk_mem_gpu_wrote) goes back into the imported buffer at the end of the
//   submission, exact byte ranges, before the fence signals (vk_mem_mirror_end).
// - TOTK_MEMORY=verify: every submission also copies up to VERIFY_BYTES of mirror pages, round robin, into host memory;
//   at its fence the pages the CPU has not written since their sync are compared with guest memory.
// A pool stays imported when its mirror would not fit the VRAM budget, its range is not write-watched, it overlaps
// another pool or the allocation fails.
#define VERIFY_BYTES (4u << 20)
#define VERIFY_SAMPLES 64
#define VERIFY_LOG 16
enum { MR_BUDGET, MR_UNTRACKED, MR_OVERLAP, MR_ALLOC, MR_N };
#define UMA_PARTIAL (64ull << 20)      // on an integrated GPU a pool of this size or more gets no whole mirror
#define STAGED_GUESS (64ull << 20)     // the most a staged partial mirror binds for a read of unknown length

int vk_mirror_on;
static int mirror_verify;
static int mirror_gap = 2;             // pre-snap: hot pools at most this many 2 MiB regions apart share one query
static PoolRec **mlist;                // pool_lock: mirrored pools by import_lo
static int nm, mcap;
static volatile int32_t n_whole;       // whole mirrors of WHOLE_LARGE or more, which can be given back
static uint32_t msub;                  // replay: number of the submission being recorded
static uint32_t mepoch;                // replay: its write-watch snapshot epoch (vk_texture_epoch)
typedef struct { PoolRec *r; uint64_t off, size; } MRange;
static MRange *pend, *wbl;             // replay: copies for the next prologue; GPU writes into mirrors this submission
static int npend, cpend, nwbl, cwbl;
static VkBufferCopy *mregions;         // replay: vkCmdCopyBuffer regions
static int cregions;
static PlatMutex flush_lock = PLAT_MUTEX_INIT;

typedef struct {
    uint64_t subs, syncs, upload_bytes, upload_copies, first_n, first_bytes, wb_bytes, wb_copies, wb_ranges;
    uint64_t presnap_queries, sync_queries, presnap_t, sync_t, prologues, presnap_bytes;
    uint64_t wbd_passes, wbd_bytes;    // write-back by changed pages: passes, bytes of the pages they compared
} MirrorAcc;
static MirrorAcc mrep;                 // replay: this submission
static MirrorAcc macc;                 // mirror_stat_lock: since the last summary
static PlatMutex mirror_stat_lock = PLAT_MUTEX_INIT;
static volatile int64_t m_live_n, m_live_bytes, m_refused_n[MR_N], m_refused_bytes[MR_N];
static volatile int64_t m_flush_calls, m_flush_bytes, v_pages, v_skipped, v_mismatch;

// An integrated GPU reads an imported pool where it is, at full speed. Where pools cannot be imported (shadow mode,
// Linux) it would read its shadow instead: on a Steam Deck a battle's frame took the GPU 50 to 100 ms so, against 17 to
// 30 ms with a partial mirror of the 100 MiB the game uses (GitHub #92, two logs of one player at the same GPU load,
// 60 to 70 %), and the shadow is 4.6 GiB of the Deck's 16. So mirrors are the rule there too.
// Where they can be imported, one the driver does not take gets the same instead of shadow storage (staged_only): on
// Windows an AMD integrated GPU has a third of its memory for imports, too little for the game's 4.6 GiB pool in 24 of 44
// public reports.
// Without a write watch (Linux before 6.7) neither a mirror nor shadow storage can be kept up to date but by copying all of
// it for every submission: 45 MiB of shadow took 18 ms a frame so, and the 4.6 GiB pool would take 1.9 s. The reasons
// against imports on Linux are about a write watch, so pools are imported there: 60 fps instead of 30 on the same PC.
static void mirror_mode(int discrete) {
    const char *sh = cfg_get("TOTK_SHADOW");
    no_watch = plat_mem_watch() != PLAT_WATCH_ON;
#ifdef _WIN32
    shadow_on = sh && *sh && strcmp(sh, "0");
#else
    shadow_on = sh && *sh ? strcmp(sh, "0") != 0 : !no_watch;
#endif
    shadow_any = shadow_on;
    mirror_uma = !discrete;
    const char *e = cfg_value("TOTK_MEMORY");
    int mode = (discrete || shadow_on) && !no_watch;   // 0 import, 1 mirror, 2 verify
    const char *why = no_watch ? "auto, no write watch" : discrete ? "auto, discrete gpu" :
                      shadow_on ? "auto, uma without imports" : "auto, uma";
    staged_only = !mode && !no_watch;
    if (strcmp(e, "auto")) {
        if (!strcmp(e, "import")) mode = 0, why = "TOTK_MEMORY=import", staged_only = 0;
        else if (!strcmp(e, "mirror")) mode = 1, why = "TOTK_MEMORY=mirror", staged_only = 0;
        else if (!strcmp(e, "verify")) mode = 2, why = "TOTK_MEMORY=verify", staged_only = 0;
        else rt_log("mem: TOTK_MEMORY=%s is not import, mirror, verify or auto: auto", e);
    }
    vk_mirror_on = mode > 0;
    mirror_verify = mode == 2;
    const char *g = cfg_get("TOTK_MIRROR_GAP");
    mirror_gap = g && *g ? atoi(g) : 2;
    if (mirror_gap < 0) mirror_gap = 0;
    // Submissions a region stays unwritten before it is frozen. 60 rather than 300: in a fight 100 of the 257 MiB
    // queried a frame lay in regions idle for 30-299 submissions, and a thaw by a write costs about 60 us.
    const char *fi = cfg_get("TOTK_FREEZE_IDLE");
    freeze_idle = fi && *fi ? atoi(fi) : 60;
    if (freeze_idle < 0) freeze_idle = 0;
    if (shadow_on) rt_log("mem: no imports: a CPU-visible pool gets %s%s", vk_mirror_on ?
                          "a device-local mirror fed with the pages written, or shadow storage where it cannot" :
                          "shadow storage, a host-visible copy of guest memory", sh && *sh ? " (TOTK_SHADOW)" : "");
    rt_log("mem: mode %s (%s): %s", mode == 2 ? "verify" : mode ? "mirror" : "import", why,
           mode ? "pools used as buffers get a device-local mirror" :
           shadow_on ? "the GPU reads every CPU-visible pool's shadow storage" : "every CPU-visible pool is imported host memory");
    if (no_watch)
        rt_log("mem: this kernel does not tell which memory the game wrote%s: what may have changed goes to the graphics card "
               "again for every submission", plat_mem_watch() == PLAT_WATCH_OLD ? " (Linux 6.7 and newer do, and are faster)" : "");
}

static void range_add(MRange **a, int *n, int *cap, PoolRec *r, uint64_t off, uint64_t size) {
    if (*n && (*a)[*n - 1].r == r && (*a)[*n - 1].off + (*a)[*n - 1].size == off) {
        (*a)[*n - 1].size += size;
        return;
    }
    if (*n == *cap) grow((void **)a, cap, sizeof **a);
    (*a)[(*n)++] = (MRange){r, off, size};
}

static int range_cmp(const void *x, const void *y) {
    const MRange *a = x, *b = y;
    if (a->r != b->r) return (uintptr_t)a->r < (uintptr_t)b->r ? -1 : 1;
    return a->off < b->off ? -1 : a->off > b->off;
}

// flush_lock held. Preserve disjoint page ranges: a min/max envelope between
// two video planes can cover gigabytes of unrelated pool storage. Besides the
// bandwidth cost, those gaps may contain GPU-owned data that must not be copied
// from a stale CPU image. Page granularity matches the existing write watcher.
static void mirror_flush_add(PoolRec *r, uint64_t lo, uint64_t hi) {
    if (lo < r->import_lo) lo = r->import_lo;
    if (hi > r->import_hi) hi = r->import_hi;
    if (lo >= hi) return;
    lo &= ~UINT64_C(4095);
    hi = hi > UINT64_MAX - 4095 ? r->import_hi : (hi + 4095) & ~UINT64_C(4095);
    if (hi > r->import_hi) hi = r->import_hi;
    int first = 0;
    while (first < r->nflush && r->flush[first].hi < lo) first++;
    int end = first;
    while (end < r->nflush && r->flush[end].lo <= hi) {
        if (r->flush[end].lo < lo) lo = r->flush[end].lo;
        if (r->flush[end].hi > hi) hi = r->flush[end].hi;
        end++;
    }
    if (first == end) {
        if (r->nflush == r->cflush) grow((void **)&r->flush, &r->cflush, sizeof *r->flush);
        memmove(r->flush + first + 1, r->flush + first, (size_t)(r->nflush - first) * sizeof *r->flush);
        r->nflush++;
    } else {
        memmove(r->flush + first + 1, r->flush + end, (size_t)(r->nflush - end) * sizeof *r->flush);
        r->nflush -= end - first - 1;
    }
    r->flush[first] = (MirrorFlush){lo, hi};
}

// Replay thread, flush_lock held. New CPU flushes after this drain remain queued
// for the next sync; Vulkan queue order and the normal page-generation path are
// unchanged. copy_ranges later merges overlap with write-watch copies as well.
static void mirror_flush_drain(PoolRec *r) {
    for (int i = 0; i < r->nflush; i++)
        range_add(&pend, &npend, &cpend, r, r->flush[i].lo - r->import_lo, r->flush[i].hi - r->flush[i].lo);
    r->nflush = 0;
}

// copy_ranges for a pool imported in parts (GitHub #94): the regions a (offsets from import_lo, sorted, disjoint) cut
// where import_part moves to the next part, one vkCmdCopyBuffer per part they reach, from or to that part's own
// offsets. The commands recorded.
static VkBufferCopy *xregions;
static int cxregions;
static int copy_parts(VkCommandBuffer cb, const PoolRec *r, const VkBufferCopy *a, int n, int to_mirror) {
    int rec = 0;
    for (uint32_t p = 0; p < r->nx; p++) {
        uint64_t at = (uint64_t)p * r->xstride, top = p + 1 < r->nx ? at + r->xstride : UINT64_MAX;
        int k = 0;
        for (int i = 0; i < n; i++) {
            uint64_t lo = a[i].srcOffset, hi = lo + a[i].size;
            if (lo < at) lo = at;
            if (hi > top) hi = top;
            if (lo >= hi) continue;
            if (k == cxregions) grow((void **)&xregions, &cxregions, sizeof *xregions);
            xregions[k++] = to_mirror ? (VkBufferCopy){lo - at, lo, hi - lo} : (VkBufferCopy){lo, lo - at, hi - lo};
        }
        if (!k) continue;
        if (to_mirror) vkCmdCopyBuffer(cb, r->xbuf[p], r->mbuf, (uint32_t)k, xregions);
        else vkCmdCopyBuffer(cb, r->mbuf, r->xbuf[p], (uint32_t)k, xregions);
        rec++;
    }
    return rec;
}

static void mbarrier(VkCommandBuffer cb, VkPipelineStageFlags2 ss, VkAccessFlags2 sa, VkPipelineStageFlags2 ds,
                     VkAccessFlags2 da);

// ---------------------------------------------------------------- staged mirror (GitHub #99)
// A pool whose guest memory the GPU cannot read itself (shadow mode, or an import the driver refused) needs no shadow
// storage when it has a mirror: on a Linux PC with 16 GB of RAM the game's 4.6 GiB pool was there three times, in
// guest memory, in its shadow and in the mirror, with 15.5 to 16.2 GB of RAM in use. Such a pool has its mirror alone:
// - CPU -> mirror: the pages mirror_sync queued are copied from guest memory into transient host memory when the
//   prologue is recorded (staged_up), and the GPU copies them on into the mirror. As into a shadow, the bytes of GPU
//   writes that have not come back yet (spend) are left out: the mirror has them, guest memory does not.
// - GPU -> guest: the write-backs go into transient host memory (staged_down); the first callback of the submission's
//   fence (stage_done) copies the bytes that differ into guest memory, before the ones that report them (vk_gpu_written).
// A pool waits without any buffer (ST_WAIT) for its first GPU use, which decides: the mirror alone (ST_ON), or shadow
// storage after all (shadow_late). With a partial mirror each page is copied from guest memory when it is bound, and one
// is unbound only once its GPU writes are back there; an access its pages cannot hold makes the shadow storage then.
// TOTK_STAGED_MIRROR=0: shadow storage at once for every such pool, as up to 0.4.3.
#define STAGE_CHUNK (8ull << 20)
#define STAGE_KEEP 6                   // idle chunks kept for each direction
#define STAGE_FIRST 4                  // chunks made for each direction with the first staged mirror
#define STAGE_BULK (64ull << 20)       // more bytes than this at once (loading) go ahead of the part: staged_bulk
enum { STAGE_UP, STAGE_DOWN };
typedef struct StageChunk {
    struct StageChunk *next;
    VkBuffer buf;
    VmaAllocation alloc;
    uint8_t *map;
    uint64_t size, used;
} StageChunk;
typedef struct { PoolRec *r; uint64_t serial, addr, size; const uint8_t *src; } StageBack;   // GPU bytes for guest memory
typedef struct {
    StageChunk *chunks[2];
    StageBack *back;
    int n, cap;
    uint32_t part;                     // the last part of the submission that has write-backs (spend_part)
    WriteMarks marks;                  // TOTK_WRITE_CENSUS
} StageJob;
static StageJob *stage_job;            // replay: the transient memory of the submission of value stage_fence
static uint64_t stage_fence;
static StageChunk *stage_from;         // replay: the chunk stage_regions copy from or to
static StageChunk *stage_spare;        // replay: made with the first staged mirror, for staged_bulk without memory
static VkBufferCopy *stage_regions;    // replay
static int nstage_regions, cstage_regions;
static PlatMutex stage_lock = PLAT_MUTEX_INIT;   // everything below
static StageChunk *stage_idle[2];
static int stage_nidle[2];
static uint64_t stage_moved[2], stage_host, stage_peak;   // bytes since the last log; host memory of all chunks, now and at most
static uint64_t stage_changed;         // since the last log: bytes of guest pages a write-back changed (bring_changed)

static WriteMarks wmarks;              // replay: the writes of the submission being recorded (write_census.h)
static WriteCensus *wcensus;           // stage_lock
VkMemWriter vk_mem_writer = {.cbuf = -1};

int vk_mem_write_census(void) {
    static int on = -1;
    if (on < 0) {
        const char *e = cfg_get("TOTK_WRITE_CENSUS");
        on = e && !strcmp(e, "1") && (wcensus = calloc(1, sizeof *wcensus));
    }
    return on;
}

static void stage_done(void *arg);
static int mem_short(VkResult r);
enum { BACK_WHOLE = 1, BACK_APART = 2 };
static volatile int32_t back_wanted;   // BACK_WHOLE: an allocation was refused and a whole mirror can go; BACK_APART: a pool
                                       // has to go over from its partial mirror to its own buffer (partial_refused)
static _Thread_local int refused_here; // an allocation of this thread was refused since it last asked
// 1 on a card with no partial mirror (mirror_decide sets it): there what Windows' page files can still grow by counts
// beside the commit limit, both when a whole mirror is made (mirror_commit_room) and when it is given back (crowded_now).
// Elsewhere neither counts it: a whole mirror that only a page file's growth would hold was made and, its 4.7 GB charged,
// given back 1.5 s later for a partial one (A-206; on an RTX 5070 Ti with 5.4 GB of commit free, 184 GB the page file
// could grow by: 676 MiB of commit left meanwhile, and Windows enlarged its page file). Read on pipeline threads too
// (vk_mem_crowded).
static volatile int32_t growth_counts;

// The job of the submission being recorded. vk_mem_mirror_begin opens it before anything else of the submission can add
// a callback, so that stage_done runs before the ones that report the GPU's writes.
static StageJob *stage_open(void) {
    uint64_t fence = vk_sync_issued() + 1;
    if (stage_job && stage_fence == fence) return stage_job;   // an older one is stage_done's
    stage_job = calloc(1, sizeof *stage_job);
    if (!stage_job) rt_fatal("vk: out of memory (staged mirror)");
    stage_fence = fence;
    vk_completion_add(fence, stage_done, stage_job);
    return stage_job;
}

static StageChunk *stage_make(int dir, uint64_t size) {   // NULL when the memory is refused
    StageChunk *k = calloc(1, sizeof *k);
    if (!k) rt_fatal("vk: out of memory (staged mirror)");
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
                             .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
                                  .flags = VMA_ALLOCATION_CREATE_MAPPED_BIT | VMA_ALLOCATION_CREATE_DEDICATED_MEMORY_BIT |
                                           (dir == STAGE_UP ? VMA_ALLOCATION_CREATE_HOST_ACCESS_SEQUENTIAL_WRITE_BIT
                                                            : VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT)};
    VmaAllocationInfo info;
    // Refused, it is no word about the command being replayed: the callers go on with the chunks there are, and running the
    // command once more for it could run a whole called command buffer twice (vk_exec.c walk, OP_CALL).
    VkResult res = vmaCreateBuffer(vk_ctx()->vma, &bi, &ai, &k->buf, &k->alloc, &info);
    if (res != VK_SUCCESS) {
        mem_short(res);
        free(k);
        return NULL;
    }
    if (!info.pMappedData) rt_fatal("vk: the transient buffer of a staged mirror is not mapped");
    k->map = info.pMappedData, k->size = size;
    plat_mutex_lock(&stage_lock);
    stage_host += size;
    if (stage_host > stage_peak) stage_peak = stage_host;
    plat_mutex_unlock(&stage_lock);
    return k;
}

static StageChunk *stage_pop(int dir) {
    plat_mutex_lock(&stage_lock);
    StageChunk *k = stage_idle[dir];
    if (k) stage_idle[dir] = k->next, stage_nidle[dir]--;
    plat_mutex_unlock(&stage_lock);
    return k;
}

// Replay thread, none of this file's locks held: the GPU finishes the submissions before this one, their callbacks run, and
// what was retired for them is freed. A value is done before the completion thread has collected, so that is done here.
static void finish_and_collect(void) {
    vk_sync_fence_wait(vk_sync_issued(), UINT64_MAX);
    vk_mem_collect();
}

// Replay thread, no lock held: idle chunks for n bytes more of this submission, so that stage_chunk finds them. Where the
// memory for a new one is refused, the GPU finishes the submissions before this one and theirs come back. 0: still too few.
static int stage_ready(int dir, uint64_t n) {
    StageJob *j = stage_open();
    uint64_t have = j->chunks[dir] ? j->chunks[dir]->size - j->chunks[dir]->used : 0;
    for (int waited = 0;;) {
        plat_mutex_lock(&stage_lock);
        int enough = have + (uint64_t)stage_nidle[dir] * STAGE_CHUNK >= n;
        plat_mutex_unlock(&stage_lock);
        if (enough) return 1;
        StageChunk *k = stage_make(dir, STAGE_CHUNK);
        if (k) {
            plat_mutex_lock(&stage_lock);
            k->next = stage_idle[dir], stage_idle[dir] = k, stage_nidle[dir]++;
            plat_mutex_unlock(&stage_lock);
        } else if (!waited) {
            waited = 1;
            finish_and_collect();
        } else {
            return 0;
        }
    }
}

// Replay thread: a chunk of this submission with room left.
static StageChunk *stage_chunk(int dir) {
    StageJob *j = stage_open();
    if (j->chunks[dir] && j->chunks[dir]->used < j->chunks[dir]->size) return j->chunks[dir];
    StageChunk *k = stage_pop(dir);
    if (!k) k = stage_make(dir, STAGE_CHUNK);
    if (!k) rt_fatal("vk: no memory for the transient buffers of the staged mirrors (%s)", dir == STAGE_UP ? "up" : "down");   // stage_ready found too few
    k->used = 0, k->next = j->chunks[dir], j->chunks[dir] = k;
    return k;
}

static void stage_give_back(StageChunk *k, int dir) {
    plat_mutex_lock(&stage_lock);
    int keep = k->size == STAGE_CHUNK && stage_nidle[dir] < STAGE_KEEP;
    if (keep) k->next = stage_idle[dir], stage_idle[dir] = k, stage_nidle[dir]++;
    else stage_host -= k->size;
    plat_mutex_unlock(&stage_lock);
    if (keep) return;
    vmaDestroyBuffer(vk_ctx()->vma, k->buf, k->alloc);
    free(k);
}

// TOTK_WRITE_CENSUS: the write-backs of job j against guest memory, which does not have them yet.
static void stage_census(StageJob *j) {
    plat_mutex_lock_shared(&pool_lock);
    plat_mutex_lock(&stage_lock);
    int n = 0;
    for (int i = 0; i < j->n; i++) {   // without the ones of a pool finalized meanwhile
        const StageBack *b = &j->back[i];
        const pidx_ent *e = pidx_find(&pool_index, b->addr, b->size);
        if (!e || e->buf != b->r || b->r->storage_serial != b->serial) continue;
        uint64_t words = 0, pages = 0, hits = 0;
        write_diff(b->addr, b->addr + b->size, b->addr, b->src, &words, &pages, &hits);
        write_row_add(&wcensus->all, b->size, words, pages, hits), n++;
    }
    for (int k = 0; n == j->n && k < j->marks.n; k++) {
        const WriteMark *m = &j->marks.m[k];
        uint64_t words = 0, pages = 0, hits = 0, bytes = 0, end = m->addr + m->size;
        for (int i = 0; i < j->n; i++) {
            const StageBack *b = &j->back[i];
            uint64_t lo = m->addr > b->addr ? m->addr : b->addr, hi = end < b->addr + b->size ? end : b->addr + b->size;
            if (lo < hi) write_diff(lo, hi, b->addr, b->src, &words, &pages, &hits), bytes += hi - lo;
        }
        if (bytes) write_row_add(write_row(wcensus, m->tag), bytes, words, pages, hits);
    }
    j->marks.n = 0;
    plat_mutex_unlock(&stage_lock);
    plat_mutex_unlock_shared(&pool_lock);
}

// Whether [a, a + n) and [b, b + n) differ. Every word is looked at: the loop has no way out, so the compiler vectorises
// it, and 14 MiB of equal pages take 0.95 ms, as long as copying them (0.8 ms); Windows' memcmp takes 1.6 ms.
static int bytes_differ(const uint8_t *a, const uint8_t *b, uint64_t n) {
    uint64_t d = 0, i = 0;
    for (; i + 8 <= n; i += 8) {
        uint64_t x, y;
        memcpy(&x, a + i, 8), memcpy(&y, b + i, 8);
        d |= x ^ y;
    }
    for (; i < n; i++) d |= a[i] ^ b[i];
    return d != 0;
}

// Guest memory [addr, addr + n) gets the bytes of src that differ from its own, and only the pages they lie in are
// stamped as written. A shader that may store anywhere in a buffer marks all of it (vk_mem_gpu_wrote): the game appends to
// lists of 4 to 8 MiB whose filled part only the GPU knows, and in a battle over 99 % of the 6 to 19 MiB a frame that came
// back so were the bytes guest memory had. Writing those again made every page look written, by the write watch and by
// vk_gpu_written, and the next submission copied all of it into the mirror again. Returns the bytes of those pages.
static uint64_t bring_changed(uint64_t addr, const uint8_t *src, uint64_t n) {
    uint64_t changed = 0, end = addr + n;
    mem_prepare_range(addr, n);
    for (uint64_t a = addr, b; a < end; a = b) {
        b = (a & ~0xfffull) + 4096 < end ? (a & ~0xfffull) + 4096 : end;
        uint8_t *g = (uint8_t *)(uintptr_t)a;
        const uint8_t *s = src + (a - addr);
        if (!bytes_differ(g, s, b - a)) continue;
        mem_thaw(a, b - a);
        for (uint64_t i = 0; i < b - a; i += 64) {
            uint64_t k = b - a - i < 64 ? b - a - i : 64;
            if (bytes_differ(g + i, s + i, k)) memcpy(g + i, s + i, k);
        }
        vk_guest_written(a, b - a);
        changed += b - a;
    }
    return changed;
}

// What the GPU wrote into staged mirrors goes into guest memory; the GPU is done with it.
static void stage_bring(StageJob *j) {
    for (const StageChunk *k = j->chunks[STAGE_DOWN]; k; k = k->next)
        vmaInvalidateAllocation(vk_ctx()->vma, k->alloc, 0, k->used);   // a no-op on coherent memory
    if (j->marks.n) stage_census(j);
    uint64_t changed = 0;
    for (int i = 0; i < j->n; i++) {
        const StageBack *b = &j->back[i];
        plat_mutex_lock_shared(&pool_lock);
        const pidx_ent *e = pidx_find(&pool_index, b->addr, b->size);
        if (e && e->buf == b->r && b->r->storage_serial == b->serial)   // else finalized: the memory is the game's again
            changed += bring_changed(b->addr, b->src, b->size);
        plat_mutex_unlock_shared(&pool_lock);
    }
    if (!j->n) return;
    // From here on guest memory holds these writes and the ones before them: no copy leaves them out any more (staged_copy).
    plat_mutex_lock_shared(&pool_lock);
    plat_mutex_lock(&shadow_lock);
    for (int i = 0; i < j->n; i++) {
        const StageBack *b = &j->back[i];
        const pidx_ent *e = pidx_find(&pool_index, b->addr, b->size);
        if (e && e->buf == b->r && b->r->storage_serial == b->serial && (int32_t)(j->part - b->r->back_part) > 0)
            b->r->back_part = j->part;
    }
    plat_mutex_unlock(&shadow_lock);
    plat_mutex_unlock_shared(&pool_lock);
    plat_mutex_lock(&stage_lock);
    stage_changed += changed;
    plat_mutex_unlock(&stage_lock);
    j->n = 0;
}

static void stage_done(void *arg) {   // completion thread, the submission's first callback
    StageJob *j = arg;
    stage_bring(j);
    for (int dir = 0; dir < 2; dir++)
        for (StageChunk *k = j->chunks[dir], *next; k; k = next) next = k->next, stage_give_back(k, dir);
    free(j->back);
    free(j->marks.m);
    free(j);
}

// The mirror that was all pool r had goes (vk_mem_give_back), or no longer is all it has (shadow_late): guest memory gets
// what the GPU wrote into it, the parts sent of the submission being recorded included, whose callback is still to come. Their
// write-backs are recorded before the end of a submission by give_back alone (vk_exec.c), which waits for the GPU after them.
// The copies that follow take guest memory's bytes there, although those writes are not reported yet (spend).
// After a plain split (vk_sync_split) the write-backs of the submission's earlier parts are not recorded yet: what those
// parts wrote is not in guest memory, and the copies go on leaving it out (A-159).
static void stage_settle(PoolRec *r) {
    vk_sync_fence_wait(vk_sync_issued(), UINT64_MAX);   // the callbacks of the submissions before
    uint32_t back = sub_part - 1;
    if (stage_job && stage_fence == vk_sync_issued() + 1) {
        stage_bring(stage_job);
        if (stage_job->part) back = stage_job->part;
    }
    if ((int32_t)(back - r->back_part) > 0) r->back_part = back;
    r->blank = 0;
}

// Records the regions gathered for stage_from; to_mirror: out of it, else into it.
static int stage_flush(VkCommandBuffer cb, const PoolRec *r, int to_mirror) {
    if (!nstage_regions) return 0;
    if (to_mirror) {
        vmaFlushAllocation(vk_ctx()->vma, stage_from->alloc, 0, stage_from->used);   // a no-op on coherent memory
        vkCmdCopyBuffer(cb, stage_from->buf, r->mbuf, (uint32_t)nstage_regions, stage_regions);
    } else {
        vkCmdCopyBuffer(cb, r->mbuf, stage_from->buf, (uint32_t)nstage_regions, stage_regions);
    }
    nstage_regions = 0;
    return 1;
}

// Room for up to n bytes in a chunk of this submission, its offset in *at; what was gathered for another chunk is
// recorded first. Returns the bytes there is room for.
static uint64_t stage_take(VkCommandBuffer cb, const PoolRec *r, int dir, uint64_t n, uint64_t *at, int *rec) {
    StageChunk *k = stage_chunk(dir);
    if (k != stage_from) *rec += stage_flush(cb, r, dir == STAGE_UP), stage_from = k;
    if (nstage_regions == cstage_regions) grow((void **)&stage_regions, &cstage_regions, sizeof *stage_regions);
    if (n > k->size - k->used) n = k->size - k->used;
    *at = k->used;
    k->used += n;
    k->used = k->used + 15 < k->size ? (k->used + 15) & ~15ull : k->size;
    stage_moved[dir] += n;   // the replay's alone, but for the log's reset
    return n;
}

// shadow_lock held: the pages of guest [a, b), written by the CPU, were left out of a copy into the mirror. The next
// submission asks for them again: what the CPU writes into a page that stage_bring is done with, while it still is at the
// others, would never reach the mirror otherwise, for the write watch has told it already.
static void stage_again(uint64_t a, uint64_t b) {
    plat_mutex_lock(&gen_lock);
    stamp_range(a & ~0xfffull, b, ++gen_now);
    plat_mutex_unlock(&gen_lock);
}

// shadow_lock held: guest [a, b) on its way into the mirror, without the bytes of GPU writes not copied back yet (spend
// from index i on).
static void staged_copy(VkCommandBuffer cb, const PoolRec *r, uint64_t a, uint64_t b, int i, int *rec) {
    for (; i < nspend; i++)
        if (spend[i].lo < b && spend[i].hi > a && spend[i].part != spend_part && (int32_t)(spend[i].part - r->back_part) > 0) {
            if (spend[i].lo > a) staged_copy(cb, r, a, spend[i].lo, i + 1, rec);
            if (spend[i].hi < b) staged_copy(cb, r, spend[i].hi, b, i + 1, rec);
            stage_again(spend[i].lo > a ? spend[i].lo : a, spend[i].hi < b ? spend[i].hi : b);
            return;
        }
    while (a < b) {
        uint64_t at, n = stage_take(cb, r, STAGE_UP, b - a, &at, rec);
        memcpy(stage_from->map + at, (const void *)(uintptr_t)a, n);
        stage_regions[nstage_regions++] = (VkBufferCopy){at, a - r->import_lo, n};
        a += n;
    }
}

static int staged_blank(VkCommandBuffer cb, PoolRec *r) {   // a new mirror's zeros
    if (!r->blank) return 0;
    r->blank = 0;
    vkCmdFillBuffer(cb, r->mbuf, 0, VK_WHOLE_SIZE, 0);
    mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
             VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT);
    return 2;
}

// staged_up for many bytes: while the game loads it writes up to a GiB between two submissions. They go through one
// chunk of STAGE_BULK bytes, filled to the half each time, in upload batches that are waited for, not through as much host
// memory as there are bytes. The batches come before the prologue in queue order, and after all that was submitted. Where
// the memory for that chunk is refused, stage_spare does it, in smaller batches: no submission holds that one.
static void staged_bulk(PoolRec *r, const VkBufferCopy *a, int n) {
    StageJob *j = stage_open();
    StageChunk *big = stage_make(STAGE_UP, STAGE_BULK);
    if (!big) big = stage_spare;
    big->next = j->chunks[STAGE_UP], j->chunks[STAGE_UP] = big;   // stage_chunk gives it while it has room
    uint64_t done = 0;   // bytes of region i already gone
    int rec = 0;
    for (int i = 0; i < n;) {
        big->used = 0, stage_from = NULL, nstage_regions = 0;
        plat_mutex_lock_shared(&pool_lock);
        if (r->gone) i = n;
        plat_mutex_lock(&shadow_lock);
        for (uint64_t left = big->size / 2; left && i < n;) {
            uint64_t at = r->import_lo + a[i].srcOffset + done, len = a[i].size - done < left ? a[i].size - done : left;
            staged_copy(VK_NULL_HANDLE, r, at, at + len, 0, &rec);
            left -= len, done += len;
            if (done == a[i].size) done = 0, i++;
        }
        plat_mutex_unlock(&shadow_lock);
        plat_mutex_unlock_shared(&pool_lock);
        VkCommandBuffer cb = vk_upload_begin();
        mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, VK_ACCESS_2_MEMORY_WRITE_BIT, VK_PIPELINE_STAGE_2_ALL_TRANSFER_BIT,
                 VK_ACCESS_2_TRANSFER_READ_BIT | VK_ACCESS_2_TRANSFER_WRITE_BIT);
        staged_blank(cb, r);
        stage_flush(cb, r, 1);
        mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                 VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT);
        vk_upload_end();
        vk_upload_flush(1);
    }
    stage_from = NULL;
    j->chunks[STAGE_UP] = big->next;
    if (big != stage_spare) stage_give_back(big, STAGE_UP);
}

// The pages a partial mirror has just got hold their memory when this returns, not only when the next part runs.
static void partial_bound_now(void) {
    VkSemaphore sem;
    vk_queue_lock();
    uint64_t v = vk_mem_sparse_flush(&sem);
    vk_queue_unlock();
    VkSemaphoreWaitInfo wi = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO, .semaphoreCount = 1, .pSemaphores = &sem,
                              .pValues = &v};
    VkResult res = v ? vkWaitSemaphores(vk_ctx()->device, &wi, UINT64_MAX) : VK_SUCCESS;
    if (res != VK_SUCCESS) {
        vk_device_fault_report(res);
        rt_fatal("vk: the wait for a partial mirror's pages failed (%d)", (int)res);
    }
}

// The n regions of a (offsets from import_lo) from guest memory into the mirror. Returns the commands recorded. The
// guest memory is read under pool_lock: a pool finalized meanwhile has given it back (vk_pool_fini), maybe unmapped.
static int staged_up(VkCommandBuffer cb, PoolRec *r, const VkBufferCopy *a, int n) {
    uint64_t all = 0;
    for (int i = 0; i < n; i++) all += a[i].size;
    // A partial mirror's pages are bound with the part, so its copies are in the prologue as long as there is memory for them.
    int ready = (r->partial || all <= STAGE_BULK) && stage_ready(STAGE_UP, all + 16 * (uint64_t)n);
    if (!ready) {
        if (r->partial) partial_bound_now();
        return staged_bulk(r, a, n), 0;
    }
    int rec = staged_blank(cb, r);
    stage_from = NULL, nstage_regions = 0;
    plat_mutex_lock_shared(&pool_lock);
    plat_mutex_lock(&shadow_lock);
    for (int i = 0; i < n && !r->gone; i++)
        staged_copy(cb, r, r->import_lo + a[i].srcOffset, r->import_lo + a[i].srcOffset + a[i].size, 0, &rec);
    plat_mutex_unlock(&shadow_lock);
    plat_mutex_unlock_shared(&pool_lock);
    return rec + stage_flush(cb, r, 1);
}

// The n regions of a, GPU writes of this submission, out of the mirror, on their way to guest memory (stage_done).
static int staged_down(VkCommandBuffer cb, PoolRec *r, const VkBufferCopy *a, int n) {
    int rec = 0;
    uint64_t all = 0;
    for (int i = 0; i < n; i++) all += a[i].size + 16;
    stage_ready(STAGE_DOWN, all);
    stage_from = NULL, nstage_regions = 0;
    for (int i = 0; i < n; i++)
        for (uint64_t off = a[i].srcOffset, end = off + a[i].size; off < end;) {
            uint64_t at, len = stage_take(cb, r, STAGE_DOWN, end - off, &at, &rec);
            stage_regions[nstage_regions++] = (VkBufferCopy){off, at, len};
            StageJob *j = stage_job;
            j->part = spend_part;
            if (j->n == j->cap) grow((void **)&j->back, &j->cap, sizeof *j->back);
            j->back[j->n++] = (StageBack){r, r->storage_serial, r->import_lo + off, len, stage_from->map + at};
            off += len;
        }
    return rec + stage_flush(cb, r, 0);
}

// The first copy into a staged mirror: zeros (a pool's memory starts zeroed, and a page nothing ever wrote still is),
// then every page written since the write watch began. mirror_create has just asked it, so every one is stamped.
static void staged_first(PoolRec *r) {
    uint64_t lo = r->import_lo, hi = r->import_hi, pages = 0;
    r->blank = 1;
    range_add(&pend, &npend, &cpend, r, 0, hi - lo < 4096 ? hi - lo : 4096);   // the zeros go in with the pool's copies
    plat_mutex_lock_shared(&gen_lock);
    for (uint64_t k = lo >> SNAP_SHIFT; k <= (hi - 1) >> SNAP_SHIFT; k++) {
        uint64_t a = k << SNAP_SHIFT, b = a + (1ull << SNAP_SHIFT);
        if (a < lo) a = lo;
        if (b > hi) b = hi;
        const uint32_t *ch = gen_chunk[a >> GEN_CHUNK_SHIFT];
        if (!reg_max[k] || !ch) continue;
        for (uint64_t x = a; x < b; x += 1ull << GEN_PAGE_SHIFT)
            if (ch[(x >> GEN_PAGE_SHIFT) & (GEN_PER_CHUNK - 1)])
                range_add(&pend, &npend, &cpend, r, x - lo, 1ull << GEN_PAGE_SHIFT), pages++;
    }
    plat_mutex_unlock_shared(&gen_lock);
    mrep.first_n++, mrep.first_bytes += pages << GEN_PAGE_SHIFT;
    rt_log("mem: pool %#llx+%#llx: the mirror alone, no copy in system memory; %.1f MiB of it written so far",
           (unsigned long long)r->lo, (unsigned long long)r->size, (pages << GEN_PAGE_SHIFT) / 1048576.0);
}

// Replay thread: a staged pool gets shadow storage after all, or where there is none its import. Its first GPU use found
// no mirror for it, or (a partial mirror) an access its pages cannot hold: guest memory then gets every GPU write sent so
// far first (stage_settle). One left in the submission's transient memory would reach guest memory at the fence and be put
// back by the shadow's older bytes.
static void shadow_late(PoolRec *r, const char *why) {
    if (r->staged == ST_ON) stage_settle(r);
    PoolRec t = *r;   // made aside: other threads resolve addresses of the pool meanwhile
    int ok = shadow_pool(vk_ctx(), &t, r->lo, r->size) || import_last(vk_ctx(), &t, r->lo, r->size);
    if (!ok && r->mstate == MS_ON) {   // the mirror goes on alone; what its pages cannot hold is left out
        r->no_shadow = 1;
        rt_log("mem: pool %#llx+%#llx: %s, and there is no memory for shadow storage: such accesses are left out",
               (unsigned long long)r->lo, (unsigned long long)r->size, why);
        return;
    }
    plat_mutex_lock(&pool_lock);
    if (ok) {
        r->buf = t.buf, r->salloc = t.salloc, r->smap = t.smap, r->swc = t.swc, r->sgen = t.sgen;
        r->schunk = t.schunk, r->schunk_map = t.schunk_map, r->nschunk = t.nschunk;
        r->mem = t.mem, r->nx = t.nx, r->xstride = t.xstride, r->xlen = t.xlen, r->xbuf = t.xbuf, r->xmem = t.xmem;
        r->import_lo = t.import_lo, r->import_hi = t.import_hi, r->not_imported = t.not_imported;
        plat_dec32(&n_imports);   // counted when the pool was made
    }
    r->staged = ST_NONE;
    __atomic_add_fetch(&pool_gen, 1, __ATOMIC_RELEASE);   // resolves kept by every thread have no buffer for it
    plat_mutex_unlock(&pool_lock);
    plat_dec32(&n_staged);
    __atomic_add_fetch(&mirror_gen, 1, __ATOMIC_RELEASE);
    rt_log("mem: pool %#llx+%#llx: %s: %s", (unsigned long long)r->lo, (unsigned long long)r->size, why,
           r->smap ? "it has shadow storage" : ok ? "no shadow storage either, so it is imported" :
           "no GPU buffer, and no memory for shadow storage");
    pool_way(r, ok && !r->smap ? "neither its mirror nor shadow storage could be made for what reads it" : why);
    if (!ok) plat_inc32(&n_import_failures);
}

static void staged_log(uint64_t frame) {
    if (!__atomic_load_n(&n_staged, __ATOMIC_RELAXED)) return;
    plat_mutex_lock(&stage_lock);
    rt_log("mem: staged mirrors at frame %llu: %d pools without a buffer in system memory; since the last: %.1f MiB in, "
           "%.1f MiB back (%.1f MiB in pages they changed); transient host memory %.0f MiB (%.0f MiB at most)",
           (unsigned long long)frame, n_staged, stage_moved[STAGE_UP] / 1048576.0, stage_moved[STAGE_DOWN] / 1048576.0,
           stage_changed / 1048576.0, stage_host / 1048576.0, stage_peak / 1048576.0);
    stage_moved[STAGE_UP] = stage_moved[STAGE_DOWN] = stage_changed = 0;
    static uint64_t last;
    if (wcensus) write_census_log(wcensus, frame, frame > last ? (double)(frame - last) : 1.0, plat_exe_base());
    last = frame;
    plat_mutex_unlock(&stage_lock);
}

// vk_mem_shutdown: the device is idle and every callback has run.
static void stage_shutdown(VkCtx *c) {
    for (int dir = 0; dir < 2; dir++)
        for (StageChunk *k = stage_idle[dir], *next; k; k = next) next = k->next, vmaDestroyBuffer(c->vma, k->buf, k->alloc), free(k);
    stage_idle[0] = stage_idle[1] = NULL, stage_nidle[0] = stage_nidle[1] = 0;
    if (stage_spare) vmaDestroyBuffer(c->vma, stage_spare->buf, stage_spare->alloc), free(stage_spare);
    stage_spare = NULL;
    stage_job = NULL, stage_fence = 0, stage_host = 0;
    n_staged = 0;
}

// Records the ranges as one vkCmdCopyBuffer per pool, overlapping and adjacent ranges merged; to_mirror: buf -> mbuf,
// else mbuf -> buf. Returns the commands recorded; adds what they move to *bytes and *copies.
static int copy_ranges(VkCommandBuffer cb, MRange *a, int n, int to_mirror, uint64_t *bytes, uint64_t *copies) {
    qsort(a, (size_t)n, sizeof *a, range_cmp);
    int rec = 0;
    for (int i = 0; i < n;) {
        PoolRec *r = a[i].r;
        uint64_t lim = r->import_hi - r->import_lo;
        int k = 0;
        for (; i < n && a[i].r == r; i++) {
            uint64_t lo = a[i].off, hi = a[i].off + a[i].size;
            if (hi > lim) hi = lim;
            if (lo >= hi) continue;
            if (k && lo <= mregions[k - 1].srcOffset + mregions[k - 1].size) {
                uint64_t end = mregions[k - 1].srcOffset + mregions[k - 1].size;
                if (hi > end) mregions[k - 1].size += hi - end;
                continue;
            }
            if (k == cregions) grow((void **)&mregions, &cregions, sizeof *mregions);
            mregions[k++] = (VkBufferCopy){lo, lo, hi - lo};
        }
        if (!k) continue;
        if (r->staged) rec += to_mirror ? staged_up(cb, r, mregions, k) : staged_down(cb, r, mregions, k);
        else if (r->nx) rec += copy_parts(cb, r, mregions, k, to_mirror);
        else if (to_mirror) vkCmdCopyBuffer(cb, r->buf, r->mbuf, (uint32_t)k, mregions), rec++;
        else vkCmdCopyBuffer(cb, r->mbuf, r->buf, (uint32_t)k, mregions), rec++;
        for (int j = 0; j < k; j++) *bytes += mregions[j].size;
        *copies += (uint64_t)k;
    }
    return rec;
}

static void mbarrier(VkCommandBuffer cb, VkPipelineStageFlags2 ss, VkAccessFlags2 sa, VkPipelineStageFlags2 ds,
                     VkAccessFlags2 da) {
    VkMemoryBarrier2 mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2, .srcStageMask = ss, .srcAccessMask = sa,
                           .dstStageMask = ds, .dstAccessMask = da};
    VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &mb};
    vkCmdPipelineBarrier2(cb, &di);
}

static void refuse(PoolRec *r, int why, const char *what) {
    r->mstate = MS_REFUSED;
    uint64_t n = r->import_hi - r->import_lo;
    if (plat_inc64(&m_refused_n[why]) <= 4) {
        char f[160];
        flag_names(r->flags, f, sizeof f);
        rt_log("mem: pool %#llx+%#llx (%s) %s: %s", (unsigned long long)r->lo, (unsigned long long)r->size, f,
               r->staged ? "gets no mirror" : "stays imported", what);
    }
    plat_add64(&m_refused_bytes[why], (int64_t)n);
    if (!r->staged) pool_way(r, what);   // else shadow_late says it
}

static void mlist_add(PoolRec *r) {
    plat_mutex_lock(&pool_lock);
    if (nm == mcap) grow((void **)&mlist, &mcap, sizeof *mlist);
    int at = nm;
    while (at > 0 && mlist[at - 1]->import_lo > r->import_lo) at--;
    memmove(mlist + at + 1, mlist + at, (size_t)(nm - at) * sizeof *mlist);
    mlist[at] = r;
    nm++;
    plat_mutex_unlock(&pool_lock);
}

// ---------------------------------------------------------------- partial mirror (GitHub #74)
// A pool whose whole mirror does not fit (the game's 4655 MiB pool on a 6 GB card, whose budget is 5226 MiB) gets a
// sparse buffer of its size instead, with device-local pages bound only where the replay uses it: VK_MEM_USE and
// VK_MEM_PICK carry the bytes an access covers, and a battle binds about 80 MiB of that pool. Offsets stay those of the
// imported buffer, so the whole mirror's rules hold per page: a page is copied from guest memory in the prologue of the
// part that bound it, the CPU's writes reach resident pages through mirror_sync and the flush ranges, and the GPU's
// writes go back at the end of the submission. The binds go to the graphics queue (vkQueueBindSparse) right before the
// part that needs them, and every part waits for the last bind batch (vk_mem_sparse_flush). When the pages would pass
// the room the VRAM budget leaves (a whole mirror's own headroom, budget / 8, kept), pages that no unfinished submission
// used are unbound, least recently used first, and their memory is freed once the unbind is done; what is still over
// the room is bound anyway (video memory over its budget is the driver's to page). Every access of a submission must
// see the others' writes in order, and an access through the imported buffer beside others through the mirror would
// not (the mirror's writes reach guest memory only at the end of the submission): so within a submission a pool's bytes have
// one way. When a page cannot be allocated at all the whole pool goes over to its own buffer and the mirror rests
// (partial_refused); only an indexed indirect draw's indices, whose length is the GPU's, may be read there beside the
// mirror, as long as nothing was written into it (vk_mem_use_unsized). TOTK_PARTIAL_MIRROR=0 leaves such pools imported; TOTK_PARTIAL_MB sets the room (a test switch).
#define PARTIAL_SHIFT 16               // at least 64 KiB, the sparse page of the desktop GPUs
typedef struct PPage {
    VmaAllocation a;                   // NULL: not resident
    uint32_t last;                     // msub of the last submission that used it
    int32_t pend;                      // its entry in the pool's pb, -1 none
} PPage;
typedef struct { VmaAllocation a; uint64_t val; } PFree;   // freed once psem reaches val (0: its unbind is not sent yet)
typedef struct { uint32_t age; uint32_t i; PoolRec *r; } PCand;

static int partial_state;              // 0 not checked yet, 1 available, -1 not
static VkSemaphore psem;               // timeline: each bind batch signals the next value
static uint64_t pval;                  // replay: the value of the last batch sent
static volatile int64_t president;     // bytes of resident pages, every partial pool
static uint64_t pcap;                  // replay: the room for them
static PoolRec **plist;                // plist_lock: live partial pools (eviction)
static int npl, cpl;
static PlatMutex plist_lock = PLAT_MUTEX_INIT;
static PoolRec **ppend;                // replay: pools with binds for the next batch
static int nppend, cppend;
static PFree *pfree;                   // replay: the memory of unbound pages
static int npfree, cpfree;
static uint64_t sub_fence[256];        // replay: the timeline value of submission msub, by msub & 255
static VkSparseBufferMemoryBindInfo *pinfo;
static int cpinfo;
static MRange *ptmp;                   // replay: partial_filter's output
static int nptmp, cptmp;
static volatile int64_t p_binds, p_unbinds, p_fallback, p_batches, p_evictions;

static int partial_available(VkCtx *c) {
    if (partial_state) return partial_state > 0;
    partial_state = -1;
    const char *e = cfg_get("TOTK_PARTIAL_MIRROR");
    if (e && !strcmp(e, "0")) {
        rt_log("mem: no partial mirror (TOTK_PARTIAL_MIRROR=0)");
        return 0;
    }
    VkPhysicalDeviceFeatures f;
    vkGetPhysicalDeviceFeatures(c->phys, &f);   // vk_device.c enables every supported feature
    VkQueueFamilyProperties qp[32];
    uint32_t nq = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(c->phys, &nq, qp);
    int queue = c->gfx_family < nq && (qp[c->gfx_family].queueFlags & VK_QUEUE_SPARSE_BINDING_BIT);
    if (!f.sparseBinding || !f.sparseResidencyBuffer || !queue) {
        rt_log("mem: no partial mirror: sparseBinding %d, sparseResidencyBuffer %d, sparse binds on the graphics queue %d",
               (int)f.sparseBinding, (int)f.sparseResidencyBuffer, queue);
        return 0;
    }
    VkSemaphoreTypeCreateInfo t = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_TYPE_CREATE_INFO,
                                   .semaphoreType = VK_SEMAPHORE_TYPE_TIMELINE};
    VkSemaphoreCreateInfo si = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO, .pNext = &t};
    if (vkCreateSemaphore(c->device, &si, NULL, &psem) != VK_SUCCESS) {
        rt_log("mem: no partial mirror: its semaphore could not be made");
        return 0;
    }
    partial_state = 1;
    return 1;
}

// The bytes partial pools may keep resident: what the VRAM budget leaves beside an eighth of it, with the pages already
// resident (they are in `used`).
static uint64_t partial_room(void) {
    const char *mb = cfg_get("TOTK_PARTIAL_MB");
    if (mb && *mb) return strtoull(mb, NULL, 10) << 20;
    uint64_t used, budget, have = (uint64_t)__atomic_load_n(&president, __ATOMIC_RELAXED);
    int exact;
    if (!vk_mem_vram(&used, &budget, &exact) || !budget) return (256ull << 20) > have ? 256ull << 20 : have;
    return (used + budget / 8 < budget ? budget - used - budget / 8 : 0) + have;
}

// least: room it gets in any case (a whole mirror just given back leaves more than the budget says at that moment).
static int partial_create(PoolRec *r, uint64_t n, const char *why, uint64_t least) {
    VkCtx *c = vk_ctx();
    if (!partial_available(c)) return 0;
    uint64_t room = partial_room();
    if (room < least) room = least;
    if (room < (64ull << 20)) {
        rt_log("mem: pool %#llx+%#llx: no partial mirror either, %.0f MiB of VRAM room", (unsigned long long)r->lo,
               (unsigned long long)r->size, room / 1048576.0);
        return 0;
    }
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                             .flags = VK_BUFFER_CREATE_SPARSE_BINDING_BIT | VK_BUFFER_CREATE_SPARSE_RESIDENCY_BIT,
                             .size = n, .usage = pool_usage(c), .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VkBuffer b;
    VkResult res = vkCreateBuffer(c->device, &bi, NULL, &b);
    if (res != VK_SUCCESS) {
        rt_log("mem: no partial mirror: a sparse buffer of %.1f MiB could not be made (%d)", n / 1048576.0, (int)res);
        return 0;
    }
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(c->device, b, &req);
    uint32_t sh = 0;
    while (sh < 63 && (1ull << sh) < req.alignment) sh++;
    if (!req.alignment || (1ull << sh) != req.alignment || sh < 12 || sh > 21 || (req.size & (req.alignment - 1)) ||
        req.size < n || !req.memoryTypeBits) {
        rt_log("mem: no partial mirror: sparse pages of %llu bytes, %llu in all, memory types %#x",
               (unsigned long long)req.alignment, (unsigned long long)req.size, req.memoryTypeBits);
        vkDestroyBuffer(c->device, b, NULL);
        return 0;
    }
    // RADV's sparse pages are 4 KiB: a Steam Deck bound 27,000 of them one by one for 107 MiB (GitHub #92). The last page
    // ends with the buffer.
    if (sh < PARTIAL_SHIFT) sh = PARTIAL_SHIFT;
    uint64_t npg = (req.size + (1ull << sh) - 1) >> sh;
    PPage *pg = calloc((size_t)npg, sizeof *pg);
    if (!pg) rt_fatal("vk: out of memory (partial mirror pages)");
    for (uint64_t i = 0; i < npg; i++) pg[i].pend = -1;
    r->pg = pg, r->npg = npg, r->pgshift = sh, r->psize = req.size, r->ptypes = req.memoryTypeBits, r->partial = 1;
    r->mbuf = b, r->malloc_ = NULL;
    pcap = room;
    mlist_add(r);
    plat_mutex_lock(&plist_lock);
    if (npl == cpl) grow((void **)&plist, &cpl, sizeof *plist);
    plist[npl++] = r;
    plat_mutex_unlock(&plist_lock);
    r->acc_sub = msub;
    r->mstate = MS_ON;
    plat_inc64(&m_live_n);
    char f[160];
    flag_names(r->flags, f, sizeof f);
    rt_log("mem: pool %#llx+%#llx (%s) gets a partial mirror: %s; device-local pages of %llu KiB where it is used, up "
           "to %.0f MiB now%s", (unsigned long long)r->lo, (unsigned long long)r->size, f, why, (1ull << sh) >> 10,
           room / 1048576.0, r->staged ? "; no copy of the pool in system memory" : "");
    pool_way(r, why);
    return 1;
}

// pool_lock exclusive (mirror_forget): no more evictions from it.
static void partial_forget(PoolRec *r) {
    plat_mutex_lock(&plist_lock);
    for (int i = 0; i < npl; i++)
        if (plist[i] == r) { plist[i] = plist[--npl]; break; }
    plat_mutex_unlock(&plist_lock);
}

// destroy_rec, the GPU done with the pool: its pages and its buffer.
static void partial_free(VkCtx *c, PoolRec *r) {
    for (uint64_t i = 0; i < r->npg; i++)
        if (r->pg[i].a) {
            vmaFreeMemory(c->vma, r->pg[i].a);
            plat_add64(&president, -(int64_t)(1ull << r->pgshift));
        }
    if (r->mbuf) vkDestroyBuffer(c->device, r->mbuf, NULL);
    r->mbuf = VK_NULL_HANDLE;
    free(r->pg);
    free(r->pb);
}

// Page i's bind (mem) or unbind (VK_NULL_HANDLE) for the next batch; a later one for the same page replaces it.
static void pb_put(PoolRec *r, uint64_t i, VkDeviceMemory mem, VkDeviceSize off) {
    uint64_t at = i << r->pgshift, ps = 1ull << r->pgshift;
    VkSparseMemoryBind b = {.resourceOffset = at, .size = r->psize - at < ps ? r->psize - at : ps, .memory = mem,
                            .memoryOffset = off};
    if (r->pg[i].pend >= 0) {
        r->pb[r->pg[i].pend] = b;
        return;
    }
    if (!r->npb) {
        if (nppend == cppend) grow((void **)&ppend, &cppend, sizeof *ppend);
        ppend[nppend++] = r;
    }
    if (r->npb == r->cpb) grow((void **)&r->pb, &r->cpb, sizeof *r->pb);
    r->pg[i].pend = r->npb;
    r->pb[r->npb++] = b;
}

static VkResult page_bind(VkCtx *c, PoolRec *r, uint64_t i) {
    uint64_t ps = 1ull << r->pgshift;
    VkMemoryRequirements req = {.size = ps, .alignment = ps, .memoryTypeBits = r->ptypes};
    VmaAllocationCreateInfo ai = {.requiredFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT};
    VmaAllocation a;
    VmaAllocationInfo info;
    VkResult res = vmaAllocateMemory(c->vma, &req, &ai, &a, &info);
    if (res != VK_SUCCESS) return res;
    r->pg[i].a = a;
    pb_put(r, i, info.deviceMemory, info.offset);
    range_add(&pend, &npend, &cpend, r, i << r->pgshift, ps);   // its bytes, in the prologue (copy_ranges clips the end)
    plat_add64(&president, (int64_t)ps);
    plat_inc64(&p_binds);
    mrep.first_n++, mrep.first_bytes += ps;
    return VK_SUCCESS;
}

static void page_unbind(PoolRec *r, uint64_t i) {
    if (npfree == cpfree) grow((void **)&pfree, &cpfree, sizeof *pfree);
    pfree[npfree++] = (PFree){r->pg[i].a, 0};
    r->pg[i].a = NULL;
    pb_put(r, i, VK_NULL_HANDLE, 0);
    plat_add64(&president, -(int64_t)(1ull << r->pgshift));
    plat_inc64(&p_unbinds);
}

// Submission s has finished, its callbacks included (the fences done reach `done`): with a staged mirror guest memory has
// what it wrote only then. Older than the ring: its value is not above the ring's oldest one.
static int sub_done(uint32_t s, uint64_t done) {
    uint32_t age = msub - s;
    if (!age) return 0;
    if (age >= 256) s = msub - 255;
    uint64_t f = sub_fence[s & 255];
    return f && f <= done;
}

static int pcand_cmp(const void *x, const void *y) {   // the longest unused first
    const PCand *a = x, *b = y;
    return a->age < b->age ? 1 : a->age > b->age ? -1 : 0;
}

// Unbinds pages no unfinished submission used, the longest unused first, until `want` bytes are free, and at least an
// eighth of the room so that evictions come in batches. Returns 1 when `want` bytes were freed.
static int partial_evict(uint64_t want) {
    uint64_t done = vk_sync_fence_done();
    uint64_t goal = want > pcap / 8 ? want : pcap / 8, freed = 0;
    PCand *cand = NULL;
    int nc = 0, cc = 0;
    plat_mutex_lock(&plist_lock);
    for (int k = 0; k < npl; k++) {
        PoolRec *r = plist[k];
        for (uint64_t i = 0; i < r->npg; i++)
            if (r->pg[i].a && sub_done(r->pg[i].last, done)) {
                if (nc == cc) grow((void **)&cand, &cc, sizeof *cand);
                cand[nc++] = (PCand){msub - r->pg[i].last, (uint32_t)i, r};
            }
    }
    if (nc) qsort(cand, (size_t)nc, sizeof *cand, pcand_cmp);
    for (int j = 0; j < nc && freed < goal; j++) {
        freed += 1ull << cand[j].r->pgshift;
        page_unbind(cand[j].r, cand[j].i);
    }
    plat_mutex_unlock(&plist_lock);
    free(cand);
    plat_inc64(&p_evictions);
    return freed >= want;
}

// The memory of pages whose unbind is done goes back to VMA.
static void partial_reclaim(VkCtx *c) {
    uint64_t sv = 0;
    vkGetSemaphoreCounterValue(c->device, psem, &sv);
    int w = 0;
    for (int i = 0; i < npfree; i++)
        if (pfree[i].val && pfree[i].val <= sv) vmaFreeMemory(c->vma, pfree[i].a);
        else pfree[w++] = pfree[i];
    npfree = w;
}

// No memory for page i of a staged mirror. An imported pool is read where it is then, but this one has nothing beside its
// mirror, and shadow storage would take as much memory as the whole pool for the rest of the run. So the memory of pages
// unbound before comes back first, then that of the longest unused ones, those of submissions still on their way last:
// their unbinds go to the queue now and are waited for. No command recorded so far names a page that goes: the ones this
// submission used stay (sub_done), and once only they are left it is not tried again for this submission.
static uint32_t pages_out;             // replay: that submission (msub)
static VkResult page_again(VkCtx *c, PoolRec *r, uint64_t i, VkResult res) {
    mem_short(res);   // the whole mirrors go too, at the next command
    uint64_t have = (uint64_t)__atomic_load_n(&president, __ATOMIC_RELAXED);
    if (have < pcap) pcap = have;   // what is resident is all that fits now: evictions take an eighth of that, not of the budget
    for (int step = 0; step < 3 && res != VK_SUCCESS && pages_out != msub; step++) {
        if (step == 2) finish_and_collect();
        if (step) partial_evict(1ull << r->pgshift);
        if (npfree) partial_bound_now(), partial_reclaim(c);
        else if (step < 2) continue;
        res = page_bind(c, r, i);
    }
    if (res != VK_SUCCESS) pages_out = msub;
    return res;
}

static int partial_fallback(const PoolRec *r, uint64_t off, uint64_t len, const char *why) {
    if (plat_inc64(&p_fallback) <= 8)
        rt_log("mem: partial mirror: %.1f MiB at offset %#llx of pool %#llx stay on the imported buffer: %s",
               len / 1048576.0, (unsigned long long)off, (unsigned long long)r->lo, why);
    return 0;
}

// Replay thread: makes [off, off + len) of the pool resident; 0 when the access must keep the imported buffer.
// An access that cannot fit (its span is larger than the whole room) or whose pages cannot all be allocated keeps the
// imported buffer at once. Until 0.4.2 such an access (on a 4 GB card, 3715 MiB to the pool's end) bound pages until the
// memory ran out, then evicted the pages it had just bound (their `last` was set only after the loop, so they looked
// unused), and tried again, which could not work: an unbound page's memory goes back to VMA only after its unbind batch
// has run. That repeated at every draw of the effect: 147,822 pages bound and unbound and 2,031 evictions, and the
// picture stopped for 3 to 4 seconds while the game went on (GitHub #102). That access was an indirect draw's index
// buffer, whose length was guessed from arguments the GPU had not written yet; it ends with the game's index buffer now
// (vk_exec_draw.c op_draw_idx_ind), so a span this large is not expected any more.
static int partial_touch(PoolRec *r, uint64_t off, uint64_t len) {
    uint64_t lim = r->import_hi - r->import_lo;
    if (off >= lim) return partial_fallback(r, off, len, "outside the pool");
    if (!len) len = 1;   // an empty access (a draw of no indices): its first page, so that it stays on the mirror
    if (len > lim - off) len = lim - off;
    uint64_t sh = r->pgshift, p0 = off >> sh, p1 = (off + len - 1) >> sh, need = 0;
    for (uint64_t p = p0; p <= p1; p++) {
        if (!r->pg[p].a) need += 1ull << sh;
        else r->pg[p].last = msub;   // in use by this submission: no eviction for this access takes it
    }
    if (need) {
        uint64_t have = (uint64_t)__atomic_load_n(&president, __ATOMIC_RELAXED), span = (p1 - p0 + 1) << sh;
        if (have + need > pcap) {
            pcap = partial_room();
            // A span the whole room cannot hold would only push out pages the GPU needs, its own included.
            if (span > pcap) return partial_fallback(r, off, len, "larger than the room for its pages");
            if (have + need > pcap) partial_evict(have + need - pcap);   // what is left over is bound anyway
        }
        VkCtx *c = vk_ctx();
        for (uint64_t p = p0; p <= p1; p++) {
            if (r->pg[p].a) continue;
            // No memory for a page: what an eviction frees comes back only after its unbind batch, so this access
            // keeps the imported buffer; the pages bound so far stay for the accesses that follow. A staged mirror has
            // no such buffer, and waits for the batch (page_again).
            VkResult res = page_bind(c, r, p);
            if (res != VK_SUCCESS && r->staged) res = page_again(c, r, p, res);
            if (res != VK_SUCCESS) return partial_fallback(r, off, len, "no video memory for its pages");
            r->pg[p].last = msub;
        }
    }
    return 1;
}

// The prologue's copies into partial mirrors, cut to the pages resident now (evictions after the copies were queued).
static void partial_filter(void) {
    int any = 0;
    for (int i = 0; i < npend && !any; i++) any = pend[i].r->partial;
    if (!any) return;
    nptmp = 0;
    for (int i = 0; i < npend; i++) {
        MRange m = pend[i];
        PoolRec *r = m.r;
        if (!r->partial) {
            range_add(&ptmp, &nptmp, &cptmp, r, m.off, m.size);
            continue;
        }
        uint64_t sh = r->pgshift, end = m.off + m.size;
        for (uint64_t a = m.off; a < end;) {
            uint64_t p = a >> sh, b = (p + 1) << sh;
            if (b > end) b = end;
            if (p < r->npg && r->pg[p].a) range_add(&ptmp, &nptmp, &cptmp, r, a, b - a);
            a = b;
        }
    }
    MRange *t = pend;
    int tc = cpend;
    pend = ptmp, npend = nptmp, cpend = cptmp;
    ptmp = t, cptmp = tc, nptmp = 0;
}

// Queue lock held: one batch, the binds of n pools. It waits for the one before: batches may finish out of order, and a
// timeline only goes up. One that is refused has changed nothing (its value was never signalled).
static VkResult sparse_send(VkCtx *c, const VkSparseBufferMemoryBindInfo *bi, int n) {
    uint64_t v = pval + 1, prev = pval;
    VkTimelineSemaphoreSubmitInfo ts = {.sType = VK_STRUCTURE_TYPE_TIMELINE_SEMAPHORE_SUBMIT_INFO,
                                        .waitSemaphoreValueCount = prev ? 1u : 0u, .pWaitSemaphoreValues = &prev,
                                        .signalSemaphoreValueCount = 1, .pSignalSemaphoreValues = &v};
    VkBindSparseInfo bs = {.sType = VK_STRUCTURE_TYPE_BIND_SPARSE_INFO, .pNext = &ts,
                           .waitSemaphoreCount = prev ? 1u : 0u, .pWaitSemaphores = &psem,
                           .bufferBindCount = (uint32_t)n, .pBufferBinds = bi,
                           .signalSemaphoreCount = 1, .pSignalSemaphores = &psem};
    VkResult res = vkQueueBindSparse(c->gfx_queue, 1, &bs, VK_NULL_HANDLE);
    if (res == VK_SUCCESS) pval = v, plat_inc64(&p_batches);
    return res;
}

// Queue lock held: the n entries of r's list from at on, in halves as long as there is no memory for them. One that is
// refused alone is tried for BIND_TRY_NS more, while what was retired is freed and other programs may give memory back.
// Then the game ends, with the result as its reason: the commands that use the page are recorded, the GPU would read zeros
// there, and what it makes of them, and the write-back of the page itself, would go into the game's memory.
#define BIND_TRY_NS 5000000000ull
static VkResult sparse_pieces(VkCtx *c, PoolRec *r, int at, int n) {
    if (n <= 0) return VK_SUCCESS;
    VkSparseBufferMemoryBindInfo one = {r->mbuf, (uint32_t)n, r->pb + at};
    VkResult res = sparse_send(c, &one, 1);
    if (!mem_short(res)) return res;
    if (n > 1) {
        res = sparse_pieces(c, r, at, n / 2);
        return res == VK_SUCCESS ? sparse_pieces(c, r, at + n / 2, n - n / 2) : res;
    }
    for (uint64_t t0 = kern_now_ns(); mem_short(res) && kern_now_ns() - t0 < BIND_TRY_NS; res = sparse_send(c, &one, 1)) {
        plat_sleep_ms(10);
        vk_mem_collect_try();   // not waited for: who holds the upload lock may want the queue's
        partial_reclaim(c);
    }
    return res;
}

// Queue lock held; there was no memory for the batch (A-149: the game ended here). The GPU finishes what it has, the memory
// of pages unbound before goes back, and the batch goes in pieces, what gives memory back first.
static VkResult sparse_again(VkCtx *c, VkResult res) {
    static int told;
    if (told++ < 8)
        rt_log("mem: partial mirror: the driver has no memory to bind pages (%d): they go in pieces, after the GPU is done", (int)res);
    vkQueueWaitIdle(c->gfx_queue);
    vk_mem_collect_try();
    partial_reclaim(c);
    res = VK_SUCCESS;
    for (int unbinds = 1; unbinds >= 0; unbinds--)
        for (int k = 0; k < nppend && res == VK_SUCCESS; k++) {
            PoolRec *r = ppend[k];
            int w = 0;   // the unbinds come first in the list, and have been sent when the binds' turn comes
            for (int j = 0; j < r->npb; j++)
                if (!r->pb[j].memory) {
                    VkSparseMemoryBind b = r->pb[j];
                    r->pb[j] = r->pb[w], r->pb[w++] = b;
                }
            res = unbinds ? sparse_pieces(c, r, 0, w) : sparse_pieces(c, r, w, r->npb - w);
        }
    return res;
}

uint64_t vk_mem_sparse_flush(VkSemaphore *sem) {
    *sem = psem;
    if (!nppend) return pval;   // every part waits for the last batch: batches are not ordered with the parts
    VkCtx *c = vk_ctx();
    while (cpinfo < nppend) grow((void **)&pinfo, &cpinfo, sizeof *pinfo);
    for (int k = 0; k < nppend; k++)
        pinfo[k] = (VkSparseBufferMemoryBindInfo){ppend[k]->mbuf, (uint32_t)ppend[k]->npb, ppend[k]->pb};
    VkResult res = sparse_send(c, pinfo, nppend);
    if (mem_short(res)) res = sparse_again(c, res);
    if (res != VK_SUCCESS) {
        vk_device_fault_report(res);
        rt_fatal("vk: vkQueueBindSparse of %d pools failed (%d)", nppend, (int)res);
    }
    for (int k = 0; k < nppend; k++) {
        PoolRec *r = ppend[k];
        for (int j = 0; j < r->npb; j++) r->pg[r->pb[j].resourceOffset >> r->pgshift].pend = -1;
        r->npb = 0;
    }
    nppend = 0;
    partial_reclaim(c);
    for (int i = 0; i < npfree; i++)
        if (!pfree[i].val) pfree[i].val = pval;
    return pval;
}

// A GPU write through the imported buffer (a span the pages could not cover): the resident pages it overlaps are
// copied again at the start of the next submission, after it (pstale, vk_mem_mirror_begin).
static MRange *pstale;
static int npstale, cpstale;
static void partial_stale(PoolRec *r, uint64_t off, uint64_t size) {
    uint64_t lim = r->import_hi - r->import_lo;
    if (off >= lim) return;
    if (size > lim - off) size = lim - off;
    uint64_t sh = r->pgshift;
    for (uint64_t p = off >> sh, e = (off + size - 1) >> sh; p <= e; p++)
        if (r->pg[p].a) range_add(&pstale, &npstale, &cpstale, r, p << sh, 1ull << sh);
}

static void partial_stale_queue(void) {
    if (!npstale) return;
    plat_mutex_lock(&plist_lock);
    for (int i = 0; i < npstale; i++)
        for (int k = 0; k < npl; k++)
            if (plist[k] == pstale[i].r) {   // not finalized meanwhile
                range_add(&pend, &npend, &cpend, pstale[i].r, pstale[i].off, pstale[i].size);
                break;
            }
    plat_mutex_unlock(&plist_lock);
    npstale = 0;
}

static void partial_log(uint64_t frame) {
    if (partial_state <= 0) return;
    rt_log("mem: partial mirror frame %llu: %.1f MiB resident, room %.0f MiB; %lld pages bound, %lld unbound in %lld "
           "batches, %lld evictions, %lld spans kept on the imported buffer", (unsigned long long)frame,
           __atomic_load_n(&president, __ATOMIC_RELAXED) / 1048576.0, pcap / 1048576.0, (long long)p_binds,
           (long long)p_unbinds, (long long)p_batches, (long long)p_evictions, (long long)p_fallback);
}

// Replay thread: the pool's mirror on its first buffer use (mirror_decide).
// A discrete allocation can also consume Windows system commit. Leave room
// for later textures/decoder work instead of exhausting commit at startup.
// Explicit mirror/verify modes retain their diagnostic behavior.
static int mirror_commit_room(uint64_t bytes, double *available_mb) {
    *available_mb = -1;
#ifdef _WIN32
    if (!RT_TARGET_HWAOI || strcmp(cfg_value("TOTK_MEMORY"), "auto")) return 1;
    double process_mb = 0, used_mb = 0, limit_mb = 0;
    plat_commit_info(&process_mb, &used_mb, &limit_mb);
    if (!isfinite(used_mb) || !isfinite(limit_mb) || used_mb < 0 || limit_mb <= 0) return 1;
    // Age of Decomp: device-local memory is charged to Windows' commit like private memory (4 GiB on an RTX 5070 Ti
    // raised it by 4,104 MiB), so the mirror is weighed against it; but a page file Windows may still enlarge raises the
    // limit when the commit reaches it, and the mirror's charge is a reservation written to it only if the card's
    // memory is evicted. GitHub #15: 16 GB of RAM, 2.4 GB of commit left at the decision, the pool read over PCIe at
    // 136 ms of GPU time per frame: on a card with no partial mirror the room the page files have on their disks counts
    // (plat_commit_growth_mb, growth_counts), as it does when the mirror is given back. A card with partial mirrors makes
    // one of those instead, which holds the pages in use (as fast: mission 3.3 at 1080p on an RTX 5070 Ti, 16.72 ms a frame
    // either way, GPU 4.18 ms against 4.13 with a whole mirror, 169 MiB resident): its
    // whole mirror's charge is never left to Windows enlarging a page file while the game loads (GitHub #94: an RTX 4070
    // Ti SUPER lost the device during the mirror's first copies, with 73,752 of 74,754 MB of commit in use at the stop).
    double growth = __atomic_load_n(&growth_counts, __ATOMIC_ACQUIRE) ? plat_commit_growth_mb() : 0;
    *available_mb = (limit_mb > used_mb ? limit_mb - used_mb : 0) + (isfinite(growth) && growth > 0 ? growth : 0);
    return *available_mb >= (double)bytes / 1048576.0 + 3072.0;
#else
    (void)bytes;
    return 1;
#endif
}

// A whole mirror leaves this much of the budget free: the game's textures, its render targets, an upscaler and generated
// frames come after it. Up to 0.4.3 an eighth of the budget was enough, so an 8 GB card gave 4.7 GB to the mirror, and two
// players' RTX 5060 ran out of video memory later (frame generation refused for it, RecompLauncher 201388 and 188713).
#define WHOLE_ROOM (3ull << 30)
static int whole_fits(uint64_t used, uint64_t n, uint64_t budget) {
    uint64_t room = n >= WHOLE_LARGE && budget / 8 < WHOLE_ROOM ? WHOLE_ROOM : budget / 8;
    return used <= budget && n <= budget - used && room <= budget - used - n;
}

static void mirror_decide(PoolRec *r) {
    VkCtx *c = vk_ctx();
    uint64_t n = r->import_hi - r->import_lo;
    r->mstate = MS_REFUSED;
    __atomic_add_fetch(&mirror_gen, 1, __ATOMIC_RELEASE);
    if (r->kind != POOL_IMPORT || (!r->buf && !r->staged) || !n) return;
    plat_mutex_lock_shared(&pool_lock);
    int i = pidx_upper(&pool_index, r->lo) - 1;
    while (i >= 0 && pool_index.e[i].buf != r) i--;
    int alone = i >= 0 && (i == 0 || pool_index.maxhi[i - 1] <= pool_index.e[i].lo) &&
                (i + 1 == pool_index.n || pool_index.e[i + 1].lo >= pool_index.e[i].hi);
    plat_mutex_unlock_shared(&pool_lock);
    if (i < 0) return;   // finalized meanwhile
    if (!alone) return refuse(r, MR_OVERLAP, "it overlaps another pool");
    uint64_t r0 = r->import_lo >> SNAP_SHIFT, r1 = (r->import_hi - 1) >> SNAP_SHIFT;
    if (r1 >= SNAP_REGIONS) return refuse(r, MR_UNTRACKED, "outside the write-watched address space");
    // A whole mirror that does not fit gets a partial one where the device has sparse buffers (GitHub #74).
    char why[192] = "";
    // TOTK_MIRROR_MAX_MB (a test switch): a pool larger than this does not get a whole mirror while the others get theirs,
    // as the game's 4.6 GiB pool on a 6 GB card (GitHub #26: a GTX 1060 6 GB faults at its first frame; GitHub #74).
    const char *max_mb = cfg_get("TOTK_MIRROR_MAX_MB");
    uint64_t used, budget;
    int exact;
    double commit_available;
    // A whole mirror larger than the device's largest allocation would be one allocation over the driver's limit, which
    // Vulkan does not allow (NVIDIA's drivers up to 590 say 4 GiB less 2 MiB, and keep a larger host import's size only
    // modulo 4 GiB: GitHub #94); a partial mirror's pages are allocations of their own, 64 KiB each.
    uint64_t limit = import_limit(c);
    __atomic_store_n(&growth_counts, !partial_available(c), __ATOMIC_RELEASE);
    if (mirror_uma && n >= UMA_PARTIAL)
        snprintf(why, sizeof why, "an integrated GPU: a whole mirror would take another %.0f MiB of system memory", n / 1048576.0);
    else if (max_mb && *max_mb && n > strtoull(max_mb, NULL, 10) << 20)
        snprintf(why, sizeof why, "its %.1f MiB mirror is larger than TOTK_MIRROR_MAX_MB", n / 1048576.0);
    else if (n > limit)
        snprintf(why, sizeof why, "its %.1f MiB mirror would be one allocation larger than the device's largest "
                 "(%.0f MiB)", n / 1048576.0, limit / 1048576.0);
    else if (vk_mem_vram(&used, &budget, &exact) && !whole_fits(used, n, budget))
        snprintf(why, sizeof why, "its %.1f MiB mirror leaves too little of the VRAM budget (%.0f of %.0f MiB in use)",
                 n / 1048576.0, used / 1048576.0, budget / 1048576.0);
    else if (!mirror_commit_room(n, &commit_available))
        snprintf(why, sizeof why, "system commit budget: %.0f MiB available (%s); a %.0f MiB mirror needs 3072 MiB headroom",
                 commit_available, growth_counts ? "with what the page files can grow by" : "page files' growth not counted",
                 (double)n / 1048576.0);
    plat_mutex_lock(&gen_lock);
    mrep.sync_queries += snap_regions(r0, r1, mepoch);
    int untracked = 0;
    for (uint64_t k = r0; k <= r1; k++) untracked |= snap_untracked[k];
    r->mgen = gen_now;   // the whole-range copy below (a partial mirror: each page's when bound) holds every write so far
    plat_mutex_unlock(&gen_lock);
    if (untracked) return refuse(r, MR_UNTRACKED, "its range is not write-watched");
    if (*why) {
        if (partial_create(r, n, why, 0)) return;
        char also[256];
        snprintf(also, sizeof also, "%s%s", why, r->staged ? "" : "; using the existing host import");
        return refuse(r, MR_BUDGET, also);
    }
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = n, .usage = pool_usage(c),
                             .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE,
                                  .requiredFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT};
    VkResult res = vmaCreateBuffer(c->vma, &bi, &ai, &r->mbuf, &r->malloc_, NULL);
    if (res != VK_SUCCESS) {
        r->mbuf = VK_NULL_HANDLE, r->malloc_ = NULL;
        char why[96];
        snprintf(why, sizeof why, "device-local allocation of %.1f MiB failed (%d)", n / 1048576.0, (int)res);
        // A driver that refuses one allocation this large (over its largest, or its memory in pieces) may still take
        // the partial mirror's 64 KiB pages: a pool that would have had a whole mirror keeps most of its speed.
        if (partial_create(r, n, why, 0)) return;
        return refuse(r, MR_ALLOC, why);
    }
    mlist_add(r);
    r->acc_sub = msub;
    r->mstate = MS_ON;
    plat_inc64(&m_live_n);
    plat_add64(&m_live_bytes, (int64_t)n);
    if (n >= WHOLE_LARGE) plat_inc32(&n_whole);
    pool_way(r, "there is room for it");
    if (r->staged) {
        r->staged = ST_ON;
        staged_first(r);
        return;
    }
    range_add(&pend, &npend, &cpend, r, 0, n);
    mrep.first_n++, mrep.first_bytes += n;
}

// Replay thread: the pool's first use by the GPU. One that waited for it (staged mirror) has the mirror alone from now
// on, or shadow storage when it gets none.
static void mirror_create(PoolRec *r) {
    // Chunks made while there is memory, for a driver that refuses more later: 32 MiB each way. Uploads go round in any
    // number of rounds (staged_bulk), and a submission's write-backs fit: the most in 216 players' logs is 24 MiB a frame.
    if (r->staged == ST_WAIT) {
        if (!stage_spare && !(stage_spare = stage_make(STAGE_UP, STAGE_CHUNK)))
            rt_fatal("vk: no memory for the transient buffers of the staged mirrors");
        stage_ready(STAGE_UP, STAGE_FIRST * STAGE_CHUNK), stage_ready(STAGE_DOWN, STAGE_FIRST * STAGE_CHUNK);
    }
    mirror_decide(r);
    if (r->staged != ST_WAIT) return;
    if (r->mstate == MS_ON) r->staged = ST_ON;   // a partial one: each page is copied from guest memory when it is bound
    else shadow_late(r, "no mirror for it");
}

// A span resolved before its pool had a buffer of its own (staged mirror, shadow_late) takes it now: of one imported in
// parts its part, and none when that ends before the access does (the next time the span itself ends there).
static void own_buffer(const PoolRec *r, VkMemSpan *sp) {
    if (sp->buffer) return;
    sp->buffer = r->buf;
    if (!r->nx) return;
    uint32_t k = import_part(r, sp->offset);
    sp->avail = import_part_end(r, k) - sp->offset;
    sp->buffer = sp->want <= sp->avail ? r->xbuf[k] : VK_NULL_HANDLE;
    if (sp->buffer) sp->offset -= (uint64_t)k * r->xstride;
}

// A pool's bytes have one way within a submission: what the GPU writes into the mirror is in the pool's own buffer only
// when the submission ends, and would be put over what went there directly; what goes there directly is not in the mirror.
// While the mirror rests everything goes through the own buffer, for REST_SUBS submissions: the next page would be refused
// as well, and each time may cost a wait for the GPU. What the GPU writes meanwhile is copied into the mirror's pages at the
// next submission's start (partial_stale), what the CPU does at the mirror's next use (mirror_sync).
#define REST_SUBS 60                   // about ten frames
static int resting(const PoolRec *r) { return r->rest && (int32_t)(r->rest - msub) >= 0; }

static void mirror_rest(PoolRec *r) {
    r->rest = msub + REST_SUBS;
    __atomic_add_fetch(&mirror_gen, 1, __ATOMIC_RELEASE);   // what is bound names the mirror
}

// A partial mirror cannot hold the span. The pool's own buffer has all bytes as long as this submission has written nothing
// into the mirror: the mirror rests from now on. Else, or when a staged pool has no such buffer, the access gets none: the
// command is left out, vk_mem_give_back brings the bytes over between it and the next one, and it runs again.
static void partial_refused(PoolRec *r, VkMemSpan *sp) {
    int written = 0;
    for (int i = 0; i < nwbl && !written; i++) written = wbl[i].r == r;
    if (!r->staged && !written) return mirror_rest(r);
    sp->buffer = VK_NULL_HANDLE;
    if (!r->staged || !r->no_shadow) r->apart = 1, __atomic_fetch_or(&back_wanted, BACK_APART, __ATOMIC_ACQ_REL);
    if (vk_mem_back_wanted()) refused_here = 1;
}

// ---------------------------------------------------------------- whole mirrors given back (GitHub #71)
// A whole mirror holds 4.7 to 5.3 GB of video memory, and on Windows as much of the system's commit, for the few hundred
// MiB of it that the GPU reads. When memory runs short it is the first thing to go: a partial mirror takes its place. On
// an RX 6750 XT with 0.4.3 the driver refused every allocation in the end, a staging buffer of 43 KB included, and the
// game stopped while the mirror kept its 5.3 GB. They go when
// - an allocation is refused (vk_mem_refused). The replay gives them back between two commands and runs the command that
//   got no memory once more (vk_exec.c give_back); another thread does it itself (vk_mem_make_room). A pipeline's refusal
//   counts only when vk_mem_crowded says so too: drivers answer the same for a shader they cannot compile;
// - the budget has had less than WHOLE_LEFT left for a second, or Windows' commit less than WHOLE_COMMIT_MB: asked at a
//   submission's start, before anything is refused (whole_crowded).
#define WHOLE_LEFT (256ull << 20)
#define WHOLE_COMMIT_MB 1024.0
#define WHOLE_ASK_NS 250000000ull      // how often whole_crowded asks; WHOLE_ASKS times in a row
#define WHOLE_ASKS 5
// 1 when r says that there is no memory: the whole mirrors are asked for, and no command runs again for it.
static int mem_short(VkResult r) {
    if (r != VK_ERROR_OUT_OF_DEVICE_MEMORY && r != VK_ERROR_OUT_OF_HOST_MEMORY) return 0;
    if (__atomic_load_n(&n_whole, __ATOMIC_ACQUIRE) > 0) __atomic_fetch_or(&back_wanted, BACK_WHOLE, __ATOMIC_ACQ_REL);
    return 1;
}

VkResult vk_mem_refused(VkResult r) {
    if (mem_short(r)) refused_here = 1;
    return r;
}

int vk_mem_refused_here(void) {
    int was = refused_here;
    refused_here = 0;
    return was;
}

int vk_mem_refused_yet(void) { return refused_here; }

int vk_mem_back_wanted(void) { return __atomic_load_n(&back_wanted, __ATOMIC_ACQUIRE); }

// Memory is nearly used up at this moment: 1 the VRAM budget, 2 the system's commit (Windows; what is in use and its limit
// in MiB go to commit), 0 neither.
static int crowded_now(double commit[2]) {
    uint64_t used, budget;
    int exact;
    if (vk_mem_vram(&used, &budget, &exact) && exact && used + WHOLE_LEFT > budget) return 1;
#ifdef _WIN32
    double proc;
    plat_commit_info(&proc, &commit[0], &commit[1]);
    if (isfinite(commit[1]) && commit[1] > 0) {
        double room = commit[1] - commit[0];   // as mirror_commit_room weighs it: page files' growth where it counted there
        if (__atomic_load_n(&growth_counts, __ATOMIC_ACQUIRE)) {
            double growth = plat_commit_growth_mb();
            if (isfinite(growth) && growth > 0) room += growth;
        }
        if (room < WHOLE_COMMIT_MB) return 2;
    }
#else
    (void)commit;
#endif
    return 0;
}

int vk_mem_crowded(void) {
    double commit[2];
    return crowded_now(commit) != 0;
}

// Replay thread, at a submission's start: why the whole mirrors have to go, NULL while they can stay.
static const char *whole_crowded(void) {
    static uint64_t next;
    static int tight;
    if (__atomic_load_n(&n_whole, __ATOMIC_ACQUIRE) <= 0) return tight = 0, NULL;
    if (vk_mem_back_wanted()) return "the driver refused an allocation";
    uint64_t now = kern_now_ns();
    if (now < next) return NULL;
    next = now + WHOLE_ASK_NS;
    double commit[2];
    int what = crowded_now(commit);
    if (!what) return tight = 0, NULL;
    if (++tight < WHOLE_ASKS) return NULL;
    tight = 0;
#ifdef _WIN32
    // Both count what the page files can still grow by, or neither (growth_counts): these numbers tell what was left.
    if (what == 2) rt_log("mem: %.0f of %.0f MiB of the system's commit are in use, and its page files can grow by %.0f MiB more",
                          commit[0], commit[1], plat_commit_growth_mb());
#endif
    return what == 1 ? "the VRAM budget is used up" : "the system's commit is nearly used up";
}

// vk_mem_give_back is done with r: one the game finalized meanwhile is let go now.
static void give_back_end(VkCtx *c, PoolRec *r) {
    plat_mutex_lock(&pool_lock);
    int gone = r->orphan;
    r->held = 0;
    if (gone && r->mstate == MS_ON) mirror_forget(r);
    plat_mutex_unlock(&pool_lock);
    if (gone) pool_let_go(c, r);
}

// Every whole mirror becomes a partial one; where there can be none its pool is read from the imported buffer. Nothing
// recorded may name a mirror any more and the GPU must be done with all that did; what it wrote into them is then in the
// imported buffers, which every submission's end (vk_mem_mirror_end) copies it to, or goes to guest memory (stage_settle).
// Then the pools whose partial mirror could not hold an access (partial_refused) go over to their own buffer. A staged one has
// to get it first, but not when a whole mirror has gone: its command asks for the pages once more.
void vk_mem_give_back(const char *why) {
    VkCtx *c = vk_ctx();
    int apart = __atomic_load_n(&back_wanted, __ATOMIC_ACQUIRE) & BACK_APART, whole = 0;
    while (__atomic_load_n(&back_wanted, __ATOMIC_ACQUIRE) != BACK_APART) {
        PoolRec *r = NULL;
        plat_mutex_lock(&pool_lock);
        for (int i = 0; i < nm && !r; i++)
            if (!mlist[i]->partial && mlist[i]->import_hi - mlist[i]->import_lo >= WHOLE_LARGE) r = mlist[i];
        if (r) mirror_forget(r), r->mstate = MS_REFUSED, r->held = 1;
        plat_mutex_unlock(&pool_lock);
        if (!r) break;
        whole = 1;
        uint64_t n = r->import_hi - r->import_lo;
        if (r->staged) stage_settle(r);
        wbd_untrack_all(r, 0);
        vk_exec_draw_buffer_gone(r->mbuf);
        vmaDestroyBuffer(c->vma, r->mbuf, r->malloc_);
        r->mbuf = VK_NULL_HANDLE, r->malloc_ = NULL;
        rt_log("mem: pool %#llx+%#llx: its whole mirror of %.1f MiB is given back: %s", (unsigned long long)r->lo,
               (unsigned long long)r->size, n / 1048576.0, why);
        if (!partial_create(r, n, why, n / 4)) {
            refuse(r, MR_BUDGET, why);
            if (r->staged) shadow_late(r, "no partial mirror for it");
        }
        give_back_end(c, r);
    }
    for (int i = 0; apart; i++) {   // every one that can: the command that runs again has no third try
        PoolRec *r = NULL;
        plat_mutex_lock(&pool_lock);
        while (i < nm && !(mlist[i]->partial && (mlist[i]->apart || !mlist[i]->staged))) i++;
        if (i < nm) r = mlist[i], r->held = 1;
        plat_mutex_unlock(&pool_lock);
        if (!r) break;
        if (r->staged && !whole) shadow_late(r, "its partial mirror cannot hold an access");
        if (!r->staged) mirror_rest(r);
        r->apart = 0;
        give_back_end(c, r);
    }
    pages_out = 0;
    __atomic_store_n(&back_wanted, 0, __ATOMIC_RELEASE);
}

// Any thread but the one that records a submission: an allocation was refused, and 1 says that memory was given back for
// it. The caller may hold locks the replay waits for, so the wait for it to be between two submissions has an end.
int vk_mem_make_room(void) {
    if (!vk_mem_back_wanted() || vk_exec_recording_fence() || !vk_sync_hold(2000)) return 0;
    VkCtx *c = vk_ctx();
    int had = vk_mem_back_wanted();
    if (had) {
        vk_queue_lock();
        vkQueueWaitIdle(c->gfx_queue);
        vk_queue_unlock();
        vk_mem_give_back("the driver refused an allocation");
    }
    vk_sync_release();
    return 1;
}

static void mirror_forget(PoolRec *r) {
    __atomic_add_fetch(&mirror_gen, 1, __ATOMIC_RELEASE);
    for (int i = 0; i < nm; i++)
        if (mlist[i] == r) {
            memmove(mlist + i, mlist + i + 1, (size_t)(nm - i - 1) * sizeof *mlist);
            nm--;
            plat_dec64(&m_live_n);
            if (!r->partial) plat_add64(&m_live_bytes, -(int64_t)(r->import_hi - r->import_lo));
            if (!r->partial && r->import_hi - r->import_lo >= WHOLE_LARGE) plat_dec32(&n_whole);
            break;
        }
    if (r->partial) partial_forget(r);
}

// Finalized mirrored pools waiting for mirror_retire; vk_mem_shutdown destroys those whose callback never ran.
static PoolRec **retiring;
static int nretiring, cretiring;
static PlatMutex retire_lock = PLAT_MUTEX_INIT;

static void mirror_retiring(PoolRec *r) {
    plat_mutex_lock(&retire_lock);
    if (nretiring == cretiring) grow((void **)&retiring, &cretiring, sizeof *retiring);
    retiring[nretiring++] = r;
    plat_mutex_unlock(&retire_lock);
}

static void mirror_retire(void *arg) {
    plat_mutex_lock(&retire_lock);
    for (int i = 0; i < nretiring; i++)
        if (retiring[i] == arg) { retiring[i] = retiring[--nretiring]; break; }
    plat_mutex_unlock(&retire_lock);
    destroy_rec(vk_ctx(), arg);
}

// Replay thread, the first access of this submission: queues the copies of the pages written since the last sync.
static void mirror_sync(PoolRec *r) {
    uint64_t t0 = qpc();
    r->acc_sub = msub;
    uint64_t lo = r->import_lo, hi = r->import_hi;
    uint64_t r0 = lo >> SNAP_SHIFT, r1 = (hi - 1) >> SNAP_SHIFT;
    int excl = 0;
    plat_mutex_lock_shared(&gen_lock);
    for (uint64_t k = r0; k <= r1; k++)
        if (snap_at[k] != mepoch) { excl = 1; break; }
    if (excl) {
        plat_mutex_unlock_shared(&gen_lock);
        plat_mutex_lock(&gen_lock);
        mrep.sync_queries += snap_regions(r0, r1, mepoch);
    }
    uint32_t since = r->mgen;
    for (uint64_t k = r0; k <= r1; k++) {
        if (reg_max[k] <= since) continue;
        uint64_t a = k << SNAP_SHIFT, b = a + (1ull << SNAP_SHIFT);
        if (a < lo) a = lo;
        if (b > hi) b = hi;
        const uint32_t *ch = gen_chunk[a >> GEN_CHUNK_SHIFT];   // a 2 MiB region lies in one chunk
        if (!ch) continue;
        for (uint64_t x = a; x < b; x += 1ull << GEN_PAGE_SHIFT)
            if (ch[(x >> GEN_PAGE_SHIFT) & (GEN_PER_CHUNK - 1)] > since &&
                (!r->partial || r->pg[(x - lo) >> r->pgshift].a))   // a page bound later is copied whole then
                range_add(&pend, &npend, &cpend, r, x - lo, 1ull << GEN_PAGE_SHIFT);
    }
    r->mgen = gen_now;
    if (excl) plat_mutex_unlock(&gen_lock);
    else plat_mutex_unlock_shared(&gen_lock);
    plat_mutex_lock(&flush_lock);
    mirror_flush_drain(r);
    plat_mutex_unlock(&flush_lock);
    mrep.syncs++;
    mrep.sync_t += qpc() - t0;
}

// The span on the mirror: offsets from import_lo, where a part of an import (GitHub #94) has its own.
static void on_mirror(PoolRec *r, VkMemSpan *sp, uint64_t off) {
    sp->buffer = r->mbuf, sp->offset = off, sp->avail = r->import_hi - r->import_lo - off;
}

// A pool's first use as a buffer. A new mirror's first copy runs before the part being recorded (vk_mem_mirror_prologue):
// where a copy of that part has written into the import already, the mirror would not have its bytes, so the import stays
// until the part has gone, and the next access, a copy too, makes the mirror before anything is written.
static void first_use(PoolRec *r) {
    if (r->staged) mirror_create(r);
    else if (staged_only) return;
    else if (r->imp_part == spend_part) r->due = 1;
    else mirror_create(r);
}

void vk_mem_use(VkMemSpan *sp) {
    PoolRec *r = sp->pool;
    if (r->mstate == MS_NONE) first_use(r);
    own_buffer(r, sp);
    if (r->mstate != MS_ON || resting(r)) return;
    if (r->apart) return (void)(sp->buffer = VK_NULL_HANDLE);   // the command is left out
    if (r->acc_sub != msub) mirror_sync(r);
    uint64_t off;
    if (!import_span(r, sp, &off)) return;
    if (r->partial && !partial_touch(r, off, sp->want)) return partial_refused(r, sp);
    on_mirror(r, sp, off);
}

void vk_mem_pick(VkMemSpan *sp) {
    PoolRec *r = sp->pool;
    if (!r) return;
    // No buffer yet: a copy is as good a first use as a binding.
    if (r->staged == ST_WAIT || (r->due && r->mstate == MS_NONE && r->imp_part != spend_part)) mirror_create(r);
    own_buffer(r, sp);
    if (r->mstate != MS_ON || resting(r)) return;
    if (r->apart) return (void)(sp->buffer = VK_NULL_HANDLE);
    if (r->acc_sub != msub) mirror_sync(r);
    uint64_t off;
    if (!import_span(r, sp, &off)) return;
    if (r->partial && !partial_touch(r, off, sp->want)) return partial_refused(r, sp);
    on_mirror(r, sp, off);
}

void vk_mem_use_unsized(VkMemSpan *sp, uint64_t guess) {
    PoolRec *r = sp->pool;
    if (r->mstate == MS_NONE) first_use(r);
    own_buffer(r, sp);
    if (r->mstate != MS_ON || resting(r)) return;
    if (r->apart) return (void)(sp->buffer = VK_NULL_HANDLE);
    if (r->acc_sub != msub) mirror_sync(r);
    uint64_t at;
    if (!import_span(r, sp, &at)) return;
    if (!r->partial) {
        on_mirror(r, sp, at);
        return;
    }
    // A partial mirror cannot know which pages the GPU's count reaches. The imported buffer holds every write but the
    // ones the GPU made into the mirror in this submission (they reach it at its end): when none of those overlaps the
    // guessed range the read takes the imported buffer, else the mirror with those writes' whole ranges resident.
    uint64_t lo = at, hi = guess > UINT64_MAX - lo ? UINT64_MAX : lo + guess, end = 0;
    for (int i = 0; i < nwbl; i++)
        if (wbl[i].r == r && wbl[i].off < hi && wbl[i].off + wbl[i].size > lo && wbl[i].off + wbl[i].size > end)
            end = wbl[i].off + wbl[i].size;
    if (!end && !r->staged) return;
    if (end < hi) end = hi;
    if (r->staged && end - lo > STAGED_GUESS) end = lo + STAGED_GUESS;   // no other buffer to read: the likely bytes
    if (partial_touch(r, lo, end - lo)) on_mirror(r, sp, at);
    else partial_refused(r, sp);
}

uint64_t vk_mem_pool_offset(const VkMemSpan *sp) {
    uint64_t off;
    return import_span(sp->pool, sp, &off) ? off : sp->offset;   // else on the mirror, whose offsets are the pool's
}

int vk_mem_mirror_probe(uint64_t addr) {
    VkMemSpan sp;
    if (!vk_mirror_on || !vk_mem_resolve(addr, 1, &sp) || !sp.pool) return 0;
    mepoch = vk_texture_epoch();
    sp.want = 1;
    vk_mem_use(&sp);
    return ((PoolRec *)sp.pool)->mstate == MS_ON;
}

// Replay-thread diagnostic only: these are potential shader/transfer write-back
// ranges, not an assertion that the GPU touched every byte of the declaration.
static void mirror_write_diag(const PoolRec *r, const VkMemSpan *sp, uint64_t size, uintptr_t caller) {
    if (size < (UINT64_C(16) << 20)) return;
    static int enabled = -1;
    if (enabled < 0) {
        const char *setting = cfg_get("TOTK_GPU_WRITE_DIAG");
        enabled = setting && !strcmp(setting, "1");
    }
    if (!enabled) return;
    typedef struct { uint64_t serial, offset, size; uintptr_t caller; } Key;
    static Key seen[64];
    static unsigned count, limited;
    Key key;
    memset(&key, 0, sizeof key);
    key.serial = r->storage_serial, key.offset = sp->offset, key.size = size, key.caller = caller;
    for (unsigned i = 0; i < count; i++) if (!memcmp(&seen[i], &key, sizeof key)) return;
    if (count == sizeof seen / sizeof *seen) {
        if (!limited++) rt_log("gpu-write-diag: mirror observation limit reached; later marks unobserved");
        return;
    }
    seen[count++] = key;
    uintptr_t base = plat_exe_base();
    rt_log("gpu-write-diag: mirror mark=potential-writeback storage_serial=%llu pool=%#llx:%llu "
           "import=%#llx:%llu offset=%llu size=%llu avail=%llu caller_exe_rva=%#llx observation=%u/64",
           (unsigned long long)r->storage_serial, (unsigned long long)r->lo, (unsigned long long)r->size,
           (unsigned long long)r->import_lo, (unsigned long long)(r->import_hi - r->import_lo),
           (unsigned long long)sp->offset, (unsigned long long)size, (unsigned long long)sp->avail,
           (unsigned long long)(caller >= base ? caller - base : 0), count);
}

static void census_note(const PoolRec *r, uint64_t off, uint64_t size, uintptr_t caller) {   // TOTK_WRITE_CENSUS
    if (!r->staged || !vk_mem_write_census()) return;
    WriteTag t = {caller, -1, 0};
    if (vk_mem_writer.cbuf >= 0) t = (WriteTag){vk_mem_writer.origin, vk_mem_writer.cbuf, vk_mem_writer.handle};
    write_mark(&wmarks, r->import_lo + off, size, t);
}

// 1: the bytes go back from the mirror into the pool's own buffer, which is guest memory, at the submission's end, and the
// mirror keeps them: the caller reports them at the fence with vk_gpu_wrote_back (GitHub #167). A staged mirror's
// write-back (vk_gpu_written's `brought`) and a write through the imported buffer stay with vk_gpu_written.
int vk_mem_gpu_wrote(const VkMemSpan *sp, uint64_t size) {
    if (size) vk_vertex_cache_buffer_written(sp, size);
    PoolRec *r = sp->pool;
    uint64_t off;
    if (r && r->mstate == MS_NONE && size) r->imp_part = spend_part;
    if (r && r->partial && r->mstate == MS_ON && size && import_span(r, sp, &off)) partial_stale(r, off, size);
    if (!r || r->mstate != MS_ON || sp->buffer != r->mbuf || !size) return 0;
    mirror_write_diag(r, sp, size, (uintptr_t)__builtin_return_address(0));
    range_add(&wbl, &nwbl, &cwbl, r, sp->offset, size);
    census_note(r, sp->offset, size, (uintptr_t)__builtin_return_address(0));
    return !r->staged && !r->smap;
}

void nvn_pool_flushed(const pool_t *p, uint64_t off, uint64_t size) {
    if (!vk_mirror_on || !size || !p->mem) return;
    if (off > p->size || size > p->size - off || (uintptr_t)p->mem > UINT64_MAX - off - size)
        rt_fatal("vk: memory pool flush range exceeds its backing storage");
    plat_inc64(&m_flush_calls);
    plat_add64(&m_flush_bytes, (int64_t)size);
    plat_mutex_lock_shared(&pool_lock);
    const pidx_ent *e = pidx_find(&pool_index, (uintptr_t)p->mem, 0);
    PoolRec *r = e && e->key == p ? e->buf : NULL;
    // A staged mirror takes the written pages alone, which the write watch tells, as a shadow did: copying every flushed
    // range again would cost the replay thread a memcpy of it.
    if (r && r->mstate == MS_ON && !r->staged) {
        uint64_t a = (uintptr_t)p->mem + off, b = a + size;
        plat_mutex_lock(&flush_lock);
        mirror_flush_add(r, a, b);
        plat_mutex_unlock(&flush_lock);
    }
    plat_mutex_unlock_shared(&pool_lock);
}

// gen_lock exclusive: freezes up to FREEZE_PER_SUB candidate regions still idle. The query after the
// protection collects the writes made before it took effect.
static void freeze_pass(void) {
    for (int done = 0; nfcand && done < FREEZE_PER_SUB;) {
        uint64_t j = fcand[--nfcand], a = j << REG_SHIFT;
        if (ww_ep - reg_last[j] < (uint32_t)freeze_idle || mem_frozen(a)) continue;
        done++;
        if (!mem_freeze(a)) { n_frz_refused++; continue; }
        query_stamp(a, a + (1ull << REG_SHIFT), ++gen_now);
    }
}

void vk_mem_mirror_begin(void) {
    // Mirrors go on with the first pool that needs one, and stay: here, for vk_mirror_on must not change within a
    // submission, and no earlier, for imported pools need nothing of what they cost every submission. The first command
    // that can use the pool is in this submission or a later one.
    if (staged_only && !vk_mirror_on && __atomic_load_n(&n_staged, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&vk_mirror_on, 1, __ATOMIC_RELEASE);
        rt_log("mem: mirrors from now on, but only for the pools that are not imported");
    }
    if (!vk_mirror_on) {   // import mode: the texture checks' snapshots still skip frozen regions
        if (!freeze_idle) return;
        plat_mutex_lock(&gen_lock);
        ww_ep++;
        freeze_pass();
        plat_mutex_unlock(&gen_lock);
        return;
    }
    const char *why = vk_mem_back_wanted() ? "the driver refused an allocation" : whole_crowded();
    if (why) {   // nothing of this submission is recorded yet, and the earlier ones have copied back what they wrote
        vk_queue_lock();
        vkQueueWaitIdle(vk_ctx()->gfx_queue);
        vk_queue_unlock();
        vk_mem_give_back(why);
    }
    uint64_t t0 = qpc();
    uint32_t prev = msub;
    msub = msub + 1 ? msub + 1 : 1;
    sub_part = spend_part;
    __atomic_add_fetch(&mirror_gen, 1, __ATOMIC_RELEASE);
    mepoch = vk_texture_epoch();
    if (__atomic_load_n(&n_staged, __ATOMIC_ACQUIRE)) stage_open();
    partial_stale_queue();
    uint64_t q = 0, run0 = 0, run1 = 0;
    int have = 0;
    plat_mutex_lock_shared(&pool_lock);
    plat_mutex_lock(&gen_lock);
    ww_ep++;
    uint64_t b0 = ww_bytes;
    for (int i = 0; i < nm; i++) {
        const PoolRec *r = mlist[i];
        if (r->acc_sub != prev) continue;
        uint64_t a = r->import_lo >> SNAP_SHIFT, b = (r->import_hi - 1) >> SNAP_SHIFT;
        if (have && a <= run1 + 1 + (uint64_t)mirror_gap) {
            if (b > run1) run1 = b;
            continue;
        }
        if (have) q += snap_regions(run0, run1, mepoch);
        run0 = a, run1 = b, have = 1;
    }
    if (have) q += snap_regions(run0, run1, mepoch);
    mrep.presnap_bytes += ww_bytes - b0;
    if (freeze_idle) freeze_pass();
    plat_mutex_unlock(&gen_lock);
    plat_mutex_unlock_shared(&pool_lock);
    mrep.subs++;
    mrep.presnap_queries += q;
    mrep.presnap_t += qpc() - t0;
}

int vk_mem_mirror_pending(void) { return npend; }

// ---------------------------------------------------------------- write-back by changed pages (GitHub #167)
// A range of wbd_min bytes or more that a submission wrote into a mirror (whole or partial, not staged) goes back by the
// 4 KiB pages whose sums changed (vk_wbdiff.c says why that is exact). A pool keeps up to 4 runs of pages with their sums
// (tracks); ranges that no track holds get one, which takes in the tracks it overlaps or comes within WBD_NEAR pages of,
// every page invalid at first. A copy into the mirror (the prologue's) invalidates the pages it covers.
// TOTK_WB_DIFF_MB=<n> (a test switch): ranges of n MiB or more go this way, 0 none (every range is copied whole, as up
// to 0.4.6).
#define WBD_NEAR 256
#define WBD_TRACKS 4
static uint64_t wbd_min = 8ull << 20;
static int wbd_read;
static MRange *wbig;                   // replay: this submission's ranges for it
static int nwbig, cwbig;
typedef struct { PoolRec *r; WbdTrack *t; WbdSpan w; VkBuffer dst; uint64_t dst_off; int sums_only; } WbdPass;
static WbdPass *wpass;
static int nwpass, cwpass;
static WbdRange *wrg, *wrest;          // scratch, cwrg each
static WbdSpan *wspan, *wwin;          // cwrg, cwwin
static int cwrg, cwwin;

static void wbd_untrack(PoolRec *r, int i, int now) {
    WbdTrack *t = r->wbt[i];
    memmove(r->wbt + i, r->wbt + i + 1, (size_t)(r->nwbt - i - 1) * sizeof *r->wbt);
    r->nwbt--;
    if (now) vk_wbd_track_destroy(t);
    else vk_wbd_track_free(t);
}

static void wbd_untrack_all(PoolRec *r, int now) {
    while (r->nwbt) wbd_untrack(r, r->nwbt - 1, now);
}

static int wbd_pool_ok(const PoolRec *r) {
    if (r->mstate != MS_ON || r->staged || r->smap || !r->mbuf || resting(r)) return 0;
    if ((r->import_hi - r->import_lo) & (WBD_PAGE - 1)) return 0;   // the last window would end past the buffers
    return !r->nx || !(r->xstride & (WBD_PAGE - 1));                // a window's offset in its part, a whole page
}

static WbdTrack *wbd_find(const PoolRec *r, uint64_t p0, uint64_t p1) {
    for (int i = 0; i < r->nwbt; i++)
        if (r->wbt[i]->p0 <= p0 && r->wbt[i]->p1 >= p1) return r->wbt[i];
    return NULL;
}

// A track holds pages [p0, p1) after this, unless there was no memory for it.
static void wbd_ensure(PoolRec *r, uint64_t p0, uint64_t p1) {
    if (wbd_find(r, p0, p1)) return;
    for (int i = 0; i < r->nwbt;) {
        WbdTrack *t = r->wbt[i];
        if (t->p0 <= p1 + WBD_NEAR && p0 <= t->p1 + WBD_NEAR) {
            if (t->p0 < p0) p0 = t->p0;
            if (t->p1 > p1) p1 = t->p1;
            wbd_untrack(r, i, 0);   // the commands recorded so far may name it
            i = 0;
        } else i++;
    }
    if (r->nwbt == WBD_TRACKS) wbd_untrack(r, 0, 0);
    WbdTrack *t = vk_wbd_track_new(p0, p1);
    if (t) r->wbt[r->nwbt++] = t;
}

static void *wbd_room(void *p, int *cap, int n, size_t size) {
    if (n <= *cap) return p;
    int c = *cap ? *cap : 16;
    while (c < n) c *= 2;
    void *q = realloc(p, (size_t)c * size);
    if (!q) rt_fatal("vk: out of memory (write-back by changed pages)");
    *cap = c;
    return q;
}

static void wbd_scratch(int n) {
    int c = cwrg;
    wrg = wbd_room(wrg, &c, n, sizeof *wrg), c = cwrg;
    wrest = wbd_room(wrest, &c, n, sizeof *wrest), c = cwrg;
    wspan = wbd_room(wspan, &c, n, sizeof *wspan), cwrg = c;   // the same growth for all three
}

// Prologue, after its copies: pend is sorted by pool and offset.
static void wbd_invalidate(VkCommandBuffer cb) {
    for (int i = 0; i < npend;) {
        PoolRec *r = pend[i].r;
        if (!r->nwbt) {
            while (i < npend && pend[i].r == r) i++;
            continue;
        }
        uint64_t lo = pend[i].off, hi = lo + pend[i].size;
        for (i++; i < npend && pend[i].r == r && pend[i].off <= hi; i++)
            if (pend[i].off + pend[i].size > hi) hi = pend[i].off + pend[i].size;
        for (int k = 0; k < r->nwbt; k++) vk_wbd_invalidate(cb, r->wbt[k], lo, hi);
    }
}

// vk_mem_mirror_end: moves this submission's large ranges out of wbl into passes; a range they cannot take goes back.
static void wbd_plan(void) {
    nwpass = 0;
    if (!wbd_read) {
        wbd_read = 1;
        const char *e = cfg_get("TOTK_WB_DIFF_MB");
        if (e && *e) wbd_min = strtoull(e, NULL, 10) << 20;
        if (e && *e) rt_log("mem: write-back by changed pages for ranges of %llu MiB or more (TOTK_WB_DIFF_MB)",
                            (unsigned long long)(wbd_min >> 20));
    }
    int any = 0;
    for (int i = 0; wbd_min && i < nwbl && !any; i++) any = wbl[i].size >= wbd_min && wbd_pool_ok(wbl[i].r);
    if (!any || !vk_wbd_ready()) return;
    nwbig = 0;
    int keep = 0;
    for (int i = 0; i < nwbl; i++) {
        if (wbl[i].size < wbd_min || !wbd_pool_ok(wbl[i].r)) { wbl[keep++] = wbl[i]; continue; }
        if (nwbig == cwbig) grow((void **)&wbig, &cwbig, sizeof *wbig);
        wbig[nwbig++] = wbl[i];
    }
    nwbl = keep;
    qsort(wbig, (size_t)nwbig, sizeof *wbig, range_cmp);
    uint64_t maxw = vk_wbd_max_pages();
    for (int i = 0; i < nwbig;) {
        PoolRec *r = wbig[i].r;
        int j = i;
        while (j < nwbig && wbig[j].r == r) j++;
        int n = j - i;
        wbd_scratch(n);
        for (int k = 0; k < n; k++) wrg[k] = (WbdRange){wbig[i + k].off, wbig[i + k].off + wbig[i + k].size};
        int nrest, ns = vk_wbd_spans(wrg, n, r->import_hi - r->import_lo, wspan, wrest, &nrest);
        for (int k = 0; k < nrest; k++) range_add(&wbl, &nwbl, &cwbl, r, wrest[k].lo, wrest[k].hi - wrest[k].lo);
        // Every track first: making one may take in another that an earlier span would have used.
        for (int k = 0; k < ns;) {
            uint64_t p0 = wspan[k].p0, p1 = wspan[k].p1;
            for (k++; k < ns && wspan[k].p0 <= p1 + WBD_NEAR; k++) p1 = wspan[k].p1;
            wbd_ensure(r, p0, p1);
        }
        uint64_t part = r->nx ? r->xstride >> WBD_PAGE_SHIFT : 0;
        for (int k = 0; k < ns; k++) {
            WbdSpan *s = &wspan[k];
            WbdTrack *t = wbd_find(r, s->p0, s->p1);
            if (!t) {   // no memory for a track: copied whole
                for (int q = 0; q < s->n; q++) range_add(&wbl, &nwbl, &cwbl, r, s->r[q].lo, s->r[q].hi - s->r[q].lo);
                continue;
            }
            int cw = (int)((s->p1 - s->p0) / maxw + (part ? (s->p1 - s->p0) / part : 0) + 2);
            wwin = wbd_room(wwin, &cwwin, cw, sizeof *wwin);
            int nw = vk_wbd_windows(s, maxw, part, wwin, cw);
            for (int w = 0; w < nw; w++) {
                uint64_t lo = wwin[w].p0 << WBD_PAGE_SHIFT;
                uint32_t x = import_part(r, lo);
                if (nwpass == cwpass) grow((void **)&wpass, &cwpass, sizeof *wpass);
                // A fresh track's first pass takes the sums alone, and its ranges go back as a buffer copy.
                if (t->fresh)
                    for (int q = 0; q < wwin[w].n; q++)
                        range_add(&wbl, &nwbl, &cwbl, r, wwin[w].r[q].lo, wwin[w].r[q].hi - wwin[w].r[q].lo);
                wpass[nwpass++] = (WbdPass){r, t, wwin[w], r->nx ? r->xbuf[x] : r->buf, lo - (uint64_t)x * r->xstride, t->fresh};
            }
        }
        i = j;
    }
}

void vk_mem_mirror_prologue(VkCommandBuffer cb) {
    partial_filter();
    if (!npend) return;
    mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, VK_ACCESS_2_MEMORY_WRITE_BIT, VK_PIPELINE_STAGE_2_COPY_BIT,
             VK_ACCESS_2_TRANSFER_READ_BIT | VK_ACCESS_2_TRANSFER_WRITE_BIT);
    copy_ranges(cb, pend, npend, 1, &mrep.upload_bytes, &mrep.upload_copies);
    wbd_invalidate(cb);   // pend is sorted by pool and offset now
    mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
             VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT);
    npend = 0;
    mrep.prologues++;
}

// ---- verify mode
typedef struct { PoolRec *r; uint64_t off, len, dst; uint32_t mgen; } VSample;
typedef struct { uint32_t sub; int n; VkBuffer buf; VmaAllocation alloc; const uint8_t *map; VSample s[VERIFY_SAMPLES]; } VJob;
static int ver_i;
static uint64_t ver_off;

// The CPU wrote the page since the mirror's sync that mgen records: stamped later, or its write-watch bit is set.
static int page_dirty(uint64_t a, uint32_t mgen) {
    uint32_t *s = gen_slot(a, 0);
    if (s && __atomic_load_n(s, __ATOMIC_RELAXED) > mgen) return 1;
    uint64_t p[1];
    return mem_written_peek(a, 1ull << GEN_PAGE_SHIFT, p, 1) != 0;   // UINT64_MAX (not watched) counts as written
}

static void verify_cb(void *arg) {   // completion thread
    VJob *j = arg;
    static volatile int32_t logged;
    uint64_t pages = 0, skipped = 0, bad = 0;
    for (int i = 0; i < j->n; i++) {
        const VSample *s = &j->s[i];
        PoolRec *r = s->r;
        uint32_t wb = __atomic_load_n(&r->wb_sub, __ATOMIC_RELAXED);
        if (wb != j->sub && wb - j->sub < 0x80000000u) {   // a later submission wrote back into it
            skipped += s->len >> GEN_PAGE_SHIFT;
            continue;
        }
        for (uint64_t o = 0; o < s->len; o += 1ull << GEN_PAGE_SHIFT) {
            uint64_t a = r->import_lo + s->off + o;
            const uint8_t *m = j->map + s->dst + o, *g = (const uint8_t *)(uintptr_t)a;
            pages++;
            if (!memcmp(m, g, 1ull << GEN_PAGE_SHIFT)) continue;
            // Asked once more under gen_lock: a query under way has cleared the page's write-watch bit and not stamped the
            // page yet. Without that a battle showed 3 to 10 pages that the CPU was just writing as mismatches.
            int written = page_dirty(a, s->mgen);
            if (!written) {
                plat_mutex_lock_shared(&gen_lock);
                written = page_dirty(a, s->mgen);
                plat_mutex_unlock_shared(&gen_lock);
            }
            if (written) { skipped++; continue; }
            bad++;
            if (plat_inc32(&logged) <= VERIFY_LOG) {
                int k = 0, e = (1 << GEN_PAGE_SHIFT) - 1;
                while (k < e && m[k] == g[k]) k++;
                while (e > k && m[e] == g[e]) e--;
                char f[160];
                flag_names(r->flags, f, sizeof f);
                rt_log("mem: verify mismatch: pool %#llx+%#llx (%s) offset %#llx: bytes %#x..%#x of the page differ, "
                       "mirror %02x guest %02x at the first (submission %u)", (unsigned long long)r->lo,
                       (unsigned long long)r->size, f, (unsigned long long)(a - r->lo), k, e, m[k], g[k], j->sub);
            }
        }
    }
    plat_add64(&v_pages, (int64_t)pages);
    plat_add64(&v_skipped, (int64_t)skipped);
    plat_add64(&v_mismatch, (int64_t)bad);
    vmaDestroyBuffer(vk_ctx()->vma, j->buf, j->alloc);
    free(j);
}

static int verify_record(VkCommandBuffer cb, uint64_t fence) {
    VJob *j = calloc(1, sizeof *j);
    if (!j) rt_fatal("vk: out of memory");
    uint64_t left = VERIFY_BYTES, dst = 0;
    plat_mutex_lock_shared(&pool_lock);
    // TOTK_VERIFY_RANGE=<lo>-<hi> (hex offsets into a pool, a test switch): every submission compares that range of each
    // mirrored pool large enough to hold it (resident pages only in a partial mirror) instead of the round robin.
    static int vr_read;
    static uint64_t vr_lo, vr_hi;
    if (!vr_read) {
        vr_read = 1;
        const char *e = cfg_get("TOTK_VERIFY_RANGE");
        if (e && *e && sscanf(e, "%llx-%llx", (unsigned long long *)&vr_lo, (unsigned long long *)&vr_hi) != 2) vr_lo = vr_hi = 0;
        if (vr_hi > vr_lo) rt_log("mem: verify compares offsets %#llx-%#llx of every mirror at every submission",
                                  (unsigned long long)vr_lo, (unsigned long long)vr_hi);
    }
    for (int i = 0; vr_hi > vr_lo && i < nm && j->n < VERIFY_SAMPLES; i++) {
        PoolRec *r = mlist[i];
        if (r->import_hi - r->import_lo < vr_hi || resting(r)) continue;
        for (uint64_t o = vr_lo & ~4095ull; o < vr_hi && j->n < VERIFY_SAMPLES; o += 4096) {
            if (r->partial && !r->pg[o >> r->pgshift].a) continue;
            j->s[j->n++] = (VSample){r, o, 4096, dst, r->mgen};
            dst += 4096;
        }
    }
    for (int tries = 0; vr_hi <= vr_lo && nm && left && j->n < VERIFY_SAMPLES && tries <= nm; tries++) {
        if (ver_i >= nm) ver_i = 0, ver_off = 0;
        PoolRec *r = mlist[ver_i];
        uint64_t whole = r->import_hi - r->import_lo, size = whole;
        if (resting(r)) { ver_i++, ver_off = 0; continue; }   // not kept up to date
        if (r->partial) {   // a partial mirror: one resident page at a time
            while (ver_off < whole && !r->pg[ver_off >> r->pgshift].a)
                ver_off = ((ver_off >> r->pgshift) + 1) << r->pgshift;
            uint64_t pe = ((ver_off >> r->pgshift) + 1) << r->pgshift;
            if (pe < size) size = pe;
        }
        if (ver_off >= whole) { ver_i++, ver_off = 0; continue; }
        uint64_t len = size - ver_off < left ? size - ver_off : left;
        j->s[j->n++] = (VSample){r, ver_off, len, dst, r->mgen};
        dst += len, left -= len, ver_off += len;
        if (ver_off >= whole) ver_i++, ver_off = 0;
    }
    plat_mutex_unlock_shared(&pool_lock);
    if (!j->n) { free(j); return 0; }
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = dst,
                             .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
                                  .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT | VMA_ALLOCATION_CREATE_MAPPED_BIT};
    VmaAllocationInfo info;
    if (vmaCreateBuffer(vk_ctx()->vma, &bi, &ai, &j->buf, &j->alloc, &info) != VK_SUCCESS) { free(j); return 0; }
    j->map = info.pMappedData;
    j->sub = msub;
    mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, VK_ACCESS_2_MEMORY_WRITE_BIT, VK_PIPELINE_STAGE_2_COPY_BIT,
             VK_ACCESS_2_TRANSFER_READ_BIT);
    for (int i = 0; i < j->n; i++) {
        VkBufferCopy c = {j->s[i].off, j->s[i].dst, j->s[i].len};
        vkCmdCopyBuffer(cb, j->s[i].r->mbuf, j->buf, 1, &c);
    }
    mbarrier(cb, VK_PIPELINE_STAGE_2_COPY_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_HOST_BIT,
             VK_ACCESS_2_HOST_READ_BIT);
    vk_completion_add(fence, verify_cb, j);
    return j->n + 2;
}

int vk_mem_mirror_end(VkCommandBuffer cb, uint64_t fence) {
    if (!vk_mirror_on) return 0;
    sub_fence[msub & 255] = fence;   // partial mirror: when this submission's pages may be unbound
    int rec = 0;
    if (nwbl) {
        for (int i = 0; i < nwbl; i++) wbl[i].r->wb_sub = msub;
        if (wmarks.n) {   // stage_census reads them when these write-backs arrive
            StageJob *j = stage_open();
            if (!j->marks.n) free(j->marks.m), j->marks = wmarks, wmarks = (WriteMarks){0};
            wmarks.n = 0;
        }
        mrep.wb_ranges += (uint64_t)nwbl;
        wbd_plan();
        if (nwpass) {   // before the barrier: the counter's and a fresh track's zeros
            rec += vk_wbd_begin(cb, fence);
            for (int i = 0; i < nwpass; i++) rec += vk_wbd_prepare(cb, wpass[i].t);
        }
        VkPipelineStageFlags2 cs = nwpass ? VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT : 0;
        VkAccessFlags2 ca = nwpass ? VK_ACCESS_2_SHADER_STORAGE_READ_BIT | VK_ACCESS_2_SHADER_STORAGE_WRITE_BIT : 0;
        mbarrier(cb, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, VK_ACCESS_2_MEMORY_WRITE_BIT, VK_PIPELINE_STAGE_2_COPY_BIT | cs,
                 VK_ACCESS_2_TRANSFER_READ_BIT | ca);
        rec += copy_ranges(cb, wbl, nwbl, 0, &mrep.wb_bytes, &mrep.wb_copies) + 2;
        if (nwpass) {
            if (nwbl)   // the same bytes may be in both
                mbarrier(cb, VK_PIPELINE_STAGE_2_COPY_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, cs,
                         VK_ACCESS_2_SHADER_STORAGE_WRITE_BIT), rec++;
            for (int i = 0; i < nwpass; i++) {
                WbdPass *p = &wpass[i];
                rec += vk_wbd_record(cb, p->t, &p->w, p->r->mbuf, p->dst, p->dst_off, !i, p->sums_only);
                mrep.wbd_bytes += (p->w.p1 - p->w.p0) << WBD_PAGE_SHIFT;
            }
            mrep.wbd_passes += (uint64_t)nwpass;
        }
        mbarrier(cb, VK_PIPELINE_STAGE_2_COPY_BIT | cs, VK_ACCESS_2_TRANSFER_WRITE_BIT | ca,
                 VK_PIPELINE_STAGE_2_HOST_BIT | VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                 VK_ACCESS_2_HOST_READ_BIT | VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT);
        nwbl = nwpass = 0;
    }
    if (mirror_verify) rec += verify_record(cb, fence);
    plat_mutex_lock(&mirror_stat_lock);
    uint64_t *d = (uint64_t *)&macc, *s = (uint64_t *)&mrep;
    for (size_t i = 0; i < sizeof macc / sizeof(uint64_t); i++) d[i] += s[i];
    plat_mutex_unlock(&mirror_stat_lock);
    memset(&mrep, 0, sizeof mrep);
    return rec;
}

// One summary line: with TOTK_TRACE=perf every 600 frames, else at frames 600 and 1800.
static void mirror_log(uint64_t frame) {
    static uint64_t last, ww_last;
    plat_mutex_lock(&gen_lock);
    uint64_t wc = ww_calls, wb = ww_bytes, wt = ww_ticks, dc = ww_dirty_calls, dt = ww_dirty_ticks, wp = ww_pages;
    ww_pages = 0;
    uint64_t nr = n_frz_refused;
    ww_calls = ww_bytes = ww_ticks = ww_dirty_calls = ww_dirty_ticks = n_frz_refused = 0;
    plat_mutex_unlock(&gen_lock);
    double wf = frame > ww_last ? (double)(frame - ww_last) : 1.0;
    ww_last = frame;
    uint64_t fz, ff, ft, fo;
    mem_freeze_stats(&fz, &ff, &ft, &fo);
    if (rt_trace & RT_TRACE_PERF)
        rt_log("mem: write-watch frame %llu: per frame, every consumer: %.1f queries over %.1f MiB, %.3f ms (%.1f found "
               "%.0f written pages, %.3f ms); frozen %.0f MiB; since the last line: freezes %llu, thaws by a write %llu, by a file read "
               "or mapping change %llu, refused %llu",
               (unsigned long long)frame, wc / wf, wb / wf / 1048576.0, qpc_ms(wt) / wf, dc / wf, wp / wf, qpc_ms(dt) / wf,
               fz * 2.0, (unsigned long long)ff, (unsigned long long)ft, (unsigned long long)fo, (unsigned long long)nr);
    if (!vk_mirror_on) return;
    plat_mutex_lock(&mirror_stat_lock);
    MirrorAcc a = macc;
    memset(&macc, 0, sizeof macc);
    plat_mutex_unlock(&mirror_stat_lock);
    double f = frame > last ? (double)(frame - last) : 1.0, M = 1048576.0;
    last = frame;
    uint64_t fc = (uint64_t)plat_xchg64(&m_flush_calls, 0), fb = (uint64_t)plat_xchg64(&m_flush_bytes, 0);
    char ver[160] = "", wbd[160] = "";
    uint64_t wcopied = vk_wbd_copied();
    if (a.wbd_passes || wcopied)
        snprintf(wbd, sizeof wbd, "; by changed pages: %.1f passes over %.3f MiB, %.3f MiB of pages copied", a.wbd_passes / f,
                 a.wbd_bytes / f / M, (double)(wcopied << WBD_PAGE_SHIFT) / f / M);
    if (mirror_verify)
        snprintf(ver, sizeof ver, "; verify: pages compared %lld, skipped %lld (written since), mismatches %lld",
                 (long long)plat_xchg64(&v_pages, 0), (long long)plat_xchg64(&v_skipped, 0),
                 (long long)plat_xchg64(&v_mismatch, 0));
    rt_log("mem: mirror frame %llu: pools %lld, %.1f MiB device-local; stay imported: budget %lld (%.1f MiB), untracked "
           "%lld, overlapping %lld, failed %lld; per frame: submits %.2f, syncs %.1f, upload %.3f MiB in %.1f ranges, "
           "first use %.2f pools %.3f MiB, write-back %.3f MiB in %.1f ranges, flush calls %.1f (%.3f MiB), queries "
           "%.1f pre-snap (%.1f MiB) + %.1f sync, prologues %.2f, tracking cpu %.3f ms (pre-snap %.3f, syncs %.3f)%s%s",
           (unsigned long long)frame, (long long)m_live_n, m_live_bytes / M, (long long)m_refused_n[MR_BUDGET],
           m_refused_bytes[MR_BUDGET] / M, (long long)m_refused_n[MR_UNTRACKED], (long long)m_refused_n[MR_OVERLAP],
           (long long)m_refused_n[MR_ALLOC], a.subs / f, a.syncs / f, a.upload_bytes / f / M, a.upload_copies / f,
           a.first_n / f, a.first_bytes / f / M, a.wb_bytes / f / M, a.wb_copies / f, fc / f, fb / f / M,
           a.presnap_queries / f, a.presnap_bytes / f / M, a.sync_queries / f, a.prologues / f, qpc_ms(a.presnap_t + a.sync_t) / f,
           qpc_ms(a.presnap_t) / f, qpc_ms(a.sync_t) / f, wbd, ver);
    partial_log(frame);
}

// With TOTK_TRACE=perf every 600 frames: what holds device-local memory, to see what grows over a long session.
// VMA's blocks and allocations on the device-local heaps, texture entries with their own memory, the VRAM mirrors and
// the objects waiting for their last submission to retire.
static void vram_log(uint64_t frame) {
    VkCtx *c = vk_ctx();
    if (!c) return;
    VmaBudget vb[VK_MAX_MEMORY_HEAPS];
    vmaGetHeapBudgets(c->vma, vb);
    uint64_t blocks = 0, block_bytes = 0, allocs = 0, alloc_bytes = 0;
    uint64_t host_blocks = 0, host_bytes = 0, host_alloc_bytes = 0;
    for (uint32_t h = 0; h < c->mem_props.memoryHeapCount && h < VK_MAX_MEMORY_HEAPS; h++)
        if (c->mem_props.memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)
            blocks += vb[h].statistics.blockCount, block_bytes += vb[h].statistics.blockBytes,
                allocs += vb[h].statistics.allocationCount, alloc_bytes += vb[h].statistics.allocationBytes;
        else
            host_blocks += vb[h].statistics.blockCount, host_bytes += vb[h].statistics.blockBytes,
                host_alloc_bytes += vb[h].statistics.allocationBytes;
    VkTexCensus t;
    vk_texture_census(&t);
    const double M = 1048576.0;
    rt_log("mem: vram frame %llu: vma %llu blocks %.0f MiB, %llu allocations %.0f MiB; textures live %llu (own memory %llu, "
           "%.0f MiB), released %llu (own memory %llu, %.0f MiB); mirrors %lld %.0f MiB; releases pending %d",
           (unsigned long long)frame, (unsigned long long)blocks, block_bytes / M, (unsigned long long)allocs,
           alloc_bytes / M, (unsigned long long)t.live, (unsigned long long)t.own_live, t.bytes_live / M,
           (unsigned long long)t.released, (unsigned long long)t.own_released, t.bytes_released / M, (long long)m_live_n,
           m_live_bytes / M, dead_pending());
    rt_log("mem: host frame %llu: vma %llu blocks %.0f MiB, allocated %.0f MiB, unused %.0f MiB",
           (unsigned long long)frame, (unsigned long long)host_blocks, host_bytes / M,
           host_alloc_bytes / M, (host_bytes - host_alloc_bytes) / M);
}

// Device class: INTEGRATED -> uma; a discrete GPU with a DEVICE_LOCAL heap of 1 GiB or more beside a
// heap that is not device-local (host memory) -> discrete; otherwise uma (import everywhere). Sets the mirror mode.
void vk_mem_class_log(const VkPhysicalDeviceProperties *p, const VkPhysicalDeviceMemoryProperties *m) {
    int big_local = -1, host_heap = -1;
    for (uint32_t h = 0; h < m->memoryHeapCount; h++) {
        if (m->memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT) {
            if (m->memoryHeaps[h].size >= (1ull << 30) && big_local < 0) big_local = (int)h;
        } else if (host_heap < 0) host_heap = (int)h;
    }
    static const char *const types[] = {"other", "integrated", "discrete", "virtual", "cpu"};
    int t = (int)p->deviceType;
    const char *tn = t >= 0 && t <= 4 ? types[t] : "unknown";
    const char *cls, *why;
    if (p->deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU) cls = "uma", why = "integrated gpu";
    else if (p->deviceType != VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU) cls = "uma", why = "not a discrete gpu";
    else if (big_local < 0) cls = "uma", why = "no device-local heap of 1 GiB or more";
    else if (host_heap < 0) cls = "uma", why = "every heap is device-local";
    else cls = "discrete", why = "device-local heap separate from host memory";
    // TOTK_MEMORY_CLASS=uma|discrete (a test switch): the other class's rules.
    const char *force = cfg_get("TOTK_MEMORY_CLASS");
    if (force && !strcmp(force, "uma")) cls = "uma", why = "TOTK_MEMORY_CLASS";
    else if (force && !strcmp(force, "discrete")) cls = "discrete", why = "TOTK_MEMORY_CLASS";
    int discrete = cls[0] == 'd';
    char line[2048];
    size_t k = (size_t)snprintf(line, sizeof line, "mem: class %s (%s; device type %d %s, %s)", cls, why, t, tn, p->deviceName);
    for (uint32_t h = 0; h < m->memoryHeapCount; h++)
        k += (size_t)snprintf(line + k, k < sizeof line ? sizeof line - k : 0, "; heap %u %.0f MiB flags %#x%s%s", h,
                              m->memoryHeaps[h].size / 1048576.0, m->memoryHeaps[h].flags,
                              m->memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT ? " DEVICE_LOCAL" : "",
                              m->memoryHeaps[h].flags & VK_MEMORY_HEAP_MULTI_INSTANCE_BIT ? " MULTI_INSTANCE" : "");
    rt_log("%s", line);
    k = (size_t)snprintf(line, sizeof line, "mem: types");
    for (uint32_t i = 0; i < m->memoryTypeCount; i++) {
        VkMemoryPropertyFlags f = m->memoryTypes[i].propertyFlags;
        k += (size_t)snprintf(line + k, k < sizeof line ? sizeof line - k : 0, "; %u heap %u flags %#x%s%s%s%s%s", i,
                              m->memoryTypes[i].heapIndex, f, f & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT ? " DEVICE_LOCAL" : "",
                              f & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT ? " HOST_VISIBLE" : "",
                              f & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT ? " HOST_COHERENT" : "",
                              f & VK_MEMORY_PROPERTY_HOST_CACHED_BIT ? " HOST_CACHED" : "",
                              f & VK_MEMORY_PROPERTY_LAZILY_ALLOCATED_BIT ? " LAZY" : "");
    }
    rt_log("%s", line);
    mirror_mode(discrete);
}

// ---------------------------------------------------------------- upload batches and deferred destruction
typedef struct { VkBuffer buf; VmaAllocation alloc; } Staging;
typedef struct {
    VkCommandBuffer cb;
    VkFence fence;
    uint64_t seq;
    Staging *stg;
    int nstg, cap;
    int ts, timed;   // its timestamp pair in up_pool (-1: none), and whether this use of it writes the pair
} Batch;

// The perf line's upload figures (TOTK_TRACE=perf, the full overlay). Upload batches go to the queue outside
// vk_sync.c's timed submissions, and the ASTC decoding of texture uploads records into them, so their GPU time, their
// count, the bytes staged for them and the time threads wait for them are counted here (perf_gpu_line). Each batch owns
// one timestamp pair, kept with its reused command buffer; batches past UP_PAIRS go untimed.
#define UP_PAIRS 256
#define UP_SPARES 8
static VkQueryPool up_pool;
static int up_state, up_pairs;   // up_state: 0 not set up, 1 ready, -1 no timestamps
static int up_free_pairs[UP_PAIRS], up_free_count; // cmd_lock: timestamp slots of discarded completed batches
static float up_period;
static volatile int64_t up_gpu_ns, up_timed, up_batches, up_wait_ns, up_bytes;

// A timestamp pool of n pairs for the perf line's side timings (upload batches, gfx_present.c's blit), or NULL when
// the graphics queue has no 64-bit timestamps. *period: ns per tick.
VkQueryPool vk_ts_pool(uint32_t pairs, float *period) {
    VkCtx *c = vk_ctx();
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(c->phys, &nq, NULL);
    VkQueueFamilyProperties *qp = calloc(nq ? nq : 1, sizeof *qp);
    if (!qp) return VK_NULL_HANDLE;
    vkGetPhysicalDeviceQueueFamilyProperties(c->phys, &nq, qp);
    uint32_t bits = c->gfx_family < nq ? qp[c->gfx_family].timestampValidBits : 0;
    free(qp);
    VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_TIMESTAMP,
                                .queryCount = 2 * pairs};
    VkQueryPool p = VK_NULL_HANDLE;
    // ponytail: a counter narrower than 64 bits goes untimed; mask it as vk_sync.c does if one shows up
    if (bits < 64 || c->props.limits.timestampPeriod <= 0 || vkCreateQueryPool(c->device, &qi, NULL, &p) != VK_SUCCESS)
        return VK_NULL_HANDLE;
    *period = c->props.limits.timestampPeriod;
    return p;
}

static int up_ts_ready(void) {
    if (!up_state) up_state = (up_pool = vk_ts_pool(UP_PAIRS, &up_period)) ? 1 : -1;
    return up_state > 0;
}

void vk_upload_perf(uint64_t *gpu_ns, uint64_t *timed, uint64_t *batches, uint64_t *wait_ns, uint64_t *bytes) {
    *gpu_ns = (uint64_t)plat_xchg64(&up_gpu_ns, 0), *timed = (uint64_t)plat_xchg64(&up_timed, 0);
    *batches = (uint64_t)plat_xchg64(&up_batches, 0), *wait_ns = (uint64_t)plat_xchg64(&up_wait_ns, 0);
    *bytes = (uint64_t)plat_xchg64(&up_bytes, 0);
}

enum { DEAD_IMAGE = 1, DEAD_IMAGE_VMA, DEAD_VIEW, DEAD_BUFFER_VMA, DEAD_BUFFER_VIEW };
typedef struct { int kind; uint64_t handle; VmaAllocation alloc; uint64_t seq, tl; } Dead;

static PlatRMutex cmd_lock;
static PlatOnce cmd_once = PLAT_ONCE_INIT;
static VkCommandPool cmd_pool;
static Batch open_b;
static int open_active;
static Batch *inflight;
static int ninflight, cap_inflight;
static Batch *spare;                  // completed batches whose command buffer and fence are reused
static int nspare, cap_spare;
static uint64_t next_seq, done_seq;   // batches handed out / completed (all batches up to done_seq)
static Dead *dead;
static int ndead, cap_dead;
static uint64_t tl_protected;         // newest submission being recorded or submitted; guards deferred destruction

static void cmd_init(void *p) {
    (void)p;
    return;
}

static void grow(void **arr, int *cap, size_t elem) {
    *cap = *cap ? *cap * 2 : 16;
    void *n = realloc(*arr, (size_t)*cap * elem);
    if (!n) rt_fatal("vk: out of memory (upload bookkeeping)");
    *arr = n;
}

static void free_staging(VkCtx *c, Batch *b) {
    for (int i = 0; i < b->nstg; i++) vmaDestroyBuffer(c->vma, b->stg[i].buf, b->stg[i].alloc);
    b->nstg = 0;
}

static int upload_pair_take(void) {
    if (up_free_count) return up_free_pairs[--up_free_count];
    return up_pairs < UP_PAIRS ? up_pairs++ : -1;
}

static void release_batch(VkCtx *c, Batch *b) {
    // Only completed batches enter here, under cmd_lock. Discard peak-load
    // command buffers instead of retaining their driver allocations forever.
    if (b->ts >= 0) up_free_pairs[up_free_count++] = b->ts;
    vkDestroyFence(c->device, b->fence, NULL);
    vkFreeCommandBuffers(c->device, cmd_pool, 1, &b->cb);
    free(b->stg);
}

// Batches complete in submission order (one queue): retire from the front while their fences are signalled.
static void retire(VkCtx *c, int wait_all) {
    int k = 0;
    for (; k < ninflight; k++) {
        Batch *b = &inflight[k];
        if (wait_all) vkWaitForFences(c->device, 1, &b->fence, VK_TRUE, UINT64_MAX);
        else if (vkGetFenceStatus(c->device, b->fence) != VK_SUCCESS) break;
        uint64_t v[2];
        if (b->timed && vkGetQueryPoolResults(c->device, up_pool, 2 * (uint32_t)b->ts, 2, sizeof v, v, sizeof v[0],
                                              VK_QUERY_RESULT_64_BIT) == VK_SUCCESS && v[1] >= v[0]) {
            plat_add64(&up_gpu_ns, (int64_t)((double)(v[1] - v[0]) * up_period));
            plat_inc64(&up_timed);
        }
        free_staging(c, b);
        done_seq = b->seq;
        if (nspare < UP_SPARES) {
            if (nspare == cap_spare) grow((void **)&spare, &cap_spare, sizeof *spare);
            spare[nspare++] = *b;
        } else release_batch(c, b);
    }
    memmove(inflight, inflight + k, (size_t)(ninflight - k) * sizeof *inflight);
    ninflight -= k;
}

static void collect_locked(VkCtx *c) {
    retire(c, 0);
    uint64_t tl = 0;
    if (c->timeline) vkGetSemaphoreCounterValue(c->device, c->timeline, &tl);
    int k = 0;
    for (int i = 0; i < ndead; i++) {
        Dead *d = &dead[i];
        if (d->seq > done_seq || d->tl > tl) { dead[k++] = *d; continue; }
        switch (d->kind) {
        case DEAD_IMAGE: vkDestroyImage(c->device, (VkImage)(uintptr_t)d->handle, NULL); break;
        case DEAD_IMAGE_VMA: vmaDestroyImage(c->vma, (VkImage)(uintptr_t)d->handle, d->alloc); break;
        case DEAD_VIEW: vkDestroyImageView(c->device, (VkImageView)(uintptr_t)d->handle, NULL); break;
        case DEAD_BUFFER_VMA: vmaDestroyBuffer(c->vma, (VkBuffer)(uintptr_t)d->handle, d->alloc); break;
        case DEAD_BUFFER_VIEW: vkDestroyBufferView(c->device, (VkBufferView)(uintptr_t)d->handle, NULL); break;
        }
    }
    ndead = k;
}

VkCommandBuffer vk_upload_begin(void) {
    plat_once(&cmd_once, cmd_init, NULL);
    plat_rmutex_lock(&cmd_lock);
    VkCtx *c = vk_ctx();
    if (!c) rt_fatal("vk: upload before vk_init");
    if (open_active) return open_b.cb;
    if (!cmd_pool) {
        VkCommandPoolCreateInfo pi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                      .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
                                      .queueFamilyIndex = c->gfx_family};
        if (vkCreateCommandPool(c->device, &pi, NULL, &cmd_pool) != VK_SUCCESS) rt_fatal("vk: upload command pool");
    }
    retire(c, 0);
    memset(&open_b, 0, sizeof open_b);
    if (nspare) {
        Batch s = spare[--nspare];
        open_b.cb = s.cb, open_b.fence = s.fence, open_b.stg = s.stg, open_b.cap = s.cap, open_b.ts = s.ts;
        vkResetCommandBuffer(open_b.cb, 0);
        vkResetFences(c->device, 1, &open_b.fence);
    } else {
        open_b.ts = upload_pair_take();
        VkCommandBufferAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = cmd_pool,
                                          .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
        VkFenceCreateInfo fi = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        if (vkAllocateCommandBuffers(c->device, &ai, &open_b.cb) != VK_SUCCESS ||
            vkCreateFence(c->device, &fi, NULL, &open_b.fence) != VK_SUCCESS)
            rt_fatal("vk: upload command buffer");
    }
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
                                   .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    vkBeginCommandBuffer(open_b.cb, &bi);
    if (open_b.ts >= 0 && perf_gpu_timing() && up_ts_ready()) {
        vkCmdResetQueryPool(open_b.cb, up_pool, 2 * (uint32_t)open_b.ts, 2);
        vkCmdWriteTimestamp(open_b.cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, up_pool, 2 * (uint32_t)open_b.ts);
        open_b.timed = 1;
    }
    open_b.seq = ++next_seq;
    vk_crumb(open_b.cb, VK_CRUMB_UPLOAD, open_b.seq);
    open_active = 1;
    return open_b.cb;
}

void vk_upload_end(void) { plat_rmutex_unlock(&cmd_lock); }

// Staging memory comes from a pool of its own that keeps STG_MIN_BLOCKS blocks from its first use (at boot). In the
// default pools VMA creates a block under the lock of its memory type (VmaBlockVector::Allocate), so a block made by
// the headroom thread (vk_headroom.c) or a burst of uploads held every staging allocation of the render thread: one
// took 47-50 ms, for a few bytes, in the first frame after a save load. Larger buffers than a block go to the default
// pool.
#define STG_BLOCK (64ull << 20)
#define STG_MIN_BLOCKS 2
static VmaPool stg_pool;
static _Thread_local VkResult staging_error;
static int stg_pool_tried;

void *vk_staging(VkDeviceSize size, VkBuffer *buf, VmaAllocation *alloc) {
    void *p = vk_staging_try(size, buf, alloc);
    while (!p && vk_mem_make_room()) p = vk_staging_try(size, buf, alloc);
    if (!p) rt_fatal("vk: staging buffer of %llu bytes failed (%d)", (unsigned long long)size, (int)staging_error);
    return p;
}

void *vk_staging_try(VkDeviceSize size, VkBuffer *buf, VmaAllocation *alloc) {
    VkCtx *c = vk_ctx();
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size ? size : 16,
                             .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo aci = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
                                   .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT | VMA_ALLOCATION_CREATE_MAPPED_BIT};
    if (!__atomic_load_n(&stg_pool_tried, __ATOMIC_ACQUIRE)) {
        plat_once(&cmd_once, cmd_init, NULL);
        plat_rmutex_lock(&cmd_lock);
        if (!stg_pool_tried) {
            uint32_t type;
            int compact = c->vma_block_size && c->vma_block_size <= (128ull << 20);
            VmaPoolCreateInfo pi = {.blockSize = compact ? (32ull << 20) : STG_BLOCK,
                                    .minBlockCount = compact ? 1 : STG_MIN_BLOCKS};
            if (vmaFindMemoryTypeIndexForBufferInfo(c->vma, &bi, &aci, &type) == VK_SUCCESS) {
                pi.memoryTypeIndex = type;
                if (vmaCreatePool(c->vma, &pi, &stg_pool) != VK_SUCCESS) stg_pool = NULL;
            }
            rt_log("vk: staging pool %s (%u blocks of %llu MiB kept)", stg_pool ? "created" : "unavailable: default pool",
                   (unsigned)pi.minBlockCount, (unsigned long long)(pi.blockSize >> 20));
            __atomic_store_n(&stg_pool_tried, 1, __ATOMIC_RELEASE);
        }
        plat_rmutex_unlock(&cmd_lock);
    }
    VkDeviceSize block = c->vma_block_size && c->vma_block_size <= (128ull << 20) ? (32ull << 20) : STG_BLOCK;
    if (stg_pool && bi.size <= block / 2) aci.pool = stg_pool;
    VmaAllocationInfo info;
    VkBuffer b;
    VmaAllocation a;
    VkResult r = vmaCreateBuffer(c->vma, &bi, &aci, &b, &a, &info);
    if (r != VK_SUCCESS && aci.pool) {
        // The pool's memory type's heap is full (GitHub #93: an RX 6800 XT with 8 GB of RAM, whose 4050 MiB system heap
        // the pool's shadow storage had taken): any host-visible type, which may be video memory the CPU can map.
        static int told;
        if (!told++) rt_log("vk: the staging pool's memory is full (%d): staging buffers from any host-visible memory", (int)r);
        aci.pool = NULL;
        r = vmaCreateBuffer(c->vma, &bi, &aci, &b, &a, &info);
    }
    if (r != VK_SUCCESS) {
        staging_error = vk_mem_refused(r);
        return NULL;
    }
    plat_add64(&up_bytes, (int64_t)bi.size);
    *buf = b;
    if (alloc) *alloc = a;   // the caller destroys it (vmaDestroyBuffer) after vk_upload_flush(1)
    else {
        if (open_b.nstg == open_b.cap) grow((void **)&open_b.stg, &open_b.cap, sizeof *open_b.stg);
        open_b.stg[open_b.nstg++] = (Staging){b, a};
    }
    return info.pMappedData;
}

uint64_t vk_upload_flush(int wait) {
    plat_once(&cmd_once, cmd_init, NULL);
    plat_rmutex_lock(&cmd_lock);
    VkCtx *c = vk_ctx();
    uint64_t seq = next_seq;
    if (c && open_active) {
        for (int i = 0; i < open_b.nstg; i++) vmaFlushAllocation(c->vma, open_b.stg[i].alloc, 0, VK_WHOLE_SIZE);
        vk_crumb(open_b.cb, VK_CRUMB_UPLOAD_END, open_b.seq);
        if (open_b.timed)
            vkCmdWriteTimestamp(open_b.cb, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, up_pool, 2 * (uint32_t)open_b.ts + 1);
        vkEndCommandBuffer(open_b.cb);
        plat_inc64(&up_batches);
        VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &open_b.cb};
        vk_queue_lock();
        VkResult r = vkQueueSubmit(c->gfx_queue, 1, &si, open_b.fence);
        vk_queue_unlock();
        if (r != VK_SUCCESS) {
            vk_device_fault_report(r);
            rt_fatal("vk: upload submit failed (%d)", (int)r);
        }
        if (ninflight == cap_inflight) grow((void **)&inflight, &cap_inflight, sizeof *inflight);
        inflight[ninflight++] = open_b;
        open_active = 0;
    }
    if (c && wait) {
        uint64_t w0 = ninflight && done_seq < seq ? kern_now_ns() : 0;
        while (ninflight && done_seq < seq) {
            // A lost device returns at once and its fence never signals: without this check the loop spins forever
            // (a guest thread at 100% of a core and an idle GPU, with no fault reported).
            VkResult w = vkWaitForFences(c->device, 1, &inflight[0].fence, VK_TRUE, UINT64_MAX);
            if (w != VK_SUCCESS && w != VK_TIMEOUT) {
                vk_device_fault_report(w);
                rt_fatal("vk: upload wait failed (%d)", (int)w);
            }
            retire(c, 0);
        }
        if (w0) plat_add64(&up_wait_ns, (int64_t)(kern_now_ns() - w0));
    }
    if (c) collect_locked(c);
    plat_rmutex_unlock(&cmd_lock);
    return seq;
}

static void defer(int kind, uint64_t handle, VmaAllocation alloc) {
    plat_once(&cmd_once, cmd_init, NULL);
    plat_rmutex_lock(&cmd_lock);
    if (ndead == cap_dead) grow((void **)&dead, &cap_dead, sizeof *dead);
    // The open batch may record into the object: it counts as the newest user.
    dead[ndead++] = (Dead){kind, handle, alloc, open_active ? open_b.seq : next_seq, tl_protected};
    plat_rmutex_unlock(&cmd_lock);
}

static int dead_pending(void) {
    plat_once(&cmd_once, cmd_init, NULL);
    plat_rmutex_lock(&cmd_lock);
    int n = ndead;
    plat_rmutex_unlock(&cmd_lock);
    return n;
}

void vk_defer_image(VkImage img, VmaAllocation alloc) {
    if (img) defer(alloc ? DEAD_IMAGE_VMA : DEAD_IMAGE, (uint64_t)(uintptr_t)img, alloc);
}
void vk_defer_view(VkImageView view) { if (view) defer(DEAD_VIEW, (uint64_t)(uintptr_t)view, NULL); }
void vk_defer_buffer_view(VkBufferView view) { if (view) defer(DEAD_BUFFER_VIEW, (uint64_t)(uintptr_t)view, NULL); }
void vk_defer_buffer(VkBuffer buf, VmaAllocation alloc) {
    if (buf) defer(DEAD_BUFFER_VMA, (uint64_t)(uintptr_t)buf, alloc);
}

void vk_mem_protect_until(uint64_t timeline_value) {
    plat_once(&cmd_once, cmd_init, NULL);
    plat_rmutex_lock(&cmd_lock);
    // New retirements conservatively share the frontier; already queued objects keep their earlier protection value.
    if (timeline_value > tl_protected) tl_protected = timeline_value;
    plat_rmutex_unlock(&cmd_lock);
}

void vk_mem_collect(void) {
    VkCtx *c = vk_ctx();
    if (!c) return;
    plat_once(&cmd_once, cmd_init, NULL);
    plat_rmutex_lock(&cmd_lock);
    collect_locked(c);
    plat_rmutex_unlock(&cmd_lock);
}

int vk_mem_collect_try(void) {
    VkCtx *c = vk_ctx();
    if (!c) return 1;
    plat_once(&cmd_once, cmd_init, NULL);
    if (!plat_rmutex_trylock(&cmd_lock)) return 0;
    collect_locked(c);
    plat_rmutex_unlock(&cmd_lock);
    return 1;
}

void vk_mem_stats(VkMemStats *s) {
    memset(s, 0, sizeof *s);
    plat_mutex_lock_shared(&pool_lock);
    for (int i = 0; i < pool_index.n; i++) {
        const PoolRec *r = pool_index.e[i].buf;
        if (r->kind == POOL_IMPORT) s->imported_pools++;
        else if (r->kind == POOL_PHYS) s->physical_pools++;
        else s->virtual_pools++;
    }
    plat_mutex_unlock_shared(&pool_lock);
    s->import_failures = (uint64_t)n_import_failures;
    s->upload_batches = next_seq;
}

void vk_mem_shutdown(void) {
    VkCtx *c = vk_ctx();
    if (!c) return;
    vk_upload_flush(1);
    vk_queue_lock();
    vk_device_idle(c->device);
    vk_queue_unlock();
    vk_texture_shutdown();
    vk_vertex_cache_shutdown();
    plat_rmutex_lock(&cmd_lock);
    retire(c, 1);
    uint64_t keep = tl_protected;
    tl_protected = 0;
    for (int i = 0; i < ndead; i++) dead[i].seq = 0, dead[i].tl = 0;   // the device is idle
    collect_locked(c);
    tl_protected = keep;
    vk_vertex_cache_pool_shutdown();
    for (int i = 0; i < nspare; i++) release_batch(c, &spare[i]);
    nspare = 0;
    if (cmd_pool) vkDestroyCommandPool(c->device, cmd_pool, NULL);
    cmd_pool = VK_NULL_HANDLE;
    if (up_pool) vkDestroyQueryPool(c->device, up_pool, NULL);
    up_pool = VK_NULL_HANDLE;
    up_state = up_pairs = up_free_count = 0;
    if (stg_pool) vmaDestroyPool(c->vma, stg_pool);   // after retire: no staging buffer is left in it
    stg_pool = NULL;
    stg_pool_tried = 0;
    plat_rmutex_unlock(&cmd_lock);
    plat_mutex_lock(&pool_lock);
    for (int i = 0; i < pool_index.n; i++) destroy_rec(c, pool_index.e[i].buf);
    pool_index.n = 0;
    nm = npend = nwbl = 0;   // mirrors went with their pools
    stage_shutdown(c);
    n_whole = back_wanted = 0;
    for (int i = 0; i < npfree; i++) vmaFreeMemory(c->vma, pfree[i].a);   // partial mirrors' unbound pages
    npfree = nppend = npl = 0;
    if (psem) vkDestroySemaphore(c->device, psem, NULL);
    psem = VK_NULL_HANDLE, pval = 0, partial_state = 0;
    plat_mutex_lock(&shadow_lock);
    nstouch = nspend = 0;   // shadows too
    s_live_n = s_live_bytes = 0;
    plat_mutex_unlock(&shadow_lock);
    for (int i = 0; i < nretiring; i++) destroy_rec(c, retiring[i]);   // finalized ones whose callback never ran
    nretiring = 0;
    __atomic_add_fetch(&pool_gen, 1, __ATOMIC_RELEASE);
    nphys = 0;
    plat_mutex_unlock(&pool_lock);
    plat_mutex_lock(&gen_lock);
    for (uint64_t i = 0; i < GEN_CHUNKS; i++) free(gen_chunk[i]), free(told_chunk[i]), gen_chunk[i] = told_chunk[i] = NULL;
    plat_mutex_unlock(&gen_lock);
    nwbig = nwpass = 0;
    vk_wbd_shutdown();   // the pools' tracks went with them (destroy_rec)
}
