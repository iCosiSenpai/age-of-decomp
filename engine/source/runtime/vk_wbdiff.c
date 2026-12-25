// Age of Decomp: the write-back of a VRAM mirror's large written ranges by changed pages (GitHub #167). Original code.
//
// In a sky battle of chapter 3 the game's compute shaders bind a storage buffer of 400 MB (464 MB with the one after it)
// as writable every frame, for seconds on end. What a shader writes into a pool's VRAM mirror goes back into the pool's
// imported buffer, which is guest memory, at the end of the submission (vk_memory.c vk_mem_mirror_end), and a binding
// says no more than its range: up to 0.4.6 all of it went over PCIe each frame, 35 ms of GPU time on an RTX 5070 Ti and
// more on a laptop's narrower link, for about 1.6 % of its pages that had changed (the write census of 2026-12-25).
//
// A range of 8 MiB or more (vk_memory.c wbd_min) goes back by pages instead (shaders/wb_diff.comp): a 128-bit sum of
// each 4 KiB page, read from VRAM, is compared with the sum the page had at the end of the last pass over it, and a page
// goes back only when its sum differs or it is not valid. A new track's first pass takes the sums alone, beside a buffer
// copy of its ranges. In that battle a frame's pass compares 464 MB in VRAM and copies about 4 MB. A page is valid when its mirror bytes and its guest memory were equal after that
// pass: every GPU write into the mirror goes back at the end of its submission (here or as an exact copy), and every CPU
// write reaches the mirror only through the copies of a prologue (vk_mem_mirror_prologue), which invalidate the pages
// they cover first. A CPU write the mirror has not seen yet stays in guest memory unless its page changed on the GPU, as
// the whole-range copy would have put the mirror's bytes over it in any case.
//
// The other ways were (plan&activity/research/sky-battles-and-pacing-2026-12-25.md): marking stores in the translated
// shaders (exact, but a translator and shader cache change), and copying back only what the CPU reads, behind read
// faults (what Ryujinx and yuzu do with modified ranges, a redesign of the memory layer).
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "host.h"
#include "vk_wbdiff.h"
#include "platform/platform.h"
#include "wb_diff_spv.h"

#define WBD_GROUPS 65535u      // work groups of one dispatch at most; each loops over the window's pages
#define WBD_SLOTS 256u         // copied-page counters, one per submission in flight (by fence)

static struct {
    int tried, ready;
    VkDescriptorSetLayout set;
    VkPipelineLayout layout;
    VkPipeline pipe;
    PFN_vkCmdPushDescriptorSetKHR push;
    VkBuffer stats;
    VmaAllocation stats_alloc;
    volatile uint32_t *counts;
    uint64_t maxw;             // pages
    uint32_t slot;             // the submission's (vk_wbd_begin)
} W;
static volatile int64_t copied;

typedef struct {
    uint32_t pages, first, slot, nr;
    uint32_t r[WBD_RANGES][2];
    uint32_t mode;             // 1: sums only
} WbdPush;

static int range_lo(const void *x, const void *y) {
    const WbdRange *a = x, *b = y;
    return a->lo < b->lo ? -1 : a->lo > b->lo;
}

int vk_wbd_spans(WbdRange *r, int n, uint64_t lim, WbdSpan *out, WbdRange *rest, int *nrest) {
    int m = 0, k = 0;
    for (int i = 0; i < n; i++) {
        uint64_t lo = r[i].lo, hi = r[i].hi < lim ? r[i].hi : lim;
        if (lo < hi) r[m++] = (WbdRange){lo, hi};
    }
    qsort(r, (size_t)m, sizeof *r, range_lo);
    int u = 0;
    for (int i = 0; i < m; i++) {   // merged: overlapping or touching ranges are one
        if (u && r[i].lo <= r[u - 1].hi) {
            if (r[i].hi > r[u - 1].hi) r[u - 1].hi = r[i].hi;
        } else r[u++] = r[i];
    }
    *nrest = 0;
    for (int i = 0; i < u; i++) {
        uint64_t p0 = r[i].lo >> WBD_PAGE_SHIFT, p1 = (r[i].hi + WBD_PAGE - 1) >> WBD_PAGE_SHIFT;
        WbdSpan *s = k ? &out[k - 1] : NULL;
        if (s && p0 < s->p1) {   // shares the span's last page: both in one pass, or two passes would compare it twice
            if (s->n == WBD_RANGES) { rest[(*nrest)++] = r[i]; continue; }
            s->r[s->n++] = r[i];
            if (p1 > s->p1) s->p1 = p1;
            continue;
        }
        out[k++] = (WbdSpan){p0, p1, 1, {r[i]}};
    }
    return k;
}

