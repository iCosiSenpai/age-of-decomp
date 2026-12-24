// Vulkan instance, physical device choice, logical device, VMA, timeline semaphore and the validation messenger.
// Ported from LAS Recomp, runtime/nvn/vulkan/device.c:33-330
// (https://github.com/peiikai/LASRecomp @ da35b83a9611d046a9a681aae668d7085954d37f, MIT, Copyright (c) 2026 Peiikai),
// without SDL. The VMA implementation is runtime/vk_vma.cpp (VMA is C++ only).
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "aod_dlss.h"
#include "cfg.h"
#include "host.h"
#include "memx.h"
#include "vk.h"
#include "vk_card.h"
#include "vk_dlss.h"
#include "vk_ffx.h"
#include "platform/platform.h"

static VkCtx g_vk;
static int g_ready;
static PlatMutex g_lock = PLAT_MUTEX_INIT;
// The features Streamline started for (aod_dlss_init, AOD_SL_*): their extensions go into the instance and the device,
// their queues into the device.
static int g_dlss;

// DLSS (TEMPORAL=dlss or dlaa) and frame generation (FRAME_GEN) need Streamline before the instance exists. Its DLLs
// are in the streamline folder beside the executable (TOTK_DLSS_DIR overrides, vk_dlss_dir), with the player's own
// nvngx_dlss.dll and nvngx_dlssg.dll. A feature that cannot start says why in the log (aod_dlss.cpp).
static void dlss_start(void) {
    int sr = vk_dlss_wanted(), fg = vk_fg_wanted();
    vk_fg_started(fg);   // the menu says so when it was asked for and does not run
    if (!sr && !fg) return;
    char dir[PLAT_PATH_MAX * 2], ngx[PLAT_PATH_MAX * 6];
    if (!vk_dlss_dir(dir, sizeof dir)) return;
    g_dlss = aod_dlss_init(dir, vk_dlss_ngx_dir(ngx, sizeof ngx) ? ngx : NULL, (sr ? AOD_SL_DLSS : 0) | (fg ? AOD_SL_FG : 0),
                           fg);
}

static void dlss_stop(const char *why) {
    if (!g_dlss) return;
    aod_dlss_stop(why);
    g_dlss = 0;
}

static VKAPI_ATTR VkBool32 VKAPI_CALL debug_cb(VkDebugUtilsMessageSeverityFlagBitsEXT sev, VkDebugUtilsMessageTypeFlagsEXT type,
                                               const VkDebugUtilsMessengerCallbackDataEXT *d, void *user) {
    (void)type, (void)user;
    int err = (sev & VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT) != 0;
    if (err) plat_inc32(&g_vk.validation_errors);
    static volatile int32_t logged;
    if (plat_inc32(&logged) <= 500) rt_log("vk validation %s: %s", err ? "error" : "warning", d->pMessage);
    return VK_FALSE;
}

static int has_ext(const VkExtensionProperties *e, uint32_t n, const char *name) {
    for (uint32_t i = 0; i < n; i++) if (!strcmp(e[i].extensionName, name)) return 1;
    return 0;
}

static int instance_ext_present(const char *name) {
    uint32_t n = 0;
    vkEnumerateInstanceExtensionProperties(NULL, &n, NULL);
    VkExtensionProperties *e = calloc(n ? n : 1, sizeof *e);
    vkEnumerateInstanceExtensionProperties(NULL, &n, e);
    int found = has_ext(e, n, name);
    free(e);
    return found;
}

static int layer_present(const char *name) {
    uint32_t n = 0;
    vkEnumerateInstanceLayerProperties(&n, NULL);
    VkLayerProperties *l = calloc(n ? n : 1, sizeof *l);
    vkEnumerateInstanceLayerProperties(&n, l);
    int found = 0;
    for (uint32_t i = 0; i < n; i++) if (!strcmp(l[i].layerName, name)) found = 1;
    free(l);
    return found;
}

// Mesa's drivers (RADV on Linux and the Steam Deck) keep a shader cache of their own beside our pipeline cache, by
// default in ~/.cache and up to 1 GB: about 35 MB in a minute of the title screen. A Deck's /home is small and the game
// usually sits on the SD card, so unless MESA_SHADER_CACHE_DIR names a folder, it goes to mesa-cache beside the exe.
static void mesa_cache_beside_exe(void) {
    char dir[PLAT_PATH_MAX * 2];
    if (plat_getenv("MESA_SHADER_CACHE_DIR", dir, sizeof dir)) return;
    int len = plat_exe_path(dir, sizeof dir - 16);
    char *cut = len ? plat_last_sep(dir) : NULL;
    if (!cut) return;
    strcpy(cut + 1, "mesa-cache");
    plat_setenv("MESA_SHADER_CACHE_DIR", dir);
}

static int create_instance(void) {
    mesa_cache_beside_exe();
    const char *ext[24];
    uint32_t n_ext = (uint32_t)gfx_window_vk_extensions(ext, 7);
    const char *layers[] = {"VK_LAYER_KHRONOS_validation"};
    int validate = cfg_bool("TOTK_VK_VALIDATION");
    if (validate && !layer_present(layers[0])) {
        rt_log("vk: TOTK_VK_VALIDATION set but %s is not installed; continuing without", layers[0]);
        validate = 0;
    }
    if (validate) ext[n_ext++] = VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
    if (vk_hdr_wanted() && instance_ext_present(VK_EXT_SWAPCHAIN_COLOR_SPACE_EXTENSION_NAME)) {   // HDR10 surface formats
        g_vk.has_swapchain_colorspace = 1;
        ext[n_ext++] = VK_EXT_SWAPCHAIN_COLOR_SPACE_EXTENSION_NAME;
    }
    // VK_EXT_full_screen_exclusive (create_device) needs this one. Both only when the setting asks: by default the
    // driver sees what it always saw.
    int no_exclusive = !strcmp(cfg_value("TOTK_EXCLUSIVE_FULLSCREEN"), "off") &&
                       instance_ext_present(VK_KHR_GET_SURFACE_CAPABILITIES_2_EXTENSION_NAME);
    if (no_exclusive) ext[n_ext++] = VK_KHR_GET_SURFACE_CAPABILITIES_2_EXTENSION_NAME;
    g_vk.has_full_screen_exclusive = no_exclusive;   // as far as the instance goes
    dlss_start();
    if (g_dlss) {   // every instance extension DLSS lists must be there, else it stays off
        uint32_t na = 0;
        vkEnumerateInstanceExtensionProperties(NULL, &na, NULL);
        VkExtensionProperties *av = calloc(na ? na : 1, sizeof *av);
        vkEnumerateInstanceExtensionProperties(NULL, &na, av);
        const char *want[12];
        int nw = aod_dlss_instance_extensions(want, 12), add = n_ext;
        for (int i = 0; i < nw && g_dlss; i++) {
            int dup = 0;
            for (int j = 0; j < add; j++) dup |= !strcmp(ext[j], want[i]);
            if (dup) continue;
            if (has_ext(av, na, want[i]) && add < 24) { ext[add++] = want[i]; continue; }
            char why[160];
            snprintf(why, sizeof why, "this PC's Vulkan lacks the instance extension %s", want[i]);
            dlss_stop(why);
        }
        if (g_dlss) n_ext = (uint32_t)add;
        free(av);
    }
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = RT_GAME_TITLE,
                             .pEngineName = RT_GAME_TITLE, .apiVersion = VK_API_VERSION_1_3};
    VkInstanceCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app,
                               .enabledExtensionCount = n_ext, .ppEnabledExtensionNames = ext,
                               .enabledLayerCount = validate ? 1 : 0, .ppEnabledLayerNames = layers};
    rdoc_init();
    VkResult r = vkCreateInstance(&ci, NULL, &g_vk.instance);
    if (r != VK_SUCCESS) { rt_log("vk: vkCreateInstance failed (%d); is a Vulkan 1.3 driver installed?", (int)r); return 0; }
    g_vk.validation = validate;
    if (validate) {
        PFN_vkCreateDebugUtilsMessengerEXT f =
            (PFN_vkCreateDebugUtilsMessengerEXT)vkGetInstanceProcAddr(g_vk.instance, "vkCreateDebugUtilsMessengerEXT");
        VkDebugUtilsMessengerCreateInfoEXT mi = {
            .sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT,
            .messageSeverity = VK_DEBUG_UTILS_MESSAGE_SEVERITY_WARNING_BIT_EXT | VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT,
            .messageType = VK_DEBUG_UTILS_MESSAGE_TYPE_GENERAL_BIT_EXT | VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT |
                           VK_DEBUG_UTILS_MESSAGE_TYPE_PERFORMANCE_BIT_EXT,
            .pfnUserCallback = debug_cb};
        if (!f || f(g_vk.instance, &mi, NULL, &g_vk.messenger) != VK_SUCCESS) {
            rt_log("vk: validation requested but the error-reporting messenger could not be created");
            return 0;
        }
        rt_log("vk: validation layer and error reporting enabled");
    }
    return 1;
}

