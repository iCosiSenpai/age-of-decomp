// The whole of runtime/vk_memory.c and runtime/vk_sync.c on a graphics card made of host memory (Age of Decomp).
//
// Which way a pool's bytes go to the GPU (imported, a mirror, shadow storage) depends on the card, its driver, the system
// and what is free, and most of those are PCs nobody here has: an AMD integrated GPU, a Linux kernel before 6.7, a driver
// that refuses a buffer over 4 GiB or a bind. The card here is what a case says: heaps with budgets, a largest allocation
// and buffer, sparse binds, refusals. It has memory and runs the copies it is given, so each case asks what the game
// asks: a draw reads the bytes the CPU wrote, the CPU gets the ones the GPU wrote. No GPU, no game.
//
// The pools have the game's sizes (the large one 4655 MiB of address space, of which some pieces have memory). A case is a
// process of its own: test_pool_memory.py starts one for each.
//
// With REAL_GPU the same questions go to a Vulkan driver and to the system's own write watch (test_pool_memory_gpu.py).
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef REAL_GPU
// What the system says, instead of the platform file's own answers.
#define plat_mem_watch fixture_watch
#define plat_commit_info fixture_commit
#define plat_commit_growth_mb fixture_growth
#define plat_mem_writable fixture_writable
int fixture_watch(void);
void fixture_commit(double *proc_mb, double *used_mb, double *limit_mb);
double fixture_growth(void);
uint64_t fixture_writable(uint64_t addr, uint64_t n);
#endif

#include "vk_memory.c"
#include "ui/menu.h"

// Write-back by changed pages (vk_wbdiff.c) needs a compute pipeline, which this fixture's card has not: off here, so every
// range goes back whole as before. tests/hwaoi/test_wb_diff_gpu.py runs it on a real driver.
int vk_wbd_ready(void) { return 0; }
uint64_t vk_wbd_max_pages(void) { abort(); }
int vk_wbd_spans(WbdRange *r, int n, uint64_t lim, WbdSpan *out, WbdRange *rest, int *nrest) {
    (void)r, (void)n, (void)lim, (void)out, (void)rest, (void)nrest; abort();
}
int vk_wbd_windows(const WbdSpan *s, uint64_t maxw, uint64_t part, WbdSpan *out, int cap) {
    (void)s, (void)maxw, (void)part, (void)out, (void)cap; abort();
}
WbdTrack *vk_wbd_track_new(uint64_t p0, uint64_t p1) { (void)p0, (void)p1; abort(); }
void vk_wbd_track_free(WbdTrack *t) { (void)t; abort(); }
void vk_wbd_track_destroy(WbdTrack *t) { (void)t; abort(); }
int vk_wbd_prepare(VkCommandBuffer cb, WbdTrack *t) { (void)cb, (void)t; abort(); }
int vk_wbd_invalidate(VkCommandBuffer cb, WbdTrack *t, uint64_t lo, uint64_t hi) { (void)cb, (void)t, (void)lo, (void)hi; abort(); }
int vk_wbd_begin(VkCommandBuffer cb, uint64_t fence) { (void)cb, (void)fence; abort(); }
int vk_wbd_record(VkCommandBuffer cb, WbdTrack *t, const WbdSpan *w, VkBuffer mirror, VkBuffer dst, uint64_t dst_off,
                  int first, int sums_only) {
    (void)cb, (void)t, (void)w, (void)mirror, (void)dst, (void)dst_off, (void)first, (void)sums_only; abort();
}
uint64_t vk_wbd_copied(void) { return 0; }
void vk_wbd_shutdown(void) {}

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "%sline %d: %s\n", all_log, __LINE__, #x); exit(1); } } while (0)
#define MB (1ull << 20)
#define PAGE 4096ull

// ---- the log, the settings
static char all_log[1 << 20];
static size_t log_at;
static PlatMutex log_lock = PLAT_MUTEX_INIT;
void rt_log(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    plat_mutex_lock(&log_lock);
    if (log_at < sizeof all_log - 2048) {
        log_at += (size_t)vsnprintf(all_log + log_at, 2040, fmt, a);
        all_log[log_at++] = '\n', all_log[log_at] = 0;
    }
    plat_mutex_unlock(&log_lock);
    va_end(a);
}
void rt_fatal(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    fprintf(stderr, "%sFATAL: ", all_log);
    vfprintf(stderr, fmt, a);
    fprintf(stderr, "\n");
    va_end(a);
    fflush(stderr);
    _Exit(70);
}
static int said(const char *what) { return strstr(all_log, what) != NULL; }
static const char *settings[16][2];
static int nsettings;
static void set(const char *key, const char *value) { settings[nsettings][0] = key, settings[nsettings++][1] = value; }
const char *cfg_get(const char *key) {
    for (int i = nsettings - 1; i >= 0; i--) if (!strcmp(settings[i][0], key)) return settings[i][1];
    return NULL;
}
const char *cfg_value(const char *key) { const char *v = cfg_get(key); return v ? v : "auto"; }
int cfg_bool(const char *key) { (void)key; return 0; }

// ---- the system: guest memory with a write watch, which an old kernel does not have
#define SPACE (6ull << 30)
static uint64_t base;                          // SPACE bytes of address space
#ifdef REAL_GPU
static void wrote(uint64_t a, uint64_t n) { (void)a, (void)n; }
static uint64_t written(uint64_t a, uint64_t n, uint64_t *pages, uint64_t max, int reset) { return plat_mem_written(a, n, pages, max, reset); }
#else
static int old_kernel;
static double commit_used = 20000, commit_limit = 57270, commit_growth;
int fixture_watch(void) { return old_kernel; }   // PLAT_WATCH_OLD
void fixture_commit(double *p, double *u, double *l) { *p = 1, *u = commit_used, *l = commit_limit; }
double fixture_growth(void) { return commit_growth; }
uint64_t fixture_writable(uint64_t addr, uint64_t n) { (void)addr; return n; }
static uint8_t *dirty;                         // a byte per page: written since the watch was asked
static PlatMutex dirty_guard = PLAT_MUTEX_INIT;
static void wrote(uint64_t a, uint64_t n) {
    plat_mutex_lock(&dirty_guard);
    memset(dirty + (a - base) / PAGE, 1, (size_t)((a + n - 1) / PAGE - a / PAGE + 1));
    plat_mutex_unlock(&dirty_guard);
}
static uint64_t written(uint64_t a, uint64_t n, uint64_t *pages, uint64_t max, int reset) {
    if (old_kernel) return UINT64_MAX;
    uint64_t got = 0, end = a + n;
    if (a < base) a = base;
    if (end > base + SPACE) end = base + SPACE;
    plat_mutex_lock(&dirty_guard);
    for (uint64_t p = (a - base) / PAGE, e = (end - base) / PAGE; p < e && got < max; p++) {
        const uint8_t *at = memchr(dirty + p, 1, (size_t)(e - p));
        if (!at) break;
        p = (uint64_t)(at - dirty);
        if (reset) dirty[p] = 0;
        pages[got++] = base + p * PAGE;
    }
    plat_mutex_unlock(&dirty_guard);
    return got;
}
#endif
uint64_t mem_written_pages(uint64_t a, uint64_t n, uint64_t *pages, uint64_t max) { return written(a, n, pages, max, 1); }
uint64_t mem_written_peek(uint64_t a, uint64_t n, uint64_t *pages, uint64_t max) { return written(a, n, pages, max, 0); }
int mem_prepare_range(uint64_t a, uint64_t n) { return a >= base && a + n <= base + SPACE; }
static int thaws;
void mem_thaw(uint64_t a, uint64_t n) { (void)a, (void)n, thaws++; }
int mem_freeze(uint64_t a) { (void)a; return 0; }
int mem_frozen(uint64_t a) { (void)a; return 0; }
void mem_freeze_stats(uint64_t *a, uint64_t *b, uint64_t *c, uint64_t *d) { *a = *b = *c = *d = 0; }
uint64_t kern_now_ns(void) { return plat_now_ns(); }

// ---- the rest of the runtime
unsigned rt_trace;
GfxStats gfx_counters;
void (*perf_gpu_stats)(PerfGpu *out);
int perf_gpu_timing(void) { return 0; }
uint64_t perf_begin(void) { return 0; }
void perf_end(int kind, uint64_t t0) { (void)kind, (void)t0; }
void perf_replay(uint64_t t0) { (void)t0; }
unsigned perf_replay_scope_begin(void) { return 0; }
void perf_replay_scope_end(unsigned p) { (void)p; }
void perf_gpu_wait(uint64_t t0) { (void)t0; }
void perf_gpu_busy(uint64_t ns) { (void)ns; }
void nvn_buffer_stats(int *live, uint64_t *made, uint64_t *gone) { *live = 0, *made = *gone = 0; }
void nvn_flush_stats(uint64_t out[2][3][2]) { memset(out, 0, sizeof(uint64_t) * 12); }
static uint32_t epoch = 1;
uint32_t vk_texture_epoch(void) { return epoch; }
void vk_texture_census(VkTexCensus *t) { memset(t, 0, sizeof *t); }
void vk_texture_descriptors_retire(uint64_t a, uint64_t n, uint64_t s) { (void)a, (void)n, (void)s; }
void vk_texture_range_gone(uint64_t lo, uint64_t n, VmaAllocation a) { (void)lo, (void)n, (void)a; }
void vk_texture_shutdown(void) {}
void vk_vertex_cache_buffer_written(const VkMemSpan *s, uint64_t n) { (void)s, (void)n; }
void vk_vertex_cache_shutdown(void) {}
void vk_vertex_cache_pool_shutdown(void) {}
void vk_exec_draw_buffer_gone(VkBuffer b) { (void)b; }
void vk_crumb(VkCommandBuffer cb, int kind, uint64_t n) { (void)cb, (void)kind, (void)n; }
void vk_device_fault_report(VkResult r) { (void)r; }
VkResult vk_device_idle(VkDevice d) { (void)d; return VK_SUCCESS; }
int vk_astc_mode(void) { return 0; }
void rec_begin(VkCommandBuffer cb) { (void)cb; }
int rec_end_cb(VkCommandBuffer cb, int crumb, uint64_t n) { (void)cb, (void)crumb, (void)n; return 0; }
VkResult rec_end_result(void) { return VK_SUCCESS; }
void rec_stats_log(void) {}
static int notices;
void menu_notice(UiTextId head, UiTextId text, unsigned seconds) { CHECK(head && text && seconds); notices++; }