int vk_wbd_windows(const WbdSpan *s, uint64_t maxw, uint64_t part, WbdSpan *out, int cap) {
    int k = 0;
    for (uint64_t at = s->p0; at < s->p1 && k < cap;) {
        uint64_t end = s->p1;
        if (part && end > (at / part + 1) * part) end = (at / part + 1) * part;
        if (maxw && end > at + maxw) end = at + maxw;
        WbdSpan w = {at, end, 0, {{0, 0}}};
        uint64_t lo = at << WBD_PAGE_SHIFT, hi = end << WBD_PAGE_SHIFT;
        for (int i = 0; i < s->n; i++) {
            uint64_t a = s->r[i].lo > lo ? s->r[i].lo : lo, b = s->r[i].hi < hi ? s->r[i].hi : hi;
            if (a < b) w.r[w.n++] = (WbdRange){a, b};
        }
        if (w.n) out[k++] = w;
        at = end;
    }
    return k;
}

static int make(void) {
    VkCtx *c = vk_ctx();
    W.push = (PFN_vkCmdPushDescriptorSetKHR)vkGetDeviceProcAddr(c->device, "vkCmdPushDescriptorSetKHR");
    if (!W.push || c->props.limits.maxComputeWorkGroupInvocations < 128 || c->props.limits.maxComputeWorkGroupSize[0] < 128)
        return 0;
    uint64_t range = c->props.limits.maxStorageBufferRange;
    if (range > (1ull << 30)) range = 1ull << 30;
    W.maxw = range >> WBD_PAGE_SHIFT;
    if (!W.maxw) return 0;
    VkDescriptorSetLayoutBinding b[5];
    memset(b, 0, sizeof b);
    for (uint32_t i = 0; i < 5; i++) b[i] = (VkDescriptorSetLayoutBinding){.binding = i,
        .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayoutCreateInfo si = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR, .bindingCount = 5, .pBindings = b};
    if (vkCreateDescriptorSetLayout(c->device, &si, NULL, &W.set) != VK_SUCCESS) return 0;
    VkPushConstantRange pr = {.stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .offset = 0, .size = sizeof(WbdPush)};
    VkPipelineLayoutCreateInfo li = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1,
        .pSetLayouts = &W.set, .pushConstantRangeCount = 1, .pPushConstantRanges = &pr};
    if (vkCreatePipelineLayout(c->device, &li, NULL, &W.layout) != VK_SUCCESS) return 0;
    VkShaderModuleCreateInfo mi = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = sizeof wb_diff_spv,
                                   .pCode = wb_diff_spv};
    VkShaderModule module;
    if (vkCreateShaderModule(c->device, &mi, NULL, &module) != VK_SUCCESS) return 0;
    VkComputePipelineCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .layout = W.layout,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT,
                  .module = module, .pName = "main"}};
    VkResult res = vkCreateComputePipelines(c->device, VK_NULL_HANDLE, 1, &ci, NULL, &W.pipe);
    vkDestroyShaderModule(c->device, module, NULL);
    if (res != VK_SUCCESS) return 0;
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = WBD_SLOTS * 4,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
        .requiredFlags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
        .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT | VMA_ALLOCATION_CREATE_MAPPED_BIT};
    VmaAllocationInfo info;
    if (vk_mem_refused(vmaCreateBuffer(c->vma, &bi, &ai, &W.stats, &W.stats_alloc, &info)) != VK_SUCCESS) return 0;
    W.counts = info.pMappedData;
    return W.counts != NULL;
}

static void unmake(void) {
    VkCtx *c = vk_ctx();
    if (W.stats) vmaDestroyBuffer(c->vma, W.stats, W.stats_alloc);
    if (W.pipe) vkDestroyPipeline(c->device, W.pipe, NULL);
    if (W.layout) vkDestroyPipelineLayout(c->device, W.layout, NULL);
    if (W.set) vkDestroyDescriptorSetLayout(c->device, W.set, NULL);
    memset(&W, 0, sizeof W);
}

int vk_wbd_ready(void) {
    if (!W.tried) {
        W.tried = 1;
        W.ready = make();
        if (!W.ready) unmake(), W.tried = 1;   // unmake clears tried
        rt_log("mem: write-back by changed pages %s", W.ready ? "ready" : "unavailable: large written ranges go back whole");
    }
    return W.ready;
}

uint64_t vk_wbd_max_pages(void) { return W.maxw; }

