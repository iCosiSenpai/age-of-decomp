/* vk_texture.c itself on a made-up device: which picture does a descriptor slot show? A fake image remembers its size and the
 * first bytes of the storage it was last uploaded from. Made-up textures only, no GPU (test_slot_follow.py). */
#include "vk_texture.c"
#include "nvn_obj.h"
static VkCtx C;
VkCtx *vk_ctx(void) { return &C; }
unsigned rt_trace;
static char last[512];
static int logs;
void rt_log(const char *f, ...) { va_list a; va_start(a, f); vsnprintf(last, sizeof last, f, a); logs++; va_end(a); }
void rt_fatal(const char *f, ...) { va_list a; va_start(a, f); vprintf(f, a); puts(" FATAL"); va_end(a); exit(3); }
const char *cfg_get(const char *n) { (void)n; return NULL; }
int cfg_bool(const char *n) { (void)n; return 1; } int cfg_int(const char *n) { (void)n; return 65536; }
int rt_knob(const char *n, const char *d) { (void)n; return atoi(d); }
uint64_t kern_now_ns(void) { return 1; } uint64_t perf_begin(void) { return 1; }
void perf_end(int k, uint64_t t) { (void)k; (void)t; } void perf_count(int k) { (void)k; }
uint32_t hud_prompts_gen(void) { return 1; }
void plat_mutex_lock(PlatMutex *m) {} void plat_mutex_unlock(PlatMutex *m) {} void plat_mutex_lock_shared(PlatMutex *m) {} void plat_mutex_unlock_shared(PlatMutex *m) {}
void plat_rmutex_lock(PlatRMutex *m) {} void plat_rmutex_unlock(PlatRMutex *m) {} void plat_once(PlatOnce *o, void (*f)(void *), void *a) { f(a); }
int plat_mem_readable(uint64_t a, uint64_t n) { return 1; }
// images
typedef struct { uint32_t w, h; uint64_t first; } Fake;
VkResult vkCreateImage(VkDevice d, const VkImageCreateInfo *ci, const VkAllocationCallbacks *a, VkImage *i) { Fake *f = calloc(1, sizeof *f); f->w = ci->extent.width, f->h = ci->extent.height; *i = (VkImage)f; return 0; }
VkResult vmaCreateImage(VmaAllocator v, const VkImageCreateInfo *ci, const VmaAllocationCreateInfo *ai, VkImage *i, VmaAllocation *al, VmaAllocationInfo *in) { *al = (VmaAllocation)1; return vkCreateImage(0, ci, 0, i); }
void vkDestroyImage(VkDevice d, VkImage i, const VkAllocationCallbacks *a) {}
static uint8_t stage[16 << 20];
void *vk_staging(VkDeviceSize n, VkBuffer *b, VmaAllocation *a) { *b = (VkBuffer)1; return stage; } void *vk_staging_try(VkDeviceSize n, VkBuffer *b, VmaAllocation *a) { *b = (VkBuffer)1; return stage; }
VkCommandBuffer vk_upload_begin(void) { return 0; } void vk_upload_end(void) {} uint64_t vk_upload_flush(int w) { return 0; }
void rc_vkCmdCopyBufferToImage(VkCommandBuffer c, VkBuffer b, VkImage i, VkImageLayout l, uint32_t n, const VkBufferImageCopy *r) { memcpy(&((Fake *)i)->first, stage, 8); }
void rc_vkCmdPipelineBarrier2(VkCommandBuffer c, const VkDependencyInfo *d) {} void rc_vkCmdClearColorImage(VkCommandBuffer c, VkImage i, VkImageLayout l, const VkClearColorValue *v, uint32_t n, const VkImageSubresourceRange *r) {}
void rc_vkCmdClearDepthStencilImage(VkCommandBuffer c, VkImage i, VkImageLayout l, const VkClearDepthStencilValue *v, uint32_t n, const VkImageSubresourceRange *r) {}
void rc_vkCmdCopyImageToBuffer(VkCommandBuffer c, VkImage i, VkImageLayout l, VkBuffer b, uint32_t n, const VkBufferImageCopy *r) {}
void vkGetPhysicalDeviceFormatProperties(VkPhysicalDevice p, VkFormat f, VkFormatProperties *o) { memset(o, 0xff, sizeof *o); }
VkResult vkGetPhysicalDeviceImageFormatProperties2(VkPhysicalDevice p, const VkPhysicalDeviceImageFormatInfo2 *i, VkImageFormatProperties2 *o) { return VK_ERROR_FORMAT_NOT_SUPPORTED; }
void vkGetDeviceImageMemoryRequirements(VkDevice d, const VkDeviceImageMemoryRequirements *i, VkMemoryRequirements2 *o) { o->memoryRequirements.size = 1; }
void vkGetImageMemoryRequirements(VkDevice d, VkImage i, VkMemoryRequirements *o) { memset(o, 0, sizeof *o); } void vkGetPhysicalDeviceFeatures2(VkPhysicalDevice p, VkPhysicalDeviceFeatures2 *f) {}
VkResult vkCreateSampler(VkDevice d, const VkSamplerCreateInfo *i, const VkAllocationCallbacks *a, VkSampler *s) { *s = (VkSampler)1; return 0; } void vkDestroySampler(VkDevice d, VkSampler s, const VkAllocationCallbacks *a) {}
int vk_astc_gpu(void) { return 0; } int vk_astc_mode(void) { return 0; }
void vk_defer_image(VkImage i, VmaAllocation a) {} void vk_exec_frame_written(const tex_t *t) {} void vk_exec_image_gone(VkImage i) {}
VkCommandBuffer vk_exec_inline_begin(int *r) { return 0; } VkBuffer vk_exec_inline_buffer(VkDeviceSize n) { return 0; } void vk_exec_inline_end(int r) {}
uint64_t vk_exec_recording_fence(void) { return 1; } int vk_exec_runs_again(void) { return 0; } int vk_fix_zero(void) { return 0; } int vk_mem_back_wanted(void) { return 0; }
// written pages: a generation per page, stamped by touch()
static uint8_t *mem; static uint32_t pg[4096], gen;
static void touch(uint64_t a, uint64_t n) { gen++; for (uint64_t p = (a - (uintptr_t)mem) >> 12; p <= (a + n - 1 - (uintptr_t)mem) >> 12; p++) pg[p] = gen; }
int vk_mem_changed(uint64_t a, uint64_t n, uint32_t since, uint32_t *now) { int c = 0; for (uint64_t p = (a - (uintptr_t)mem) >> 12; p <= (a + n - 1 - (uintptr_t)mem) >> 12; p++) c |= pg[p] > since; *now = ++gen; return c; }
int vk_mem_changed_snap(uint64_t a, uint64_t n, uint32_t since, uint32_t ep, uint32_t *now) { return vk_mem_changed(a, n, since, now); }
int vk_mem_changed_spans(uint64_t a, uint64_t n, uint32_t s, TexSpan *o, int m) { return -1; }
void vk_guest_written(uint64_t a, uint64_t n) { touch(a, n); }
int vk_mem_descriptor_key(uint64_t a, uint64_t n, VkDescKey *k) { memset(k, 0, sizeof *k); k->offset = a; return 1; } uint64_t vk_mem_pool_gen(void) { return 1; }
VkResult vk_mem_refused(VkResult r) { return r; } int vk_mem_resolve(uint64_t a, uint64_t n, VkMemSpan *o) { return 0; } void vk_mem_snap_stats(uint64_t *a, uint64_t *b, uint64_t *c) {}
int vk_mem_vram(uint64_t *u, uint64_t *b, int *e) { return 0; }
VkResult vmaBindImageMemory2(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkImage i, const void *n) { return 1; } void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {} VkResult vmaFlushAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize s) { return 0; }
void vmaGetAllocationInfo(VmaAllocator v, VmaAllocation a, VmaAllocationInfo *i) { memset(i, 0, sizeof *i); } VkResult vmaInvalidateAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize s) { return 0; }