static const char *const k_required_ext[] = {
    VK_KHR_SWAPCHAIN_EXTENSION_NAME, VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME, VK_EXT_DEPTH_CLIP_CONTROL_EXTENSION_NAME,
    VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME};

// Name of the first missing required extension, or NULL.
static const char *missing_required(VkPhysicalDevice pd) {
    uint32_t n = 0;
    vkEnumerateDeviceExtensionProperties(pd, NULL, &n, NULL);
    VkExtensionProperties *e = calloc(n ? n : 1, sizeof *e);
    vkEnumerateDeviceExtensionProperties(pd, NULL, &n, e);
    const char *miss = NULL;
    for (size_t i = 0; i < sizeof k_required_ext / sizeof *k_required_ext && !miss; i++)
        if (!has_ext(e, n, k_required_ext[i])) miss = k_required_ext[i];
    free(e);
    return miss;
}

// Name of the first feature the game needs that the driver does not report, or NULL. create_device's chain enables what
// the driver has, so a card is asked for them here, before the choice.
static const char *missing_feature(const VkPhysicalDeviceFeatures *h, const VkPhysicalDeviceVulkan12Features *f12,
                                   const VkPhysicalDeviceVulkan13Features *f13,
                                   const VkPhysicalDeviceDepthClipControlFeaturesEXT *clip) {
    if (!f12->timelineSemaphore) return "timelineSemaphore";
    if (!f13->dynamicRendering) return "dynamicRendering";
    if (!f13->synchronization2) return "synchronization2";
    // HWAoI's formatted surface loads use Unknown-format OpImageRead. Their
    // declared SPIR-V capability needs the matching enabled Vulkan feature.
    if (!h->shaderStorageImageReadWithoutFormat) return "shaderStorageImageReadWithoutFormat";
    if (!h->shaderStorageImageWriteWithoutFormat) return "shaderStorageImageWriteWithoutFormat";
    if (!clip->depthClipControl) return "depthClipControl";
    if (!h->shaderInt64) return "shaderInt64";
    if (!h->samplerAnisotropy) return "samplerAnisotropy";
    if (!h->independentBlend) return "independentBlend";
    if (!h->geometryShader) return "geometryShader";
    if (!h->textureCompressionBC) return "textureCompressionBC";
    // Indirect arguments are GPU-authored and may carry a nonzero firstInstance.
    // The supported core feature chain is passed through to vkCreateDevice.
    if (!h->drawIndirectFirstInstance) return "drawIndirectFirstInstance";
    return NULL;
}

// Graphics+compute family that can present to the window (window 0: any, for an instance without the window's extension).
static uint32_t find_gfx_family(VkInstance inst, VkPhysicalDevice pd, const VkQueueFamilyProperties *qp, uint32_t nq,
                                int window) {
    for (uint32_t i = 0; i < nq; i++)
        if ((qp[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) && (qp[i].queueFlags & VK_QUEUE_COMPUTE_BIT) &&
            (!window || gfx_window_vk_presentable(inst, pd, i)))
            return i;
    return UINT32_MAX;
}

// ---- the graphics cards and the one that runs the game (vk_card.h: the choice itself)
#define MAX_CARDS 16
typedef struct {
    int n, used;                         // used: the card in use, -1 none
    VkPhysicalDevice pd[MAX_CARDS];
    VkPhysicalDeviceProperties props[MAX_CARDS];
    char missing[MAX_CARDS][96];
    VkCard card[MAX_CARDS];              // name and missing point into the two above
} CardList;
static CardList g_cards = {.used = -1};  // as pick_device listed them: the in-game menu shows them (vk_card_name)

// What the game needs and the card lacks, in words for the log; 0 when it can run the game.
static int card_lacks(VkInstance inst, VkPhysicalDevice pd, const VkPhysicalDeviceProperties *p, int window, char *out,
                      size_t size) {
    if (p->apiVersion < VK_API_VERSION_1_3) {
        snprintf(out, size, "Vulkan 1.3");
        return 1;
    }
    const char *miss = missing_required(pd);
    if (miss) {
        snprintf(out, size, "the extension %s", miss);
        return 1;
    }
    VkPhysicalDeviceDepthClipControlFeaturesEXT clip = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DEPTH_CLIP_CONTROL_FEATURES_EXT};
    VkPhysicalDeviceVulkan13Features f13 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .pNext = &clip};
    VkPhysicalDeviceVulkan12Features f12 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, .pNext = &f13};
    VkPhysicalDeviceFeatures2 f2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &f12};
    vkGetPhysicalDeviceFeatures2(pd, &f2);
    miss = missing_feature(&f2.features, &f12, &f13, &clip);
    if (miss) {
        snprintf(out, size, "the feature %s", miss);
        return 1;
    }
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nq, NULL);
    VkQueueFamilyProperties *qp = calloc(nq ? nq : 1, sizeof *qp);
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nq, qp);
    uint32_t fam = find_gfx_family(inst, pd, qp, nq, window);
    free(qp);
    if (fam != UINT32_MAX) return 0;
    snprintf(out, size, "a queue for graphics, compute and the window");
    return 1;
}

static void list_cards(VkInstance inst, int window, CardList *l) {
    uint32_t n = MAX_CARDS;
    VkResult r = vkEnumeratePhysicalDevices(inst, &n, l->pd);
    l->n = r == VK_SUCCESS || r == VK_INCOMPLETE ? (int)n : 0;   // VK_INCOMPLETE: the first MAX_CARDS
    l->used = -1;
    for (int i = 0; i < l->n; i++) {
        VkPhysicalDeviceProperties *p = &l->props[i];
        vkGetPhysicalDeviceProperties(l->pd[i], p);
        int lacks = card_lacks(inst, l->pd[i], p, window, l->missing[i], sizeof l->missing[i]);
        l->card[i] = (VkCard){.name = p->deviceName, .missing = lacks ? l->missing[i] : NULL,
                              .rank = p->deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ? 3
                                    : p->deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU ? 2 : 1};
    }
}

