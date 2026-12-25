// The present path's own code (runtime/gfx_present.c, linked as it is) against a fake device that keeps Vulkan's rules
// for what the present uses: binary semaphores, fences, command buffers, the swapchain's images and their acquires
// (tests/hwaoi/test_present_faults.py, round 4 of the 2026-12-03 audit). Any call of the device can be made to fail:
//   FAIL=<fn>:<n>[x<count>|+][:<code>][,...]   the n-th call of fn fails (count calls in a row, or every call from n
//                                         on) with code (VK_ERROR_OUT_OF_DEVICE_MEMORY when not given; -4 = lost:
//                                         every later call of the device answers VK_ERROR_DEVICE_LOST); up to 8 rules
//   MENU=1 (the menu overlay lays out and draws every frame; a frame it laid out and that is given up must be told to
//   it with menu_overlay_not_drawn)
//   FRAMES=<n> (60), IMAGES=<n> (3, the swapchain's images), RESIZE=<frame> (gfx_window_resize there),
//   TRACE=1 (each call that can fail: "CALL <fn> <n> <frame>")
//   SURFACE_LOST=<frame> (the window's surface is lost there: every use of it, or of a swapchain made for it, answers
//   VK_ERROR_SURFACE_LOST_KHR; one made later works), SURFACE_LOST=<frame>+ (those made later are lost too)
//   FULL_SCREEN_EXT=1 (the driver has VK_EXT_full_screen_exclusive; each swapchain prints what it says about it)
//   HDR_AT=<frame> (HDR is switched on in the system there: the display changed, and an HDR10 format is offered)
// A frame takes 16 ms of the clock, an acquire that times out its timeout.
// Then the game's presents: vk_present_image once a frame, and the window's release (gfx_window_release_vk) at the end.
// A broken rule prints "VIOLATION ..."; objects left at the end, "LEAK ..."; rt_fatal "FATAL ..." and exit 70. The last
// line: "frames F presented P last L swapchains S violations V leaks K kept N".
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "aod_dlss.h"
#include "cfg.h"
#include "flight.h"
#include "fs.h"
#include "gfx.h"
#include "gfx_wsys.h"
#include "nvn_api.h"
#include "platform/platform.h"
#include "ui/menu.h"
#include "vk.h"

// ---- what the fake device tracks
enum { K_FREE, K_FENCE, K_SEM, K_SC, K_VIEW, K_POOL, K_IMAGE, K_SURFACE, K_QUERY };
static const char *const KIND[] = {"?", "fence", "semaphore", "swapchain", "image view", "command pool", "image",
                                   "surface", "query pool"};
enum { MAX_OBJ = 8192, MAX_IMG = 16 };
typedef struct {
    int kind, alive;
    int signalled;     // fence or semaphore
    int pending;       // fence: a submission signals it and nobody waited for it since
    int acquired_by;   // semaphore: the swapchain object whose acquire signalled it (-1: a submission did)
    int epoch;         // semaphore: idle epoch of its signal; fence: of its submission
    int submitted;     // fence: a submission since the last reset
    int waiting, wait_fence, wait_quiet;   // semaphore: a queue batch waits it (wait_fence: its fence, 0 none)
    // swapchain
    int retired, n, img[MAX_IMG], held[MAX_IMG];
    uint64_t surface;   // the one it was made for
} Obj;
static Obj obj[MAX_OBJ];
static int n_obj = 1;   // handle 0 is VK_NULL_HANDLE
static int idle_epoch, lost, frame_no, kept, violations, presented, last_presented = -1, swapchains;
static int quiet_epoch;   // waits for the queue or the device that returned: every batch before them has run
// MENU=1: the menu overlay lays out every frame (menu_overlay_frame answers 1) and draws into the present's command
// buffer; a frame it laid out that is given up must be told to it (menu_overlay_not_drawn)
static int menu_mode, menu_laid, menu_draws, menu_undrawn, frame_laid, frame_undrawn, frame_submitted;
static int images = 3, win_w = 1280, win_h = 720;
static uint64_t clock_ns, last_surface, lost_surface;   // surfaces up to lost_surface are lost
static int hdr_offered;
static int surface_is_lost(uint64_t s) { return lost_surface && s <= lost_surface; }

static void violation(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("VIOLATION frame %d: ", frame_no);
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
    violations++;
}
static int make(int kind) {
    if (n_obj == MAX_OBJ) { printf("FATAL fixture: out of objects\n"); exit(2); }
    obj[n_obj] = (Obj){.kind = kind, .alive = 1, .acquired_by = -1};
    return n_obj++;
}
static Obj *get(uint64_t h, int kind, const char *what) {
    if (!h || h >= (uint64_t)n_obj || obj[h].kind != kind) {
        violation("%s: not a %s (%llu)", what, KIND[kind], (unsigned long long)h);
        return NULL;
    }
    if (!obj[h].alive) {
        violation("%s: a destroyed %s (%llu)", what, KIND[kind], (unsigned long long)h);
        return NULL;
    }
    return &obj[h];
}
#define H(x) ((uint64_t)(uintptr_t)(x))
#define AS(type, i) ((type)(uintptr_t)(i))

