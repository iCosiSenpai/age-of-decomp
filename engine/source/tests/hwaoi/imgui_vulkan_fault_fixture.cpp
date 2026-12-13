// A fake Vulkan device for the in-game menu's Dear ImGui back end (runtime/third_party/imgui/backends/
// imgui_impl_vulkan.cpp), to run its error paths without a GPU (GitHub #71: a driver that runs out of video memory).
// Every object is a numbered handle, alive from its create to its destroy. Any call can be made to fail with the error a
// driver gives when memory runs out: FAIL=<function>:<n> fails the n-th call of that function (<n> = * every call), and a failed call leaves
// its output handle as all ones (the specification leaves it undefined). A use of a handle that is not alive prints a
// VIOLATION line, every object still alive at the end a LEAK line (a shutdown whose wait failed with the device still
// there leaves them all, as the runtime does). A device lost once stays lost. TRACE=1 prints every call with its number and the
// phase it ran in, so the test can fail each one in turn.
//   imgui_vulkan_fault <fonts|frames|rebuild|rebuild-keep|reserve|reserve-late> [FAIL=<function>:<n>[:<VkResult>]] [TRACE=1]
// Both start with the set-up (ImGui_ImplVulkan_Init); when it failed it is tried again with no failure.
// rebuild: upload, draw two frames, upload again while they are in flight (a scale change), and once more if that failed.
// rebuild-keep: the same with no second try: the frames after a failed rebuild draw with the texture already there.
// fonts:  set up, upload the font texture, and when that failed upload it again with no failure; then draw two frames.
// frames: set up and upload the fonts, then draw six frames; a failure lands in a frame.
// reserve: the frames' buffers are made before the first of six frames (ui/menu.cpp vk_up).
// reserve-late: they are asked for after two frames, which the GPU may still be drawing: what the menu's set-up at the
// game's 120th picture did with the frame rate overlay on from the start (GitHub #71).
#include <vulkan/vulkan.h>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

#include "imgui.h"
#include "backends/imgui_impl_vulkan.h"

enum Kind {
    K_BUFFER = 1, K_MEMORY, K_IMAGE, K_VIEW, K_SAMPLER, K_DSL, K_PLAYOUT, K_PIPELINE, K_SHADER, K_DPOOL, K_DSET,
    K_CPOOL, K_CB, K_FENCE, K_SEMAPHORE, K_RENDERPASS, K_FRAMEBUFFER, K_SWAPCHAIN
};
static const char *kind_name(int k) {
    static const char *n[] = {"?", "buffer", "memory", "image", "image view", "sampler", "set layout", "pipeline layout",
                              "pipeline", "shader", "descriptor pool", "descriptor set", "command pool",
                              "command buffer", "fence", "semaphore", "render pass", "framebuffer", "swapchain"};
    return k >= 0 && k < (int)(sizeof n / sizeof *n) ? n[k] : "?";
}

static const uint64_t POISON = ~0ull;
static std::map<uint64_t, int> g_live;
static std::map<uint64_t, std::vector<unsigned char>> g_blocks;   // memory -> its bytes
static std::map<uint64_t, uint64_t> g_set_pool, g_cb_pool;
static uint64_t g_next = 0x1000;
static int g_violations, g_draws;
static std::string g_fail_fn;
static int g_fail_at;
static bool g_fail_from;  // FAIL=<function>:<n>+: the n-th call and every later one fail
static int g_fail_code;   // FAIL=<function>:<n>:<code>: the VkResult the failed call gives (0: the function's usual one)
static int g_trace;
// The GPU's view: what each command buffer recorded refers to, and what submitted work may still use. Submitted work
// ends at a wait that succeeded or found the device lost; destroying what it may still use is a VIOLATION.
static std::map<uint64_t, std::vector<uint64_t>> g_recorded;   // command buffer -> objects it refers to
static std::map<uint64_t, int> g_pending;                       // objects submitted work may still use
static void refer(uint64_t cb, uint64_t h) { g_recorded[cb].push_back(h); }
static void all_done() { g_pending.clear(); }
// A device that was lost stays lost (the specification: a VkDevice never comes back): every later submit and wait says
// so, and nothing runs on it any more.
static bool g_lost;
static const char *g_phase = "init";
static std::map<std::string, int> g_calls;

template <class T> static uint64_t id(T h) { return (uint64_t)(uintptr_t)h; }
template <class T> static T as(uint64_t h) { return (T)(uintptr_t)h; }