// The card the settings ask for (vk_card.h card_wanted), by its name or by the number versions up to 0.4.3 saved. A
// number the environment gives (a developer's test) wins over a name from the settings file. CARD_UNSURE: the number is
// the settings file's and stands for another card in the launcher's list (AOD_GPU_NUMBER_NAME, set by its game.rs): either
// may have saved it, so it says nothing, and Automatic decides.
enum { CARD_UNSURE = -3 };
static int cards_wanted(const CardList *l, const char **name, const char **number) {
    *name = cfg_get("TOTK_GPU_NAME"), *number = cfg_get("TOTK_GPU_INDEX");
    int env = cfg_from_env("TOTK_GPU_INDEX");
    if (env && !cfg_from_env("TOTK_GPU_NAME")) *name = NULL;
    int wanted = card_wanted(l->card, l->n, *name, *number);
    if (wanted >= 0 && !env && !(*name && **name)) {
        const char *launcher = getenv("AOD_GPU_NUMBER_NAME");
        char label[CARD_LABEL_MAX];
        card_label(l->card, wanted, label, sizeof label);
        if (launcher && *launcher && strcasecmp(launcher, label)) return CARD_UNSURE;
    }
    return wanted;
}

// The device-local memory of the card the game uses, for the automatic game resolution (resolution.c). Once the device
// exists it is that card's, read from what pick_device queried. Before it (the start), the card the runtime would take,
// by pick_device's own choice, through a short-lived instance without extensions (so whether a card can show its
// picture in the window is not asked). Never that instance beside the game's device: the in-game menu asks while the
// game runs (its Display page names what Automatic picks), and a second instance made and destroyed on the present
// thread then ended the game inside AMD's driver, amdvlk64.dll on 'vk present' right after "menu: open" (GitHub #71),
// after a 1.4 s stall. 0 when no card can run the game.
int vk_probe_memory(uint64_t *mib, int *discrete) {
    VkPhysicalDeviceMemoryProperties m = g_vk.mem_props;
    if (g_vk.phys && m.memoryHeapCount) *discrete = g_vk.props.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU;
    else {
        VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = RT_GAME_TITLE,
                                 .apiVersion = VK_API_VERSION_1_3};
        VkInstanceCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
        VkInstance inst;
        if (vkCreateInstance(&ci, NULL, &inst) != VK_SUCCESS) return 0;
        CardList *l = calloc(1, sizeof *l);
        list_cards(inst, 0, l);
        const char *name, *number;
        int pick = card_pick(l->card, l->n, cards_wanted(l, &name, &number));
        if (pick >= 0) {
            vkGetPhysicalDeviceMemoryProperties(l->pd[pick], &m);
            *discrete = l->card[pick].rank == 3;
        }
        free(l);
        vkDestroyInstance(inst, NULL);
        if (pick < 0) return 0;
    }
    uint64_t local = 0;
    for (uint32_t h = 0; h < m.memoryHeapCount; h++)
        if ((m.memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT) && m.memoryHeaps[h].size > local)
            local = m.memoryHeaps[h].size;
    *mib = local >> 20;
    return 1;
}

// A number in the settings file becomes the name of the card it stands for here: the launcher and the next start then
// speak of the same card, whatever order theirs is (vk_card.h). A number that stands for a card that cannot run the
// game was never a choice the player played with, and one that is not sure says nothing: it goes, which is Automatic.
static void card_number_to_name(int wanted) {
    static const char *const number[] = {"GPU_INDEX"};
    char label[CARD_LABEL_MAX] = "";
    if (wanted >= 0 && !g_cards.card[wanted].missing) {
        card_label(g_cards.card, wanted, label, sizeof label);
        cfg_set("TOTK_GPU_NAME", label);
    }
    cfg_reset(number, 1);
    rt_log("vk: the settings gave the graphics card by its number, which is no longer used: now %s%s%s",
           *label ? "gpu_name = " : "automatic", label, cfg_save() ? "" : " (the settings file could not be written)");
}

// The card that runs the game: the chosen one (GPU_NAME; GPU_INDEX from an older version) when it has Vulkan 1.3, the
// required extensions and features and a graphics+present queue, else the best one that has them, a dedicated card
// before an integrated one. Until 0.4.3 the features were asked for after the choice, and a card without one of them,
// or a choice that fitted no card, ended the start.
static int pick_device(void) {
    list_cards(g_vk.instance, 1, &g_cards);
    if (!g_cards.n) { rt_log("vk: no Vulkan device"); return 0; }
    for (int i = 0; i < g_cards.n; i++) {
        const VkPhysicalDeviceProperties *p = &g_cards.props[i];
        rt_log("vk: gpu %d: %s (type %d, api %u.%u.%u)", i, p->deviceName, (int)p->deviceType,
               VK_API_VERSION_MAJOR(p->apiVersion), VK_API_VERSION_MINOR(p->apiVersion), VK_API_VERSION_PATCH(p->apiVersion));
        if (g_cards.card[i].missing) rt_log("vk: gpu %d cannot run the game: it lacks %s", i, g_cards.card[i].missing);
    }
    const char *name, *number;
    int wanted = cards_wanted(&g_cards, &name, &number), pick = card_pick(g_cards.card, g_cards.n, wanted);
    if (pick < 0) { rt_log("vk: no graphics card here can run the game (see above)"); return 0; }
    int by_name = name && *name;
    char asked[CARD_LABEL_MAX + 16];
    snprintf(asked, sizeof asked, "%s = %s", by_name ? "gpu_name" : "gpu_index", by_name ? name : number ? number : "");
    if (wanted == CARD_GONE)
        rt_log("vk: the chosen graphics card (%s) is not among these: going on with the best of them", asked);
    else if (wanted >= 0 && pick != wanted)
        rt_log("vk: the chosen graphics card, %s (%s), cannot run the game: going on with the best one that can",
               g_cards.card[wanted].name, asked);
    else if (wanted == CARD_UNSURE)
        rt_log("vk: the chosen graphics card (%s) is another one in the launcher's list, %s: going on with the best of these",
               asked, getenv("AOD_GPU_NUMBER_NAME"));
    g_cards.used = pick;
    g_vk.phys = g_cards.pd[pick];
    g_vk.device_index = pick;
    g_vk.props = g_cards.props[pick];
    vkGetPhysicalDeviceMemoryProperties(g_vk.phys, &g_vk.mem_props);
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(g_vk.phys, &nq, NULL);
    VkQueueFamilyProperties *qp = calloc(nq ? nq : 1, sizeof *qp);
    vkGetPhysicalDeviceQueueFamilyProperties(g_vk.phys, &nq, qp);
    g_vk.gfx_family = find_gfx_family(g_vk.instance, g_vk.phys, qp, nq, 1);
    g_vk.xfer_family = g_vk.gfx_family;
    for (uint32_t i = 0; i < nq; i++)   // a family that does transfer only (async DMA engine)
        if ((qp[i].queueFlags & VK_QUEUE_TRANSFER_BIT) && !(qp[i].queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT))) {
            g_vk.xfer_family = i;
            break;
        }
    free(qp);
    rt_log("vk: using gpu %d: %s (%s)", pick, g_vk.props.deviceName, pick == wanted ? asked : "automatic");
    if ((wanted >= 0 || wanted == CARD_UNSURE) && !by_name && !cfg_from_env("TOTK_GPU_INDEX")) card_number_to_name(wanted);
    vk_mem_class_log(&g_vk.props, &g_vk.mem_props);
    return 1;
}