#ifdef REAL_GPU
// ---- the graphics card: a Vulkan device
#undef vkCmdCopyBuffer
#undef vkCmdFillBuffer
#undef vkCmdPipelineBarrier2
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
int vk_init(void) { return 1; }
static PlatRMutex queue_guard;
void vk_queue_lock(void) { plat_rmutex_lock(&queue_guard); }
void vk_queue_unlock(void) { plat_rmutex_unlock(&queue_guard); }
void rc_vkCmdCopyBuffer(VkCommandBuffer cb, VkBuffer a, VkBuffer b, uint32_t n, const VkBufferCopy *r) { vkCmdCopyBuffer(cb, a, b, n, r); }
void rc_vkCmdFillBuffer(VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, VkDeviceSize n, uint32_t v) { vkCmdFillBuffer(cb, b, o, n, v); }
void rc_vkCmdPipelineBarrier2(VkCommandBuffer cb, const VkDependencyInfo *d) { vkCmdPipelineBarrier2(cb, d); }
void rc_vkCmdResetQueryPool(VkCommandBuffer cb, VkQueryPool p, uint32_t a, uint32_t b) { (void)cb, (void)p, (void)a, (void)b; }
void rc_vkCmdWriteTimestamp(VkCommandBuffer cb, VkPipelineStageFlagBits s, VkQueryPool p, uint32_t i) { (void)cb, (void)s, (void)p, (void)i; }
static volatile int32_t wrong, invalid;
typedef struct Buf Buf;                        // a VkBuffer
enum { DO_COPY, DO_FILL, DO_WRITE, DO_READ };
typedef struct { int what; Buf *from, *to; uint64_t src, dst, n; uint8_t value; uint8_t *want; const char *name; } Do;
typedef struct { Do o; VkBuffer buf; VmaAllocation alloc; const uint8_t *map; } Read;
static void read_done(void *arg) {
    Read *r = arg;
    vmaInvalidateAllocation(ctx.vma, r->alloc, 0, VK_WHOLE_SIZE);
    if (memcmp(r->map, r->o.want, (size_t)r->o.n)) fprintf(stderr, "%s: the GPU reads other bytes than were written\n", r->o.name), plat_inc32(&wrong);
    vmaDestroyBuffer(ctx.vma, r->buf, r->alloc);
    free(r->o.want), free(r);
}
static uint64_t rec_fence;
static void put(VkCommandBuffer cb, Do o) {
    VkMemoryBarrier2 all = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2, .srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                            .srcAccessMask = VK_ACCESS_2_MEMORY_WRITE_BIT, .dstStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                            .dstAccessMask = VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT};
    VkDependencyInfo di = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &all};
    vkCmdPipelineBarrier2(cb, &di);
    if (o.what == DO_WRITE) vkCmdFillBuffer(cb, (VkBuffer)(void *)o.to, o.dst, o.n, o.value * 0x01010101u);
    else {
        Read *r = calloc(1, sizeof *r);
        CHECK(r && o.what == DO_READ);
        r->o = o;
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = o.n, .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
        VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST, .flags = VMA_ALLOCATION_CREATE_MAPPED_BIT | VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT};
        VmaAllocationInfo info;
        CHECK(vmaCreateBuffer(ctx.vma, &bi, &ai, &r->buf, &r->alloc, &info) == VK_SUCCESS);
        r->map = info.pMappedData;
        vkCmdCopyBuffer(cb, (VkBuffer)(void *)o.from, r->buf, 1, &(VkBufferCopy){o.src, 0, o.n});
        vk_completion_add(rec_fence, read_done, r);
    }
    vkCmdPipelineBarrier2(cb, &di);
}
static VKAPI_ATTR VkBool32 VKAPI_CALL said_by_layer(VkDebugUtilsMessageSeverityFlagBitsEXT s, VkDebugUtilsMessageTypeFlagsEXT t,
                                                    const VkDebugUtilsMessengerCallbackDataEXT *d, void *u) {
    (void)s, (void)t, (void)u;
    // One buffer over the whole pool is larger than Intel's and AMD's drivers for Windows say they make, and they make it
    // (players' logs). Where one does not, the pool is imported in parts.
    if (!strstr(d->pMessage, "maxBufferSize")) fprintf(stderr, "validation: %s\n", d->pMessage), plat_inc32(&invalid);
    return VK_FALSE;
}
static int has(const VkExtensionProperties *e, uint32_t n, const char *name) {
    for (uint32_t i = 0; i < n; i++) if (!strcmp(e[i].extensionName, name)) return 1;
    return 0;
}
// Device `want` of the list; the number of devices.
static int device_make(int want) {
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_3};
    VkLayerProperties layers[64];
    uint32_t nl = 64, layer = 0;
    vkEnumerateInstanceLayerProperties(&nl, layers);
    for (uint32_t i = 0; i < nl; i++) layer |= !strcmp(layers[i].layerName, "VK_LAYER_KHRONOS_validation");
    const char *names[] = {"VK_LAYER_KHRONOS_validation"}, *utils[] = {VK_EXT_DEBUG_UTILS_EXTENSION_NAME};
    VkDebugUtilsMessengerCreateInfoEXT mi = {.sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT,
        .messageSeverity = VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT, .messageType = VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT, .pfnUserCallback = said_by_layer};
    VkInstanceCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app, .pNext = layer ? &mi : NULL,
                               .enabledLayerCount = layer, .ppEnabledLayerNames = names, .enabledExtensionCount = layer, .ppEnabledExtensionNames = utils};
    VkResult res = vkCreateInstance(&ii, NULL, &ctx.instance);
    if (res != VK_SUCCESS) { fprintf(stderr, "vkCreateInstance failed (%d)\n", (int)res); exit(1); }
    VkDebugUtilsMessengerEXT messenger;
    PFN_vkCreateDebugUtilsMessengerEXT make = (PFN_vkCreateDebugUtilsMessengerEXT)vkGetInstanceProcAddr(ctx.instance, "vkCreateDebugUtilsMessengerEXT");
    if (layer && make) make(ctx.instance, &mi, NULL, &messenger);
    VkPhysicalDevice pd[16];
    uint32_t n = 16;
    CHECK(vkEnumeratePhysicalDevices(ctx.instance, &n, pd) >= 0);
    if (want >= (int)n) return (int)n;
    ctx.phys = pd[want];
    vkGetPhysicalDeviceProperties(ctx.phys, &ctx.props), vkGetPhysicalDeviceMemoryProperties(ctx.phys, &ctx.mem_props);
    static VkExtensionProperties ep[512];
    uint32_t ne = 512, nx = 0;
    vkEnumerateDeviceExtensionProperties(ctx.phys, NULL, &ne, ep);
    const char *ext[2];
    CHECK(has(ep, ne, VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME));
    ext[nx++] = VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME;
    if (has(ep, ne, VK_EXT_MEMORY_BUDGET_EXTENSION_NAME)) ctx.has_memory_budget = 1, ext[nx++] = VK_EXT_MEMORY_BUDGET_EXTENSION_NAME;
    VkPhysicalDeviceExternalMemoryHostPropertiesEXT emh = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_MEMORY_HOST_PROPERTIES_EXT};
    VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &emh};
    vkGetPhysicalDeviceProperties2(ctx.phys, &p2);
    ctx.min_imported_host_alignment = (uint32_t)emh.minImportedHostPointerAlignment;
    VkQueueFamilyProperties qp[32];
    uint32_t nq = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(ctx.phys, &nq, qp);
    while (ctx.gfx_family < nq && !(qp[ctx.gfx_family].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ctx.gfx_family++;
    CHECK(ctx.gfx_family < nq);
    float one = 1;
    VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = ctx.gfx_family, .queueCount = 1, .pQueuePriorities = &one};
    VkPhysicalDeviceVulkan13Features f13 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .synchronization2 = 1, .maintenance4 = 1};
    VkPhysicalDeviceVulkan12Features f12 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, .pNext = &f13, .timelineSemaphore = 1};
    VkPhysicalDeviceFeatures2 f2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &f12};
    VkPhysicalDeviceFeatures f;
    vkGetPhysicalDeviceFeatures(ctx.phys, &f);
    f2.features.sparseBinding = f.sparseBinding, f2.features.sparseResidencyBuffer = f.sparseResidencyBuffer;
    VkDeviceCreateInfo di = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &f2, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi,
                             .enabledExtensionCount = nx, .ppEnabledExtensionNames = ext};
    res = vkCreateDevice(ctx.phys, &di, NULL, &ctx.device);
    CHECK(res == VK_SUCCESS);
    vkGetDeviceQueue(ctx.device, ctx.gfx_family, 0, &ctx.gfx_queue);
    VmaAllocatorCreateInfo vi = {.physicalDevice = ctx.phys, .device = ctx.device, .instance = ctx.instance, .vulkanApiVersion = VK_API_VERSION_1_3,
                                 .flags = ctx.has_memory_budget ? VMA_ALLOCATOR_CREATE_EXT_MEMORY_BUDGET_BIT : 0};
    CHECK(vmaCreateAllocator(&vi, &ctx.vma) == VK_SUCCESS);
    VkSemaphoreTypeCreateInfo ti = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_TYPE_CREATE_INFO, .semaphoreType = VK_SEMAPHORE_TYPE_TIMELINE};
    VkSemaphoreCreateInfo si = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO, .pNext = &ti};
    CHECK(vkCreateSemaphore(ctx.device, &si, NULL, &ctx.timeline) == VK_SUCCESS);
    return (int)n;
}

#else
// ---- the graphics card
enum { MAX_TYPES = 4 };
typedef struct {
    const char *name;
    int discrete;
    struct { uint64_t size, budget; int local; } heap[2];
    int nheaps;
    uint64_t largest, largest_buffer;          // an allocation, a buffer: above that the driver refuses
    int sparse;
    int old_kernel;
    const char *shadow;                        // TOTK_SHADOW
    const char *wants;                         // what the log must say of the large pool
    int import;                                // it is imported, in this many parts (1: whole)
    int staged;                                // it has its mirror alone
} Card;
static const Card *card;
typedef struct Mem { uint8_t *at; uint64_t size; int heap, type, import, live, bound; } Mem;
typedef struct Buf { uint64_t size; int sparse; Mem *mem; uint64_t off; Mem **page; } Buf;
#define SPARSE_PAGE 65536ull
static PlatRMutex gpu_guard;
static uint64_t heap_used[2];
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
int vk_init(void) { return 1; }
static PlatRMutex queue_guard;
void vk_queue_lock(void) { plat_rmutex_lock(&queue_guard); }
void vk_queue_unlock(void) { plat_rmutex_unlock(&queue_guard); }

