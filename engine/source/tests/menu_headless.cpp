// The real in-game menu (ui/menu.cpp, option_rows.cpp, binds_page.cpp, cfg.c, input_map.c, ui_text.c) without a GPU, for
// tests/hwaoi/test_menu_headless.py: ImGui's Vulkan back end is the empty functions below, the game's side menu_preview_stubs.cpp.
//   menu_headless <command> ...      hwaoi.ini is read and written beside the program
//   toggle            F1                         focus=<KEY|##button|BIND_A#2>   the cursor on that row
//   key=<ImGui key>   pressed and released       pad=<input_map's name>          the same on a gamepad, through player 1's bindings
//   press=<pad name>  what a waiting cell gets   tab=<0..5>   frames=<n>   undrawn=<n>   sleep=<ms>   size=<w>x<h>   dpi=<n>
//   get=<KEY>         prints "KEY=<value>", "-" when it is not set               state   prints "open tab waits restart"
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "imgui.h"
#include "backends/imgui_impl_vulkan.h"
#include "ui/option_rows.h"

extern "C" {
#include "cfg.h"
#include "input.h"
#include "input_map.h"
#include "photo.h"
#include "platform/platform.h"
#include "ui/menu.h"
}

bool ImGui_ImplVulkan_Init(ImGui_ImplVulkan_InitInfo *) { return true; }
void ImGui_ImplVulkan_Shutdown() {}
void ImGui_ImplVulkan_NewFrame() {}
void ImGui_ImplVulkan_RenderDrawData(ImDrawData *, VkCommandBuffer, VkPipeline) {}
bool ImGui_ImplVulkan_RenderDrawDataFailed() { return false; }
bool ImGui_ImplVulkan_ReserveFrameBuffers(size_t, size_t) { return true; }
bool ImGui_ImplVulkan_CreateFontsTexture() {
    unsigned char *pixels;
    int w, h;
    ImGui::GetIO().Fonts->GetTexDataAsRGBA32(&pixels, &w, &h);
    ImGui::GetIO().Fonts->SetTexID((ImTextureID)1);
    return true;
}
extern "C" {
VkResult vkQueueWaitIdle(VkQueue) { return VK_SUCCESS; }
VkResult vkEnumerateInstanceLayerProperties(uint32_t *n, VkLayerProperties *) { return *n = 0, VK_SUCCESS; }
VkResult vkEnumerateDeviceExtensionProperties(VkPhysicalDevice, const char *, uint32_t *n, VkExtensionProperties *) { return *n = 0, VK_SUCCESS; }
void vkGetPhysicalDeviceProperties2(VkPhysicalDevice, VkPhysicalDeviceProperties2 *) {}
void vkGetPhysicalDeviceMemoryProperties(VkPhysicalDevice, VkPhysicalDeviceMemoryProperties *m) { memset(m, 0, sizeof *m); }
}
extern uint64_t preview_buttons;   // menu_preview_stubs.cpp: what input_pad_read gives the menu
extern int preview_capture_pad;
extern unsigned preview_dpi;

static MenuTarget target;
static void frames(int n) {
    static uint64_t frame;
    for (const char *shot; n-- > 0;)
        if (menu_overlay_frame(++frame, &target, &shot)) menu_overlay_draw(nullptr);
}
static void key(ImGuiKey k) {
    menu_event_key(k, 1), frames(2);
    menu_event_key(k, 0), frames(2);
}
static ImGuiKey key_named(const char *name) {
    for (int k = ImGuiKey_NamedKey_BEGIN; k < ImGuiKey_NamedKey_END; k++)
        if (!strcmp(ImGui::GetKeyName((ImGuiKey)k), name)) return (ImGuiKey)k;
    fprintf(stderr, "no key %s\n", name), exit(2);
}
static int pad_named(const char *name) {
    for (int p = PAD_SOUTH; p < PAD_COUNT; p++)
        if (!strcmp(input_pad_name(p), name)) return p;
    fprintf(stderr, "no gamepad button %s\n", name), exit(2);
}

int main(int argc, char **argv) {
    target.width = 1280, target.height = 720, target.image_w = 1920, target.image_h = 1080;
    target.format = VK_FORMAT_B8G8R8A8_UNORM;
    cfg_init();
    frames(3);
    for (int i = 1; i < argc; i++) {
        char *c = argv[i], *v = strchr(c, '=');
        if (v) *v++ = 0;
        if (!strcmp(c, "toggle")) menu_toggle(), frames(4);
        else if (!strcmp(c, "frames")) frames(atoi(v));
        else if (!strcmp(c, "sleep")) plat_sleep_ms((uint32_t)atoi(v)), frames(2);
        else if (!strcmp(c, "undrawn")) menu_test_fail_draws(atoi(v)), frames(atoi(v) + 1);
        else if (!strcmp(c, "size")) sscanf(v, "%ux%u", &target.width, &target.height), frames(4);
        else if (!strcmp(c, "dpi")) preview_dpi = (unsigned)atoi(v);
        else if (!strcmp(c, "key")) key(key_named(v));
        else if (!strcmp(c, "tab")) for (int n = 0; n < 6 && menu_test_tab() != atoi(v); n++) key(ImGuiKey_E);
        else if (!strcmp(c, "focus")) {
            char name[80];
            snprintf(name, sizeof name, "%s%s", *v == '#' || strchr(v, '#') ? "" : "TOTK_", v);
            opt_focus_key(name), frames(4);
        } else if (!strcmp(c, "pad")) {
            uint8_t down[PAD_COUNT] = {0};
            InputMap m;
            input_map_snapshot_player(0, &m);
            down[pad_named(v)] = 1;
            preview_buttons = input_map_menu_buttons(&m, down, PAD_LAYOUT_NINTENDO), frames(3);
            preview_buttons = 0, frames(3);
        } else if (!strcmp(c, "press")) preview_capture_pad = pad_named(v), frames(2), plat_sleep_ms(400), frames(3);
        else if (!strcmp(c, "get")) {
            char name[80];
            snprintf(name, sizeof name, "TOTK_%s", v);
            const char *is = cfg_get(name);
            printf("%s=%s\n", v, is ? is : "-");
        } else if (!strcmp(c, "photo")) printf("photo=%d\n", photo_on());
        else if (!strcmp(c, "state"))
            printf("open=%d tab=%d waits=%d restart=%d\n", menu_is_open(), menu_test_tab(), menu_binding_capture(), opt_restart_needed());
        else return fprintf(stderr, "what is %s?\n", c), 2;
    }
    return 0;
}