// The cards of the start, for the in-game menu's row.
int vk_card_name(int i, char *out, size_t size, int *usable) {
    if (i < 0 || i >= g_cards.n) return 0;
    card_label(g_cards.card, i, out, size);
    *usable = !g_cards.card[i].missing;
    return 1;
}
int vk_card_used(void) { return g_cards.used; }

typedef struct {
    VkPhysicalDeviceFeatures2 f2;
    VkPhysicalDeviceVulkan11Features f11;
    VkPhysicalDeviceVulkan12Features f12;
    VkPhysicalDeviceVulkan13Features f13;
    VkPhysicalDeviceDepthClipControlFeaturesEXT clip;
    VkPhysicalDeviceCustomBorderColorFeaturesEXT cbc;
    VkPhysicalDeviceExtendedDynamicStateFeaturesEXT eds;
    VkPhysicalDeviceExtendedDynamicState2FeaturesEXT eds2;
    VkPhysicalDeviceExtendedDynamicState3FeaturesEXT eds3;
    VkPhysicalDeviceVertexInputDynamicStateFeaturesEXT vids;
    VkPhysicalDeviceConditionalRenderingFeaturesEXT cond;
    VkPhysicalDeviceTransformFeedbackFeaturesEXT xfb;
    VkPhysicalDeviceProvokingVertexFeaturesEXT pv;
    VkPhysicalDeviceRobustness2FeaturesEXT rob2;
    VkPhysicalDeviceFaultFeaturesEXT fault;
    VkPhysicalDeviceFragmentShaderInterlockFeaturesEXT fsi;
    VkPhysicalDeviceShaderMaximalReconvergenceFeaturesKHR mrc;   // CS_TEST_MODE=reconverge only (GitHub #64)
    VkPhysicalDeviceGraphicsPipelineLibraryFeaturesEXT gpl;
    VkPhysicalDeviceAttachmentFeedbackLoopLayoutFeaturesEXT fbl;
    VkPhysicalDeviceDynamicRenderingLocalReadFeaturesKHR lr;
    VkPhysicalDeviceCooperativeMatrixFeaturesKHR coop;   // FSR 4 (vk_ffx.c)
    VkPhysicalDeviceDescriptorBufferFeaturesEXT dbuf;    // fsr4-vk keeps its descriptors in descriptor buffers (vk_ffx.c)
    VkPhysicalDeviceOpticalFlowFeaturesNV flow;          // DLSS frame generation's optical flow queue (aod_dlss.cpp)
    VkPhysicalDevicePresentIdFeaturesKHR present_id;     // ... and what Reflex's VK_NV_low_latency2 depends on
#ifdef VK_EXT_SHADER_FLOAT8_EXTENSION_NAME
    VkPhysicalDeviceShaderFloat8FeaturesEXT f8;          // FSR 4 (vk_ffx.c)
#endif
} FeatureChain;

// TOTK_ALLOC_REFUSE=<MiB>@<frame> (a test switch): from that frame on every allocation is refused while more than that
// much is allocated, the smallest ones too, as an RX 6750 XT's driver did (GitHub #71). Imports of guest memory do not
// pass here.
static PlatMutex test_lock = PLAT_MUTEX_INIT;
static struct { VkDeviceMemory m; VkDeviceSize n; } *test_mem;   // test_lock
static int test_n, test_cap;
static uint64_t test_total, test_refused;

static VKAPI_ATTR VkResult VKAPI_CALL test_allocate(VkDevice d, const VkMemoryAllocateInfo *ai, const VkAllocationCallbacks *cb,
                                                    VkDeviceMemory *m) {
    plat_mutex_lock(&test_lock);
    VkResult r = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    if (test_total > vk_mem_test_limit("TOTK_ALLOC_REFUSE")) {
        if (!test_refused++) rt_log("vk: TOTK_ALLOC_REFUSE: allocations are refused from now on, with %.0f MiB allocated",
                                    test_total / 1048576.0);
    } else if ((r = vkAllocateMemory(d, ai, cb, m)) == VK_SUCCESS) {
        if (test_n == test_cap) {
            test_cap = test_cap ? test_cap * 2 : 256;
            test_mem = realloc(test_mem, (size_t)test_cap * sizeof *test_mem);
            if (!test_mem) rt_fatal("vk: out of memory (TOTK_ALLOC_REFUSE)");
        }
        test_mem[test_n].m = *m, test_mem[test_n++].n = ai->allocationSize;
        test_total += ai->allocationSize;
    }
    plat_mutex_unlock(&test_lock);
    return r;
}

static VKAPI_ATTR void VKAPI_CALL test_free(VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *cb) {
    plat_mutex_lock(&test_lock);
    for (int i = 0; i < test_n; i++)
        if (test_mem[i].m == m) { test_total -= test_mem[i].n, test_mem[i] = test_mem[--test_n]; break; }
    plat_mutex_unlock(&test_lock);
    vkFreeMemory(d, m, cb);
}