static int large_host;                         // allocations of system memory as large as a shadow of the large pool
static int whole_helps;                        // once a whole mirror is gone there is memory again
static int refuse_pages, refuse_host;          // device-local pages, small host buffers: refused while nonzero
static uint64_t page_limit = UINT64_MAX;       // the sparse pages there is memory for
static int64_t pages_live;
static Mem *mem_new(int type, uint64_t size) {
    int heap = (int)ctx.mem_props.memoryTypes[type].heapIndex;
    if (size > card->largest || heap_used[heap] + size > card->heap[heap].size) return NULL;
    Mem *m = calloc(1, sizeof *m);
    CHECK(m);
    m->at = calloc(1, (size_t)size), m->size = size, m->heap = heap, m->type = type, m->live = 1;
    CHECK(m->at);
    heap_used[heap] += size;
    return m;
}
static void mem_gone(Mem *m) {
    CHECK(m && m->live);
    CHECK(!m->bound);                          // a page the GPU may still find in a sparse buffer
    m->live = 0;
    heap_used[m->heap] -= m->size;
    if (!m->import) free(m->at);
    m->at = NULL;
}
static int type_with(VkMemoryPropertyFlags need, VkMemoryPropertyFlags like, uint32_t bits) {
    int best = -1;
    for (uint32_t i = 0; i < ctx.mem_props.memoryTypeCount; i++) {
        VkMemoryPropertyFlags f = ctx.mem_props.memoryTypes[i].propertyFlags;
        if (!(bits >> i & 1) || (f & need) != need) continue;
        if (best < 0 || ((f & like) == like && (ctx.mem_props.memoryTypes[best].propertyFlags & like) != like)) best = (int)i;
    }
    return best;
}
VkResult VKAPI_CALL vkCreateBuffer(VkDevice d, const VkBufferCreateInfo *bi, const VkAllocationCallbacks *a, VkBuffer *b) {
    (void)d, (void)a;
    if (bi->size > card->largest_buffer) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    Buf *n = calloc(1, sizeof *n);
    CHECK(n);
    n->size = bi->size;
    if (bi->flags & VK_BUFFER_CREATE_SPARSE_BINDING_BIT) {
        CHECK(card->sparse);
        n->sparse = 1, n->page = calloc((size_t)((bi->size + SPARSE_PAGE - 1) / SPARSE_PAGE), sizeof *n->page);
        CHECK(n->page);
    }
    *b = (VkBuffer)(void *)n;
    return VK_SUCCESS;
}
void VKAPI_CALL vkDestroyBuffer(VkDevice d, VkBuffer b, const VkAllocationCallbacks *a) {
    (void)d, (void)a;
    Buf *n = (Buf *)(void *)b;
    CHECK(n && n->size);
    for (uint64_t i = 0; n->page && i < (n->size + SPARSE_PAGE - 1) / SPARSE_PAGE; i++) if (n->page[i]) n->page[i]->bound--;
    n->size = 0;
    free(n->page), n->page = NULL;
}
void VKAPI_CALL vkGetBufferMemoryRequirements(VkDevice d, VkBuffer b, VkMemoryRequirements *r) {
    (void)d;
    const Buf *n = (const Buf *)(void *)b;
    *r = (VkMemoryRequirements){n->size, 256, (1u << ctx.mem_props.memoryTypeCount) - 1};
    if (n->sparse) r->alignment = SPARSE_PAGE, r->size = (n->size + SPARSE_PAGE - 1) & ~(SPARSE_PAGE - 1);
}
static uint32_t host_types(void) {
    uint32_t bits = 0;
    for (uint32_t i = 0; i < ctx.mem_props.memoryTypeCount; i++)
        if (ctx.mem_props.memoryTypes[i].heapIndex == (uint32_t)(card->nheaps - 1) &&
            ctx.mem_props.memoryTypes[i].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT) bits |= 1u << i;
    return bits;
}
static VkResult VKAPI_CALL host_props(VkDevice d, VkExternalMemoryHandleTypeFlagBits t, const void *p,
                                      VkMemoryHostPointerPropertiesEXT *out) {
    (void)d, (void)t, (void)p;
    out->memoryTypeBits = host_types();
    return VK_SUCCESS;
}
PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice d, const char *name) {
    (void)d;
    CHECK(!strcmp(name, "vkGetMemoryHostPointerPropertiesEXT"));
    return (PFN_vkVoidFunction)host_props;
}
static int refuse_imports;                     // refused: the driver says no to every import
VkResult VKAPI_CALL vkAllocateMemory(VkDevice d, const VkMemoryAllocateInfo *ai, const VkAllocationCallbacks *a, VkDeviceMemory *out) {
    (void)d, (void)a;
    const VkImportMemoryHostPointerInfoEXT *im = ai->pNext;
    CHECK(im && im->sType == VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT);
    int heap = (int)ctx.mem_props.memoryTypes[ai->memoryTypeIndex].heapIndex;
    if (refuse_imports || ai->allocationSize > card->largest) return VK_ERROR_INVALID_EXTERNAL_HANDLE;
    Mem *m = calloc(1, sizeof *m);
    CHECK(m);
    *m = (Mem){.at = im->pHostPointer, .size = ai->allocationSize, .heap = heap, .type = (int)ai->memoryTypeIndex, .import = 1, .live = 1};
    heap_used[heap] += m->size;
    *out = (VkDeviceMemory)(void *)m;
    return VK_SUCCESS;
}
VkResult VKAPI_CALL vkBindBufferMemory(VkDevice d, VkBuffer b, VkDeviceMemory m, VkDeviceSize o) {
    (void)d;
    ((Buf *)(void *)b)->mem = (Mem *)(void *)m, ((Buf *)(void *)b)->off = o;
    return VK_SUCCESS;
}
void VKAPI_CALL vkFreeMemory(VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *a) { (void)d, (void)a; mem_gone((Mem *)(void *)m); }
void VKAPI_CALL vkGetPhysicalDeviceProperties2(VkPhysicalDevice p, VkPhysicalDeviceProperties2 *p2) {
    (void)p;
    for (VkBaseOutStructure *s = p2->pNext; s; s = s->pNext) {
        if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES)
            ((VkPhysicalDeviceMaintenance3Properties *)(void *)s)->maxMemoryAllocationSize = card->largest;
        if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_4_PROPERTIES)
            ((VkPhysicalDeviceMaintenance4Properties *)(void *)s)->maxBufferSize = card->largest_buffer;
    }
}
void VKAPI_CALL vkGetPhysicalDeviceMemoryProperties2(VkPhysicalDevice p, VkPhysicalDeviceMemoryProperties2 *p2) {
    (void)p;
    p2->memoryProperties = ctx.mem_props;
    VkPhysicalDeviceMemoryBudgetPropertiesEXT *b = p2->pNext;
    CHECK(b && b->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT);
    for (int h = 0; h < card->nheaps; h++) b->heapBudget[h] = card->heap[h].budget, b->heapUsage[h] = heap_used[h];
}
void VKAPI_CALL vkGetPhysicalDeviceFeatures(VkPhysicalDevice p, VkPhysicalDeviceFeatures *f) {
    (void)p;
    memset(f, 0, sizeof *f);
    f->sparseBinding = f->sparseResidencyBuffer = (VkBool32)card->sparse;
}
void VKAPI_CALL vkGetPhysicalDeviceQueueFamilyProperties(VkPhysicalDevice p, uint32_t *n, VkQueueFamilyProperties *q) {
    (void)p;
    *n = 1;
    if (q) memset(q, 0, sizeof *q), q->queueFlags = VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_SPARSE_BINDING_BIT;
}
void VKAPI_CALL vkGetDeviceImageMemoryRequirements(VkDevice d, const VkDeviceImageMemoryRequirements *i, VkMemoryRequirements2 *r) { (void)d, (void)i, (void)r; CHECK(0); }

// ---- VMA: every allocation is memory of its own
VkResult vmaCreateBuffer(VmaAllocator v, const VkBufferCreateInfo *bi, const VmaAllocationCreateInfo *ai, VkBuffer *b,
                         VmaAllocation *out, VmaAllocationInfo *info) {
    (void)v;
    int mapped = (ai->flags & VMA_ALLOCATION_CREATE_MAPPED_BIT) != 0;
    VkMemoryPropertyFlags need = ai->requiredFlags, like = ai->preferredFlags;
    if (mapped) need |= VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT;
    if (ai->usage == VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE) like |= VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    if (mapped && bi->size >= 4000 * MB) return large_host++, VK_ERROR_OUT_OF_DEVICE_MEMORY;   // nobody here has that much to spare
    if (mapped && refuse_host && bi->size < 4000 * MB) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    VkResult r = vkCreateBuffer(NULL, bi, NULL, b);
    if (r != VK_SUCCESS) return r;
    plat_rmutex_lock(&gpu_guard);
    int type = type_with(need, like, ai->memoryTypeBits ? ai->memoryTypeBits : ~0u);
    Mem *m = type < 0 ? NULL : mem_new(type, bi->size);
    plat_rmutex_unlock(&gpu_guard);
    if (!m) return vkDestroyBuffer(NULL, *b, NULL), VK_ERROR_OUT_OF_DEVICE_MEMORY;
    ((Buf *)(void *)*b)->mem = m;
    *out = (VmaAllocation)(void *)m;
    if (info) memset(info, 0, sizeof *info), info->memoryType = (uint32_t)type, info->size = m->size, info->pMappedData = mapped ? m->at : NULL;
    return VK_SUCCESS;
}
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {
    (void)v;
    plat_rmutex_lock(&gpu_guard);
    if (whole_helps && ((Buf *)(void *)b)->size >= 64 * MB) refuse_host = 0, page_limit = UINT64_MAX;
    vkDestroyBuffer(NULL, b, NULL), mem_gone((Mem *)(void *)a);
    plat_rmutex_unlock(&gpu_guard);
}
VkResult vmaAllocateMemory(VmaAllocator v, const VkMemoryRequirements *req, const VmaAllocationCreateInfo *ai, VmaAllocation *out, VmaAllocationInfo *info) {
    (void)v;
    if (ai->flags & VMA_ALLOCATION_CREATE_MAPPED_BIT) return large_host++, VK_ERROR_OUT_OF_DEVICE_MEMORY;   // a chunk of a shadow
    CHECK(req->size == SPARSE_PAGE);
    if (refuse_pages || (uint64_t)pages_live >= page_limit) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    plat_rmutex_lock(&gpu_guard);
    Mem *m = mem_new(type_with(ai->requiredFlags, 0, req->memoryTypeBits), req->size);
    if (m) pages_live++;
    plat_rmutex_unlock(&gpu_guard);
    if (!m) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    *out = (VmaAllocation)(void *)m;
    memset(info, 0, sizeof *info);
    info->memoryType = (uint32_t)m->type, info->deviceMemory = (VkDeviceMemory)(void *)m;
    return VK_SUCCESS;
}
void vmaFreeMemory(VmaAllocator v, VmaAllocation a) {
    (void)v;
    plat_rmutex_lock(&gpu_guard);
    mem_gone((Mem *)(void *)a), pages_live--;
    plat_rmutex_unlock(&gpu_guard);
}
VkResult vmaBindBufferMemory(VmaAllocator v, VmaAllocation a, VkBuffer b) { (void)v, (void)a, (void)b; CHECK(0); return VK_SUCCESS; }
void vmaDestroyImage(VmaAllocator v, VkImage i, VmaAllocation a) { (void)v, (void)i, (void)a; CHECK(0); }
void vmaGetAllocationInfo(VmaAllocator v, VmaAllocation a, VmaAllocationInfo *info) {
    (void)v;
    memset(info, 0, sizeof *info), info->memoryType = (uint32_t)((Mem *)(void *)a)->type;
}
void vmaGetHeapBudgets(VmaAllocator v, VmaBudget *b) {
    (void)v;
    for (int h = 0; h < card->nheaps; h++) memset(&b[h], 0, sizeof b[h]), b[h].usage = heap_used[h], b[h].budget = card->heap[h].budget;
}
VkResult vmaFindMemoryTypeIndexForBufferInfo(VmaAllocator v, const VkBufferCreateInfo *b, const VmaAllocationCreateInfo *a, uint32_t *t) {
    (void)v, (void)b, (void)a, (void)t;
    return VK_ERROR_FEATURE_NOT_PRESENT;       // no staging pool of its own: the default one
}
VkResult vmaCreatePool(VmaAllocator v, const VmaPoolCreateInfo *i, VmaPool *p) { (void)v, (void)i, (void)p; CHECK(0); return VK_SUCCESS; }
void vmaDestroyPool(VmaAllocator v, VmaPool p) { (void)v, (void)p; CHECK(0); }
VkResult vmaFlushAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize n) { (void)v, (void)a, (void)o, (void)n; return VK_SUCCESS; }
VkResult vmaInvalidateAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize n) { (void)v, (void)a, (void)o, (void)n; return VK_SUCCESS; }