// ---- failures
// FAIL rules (several, separated by commas: each counts its own function's calls)
static struct { char fn[64]; int n, count, code; } rules[8];
static int n_rules, trace;
static struct { char fn[64]; int n; } calls[64];
static int n_calls;
// 0 to go on with the call, else the code it answers
static VkResult failing(const char *fn) {
    if (lost) return VK_ERROR_DEVICE_LOST;
    int i = 0;
    while (i < n_calls && strcmp(calls[i].fn, fn)) i++;
    if (i == n_calls) snprintf(calls[n_calls++].fn, sizeof calls[0].fn, "%s", fn);
    int n = ++calls[i].n;
    if (trace) printf("CALL %s %d %d\n", fn, n, frame_no);
    for (int r = 0; r < n_rules; r++)
        if (!strcmp(fn, rules[r].fn) && n >= rules[r].n && (rules[r].count < 0 || n < rules[r].n + rules[r].count)) {
            if (rules[r].code == VK_ERROR_DEVICE_LOST) lost = 1;
            printf("FAILS %s %d (%d)\n", fn, n, rules[r].code);
            return (VkResult)rules[r].code;
        }
    return VK_SUCCESS;
}

// ---- the context
static VkCtx ctx;
static char cb_mem[64];
static int cb_state[64];   // 0 initial, 1 recording, 2 executable
VkCtx *vk_ctx(void) { return ctx.device ? &ctx : NULL; }
int vk_init(void) {
    ctx.instance = AS(VkInstance, 0x10);
    ctx.phys = AS(VkPhysicalDevice, 0x20);
    ctx.device = AS(VkDevice, 0x30);
    ctx.gfx_queue = AS(VkQueue, 0x40);
    ctx.vma = AS(VmaAllocator, 0x50);
#ifdef FULL_SCREEN
    ctx.has_full_screen_exclusive = getenv("FULL_SCREEN_EXT") != NULL;
#endif
    return 1;
}
static int cb_index(VkCommandBuffer cb, const char *what) {
    long i = (char *)cb - cb_mem;
    if (i < 0 || i >= (long)sizeof cb_mem) { violation("%s: not a command buffer", what); return -1; }
    return (int)i;
}
VkResult vk_device_idle(VkDevice d) {
    (void)d;
    VkResult f = failing("vk_device_idle");
    if (f) return f;
    idle_epoch++, quiet_epoch++;
    for (int i = 1; i < n_obj; i++) if (obj[i].kind == K_FENCE) obj[i].pending = 0;
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkQueueWaitIdle(VkQueue q) {
    (void)q;
    VkResult f = failing("vkQueueWaitIdle");
    if (f) return f;
    quiet_epoch++;
    for (int i = 1; i < n_obj; i++) if (obj[i].kind == K_FENCE) obj[i].pending = 0;
    return VK_SUCCESS;
}
void vk_device_keep_objects(void) { kept = 1; printf("KEPT the device's objects\n"); }
void vk_device_fault_report(VkResult r) { if (r == VK_ERROR_DEVICE_LOST) printf("REPORT device lost\n"); }

// ---- Vulkan
VKAPI_ATTR VkResult VKAPI_CALL vkCreateFence(VkDevice d, const VkFenceCreateInfo *ci, const VkAllocationCallbacks *a,
                                             VkFence *out) {
    (void)d, (void)a;
    VkResult f = failing("vkCreateFence");
    if (f) return f;
    int i = make(K_FENCE);
    obj[i].signalled = !!(ci->flags & VK_FENCE_CREATE_SIGNALED_BIT);
    *out = AS(VkFence, i);
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyFence(VkDevice d, VkFence f, const VkAllocationCallbacks *a) {
    (void)d, (void)a;
    if (!f) return;
    Obj *o = get(H(f), K_FENCE, "vkDestroyFence");
    if (!o) return;
    // a lost device runs nothing any more: its objects may go (Vulkan's "Lost Device"; the runtime destroys them then)
    if (o->pending && o->epoch >= idle_epoch && !lost) violation("vkDestroyFence: a submission may still signal it");
    o->alive = 0;
}
VKAPI_ATTR VkResult VKAPI_CALL vkResetFences(VkDevice d, uint32_t n, const VkFence *fs) {
    (void)d;
    VkResult f = failing("vkResetFences");
    if (f) return f;
    for (uint32_t i = 0; i < n; i++) {
        Obj *o = get(H(fs[i]), K_FENCE, "vkResetFences");
        if (!o) continue;
        if (o->pending) violation("vkResetFences: a submission may still signal it");
        o->signalled = 0, o->submitted = 0;
    }
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkWaitForFences(VkDevice d, uint32_t n, const VkFence *fs, VkBool32 all, uint64_t timeout) {
    (void)d, (void)all, (void)timeout;
    VkResult f = failing("vkWaitForFences");
    if (f) return f;
    for (uint32_t i = 0; i < n; i++) {
        Obj *o = get(H(fs[i]), K_FENCE, "vkWaitForFences");
        if (!o) return VK_ERROR_UNKNOWN;
        if (!o->signalled) {
            violation("vkWaitForFences: no submission will signal this fence (it waits 5 s each time)");
            return VK_TIMEOUT;
        }
        o->pending = 0;
    }
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSemaphore(VkDevice d, const VkSemaphoreCreateInfo *ci,
                                                 const VkAllocationCallbacks *a, VkSemaphore *out) {
    (void)d, (void)ci, (void)a;
    VkResult f = failing("vkCreateSemaphore");
    if (f) return f;
    *out = AS(VkSemaphore, make(K_SEM));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroySemaphore(VkDevice d, VkSemaphore s, const VkAllocationCallbacks *a) {
    (void)d, (void)a;
    if (!s) return;
    Obj *o = get(H(s), K_SEM, "vkDestroySemaphore");
    if (!o) return;
    if (lost) {   // as for fences
    } else if (o->signalled && o->epoch >= idle_epoch)
        violation("vkDestroySemaphore: its signal (%s) may still be pending: no wait for the device since",
                  o->acquired_by >= 0 ? "an acquire" : "a submission");
    else if (o->signalled && o->acquired_by >= 0 && obj[o->acquired_by].alive)
        violation("vkDestroySemaphore: the acquire that signals it belongs to a swapchain still alive");
    else if (o->waiting && o->wait_quiet == quiet_epoch && (!o->wait_fence || obj[o->wait_fence].pending))
        violation("vkDestroySemaphore: a batch's wait on it may still be pending");
    o->alive = 0;
}
// a queue batch's wait on it may not have run: its batch had no fence, or its fence was not waited for, and no wait for
// the queue or the device returned since
static int wait_pending(const Obj *o) {
    return o->waiting && o->wait_quiet == quiet_epoch && (!o->wait_fence || obj[o->wait_fence].pending);
}
static void sem_signal(VkSemaphore s, int by_sc, const char *what) {
    Obj *o = get(H(s), K_SEM, what);
    if (!o) return;
    if (o->signalled) violation("%s: semaphore %llu signalled twice", what, (unsigned long long)H(s));
    else if (!lost && wait_pending(o))
        violation("%s: semaphore %llu signalled while a batch's wait on it may still be pending", what,
                  (unsigned long long)H(s));
    o->signalled = 1, o->acquired_by = by_sc, o->epoch = idle_epoch, o->waiting = 0;
}
static void wait_on(VkSemaphore s, const char *what, int queue_fence) {   // queue_fence: -1 a present's wait
    Obj *o = get(H(s), K_SEM, what);
    if (!o) return;
    if (!o->signalled) violation("%s: waits for semaphore %llu, which nothing signals (the queue would stop)", what,
                                 (unsigned long long)H(s));
    o->signalled = 0, o->acquired_by = -1;
    if (queue_fence >= 0) o->waiting = 1, o->wait_fence = queue_fence, o->wait_quiet = quiet_epoch;
}
VKAPI_ATTR VkResult VKAPI_CALL vkQueueSubmit2(VkQueue q, uint32_t n, const VkSubmitInfo2 *si, VkFence fence) {
    (void)q;
    VkResult f = failing("vkQueueSubmit2");
    if (f) return f;
    if (fence) {
        Obj *o = get(H(fence), K_FENCE, "vkQueueSubmit2 fence");
        if (o && (o->signalled || o->submitted)) violation("vkQueueSubmit2: its fence is signalled or in use (not reset)");
    }
    for (uint32_t i = 0; i < n; i++) {
        for (uint32_t k = 0; k < si[i].waitSemaphoreInfoCount; k++) wait_on(si[i].pWaitSemaphoreInfos[k].semaphore, "vkQueueSubmit2 wait", (int)H(fence));
        for (uint32_t k = 0; k < si[i].commandBufferInfoCount; k++) {
            int c = cb_index(si[i].pCommandBufferInfos[k].commandBuffer, "vkQueueSubmit2");
            if (c >= 0 && cb_state[c] != 2) violation("vkQueueSubmit2: a command buffer that did not end (state %d)", cb_state[c]);
            if (c >= 0) cb_state[c] = 0;
            frame_submitted = 1;
        }
        for (uint32_t k = 0; k < si[i].signalSemaphoreInfoCount; k++) sem_signal(si[i].pSignalSemaphoreInfos[k].semaphore, -1, "vkQueueSubmit2 signal");
    }
    if (fence) {
        Obj *o = &obj[H(fence)];
        o->signalled = 1, o->pending = 1, o->submitted = 1, o->epoch = idle_epoch;
    }
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateCommandPool(VkDevice d, const VkCommandPoolCreateInfo *ci,
                                                   const VkAllocationCallbacks *a, VkCommandPool *out) {
    (void)d, (void)ci, (void)a;
    VkResult f = failing("vkCreateCommandPool");
    if (f) return f;
    *out = AS(VkCommandPool, make(K_POOL));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyCommandPool(VkDevice d, VkCommandPool p, const VkAllocationCallbacks *a) {
    (void)d, (void)a;
    Obj *o = p ? get(H(p), K_POOL, "vkDestroyCommandPool") : NULL;
    if (o) o->alive = 0;
}
VKAPI_ATTR VkResult VKAPI_CALL vkAllocateCommandBuffers(VkDevice d, const VkCommandBufferAllocateInfo *ai,
                                                        VkCommandBuffer *out) {
    (void)d;
    VkResult f = failing("vkAllocateCommandBuffers");
    if (f) return f;
    static int next;
    for (uint32_t i = 0; i < ai->commandBufferCount; i++) out[i] = (VkCommandBuffer)(void *)(cb_mem + next++);
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkResetCommandBuffer(VkCommandBuffer cb, VkCommandBufferResetFlags fl) {
    (void)fl;
    VkResult f = failing("vkResetCommandBuffer");
    if (f) return f;
    int c = cb_index(cb, "vkResetCommandBuffer");
    if (c >= 0) cb_state[c] = 0;
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkBeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *bi) {
    (void)bi;
    VkResult f = failing("vkBeginCommandBuffer");
    if (f) return f;
    int c = cb_index(cb, "vkBeginCommandBuffer");
    if (c >= 0) cb_state[c] = 1;
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkEndCommandBuffer(VkCommandBuffer cb) {
    VkResult f = failing("vkEndCommandBuffer");
    int c = cb_index(cb, "vkEndCommandBuffer");
    if (c >= 0 && cb_state[c] != 1) violation("vkEndCommandBuffer: a command buffer that did not begin");
    if (f) return f;
    if (c >= 0) cb_state[c] = 2;
    return VK_SUCCESS;
}
static void recording(VkCommandBuffer cb, const char *what) {
    int c = cb_index(cb, what);
    if (c >= 0 && cb_state[c] != 1) violation("%s: recorded into a command buffer that did not begin", what);
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateImageView(VkDevice d, const VkImageViewCreateInfo *ci,
                                                 const VkAllocationCallbacks *a, VkImageView *out) {
    (void)d, (void)a;
    VkResult f = failing("vkCreateImageView");
    if (f) return f;
    if (ci->image && !get(H(ci->image), K_IMAGE, "vkCreateImageView")) return VK_ERROR_UNKNOWN;
    *out = AS(VkImageView, make(K_VIEW));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyImageView(VkDevice d, VkImageView v, const VkAllocationCallbacks *a) {
    (void)d, (void)a;
    Obj *o = v ? get(H(v), K_VIEW, "vkDestroyImageView") : NULL;
    if (o) o->alive = 0;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyQueryPool(VkDevice d, VkQueryPool p, const VkAllocationCallbacks *a) {
    (void)d, (void)p, (void)a;
}
VKAPI_ATTR VkResult VKAPI_CALL vkGetQueryPoolResults(VkDevice d, VkQueryPool p, uint32_t f, uint32_t n, size_t sz,
                                                     void *data, VkDeviceSize stride, VkQueryResultFlags fl) {
    (void)d, (void)p, (void)f, (void)n, (void)sz, (void)data, (void)stride, (void)fl;
    return VK_NOT_READY;
}
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfaceCapabilitiesKHR(VkPhysicalDevice p, VkSurfaceKHR s,
                                                                         VkSurfaceCapabilitiesKHR *caps) {
    (void)p, (void)s;
    VkResult f = failing("vkGetPhysicalDeviceSurfaceCapabilitiesKHR");
    if (f) return f;
    if (surface_is_lost(H(s))) return VK_ERROR_SURFACE_LOST_KHR;
    *caps = (VkSurfaceCapabilitiesKHR){.minImageCount = 2, .maxImageCount = 8,
                                       .currentExtent = {(uint32_t)win_w, (uint32_t)win_h},
                                       .currentTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR};
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfaceFormatsKHR(VkPhysicalDevice p, VkSurfaceKHR s, uint32_t *n,
                                                                    VkSurfaceFormatKHR *f) {
    (void)p, (void)s;
    VkResult r = failing("vkGetPhysicalDeviceSurfaceFormatsKHR");
    if (r) return r;
    if (!f) { *n = 1; return VK_SUCCESS; }
    if (*n < 1) return VK_INCOMPLETE;
    f[0] = (VkSurfaceFormatKHR){VK_FORMAT_B8G8R8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR};
    *n = 1;
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfacePresentModesKHR(VkPhysicalDevice p, VkSurfaceKHR s, uint32_t *n,
                                                                         VkPresentModeKHR *m) {
    (void)p, (void)s;
    if (!m) { *n = 1; return VK_SUCCESS; }
    m[0] = VK_PRESENT_MODE_FIFO_KHR;
    *n = 1;
    return VK_SUCCESS;
}
// The recorder's commands (vk_rec.h routes vkCmd* here): only that the command buffer is recording
void rc_vkCmdBeginRendering(VkCommandBuffer cb, const VkRenderingInfo *ri) {
    recording(cb, "vkCmdBeginRendering");
    for (uint32_t i = 0; i < ri->colorAttachmentCount; i++)
        get(H(ri->pColorAttachments[i].imageView), K_VIEW, "vkCmdBeginRendering colour attachment");
}
void rc_vkCmdEndRendering(VkCommandBuffer cb) { recording(cb, "vkCmdEndRendering"); }
void rc_vkCmdBlitImage(VkCommandBuffer cb, VkImage s, VkImageLayout sl, VkImage d, VkImageLayout dl, uint32_t n,
                       const VkImageBlit *r, VkFilter f) {
    (void)s, (void)sl, (void)dl, (void)n, (void)r, (void)f;
    recording(cb, "vkCmdBlitImage");
    get(H(d), K_IMAGE, "vkCmdBlitImage destination");
}
void rc_vkCmdClearColorImage(VkCommandBuffer cb, VkImage i, VkImageLayout l, const VkClearColorValue *c, uint32_t n,
                             const VkImageSubresourceRange *r) {
    (void)i, (void)l, (void)c, (void)n, (void)r;
    recording(cb, "vkCmdClearColorImage");
}
static char copies[4096];   // SRGB=1: per frame, 'C' when the sRGB source was copied for the present, '.' when not
void rc_vkCmdCopyImage(VkCommandBuffer cb, VkImage s, VkImageLayout sl, VkImage d, VkImageLayout dl, uint32_t n,
                       const VkImageCopy *r) {
    (void)s, (void)sl, (void)dl, (void)n, (void)r;
    recording(cb, "vkCmdCopyImage");
    get(H(d), K_IMAGE, "vkCmdCopyImage destination");
    if (frame_no >= 0 && frame_no < (int)sizeof copies - 1) copies[frame_no] = 'C';
}
void rc_vkCmdCopyImageToBuffer(VkCommandBuffer cb, VkImage s, VkImageLayout sl, VkBuffer d, uint32_t n,
                               const VkBufferImageCopy *r) {
    (void)s, (void)sl, (void)d, (void)n, (void)r;
    recording(cb, "vkCmdCopyImageToBuffer");
}
void rc_vkCmdPipelineBarrier2(VkCommandBuffer cb, const VkDependencyInfo *di) { (void)di; recording(cb, "vkCmdPipelineBarrier2"); }
void rc_vkCmdResetQueryPool(VkCommandBuffer cb, VkQueryPool p, uint32_t f, uint32_t n) { (void)p, (void)f, (void)n; recording(cb, "vkCmdResetQueryPool"); }
void rc_vkCmdWriteTimestamp(VkCommandBuffer cb, VkPipelineStageFlagBits s, VkQueryPool p, uint32_t q) { (void)s, (void)p, (void)q; recording(cb, "vkCmdWriteTimestamp"); }

// ---- the swapchain (through aod_dlss.h, as with Streamline)
int aod_fg_ready(void) { return 0; }
void aod_fg_pause(void) {}
VkResult aod_fg_create_swapchain(VkDevice d, VkSwapchainCreateInfoKHR *ci, VkSwapchainKHR *out) {
    (void)d;
    VkResult f = failing("aod_fg_create_swapchain");
    if (f) return f;
    int says = -1;   // VkFullScreenExclusiveEXT, -1: nothing
    for (const VkBaseInStructure *b = ci->pNext; b; b = b->pNext)
        if (b->sType == VK_STRUCTURE_TYPE_SURFACE_FULL_SCREEN_EXCLUSIVE_INFO_EXT) says = *(const int *)(b + 1);
    if (getenv("FULL_SCREEN_EXT")) printf("SWAPCHAIN full screen exclusive %d\n", says);
    if (surface_is_lost(H(ci->surface))) return VK_ERROR_SURFACE_LOST_KHR;
    for (int k = 1; k < n_obj; k++)
        if (obj[k].kind == K_SC && obj[k].alive && obj[k].surface != H(ci->surface))
            return VK_ERROR_NATIVE_WINDOW_IN_USE_KHR;   // the window still belongs to another surface's swapchain
    if (ci->oldSwapchain) {
        Obj *o = get(H(ci->oldSwapchain), K_SC, "vkCreateSwapchainKHR oldSwapchain");
        if (o) o->retired = 1;
    }
    int i = make(K_SC);
    obj[i].n = images, obj[i].surface = H(ci->surface);
    for (int k = 0; k < images; k++) obj[i].img[k] = make(K_IMAGE);
    swapchains++;
    *out = AS(VkSwapchainKHR, i);
    return VK_SUCCESS;
}
void aod_fg_destroy_swapchain(VkDevice d, VkSwapchainKHR sc) {
    (void)d;
    Obj *o = sc ? get(H(sc), K_SC, "vkDestroySwapchainKHR") : NULL;
    if (!o) return;
    o->alive = 0;
    for (int k = 0; k < o->n; k++) obj[o->img[k]].alive = 0;
}
void aod_fg_destroy_surface(VkInstance in, VkSurfaceKHR s) {
    (void)in;
    Obj *o = s ? get(H(s), K_SURFACE, "vkDestroySurfaceKHR") : NULL;
    for (int k = 1; o && k < n_obj; k++)
        if (obj[k].kind == K_SC && obj[k].alive && obj[k].surface == H(s))
            violation("vkDestroySurfaceKHR: a swapchain made for it is still alive");
    if (o) o->alive = 0;
}
VkResult aod_fg_swapchain_images(VkDevice d, VkSwapchainKHR sc, uint32_t *count, VkImage *out) {
    (void)d;
    VkResult f = failing("aod_fg_swapchain_images");
    if (f) return f;
    Obj *o = get(H(sc), K_SC, "vkGetSwapchainImagesKHR");
    if (!o) return VK_ERROR_UNKNOWN;
    if (!out) { *count = (uint32_t)o->n; return VK_SUCCESS; }
    uint32_t n = *count < (uint32_t)o->n ? *count : (uint32_t)o->n;
    for (uint32_t k = 0; k < n; k++) out[k] = AS(VkImage, o->img[k]);
    *count = n;
    return n < (uint32_t)o->n ? VK_INCOMPLETE : VK_SUCCESS;
}
VkResult aod_fg_acquire(VkDevice d, VkSwapchainKHR sc, uint64_t timeout, VkSemaphore sem, VkFence fence, uint32_t *idx) {
    (void)d, (void)fence;
    VkResult f = failing("aod_fg_acquire");
    if (f == VK_TIMEOUT) clock_ns += timeout;
    if (f && f != VK_SUBOPTIMAL_KHR) return f;
    Obj *o = get(H(sc), K_SC, "vkAcquireNextImageKHR");
    if (!o) return VK_ERROR_UNKNOWN;
    if (surface_is_lost(o->surface)) return VK_ERROR_SURFACE_LOST_KHR;
    if (o->retired) return VK_ERROR_OUT_OF_DATE_KHR;
    int k = 0;
    while (k < o->n && o->held[k]) k++;
    if (k == o->n) {
        violation("vkAcquireNextImageKHR: every image of the swapchain is held: it waits its timeout (1 s) each frame");
        return VK_TIMEOUT;
    }
    sem_signal(sem, (int)H(sc), "vkAcquireNextImageKHR");
    o->held[k] = 1;
    *idx = (uint32_t)k;
    return f;
}
VkResult aod_dlss_present(VkQueue q, const VkPresentInfoKHR *pi, const AodFgPresent *p) {
    (void)q, (void)p;
    VkResult f = failing("aod_dlss_present");
    Obj *o = get(H(pi->pSwapchains[0]), K_SC, "vkQueuePresentKHR");
    if (!o) return VK_ERROR_UNKNOWN;
    uint32_t k = pi->pImageIndices[0];
    if (k >= (uint32_t)o->n || !o->held[k]) violation("vkQueuePresentKHR: image %u was not acquired", k);
    if (!f && surface_is_lost(o->surface)) f = VK_ERROR_SURFACE_LOST_KHR;
    // Vulkan: with these the present was still enqueued (its wait runs, the image goes back); with other errors not.
    if (f < 0 && f != VK_ERROR_OUT_OF_DATE_KHR && f != VK_ERROR_SURFACE_LOST_KHR) return f;
    for (uint32_t i = 0; i < pi->waitSemaphoreCount; i++) wait_on(pi->pWaitSemaphores[i], "vkQueuePresentKHR wait", -1);
    if (k < (uint32_t)o->n) o->held[k] = 0;
    if (f < 0) return f;
    presented++, last_presented = frame_no;
    return f;   // VK_SUBOPTIMAL_KHR: it was presented
}

// ---- VMA (the capture and the sRGB copy: not used by these presents)
VkResult vmaCreateBuffer(VmaAllocator a, const VkBufferCreateInfo *b, const VmaAllocationCreateInfo *c, VkBuffer *out,
                         VmaAllocation *al, VmaAllocationInfo *info) {
    (void)a, (void)b, (void)c, (void)out, (void)al, (void)info;
    return VK_ERROR_OUT_OF_DEVICE_MEMORY;
}
// The sRGB source's copy image (encoded_source, SRGB=1): it can be failed like any call
VkResult vmaCreateImage(VmaAllocator a, const VkImageCreateInfo *i, const VmaAllocationCreateInfo *c, VkImage *out,
                        VmaAllocation *al, VmaAllocationInfo *info) {
    (void)a, (void)i, (void)c, (void)info;
    VkResult f = failing("vmaCreateImage");
    if (f) return f;
    *out = AS(VkImage, make(K_IMAGE));
    *al = (VmaAllocation)(uintptr_t)0x60;
    return VK_SUCCESS;
}
void vmaDestroyBuffer(VmaAllocator a, VkBuffer b, VmaAllocation al) { (void)a, (void)b, (void)al; }
void vmaDestroyImage(VmaAllocator a, VkImage i, VmaAllocation al) {
    (void)a, (void)al;
    Obj *o = i ? get(H(i), K_IMAGE, "vmaDestroyImage") : NULL;
    if (o) o->alive = 0;
}
VkResult vmaInvalidateAllocation(VmaAllocator a, VmaAllocation al, VkDeviceSize o, VkDeviceSize s) {
    (void)a, (void)al, (void)o, (void)s;
    return VK_SUCCESS;
}

// ---- the rest of the runtime the present calls
GfxStats gfx_counters;
const char *cfg_get(const char *name) { return getenv(name); }
const char *cfg_value(const char *name) { const char *v = getenv(name); return v ? v : ""; }
int cfg_bool(const char *name) { const char *v = getenv(name); return v && atoi(v); }
const CfgMeta *cfg_meta(const char *key) { (void)key; return NULL; }
unsigned cfg_version(void) { return 1; }
void fs_save_flush(void) {}
void gfx_window_apply_settings(void) {}
unsigned gfx_window_dpi(void) { return 96; }
void gfx_window_request_close(void) {}
uint64_t kern_now_ns(void) { return clock_ns += 1000; }
unsigned rt_trace;   // TOTK_TRACE: off
int plat_display_vblank(uint64_t *vblank_ns, uint64_t *period_ns) { (void)vblank_ns, (void)period_ns; return 0; }
void kern_signal_system_event(uint64_t ev) { (void)ev; }
int menu_is_open(void) { return 0; }
void menu_overlay_draw(VkCommandBuffer cb) { recording(cb, "menu_overlay_draw"); menu_draws++; }
int menu_overlay_frame(uint64_t frame, const MenuTarget *t, const char **shot) {
    (void)frame, (void)t;
    *shot = NULL;
    menu_laid += menu_mode, frame_laid = menu_mode;
    return menu_mode;
}
void menu_overlay_not_drawn(void) { menu_undrawn++, frame_undrawn = 1; }
void menu_vk_release(void) {}
void oe_push_message(uint32_t message) { (void)message; }
void oe_set_focus(int in_focus) { (void)in_focus; }
int perf_gpu_timing(void) { return 0; }
void perf_present_gpu(uint64_t ns) { (void)ns; }
_Noreturn void plat_exit(int code) { fflush(stdout); exit(code); }
void plat_mutex_lock(PlatMutex *m) { (void)m; }
void plat_mutex_unlock(PlatMutex *m) { (void)m; }
void plat_mutex_lock_shared(PlatMutex *m) { (void)m; }
void plat_mutex_unlock_shared(PlatMutex *m) { (void)m; }
void plat_rmutex_lock(PlatRMutex *m) { (void)m; }
void plat_rmutex_unlock(PlatRMutex *m) { (void)m; }
void plat_thread_priority(int prio) { (void)prio; }
int plat_thread_spawn(PlatThreadFn fn, void *arg, const char *name, size_t stack) { (void)fn, (void)arg, (void)name, (void)stack; return 1; }
void plat_wait_ns(uint64_t ns) { (void)ns; }
void prof_write(void) {}
void res_fov_live(void) {}
void rt_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("LOG ");
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
}
volatile int rt_fatal_code = 70;
void rt_fatal(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("FATAL ");
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
    fflush(stdout);
    exit(rt_fatal_code);
}
void rt_write_png(const char *path, const uint8_t *rgba, uint32_t w, uint32_t h) { (void)path, (void)rgba, (void)w, (void)h; }
VkImage vk_color_record(VkCommandBuffer cb, unsigned slot, VkImage src, VkFormat fmt, const int crop[4]) {
    (void)cb, (void)slot, (void)src, (void)fmt, (void)crop;
    return VK_NULL_HANDLE;
}
void vk_color_release(void) {}
void vk_crumb(VkCommandBuffer cb, int kind, uint64_t n) { (void)kind, (void)n; recording(cb, "vk_crumb"); }
int vk_fsr_record(VkCommandBuffer cb, unsigned slot, VkImage src, VkFormat fmt, int sw, int sh, const int crop[4],
                  VkImage dst, const int to[4]) {
    (void)cb, (void)slot, (void)src, (void)fmt, (void)sw, (void)sh, (void)crop, (void)dst, (void)to;
    return 0;
}
void vk_fsr_release(void) {}
VkImage vk_hdr_encode(VkCommandBuffer cb, unsigned slot, VkImage src, VkFormat fmt, int srgb, const int crop[4]) {
    (void)cb, (void)slot, (void)src, (void)fmt, (void)srgb, (void)crop;
    return VK_NULL_HANDLE;
}
void vk_hdr_metadata(VkSwapchainKHR sc, int new_sc) { (void)sc, (void)new_sc; }
void vk_hdr_release(void) {}
void vk_hdr_set_active(int on) { (void)on; }
int vk_hdr_surface_format(const VkSurfaceFormatKHR *f, uint32_t n, VkSurfaceFormatKHR *out) {
    if (hdr_offered && n) *out = f[0];
    return hdr_offered && n;
}
void vk_hdr_to_srgb8(const uint8_t *in, uint8_t *out, size_t px, int a2r) { (void)in, (void)out, (void)px, (void)a2r; }
void vk_hdr_ui_compose(VkCommandBuffer cb, VkImageView v, VkFormat fmt, uint32_t w, uint32_t h) { (void)cb, (void)v, (void)fmt, (void)w, (void)h; }
VkImageView vk_hdr_ui_target(VkCommandBuffer cb, uint32_t w, uint32_t h) { (void)cb, (void)w, (void)h; return VK_NULL_HANDLE; }
int vk_hdr_ui_prepare(uint32_t w, uint32_t h) { (void)w, (void)h; return 1; }
void vk_pipeline_save(void) {}
int vk_smaa_record(VkCommandBuffer cb, VkImage src, VkFormat sf, const int crop[4], int hdr, VkImage *out, VkFormat *of) {
    (void)cb, (void)src, (void)sf, (void)crop, (void)hdr, (void)out, (void)of;
    return 0;
}
void vk_smaa_release(void) {}
VkQueryPool vk_ts_pool(uint32_t pairs, float *period) { (void)pairs, (void)period; return VK_NULL_HANDLE; }
void wsys_client_size(int *w, int *h) { *w = win_w, *h = win_h; }
int wsys_minimized(void) { return 0; }
int wsys_open(void) { return 1; }
void wsys_resize(int w, int h) { win_w = w, win_h = h; }
VkSurfaceKHR wsys_surface(VkInstance inst) { (void)inst; return AS(VkSurfaceKHR, last_surface = (uint64_t)make(K_SURFACE)); }
__attribute__((weak)) void gfx_window_display_changed(void) {}   // gfx_present.c's, which older ones do not have

int main(void) {
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);
    const char *v = getenv("FAIL");
    for (const char *s = v; s && *s && n_rules < 8;) {
        char one[96] = "", rest[32] = "";
        size_t len = strcspn(s, ",");
        if (len >= sizeof one) { printf("FATAL fixture: bad FAIL=%s\n", v); return 2; }
        memcpy(one, s, len);
        s += len + (s[len] == ',');
        if (sscanf(one, "%63[^:]:%d%31s", rules[n_rules].fn, &rules[n_rules].n, rest) < 2 || rules[n_rules].n < 1) {
            printf("FATAL fixture: bad FAIL=%s\n", v);
            return 2;
        }
        rules[n_rules].count = 1, rules[n_rules].code = VK_ERROR_OUT_OF_DEVICE_MEMORY;
        char *q = rest;
        if (*q == '+') rules[n_rules].count = -1, q++;
        else if (*q == 'x') rules[n_rules].count = (int)strtol(q + 1, &q, 10);
        if (*q == ':') rules[n_rules].code = atoi(q + 1);
        n_rules++;
    }
    trace = getenv("TRACE") && atoi(getenv("TRACE"));
    int frames = getenv("FRAMES") ? atoi(getenv("FRAMES")) : 60;
    int resize = getenv("RESIZE") ? atoi(getenv("RESIZE")) : -1;
    if (getenv("IMAGES")) images = atoi(getenv("IMAGES"));
    menu_mode = getenv("MENU") && atoi(getenv("MENU"));
    int srgb = getenv("SRGB") && atoi(getenv("SRGB"));
    const char *surface = getenv("SURFACE_LOST");
    int surface_at = surface ? atoi(surface) : -1, hdr_at = getenv("HDR_AT") ? atoi(getenv("HDR_AT")) : -1;
    memset(copies, '.', sizeof copies - 1);
    VkImage src = AS(VkImage, make(K_IMAGE));   // the game's picture
    for (frame_no = 0; frame_no < frames; frame_no++) {
        clock_ns += 16000000;
        if (frame_no == surface_at) lost_surface = strchr(surface, '+') ? ~0ull : last_surface;
        if (frame_no == hdr_at) hdr_offered = 1, gfx_window_display_changed();
        if (frame_no == resize) gfx_window_resize(1600, 900);
        frame_laid = frame_undrawn = frame_submitted = 0;
        vk_present_image(src, VK_IMAGE_LAYOUT_GENERAL, srgb ? VK_FORMAT_B8G8R8A8_SRGB : VK_FORMAT_B8G8R8A8_UNORM, 1280,
                         720, NULL);
        if (frame_laid && !frame_submitted && !frame_undrawn)
            violation("the menu laid this frame out, and the frame was given up without telling it");
        __atomic_fetch_add(&gfx_counters.frames, 1, __ATOMIC_RELAXED);
    }
    frame_no = frames;
    gfx_window_release_vk();
    if (srgb) {
        copies[frames < (int)sizeof copies - 1 ? frames : (int)sizeof copies - 1] = 0;
        printf("copies %s\n", copies);
    }
    int leaks = 0;
    for (int i = 1; i < n_obj && !kept; i++)
        if (obj[i].alive && obj[i].kind != K_IMAGE) {
            printf("LEAK %s %d\n", KIND[obj[i].kind], i);
            leaks++;
        }
    printf("frames %d presented %d last %d swapchains %d violations %d leaks %d kept %d menu %d %d %d\n", frames,
           presented, last_presented, swapchains, violations, leaks, kept, menu_laid, menu_draws, menu_undrawn);
    return violations || leaks ? 1 : 0;
}