static bool fails(const char *fn) {
    int n = ++g_calls[fn];
    if (g_trace) printf("CALL %s %d %s\n", fn, n, g_phase);
    if (g_fail_fn == fn && (g_fail_at < 0 || n == g_fail_at || (g_fail_from && n > g_fail_at))) {
        printf("FAILED %s %d\n", fn, n);
        return true;
    }
    return false;
}
static uint64_t make(int kind) {
    uint64_t h = g_next++;
    g_live[h] = kind;
    return h;
}
static void use(const char *fn, uint64_t h, int kind) {
    auto it = g_live.find(h);
    if (it == g_live.end() || it->second != kind) {
        printf("VIOLATION %s: %s %#llx is not alive\n", fn, kind_name(kind), (unsigned long long)h);
        g_violations++;
    }
}
static void destroy(const char *fn, uint64_t h, int kind) {
    if (!h) return;   // destroying VK_NULL_HANDLE is allowed
    use(fn, h, kind);
    if (g_pending.count(h)) {
        printf("VIOLATION %s: %s %#llx may still be in use by submitted work\n", fn, kind_name(kind), (unsigned long long)h);
        g_violations++;
    }
    g_live.erase(h);
    if (kind == K_MEMORY) g_blocks.erase(h);
}

#define OUT_OF_MEMORY VK_ERROR_OUT_OF_DEVICE_MEMORY
extern "C" {
// ---- objects the back end makes once
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSampler(VkDevice, const VkSamplerCreateInfo *, const VkAllocationCallbacks *, VkSampler *s) {
    if (fails("vkCreateSampler")) return *s = as<VkSampler>(POISON), OUT_OF_MEMORY;
    *s = as<VkSampler>(make(K_SAMPLER));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroySampler(VkDevice, VkSampler s, const VkAllocationCallbacks *) { destroy("vkDestroySampler", id(s), K_SAMPLER); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorSetLayout(VkDevice, const VkDescriptorSetLayoutCreateInfo *, const VkAllocationCallbacks *, VkDescriptorSetLayout *l) {
    if (fails("vkCreateDescriptorSetLayout")) return *l = as<VkDescriptorSetLayout>(POISON), OUT_OF_MEMORY;
    *l = as<VkDescriptorSetLayout>(make(K_DSL));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyDescriptorSetLayout(VkDevice, VkDescriptorSetLayout l, const VkAllocationCallbacks *) { destroy("vkDestroyDescriptorSetLayout", id(l), K_DSL); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreatePipelineLayout(VkDevice, const VkPipelineLayoutCreateInfo *ci, const VkAllocationCallbacks *, VkPipelineLayout *l) {
    for (uint32_t i = 0; i < ci->setLayoutCount; i++) use("vkCreatePipelineLayout", id(ci->pSetLayouts[i]), K_DSL);
    if (fails("vkCreatePipelineLayout")) return *l = as<VkPipelineLayout>(POISON), OUT_OF_MEMORY;
    *l = as<VkPipelineLayout>(make(K_PLAYOUT));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyPipelineLayout(VkDevice, VkPipelineLayout l, const VkAllocationCallbacks *) { destroy("vkDestroyPipelineLayout", id(l), K_PLAYOUT); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateShaderModule(VkDevice, const VkShaderModuleCreateInfo *, const VkAllocationCallbacks *, VkShaderModule *m) {
    if (fails("vkCreateShaderModule")) return *m = as<VkShaderModule>(POISON), OUT_OF_MEMORY;
    *m = as<VkShaderModule>(make(K_SHADER));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyShaderModule(VkDevice, VkShaderModule m, const VkAllocationCallbacks *) { destroy("vkDestroyShaderModule", id(m), K_SHADER); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateGraphicsPipelines(VkDevice, VkPipelineCache, uint32_t n, const VkGraphicsPipelineCreateInfo *ci, const VkAllocationCallbacks *, VkPipeline *p) {
    for (uint32_t i = 0; i < n; i++) {
        use("vkCreateGraphicsPipelines", id(ci[i].layout), K_PLAYOUT);
        for (uint32_t s = 0; s < ci[i].stageCount; s++) use("vkCreateGraphicsPipelines", id(ci[i].pStages[s].module), K_SHADER);
    }
    if (fails("vkCreateGraphicsPipelines")) {
        for (uint32_t i = 0; i < n; i++) p[i] = VK_NULL_HANDLE;
        return OUT_OF_MEMORY;
    }
    for (uint32_t i = 0; i < n; i++) p[i] = as<VkPipeline>(make(K_PIPELINE));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyPipeline(VkDevice, VkPipeline p, const VkAllocationCallbacks *) { destroy("vkDestroyPipeline", id(p), K_PIPELINE); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorPool(VkDevice, const VkDescriptorPoolCreateInfo *, const VkAllocationCallbacks *, VkDescriptorPool *p) {
    if (fails("vkCreateDescriptorPool")) return *p = as<VkDescriptorPool>(POISON), OUT_OF_MEMORY;
    *p = as<VkDescriptorPool>(make(K_DPOOL));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyDescriptorPool(VkDevice, VkDescriptorPool p, const VkAllocationCallbacks *) {
    for (auto it = g_set_pool.begin(); it != g_set_pool.end();) {   // a pool's sets go with it
        if (it->second == id(p)) g_live.erase(it->first), it = g_set_pool.erase(it);
        else ++it;
    }
    destroy("vkDestroyDescriptorPool", id(p), K_DPOOL);
}
// ---- descriptor sets
VKAPI_ATTR VkResult VKAPI_CALL vkAllocateDescriptorSets(VkDevice, const VkDescriptorSetAllocateInfo *ai, VkDescriptorSet *sets) {
    use("vkAllocateDescriptorSets", id(ai->descriptorPool), K_DPOOL);
    if (fails("vkAllocateDescriptorSets")) {   // the specification: every set of the call becomes VK_NULL_HANDLE
        for (uint32_t i = 0; i < ai->descriptorSetCount; i++) sets[i] = VK_NULL_HANDLE;
        return VK_ERROR_OUT_OF_POOL_MEMORY;
    }
    for (uint32_t i = 0; i < ai->descriptorSetCount; i++) {
        sets[i] = as<VkDescriptorSet>(make(K_DSET));
        g_set_pool[id(sets[i])] = id(ai->descriptorPool);
    }
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkFreeDescriptorSets(VkDevice, VkDescriptorPool, uint32_t n, const VkDescriptorSet *sets) {
    for (uint32_t i = 0; i < n; i++) {
        destroy("vkFreeDescriptorSets", id(sets[i]), K_DSET);
        g_set_pool.erase(id(sets[i]));
    }
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkUpdateDescriptorSets(VkDevice, uint32_t n, const VkWriteDescriptorSet *w, uint32_t, const VkCopyDescriptorSet *) {
    for (uint32_t i = 0; i < n; i++) {
        use("vkUpdateDescriptorSets", id(w[i].dstSet), K_DSET);
        for (uint32_t j = 0; w[i].pImageInfo && j < w[i].descriptorCount; j++) {
            use("vkUpdateDescriptorSets", id(w[i].pImageInfo[j].imageView), K_VIEW);
            use("vkUpdateDescriptorSets", id(w[i].pImageInfo[j].sampler), K_SAMPLER);
        }
    }
}
// ---- command pools and buffers
VKAPI_ATTR VkResult VKAPI_CALL vkCreateCommandPool(VkDevice, const VkCommandPoolCreateInfo *, const VkAllocationCallbacks *, VkCommandPool *p) {
    if (fails("vkCreateCommandPool")) return *p = as<VkCommandPool>(POISON), OUT_OF_MEMORY;
    *p = as<VkCommandPool>(make(K_CPOOL));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyCommandPool(VkDevice, VkCommandPool p, const VkAllocationCallbacks *) {
    for (auto it = g_cb_pool.begin(); it != g_cb_pool.end();) {   // a pool's command buffers go with it
        if (it->second == id(p)) g_live.erase(it->first), it = g_cb_pool.erase(it);
        else ++it;
    }
    destroy("vkDestroyCommandPool", id(p), K_CPOOL);
}
VKAPI_ATTR VkResult VKAPI_CALL vkAllocateCommandBuffers(VkDevice, const VkCommandBufferAllocateInfo *ai, VkCommandBuffer *cbs) {
    use("vkAllocateCommandBuffers", id(ai->commandPool), K_CPOOL);
    if (fails("vkAllocateCommandBuffers")) {
        for (uint32_t i = 0; i < ai->commandBufferCount; i++) cbs[i] = VK_NULL_HANDLE;
        return OUT_OF_MEMORY;
    }
    for (uint32_t i = 0; i < ai->commandBufferCount; i++) {
        cbs[i] = as<VkCommandBuffer>(make(K_CB));
        g_cb_pool[id(cbs[i])] = id(ai->commandPool);
    }
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkFreeCommandBuffers(VkDevice, VkCommandPool, uint32_t n, const VkCommandBuffer *cbs) {
    for (uint32_t i = 0; i < n; i++) {
        destroy("vkFreeCommandBuffers", id(cbs[i]), K_CB);
        g_cb_pool.erase(id(cbs[i]));
    }
}
VKAPI_ATTR VkResult VKAPI_CALL vkResetCommandPool(VkDevice, VkCommandPool p, VkCommandPoolResetFlags) {
    use("vkResetCommandPool", id(p), K_CPOOL);
    for (auto &cb : g_cb_pool)
        if (cb.second == id(p)) {
            if (g_pending.count(cb.first)) {
                printf("VIOLATION vkResetCommandPool: command buffer %#llx may still be in use\n", (unsigned long long)cb.first);
                g_violations++;
            }
            g_recorded.erase(cb.first);
        }
    return fails("vkResetCommandPool") ? OUT_OF_MEMORY : VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkBeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *) {
    use("vkBeginCommandBuffer", id(cb), K_CB);
    g_recorded.erase(id(cb));
    return fails("vkBeginCommandBuffer") ? OUT_OF_MEMORY : VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkEndCommandBuffer(VkCommandBuffer cb) {
    use("vkEndCommandBuffer", id(cb), K_CB);
    return fails("vkEndCommandBuffer") ? OUT_OF_MEMORY : VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkQueueSubmit(VkQueue, uint32_t n, const VkSubmitInfo *si, VkFence) {
    for (uint32_t i = 0; i < n; i++)
        for (uint32_t j = 0; j < si[i].commandBufferCount; j++) use("vkQueueSubmit", id(si[i].pCommandBuffers[j]), K_CB);
    if (g_lost) return VK_ERROR_DEVICE_LOST;
    if (fails("vkQueueSubmit")) {
        VkResult r = g_fail_code ? (VkResult)g_fail_code : OUT_OF_MEMORY;
        if (r == VK_ERROR_DEVICE_LOST) g_lost = true, all_done();
        return r;
    }
    for (uint32_t i = 0; i < n; i++)
        for (uint32_t j = 0; j < si[i].commandBufferCount; j++) {
            uint64_t cb = id(si[i].pCommandBuffers[j]);
            g_pending[cb] = -1;   // an upload: done only at a wait
            for (uint64_t h : g_recorded[cb]) g_pending[h] = -1;
        }
    return VK_SUCCESS;
}
// A wait that fails with the device lost ends submitted work as well; one that fails otherwise proves nothing.
static VkResult wait_result(const char *fn) {
    if (g_lost) return all_done(), VK_ERROR_DEVICE_LOST;
    if (!fails(fn)) return all_done(), VK_SUCCESS;
    VkResult r = g_fail_code ? (VkResult)g_fail_code : VK_ERROR_DEVICE_LOST;
    if (r == VK_ERROR_DEVICE_LOST) g_lost = true, all_done();
    return r;
}
VKAPI_ATTR VkResult VKAPI_CALL vkQueueWaitIdle(VkQueue) { return wait_result("vkQueueWaitIdle"); }
VKAPI_ATTR VkResult VKAPI_CALL vkDeviceWaitIdle(VkDevice) { return wait_result("vkDeviceWaitIdle"); }
// ---- images, buffers and their memory
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceMemoryProperties(VkPhysicalDevice, VkPhysicalDeviceMemoryProperties *p) {
    memset(p, 0, sizeof *p);
    p->memoryTypeCount = 2;
    p->memoryTypes[0] = {VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0};
    p->memoryTypes[1] = {VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, 1};
    p->memoryHeapCount = 2;
    p->memoryHeaps[0] = {256ull << 20, VK_MEMORY_HEAP_DEVICE_LOCAL_BIT};
    p->memoryHeaps[1] = {256ull << 20, 0};
}
static std::map<uint64_t, VkDeviceSize> g_sizes;   // buffer or image -> bytes it needs
VKAPI_ATTR VkResult VKAPI_CALL vkCreateImage(VkDevice, const VkImageCreateInfo *ci, const VkAllocationCallbacks *, VkImage *im) {
    if (fails("vkCreateImage")) return *im = as<VkImage>(POISON), OUT_OF_MEMORY;
    *im = as<VkImage>(make(K_IMAGE));
    g_sizes[id(*im)] = (VkDeviceSize)ci->extent.width * ci->extent.height * 4;
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyImage(VkDevice, VkImage im, const VkAllocationCallbacks *) { destroy("vkDestroyImage", id(im), K_IMAGE); }
VKAPI_ATTR void VKAPI_CALL vkGetImageMemoryRequirements(VkDevice, VkImage im, VkMemoryRequirements *r) {
    use("vkGetImageMemoryRequirements", id(im), K_IMAGE);
    *r = {(g_sizes[id(im)] + 255) & ~255ull, 256, 0x1};
}
VKAPI_ATTR VkResult VKAPI_CALL vkBindImageMemory(VkDevice, VkImage im, VkDeviceMemory m, VkDeviceSize) {
    use("vkBindImageMemory", id(im), K_IMAGE);
    use("vkBindImageMemory", id(m), K_MEMORY);
    return fails("vkBindImageMemory") ? OUT_OF_MEMORY : VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateImageView(VkDevice, const VkImageViewCreateInfo *ci, const VkAllocationCallbacks *, VkImageView *v) {
    use("vkCreateImageView", id(ci->image), K_IMAGE);
    if (fails("vkCreateImageView")) return *v = as<VkImageView>(POISON), OUT_OF_MEMORY;
    *v = as<VkImageView>(make(K_VIEW));
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyImageView(VkDevice, VkImageView v, const VkAllocationCallbacks *) { destroy("vkDestroyImageView", id(v), K_VIEW); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateBuffer(VkDevice, const VkBufferCreateInfo *ci, const VkAllocationCallbacks *, VkBuffer *b) {
    if (fails("vkCreateBuffer")) return *b = as<VkBuffer>(POISON), OUT_OF_MEMORY;
    *b = as<VkBuffer>(make(K_BUFFER));
    g_sizes[id(*b)] = ci->size;
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyBuffer(VkDevice, VkBuffer b, const VkAllocationCallbacks *) { destroy("vkDestroyBuffer", id(b), K_BUFFER); }
VKAPI_ATTR void VKAPI_CALL vkGetBufferMemoryRequirements(VkDevice, VkBuffer b, VkMemoryRequirements *r) {
    use("vkGetBufferMemoryRequirements", id(b), K_BUFFER);
    *r = {(g_sizes[id(b)] + 255) & ~255ull, 256, 0x3};
}
VKAPI_ATTR VkResult VKAPI_CALL vkBindBufferMemory(VkDevice, VkBuffer b, VkDeviceMemory m, VkDeviceSize) {
    use("vkBindBufferMemory", id(b), K_BUFFER);
    use("vkBindBufferMemory", id(m), K_MEMORY);
    return fails("vkBindBufferMemory") ? OUT_OF_MEMORY : VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkAllocateMemory(VkDevice, const VkMemoryAllocateInfo *ai, const VkAllocationCallbacks *, VkDeviceMemory *m) {
    if (fails("vkAllocateMemory")) return *m = as<VkDeviceMemory>(POISON), OUT_OF_MEMORY;
    *m = as<VkDeviceMemory>(make(K_MEMORY));
    g_blocks[id(*m)].assign((size_t)ai->allocationSize, 0);
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkFreeMemory(VkDevice, VkDeviceMemory m, const VkAllocationCallbacks *) { destroy("vkFreeMemory", id(m), K_MEMORY); }
VKAPI_ATTR VkResult VKAPI_CALL vkMapMemory(VkDevice, VkDeviceMemory m, VkDeviceSize off, VkDeviceSize size, VkMemoryMapFlags, void **data) {
    use("vkMapMemory", id(m), K_MEMORY);
    if (fails("vkMapMemory")) return VK_ERROR_MEMORY_MAP_FAILED;   // *data is left as it was
    auto it = g_blocks.find(id(m));
    if (it == g_blocks.end() || (size != VK_WHOLE_SIZE && off + size > it->second.size())) {
        printf("VIOLATION vkMapMemory: range %llu+%llu outside the memory\n", (unsigned long long)off, (unsigned long long)size);
        g_violations++;
        static unsigned char scratch[1 << 24];
        *data = scratch;
        return VK_SUCCESS;
    }
    *data = it->second.data() + off;
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkUnmapMemory(VkDevice, VkDeviceMemory m) { use("vkUnmapMemory", id(m), K_MEMORY); }
VKAPI_ATTR VkResult VKAPI_CALL vkFlushMappedMemoryRanges(VkDevice, uint32_t n, const VkMappedMemoryRange *r) {
    for (uint32_t i = 0; i < n; i++) use("vkFlushMappedMemoryRanges", id(r[i].memory), K_MEMORY);
    return fails("vkFlushMappedMemoryRanges") ? OUT_OF_MEMORY : VK_SUCCESS;
}
// ---- recording
VKAPI_ATTR void VKAPI_CALL vkCmdPipelineBarrier(VkCommandBuffer cb, VkPipelineStageFlags, VkPipelineStageFlags, VkDependencyFlags, uint32_t, const VkMemoryBarrier *, uint32_t, const VkBufferMemoryBarrier *, uint32_t n, const VkImageMemoryBarrier *ib) {
    use("vkCmdPipelineBarrier", id(cb), K_CB);
    for (uint32_t i = 0; i < n; i++) use("vkCmdPipelineBarrier", id(ib[i].image), K_IMAGE), refer(id(cb), id(ib[i].image));
}
VKAPI_ATTR void VKAPI_CALL vkCmdCopyBufferToImage(VkCommandBuffer cb, VkBuffer b, VkImage im, VkImageLayout, uint32_t, const VkBufferImageCopy *) {
    use("vkCmdCopyBufferToImage", id(cb), K_CB);
    use("vkCmdCopyBufferToImage", id(b), K_BUFFER);
    use("vkCmdCopyBufferToImage", id(im), K_IMAGE);
    refer(id(cb), id(b));
    refer(id(cb), id(im));
}
VKAPI_ATTR void VKAPI_CALL vkCmdBindPipeline(VkCommandBuffer cb, VkPipelineBindPoint, VkPipeline p) { use("vkCmdBindPipeline", id(p), K_PIPELINE); refer(id(cb), id(p)); }
VKAPI_ATTR void VKAPI_CALL vkCmdBindVertexBuffers(VkCommandBuffer cb, uint32_t, uint32_t n, const VkBuffer *b, const VkDeviceSize *) {
    for (uint32_t i = 0; i < n; i++) use("vkCmdBindVertexBuffers", id(b[i]), K_BUFFER), refer(id(cb), id(b[i]));
}
VKAPI_ATTR void VKAPI_CALL vkCmdBindIndexBuffer(VkCommandBuffer cb, VkBuffer b, VkDeviceSize, VkIndexType) { use("vkCmdBindIndexBuffer", id(b), K_BUFFER); refer(id(cb), id(b)); }
VKAPI_ATTR void VKAPI_CALL vkCmdSetViewport(VkCommandBuffer, uint32_t, uint32_t, const VkViewport *) {}
VKAPI_ATTR void VKAPI_CALL vkCmdSetScissor(VkCommandBuffer, uint32_t, uint32_t, const VkRect2D *) {}
VKAPI_ATTR void VKAPI_CALL vkCmdPushConstants(VkCommandBuffer, VkPipelineLayout l, VkShaderStageFlags, uint32_t, uint32_t, const void *) { use("vkCmdPushConstants", id(l), K_PLAYOUT); }
VKAPI_ATTR void VKAPI_CALL vkCmdBindDescriptorSets(VkCommandBuffer cb, VkPipelineBindPoint, VkPipelineLayout l, uint32_t, uint32_t n, const VkDescriptorSet *s, uint32_t, const uint32_t *) {
    use("vkCmdBindDescriptorSets", id(l), K_PLAYOUT);
    for (uint32_t i = 0; i < n; i++) use("vkCmdBindDescriptorSets", id(s[i]), K_DSET), refer(id(cb), id(s[i]));
}
VKAPI_ATTR void VKAPI_CALL vkCmdDrawIndexed(VkCommandBuffer, uint32_t, uint32_t, uint32_t, int32_t, uint32_t) { g_draws++; }
static VKAPI_ATTR void VKAPI_CALL fake_begin_rendering(VkCommandBuffer, const VkRenderingInfo *) {}
static VKAPI_ATTR void VKAPI_CALL fake_end_rendering(VkCommandBuffer) {}
VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetInstanceProcAddr(VkInstance, const char *name) {
    if (!strncmp(name, "vkCmdBeginRendering", 19)) return (PFN_vkVoidFunction)fake_begin_rendering;
    if (!strncmp(name, "vkCmdEndRendering", 17)) return (PFN_vkVoidFunction)fake_end_rendering;
    return nullptr;
}
// ---- the helpers of imgui_impl_vulkan.cpp for an application's own window (ImGui_ImplVulkanH_*): never called here
VKAPI_ATTR VkResult VKAPI_CALL vkCreateFence(VkDevice, const VkFenceCreateInfo *, const VkAllocationCallbacks *, VkFence *f) { *f = as<VkFence>(make(K_FENCE)); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroyFence(VkDevice, VkFence f, const VkAllocationCallbacks *) { destroy("vkDestroyFence", id(f), K_FENCE); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSemaphore(VkDevice, const VkSemaphoreCreateInfo *, const VkAllocationCallbacks *, VkSemaphore *s) { *s = as<VkSemaphore>(make(K_SEMAPHORE)); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroySemaphore(VkDevice, VkSemaphore s, const VkAllocationCallbacks *) { destroy("vkDestroySemaphore", id(s), K_SEMAPHORE); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateRenderPass(VkDevice, const VkRenderPassCreateInfo *, const VkAllocationCallbacks *, VkRenderPass *r) { *r = as<VkRenderPass>(make(K_RENDERPASS)); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroyRenderPass(VkDevice, VkRenderPass r, const VkAllocationCallbacks *) { destroy("vkDestroyRenderPass", id(r), K_RENDERPASS); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateFramebuffer(VkDevice, const VkFramebufferCreateInfo *, const VkAllocationCallbacks *, VkFramebuffer *f) { *f = as<VkFramebuffer>(make(K_FRAMEBUFFER)); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroyFramebuffer(VkDevice, VkFramebuffer f, const VkAllocationCallbacks *) { destroy("vkDestroyFramebuffer", id(f), K_FRAMEBUFFER); }
VKAPI_ATTR VkResult VKAPI_CALL vkCreateSwapchainKHR(VkDevice, const VkSwapchainCreateInfoKHR *, const VkAllocationCallbacks *, VkSwapchainKHR *s) { *s = as<VkSwapchainKHR>(make(K_SWAPCHAIN)); return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkDestroySwapchainKHR(VkDevice, VkSwapchainKHR s, const VkAllocationCallbacks *) { destroy("vkDestroySwapchainKHR", id(s), K_SWAPCHAIN); }
VKAPI_ATTR void VKAPI_CALL vkDestroySurfaceKHR(VkInstance, VkSurfaceKHR, const VkAllocationCallbacks *) {}
VKAPI_ATTR VkResult VKAPI_CALL vkEnumeratePhysicalDevices(VkInstance, uint32_t *n, VkPhysicalDevice *) { *n = 0; return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceProperties(VkPhysicalDevice, VkPhysicalDeviceProperties *p) { memset(p, 0, sizeof *p); }
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceQueueFamilyProperties(VkPhysicalDevice, uint32_t *n, VkQueueFamilyProperties *) { *n = 0; }
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfaceCapabilitiesKHR(VkPhysicalDevice, VkSurfaceKHR, VkSurfaceCapabilitiesKHR *c) { memset(c, 0, sizeof *c); return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfaceFormatsKHR(VkPhysicalDevice, VkSurfaceKHR, uint32_t *n, VkSurfaceFormatKHR *) { *n = 0; return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfacePresentModesKHR(VkPhysicalDevice, VkSurfaceKHR, uint32_t *n, VkPresentModeKHR *) { *n = 0; return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkGetPhysicalDeviceSurfaceSupportKHR(VkPhysicalDevice, uint32_t, VkSurfaceKHR, VkBool32 *s) { *s = VK_FALSE; return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkGetSwapchainImagesKHR(VkDevice, VkSwapchainKHR, uint32_t *n, VkImage *) { *n = 0; return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkCmdBeginRenderPass(VkCommandBuffer, const VkRenderPassBeginInfo *, VkSubpassContents) {}
VKAPI_ATTR void VKAPI_CALL vkCmdEndRenderPass(VkCommandBuffer) {}
VKAPI_ATTR VkResult VKAPI_CALL vkResetFences(VkDevice, uint32_t, const VkFence *) { return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkWaitForFences(VkDevice, uint32_t, const VkFence *, VkBool32, uint64_t) { return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkResetCommandBuffer(VkCommandBuffer, VkCommandBufferResetFlags) { return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkAcquireNextImageKHR(VkDevice, VkSwapchainKHR, uint64_t, VkSemaphore, VkFence, uint32_t *i) { *i = 0; return VK_SUCCESS; }
VKAPI_ATTR VkResult VKAPI_CALL vkQueuePresentKHR(VkQueue, const VkPresentInfoKHR *) { return VK_SUCCESS; }
VKAPI_ATTR void VKAPI_CALL vkGetDeviceQueue(VkDevice, uint32_t, uint32_t, VkQueue *q) { *q = VK_NULL_HANDLE; }
}

static void check_result(VkResult r) {
    if (r < 0) printf("RESULT %d\n", (int)r);
}

static int frame(int n) {
    int before = g_draws;
    ImGui_ImplVulkan_NewFrame();
    ImGui::NewFrame();
    ImGui::SetNextWindowPos(ImVec2(10, 10));
    ImGui::SetNextWindowSize(ImVec2(400, 300));
    ImGui::Begin("menu");
    for (int i = 0; i <= n * 7; i++) ImGui::Text("row %d of frame %d", i, n);   // more each frame: buffers grow
    ImGui::End();
    ImGui::Render();
    // runtime/gfx_present.c: two frames in flight; recording frame n first waits the fence of frame n - 2, whose
    // signal covers everything submitted before it on the queue.
    for (auto it = g_pending.begin(); it != g_pending.end();)
        if (it->second >= 0 && it->second <= n - 2) it = g_pending.erase(it);
        else ++it;
    VkCommandBuffer cb = as<VkCommandBuffer>(make(K_CB));   // the present thread's own command buffer
    ImGui_ImplVulkan_RenderDrawData(ImGui::GetDrawData(), cb);
    if (!g_lost)   // the present's submit fails on a lost device: nothing of the frame runs
        for (uint64_t h : g_recorded[id(cb)]) g_pending[h] = n;   // submitted with the frame
    g_recorded.erase(id(cb));
    g_live.erase(id(cb));
    // failed: what the back end tells the menu (ImGui_ImplVulkan_RenderDrawDataFailed: three in a row close it)
    printf("frame %d draws %d failed %d\n", n, g_draws - before, ImGui_ImplVulkan_RenderDrawDataFailed() ? 1 : 0);
    return g_draws - before;
}

int main(int argc, char **argv) {
    const char *scenario = argc > 1 ? argv[1] : "frames";
    for (int i = 2; i < argc; i++) {
        if (!strncmp(argv[i], "FAIL=", 5)) {
            const char *colon = strchr(argv[i], ':');
            g_fail_fn.assign(argv[i] + 5, colon ? (size_t)(colon - argv[i] - 5) : 0);
            g_fail_at = !colon ? 0 : colon[1] == '*' ? -1 : atoi(colon + 1);   // * = every call
            const char *q = colon ? colon + 1 : "";
            while (*q >= '0' && *q <= '9') q++;
            g_fail_from = *q == '+';                                            // <n>+ = that call and every later one
            const char *code = colon ? strchr(colon + 1, ':') : nullptr;      // :<VkResult>, e.g. :-2
            g_fail_code = code ? atoi(code + 1) : 0;
        } else if (!strcmp(argv[i], "TRACE=1")) {
            g_trace = 1;
        }
    }
    setvbuf(stdout, nullptr, _IONBF, 0);
    ImGui::CreateContext();
    ImGuiIO &io = ImGui::GetIO();
    io.IniFilename = nullptr;
    io.DisplaySize = ImVec2(1280, 720);
    io.Fonts->AddFontDefault();
    static VkFormat format = VK_FORMAT_B8G8R8A8_UNORM;
    ImGui_ImplVulkan_InitInfo ii = {};
    ii.ApiVersion = VK_API_VERSION_1_3;
    ii.Instance = as<VkInstance>(1);
    ii.PhysicalDevice = as<VkPhysicalDevice>(2);
    ii.Device = as<VkDevice>(3);
    ii.Queue = as<VkQueue>(4);
    ii.DescriptorPoolSize = 16;
    ii.MinImageCount = 2;
    ii.ImageCount = 4;   // as runtime/ui/menu.cpp
    ii.MSAASamples = VK_SAMPLE_COUNT_1_BIT;
    ii.UseDynamicRendering = true;
    ii.CheckVkResultFn = check_result;
    ii.PipelineRenderingCreateInfo.sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO;
    ii.PipelineRenderingCreateInfo.colorAttachmentCount = 1;
    ii.PipelineRenderingCreateInfo.pColorAttachmentFormats = &format;
    if (!ImGui_ImplVulkan_Init(&ii)) {   // a set-up that failed must be undone, and work when tried again
        printf("init 0\n");
        if (g_fail_at > 0) g_fail_fn.clear();
        g_phase = "init-again";
        if (!ImGui_ImplVulkan_Init(&ii)) {
            printf("init-again 0\n");
            ImGui::DestroyContext();
            for (auto &l : g_live) printf("LEAK %s %#llx\n", kind_name(l.second), (unsigned long long)l.first);
            printf("violations %d\n", g_violations);
            return 0;
        }
        printf("init-again 1\n");
    }
    if (!strcmp(scenario, "fonts")) {
        g_phase = "fonts";
        bool ok = ImGui_ImplVulkan_CreateFontsTexture();
        printf("fonts %d\n", ok ? 1 : 0);
        if (!ok) {
            if (g_fail_at > 0) g_fail_fn.clear();   // video memory came back: the next upload works
            g_phase = "fonts-again";
            ok = ImGui_ImplVulkan_CreateFontsTexture();
            printf("fonts-again %d\n", ok ? 1 : 0);
        }
        g_phase = "frames";
        for (int f = 0; f < 2; f++) frame(f);
    } else if (!strcmp(scenario, "rebuild") || !strcmp(scenario, "rebuild-keep")) {
        // the menu's letters made again (its scale changed) with frames in flight
        int fail_at = g_fail_at;
        std::string fail_fn = g_fail_fn;
        g_fail_fn.clear();   // the failure is for the rebuild: its calls are counted from the start all the same
        g_phase = "fonts";
        printf("fonts %d\n", ImGui_ImplVulkan_CreateFontsTexture() ? 1 : 0);
        g_phase = "frames";
        for (int f = 0; f < 2; f++) frame(f);
        g_fail_fn = fail_fn;
        g_phase = "rebuild";
        bool ok = ImGui_ImplVulkan_CreateFontsTexture();
        printf("rebuild %d\n", ok ? 1 : 0);
        if (!ok && strcmp(scenario, "rebuild-keep")) {
            if (fail_at > 0) g_fail_fn.clear();
            g_phase = "rebuild-again";
            ok = ImGui_ImplVulkan_CreateFontsTexture();
            printf("rebuild-again %d\n", ok ? 1 : 0);
        }
        g_phase = "frames";
        for (int f = 2; f < 4; f++) frame(f);
    } else {
        bool late = !strcmp(scenario, "reserve-late");
        auto reserve = [] {
            const char *phase = g_phase;
            g_phase = "reserve";
            printf("reserve %d\n", ImGui_ImplVulkan_ReserveFrameBuffers(1u << 20, 512u << 10) ? 1 : 0);
            g_phase = phase;
        };
        if (!strcmp(scenario, "reserve")) reserve();
        g_phase = "fonts";
        printf("fonts %d\n", ImGui_ImplVulkan_CreateFontsTexture() ? 1 : 0);
        g_phase = "frames";
        for (int f = 0; f < 6; f++) {
            if (late && f == 2) reserve();
            frame(f);
        }
    }
    g_phase = "shutdown";
    // As the runtime does before the menu's back end goes (gfx_present.c gfx_window_release_vk, vk_device.c destroy_all):
    // a wait that failed with the device still there proves nothing finished, so every object is left to the process's
    // end; a lost device runs nothing any more, so its objects go.
    VkResult idle = vkDeviceWaitIdle(as<VkDevice>(3));
    if (idle != VK_SUCCESS && idle != VK_ERROR_DEVICE_LOST) {
        printf("shutdown kept %d objects (%d)\n", (int)g_live.size(), (int)idle);
    } else {
        ImGui_ImplVulkan_Shutdown();
        ImGui::DestroyContext();
        for (auto &l : g_live) printf("LEAK %s %#llx\n", kind_name(l.second), (unsigned long long)l.first);
    }
    printf("lost %d\n", g_lost ? 1 : 0);
    printf("violations %d\n", g_violations);
    return 0;
}