// ---- command buffers, fences, timelines
enum { DO_COPY, DO_FILL, DO_WRITE, DO_READ };
typedef struct { int what; Buf *from, *to; uint64_t src, dst, n; uint8_t value; uint8_t *want; const char *name; } Do;
typedef struct { Do *op; int n, cap; } Cmd;
typedef struct { uint64_t value; } Timeline;
typedef struct { Cmd *cmd[4]; int n; Timeline *signal; uint64_t value; int *fence; } Work;
static Work work[256];
static int nwork, gpu_held;                    // held: the GPU has not begun what it was given
static uint64_t held_until;                    // when it does by itself
static int wrong;                              // reads that found other bytes than the game would
static uint8_t *at(Buf *b, uint64_t off, uint64_t *run) {   // NULL: no memory there
    CHECK(off < b->size);
    if (!b->sparse) {
        CHECK(b->mem && b->mem->live);
        *run = b->size - off;
        return b->mem->at + b->off + off;
    }
    *run = SPARSE_PAGE - off % SPARSE_PAGE;
    Mem *m = b->page[off / SPARSE_PAGE];
    if (!m) return NULL;
    CHECK(m->live);
    return m->at + off % SPARSE_PAGE;
}
static void run_op(const Do *o) {
    for (uint64_t k = 0; k < o->n;) {
        uint64_t r1 = o->n - k, r2 = r1, n;
        uint8_t *s = o->from ? at(o->from, o->src + k, &r1) : NULL, *d = o->to ? at(o->to, o->dst + k, &r2) : NULL;
        n = o->n - k < r1 ? o->n - k : r1;
        if (r2 < n) n = r2;
        if (o->what == DO_COPY && d) s ? (void)memcpy(d, s, (size_t)n) : (void)memset(d, 0, (size_t)n);
        if ((o->what == DO_FILL || o->what == DO_WRITE) && d) memset(d, o->value, (size_t)n);
        if (o->what == DO_READ && (!s || memcmp(s, o->want + k, (size_t)n))) {
            if (wrong++ < 4) fprintf(stderr, "%s: the GPU reads %s\n", o->name, s ? "other bytes than were written" : "where there is no memory");
            return;
        }
        k += n;
    }
}
static void gpu_run(void) {
    plat_rmutex_lock(&gpu_guard);
    gpu_held = 0;
    for (int i = 0; i < nwork; i++) {
        for (int c = 0; c < work[i].n; c++)
            for (int k = 0; k < work[i].cmd[c]->n; k++) run_op(&work[i].cmd[c]->op[k]);
        if (work[i].signal) __atomic_store_n(&work[i].signal->value, work[i].value, __ATOMIC_RELEASE);
        if (work[i].fence) __atomic_store_n(work[i].fence, 1, __ATOMIC_RELEASE);
    }
    nwork = 0;
    plat_rmutex_unlock(&gpu_guard);
}
static void gpu_give(Work w) {
    plat_rmutex_lock(&gpu_guard);
    CHECK(nwork < 256);
    work[nwork++] = w;
    if (!gpu_held) gpu_run();
    plat_rmutex_unlock(&gpu_guard);
}
static void put(VkCommandBuffer cb, Do o) {
    Cmd *c = (Cmd *)(void *)cb;
    if (c->n == c->cap) c->cap = c->cap ? 2 * c->cap : 64, c->op = realloc(c->op, sizeof *c->op * (size_t)c->cap);
    CHECK(c->op);
    c->op[c->n++] = o;
}
void rc_vkCmdCopyBuffer(VkCommandBuffer cb, VkBuffer a, VkBuffer b, uint32_t n, const VkBufferCopy *r) {
    Buf *s = (Buf *)(void *)a, *d = (Buf *)(void *)b;
    CHECK(s && d);
    for (uint32_t i = 0; i < n; i++) {
        CHECK(r[i].size && r[i].srcOffset + r[i].size <= s->size && r[i].dstOffset + r[i].size <= d->size);
        put(cb, (Do){.what = DO_COPY, .from = s, .to = d, .src = r[i].srcOffset, .dst = r[i].dstOffset, .n = r[i].size});
    }
}
void rc_vkCmdFillBuffer(VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, VkDeviceSize n, uint32_t v) {
    Buf *d = (Buf *)(void *)b;
    put(cb, (Do){.what = DO_FILL, .to = d, .dst = o, .n = n == VK_WHOLE_SIZE ? d->size - o : n, .value = (uint8_t)v});
}
void rc_vkCmdPipelineBarrier2(VkCommandBuffer cb, const VkDependencyInfo *d) { (void)cb, (void)d; }
void rc_vkCmdResetQueryPool(VkCommandBuffer cb, VkQueryPool p, uint32_t a, uint32_t b) { (void)cb, (void)p, (void)a, (void)b; }
void rc_vkCmdWriteTimestamp(VkCommandBuffer cb, VkPipelineStageFlagBits s, VkQueryPool p, uint32_t i) { (void)cb, (void)s, (void)p, (void)i; }
VkResult VKAPI_CALL vkCreateCommandPool(VkDevice d, const VkCommandPoolCreateInfo *i, const VkAllocationCallbacks *a, VkCommandPool *p) { (void)d, (void)i, (void)a; *p = (VkCommandPool)(uintptr_t)1; return VK_SUCCESS; }
void VKAPI_CALL vkDestroyCommandPool(VkDevice d, VkCommandPool p, const VkAllocationCallbacks *a) { (void)d, (void)p, (void)a; }
VkResult VKAPI_CALL vkAllocateCommandBuffers(VkDevice d, const VkCommandBufferAllocateInfo *i, VkCommandBuffer *c) { (void)d; CHECK(i->commandBufferCount == 1); *c = (VkCommandBuffer)calloc(1, sizeof(Cmd)); return VK_SUCCESS; }
void VKAPI_CALL vkFreeCommandBuffers(VkDevice d, VkCommandPool p, uint32_t n, const VkCommandBuffer *c) { (void)d, (void)p, (void)n, (void)c; }
VkResult VKAPI_CALL vkBeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *i) { (void)i; ((Cmd *)(void *)cb)->n = 0; return VK_SUCCESS; }
VkResult VKAPI_CALL vkEndCommandBuffer(VkCommandBuffer cb) { (void)cb; return VK_SUCCESS; }
VkResult VKAPI_CALL vkResetCommandBuffer(VkCommandBuffer cb, VkCommandBufferResetFlags f) { (void)cb, (void)f; return VK_SUCCESS; }
VkResult VKAPI_CALL vkCreateFence(VkDevice d, const VkFenceCreateInfo *i, const VkAllocationCallbacks *a, VkFence *f) { (void)d, (void)i, (void)a; *f = (VkFence)(void *)calloc(1, sizeof(int)); return VK_SUCCESS; }
void VKAPI_CALL vkDestroyFence(VkDevice d, VkFence f, const VkAllocationCallbacks *a) { (void)d, (void)f, (void)a; }
VkResult VKAPI_CALL vkResetFences(VkDevice d, uint32_t n, const VkFence *f) { (void)d, (void)n; *(int *)(void *)*f = 0; return VK_SUCCESS; }
VkResult VKAPI_CALL vkGetFenceStatus(VkDevice d, VkFence f) { (void)d; return __atomic_load_n((int *)(void *)f, __ATOMIC_ACQUIRE) ? VK_SUCCESS : VK_NOT_READY; }
VkResult VKAPI_CALL vkWaitForFences(VkDevice d, uint32_t n, const VkFence *f, VkBool32 all, uint64_t ns) { (void)d, (void)n, (void)all, (void)ns; gpu_run(); CHECK(*(int *)(void *)*f); return VK_SUCCESS; }
VkResult VKAPI_CALL vkCreateSemaphore(VkDevice d, const VkSemaphoreCreateInfo *i, const VkAllocationCallbacks *a, VkSemaphore *s) { (void)d, (void)i, (void)a; *s = (VkSemaphore)(void *)calloc(1, sizeof(Timeline)); return VK_SUCCESS; }
void VKAPI_CALL vkDestroySemaphore(VkDevice d, VkSemaphore s, const VkAllocationCallbacks *a) { (void)d, (void)s, (void)a; }
VkResult VKAPI_CALL vkGetSemaphoreCounterValue(VkDevice d, VkSemaphore s, uint64_t *v) { (void)d; *v = __atomic_load_n(&((Timeline *)(void *)s)->value, __ATOMIC_ACQUIRE); return VK_SUCCESS; }
VkResult VKAPI_CALL vkSignalSemaphore(VkDevice d, const VkSemaphoreSignalInfo *i) { (void)d, (void)i; CHECK(0); return VK_SUCCESS; }
VkResult VKAPI_CALL vkWaitSemaphores(VkDevice d, const VkSemaphoreWaitInfo *w, uint64_t ns) {
    (void)d;
    Timeline *t = (Timeline *)(void *)w->pSemaphores[0];
    for (uint64_t t0 = plat_now_ns(); __atomic_load_n(&t->value, __ATOMIC_ACQUIRE) < w->pValues[0]; plat_sleep_ms(1)) {
        if (gpu_held && plat_now_ns() > held_until) gpu_run();
        if (plat_now_ns() - t0 > ns) return VK_TIMEOUT;
    }
    return VK_SUCCESS;
}
VkResult VKAPI_CALL vkCreateQueryPool(VkDevice d, const VkQueryPoolCreateInfo *i, const VkAllocationCallbacks *a, VkQueryPool *p) { (void)d, (void)i, (void)a, (void)p; return VK_ERROR_UNKNOWN; }
void VKAPI_CALL vkDestroyQueryPool(VkDevice d, VkQueryPool p, const VkAllocationCallbacks *a) { (void)d, (void)p, (void)a; }
VkResult VKAPI_CALL vkGetQueryPoolResults(VkDevice d, VkQueryPool p, uint32_t a, uint32_t b, size_t n, void *v, VkDeviceSize s, VkQueryResultFlags f) { (void)d, (void)p, (void)a, (void)b, (void)n, (void)v, (void)s, (void)f; return VK_NOT_READY; }
void VKAPI_CALL vkDestroyImage(VkDevice d, VkImage i, const VkAllocationCallbacks *a) { (void)d, (void)i, (void)a; }
void VKAPI_CALL vkDestroyImageView(VkDevice d, VkImageView i, const VkAllocationCallbacks *a) { (void)d, (void)i, (void)a; }
void VKAPI_CALL vkDestroyBufferView(VkDevice d, VkBufferView i, const VkAllocationCallbacks *a) { (void)d, (void)i, (void)a; }
static int step_ms;                            // the queue takes this long for a submission, and ends them one by one
static void gpu_step(void) {
    plat_rmutex_lock(&gpu_guard);
    int n = 0, last = 0;
    for (; n < nwork && !last; n++) {
        for (int c = 0; c < work[n].n; c++)
            for (int k = 0; k < work[n].cmd[c]->n; k++) run_op(&work[n].cmd[c]->op[k]);
        if (work[n].fence) __atomic_store_n(work[n].fence, 1, __ATOMIC_RELEASE);
        if ((last = work[n].signal != NULL)) __atomic_store_n(&work[n].signal->value, work[n].value, __ATOMIC_RELEASE);
    }
    memmove(work, work + n, sizeof *work * (size_t)(nwork - n)), nwork -= n;
    plat_rmutex_unlock(&gpu_guard);
}
VkResult VKAPI_CALL vkQueueWaitIdle(VkQueue q) {
    (void)q;
    while (step_ms && nwork) gpu_step(), plat_sleep_ms((uint32_t)step_ms);
    gpu_run();
    return VK_SUCCESS;
}
VkResult VKAPI_CALL vkQueueSubmit(VkQueue q, uint32_t n, const VkSubmitInfo *s, VkFence f) {
    (void)q;
    CHECK(n == 1 && s->commandBufferCount == 1);
    gpu_give((Work){.cmd = {(Cmd *)(void *)s->pCommandBuffers[0]}, .n = 1, .fence = (int *)(void *)f});
    return VK_SUCCESS;
}
static uint64_t bind_value;                    // the newest value a bind batch signals
VkResult VKAPI_CALL vkQueueSubmit2(VkQueue q, uint32_t n, const VkSubmitInfo2 *s, VkFence f) {
    (void)q;
    CHECK(n == 1 && s->commandBufferInfoCount <= 4);
    Work w = {.n = (int)s->commandBufferInfoCount, .fence = (int *)(void *)f};
    for (uint32_t i = 0; i < s->waitSemaphoreInfoCount; i++) CHECK(s->pWaitSemaphoreInfos[i].value <= bind_value);   // else for ever
    for (int i = 0; i < w.n; i++) w.cmd[i] = (Cmd *)(void *)s->pCommandBufferInfos[i].commandBuffer;
    if (s->signalSemaphoreInfoCount) w.signal = (Timeline *)(void *)s->pSignalSemaphoreInfos->semaphore, w.value = s->pSignalSemaphoreInfos->value;
    gpu_give(w);
    return VK_SUCCESS;
}
static int bind_fails, bind_most = 1 << 30, bind_lost;   // refused: the next so many batches, those with more binds
static uint64_t bind_not = UINT64_MAX;         // the page (its offset) that is not bound, however few go with it:
static int bind_not_for = 1 << 30;             // so many times
VkResult VKAPI_CALL vkQueueBindSparse(VkQueue q, uint32_t n, const VkBindSparseInfo *b, VkFence f) {
    (void)q;
    CHECK(n == 1 && !f && b->signalSemaphoreCount == 1);
    const VkTimelineSemaphoreSubmitInfo *t = b->pNext;
    uint32_t all = 0;
    if (bind_lost) return VK_ERROR_DEVICE_LOST;
    for (uint32_t i = 0; i < b->bufferBindCount; i++) {
        all += b->pBufferBinds[i].bindCount;
        CHECK(b->pBufferBinds[i].bindCount);
        for (uint32_t k = 0; k < b->pBufferBinds[i].bindCount; k++)
            if (b->pBufferBinds[i].pBinds[k].memory && b->pBufferBinds[i].pBinds[k].resourceOffset == bind_not && bind_not_for > 0)
                return bind_not_for--, VK_ERROR_OUT_OF_DEVICE_MEMORY;
    }
    if (bind_fails > 0) return bind_fails--, VK_ERROR_OUT_OF_HOST_MEMORY;
    if (all > (uint32_t)bind_most) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    // Binds are not ordered with the parts: a page that work still on its way uses must not be taken from it.
    plat_rmutex_lock(&gpu_guard);
    Timeline *s = (Timeline *)(void *)b->pSignalSemaphores[0];
    CHECK(!b->waitSemaphoreCount || t->pWaitSemaphoreValues[0] <= s->value);
    CHECK(t->pSignalSemaphoreValues[0] > s->value);
    for (uint32_t i = 0; i < b->bufferBindCount; i++) {
        Buf *to = (Buf *)(void *)b->pBufferBinds[i].buffer;
        for (uint32_t k = 0; k < b->pBufferBinds[i].bindCount; k++) {
            const VkSparseMemoryBind *x = &b->pBufferBinds[i].pBinds[k];
            Mem **page = &to->page[x->resourceOffset / SPARSE_PAGE], *m = (Mem *)(void *)x->memory;
            CHECK(x->resourceOffset % SPARSE_PAGE == 0 && x->size <= SPARSE_PAGE && (!m || m->live));
            if (*page) (*page)->bound--;
            if ((*page = m)) m->bound++;
        }
    }
    bind_value = t->pSignalSemaphoreValues[0];
    __atomic_store_n(&s->value, bind_value, __ATOMIC_RELEASE);
    plat_rmutex_unlock(&gpu_guard);
    return VK_SUCCESS;
}

