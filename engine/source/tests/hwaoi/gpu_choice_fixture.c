// The choice of the graphics card, run on a made-up list of cards: runtime/vk_device.c's own code (device.inc, cut from
// it by test_gpu_choice.py) with the real settings code (cfg.c) and Vulkan calls that answer from the arguments.
//
//   fixture <path of the game's exe> <card>...     card: name|type|memory in MiB|what it lacks, separated by commas
//
// What a card can lack: api (Vulkan 1.3), an extension or a feature by its name, queue (no graphics queue) or window
// (no queue that shows a picture in the window). Prints what the automatic resolution's look before the start finds
// (probe), the card in use (pick), and the in-game menu's list (card, used), after the log's own lines.
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

#include "cfg.h"
#include "host.h"
#include "platform/platform.h"
#include "vk_card.h"

static struct {
    VkInstance instance;
    VkPhysicalDevice phys;
    VkPhysicalDeviceProperties props;
    VkPhysicalDeviceMemoryProperties mem_props;
    uint32_t gfx_family, xfer_family;
    int device_index;
} g_vk;

// ---- the cards of the arguments
static struct { char name[VK_MAX_PHYSICAL_DEVICE_NAME_SIZE], lacks[256]; int type; unsigned mib; } g_card[20];
static int g_n, g_instances;
static char g_exe[1024];

static int lacks(VkPhysicalDevice pd, const char *what) {
    char list[260], key[128];
    snprintf(list, sizeof list, ",%s,", g_card[(uintptr_t)pd - 1].lacks);
    snprintf(key, sizeof key, ",%s,", what);
    return strstr(list, key) != NULL;
}

// ---- the Vulkan calls vk_device.c makes to choose
VKAPI_ATTR VkResult VKAPI_CALL vkCreateInstance(const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *a, VkInstance *out) {
    (void)a;
    if (ci->pApplicationInfo->apiVersion != VK_API_VERSION_1_3) abort();
    g_instances++;
    *out = (VkInstance)(uintptr_t)0x100;
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkDestroyInstance(VkInstance i, const VkAllocationCallbacks *a) { (void)i, (void)a, g_instances--; }
VKAPI_ATTR VkResult VKAPI_CALL vkEnumeratePhysicalDevices(VkInstance i, uint32_t *n, VkPhysicalDevice *pd) {
    (void)i;
    uint32_t max = *n, k = 0;
    for (; k < (uint32_t)g_n && k < max; k++) pd[k] = (VkPhysicalDevice)(uintptr_t)(k + 1);
    *n = k;
    return k < (uint32_t)g_n ? VK_INCOMPLETE : VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceProperties(VkPhysicalDevice pd, VkPhysicalDeviceProperties *p) {
    memset(p, 0, sizeof *p);
    snprintf(p->deviceName, sizeof p->deviceName, "%s", g_card[(uintptr_t)pd - 1].name);
    p->deviceType = (VkPhysicalDeviceType)g_card[(uintptr_t)pd - 1].type;
    p->apiVersion = lacks(pd, "api") ? VK_API_VERSION_1_2 : VK_API_VERSION_1_3;
}
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceMemoryProperties(VkPhysicalDevice pd, VkPhysicalDeviceMemoryProperties *m) {
    memset(m, 0, sizeof *m);
    m->memoryHeapCount = 2;
    m->memoryHeaps[0].size = 64ull << 30;
    m->memoryHeaps[1] = (VkMemoryHeap){(uint64_t)g_card[(uintptr_t)pd - 1].mib << 20, VK_MEMORY_HEAP_DEVICE_LOCAL_BIT};
}
VKAPI_ATTR VkResult VKAPI_CALL vkEnumerateDeviceExtensionProperties(VkPhysicalDevice pd, const char *layer, uint32_t *n,
                                                                    VkExtensionProperties *e) {
    (void)layer;
    static const char *const all[] = {VK_KHR_SWAPCHAIN_EXTENSION_NAME, VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME,
                                      VK_EXT_DEPTH_CLIP_CONTROL_EXTENSION_NAME, VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME};
    uint32_t k = 0;
    for (size_t i = 0; i < sizeof all / sizeof *all; i++) {
        if (lacks(pd, all[i])) continue;
        if (e) snprintf(e[k].extensionName, sizeof e[k].extensionName, "%s", all[i]);
        k++;
    }
    *n = k;
    return VK_SUCCESS;
}
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceFeatures2(VkPhysicalDevice pd, VkPhysicalDeviceFeatures2 *f) {
    if (lacks(pd, "api")) abort();   // Vulkan 1.3's structures are only for a card that has it
#define HAS(s, name) (s)->name = !lacks(pd, #name)
    HAS(&f->features, shaderStorageImageReadWithoutFormat), HAS(&f->features, shaderStorageImageWriteWithoutFormat);
    HAS(&f->features, shaderInt64), HAS(&f->features, samplerAnisotropy), HAS(&f->features, independentBlend);
    HAS(&f->features, geometryShader), HAS(&f->features, textureCompressionBC), HAS(&f->features, drawIndirectFirstInstance);
    for (VkBaseOutStructure *s = f->pNext; s; s = s->pNext) {
        if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES)
            HAS((VkPhysicalDeviceVulkan12Features *)s, timelineSemaphore);
        else if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES) {
            HAS((VkPhysicalDeviceVulkan13Features *)s, dynamicRendering);
            HAS((VkPhysicalDeviceVulkan13Features *)s, synchronization2);
        } else if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DEPTH_CLIP_CONTROL_FEATURES_EXT)
            HAS((VkPhysicalDeviceDepthClipControlFeaturesEXT *)s, depthClipControl);
    }
}
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceQueueFamilyProperties(VkPhysicalDevice pd, uint32_t *n, VkQueueFamilyProperties *q) {
    *n = 2;   // the transfer family first, so the two are told apart
    if (!q) return;
    memset(q, 0, 2 * sizeof *q);
    q[0].queueFlags = VK_QUEUE_TRANSFER_BIT, q[0].queueCount = 1;
    q[1].queueFlags = VK_QUEUE_COMPUTE_BIT | VK_QUEUE_TRANSFER_BIT | (lacks(pd, "queue") ? 0 : VK_QUEUE_GRAPHICS_BIT);
    q[1].queueCount = 1;
}
int gfx_window_vk_presentable(VkInstance inst, VkPhysicalDevice pd, uint32_t family) {
    if (inst != g_vk.instance) abort();   // only the game's own instance has the window's extension
    return family == 1 && !lacks(pd, "window");
}