static int create_device(void) {
    uint32_t ne = 0;
    vkEnumerateDeviceExtensionProperties(g_vk.phys, NULL, &ne, NULL);
    VkExtensionProperties *ep = calloc(ne ? ne : 1, sizeof *ep);
    vkEnumerateDeviceExtensionProperties(g_vk.phys, NULL, &ne, ep);
    const char *ext[64];
    uint32_t n_ext = 0;
    for (size_t i = 0; i < sizeof k_required_ext / sizeof *k_required_ext; i++) ext[n_ext++] = k_required_ext[i];

    FeatureChain *c = calloc(1, sizeof *c);
    void **tail = &c->f2.pNext;
#define CHAIN(member, stype) do { c->member.sType = stype; *tail = &c->member; tail = &c->member.pNext; } while (0)
    c->f2.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    CHAIN(f11, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES);
    CHAIN(f12, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES);
    CHAIN(f13, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES);
    CHAIN(clip, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DEPTH_CLIP_CONTROL_FEATURES_EXT);
#define OPTIONAL_EXT(flag, name, member, stype) do { \
        if (has_ext(ep, ne, name)) { g_vk.flag = 1; ext[n_ext++] = name; CHAIN(member, stype); } } while (0)
    OPTIONAL_EXT(has_custom_border_color, VK_EXT_CUSTOM_BORDER_COLOR_EXTENSION_NAME, cbc, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_CUSTOM_BORDER_COLOR_FEATURES_EXT);
    OPTIONAL_EXT(has_eds, VK_EXT_EXTENDED_DYNAMIC_STATE_EXTENSION_NAME, eds, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_FEATURES_EXT);
    OPTIONAL_EXT(has_eds2, VK_EXT_EXTENDED_DYNAMIC_STATE_2_EXTENSION_NAME, eds2, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_2_FEATURES_EXT);
    OPTIONAL_EXT(has_eds3, VK_EXT_EXTENDED_DYNAMIC_STATE_3_EXTENSION_NAME, eds3, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_3_FEATURES_EXT);
    OPTIONAL_EXT(has_vertex_input_dynamic_state, VK_EXT_VERTEX_INPUT_DYNAMIC_STATE_EXTENSION_NAME, vids, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VERTEX_INPUT_DYNAMIC_STATE_FEATURES_EXT);
    OPTIONAL_EXT(has_conditional_rendering, VK_EXT_CONDITIONAL_RENDERING_EXTENSION_NAME, cond, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_CONDITIONAL_RENDERING_FEATURES_EXT);
    OPTIONAL_EXT(has_transform_feedback, VK_EXT_TRANSFORM_FEEDBACK_EXTENSION_NAME, xfb, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_TRANSFORM_FEEDBACK_FEATURES_EXT);
    OPTIONAL_EXT(has_provoking_vertex, VK_EXT_PROVOKING_VERTEX_EXTENSION_NAME, pv, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROVOKING_VERTEX_FEATURES_EXT);
    OPTIONAL_EXT(has_robustness2, VK_EXT_ROBUSTNESS_2_EXTENSION_NAME, rob2, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ROBUSTNESS_2_FEATURES_EXT);
    OPTIONAL_EXT(has_device_fault, VK_EXT_DEVICE_FAULT_EXTENSION_NAME, fault, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FAULT_FEATURES_EXT);
    // Ryujinx's SPIR-V declares fragment shader interlock whenever the host reports it (vk_pipeline.c spirv_fixup).
    OPTIONAL_EXT(has_fragment_shader_interlock, VK_EXT_FRAGMENT_SHADER_INTERLOCK_EXTENSION_NAME, fsi,
                 VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FRAGMENT_SHADER_INTERLOCK_FEATURES_EXT);
    // GitHub #64's test switch CS_TEST_MODE=reconverge (vk_pipeline.c vk_pipeline_compute_test): only then, so no other
    // run gets a device with one more extension.
    const char *cs_test = cfg_get("TOTK_CS_TEST"), *cs_mode = cfg_get("TOTK_CS_TEST_MODE");
    if (cs_test && *cs_test && cs_mode && strstr(cs_mode, "reconverge"))
        OPTIONAL_EXT(has_maximal_reconvergence, VK_KHR_SHADER_MAXIMAL_RECONVERGENCE_EXTENSION_NAME, mrc,
                     VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_MAXIMAL_RECONVERGENCE_FEATURES_KHR);
    // Feedback loops (vk.h VkCtx.feedback): the layout, and barriers inside dynamic rendering
    int has_fbl = 0, has_lr = 0;
    if (has_ext(ep, ne, VK_EXT_ATTACHMENT_FEEDBACK_LOOP_LAYOUT_EXTENSION_NAME) &&
        has_ext(ep, ne, VK_KHR_DYNAMIC_RENDERING_LOCAL_READ_EXTENSION_NAME)) {
        has_fbl = has_lr = 1;
        ext[n_ext++] = VK_EXT_ATTACHMENT_FEEDBACK_LOOP_LAYOUT_EXTENSION_NAME;
        ext[n_ext++] = VK_KHR_DYNAMIC_RENDERING_LOCAL_READ_EXTENSION_NAME;
        CHAIN(fbl, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ATTACHMENT_FEEDBACK_LOOP_LAYOUT_FEATURES_EXT);
        CHAIN(lr, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DYNAMIC_RENDERING_LOCAL_READ_FEATURES_KHR);
    }
    // FSR's shader extensions (HWAOI_TEMPORAL=fsr, vk_ffx_device_exts) with their features, as far as the driver reports
    // them; the slots after them stay for the ones below
    vk_ffx_device_exts(ep, ne, ext, &n_ext, 32);
    for (uint32_t i = 0; i < n_ext; i++) {
        if (!strcmp(ext[i], VK_KHR_COOPERATIVE_MATRIX_EXTENSION_NAME))
            CHAIN(coop, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_COOPERATIVE_MATRIX_FEATURES_KHR);
        else if (!strcmp(ext[i], VK_EXT_DESCRIPTOR_BUFFER_EXTENSION_NAME))
            CHAIN(dbuf, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_BUFFER_FEATURES_EXT);
#ifdef VK_EXT_SHADER_FLOAT8_EXTENSION_NAME
        else if (!strcmp(ext[i], VK_EXT_SHADER_FLOAT8_EXTENSION_NAME))
            CHAIN(f8, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_FLOAT8_FEATURES_EXT);
#endif
    }
    if (has_ext(ep, ne, VK_EXT_MEMORY_BUDGET_EXTENSION_NAME)) { g_vk.has_memory_budget = 1; ext[n_ext++] = VK_EXT_MEMORY_BUDGET_EXTENSION_NAME; }
    if (vk_hdr_wanted() && has_ext(ep, ne, VK_EXT_HDR_METADATA_EXTENSION_NAME)) {   // the display's peak (vk_hdr_metadata)
        g_vk.has_hdr_metadata = 1;
        ext[n_ext++] = VK_EXT_HDR_METADATA_EXTENSION_NAME;
    }
    // its name is in vulkan_win32.h
    if (g_vk.has_full_screen_exclusive && !has_ext(ep, ne, "VK_EXT_full_screen_exclusive")) g_vk.has_full_screen_exclusive = 0;
    if (g_vk.has_full_screen_exclusive) ext[n_ext++] = "VK_EXT_full_screen_exclusive";
    // GPU breadcrumbs for a lost device (vk_crumbs.c): AMD's drivers and RADV report it.
    if (has_ext(ep, ne, VK_AMD_BUFFER_MARKER_EXTENSION_NAME)) { g_vk.has_buffer_marker = 1; ext[n_ext++] = VK_AMD_BUFFER_MARKER_EXTENSION_NAME; }
    // Streamline (DLSS, frame generation): the device extensions its features list, except buffer device address
    // (Vulkan 1.2's bufferDeviceAddress feature of the chain stands for it; VK_EXT_buffer_device_address may not be
    // enabled with that feature). A missing one turns Streamline off. Before the pipeline library pair, which has to
    // stay last.
    uint32_t sl_gfx = 0, sl_compute = 0, sl_flow = 0;   // the queues Streamline's features take for themselves
    int flow_family = -1;                               // the family of its optical flow queue, when it gets one
    if (g_dlss) {
        const char *want[24];
        int nw = aod_dlss_device_extensions(want, 24);
        uint32_t add = n_ext;
        for (int i = 0; i < nw && g_dlss; i++) {
            if (!strcmp(want[i], VK_EXT_BUFFER_DEVICE_ADDRESS_EXTENSION_NAME) ||
                !strcmp(want[i], VK_KHR_BUFFER_DEVICE_ADDRESS_EXTENSION_NAME))
                continue;
            int dup = 0;
            for (uint32_t j = 0; j < add; j++) dup |= !strcmp(ext[j], want[i]);
            if (dup) continue;
            if (has_ext(ep, ne, want[i]) && add < 58) { ext[add++] = want[i]; continue; }
            char why[160];   // frame generation's on a card that is not NVIDIA's, or older than the RTX 40 series
            snprintf(why, sizeof why, "the graphics card in use lacks %s", want[i]);
            dlss_stop(why);
        }
        if (g_dlss) n_ext = add;
        // Reflex's VK_NV_low_latency2 depends on VK_KHR_present_id, which Streamline's list leaves out
        int ll2 = 0, pid = 0;
        for (uint32_t j = 0; j < n_ext; j++)
            ll2 |= !strcmp(ext[j], VK_NV_LOW_LATENCY_2_EXTENSION_NAME), pid |= !strcmp(ext[j], VK_KHR_PRESENT_ID_EXTENSION_NAME);
        if (g_dlss && ll2 && !pid && has_ext(ep, ne, VK_KHR_PRESENT_ID_EXTENSION_NAME)) {
            ext[n_ext++] = VK_KHR_PRESENT_ID_EXTENSION_NAME;
            CHAIN(present_id, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_ID_FEATURES_KHR);
        }
    }
    if (g_dlss) {
        // Frame generation presents from queues of its own, which follow ours in the graphics family, and measures the
        // motion between two frames on an optical flow queue: the first queue of the first family that has the
        // optical flow bit, when that is not a family of ours (the SDK's ProgrammingGuideManualHooking.md, 5.2.1).
        aod_dlss_queues(&sl_gfx, &sl_compute, &sl_flow);
        uint32_t nq = 0;
        vkGetPhysicalDeviceQueueFamilyProperties(g_vk.phys, &nq, NULL);
        VkQueueFamilyProperties *qp = calloc(nq ? nq : 1, sizeof *qp);
        vkGetPhysicalDeviceQueueFamilyProperties(g_vk.phys, &nq, qp);
        if (qp[g_vk.gfx_family].queueCount < 1 + sl_gfx + sl_compute) {
            rt_log("vk: the graphics queue family has %u queues, Streamline needs %u beside ours",
                   qp[g_vk.gfx_family].queueCount, sl_gfx + sl_compute);
            dlss_stop("the graphics card has too few queues");
            sl_gfx = sl_compute = sl_flow = 0;
        }
        for (uint32_t i = 0; i < nq && sl_flow && flow_family < 0; i++)
            if (qp[i].queueFlags & VK_QUEUE_OPTICAL_FLOW_BIT_NV) {
                if (i != g_vk.gfx_family && i != g_vk.xfer_family && has_ext(ep, ne, VK_NV_OPTICAL_FLOW_EXTENSION_NAME))
                    flow_family = (int)i;
                break;   // only the first such family will do
            }
        free(qp);
        if (flow_family >= 0) {
            int dup = 0;
            for (uint32_t j = 0; j < n_ext; j++) dup |= !strcmp(ext[j], VK_NV_OPTICAL_FLOW_EXTENSION_NAME);
            if (!dup) ext[n_ext++] = VK_NV_OPTICAL_FLOW_EXTENSION_NAME;
            CHAIN(flow, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_OPTICAL_FLOW_FEATURES_NV);
        }
    }
    // Graphics pipeline library: chained last so it can be dropped again when vk_caps_gpl declines it.
    void **gpl_link = NULL;
    if (has_ext(ep, ne, VK_KHR_PIPELINE_LIBRARY_EXTENSION_NAME) && has_ext(ep, ne, VK_EXT_GRAPHICS_PIPELINE_LIBRARY_EXTENSION_NAME)) {
        ext[n_ext++] = VK_KHR_PIPELINE_LIBRARY_EXTENSION_NAME;
        ext[n_ext++] = VK_EXT_GRAPHICS_PIPELINE_LIBRARY_EXTENSION_NAME;
        gpl_link = tail;
        CHAIN(gpl, VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_GRAPHICS_PIPELINE_LIBRARY_FEATURES_EXT);
    }
    free(ep);

    // The driver fills the chain with what it supports; the same chain then enables all of it (robustBufferAccess
    // stays on: guest shaders index constant buffers freely and out-of-range reads must stay harmless).
    vkGetPhysicalDeviceFeatures2(g_vk.phys, &c->f2);
    vk_caps_driver(g_vk.phys);
    vk_caps_features(&c->f2.features);
    if (gpl_link) {
        VkPhysicalDeviceGraphicsPipelineLibraryPropertiesEXT gp = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_GRAPHICS_PIPELINE_LIBRARY_PROPERTIES_EXT};
        VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &gp};
        vkGetPhysicalDeviceProperties2(g_vk.phys, &p2);
        if (!vk_caps_gpl(&c->gpl, &gp)) { *gpl_link = NULL; n_ext -= 2; }
    }
    const VkPhysicalDeviceFeatures *h = &c->f2.features;
    const char *miss = missing_feature(h, &c->f12, &c->f13, &c->clip);   // pick_device asked: none of them, as the driver said then
    if (miss) { rt_log("vk: required feature missing on %s: %s", g_vk.props.deviceName, miss); free(c); return 0; }
    if (!c->fault.deviceFault) g_vk.has_device_fault = 0;   // vkGetDeviceFaultInfoEXT needs the feature, not just the extension
    g_vk.has_buffer_device_address = c->f12.bufferDeviceAddress;
    g_vk.has_astc_ldr = h->textureCompressionASTC_LDR;
    // Required by Vulkan 1.3 and enabled with the rest of the supported chain: the translator makes KIL a demote to a
    // helper invocation, as the hardware runs it (translator patch 0005, GitHub #55).
    g_vk.has_demote = c->f13.shaderDemoteToHelperInvocation;
    {
        const char *e = cfg_get("TOTK_FEEDBACK");
        int layout_ok = has_fbl && has_lr && c->fbl.attachmentFeedbackLoopLayout && c->lr.dynamicRenderingLocalRead;
        g_vk.feedback = e && !strcmp(e, "0") ? VK_FEEDBACK_OFF
                      : layout_ok && !(e && !strcmp(e, "restart")) ? VK_FEEDBACK_LAYOUT : VK_FEEDBACK_RESTART;
        rt_log("vk: feedback loops: %s (attachmentFeedbackLoopLayout %d, dynamicRenderingLocalRead %d)",
               g_vk.feedback == VK_FEEDBACK_LAYOUT ? "feedback layout + by-region barrier"
               : g_vk.feedback == VK_FEEDBACK_RESTART ? "pass restart + full barrier" : "off (TOTK_FEEDBACK=0)",
               has_fbl && c->fbl.attachmentFeedbackLoopLayout, has_lr && c->lr.dynamicRenderingLocalRead);
    }

    if (flow_family >= 0 && !c->flow.opticalFlow) flow_family = -1;   // the extension without its feature: no queue
    // Ours is the first queue of the graphics family; Streamline's own (frame generation's, none for DLSS) follow it.
    float prio[16] = {1.0f};   // the rest 0, as Streamline gives its own queues
    if (1 + sl_gfx + sl_compute > 16) sl_gfx = sl_compute = 0, dlss_stop("Streamline asks for more than 15 queues");
    VkDeviceQueueCreateInfo qi[3] = {
        {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = g_vk.gfx_family,
         .queueCount = 1 + (g_dlss ? sl_gfx + sl_compute : 0), .pQueuePriorities = prio}};
    uint32_t nqi = 1;
    if (g_vk.xfer_family != g_vk.gfx_family)
        qi[nqi++] = (VkDeviceQueueCreateInfo){.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                              .queueFamilyIndex = g_vk.xfer_family, .queueCount = 1, .pQueuePriorities = prio};
    if (g_dlss && flow_family >= 0)
        qi[nqi++] = (VkDeviceQueueCreateInfo){.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                              .queueFamilyIndex = (uint32_t)flow_family, .queueCount = 1,
                                              .pQueuePriorities = prio + 1};
    VkDeviceCreateInfo di = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &c->f2, .queueCreateInfoCount = nqi,
                             .pQueueCreateInfos = qi, .enabledExtensionCount = n_ext, .ppEnabledExtensionNames = ext};
    VkResult r = vkCreateDevice(g_vk.phys, &di, NULL, &g_vk.device);
    free(c);
    if (r != VK_SUCCESS) { rt_log("vk: vkCreateDevice failed (%d)", (int)r); return 0; }
    vkGetDeviceQueue(g_vk.device, g_vk.gfx_family, 0, &g_vk.gfx_queue);
    if (g_vk.xfer_family != g_vk.gfx_family) vkGetDeviceQueue(g_vk.device, g_vk.xfer_family, 0, &g_vk.xfer_queue);
    else { g_vk.xfer_queue = g_vk.gfx_queue; g_vk.xfer_shared = 1; }
    if (g_dlss) g_dlss = aod_dlss_device(g_vk.instance, g_vk.phys, g_vk.device, g_vk.gfx_family, 1, flow_family);

    VkPhysicalDeviceExternalMemoryHostPropertiesEXT emh = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_MEMORY_HOST_PROPERTIES_EXT};
    VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &emh};
    vkGetPhysicalDeviceProperties2(g_vk.phys, &p2);
    g_vk.min_imported_host_alignment = (uint32_t)emh.minImportedHostPointerAlignment;
    vk_caps_init(&g_vk);

    // AMD's own driver takes 256 MiB at a time in any case: with a partial mirror, whose pages come from these blocks, an
    // RX 6750 XT had 13.1 frames of 50 ms or more in 1000 with blocks of 128 MiB (151,000 frames) and 3.0 with 256 (98,000
    // frames in three runs, GitHub #71).
    g_vk.vma_block_size = (cfg_bool("TOTK_SMALL_MEMORY_POOLS") && !vk_caps.amd_own ? 128ull : 256ull) << 20;
    VmaVulkanFunctions test = {.vkAllocateMemory = test_allocate, .vkFreeMemory = test_free};
    VmaAllocatorCreateInfo ai = {.physicalDevice = g_vk.phys, .device = g_vk.device, .instance = g_vk.instance,
                                 .preferredLargeHeapBlockSize = g_vk.vma_block_size,
                                 .vulkanApiVersion = VK_API_VERSION_1_3,
                                 .flags = (g_vk.has_buffer_device_address ? VMA_ALLOCATOR_CREATE_BUFFER_DEVICE_ADDRESS_BIT : 0) |
                                          (g_vk.has_memory_budget ? VMA_ALLOCATOR_CREATE_EXT_MEMORY_BUDGET_BIT : 0),
                                 .pDeviceMemoryCallbacks = vk_headroom_callbacks(),
                                 .pVulkanFunctions = cfg_get("TOTK_ALLOC_REFUSE") ? &test : NULL};
    if ((r = vmaCreateAllocator(&ai, &g_vk.vma)) != VK_SUCCESS) { rt_log("vk: vmaCreateAllocator failed (%d)", (int)r); return 0; }
    rt_log("vk: allocator block size %.0f MiB", (double)g_vk.vma_block_size / 1048576.0);

    VkSemaphoreTypeCreateInfo st = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_TYPE_CREATE_INFO,
                                    .semaphoreType = VK_SEMAPHORE_TYPE_TIMELINE, .initialValue = 0};
    VkSemaphoreCreateInfo si = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO, .pNext = &st};
    if ((r = vkCreateSemaphore(g_vk.device, &si, NULL, &g_vk.timeline)) != VK_SUCCESS) {
        rt_log("vk: timeline semaphore creation failed (%d)", (int)r);
        return 0;
    }
    vk_crumbs_init(&g_vk);
    return 1;
}