#endif

// ---- the replay (vk_exec.c), as far as memory is concerned
static _Thread_local int here;
static int again_left, gave_back, commands;
static VkCommandBuffer rec;
#ifndef REAL_GPU
static uint64_t rec_fence;
#endif
uint64_t vk_exec_recording_fence(void) { return here ? rec_fence : 0; }
int vk_exec_runs_again(void) { return here && again_left; }
int vk_exec_leave_out(void) { return vk_mem_back_wanted() && vk_mem_refused_yet() && vk_exec_runs_again(); }
static int give_back(void) {                   // vk_exec.c give_back
    int again = vk_mem_refused_here();
    vk_mem_mirror_end(rec, rec_fence);
    rec = vk_sync_split_wait();
    vk_mem_give_back("the driver refused an allocation");
    vk_mem_refused_here();
    gave_back++;
    return again;
}
static void command(void (*fn)(void)) {        // vk_exec.c walk
    for (int twice = 0;; twice = 1) {
        again_left = !twice, commands++;
        fn();
        if (!(vk_mem_back_wanted() && give_back() && !twice)) break;
    }
    again_left = 0;
}
static int record(VkCommandBuffer cb, uint64_t fence, uint64_t ticks, void *steps) {   // vk_exec.c record_impl
    (void)ticks;
    rec = cb, rec_fence = fence, here = 1, epoch++;
    vk_mem_refused_here();
    vk_mem_mirror_begin();
    ((void (*)(void))(uintptr_t)steps)();
    here = 0;
    vk_mem_mirror_end(rec, fence);
    return 1;
}
static void submit(void (*steps)(void)) { vk_sync_submit_record(record, (void *)(uintptr_t)steps, 0); }
static void split(void) { rec = vk_sync_split(); }
static VkMemSpan span(uint64_t addr, uint64_t n) {   // a binding
    VkMemSpan sp;
    CHECK(vk_mem_resolve(addr, 1, &sp));
    VK_MEM_USE(sp, n);
    return sp;
}
static int left_out;                           // accesses without a buffer: the draw is left out
static void gpu_reads(uint64_t addr, uint64_t n, const char *name) {
    VkMemSpan sp = span(addr, n);
    if (!sp.buffer) return (void)left_out++;
    Do o = {.what = DO_READ, .from = (Buf *)(void *)sp.buffer, .src = sp.offset, .n = n, .want = malloc((size_t)n), .name = name};
    CHECK(o.want);
    memcpy(o.want, (const void *)(uintptr_t)addr, (size_t)n);
    put(rec, o);
}
static void gpu_reads_value(uint64_t addr, uint64_t n, uint8_t v, const char *name) {   // what the GPU itself wrote before
    VkMemSpan sp = span(addr, n);
    if (!sp.buffer) return (void)left_out++;
    Do o = {.what = DO_READ, .from = (Buf *)(void *)sp.buffer, .src = sp.offset, .n = n, .want = malloc((size_t)n), .name = name};
    memset(o.want, v, (size_t)n);
    put(rec, o);
}
typedef struct { uint64_t addr, n; } Note;
static void note_done(void *arg) { vk_gpu_written(((Note *)arg)->addr, ((Note *)arg)->n); wrote(((Note *)arg)->addr, ((Note *)arg)->n); free(arg); }
static void gpu_writes_to(VkMemSpan sp, uint64_t addr, uint64_t n, uint8_t v) {
    if (!sp.buffer) return (void)left_out++;
    put(rec, (Do){.what = DO_WRITE, .to = (Buf *)(void *)sp.buffer, .dst = sp.offset, .n = n, .value = v});
    vk_mem_gpu_wrote(&sp, n);
    vk_mem_gpu_pending(addr, n);
    Note *note = malloc(sizeof *note);
    *note = (Note){addr, n};
    vk_completion_add(rec_fence, note_done, note);
}
static void gpu_writes(uint64_t addr, uint64_t n, uint8_t v) { gpu_writes_to(span(addr, n), addr, n, v); }
static void cpu_writes(uint64_t addr, uint64_t n, uint8_t v) { memset((void *)(uintptr_t)addr, v, (size_t)n); wrote(addr, n); }
static int guest_is(uint64_t addr, uint64_t n, uint8_t v) {
    for (uint64_t i = 0; i < n; i++) if (((const uint8_t *)(uintptr_t)addr)[i] != v) return 0;
    return 1;
}