static tex_t at[4096]; static int n_at;
static pool_t P; static uint64_t serial; static const dpool_ref slots = {.addr = 0x10000, .count = 64};
static tex_t init(uint64_t off, int w, int h, int levels, int fmt) {   // nvnTextureInitialize
    tex_t t; memset(&t, 0, sizeof t);
    t.magic = NVN_TEX_MAGIC; t.d.width = w, t.d.height = h, t.d.depth = 1, t.d.levels = levels, t.d.format = fmt, t.d.target = NVN_TEXTURE_TARGET_2D;
    t.d.swizzle_r = NVN_TEXTURE_SWIZZLE_R, t.d.swizzle_g = NVN_TEXTURE_SWIZZLE_G, t.d.swizzle_b = NVN_TEXTURE_SWIZZLE_B, t.d.swizzle_a = NVN_TEXTURE_SWIZZLE_A;
    t.pool = &P; t.off = off; t.mem = P.mem + off; nvn_tex_layout(&t.d, &t.L); t.serial = ++serial;
    at[n_at++] = t;
    return t;
}
static void fill(const tex_t *t, uint64_t who) { for (uint64_t i = 0; i < t->L.size / 8; i++) ((uint64_t *)t->mem)[i] = who; touch((uintptr_t)t->mem, t->L.size); }   // the game loads a picture
/* What the game's live table (nvn_api_obj.c) says: the newest object at a storage that was not finalized. */
int nvn_tex_live_at(const void *m, tex_t *o) { for (int i = n_at; i--;) if (at[i].mem == m) { *o = at[i]; return 1; } return 0; }
static void done(const tex_t *t) { for (int i = 0; i < n_at; i++) if (at[i].serial == t->serial) { at[i] = at[--n_at]; break; } vk_texture_release(t); }   // nvnTextureFinalize
static int wrong;
static void show(const char *what, int id, const tex_t *t, uint64_t who) {
    view_t v = {.set_format = 1, .format = (uint16_t)t->d.format}; int hv;   // the game's views name their format
    vk_texture_new_submit();
    vk_texture_register(&slots, id, t, &v);
    const Fake *f = (const Fake *)vk_texture_by_id(&slots, id, &v, &hv)->image;
    int ok = f->w == (uint32_t)t->d.width && f->h == (uint32_t)t->d.height && f->first == who;
    if (!ok) printf("%s: texture %ux%u, picture %llu, shows an image of %ux%u with picture %llu\n", what, t->d.width, t->d.height, (unsigned long long)who, f->w, f->h, (unsigned long long)f->first), wrong++;
}
static VkTexCensus census(void) { VkTexCensus c; vk_texture_census(&c); return c; }
enum { BC7 = 0x4e };
int main(int argc, char **argv) {
    mem = (uint8_t *)malloc((16 << 20) + 65536); mem = (uint8_t *)(((uintptr_t)mem + 65535) & ~(uintptr_t)65535); memset(mem, 0, 16 << 20);
    P.magic = NVN_POOL_MAGIC, P.mem = (void *)mem, P.size = 16 << 20, P.flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED;
    const char *c = argc > 1 ? argv[1] : "";
    if (!strcmp(c, "again")) {          // every portrait has the same size: the same description at the same storage
        tex_t a = init(0, 256, 256, 1, BC7); fill(&a, 11); show("the first portrait", 1, &a, 11);
        done(&a); tex_t b = init(0, 256, 256, 1, BC7); fill(&b, 12); show("the second one", 2, &b, 12);
        if (census().released != 0 || census().live != 1) puts("a picture in use counts as finalized"), wrong++;
        tex_t d = init(0, 256, 256, 1, BC7); fill(&d, 13); show("the third, made before the second is finalized", 3, &d, 13);
        done(&b); show("... and after", 3, &d, 13);
        if (census().released != 0) puts("the older object's end took the newer one's picture"), wrong++;
        done(&d); if (census().released != 1) puts("a finalized picture counts as in use"), wrong++;
    } else if (!strcmp(c, "left")) {    // a texture the game did not finalize before its memory went to another one
        tex_t z = init(1 << 20, 128, 128, 1, BC7); fill(&z, 21); show("the old one", 3, &z, 21);
        tex_t p = init(1 << 20, 256, 256, 1, BC7); fill(&p, 22); show("the new one at its address", 4, &p, 22);
        done(&p); tex_t q = init(1 << 20, 256, 256, 1, BC7); fill(&q, 23); show("the next one there", 5, &q, 23);
        done(&q); show("a finalized one", 5, &q, 23);
    } else if (!strcmp(c, "gpu")) {     // the GPU wrote the picture once (a copy or a render), then the game loads another
        tex_t g = init(2 << 20, 256, 256, 1, NVN_FORMAT_RGBA8); fill(&g, 31); show("loaded", 5, &g, 31);
        vk_texture_gpu_written(&g); ((Fake *)vk_texture_get(&g)->image)->first = 32; show("rendered", 5, &g, 32);
        fill(&g, 33); show("the same texture keeps what the GPU wrote", 5, &g, 32);
        fill(&g, 32); vk_texture_gpu_written(&g); done(&g);
        tex_t n = init(2 << 20, 256, 256, 1, NVN_FORMAT_RGBA8); show("a new object, nothing loaded yet: the render", 6, &n, 32);
        fill(&n, 34); show("a picture loaded into it", 6, &n, 34); fill(&n, 35); show("... and the next", 6, &n, 35);
        vk_texture_gpu_written(&n); ((Fake *)vk_texture_get(&n)->image)->first = 36; fill(&n, 37); show("rendered again", 6, &n, 36);
    } else if (!strcmp(c, "swept")) {   // a mission's textures go at once, past the cap, and a draw still has an old handle bound
        static tex_t many[2100];
        tex_t old = init(4 << 20, 128, 128, 1, BC7); fill(&old, 41); show("a mission's texture", 7, &old, 41); done(&old);
        for (int i = 0; i < 2100; i++) {
            many[i] = init((uint64_t)((6 << 20) + i * 1024), 8, 8, 1, BC7);
            vk_texture_register(&slots, 8, &many[i], NULL), vk_texture_by_id(&slots, 8, NULL, NULL);
        }
        for (int i = 0; i < 2100; i++) done(&many[i]);
        unsigned long long live = census().live;
        vk_texture_by_id(&slots, 7, NULL, NULL);   // the next draw's shader has a slot nobody bound again since
        if (census().live != live) puts("a finalized texture is in use again after one look at its slot"), wrong++;
        tex_t av = init(4 << 20, 256, 256, 1, BC7); fill(&av, 42); show("hours later, a portrait at that address", 9, &av, 42);
        fill(&av, 43); show("... and its next picture", 9, &av, 43);
    } else if (!strcmp(c, "render")) {  // what following is for: a render target sampled through another description of its storage
        tex_t rt = init(10 << 20, 256, 256, 1, NVN_FORMAT_RGBA8); rt.d.flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE;
        tex_t as = init(10 << 20, 256, 256, 1, NVN_FORMAT_RGBA8); show("before the render", 10, &as, 0); done(&as);
        vk_texture_gpu_written(&rt); ((Fake *)vk_texture_get(&rt)->image)->first = 51;
        show("the render through the other description", 10, &as, 51);
        tex_t lv = init(10 << 20, 256, 256, 3, NVN_FORMAT_RGBA8); done(&lv); show("... and through one with more levels", 11, &lv, 51);
    } else return 2;
    return wrong ? 1 : puts("slot follow check passed"), wrong != 0;
}
/* never reached by these pictures */
GfxStats gfx_counters;
int hud_prompts_patch(uint8_t *blocks, size_t size, uint32_t w, uint32_t h, uint32_t *gen) { return 0; }
void astc_decode_ldr(const uint8_t *blocks, uint32_t width, uint32_t height, uint32_t bw, uint32_t bh, bool srgb, uint8_t *rgba_out) {  }
void astc_decode_ldr_mt(const uint8_t *blocks, uint32_t width, uint32_t height, uint32_t bw, uint32_t bh, bool srgb, uint8_t *rgba_out) {  }
int vk_astc_record(VkCommandBuffer cb, VkBuffer src, VkDeviceSize src_size, const VkAstcRegion *rg, int n, uint32_t bw, uint32_t bh, int srgb, int bc, VkImage img, VkImageAspectFlags aspect, VkBuffer readback) { return 0; }
int vk_astc_native(VkFormat astc_fmt) { return 0; }
int vk_astc_bc(void) { return 0; }