VkResult vk_device_idle(VkDevice device) { return aod_fg_wait_idle(device); }

static long g_errors_total;     // outlives the device so the probe can print it after vk_shutdown

// Set when a shutdown wait failed with the device still there (gfx_window_release_vk, destroy_all): the GPU may still
// use any object, so none of them, nor the device and its instance, is destroyed; the process's end frees them.
static int g_keep_objects;
void vk_device_keep_objects(void) { g_keep_objects = 1; }

static void destroy_all(void) {
    gfx_window_release_vk();
    if (g_vk.device && !g_keep_objects) {
        VkResult idle = vk_device_idle(g_vk.device);
        if (idle != VK_SUCCESS && idle != VK_ERROR_DEVICE_LOST) {
            rt_log("vk: the device did not go idle at shutdown (%d): its objects are left to the process's end", (int)idle);
            g_keep_objects = 1;
        }
    }
    if (g_vk.device && g_keep_objects) {   // Age of Decomp: before, everything was destroyed whatever the wait said
        vk_headroom_stop();   // its thread ends; the reserve it holds is no GPU work's
        g_errors_total += g_vk.validation_errors;
        memset(&g_vk, 0, sizeof g_vk);
        g_keep_objects = 0;   // a device made later (the probes) starts with its own
        return;
    }
    if (g_dlss) aod_dlss_shutdown(), g_dlss = 0;   // Streamline goes before the device it was given
    if (g_vk.device) vk_clear_shutdown(g_vk.device);
    if (g_vk.device) vk_astc_release();
    if (g_vk.device) vk_crumbs_release();
    if (g_vk.timeline) vkDestroySemaphore(g_vk.device, g_vk.timeline, NULL);
    vk_headroom_stop();
    if (g_vk.vma) vmaDestroyAllocator(g_vk.vma);
    if (g_vk.device) vkDestroyDevice(g_vk.device, NULL);
    if (g_vk.messenger) {
        PFN_vkDestroyDebugUtilsMessengerEXT f =
            (PFN_vkDestroyDebugUtilsMessengerEXT)vkGetInstanceProcAddr(g_vk.instance, "vkDestroyDebugUtilsMessengerEXT");
        if (f) f(g_vk.instance, g_vk.messenger, NULL);
    }
    if (g_vk.instance) vkDestroyInstance(g_vk.instance, NULL);
    g_errors_total += g_vk.validation_errors;
    memset(&g_vk, 0, sizeof g_vk);
}