// ---- the game's pools
static pool_t small_pool, big_pool, shader_pool;
static uint64_t big;                           // the large one's address
#define BIG (4655 * MB)
#define PIECE (24 * MB)                        // of the large pool's start and end have memory
static void piece(uint64_t a, uint64_t n) { a &= ~(PAGE - 1); CHECK(plat_mem_commit(a, (size_t)((n + 2 * PAGE - 1) & ~(PAGE - 1)))); }
static void pool_make(pool_t *p, uint64_t at_, uint64_t size) {
    p->mem = (void *)(uintptr_t)at_, p->size = size, p->flags = 0xa2;
    CHECK(vk_pool_init(p));
}
static void space_make(int watch) {
    for (uint64_t a = 0x100000000ull; !base && a < 0x7000000000ull; a += 1ull << 30) if (plat_mem_reserve(a, SPACE, watch)) base = a;
    CHECK(base);
}
static void pools_make(int whole) {
    vk_mem_class_log(&ctx.props, &ctx.mem_props);
    uint64_t small = base + 0x1fc000;
    big = base + 0x6fd000;                     // not at a 64 KiB border, as in the game
    uint64_t shader = big + BIG + 0x3000;
    if (whole) piece(big, BIG - PAGE);         // a driver takes no import of memory that is not there
    piece(small, 4 * MB), piece(big, PIECE), piece(big + BIG - PIECE, PIECE - PAGE), piece(big + 2040 * MB, PIECE), piece(shader, 80 * MB);
    pool_make(&small_pool, small, 4 * MB), pool_make(&big_pool, big, BIG), pool_make(&shader_pool, shader, 80 * MB);
}
#ifndef REAL_GPU
static void start(const Card *c) {
    card = c, old_kernel = c->old_kernel;
    if (c->shadow) set("TOTK_SHADOW", c->shadow);
    space_make(0);
    dirty = calloc(1, SPACE / PAGE);
    CHECK(dirty);
    VkPhysicalDeviceMemoryProperties *m = &ctx.mem_props;
    m->memoryHeapCount = (uint32_t)c->nheaps;
    for (int h = 0; h < c->nheaps; h++) m->memoryHeaps[h] = (VkMemoryHeap){c->heap[h].size, c->heap[h].local ? VK_MEMORY_HEAP_DEVICE_LOCAL_BIT : 0};
    uint32_t host = (uint32_t)(c->nheaps - 1), one = c->nheaps == 1 ? VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT : 0;
    m->memoryTypeCount = MAX_TYPES;
    m->memoryTypes[0] = (VkMemoryType){VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0};
    m->memoryTypes[1] = (VkMemoryType){one | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, host};
    m->memoryTypes[2] = (VkMemoryType){one | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT | VK_MEMORY_PROPERTY_HOST_CACHED_BIT, host};
    m->memoryTypes[3] = (VkMemoryType){VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, 0};
    ctx.device = (VkDevice)(uintptr_t)1, ctx.vma = (VmaAllocator)(uintptr_t)1, ctx.has_memory_budget = 1, ctx.min_imported_host_alignment = 4096;
    ctx.props.deviceType = c->discrete ? VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU : VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU;
    snprintf(ctx.props.deviceName, sizeof ctx.props.deviceName, "%s", c->name);
    vkCreateSemaphore(NULL, NULL, NULL, &ctx.timeline);
    pools_make(0);
}
#endif
static const PoolRec *record_of(const pool_t *p) {
    for (int i = 0; i < pool_index.n; i++) if (pool_index.e[i].key == p) return pool_index.e[i].buf;
    return NULL;
}

// ---- what every way has to do
static void steps_read(void) {
    gpu_reads((uint64_t)(uintptr_t)small_pool.mem + 100, 5000, "the small pool");
    gpu_reads(big + 0x10040, 3 * 65536, "the large pool's start");
    gpu_reads(big + 2046 * MB, 4 * MB, "across the large pool's middle");
    gpu_reads(big + BIG - 70000, 70000, "the large pool's end");
    gpu_reads((uint64_t)(uintptr_t)shader_pool.mem + 7 * MB, 9000, "the shader pool");
}
static void steps_write(void) {
    gpu_writes(big + 0x20000 + 12, 9000, 0x5b);
    split();
    gpu_reads_value(big + 0x20000 + 12, 9000, 0x5b, "a write of the part before");
    gpu_reads(big + 0x10040, 60000, "bytes nobody writes");
    gpu_writes((uint64_t)(uintptr_t)small_pool.mem + 64, 128, 0x5c);
}
static void fill_all(void) {
    cpu_writes((uint64_t)(uintptr_t)small_pool.mem, 65536, 0x11);
    for (int i = 0; i < 64; i++) {
        cpu_writes(big + (uint64_t)i * 65536 + 5, 60000, (uint8_t)(0x20 + i));
        cpu_writes(big + 2040 * MB + (uint64_t)i * 196608, 190000, (uint8_t)(0x60 + i));
        cpu_writes(big + BIG - PIECE + (uint64_t)i * 65536 * 5, 65536 * 5, (uint8_t)(0xa0 + i));
    }
    cpu_writes((uint64_t)(uintptr_t)shader_pool.mem + 7 * MB, 20000, 0x17);
}
static void exercise(void) {
    fill_all();
    submit(steps_read);
    submit(steps_write);
    vk_sync_finish();
    CHECK(!wrong);
    if (left_out) { fprintf(stderr, "%s%d accesses of the GPU found no buffer: such draws are left out\n", all_log, left_out); exit(1); }
    CHECK(guest_is(big + 0x20000 + 12, 9000, 0x5b) && guest_is((uint64_t)(uintptr_t)small_pool.mem + 64, 128, 0x5c));
    cpu_writes(big + 0x20000 + 4000, 100, 0x77), cpu_writes(big + BIG - 300, 200, 0x78);
    submit(steps_read);
    vk_sync_finish();
    CHECK(!wrong && !left_out);
}

#ifndef REAL_GPU
// Integrated GPUs: AMD's driver for Windows shows a third of the memory it may use as system memory and two thirds as its
// own (public reports: a Radeon 740M, 780M, 890M; a 890M in a PC with 96 GB), Intel's one heap, RADV the same thirds. The
// wants: the line about the large pool that a player's log must have.
#define GIB4 (4096 * MB)
static const Card ways[] = {
    {"AMD Radeon 740M", 0, {{5380 * MB, 5380 * MB, 1}, {2690 * MB, 2690 * MB, 0}}, 2, 2048 * MB, UINT64_MAX, 1, 0, NULL, "partial mirror", 0, 1},
    {"AMD Radeon 780M", 0, {{10852 * MB, 10852 * MB, 1}, {5426 * MB, 5426 * MB, 0}}, 2, 2048 * MB, UINT64_MAX, 1, 0, NULL, "partial mirror", 0, 1},
    {"AMD Radeon 890M, 32 GB", 0, {{16312 * MB, 16312 * MB, 1}, {8153 * MB, 8153 * MB, 0}}, 2, 2048 * MB, UINT64_MAX, 1, 0, NULL, "imported in 3 parts", 3, 0},
    {"AMD Radeon 890M, 96 GB", 0, {{32625 * MB, 32625 * MB, 1}, {16312 * MB, 16312 * MB, 0}}, 2, 2048 * MB, UINT64_MAX, 1, 0, NULL, "imported in 4 parts", 4, 0},
    {"Intel UHD, 16 GB", 0, {{8000 * MB, 7600 * MB, 1}}, 1, GIB4 - 65536, UINT64_MAX, 1, 0, NULL, "imported in 2 parts", 2, 0},
    {"Intel UHD, 8 GB", 0, {{4000 * MB, 3600 * MB, 1}}, 1, GIB4 - 65536, UINT64_MAX, 1, 0, NULL, "partial mirror", 0, 1},
    {"a dedicated card, 8 GB", 1, {{8192 * MB, 7400 * MB, 1}, {16000 * MB, 16000 * MB, 0}}, 2, 4094 * MB, UINT64_MAX, 1, 0, NULL, "partial mirror", 2, 0},
    {"a dedicated card, 8 GB, imports off", 1, {{8192 * MB, 7400 * MB, 1}, {16000 * MB, 16000 * MB, 0}}, 2, 4094 * MB, UINT64_MAX, 1, 0, "1", "partial mirror", 0, 1},
    {"Steam Deck", 0, {{8192 * MB, 8192 * MB, 1}, {4096 * MB, 4096 * MB, 0}}, 2, GIB4 - 4, UINT64_MAX, 1, 0, "1", "partial mirror", 0, 1},
    // a kernel that cannot tell the written pages: no mirror and no shadow can be kept up to date but by copying all of it
    {"RADV on an APU, Linux 6.1", 0, {{8192 * MB, 8192 * MB, 1}, {4096 * MB, 4096 * MB, 0}}, 2, GIB4 - 4, UINT64_MAX, 1, 1, NULL, "imported in 2 parts", 2, 0},
    {"RADV on an APU of 12 GB, Linux 6.1", 0, {{3467 * MB, 3467 * MB, 1}, {1733 * MB, 1733 * MB, 0}}, 2, GIB4 - 4, UINT64_MAX, 1, 1, NULL, "imported in 2 parts", 2, 0},
    {"a dedicated card, Linux 5.15", 1, {{8192 * MB, 7400 * MB, 1}, {8000 * MB, 8000 * MB, 0}}, 2, GIB4 - 4, UINT64_MAX, 1, 1, NULL, "imported in 2 parts", 2, 0},
    {"lavapipe, Linux 6.6", 0, {{31725 * MB, 31725 * MB, 1}}, 1, 2048 * MB, GIB4 - 1, 1, 1, NULL, "imported in 3 parts", 3, 0},
    // a driver that refuses a buffer over 4 GiB, where imports are off: neither a mirror nor shadow storage can be made
    {"lavapipe, Linux 6.7", 0, {{31725 * MB, 31725 * MB, 1}}, 1, 2048 * MB, GIB4 - 1, 1, 0, "1", "imported in 3 parts", 3, 0},
    {"no sparse buffers, no import", 0, {{5380 * MB, 5380 * MB, 1}, {2690 * MB, 2690 * MB, 0}}, 2, 2048 * MB, UINT64_MAX, 0, 0, NULL, "imported in 3 parts", 3, 0},
};
enum { NWAYS = sizeof ways / sizeof *ways };
static void way(int k) {
    const Card *c = &ways[k];
#ifndef _WIN32
    // Without TOTK_SHADOW Linux keeps a mirror fed with the pages written. The cards of Windows' drivers import here too.
    static Card w;
    w = *c;
    if (!w.shadow && !w.old_kernel) w.shadow = "0";
    c = &w;
#endif
    start(c);
    uint64_t gen = vk_mem_gen();
    exercise();
    const PoolRec *r = record_of(&big_pool);
    int parts = r->nx ? (int)r->nx : r->mem ? 1 : 0;
    fprintf(stderr, "%s: %d parts, staged %d, partial %d, shadow storage of the large pool asked for %d times\n", c->name, parts, r->staged, r->partial, large_host);
    CHECK(parts == c->import && (r->staged == ST_ON) == c->staged && !r->smap);
    CHECK(!n_import_failures);
    if (!said(c->wants)) { fprintf(stderr, "%s\nthe log does not say: %s\n", all_log, c->wants); exit(1); }
    char way_line[64];
    snprintf(way_line, sizeof way_line, "mem: the pool of %.0f MiB", BIG / 1048576.0);
    if (!said(way_line)) { fprintf(stderr, "%s\nno line says which way the large pool goes\n", all_log); exit(1); }
    CHECK(said("largest buffer"));
    // Where every pool is imported, nothing of the mirrors' bookkeeping runs: descriptors are not looked up again at
    // every submission because a mirror might have changed.
    if (!c->discrete && c->import && !large_host && strcmp(c->shadow ? c->shadow : "0", "1")) {
        CHECK(!vk_mirror_on);
        (void)gen;
        uint64_t g = vk_mem_gen();
        submit(steps_read);
        CHECK(vk_mem_gen() == g);
    }
    for (uint64_t f = 1; f <= 1200; f++) vk_mem_census(f);
    CHECK(notices == (c->old_kernel ? 1 : 0));   // the player is told once that a newer kernel is faster
}