// ---- the rest of the runtime
void rt_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
}
void rt_fatal(const char *fmt, ...) { printf("FATAL %s\n", fmt); exit(70); }
int plat_exe_path(char *out, size_t n) { return snprintf(out, n, "%s", g_exe) < (int)n; }
uint8_t *plat_file_read(const char *path, uint64_t *size) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    uint8_t *buf = malloc(1 << 16);
    size_t n = fread(buf, 1, (1 << 16) - 1, f);
    fclose(f);
    if (!n) { free(buf); return NULL; }
    buf[n] = 0;
    *size = n;
    return buf;
}
int plat_file_exists(const char *path) { FILE *f = fopen(path, "rb"); if (f) fclose(f); return f != NULL; }
int64_t plat_file_size(const char *path) { (void)path; return -1; }
int plat_file_write_atomic(const char *path, const void *data, size_t n) {
    FILE *f = fopen(path, "wb");
    if (!f) return 0;
    int ok = fwrite(data, 1, n, f) == n;
    return !fclose(f) && ok;
}
void plat_mutex_lock(PlatMutex *m) { (void)m; }
void plat_mutex_unlock(PlatMutex *m) { (void)m; }
void vk_mem_class_log(const VkPhysicalDeviceProperties *p, const VkPhysicalDeviceMemoryProperties *m) { (void)p, (void)m; }

static int has_ext(const VkExtensionProperties *e, uint32_t n, const char *name) {
    for (uint32_t i = 0; i < n; i++) if (!strcmp(e[i].extensionName, name)) return 1;
    return 0;
}
#include "device.inc"

int main(int argc, char **argv) {
    snprintf(g_exe, sizeof g_exe, "%s", argv[1]);
    for (int i = 2; i < argc; i++, g_n++)
        if (sscanf(argv[i], "%255[^|]|%d|%u|%255[^\n]", g_card[g_n].name, &g_card[g_n].type, &g_card[g_n].mib,
                   g_card[g_n].lacks) < 3)
            return 2;
    cfg_init();
    uint64_t mib = 0;
    int discrete = 0, found = vk_probe_memory(&mib, &discrete);
    if (g_instances) return 3;
    printf("probe %d %llu %d\n", found, (unsigned long long)mib, discrete);
    g_vk.instance = (VkInstance)(uintptr_t)0x200;
    if (!pick_device()) { puts("pick none"); return 0; }
    if (g_vk.gfx_family != 1 || g_vk.xfer_family != 0 || strcmp(g_vk.props.deviceName, g_card[g_vk.device_index].name) ||
        g_vk.phys != (VkPhysicalDevice)(uintptr_t)(g_vk.device_index + 1) || g_cards.used != g_vk.device_index)
        return 4;
    printf("pick %d\n", g_vk.device_index);
    mib = 0, found = vk_probe_memory(&mib, &discrete);   // the same question while the game runs: no second instance
    if (g_instances || !found || mib != g_card[g_vk.device_index].mib) return 5;
    char label[CARD_LABEL_MAX];
    for (int i = 0, usable; vk_card_name(i, label, sizeof label, &usable); i++)
        printf("card %d %s%s\n", usable, label, i == vk_card_used() ? " <- used" : "");
    return 0;
}