long vk_validation_errors_total(void) { return g_errors_total + (g_ready ? g_vk.validation_errors : 0); }

int vk_init(void) {
    plat_mutex_lock(&g_lock);
    vk_memx_init();
    if (!g_ready) {
        memset(&g_vk, 0, sizeof g_vk);
        if (create_instance() && pick_device() && create_device()) g_ready = 1, vk_headroom_start(), vk_ffx_init();
        else destroy_all();
    }
    int ok = g_ready;
    plat_mutex_unlock(&g_lock);
    return ok;
}

void vk_shutdown(void) {
    plat_mutex_lock(&g_lock);
    if (g_ready) { destroy_all(); g_ready = 0; }
    plat_mutex_unlock(&g_lock);
}

VkCtx *vk_ctx(void) { return g_ready ? &g_vk : NULL; }

static const char *fault_address_type(VkDeviceFaultAddressTypeEXT t) {
    switch (t) {
    case VK_DEVICE_FAULT_ADDRESS_TYPE_NONE_EXT: return "none";
    case VK_DEVICE_FAULT_ADDRESS_TYPE_READ_INVALID_EXT: return "read invalid";
    case VK_DEVICE_FAULT_ADDRESS_TYPE_WRITE_INVALID_EXT: return "write invalid";
    case VK_DEVICE_FAULT_ADDRESS_TYPE_EXECUTE_INVALID_EXT: return "execute invalid";
    case VK_DEVICE_FAULT_ADDRESS_TYPE_INSTRUCTION_POINTER_UNKNOWN_EXT: return "instruction pointer (unknown)";
    case VK_DEVICE_FAULT_ADDRESS_TYPE_INSTRUCTION_POINTER_INVALID_EXT: return "instruction pointer (invalid)";
    case VK_DEVICE_FAULT_ADDRESS_TYPE_INSTRUCTION_POINTER_FAULT_EXT: return "instruction pointer (fault)";
    default: return "unknown type";
    }
}