// ---- a batch of binds the driver refuses (A-149)
static const Card deck = {"Steam Deck", 0, {{8192 * MB, 8192 * MB, 1}, {4096 * MB, 4096 * MB, 0}}, 2, GIB4 - 4, UINT64_MAX, 1, 0, "1", "", 0, 1};
static void steps_two(void) { gpu_reads(big + 0x10040, 40 * 65536, "forty pages"); gpu_reads(big + BIG - 70000, 70000, "the end"); }
// A shader that may store anywhere in three pages stores 16 bytes: the write-back takes all three into guest memory.
static uint64_t declared_at;
static void steps_declared(void) {
    VkMemSpan sp = span(declared_at, 3 * 65536);
    CHECK(sp.buffer);
    vk_mem_gpu_wrote(&sp, 3 * 65536);
    sp.pool = NULL;                            // the range is noted, what is stored is less
    gpu_writes_to(sp, declared_at, 16, 0x5b);
}
static void binds(const char *kind) {
    static Card c;
    c = deck;
    if (!strcmp(kind, "declared-import")) c.discrete = 1, c.shadow = "0", c.largest = 4094 * MB, c.heap[1].size = c.heap[1].budget = 16000 * MB;
    start(&c);
    fill_all();
    const PoolRec *r = record_of(&big_pool);
    if (!strcmp(kind, "once")) bind_fails = 1;
    if (!strcmp(kind, "pieces")) bind_most = 7;
    if (!strcmp(kind, "lost")) bind_lost = 1;
    declared_at = r->import_lo + 5 * 65536;
    int declared = !strncmp(kind, "declared", 8);
    if (declared || !strcmp(kind, "page")) bind_not = 6 * 65536, bind_not_for = 12;   // alone too, for a moment
    if (!strcmp(kind, "never")) bind_not = 6 * 65536;
    static uint8_t before[3 * 65536];
    memcpy(before, (const void *)(uintptr_t)declared_at, sizeof before);
    submit(declared ? steps_declared : steps_two);
    vk_sync_finish();
    CHECK(!wrong && !left_out && said("they go in pieces"));
    if (!declared) return;
    memset(before, 0x5b, 16);
    CHECK(r->partial && !memcmp(before, (const void *)(uintptr_t)declared_at, sizeof before));   // the CPU's bytes there stay
}
// A page unbound and bound again before the batch is sent, whose bind is refused at first: the driver still has the old
// memory there, so it must not be freed before.
static void steps_rebind(void) {
    PoolRec *r = (PoolRec *)(uintptr_t)record_of(&big_pool);
    uint64_t p = (big + 0x10040 - r->import_lo) / 65536;
    r->pg[p].last = msub - 1, sub_fence[(msub - 1) & 255] = 0;
    page_unbind(r, p);
    bind_not = p * 65536, bind_not_for = 5;
    gpu_reads(big + 0x10040, 100, "the page bound again");
}
static void rebind(void) {
    start(&deck);
    fill_all();
    submit(steps_two);
    submit(steps_rebind);
    for (int i = 0; i < 4; i++) submit(steps_two), vk_sync_finish();
    CHECK(!wrong && !left_out);
}

// ---- a page of a staged mirror there is no memory for
static uint64_t from_page;
static int page_count;
static void read_pages(void) { gpu_reads(big + 0x3000 + from_page * 65536, (uint64_t)page_count * 65536 - 1, "the pages"); }
static void steps_pages(void) { command(read_pages); }
static void read_shader(void) { gpu_reads((uint64_t)(uintptr_t)shader_pool.mem + 7 * MB, 9000, "the shader pool"); }
static void steps_shader(void) { command(read_shader); }
static void pages(const char *kind) {
    static Card c;
    c = deck;
    c.discrete = !strcmp(kind, "whole");       // a whole mirror beside it (Linux with a dedicated card)
    start(&c);
    fill_all();
    const PoolRec *r = record_of(&big_pool);
    if (c.discrete) { submit(steps_shader); CHECK(record_of(&shader_pool)->mstate == MS_ON && !record_of(&shader_pool)->partial && n_whole == 1); }
    page_limit = 40, from_page = 0, page_count = 30;
    submit(steps_pages);
    if (!strcmp(kind, "evict")) vk_sync_finish();   // else that submission may still be on its way
    if (!strcmp(kind, "flight")) gpu_held = 1, held_until = plat_now_ns() + 30000000, submit(steps_pages);
    if (c.discrete) page_limit = 0;            // no page more, and what is there does not help: only the whole mirror goes
    if (!strcmp(kind, "none")) refuse_pages = 1;
    from_page = c.discrete ? 0 : 100, page_count = 30 + 5 * c.discrete;
    int before = commands;
    whole_helps = c.discrete;
    submit(steps_pages);
    vk_sync_finish();
    CHECK(!wrong);
    if (!strcmp(kind, "none")) {               // nothing helps: shadow storage as before, and where there is none the import
        CHECK(large_host && r->staged == ST_NONE && r->nx && left_out == 1 && commands == before + 2);
        return;
    }
    if (large_host || r->staged != ST_ON) { fprintf(stderr, "%s\none refused page gave the pool shadow storage for good\n", all_log); exit(1); }
    if (c.discrete) CHECK(gave_back == 1 && commands == before + 2 && left_out == 1 && record_of(&shader_pool)->partial);
    else CHECK(!left_out && commands == before + 1 && pages_live > 30);   // of the pages nothing uses only as many as it takes
}

// ---- a whole staged mirror given back by a thread that holds the upload lock while a submission is on its way
static volatile int32_t helped;
static void watchdog(void *arg) {
    (void)arg;
    for (int i = 0; i < 100 && !helped; i++) plat_sleep_ms(50);
    if (helped) return;
    fprintf(stderr, "%s\nthe upload waits for the completion thread, which waits for the upload's lock\n", all_log);
    fflush(stderr);
    _Exit(3);
}
static void hang(int on_their_way) {
    static Card c;
    c = deck, c.discrete = 1;
    start(&c);
    fill_all();
    submit(steps_shader);
    vk_sync_finish();
    CHECK(record_of(&shader_pool)->mstate == MS_ON && n_whole == 1);
    // Several, which end one after the other: the thread that publishes the first must not wait for the lock.
    gpu_held = 1, held_until = UINT64_MAX, step_ms = 30;
    for (int i = 0; i < on_their_way; i++) submit(steps_shader);
    CHECK(plat_thread_new(watchdog, NULL, "watchdog"));
    vk_upload_begin();
    VkBuffer b;
    VmaAllocation a;
    // The first try is refused, and once the whole mirror is gone there is memory: here when it has none any more.
    refuse_host = whole_helps = 1;
    CHECK(vk_staging(1000, &b, &a));
    vk_upload_end();
    helped = 1;
    CHECK(record_of(&shader_pool)->partial && !wrong);
}

// ---- memory that waits for a submission to end: the replay of the next one, refused some, waits for it and asks again
static void steps_large_write(void) { gpu_writes((uint64_t)(uintptr_t)shader_pool.mem, 50 * MB, 0x5a); }
static int gone_soon(VmaAllocation a) {        // the completion thread collects a moment after a value is done
    for (int i = 0; i < 2000 && ((Mem *)(void *)a)->live; i++) plat_sleep_ms(5);
    return !((Mem *)(void *)a)->live;
}
static void retired(void) {
    start(&deck);
    fill_all();
    submit(steps_shader);
    vk_sync_finish();
    VmaAllocationCreateInfo ai = {.flags = VMA_ALLOCATION_CREATE_MAPPED_BIT};
    gpu_held = 1, held_until = UINT64_MAX;     // all of it is retired while its submission is on its way
    submit(steps_shader);
    for (int i = 0; i <= 20; i++) {            // what a texture leaves behind, the large one last
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = i < 20 ? MB : 80 * MB};
        VkBuffer b;
        VmaAllocation a;
        CHECK(vmaCreateBuffer(ctx.vma, &bi, &ai, &b, &a, NULL) == VK_SUCCESS);
        vk_defer_buffer(b, a);
    }
    whole_helps = refuse_host = 1;             // there is memory once the large one is gone
    held_until = plat_now_ns() + 30000000;
    submit(steps_large_write);
    vk_sync_finish();
    CHECK(guest_is((uint64_t)(uintptr_t)shader_pool.mem, 50 * MB, 0x5a));
    // Nothing stays behind for good because the upload lock was taken when its submission ended, with no work after it.
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = MB};
    VkBuffer b;
    VmaAllocation a;
    CHECK(vmaCreateBuffer(ctx.vma, &bi, &ai, &b, &a, NULL) == VK_SUCCESS);
    // The GPU ends it when the lock is taken, not after so many milliseconds: a slow PC retired the buffer after its
    // submission had ended and been collected (CI, 2026-12-24), which is the case below.
    gpu_held = 1, held_until = UINT64_MAX;
    submit(steps_shader);
    vk_defer_buffer(b, a);
    vk_upload_begin();
    gpu_run();
    vk_sync_fence_wait(vk_sync_issued(), UINT64_MAX);
    plat_sleep_ms(20);
    CHECK(((Mem *)(void *)a)->live);
    vk_upload_end();
    CHECK(gone_soon(a));
    // What is retired when nothing is on its way any more goes with the end of the next submission.
    CHECK(vmaCreateBuffer(ctx.vma, &bi, &ai, &b, &a, NULL) == VK_SUCCESS);
    vk_sync_finish();
    vk_defer_buffer(b, a);
    submit(steps_shader);
    vk_sync_fence_wait(vk_sync_issued(), UINT64_MAX);
    CHECK(gone_soon(a));
}