WbdTrack *vk_wbd_track_new(uint64_t p0, uint64_t p1) {
    WbdTrack *t = calloc(1, sizeof *t);
    if (!t) return NULL;
    VkCtx *c = vk_ctx();
    uint64_t pages = p1 - p0, align = c->props.limits.minStorageBufferOffsetAlignment;
    if (align < 4) align = 4;
    t->p0 = p0, t->p1 = p1, t->fresh = 1;
    t->valid_off = (pages * 16 + align - 1) / align * align;
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = t->valid_off + pages * 4,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE};
    if (vk_mem_refused(vmaCreateBuffer(c->vma, &bi, &ai, &t->buf, &t->alloc, NULL)) != VK_SUCCESS) {
        free(t);
        return NULL;
    }
    return t;
}

void vk_wbd_track_free(WbdTrack *t) {
    if (!t) return;
    vk_defer_buffer(t->buf, t->alloc);
    free(t);
}

void vk_wbd_track_destroy(WbdTrack *t) {
    if (!t) return;
    vmaDestroyBuffer(vk_ctx()->vma, t->buf, t->alloc);
    free(t);
}

int vk_wbd_prepare(VkCommandBuffer cb, WbdTrack *t) {
    if (!t->fresh) return 0;
    t->fresh = 0;
    vkCmdFillBuffer(cb, t->buf, t->valid_off, (t->p1 - t->p0) * 4, 0);
    return 1;
}

int vk_wbd_invalidate(VkCommandBuffer cb, WbdTrack *t, uint64_t lo, uint64_t hi) {
    uint64_t p0 = lo >> WBD_PAGE_SHIFT, p1 = (hi + WBD_PAGE - 1) >> WBD_PAGE_SHIFT;
    if (p0 < t->p0) p0 = t->p0;
    if (p1 > t->p1) p1 = t->p1;
    if (p0 >= p1 || t->fresh) return 0;   // a fresh track's words are all zeroed before its first pass anyway
    vkCmdFillBuffer(cb, t->buf, t->valid_off + (p0 - t->p0) * 4, (p1 - p0) * 4, 0);
    return 1;
}

static void count_done(void *arg) {   // completion thread
    uint32_t slot = (uint32_t)(uintptr_t)arg;
    plat_add64(&copied, (int64_t)W.counts[slot]);
}

int vk_wbd_begin(VkCommandBuffer cb, uint64_t fence) {
    uint32_t slot = (uint32_t)(fence % WBD_SLOTS);
    W.slot = slot;
    vkCmdFillBuffer(cb, W.stats, slot * 4ull, 4, 0);
    vk_completion_add(fence, count_done, (void *)(uintptr_t)slot);
    return 1;
}

int vk_wbd_record(VkCommandBuffer cb, WbdTrack *t, const WbdSpan *w, VkBuffer mirror, VkBuffer dst, uint64_t dst_off,
                  int first, int sums_only) {
    uint64_t lo = w->p0 << WBD_PAGE_SHIFT, bytes = (w->p1 - w->p0) << WBD_PAGE_SHIFT, pages = w->p1 - w->p0;
    int rec = 0;
    if (first) vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, W.pipe), rec++;
    VkDescriptorBufferInfo bi[5] = {
        {mirror, lo, bytes},
        {dst, dst_off, bytes},
        {t->buf, 0, (t->p1 - t->p0) * 16},
        {t->buf, t->valid_off, (t->p1 - t->p0) * 4},
        {W.stats, 0, WBD_SLOTS * 4},
    };
    VkWriteDescriptorSet wr[5];
    memset(wr, 0, sizeof wr);
    for (uint32_t i = 0; i < 5; i++) wr[i] = (VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
        .dstBinding = i, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &bi[i]};
    rec_push(W.push, cb, VK_PIPELINE_BIND_POINT_COMPUTE, W.layout, 0, 5, wr);
    WbdPush p = {(uint32_t)pages, (uint32_t)(w->p0 - t->p0), W.slot, (uint32_t)w->n, {{0, 0}}, sums_only ? 1u : 0u};
    for (int i = 0; i < w->n; i++) p.r[i][0] = (uint32_t)(w->r[i].lo - lo), p.r[i][1] = (uint32_t)(w->r[i].hi - lo);
    vkCmdPushConstants(cb, W.layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof p, &p);
    vkCmdDispatch(cb, pages < WBD_GROUPS ? (uint32_t)pages : WBD_GROUPS, 1, 1);
    return rec + 3;
}

uint64_t vk_wbd_copied(void) { return (uint64_t)plat_xchg64(&copied, 0); }

void vk_wbd_shutdown(void) {
    if (W.tried) unmake();
}