// The query runs once per process. Threads that hit the loss at the same time wait on the lock until it is logged, so
// none of them reaches its rt_fatal and ends the process before the report is written.
void vk_device_fault_report(VkResult r) {
    static PlatMutex lock = PLAT_MUTEX_INIT;
    static int done;
    if (r != VK_ERROR_DEVICE_LOST) return;
    rt_fatal_code = RT_EXIT_DEVICE_LOST;   // whichever call ends the game now, this is why
    plat_mutex_lock(&lock);
    if (done) { plat_mutex_unlock(&lock); return; }
    done = 1;
    vk_crumbs_report();
    VkCtx *c = vk_ctx();
    if (c && c->vma) {   // how full each heap was: a fault under memory pressure reads differently
        VmaBudget b[VK_MAX_MEMORY_HEAPS];
        vmaGetHeapBudgets(c->vma, b);
        VkPhysicalDeviceMemoryProperties mp;
        vkGetPhysicalDeviceMemoryProperties(c->phys, &mp);
        for (uint32_t i = 0; i < mp.memoryHeapCount; i++)
            rt_log("vk: device lost: heap %u usage %llu MiB of budget %llu MiB (VMA blocks %llu MiB)", i,
                   (unsigned long long)(b[i].usage >> 20), (unsigned long long)(b[i].budget >> 20),
                   (unsigned long long)(b[i].statistics.blockBytes >> 20));
    }
    PFN_vkGetDeviceFaultInfoEXT get =
        c && c->has_device_fault ? (PFN_vkGetDeviceFaultInfoEXT)vkGetDeviceProcAddr(c->device, "vkGetDeviceFaultInfoEXT")
                                 : NULL;
    if (!get) {
        rt_log("vk: device lost; no fault report (VK_EXT_device_fault %s)", c && c->has_device_fault ? "has no entry point"
                                                                                                    : "not enabled");
        plat_mutex_unlock(&lock);
        return;
    }
    VkDeviceFaultCountsEXT n = {.sType = VK_STRUCTURE_TYPE_DEVICE_FAULT_COUNTS_EXT};
    VkResult q = get(c->device, &n, NULL);
    VkDeviceFaultAddressInfoEXT *ai = calloc(n.addressInfoCount + 1, sizeof *ai);
    VkDeviceFaultVendorInfoEXT *vi = calloc(n.vendorInfoCount + 1, sizeof *vi);
    VkDeviceFaultInfoEXT info = {.sType = VK_STRUCTURE_TYPE_DEVICE_FAULT_INFO_EXT, .pAddressInfos = ai, .pVendorInfos = vi};
    uint64_t binary = n.vendorBinarySize;
    n.vendorBinarySize = 0;   // the vendor binary is not fetched; its size alone is logged
    if (q == VK_SUCCESS && ai && vi) q = get(c->device, &n, &info);
    if (q == VK_SUCCESS && (!ai || !vi)) {
        // Age of Decomp: no memory for the details: the counts alone, and no loop over arrays that were not made
        rt_log("vk: device fault: %u address infos, %u vendor infos (no memory to read them)", n.addressInfoCount,
               n.vendorInfoCount);
    } else if (q != VK_SUCCESS && q != VK_INCOMPLETE) {
        rt_log("vk: device lost; vkGetDeviceFaultInfoEXT failed (%d)", (int)q);
    } else {
        rt_log("vk: device fault: \"%s\" (%u address infos, %u vendor infos, vendor binary %llu bytes)", info.description,
               n.addressInfoCount, n.vendorInfoCount, (unsigned long long)binary);
        // The faulting access lies in the precision-aligned range around the reported address.
        for (uint32_t i = 0; i < n.addressInfoCount; i++)
            rt_log("vk: device fault address %u: %s at %#llx, precision %#llx", i, fault_address_type(ai[i].addressType),
                   (unsigned long long)ai[i].reportedAddress, (unsigned long long)ai[i].addressPrecision);
        for (uint32_t i = 0; i < n.vendorInfoCount; i++)
            rt_log("vk: device fault vendor info %u: \"%s\" code %#llx data %#llx", i, vi[i].description,
                   (unsigned long long)vi[i].vendorFaultCode, (unsigned long long)vi[i].vendorFaultData);
    }
    free(ai);
    free(vi);
    plat_mutex_unlock(&lock);
}

int vk_selftest(void) {
    if (!vk_init()) return 1;
    VkCtx *c = &g_vk;
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = 64 << 10,
                             .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT};
    VmaAllocationCreateInfo aci = {.usage = VMA_MEMORY_USAGE_AUTO, .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_SEQUENTIAL_WRITE_BIT};
    VkBuffer buf;
    VmaAllocation alloc;
    VkResult r = vmaCreateBuffer(c->vma, &bi, &aci, &buf, &alloc, NULL);
    if (r != VK_SUCCESS) { rt_log("vk selftest: vmaCreateBuffer failed (%d)", (int)r); return 2; }
    vmaDestroyBuffer(c->vma, buf, alloc);

    VkSemaphoreSignalInfo sig = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SIGNAL_INFO, .semaphore = c->timeline, .value = 1};
    if ((r = vkSignalSemaphore(c->device, &sig)) != VK_SUCCESS) { rt_log("vk selftest: vkSignalSemaphore failed (%d)", (int)r); return 3; }
    uint64_t value = 1;
    VkSemaphoreWaitInfo wi = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO, .semaphoreCount = 1, .pSemaphores = &c->timeline,
                              .pValues = &value};
    if ((r = vkWaitSemaphores(c->device, &wi, 1000000000ull)) != VK_SUCCESS) { rt_log("vk selftest: vkWaitSemaphores failed (%d)", (int)r); return 4; }
    uint64_t now = 0;
    vkGetSemaphoreCounterValue(c->device, c->timeline, &now);
    if (now != 1) { rt_log("vk selftest: timeline value %llu, expected 1", (unsigned long long)now); return 5; }
    return 0;
}

// --probe-vkdevice (host.h)
int probe_vkdevice(void) {
    int rc = vk_selftest();
    VkCtx *c = vk_ctx();
    if (rc || !c) { printf("probe-vkdevice: FAILED (selftest %d)\n", rc ? rc : 1); vk_shutdown(); return 1; }
    uint32_t v = c->props.apiVersion;
    printf("probe-vkdevice: device %d \"%s\" api %u.%u.%u, gfx queue family %u, transfer family %u%s, host import alignment %#x\n",
           c->device_index, c->props.deviceName, VK_API_VERSION_MAJOR(v), VK_API_VERSION_MINOR(v), VK_API_VERSION_PATCH(v),
           c->gfx_family, c->xfer_family, c->xfer_shared ? " (shared queue)" : "", c->min_imported_host_alignment);
    printf("probe-vkdevice: optional: custom_border=%d eds=%d eds2=%d eds3=%d vertex_input=%d cond_render=%d xfb=%d provoking=%d "
           "robustness2=%d fault=%d budget=%d bda=%d interlock=%d validation=%d\n",
           c->has_custom_border_color, c->has_eds, c->has_eds2, c->has_eds3, c->has_vertex_input_dynamic_state,
           c->has_conditional_rendering, c->has_transform_feedback, c->has_provoking_vertex, c->has_robustness2,
           c->has_device_fault, c->has_memory_budget, c->has_buffer_device_address, c->has_fragment_shader_interlock,
           c->validation);
    vk_shutdown();
    printf("probe-vkdevice: %s (validation errors %ld)\n", g_errors_total ? "FAILED" : "passed", g_errors_total);
    return g_errors_total ? 1 : 0;
}