// ---- random work against a model of what each byte must be in the GPU's order (the audit's second reviewer wrote it)
// Copies, shader writes and reads of three pools, often at the same place, splits, the CPU's writes in between; `mode`: 1 a
// command is refused memory of its own, 2 pages are refused, 4 bind batches are, 8 the GPU lags behind.
#define AREA (2 * MB)
static uint32_t rnd_state;
static uint32_t rnd(uint32_t n) { rnd_state = rnd_state * 1664525u + 1013904223u; return (uint32_t)(((uint64_t)(rnd_state >> 4) * n) >> 28); }
static uint8_t *model[3];
static uint64_t area[3];
static const char *const pool_name[3] = {"the small pool", "the large pool", "the shader pool"};
static struct { int kind, pool, refuse, done; uint64_t off, n; uint8_t v; } todo;
static int rnd_mode, dropped;                  // commands that never found a buffer
static void any_range(int *pool, uint64_t *off, uint64_t *n) {
    *pool = (int)rnd(3), *n = 4 + 4 * rnd(rnd(4) ? 64 : 30000);
    *off = 4 * rnd((uint32_t)((AREA - *n) / 4));
    if (rnd(2)) *off %= 65536;                 // often the same place
}
static void todo_run(void) {
    uint64_t a = area[todo.pool] + todo.off;
    if (todo.refuse) todo.refuse = 0, vk_mem_refused(VK_ERROR_OUT_OF_DEVICE_MEMORY);
    if (vk_exec_leave_out()) return;
    VkMemSpan sp;
    CHECK(vk_mem_resolve(a, 1, &sp));
    if (todo.kind == 0) VK_MEM_PICK(sp, todo.n);
    else VK_MEM_USE(sp, todo.n);
    if (!sp.buffer || vk_exec_leave_out()) return;
    todo.done = 1;
    if (todo.kind == 2) {
        Do d = {.what = DO_READ, .from = (Buf *)(void *)sp.buffer, .src = sp.offset, .n = todo.n, .want = malloc((size_t)todo.n), .name = pool_name[todo.pool]};
        memcpy(d.want, model[todo.pool] + todo.off, (size_t)todo.n);
        put(rec, d);
    } else gpu_writes_to(sp, a, todo.n, todo.v), memset(model[todo.pool] + todo.off, todo.v, (size_t)todo.n);
}
static void steps_random(void) {
    for (int i = 1 + (int)rnd(14); i > 0; i--) {
        if (!rnd(7)) { split(); continue; }
        any_range(&todo.pool, &todo.off, &todo.n);
        todo.v = (uint8_t)(1 + rnd(250)), todo.kind = (int)rnd(4) > 1 ? 2 : (int)rnd(2);
        todo.refuse = (rnd_mode & 1) && !rnd(12), todo.done = 0;
        if ((rnd_mode & 2) && !rnd(10)) page_limit = rnd(2) ? UINT64_MAX : (uint64_t)pages_live + rnd(3);
        if ((rnd_mode & 4) && !rnd(20)) bind_fails = (int)rnd(3), bind_most = rnd(2) ? 1 << 30 : 1 + (int)rnd(4);
        command(todo_run);
        dropped += !todo.done;
    }
}
static void random_work(int k, uint32_t seed, int mode) {
    static Card w;
    w = ways[k];
#ifndef _WIN32
    if (!w.shadow && !w.old_kernel) w.shadow = "0";
#endif
    start(&w);
    rnd_mode = mode, rnd_state = seed * 7919 + 13;
    area[0] = (uint64_t)(uintptr_t)small_pool.mem, area[1] = big, area[2] = (uint64_t)(uintptr_t)shader_pool.mem;
    for (int p = 0; p < 3; p++) CHECK((model[p] = calloc(1, AREA)));
    for (int s = 0; s < 150 && !wrong; s++) {   // long enough for a mirror to rest and come back
        if (!rnd(3)) {                         // the CPU writes where the GPU has nothing on its way
            vk_sync_finish();
            for (int i = 0; i < 4; i++) {
                int p;
                uint64_t off, n;
                any_range(&p, &off, &n);
                uint8_t v = (uint8_t)(1 + rnd(250));
                cpu_writes(area[p] + off, n, v), memset(model[p] + off, v, (size_t)n);
            }
        }
        if ((mode & 8) && !rnd(3)) gpu_held = 1, held_until = plat_now_ns() + 1000000ull * rnd(6);
        submit(steps_random);
        if (rnd(5) && s != 149) continue;
        vk_sync_finish();
        for (int p = 0; p < 3; p++)
            if (memcmp(model[p], (const void *)(uintptr_t)area[p], AREA)) fprintf(stderr, "%s: the CPU reads other bytes after submission %d\n", pool_name[p], s), wrong++;
    }
    printf("commands dropped: %d\n", dropped);
    if (wrong) { fprintf(stderr, "card %d, seed %u, mode %d\n", k, seed, mode); exit(1); }
}

// ---- shadow storage made in the middle of a submission, after a plain split (A-159 a)
static uint64_t wrote_at;
static void slow(void *arg) { (void)arg, plat_sleep_ms(200); }
static void steps_settle(void) {
    vk_completion_add(rec_fence, slow, NULL);  // the GPU is done with this submission long before that is reported
    gpu_writes(wrote_at, 5000, 0x5d);          // the part goes to the queue, its write-back is recorded at the end
    split();
    shadow_late((PoolRec *)(uintptr_t)record_of(&shader_pool), "a test");
    CHECK(record_of(&shader_pool)->smap);
    cpu_writes(wrote_at + 6000, 10, 0x31);     // the CPU writes beside it, in the same page
    gpu_reads((uint64_t)(uintptr_t)shader_pool.mem + 9 * MB, 100, "elsewhere");
}
static void steps_after(void) { gpu_reads_value(wrote_at, 5000, 0x5d, "what the GPU wrote before the shadow was made"); }
static void settle(void) {
    start(&deck);
    fill_all();
    wrote_at = (uint64_t)(uintptr_t)shader_pool.mem + 7 * MB + 40;
    submit(steps_shader);
    vk_sync_finish();
    CHECK(record_of(&shader_pool)->staged == ST_ON);
    submit(steps_settle);
    cpu_writes(wrote_at + 6000, 10, 0x32);
    submit(steps_after);
    vk_sync_finish();
    CHECK(!wrong && !left_out && guest_is(wrote_at, 5000, 0x5d) && guest_is(wrote_at + 6000, 10, 0x32));
}

// ---- a copy into an imported pool, then its first use as a buffer, in one part of a submission
static const Card nvidia = {"a dedicated card", 1, {{8192 * MB, 7400 * MB, 1}, {16000 * MB, 16000 * MB, 0}}, 2, 4094 * MB, UINT64_MAX, 1, 0, "0", "", 2, 0};
static void steps_copy_then_use(void) {
    uint64_t a = (uint64_t)(uintptr_t)shader_pool.mem + 7 * MB;
    VkMemSpan sp;
    CHECK(vk_mem_resolve(a, 1, &sp));
    VK_MEM_PICK(sp, 5000);
    gpu_writes_to(sp, a, 5000, 0x5e);
    gpu_reads_value(a, 5000, 0x5e, "what a copy wrote right before");
}
static void copy_first(void) {
    start(&nvidia);
    fill_all();
    submit(steps_copy_then_use);
    submit(steps_copy_then_use);               // and the pool gets its mirror all the same
    vk_sync_finish();
    CHECK(!wrong && !left_out && record_of(&shader_pool)->mstate == MS_ON);
    CHECK(guest_is((uint64_t)(uintptr_t)shader_pool.mem + 7 * MB, 5000, 0x5e));
}

// ---- transient memory refused while a prologue is recorded: no word about the command that follows
static void steps_prologue(void) { command(read_shader); }
static void mark(void) {
    static Card c;
    c = deck, c.discrete = 1;
    start(&c);
    fill_all();
    submit(steps_prologue);
    vk_sync_finish();
    CHECK(n_whole == 1);
    CHECK(!vk_mem_refused_here());
    refuse_host = 1;
    CHECK(!stage_make(STAGE_UP, STAGE_CHUNK));   // stage_ready goes on without it
    CHECK(vk_mem_back_wanted());                 // the whole mirror goes all the same
    CHECK(!vk_mem_refused_here());               // but no command runs twice for it
}

// ---- small things
static void small_things(void) {
    set("TOTK_IMPORT_REFUSE_MB", "big");       // no number: nothing is refused
    refuse_imports = 0;
    start(&nvidia);
    CHECK(record_of(&big_pool)->nx == 2 && record_of(&small_pool)->mem);
    CHECK(said("TOTK_IMPORT_REFUSE_MB"));
}
static void failed_shadow(void) {              // no import and no shadow: nothing has shadow storage, nobody keeps books for it
    set("TOTK_MEMORY", "import");
    refuse_imports = 1;
    refuse_host = 1;
    start(&nvidia);
    CHECK(!record_of(&small_pool)->buf && !record_of(&big_pool)->buf && n_import_failures == 3);
    CHECK(!shadow_any);
}

#endif

#ifdef REAL_GPU
// <device> <large pool's memory: pieces|whole> <what the log must say of the large pool> [KEY=VALUE ...]
int main(int argc, char **argv) {
    CHECK(argc >= 2);
    int n = device_make(atoi(argv[1]));
    if (argc < 4) return printf("%d %s\n", n, ctx.props.deviceName), 0;
    for (int i = 4; i < argc; i++) {
        char *eq = strchr(argv[i], '=');
        CHECK(eq);
        *eq = 0, set(argv[i], eq + 1);
    }
    space_make(1);
    pools_make(!strcmp(argv[2], "whole"));
    exercise();
    fputs(all_log, stdout);
    CHECK(said(argv[3]) && !n_import_failures && !invalid);
    uint64_t page;
    printf("passed on %s: %d parts, staged %d, partial %d, %s\n", ctx.props.deviceName, (int)record_of(&big_pool)->nx, record_of(&big_pool)->staged,
           record_of(&big_pool)->partial, mem_written_peek(base, PAGE, &page, 1) == UINT64_MAX ? "no write watch" : "write watch");
    fflush(stdout);
    _Exit(0);
}
#else
int main(int argc, char **argv) {
    CHECK(argc >= 2);
    const char *what = argv[1], *arg = argc > 2 ? argv[2] : "";
    if (!strcmp(what, "count")) return printf("%d\n", NWAYS), 0;
    if (!strcmp(what, "way")) { int k = atoi(arg); CHECK(k >= 0 && k < NWAYS); way(k); }
    else if (!strcmp(what, "binds")) binds(arg);
    else if (!strcmp(what, "rebind")) rebind();
    else if (!strcmp(what, "pages")) pages(arg);
    else if (!strcmp(what, "hang")) hang(atoi(arg));
    else if (!strcmp(what, "retired")) retired();
    else if (!strcmp(what, "random")) { CHECK(argc > 4); random_work(atoi(arg), (uint32_t)atoi(argv[3]), atoi(argv[4])); }
    else if (!strcmp(what, "settle")) settle();
    else if (!strcmp(what, "copy-first")) copy_first();
    else if (!strcmp(what, "mark")) mark();
    else if (!strcmp(what, "small-things")) small_things();
    else if (!strcmp(what, "failed-shadow")) failed_shadow();
    else return fprintf(stderr, "no case %s\n", what), 2;
    if (getenv("POOL_MEMORY_LOG")) fputs(all_log, stdout);
    puts("passed");
    fflush(stdout);
    _Exit(0);                                  // the completion thread sleeps on
}
#endif
