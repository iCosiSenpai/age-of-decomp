// Vulkan surface and swapchain, present blit, 60 Hz vsync thread, focus: the window-system-free half of the window
// (the other half: gfx_window_win.c with Win32, gfx_window_sdl.c with SDL, through gfx_wsys.h).
// Swapchain set-up ported from LAS Recomp, runtime/nvn/vulkan/device.c:254-330 (https://github.com/peiikai/LASRecomp @
// da35b83a9611d046a9a681aae668d7085954d37f, MIT, Copyright (c) 2026 Peiikai). Focus and vsync behaviour from
// MacNativeGames, games/totk/runtime/frontend.m:88-97, 175-176, 350-352 (https://github.com/ly05010419/MacNativeGames @
// b75be8cfa704df3701e86130c8ced268e79d6b11, MIT, Copyright (c) 2026 MacNativeGames contributors).
//
// Threads: the window thread (the back end's) owns the window and never runs guest code. The vsync thread signals the
// bound system events. Presents come from any host thread (the back end's present worker) and take g_pl; every queue
// submission takes the recursive queue lock (vk_queue_lock). The swapchain is rebuilt lazily: a resize only marks it
// dirty (gfx_window_mark_dirty), the next present (or gfx_window_resize) rebuilds it.
//
// The in-game menu (ui/menu.h) draws over the game image in the present's command buffer, after the blit. The window's
// size and fullscreen state are the settings TOTK_WINDOW_SIZE and TOTK_FULLSCREEN, which the back end applies at start
// and whenever a cfg_set changes them (window_settings_live -> gfx_window_apply_settings).
#include <math.h>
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
#include "ui/menu.h"
#include "vk.h"
#include "platform/platform.h"

#define FRAMES 2
#define VSYNC_NS 1000000000ull
#define VSYNC_HZ 60

// ---- queue lock
static PlatRMutex g_ql;
void vk_queue_lock(void) { plat_rmutex_lock(&g_ql); }
void vk_queue_unlock(void) { plat_rmutex_unlock(&g_ql); }

// ---- window state shared with the back end
static VkSurfaceKHR g_surface;
static volatile int32_t g_dirty;               // the window was resized; swapchain stale
static const char *g_stale_why;                // the first reason for that since the last swapchain (atomic)
static volatile int32_t g_display_changed;     // the desktop's size, or HDR in the system's settings (gfx_window_display_changed)
static volatile int32_t g_focused = 1;
static volatile int32_t g_focus_msgs;
static PlatRMutex g_start_lock;       // gfx_window_start / vsync start
static int g_started;

// The next present makes a new swapchain, and its line in the log says why.
static void stale(const char *why) {
    const char *none = NULL;
    __atomic_compare_exchange_n(&g_stale_why, &none, why, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
    plat_xchg32(&g_dirty, 1);
}
void gfx_window_mark_dirty(void) { stale("the window changed"); }
void gfx_window_display_changed(void) { plat_xchg32(&g_display_changed, 1); }

// The window gained or lost the focus: the game hears it as nn::oe's focus state and a notification message.
void gfx_window_focus_changed(int in) {
    plat_xchg32(&g_focused, in);
    oe_set_focus(in);                          // pinned to 1 by TOTK_ASSUME_FOCUS inside
    oe_push_message(OE_MSG_FOCUS_STATE_CHANGED);
    plat_inc32(&g_focus_msgs);
    rt_log("gfx: window %s the focus", in ? "gained" : "lost");
}

// The in-game menu's Restart (ui/menu.cpp): the launcher that started the game sets AOD_RESTART_EXIT to the exit code
// on which it starts the game again (Age of Decomp's game.rs: 75). Unset or out of 1..254: no Restart button.
static volatile int32_t g_exit_code;

static int restart_code(void) {
    const char *v = getenv("AOD_RESTART_EXIT");
    int code = v ? atoi(v) : 0;
    return code > 0 && code < 255 ? code : 0;
}

int gfx_restart_available(void) { return restart_code() != 0; }

void gfx_request_restart(void) {
    int code = restart_code();
    if (!code) return;
    plat_xchg32(&g_exit_code, code);
    rt_log("gfx: restart requested; the launcher starts the game again");
    gfx_window_request_close();
}

// The window was closed: the process ends with it, as in MNG, once a save Commit still running in the background is
// done.
void gfx_window_closed(void) {
    rt_log("gfx: window closed; exiting");
    fs_save_flush();
    vk_pipeline_save();
    prof_write();   // plat_exit runs no atexit handlers
    plat_exit(plat_xchg32(&g_exit_code, 0));
}

// TOTK_FULLSCREEN=1: borderless window over the monitor. TOTK_WINDOW_SIZE=<w>x<h>: client area of the window (the
// swapchain follows the window; the game image is scaled to it).
int gfx_cfg_fullscreen(void) { return cfg_bool("TOTK_FULLSCREEN"); }

void gfx_cfg_window_size(int *w, int *h) {
    int x = 0, y = 0;
    if (sscanf(cfg_value("TOTK_WINDOW_SIZE"), "%dx%d", &x, &y) != 2 || x < 640 || y < 360 || x > 7680 || y > 4320)
        sscanf(cfg_meta("WINDOW_SIZE")->def, "%dx%d", &x, &y);   // unparsable or out of range: the default
    *w = x;
    *h = y;
}

// The refresh rate of the window's monitor (TOTK_FPS_LIMIT=display), measured by the back end's window thread when the
// window opens, lands on another monitor or the display mode changes; readers take the stored value.
static volatile int32_t g_rate_mhz;   // millihertz, 0 unknown

void gfx_window_set_refresh(double hz) {
    int32_t mhz = (int32_t)(hz * 1000 + 0.5);
    if (plat_xchg32(&g_rate_mhz, mhz) != mhz) rt_log("gfx: monitor refresh rate %.3f Hz", hz);
}

double gfx_window_refresh_hz(void) { return plat_cas32(&g_rate_mhz, 0, 0) / 1000.0; }

// ---- swapchain and present state (g_pl)
static PlatRMutex g_pl;
static VkSwapchainKHR g_sc;
static VkFormat g_sc_fmt;
static int g_sc_hdr;                        // HDR10 (TOTK_HDR, vk_hdr.c): PQ code values in Rec. 2020
static VkExtent2D g_sc_ext;
static int g_scaler;                        // the last present: 0 the game image 1:1, 1 scaled by the blit, 2 by FSR, 3 Lanczos
static uint32_t g_sc_n;
// Age of Decomp: as many of each as the swapchain has images (g_sc_cap allocated, grown by create_swapchain); before,
// arrays of 16 left a 17th image out and made the swapchain again at every acquire of it.
static uint32_t g_sc_cap;
static VkImage *g_sc_img;
static VkImageView *g_sc_view;   // colour attachment views for the menu overlay
static VkSemaphore *g_render_done;
static uint32_t g_sc_held;       // images of the current swapchain that given-up frames acquired and never presented
static unsigned g_given_up, g_skip;   // frames given up in a row; presents still skipped before a new swapchain
static VkCommandPool g_pool;
static VkCommandBuffer g_cb[FRAMES];
static VkFence g_fence[FRAMES];
static VkSemaphore g_acquire[FRAMES];
// Each image is reused only after its present fence signals. The game supplies display-encoded
// bytes even when the backing image has an sRGB format; presentation must preserve those bytes.
typedef struct {
    VkImage image;
    VmaAllocation allocation;
    VkFormat format;
    int width, height;
    VkImageLayout layout;
} EncodedPresent;
static EncodedPresent g_encoded[FRAMES];
// The perf line's present figure (perf_present_gpu): the blit, colour adjustment, FSR and overlay go to the queue
// outside vk_sync.c's timed submissions. Each slot's pair is read when its fence is waited for again.
static VkQueryPool g_ts_pool;
static int g_ts_state;   // 0 not set up, 1 ready, -1 no timestamps
static float g_ts_period;
static uint8_t g_ts_on[FRAMES];
static unsigned g_frame;
static int g_capture;
static VkBuffer g_cap_buf;
static VmaAllocation g_cap_alloc;
static uint8_t *g_cap_ptr;
static VkDeviceSize g_cap_size;
static int g_cap_w, g_cap_h, g_cap_valid;
static int g_flip_on;            // vk_present_blit submitted the blit of swapchain image g_flip_idx; vk_present_flip presents it
static uint32_t g_flip_idx;
// Frame generation (aod_dlss.h): the game's frame the next vk_present_image call shows (vk_present_frame), and what
// the waiting present tells Streamline: that frame, whether only the game's picture is on the image, and where.
static uint32_t g_fg_next;
static AodFgPresent g_flip_fg;

// ---- TOTK_FLIGHT thumbnails (flight.c; g_pl): each present also blits the swapchain image down into slot frame % g_th_n
// of a host-visible ring. A slot's tag names the frame it holds complete; recording a new frame clears the tag first,
// and the tag is set once the fence of that present has signalled.
#define TH_BYTES ((VkDeviceSize)FLIGHT_THUMB_W * FLIGHT_THUMB_H * 4)
static int g_th_n, g_th_failed;
static uint64_t g_th_frame;                // frame of the next vk_present_image call (vk_thumbs_frame)
static uint64_t *g_th_tag;                 // per ring slot
static uint64_t g_th_pending[FRAMES];      // per fence slot: the frame whose thumbnail its submission writes
static VkImage g_th_img;
static VmaAllocation g_th_img_alloc;
static VkFormat g_th_fmt;
static VkBuffer g_th_buf;
static VmaAllocation g_th_alloc;
static uint8_t *g_th_ptr;

// ---- vsync
static PlatMutex g_vs_lock = PLAT_MUTEX_INIT;
static uint64_t g_vs_ev[16];
static int g_vs_nev;
static volatile int32_t *g_vs_ctr[4];
static int g_vs_nctr;
static volatile int64_t g_ticks;
static volatile int64_t g_vs_start_ns;
static int g_vs_started;

static void vsync_main(void *arg) {
    (void)arg;
    plat_thread_priority(PLAT_PRIO_HIGHEST);
    uint64_t n = 0;
    for (;;) {
        uint64_t start = (uint64_t)g_vs_start_ns;
        uint64_t due = start + (n + 1) * VSYNC_NS / VSYNC_HZ;
        uint64_t now = kern_now_ns();
        if (now > due + 100000000ull) {                  // the process stalled: restart the schedule, no catch-up burst
            g_vs_start_ns = (int64_t)(now - (n + 1) * VSYNC_NS / VSYNC_HZ);
        } else if (due > now) {
            plat_wait_ns(due - now);
        }
        n++;
        plat_xchg64(&g_ticks, (int64_t)n);
        uint64_t ev[16];
        volatile int32_t *ctr[4];
        int ne, nc;
        plat_mutex_lock_shared(&g_vs_lock);
        ne = g_vs_nev;
        nc = g_vs_nctr;
        memcpy(ev, g_vs_ev, sizeof ev);
        memcpy(ctr, g_vs_ctr, sizeof ctr);
        plat_mutex_unlock_shared(&g_vs_lock);
        for (int i = 0; i < nc; i++) plat_inc32(ctr[i]);
        for (int i = 0; i < ne; i++) kern_signal_system_event(ev[i]);
    }
    return;
}

static void vsync_ensure(void) {
    plat_rmutex_lock(&g_start_lock);
    if (!g_vs_started) {
        g_vs_started = 1;
        g_vs_start_ns = (int64_t)kern_now_ns();
        if (!plat_thread_spawn(vsync_main, NULL, "vsync", 0)) rt_fatal("gfx: cannot start the vsync thread");
    }
    plat_rmutex_unlock(&g_start_lock);
}

void gfx_vsync_bind(uint64_t system_event) {
    plat_mutex_lock(&g_vs_lock);
    int have = 0;
    for (int i = 0; i < g_vs_nev; i++) have |= g_vs_ev[i] == system_event;
    if (!have) {
        if (g_vs_nev == 16) rt_fatal("gfx: more than 16 vsync events");
        g_vs_ev[g_vs_nev++] = system_event;
    }
    plat_mutex_unlock(&g_vs_lock);
    vsync_ensure();
}

void gfx_vsync_bind_counter(volatile int32_t *counter) {
    plat_mutex_lock(&g_vs_lock);
    if (g_vs_nctr == 4) rt_fatal("gfx: more than 4 vsync counters");
    g_vs_ctr[g_vs_nctr++] = counter;
    plat_mutex_unlock(&g_vs_lock);
    vsync_ensure();
}

uint64_t gfx_vsync_ticks(void) { return (uint64_t)plat_cas64(&g_ticks, 0, 0); }
uint64_t gfx_vsync_time_ns(uint64_t tick) { return (uint64_t)g_vs_start_ns + tick * VSYNC_NS / VSYNC_HZ; }

// ---- focus
int gfx_window_focused(void) { return g_focused; }
unsigned gfx_window_focus_messages(void) { return (unsigned)g_focus_msgs; }

// Present path (g_pl held): a settings change (cfg_version) reaches the window thread, which applies a changed size or
// fullscreen; a changed TOTK_VK_PRESENT rebuilds the swapchain at this present.
static void window_settings_live(void) {
    static unsigned seen;
    static int started;
    static char present[16];   // the TOTK_VK_PRESENT the swapchain was made with
    unsigned v = cfg_version();
    if (started && v == seen) return;
    seen = v;
    res_fov_live();
    const char *e = cfg_value("TOTK_VK_PRESENT");
    if (!started || strncmp(e, present, sizeof present - 1)) {
        snprintf(present, sizeof present, "%s", e);
        if (started) stale("another presentation was chosen");
    }
    if (started) gfx_window_apply_settings();
    started = 1;
}

// ---- swapchain
static const char *g_present_got = "";   // the TOTK_VK_PRESENT value of the mode the swapchain got; "" before one

static VkPresentModeKHR pick_present_mode(VkPhysicalDevice pd) {
    const char *e = cfg_value("TOTK_VK_PRESENT");
    VkPresentModeKHR want = !strcmp(e, "mailbox") ? VK_PRESENT_MODE_MAILBOX_KHR
                          : !strcmp(e, "immediate") ? VK_PRESENT_MODE_IMMEDIATE_KHR : VK_PRESENT_MODE_FIFO_KHR;
    // Age of Decomp: a query that failed lists no mode (FIFO, which every surface has, is taken); its array was read
    // whatever the calls said.
    uint32_t n = 0;
    VkResult rq = vkGetPhysicalDeviceSurfacePresentModesKHR(pd, g_surface, &n, NULL);
    VkPresentModeKHR m[16];
    if (rq != VK_SUCCESS) n = 0;
    if (n > 16) n = 16;
    if (n) rq = vkGetPhysicalDeviceSurfacePresentModesKHR(pd, g_surface, &n, m);
    if (rq != VK_SUCCESS && rq != VK_INCOMPLETE) n = 0;
    VkPresentModeKHR got = VK_PRESENT_MODE_FIFO_KHR;
    for (uint32_t i = 0; i < n; i++) if (m[i] == want) got = want;
    // Frame generation shows several frames per rendered one, from a thread of Streamline's, and DLSS-G on Vulkan
    // works only without vertical sync (the SDK's ProgrammingGuideDLSS_G.md, 22.5; with mailbox or fifo it warns at
    // every present): immediate while it is loaded, whatever the setting says.
    int fg = aod_fg_ready() && got != VK_PRESENT_MODE_IMMEDIATE_KHR;
    for (uint32_t i = 0; i < n && fg; i++) if (m[i] == VK_PRESENT_MODE_IMMEDIATE_KHR) got = m[i];
    const char *name = got == VK_PRESENT_MODE_MAILBOX_KHR ? "mailbox" : got == VK_PRESENT_MODE_IMMEDIATE_KHR ? "immediate" : "fifo";
    __atomic_store_n(&g_present_got, name, __ATOMIC_RELEASE);
    static int logged = -1;   // the mode last logged: a change from the menu shows in the log
    if ((int)got != logged) {
        logged = (int)got;
        rt_log("gfx: present mode %s (TOTK_VK_PRESENT=%s%s)", name, e,
               fg && got == VK_PRESENT_MODE_IMMEDIATE_KHR ? "; frame generation runs without vertical sync" : "");
    }
    return got;
}

const char *gfx_window_present_mode(void) { return __atomic_load_n(&g_present_got, __ATOMIC_ACQUIRE); }

// Queues the present of a blit vk_present_blit left waiting (g_pl held). A swapchain rebuild and the next blit flush it
// first; the device release drops it.
static int present_fail(const char *kind);   // TOTK_PRESENT_FAIL, below
static void reclaim_spent(VkCtx *c);          // abandon_frame's spent semaphores, below
static int log_some(int *n);

// Age of Decomp: a result that keeps the picture off the screen is said, per call and result. Before, an acquire or a
// present that failed for good left a still picture, with the game and its sound going on, and no line.
static void present_trouble(const char *call, VkResult r) {
    static struct { const char *call; VkResult r; int n; } seen[16];
    int i = 0;
    while (i < 15 && seen[i].call && (strcmp(seen[i].call, call) || seen[i].r != r)) i++;
    if (!seen[i].call) seen[i].call = call, seen[i].r = r;
    if (log_some(&seen[i].n)) rt_log("gfx: %s answered %d (%d times): no new picture", call, (int)r, seen[i].n);
}

// VK_ERROR_SURFACE_LOST_KHR (the graphics driver was updated or reset, on Linux the window server went away): nothing
// more can be shown through the window's surface. create_swapchain makes another one first (renew_surface). While none
// works the picture stands still: after 20 s of that the game ends, as for a lost device.
#define SURFACE_LOST_NS 20000000000ull
static int g_surface_lost, g_surface_tries;
static uint64_t g_surface_ns;   // when it was lost; 0 once a present worked again
static void surface_lost(void) {
    if (!g_surface_ns) g_surface_ns = kern_now_ns(), g_surface_tries = 0;
    g_surface_lost = 1;
    stale("the window's surface was lost");
}

// VK_SUBOPTIMAL_KHR: the picture is shown, another swapchain would suit the window better. One a second at most: each
// waits for the whole device, and a driver that never stopped saying it got one a frame.
static int g_suboptimal;
static uint64_t g_suboptimal_ns;   // from when on it makes a new one

#define VB_SUMMARY 300
// TOTK_TRACE=present (Windows): where each host present fell among the display's refreshes, as the desktop compositor
// counts them (plat_display_vblank). The compositor shows a window's latest picture at each refresh: a picture presented
// in the same refresh period as the one before replaces it unseen (slot step 0), one two periods after it leaves a
// refresh with the old picture (step 2). Mailbox depends on that; FIFO queues the pictures and shows them in order.
static struct { uint64_t vb, t; uint64_t steps[4], n; int have; } vbs;
static void vb_note(uint64_t t) {
    uint64_t vb, period;
    if (!(rt_trace & RT_TRACE_PRESENT) || !plat_display_vblank(&vb, &period) || !period) return;
    uint64_t phase = t >= vb ? (t - vb) % period : (period - (vb - t) % period) % period;
    // the refresh periods from the last present's to this one's: whole ones between the two vblanks read, and where
    // each present lies after its own
    int64_t step = 0;
    if (vbs.have) {
        double between = ((double)vb - (double)vbs.vb) / (double)period;
        int64_t whole = (int64_t)(between + (between >= 0 ? 0.5 : -0.5));
        double a = ((double)vbs.t - (double)vbs.vb) / (double)period, b = ((double)t - (double)vb) / (double)period;
        step = whole + (int64_t)floor(b) - (int64_t)floor(a);
        vbs.steps[step < 0 ? 0 : step > 3 ? 3 : step]++;
    }
    rt_log("present: host present %.3f ms into the refresh of %.3f ms, %lld refresh periods after the one before",
           phase / 1e6, period / 1e6, (long long)step);
    vbs.vb = vb, vbs.t = t, vbs.have = 1;
    if (++vbs.n < VB_SUMMARY) return;
    rt_log("present: host presents of the last %d pictures by refresh periods after the one before (%s): 0 (replaced "
           "unseen with mailbox) %llu, 1 %llu, 2 %llu, 3 or more %llu", VB_SUMMARY, gfx_window_present_mode(),
           (unsigned long long)vbs.steps[0], (unsigned long long)vbs.steps[1], (unsigned long long)vbs.steps[2],
           (unsigned long long)vbs.steps[3]);
    memset(vbs.steps, 0, sizeof vbs.steps), vbs.n = 0;
}

static void flip_locked(void) {
    if (!g_flip_on) return;
    g_flip_on = 0;
    if (!g_sc) return;
    VkPresentInfoKHR pi = {.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .waitSemaphoreCount = 1,
                           .pWaitSemaphores = &g_render_done[g_flip_idx], .swapchainCount = 1, .pSwapchains = &g_sc,
                           .pImageIndices = &g_flip_idx};
    vk_queue_lock();
    // through Streamline while DLSS or frame generation runs (the generated frames go out from a thread of its own)
    VkResult r = present_fail("present") ? VK_ERROR_OUT_OF_DEVICE_MEMORY : aod_dlss_present(vk_ctx()->gfx_queue, &pi, &g_flip_fg);
    vk_queue_unlock();
    if (r == VK_SUCCESS || r == VK_SUBOPTIMAL_KHR) vb_note(kern_now_ns());
    vk_device_fault_report(r);
    // Age of Decomp: any other failure (out of memory) may leave the image acquired: a new swapchain takes it back,
    // where before repeated failures could use up the images that can be acquired. Such an image counts as held, so no
    // frame acquires from this swapchain again until the new one is made (present_image).
    switch (r) {
    case VK_SUBOPTIMAL_KHR: g_suboptimal = 1;   // fall through: it was presented
    case VK_SUCCESS: g_given_up = 0, g_surface_ns = 0; return;
    case VK_ERROR_OUT_OF_DATE_KHR: stale("the driver called the last one out of date"); return;
    case VK_ERROR_FULL_SCREEN_EXCLUSIVE_MODE_LOST_EXT: stale("exclusive full screen was lost"); break;
    case VK_ERROR_SURFACE_LOST_KHR: surface_lost(); break;
    default:
        stale("a present failed");
        g_sc_held++;
        if (++g_given_up >= 8) g_skip = 30;   // a refused present counts as a frame given up (abandon_frame)
    }
    present_trouble("vkQueuePresentKHR", r);
}

static void free_capture(void) {
    VkCtx *c = vk_ctx();
    if (g_cap_buf && c) vmaDestroyBuffer(c->vma, g_cap_buf, g_cap_alloc);
    g_cap_buf = VK_NULL_HANDLE;
    g_cap_ptr = NULL;
    g_cap_size = 0;
    g_cap_valid = 0;
}

// The per-image semaphores and views of the current swapchain, made by create_swapchain (null ones skipped).
static void drop_swapchain_images(VkCtx *c) {
    for (uint32_t i = 0; i < g_sc_n; i++) {
        if (g_render_done[i]) vkDestroySemaphore(c->device, g_render_done[i], NULL);
        if (g_sc_view[i]) vkDestroyImageView(c->device, g_sc_view[i], NULL);
        g_render_done[i] = VK_NULL_HANDLE;
        g_sc_view[i] = VK_NULL_HANDLE;
    }
    g_sc_n = 0;
}

// TOTK_PRESENT_FAIL=<kind>@<frame>[x<count>] (a test of GitHub #71's video memory at its budget): from that presented
// frame on, one call is answered VK_ERROR_OUT_OF_DEVICE_MEMORY (or VK_ERROR_OUT_OF_HOST_MEMORY), <count> times (once
// without it), each at least two presented frames after the last. Kinds: swapchain (a new swapchain is asked for and its
// creation fails), begin, end, submit (the present command buffer's), present (the queue present), reset (the fence
// reset after an acquire: the fence keeps its signal), resetall (that reset and the new fence that replaces it), double
// (the submit and the empty batch that recovers its slot), shutdown (the wait before the window's objects go).
// present_fail_armed says the moment has come; present_fail takes one failure.
static char g_fail_kind[16];
static long long g_fail_at = -2;   // -2 not read yet, -1 off
static int g_fail_left;
static long long g_fail_last = -1;   // the presented frame of the last failure
static int g_fail_recovery;          // double: the slot's recovery batch fails too
static int present_fail_armed(const char *kind) {
    if (g_fail_at == -2) {
        const char *v = cfg_get("TOTK_PRESENT_FAIL");
        int count = 1;
        int got = v ? sscanf(v, "%15[a-z]@%lldx%d", g_fail_kind, &g_fail_at, &count) : 0;
        g_fail_left = got >= 2 && g_fail_at >= 0 && count > 0 ? count : 0;
        if (!g_fail_left) g_fail_at = -1;
    }
    long long frames = (long long)__atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED);
    return g_fail_at >= 0 && !strcmp(kind, g_fail_kind) && frames >= g_fail_at &&
           (g_fail_last < 0 || frames >= g_fail_last + 2);
}
// Age of Decomp: a failure that comes back every frame is logged its first eight times and then every 600th, with
// the count (round 5 of the 2026-12-03 audit: a refusal that lasted wrote two lines a frame).
static int log_some(int *n) { return ++*n <= 8 || *n % 600 == 0; }
// TOTK_MENU_EARLY=0: the menu and its HDR target are made at its first opening, not ahead (menu.cpp warm_up)
static int menu_early(void) {
    static int early = -1;
    if (early < 0) {
        const char *e = cfg_get("TOTK_MENU_EARLY");
        early = !(e && *e && !atoi(e));
    }
    return early;
}

static int present_fail(const char *kind) {
    if (!present_fail_armed(kind)) return 0;
    g_fail_last = (long long)__atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED);
    if (--g_fail_left <= 0) g_fail_at = -1;
    rt_log("gfx: TOTK_PRESENT_FAIL: this %s fails, as a test (%d more)", kind, g_fail_left);
    return 1;
}

// The lost surface goes with everything made for it (a window has one surface with a swapchain at a time), and the window
// gets a new one: 1 when it has.
static int renew_surface(VkCtx *c) {
    if (++g_surface_tries > 20 && kern_now_ns() - g_surface_ns > SURFACE_LOST_NS) {
        rt_fatal_code = RT_EXIT_DEVICE_LOST;
        rt_fatal("gfx: the window's surface was lost, and no new one has worked for 20 s");
    }
    vk_queue_lock();
    aod_fg_pause();
    VkResult idle = vk_device_idle(c->device);
    if (idle == VK_SUCCESS) {
        drop_swapchain_images(c);
        if (g_sc) aod_fg_destroy_swapchain(c->device, g_sc);
        g_sc = VK_NULL_HANDLE, g_sc_held = 0;
        reclaim_spent(c);
        if (g_surface) aod_fg_destroy_surface(c->instance, g_surface);
        g_surface = VK_NULL_HANDLE;
    }
    vk_queue_unlock();
    if (idle != VK_SUCCESS) return vk_device_fault_report(idle), 0;
    g_surface = wsys_surface(c->instance);
    g_surface_lost = !g_surface;
    static int told;
    if (log_some(&told)) rt_log("gfx: the window's surface was lost: %s", g_surface ? "it has a new one" : "it got no new one");
    return g_surface != VK_NULL_HANDLE;
}

// What the surface offers, 64 of them at most; 0 while it cannot be asked (*r). Age of Decomp: both queries' results are
// checked (VK_INCOMPLETE: the first 64 were written); before, a second query that failed left the array unwritten and
// fmts[0] was read all the same.
static uint32_t surface_formats(VkCtx *c, VkSurfaceFormatKHR fmts[64], VkResult *r) {
    uint32_t n = 0;
    *r = vkGetPhysicalDeviceSurfaceFormatsKHR(c->phys, g_surface, &n, NULL);
    if (*r != VK_SUCCESS) return 0;
    if (n > 64) n = 64;
    if (n) *r = vkGetPhysicalDeviceSurfaceFormatsKHR(c->phys, g_surface, &n, fmts);
    return *r == VK_SUCCESS || *r == VK_INCOMPLETE ? n : 0;
}

// Each new swapchain has its line, with why it was made (GitHub #145: a log could not say whether one was made at an
// alt-tab), one a second at most, and one a minute after 200 of them.
static void swapchain_line(VkExtent2D ext, int cw, int ch, const char *why, uint64_t t0) {
    static unsigned made, unsaid;
    static uint64_t next;
    uint64_t now = kern_now_ns();
    if (!g_sc_ext.width) return;   // the first one is logged where the game starts presenting
    made++, unsaid++;
    if (now < next) return;
    rt_log("gfx: swapchain %ux%u for a window of %dx%d (was %ux%u): %s (number %u, %u since the last line; %.0f ms)", ext.width,
           ext.height, cw, ch, g_sc_ext.width, g_sc_ext.height, why ? why : "asked for", made, unsaid, (double)(now - t0) / 1e6);
    unsaid = 0;
    next = now + (made < 200 ? 1000000000ull : 60000000000ull);
}

// GitHub #145 (an RX 6750 XT: long frames after alt-tab, and once a lost device): without a word from the swapchain the
// graphics driver decides by itself whether a borderless window over the whole display gets exclusive full screen, and
// may give and take it at every alt-tab. EXCLUSIVE_FULLSCREEN=off says no. That this is the cause is not proven, so the
// default says nothing, as before. vulkan_win32.h's VkSurfaceFullScreenExclusiveInfoEXT, which this file, free of the
// window system, does not include. With frame generation the real swapchain is Streamline's to make: left alone.
typedef struct { VkStructureType sType; void *pNext; int full_screen_exclusive; } FullScreenInfo;
static int no_exclusive(VkCtx *c, int fg) {
    int off = !strcmp(cfg_value("TOTK_EXCLUSIVE_FULLSCREEN"), "off"), no = off && c->has_full_screen_exclusive && !fg;
    static int told;
#ifdef _WIN32
    if (!told++)
#else
    if (off && !told++)
#endif
        rt_log("gfx: exclusive full screen: %s (EXCLUSIVE_FULLSCREEN=%s)",
               no ? "the driver may not take it" : !off ? "as the driver decides"
               : fg ? "as the driver decides: with frame generation the swapchain is not ours"
                    : "as the driver decides: it does not have VK_EXT_full_screen_exclusive", off ? "off" : "auto");
    return no;
}

// Returns 1 with a usable swapchain, 0 when the window has no area (minimised). Called with g_pl held.
static int create_swapchain(void) {
    flip_locked();   // the acquired image goes out before its swapchain is replaced
    VkCtx *c = vk_ctx();
    uint64_t t0 = kern_now_ns();
    // The mark is taken before the size is read: a resize that arrives while the swapchain is being made (the window
    // going fullscreen at start) marks it stale again, and the next present makes another. Cleared after the swapchain
    // was made, that resize was lost and the picture stayed at the old size in the window's top-left corner.
    plat_xchg32(&g_dirty, 0);
    static const char *why;   // kept while making one fails
    const char *said = __atomic_exchange_n(&g_stale_why, NULL, __ATOMIC_ACQ_REL);
    if (!why) why = said;
    if (g_surface_lost && !renew_surface(c)) return plat_xchg32(&g_dirty, 1), 0;
    VkSurfaceCapabilitiesKHR caps;
    VkResult rc = vkGetPhysicalDeviceSurfaceCapabilitiesKHR(c->phys, g_surface, &caps);
    if (rc != VK_SUCCESS) {
        present_trouble("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", rc);
        if (rc == VK_ERROR_SURFACE_LOST_KHR) surface_lost();
        return plat_xchg32(&g_dirty, 1), 0;
    }
    int cw = 0, ch = 0;
    wsys_client_size(&cw, &ch);
    VkExtent2D ext = caps.currentExtent.width != UINT32_MAX ? caps.currentExtent
                                                            : (VkExtent2D){(uint32_t)cw, (uint32_t)ch};
    if (!ext.width || !ext.height) return plat_xchg32(&g_dirty, 1), 0;
    // TOTK_SWAPCHAIN_TEST=1 (developer): the window changes size once, right here, between the size just read and the
    // swapchain made with it: the resize that used to be lost. The log must then show another swapchain, of the new size.
    static int tested;
    const char *test = cfg_get("TOTK_SWAPCHAIN_TEST");
    if (!tested && test && atoi(test) && cw > 400 && ch > 300) {
        tested = 1;
        rt_log("gfx: swapchain test: the window goes from %dx%d to %dx%d while its swapchain is made", cw, ch, cw - 160, ch - 90);
        wsys_resize(cw - 160, ch - 90);
    }
    VkSurfaceFormatKHR fmts[64];
    VkResult rf;
    uint32_t nf = surface_formats(c, fmts, &rf);
    if (!nf) {   // tried again at the next present
        static int told;
        if (!told++) rt_log("gfx: the surface's formats could not be read (%d): tried again at the next present", (int)rf);
        if (rf == VK_ERROR_SURFACE_LOST_KHR) surface_lost();
        return plat_xchg32(&g_dirty, 1), 0;
    }
    // The menu and optional colour/FSR passes operate on display-encoded values. Keep the
    // swapchain UNORM, and reinterpret sRGB game sources through an exact copy before them.
    // A direct sRGB -> UNORM blit would decode the source without re-encoding the destination.
    // TOTK_HDR: HDR10 when the surface offers it (vk_hdr.c), else the SDR formats below.
    VkSurfaceFormatKHR sf = fmts[0];
    int hdr = vk_hdr_surface_format(fmts, nf, &sf), found = hdr;
    for (uint32_t i = 0; i < nf && !found; i++)
        if (fmts[i].format == VK_FORMAT_B8G8R8A8_UNORM && fmts[i].colorSpace == VK_COLOR_SPACE_SRGB_NONLINEAR_KHR) { sf = fmts[i]; found = 1; }
    for (uint32_t i = 0; i < nf && !found; i++)
        if (fmts[i].format == VK_FORMAT_R8G8B8A8_UNORM && fmts[i].colorSpace == VK_COLOR_SPACE_SRGB_NONLINEAR_KHR) { sf = fmts[i]; found = 1; }
    if (!found && nf == 1 && fmts[0].format == VK_FORMAT_UNDEFINED && fmts[0].colorSpace == VK_COLOR_SPACE_SRGB_NONLINEAR_KHR) {
        sf.format = VK_FORMAT_B8G8R8A8_UNORM;
        found = 1;
    }
    if (!found) rt_fatal("gfx: presentation requires an RGBA8/BGRA8 UNORM surface with sRGB nonlinear color space");
    uint32_t count = caps.minImageCount + 1;
    if (caps.maxImageCount && count > caps.maxImageCount) count = caps.maxImageCount;
    if (count > 8) count = 8;

    vk_queue_lock();
    aod_fg_pause();                // with frame generation: Streamline stops generating, and its own queues drain too
    VkResult idle = vk_device_idle(c->device);
    if (idle != VK_SUCCESS) {
        // Age of Decomp: nothing is proven finished, so nothing the old swapchain's frames use goes now: it stays the
        // current one (it was not retired) and the change is tried again at the next present.
        vk_device_fault_report(idle);
        static int told;
        if (log_some(&told))
            rt_log("gfx: waiting for the device before a new swapchain failed (%d, %d times): tried again later", (int)idle,
                   told);
        vk_queue_unlock();
        plat_xchg32(&g_dirty, 1);
        return 0;
    }
    VkSwapchainKHR old = g_sc;
    int fg = aod_fg_ready();
    if (fg && old) {
        // Streamline's swapchain stands in front of the real one, which it makes itself: the old one goes before its
        // successor is made, with no oldSwapchain to hand over (as Streamline's own sample does).
        for (uint32_t i = 0; i < g_sc_n; i++) {
            vkDestroySemaphore(c->device, g_render_done[i], NULL);
            if (g_sc_view[i]) vkDestroyImageView(c->device, g_sc_view[i], NULL);
            g_sc_view[i] = VK_NULL_HANDLE;
        }
        g_sc_n = 0;
        aod_fg_destroy_swapchain(c->device, old);
        old = g_sc = VK_NULL_HANDLE;
        reclaim_spent(c);   // the device is idle and their swapchain went
    }
    VkSwapchainCreateInfoKHR ci = {
        .sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR, .surface = g_surface, .minImageCount = count,
        .imageFormat = sf.format, .imageColorSpace = sf.colorSpace, .imageExtent = ext, .imageArrayLayers = 1,
        .imageUsage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
                      VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT,   // every surface supports it (the menu overlay draws into it)
        .imageSharingMode = VK_SHARING_MODE_EXCLUSIVE, .preTransform = caps.currentTransform,
        .compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR, .presentMode = pick_present_mode(c->phys), .clipped = VK_TRUE,
        .oldSwapchain = old};
    FullScreenInfo full = {VK_STRUCTURE_TYPE_SURFACE_FULL_SCREEN_EXCLUSIVE_INFO_EXT, NULL, 2};   // ..._DISALLOWED_EXT
    if (no_exclusive(c, fg)) ci.pNext = &full;
    VkResult r = aod_fg_create_swapchain(c->device, &ci, &g_sc);
    if (present_fail("swapchain") && r == VK_SUCCESS) {   // TOTK_PRESENT_FAIL test: as if the driver had said no
        aod_fg_destroy_swapchain(c->device, g_sc);
        r = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    }
    if (r != VK_SUCCESS) {
        static int told;
        if (log_some(&told)) rt_log("gfx: vkCreateSwapchainKHR failed (%d, %d times)", (int)r, told);
        if (r == VK_ERROR_SURFACE_LOST_KHR) surface_lost();
        // Age of Decomp: the old swapchain is retired even when its successor could not be made (Vulkan's rule), and
        // no image can be acquired from it any more: it goes now (the device is idle), and the next present makes a
        // new one from nothing. It was kept as the current one, and the next present acquired from it.
        drop_swapchain_images(c);
        if (old) aod_fg_destroy_swapchain(c->device, old);
        if (old) reclaim_spent(c);   // the device is idle and their swapchain went
        g_sc = VK_NULL_HANDLE;
        vk_queue_unlock();
        plat_xchg32(&g_dirty, 1);
        return 0;
    }
    drop_swapchain_images(c);
    if (old) aod_fg_destroy_swapchain(c->device, old);
    if (old) reclaim_spent(c);   // Age of Decomp: the device is idle and their swapchain went; before, kept to the end
    g_sc_fmt = sf.format;
    g_sc_hdr = hdr;
    vk_hdr_set_active(hdr);
    // The display's peak goes to the real swapchain, which with frame generation only Streamline holds: skipped then
    // (the HDR10 colour space alone still makes the output HDR).
    if (hdr && !fg) vk_hdr_metadata(g_sc, 1);
    // With the window's size beside it, a log shows at once whether the picture fills the window.
    swapchain_line(ext, cw, ch, why, t0);
    why = NULL, g_suboptimal = 0;
    g_sc_ext = ext;
    // With frame generation the images are Streamline's own. The count is asked first: Streamline's call fills the
    // array without bringing a larger count down to what it has.
    uint32_t n_img = 0;
    VkResult ri = aod_fg_swapchain_images(c->device, g_sc, &n_img, NULL);
    if (ri == VK_SUCCESS && n_img > g_sc_cap) {
        VkImage *img = realloc(g_sc_img, n_img * sizeof *img);
        if (img) g_sc_img = img;
        VkImageView *view = img ? realloc(g_sc_view, n_img * sizeof *view) : NULL;
        if (view) g_sc_view = view;
        VkSemaphore *done = view ? realloc(g_render_done, n_img * sizeof *done) : NULL;
        if (done) g_render_done = done, g_sc_cap = n_img;
        else ri = VK_ERROR_OUT_OF_HOST_MEMORY;
    }
    if (ri == VK_SUCCESS && n_img) {
        memset(g_sc_img, 0, g_sc_cap * sizeof *g_sc_img);
        memset(g_sc_view, 0, g_sc_cap * sizeof *g_sc_view);
        memset(g_render_done, 0, g_sc_cap * sizeof *g_render_done);
        ri = aod_fg_swapchain_images(c->device, g_sc, &n_img, g_sc_img);   // VK_INCOMPLETE: it grew since: tried again
    }
    while (ri == VK_SUCCESS && n_img && !g_sc_img[n_img - 1]) n_img--;
    g_sc_n = ri == VK_SUCCESS ? n_img : 0;
    g_sc_held = 0;
    if (!g_sc_n) {
        static int told;
        if (log_some(&told)) rt_log("gfx: the swapchain gave no images (%d, %d times)", (int)ri, told);
        aod_fg_destroy_swapchain(c->device, g_sc);
        g_sc = VK_NULL_HANDLE;
        vk_queue_unlock();
        plat_xchg32(&g_dirty, 1);
        return 0;
    }
    VkSemaphoreCreateInfo semi = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO};
    for (uint32_t i = 0; i < g_sc_n; i++) {
        VkImageViewCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = g_sc_img[i],
                                    .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = sf.format,
                                    .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
        VkResult rs = vkCreateSemaphore(c->device, &semi, NULL, &g_render_done[i]);
        if (rs != VK_SUCCESS) g_render_done[i] = VK_NULL_HANDLE;
        VkResult rv = rs == VK_SUCCESS ? vkCreateImageView(c->device, &vi, NULL, &g_sc_view[i]) : rs;
        if (rv != VK_SUCCESS) g_sc_view[i] = VK_NULL_HANDLE;
        if (rv != VK_SUCCESS) {
            // Age of Decomp: every image needs its semaphore (the submit signals it) and its view (the menu draws into
            // it). One that could not be made was used anyway (an undefined semaphore in the submit) or left the menu
            // out of that image for good: the swapchain goes, and the next present tries again.
            static int told;
            if (log_some(&told))
                rt_log("gfx: the swapchain's image %u has no %s (%d, %d times): making the swapchain again", i,
                       rs != VK_SUCCESS ? "semaphore" : "view", (int)rv, told);
            g_sc_n = i + 1;
            drop_swapchain_images(c);
            aod_fg_destroy_swapchain(c->device, g_sc);
            g_sc = VK_NULL_HANDLE;
            vk_queue_unlock();
            plat_xchg32(&g_dirty, 1);
            return 0;
        }
    }
    free_capture();
    vk_queue_unlock();
    // The window may have changed size since the surface was asked, with no message yet, and some drivers go on
    // presenting a swapchain of another size without saying so: ask the surface once more. A few times in a row at
    // most, so a surface that never agrees with itself cannot rebuild the swapchain at every present.
    static int again;
    VkSurfaceCapabilitiesKHR now;
    if (caps.currentExtent.width != UINT32_MAX &&
        vkGetPhysicalDeviceSurfaceCapabilitiesKHR(c->phys, g_surface, &now) == VK_SUCCESS &&
        now.currentExtent.width != UINT32_MAX && now.currentExtent.width && now.currentExtent.height &&
        (now.currentExtent.width != ext.width || now.currentExtent.height != ext.height) && again < 8) {
        again++;
        rt_log("gfx: the window is now %ux%u, the new swapchain %ux%u: making it again", now.currentExtent.width,
               now.currentExtent.height, ext.width, ext.height);
        stale("the window changed meanwhile");
    } else {
        again = 0;
    }
    return 1;
}

static void sync_barrier(VkCommandBuffer cb, VkImage img, VkImageLayout from, VkImageLayout to, VkPipelineStageFlags2 s0,
                         VkAccessFlags2 a0, VkPipelineStageFlags2 s1, VkAccessFlags2 a1) {
    VkImageMemoryBarrier2 b = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2, .srcStageMask = s0, .srcAccessMask = a0,
                               .dstStageMask = s1, .dstAccessMask = a1, .oldLayout = from, .newLayout = to,
                               .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                               .image = img, .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    VkDependencyInfo d = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &b};
    vkCmdPipelineBarrier2(cb, &d);
}

static VkFormat encoded_format(VkFormat format) {
    if (format == VK_FORMAT_R8G8B8A8_SRGB) return VK_FORMAT_R8G8B8A8_UNORM;
    if (format == VK_FORMAT_B8G8R8A8_SRGB) return VK_FORMAT_B8G8R8A8_UNORM;
    return VK_FORMAT_UNDEFINED;
}

// Copy, rather than blit, preserves the encoded channel bits between these size-compatible
// format pairs. Blitting an sRGB source decodes before filtering (including a 1:1 blit):
// https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdBlitImage.html
// https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdCopyImage.html
// This follows the present contract: single-sample 2D colour, mip/layer 0, TRANSFER_SRC usage,
// and GENERAL or TRANSFER_SRC_OPTIMAL layout. Only the visible crop is copied. Other formats
// keep their existing path; this is not a general colour-space conversion or an HDR transform.
static VkImage encoded_source(VkCommandBuffer cb, unsigned slot, VkImage src, VkImageLayout layout,
                              VkFormat format, int x, int y, int w, int h) {
    VkCtx *c = vk_ctx();
    EncodedPresent *e = &g_encoded[slot];
    // Age of Decomp (round 7 of the 2026-12-03 audit): after a copy image that could not be made, every frame goes out
    // from its source for the next 120 presents, then one tries again. Each frame slot has its own image, and before,
    // with one made and the other refused, the colours changed at every frame for as long as video memory stayed full.
    // Until every slot has its image again (degraded), none copies: one slot copying and the other not would still
    // change the colours from frame to frame.
    static unsigned skip;
    static int degraded;
    if (skip) {
        skip--;
        return VK_NULL_HANDLE;
    }
    if (e->image && (e->format != format || e->width != w || e->height != h)) {
        // present_image waited this slot's fence before recording or replacing its image.
        vmaDestroyImage(c->vma, e->image, e->allocation);
        memset(e, 0, sizeof *e);
    }
    if (!e->image) {
        VkImageCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D,
            .format = format, .extent = {(uint32_t)w, (uint32_t)h, 1}, .mipLevels = 1, .arrayLayers = 1,
            .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
            .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_SAMPLED_BIT,
            .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED};
        VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE};
        VkResult r = vmaCreateImage(c->vma, &ii, &ai, &e->image, &e->allocation, NULL);
        if (r != VK_SUCCESS) {
            // Age of Decomp: with video memory full the frames go out from their source as it is, nothing recorded here
            // (their colours may be off), for the next 120 presents (skip, above). It was rt_fatal.
            static int logged;
            if (log_some(&logged))
                rt_log("gfx: encoded present image %dx%d format %d failed (%d, %d times): the source as it is for 2 s",
                       w, h, (int)format, (int)r, logged);
            memset(e, 0, sizeof *e);
            skip = 120;
            degraded = 1;
            return VK_NULL_HANDLE;
        }
        e->format = format;
        e->width = w;
        e->height = h;
    }
    if (degraded) {
        for (unsigned i = 0; i < FRAMES; i++)
            if (!g_encoded[i].image) return VK_NULL_HANDLE;
        degraded = 0;
    }
    sync_barrier(cb, src, layout, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                 VK_ACCESS_2_MEMORY_WRITE_BIT, VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_READ_BIT);
    sync_barrier(cb, e->image, e->layout, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                 e->layout ? VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT : 0,
                 VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT);
    VkImageCopy region = {.srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .srcOffset = {x, y, 0},
        .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .extent = {(uint32_t)w, (uint32_t)h, 1}};
    vkCmdCopyImage(cb, src, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, e->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
    sync_barrier(cb, src, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, layout, VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                 VK_ACCESS_2_TRANSFER_READ_BIT, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                 VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT);
    sync_barrier(cb, e->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, layout, VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                 VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, VK_ACCESS_2_MEMORY_READ_BIT);
    e->layout = layout;
    return e->image;
}

static int ensure_capture_buffer(void) {
    VkCtx *c = vk_ctx();
    VkDeviceSize need = (VkDeviceSize)g_sc_ext.width * g_sc_ext.height * 4;
    if (g_cap_buf && g_cap_size == need) return 1;
    free_capture();
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = need, .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
                                  .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT | VMA_ALLOCATION_CREATE_MAPPED_BIT};
    VmaAllocationInfo info;
    if (vmaCreateBuffer(c->vma, &bi, &ai, &g_cap_buf, &g_cap_alloc, &info) != VK_SUCCESS) { g_cap_buf = VK_NULL_HANDLE; return 0; }
    g_cap_ptr = info.pMappedData;
    g_cap_size = need;
    return g_cap_ptr != NULL;
}

void vk_thumbs_enable(int n) {
    plat_rmutex_lock(&g_pl);
    if (!g_th_n && n > 0 && (g_th_tag = calloc((size_t)n, sizeof *g_th_tag))) g_th_n = n;
    plat_rmutex_unlock(&g_pl);
}

void vk_thumbs_frame(uint64_t frame) {
    plat_rmutex_lock(&g_pl);
    g_th_frame = frame;
    plat_rmutex_unlock(&g_pl);
}

static void free_thumbs(void) {
    VkCtx *c = vk_ctx();
    if (g_th_img && c) vmaDestroyImage(c->vma, g_th_img, g_th_img_alloc);
    if (g_th_buf && c) vmaDestroyBuffer(c->vma, g_th_buf, g_th_alloc);
    g_th_img = VK_NULL_HANDLE, g_th_buf = VK_NULL_HANDLE, g_th_ptr = NULL;
    if (g_th_tag) memset(g_th_tag, 0, sizeof *g_th_tag * (size_t)g_th_n);
    memset(g_th_pending, 0, sizeof g_th_pending);
}

// The ring and the blit target in the swapchain's format; allocated on the first present, the image again when the
// swapchain format changes. A failure turns the thumbnails off for the session.
static int ensure_thumbs(void) {
    if (!g_th_n || g_th_failed || !g_th_frame) return 0;
    VkCtx *c = vk_ctx();
    if (!g_th_buf) {
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = TH_BYTES * (VkDeviceSize)g_th_n,
                                 .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
        VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
                                      .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT | VMA_ALLOCATION_CREATE_MAPPED_BIT};
        VmaAllocationInfo info;
        if (vmaCreateBuffer(c->vma, &bi, &ai, &g_th_buf, &g_th_alloc, &info) != VK_SUCCESS || !info.pMappedData) {
            if (g_th_buf) vmaDestroyBuffer(c->vma, g_th_buf, g_th_alloc);
            g_th_buf = VK_NULL_HANDLE;
            g_th_failed = 1;
            rt_log("gfx: flight thumbnails off: no host-visible ring of %llu MB", (unsigned long long)(bi.size >> 20));
            return 0;
        }
        g_th_ptr = info.pMappedData;
    }
    // an HDR10 swapchain blits into RGBA8: its PQ codes, flat-looking but readable as bytes
    VkFormat tf = g_sc_hdr ? VK_FORMAT_R8G8B8A8_UNORM : g_sc_fmt;
    if (g_th_img && g_th_fmt != tf) {
        vmaDestroyImage(c->vma, g_th_img, g_th_img_alloc);   // the previous present's fence was waited for: idle
        g_th_img = VK_NULL_HANDLE;
    }
    if (!g_th_img) {
        VkImageCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = tf,
                                .extent = {FLIGHT_THUMB_W, FLIGHT_THUMB_H, 1}, .mipLevels = 1, .arrayLayers = 1,
                                .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
                                .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT,
                                .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED};
        VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_DEVICE};
        if (vmaCreateImage(c->vma, &ci, &ai, &g_th_img, &g_th_img_alloc, NULL) != VK_SUCCESS) {
            g_th_img = VK_NULL_HANDLE;
            g_th_failed = 1;
            rt_log("gfx: flight thumbnails off: no %ux%u image", FLIGHT_THUMB_W, FLIGHT_THUMB_H);
            return 0;
        }
        g_th_fmt = tf;
    }
    return 1;
}

// dst (TRANSFER_SRC, the swapchain image just written) -> thumbnail image -> ring slot of g_th_frame.
static void record_thumb(VkCommandBuffer cb, VkImage dst, unsigned fence_slot) {
    uint64_t f = g_th_frame;
    unsigned ring = (unsigned)(f % (uint64_t)g_th_n);
    g_th_tag[ring] = 0;   // under g_pl: vk_thumbs_read no longer hands this slot out
    sync_barrier(cb, g_th_img, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                 0, VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT);
    VkImageBlit region = {
        .srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .srcOffsets = {{0, 0, 0}, {(int)g_sc_ext.width, (int)g_sc_ext.height, 1}},
        .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .dstOffsets = {{0, 0, 0}, {FLIGHT_THUMB_W, FLIGHT_THUMB_H, 1}}};
    vkCmdBlitImage(cb, dst, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, g_th_img, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region,
                   VK_FILTER_LINEAR);
    sync_barrier(cb, g_th_img, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                 VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                 VK_ACCESS_2_TRANSFER_READ_BIT);
    VkBufferImageCopy bc = {.bufferOffset = TH_BYTES * ring, .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                            .imageExtent = {FLIGHT_THUMB_W, FLIGHT_THUMB_H, 1}};
    vkCmdCopyImageToBuffer(cb, g_th_img, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, g_th_buf, 1, &bc);
    VkMemoryBarrier2 mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2, .srcStageMask = VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                           .srcAccessMask = VK_ACCESS_2_TRANSFER_WRITE_BIT, .dstStageMask = VK_PIPELINE_STAGE_2_HOST_BIT,
                           .dstAccessMask = VK_ACCESS_2_HOST_READ_BIT};
    VkDependencyInfo d = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &mb};
    vkCmdPipelineBarrier2(cb, &d);
    g_th_pending[fence_slot] = f;
    g_th_frame = 0;
}

int vk_thumbs_read(uint64_t frame, uint8_t *rgba) {
    int ok = 0;
    plat_rmutex_lock(&g_pl);
    if (g_th_n && g_th_ptr && frame) {
        unsigned ring = (unsigned)(frame % (uint64_t)g_th_n);
        if (g_th_tag[ring] == frame) {
            VkCtx *c = vk_ctx();
            // Age of Decomp: pixels the host may not see yet are not handed out (before, they were whatever the
            // invalidation said)
            if (vmaInvalidateAllocation(c->vma, g_th_alloc, TH_BYTES * ring, TH_BYTES) == VK_SUCCESS) {
                memcpy(rgba, g_th_ptr + TH_BYTES * ring, TH_BYTES);
                ok = g_th_fmt == VK_FORMAT_B8G8R8A8_UNORM || g_th_fmt == VK_FORMAT_B8G8R8A8_SRGB ? 2 : 1;
            }
        }
    }
    plat_rmutex_unlock(&g_pl);
    if (ok == 2)
        for (size_t i = 0; i < TH_BYTES; i += 4) {
            uint8_t t = rgba[i];
            rgba[i] = rgba[i + 2], rgba[i + 2] = t;
        }
    return ok != 0;
}

void vk_present_capture(int on) {
    plat_rmutex_lock(&g_pl);
    g_capture = on;
    if (!on) g_cap_valid = 0;
    plat_rmutex_unlock(&g_pl);
}

int vk_present_captured(const uint8_t **px, int *w, int *h, VkFormat *fmt) {
    plat_rmutex_lock(&g_pl);
    int ok = g_cap_valid;
    if (ok) { *px = g_cap_ptr; *w = g_cap_w; *h = g_cap_h; *fmt = g_sc_fmt; }
    plat_rmutex_unlock(&g_pl);
    return ok;
}

// The captured swapchain image as a PNG (the menu's test hook), RGBA with opaque alpha.
static void save_capture(const char *path) {
    size_t n = (size_t)g_cap_w * (size_t)g_cap_h * 4;
    uint8_t *px = malloc(n);
    if (!px) return;
    int bgra = g_sc_fmt == VK_FORMAT_B8G8R8A8_UNORM || g_sc_fmt == VK_FORMAT_B8G8R8A8_SRGB;
    if (g_sc_hdr) vk_hdr_to_srgb8(g_cap_ptr, px, n / 4, g_sc_fmt == VK_FORMAT_A2R10G10B10_UNORM_PACK32);
    else for (size_t i = 0; i < n; i += 4) {
        px[i] = g_cap_ptr[i + (bgra ? 2 : 0)];
        px[i + 1] = g_cap_ptr[i + 1];
        px[i + 2] = g_cap_ptr[i + (bgra ? 0 : 2)];
        px[i + 3] = 255;
    }
    rt_write_png(path, px, (uint32_t)g_cap_w, (uint32_t)g_cap_h);
    free(px);
    rt_log("gfx: menu test shot %s (%dx%d)", path, g_cap_w, g_cap_h);
}

// The rectangle {x, y, w, h} of a dw x dh swapchain image the cw x ch picture goes into: the whole image with
// TOTK_ASPECT=stretch, else (fit, the default) the largest one of the picture's own aspect ratio, centred (a 16:9 picture
// on the Steam Deck's 1280x800 screen gets bars of 40 rows above and below; a 16:9 picture in a 21:9 window, bars at the
// sides).
void gfx_fit_rect(int cw, int ch, int dw, int dh, int out[4]) {
    out[0] = out[1] = 0, out[2] = dw, out[3] = dh;
    if (cw <= 0 || ch <= 0 || !strcmp(cfg_value("TOTK_ASPECT"), "stretch")) return;
    if ((int64_t)dw * ch > (int64_t)dh * cw) out[2] = (int)(((int64_t)dh * cw + ch / 2) / ch);   // window wider: pillarbox
    else out[3] = (int)(((int64_t)dw * ch + cw / 2) / cw);                                        // taller: letterbox
    // A side of the window's parity keeps the two bars equal; a picture one pixel short of the window fills it
    out[2] += (dw - out[2]) & 1, out[3] += (dh - out[3]) & 1;
    out[0] = (dw - out[2]) / 2, out[1] = (dh - out[3]) / 2;
}

// Age of Decomp: a frame given up after its image was acquired (its recording or submit failed, its fence could not be
// reset, or the image is one the swapchain did not say it had). Its acquire semaphore was signalled for it: an empty
// batch waits it, and signals the slot's fence when that fence was reset (fence_reset), so the slot's next frame finds
// both as it expects. When that batch fails, the reset fence stays unsignalled with nothing to signal it: the slot's
// next frame neither waits for it nor resets it (g_fence_fresh). The semaphore, still signalled or waited without a
// fence, gets a new one in its place and is spent: destroyed once the device was idle and the swapchain it was acquired
// for went (reclaim_spent). When no new one can be made, the slot keeps it and its next frame first finishes with it
// (finish_acquire: a batch that waits it, then a wait for the queue); before round 5 of the 2026-12-03 audit that case,
// and a reset fence's batch that failed with no new fence, ended the game. What this frame's recording published goes
// back: the sRGB copy's layout, the thumbnail. The acquired image is not presented: it is held until a new swapchain
// takes it back. After eight frames given up in a row, the swapchain is made again only every 30th present (g_skip):
// before, a refusal that lasted waited for the device and made a swapchain at every frame. Called with g_pl held.
enum { ACQ_CLEAN, ACQ_SIGNALLED, ACQ_WAITED };
static uint8_t g_acq_state[FRAMES];     // what the slot's acquire semaphore still needs before an acquire signals it
static uint8_t g_fence_fresh[FRAMES];   // the slot's fence is reset and nothing was submitted with it since
static VkSemaphore g_spent_acquire[16];
static int g_spent_n;
static void reclaim_spent(VkCtx *c) {   // the device was idle and the swapchains of the spent semaphores' acquires went
    for (; g_spent_n > 0; g_spent_n--) vkDestroySemaphore(c->device, g_spent_acquire[g_spent_n - 1], NULL);
}
static VkResult acquire_wait_batch(VkCtx *c, unsigned slot, VkFence fence) {   // an empty batch that waits the semaphore
    VkSemaphoreSubmitInfo wait = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO, .semaphore = g_acquire[slot],
                                  .stageMask = VK_PIPELINE_STAGE_2_TRANSFER_BIT};
    VkSubmitInfo2 none = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO_2, .waitSemaphoreInfoCount = 1,
                          .pWaitSemaphoreInfos = &wait};
    vk_queue_lock();
    VkResult e = vkQueueSubmit2(c->gfx_queue, 1, &none, fence);
    vk_queue_unlock();
    return e;
}
static void abandon_frame(VkCtx *c, unsigned slot, VkResult why, int fence_reset) {
    vk_device_fault_report(why);
    g_encoded[slot].layout = VK_IMAGE_LAYOUT_UNDEFINED;
    g_th_pending[slot] = 0;
    g_sc_held++;
    stale("a frame was given up");
    if (++g_given_up >= 8) g_skip = 30;
    VkResult e = g_fail_recovery ? (g_fail_recovery = 0, VK_ERROR_OUT_OF_DEVICE_MEMORY)   // TOTK_PRESENT_FAIL=double
                                 : acquire_wait_batch(c, slot, fence_reset ? g_fence[slot] : VK_NULL_HANDLE);
    if (e == VK_ERROR_DEVICE_LOST) return vk_device_fault_report(e);   // nothing runs any more: the slot stays as it is
    if (fence_reset) g_fence_fresh[slot] = e != VK_SUCCESS;   // the batch signals the reset fence, or nothing does
    if (e == VK_SUCCESS && fence_reset) return;   // the fence tells the slot's next frame when the wait has run
    if (g_spent_n == (int)(sizeof g_spent_acquire / sizeof *g_spent_acquire)) {
        // Sixteen frames given up with no new swapchain between them: one wait for the device lets them go now.
        vk_queue_lock();
        VkResult idle = vk_device_idle(c->device);
        vk_queue_unlock();
        if (idle == VK_SUCCESS && g_sc) {
            drop_swapchain_images(c);
            aod_fg_destroy_swapchain(c->device, g_sc);
            g_sc = VK_NULL_HANDLE;
            g_sc_held = 0;
            reclaim_spent(c);
        }
    }
    VkSemaphoreCreateInfo semi = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO};
    VkSemaphore acquire = VK_NULL_HANDLE;
    if (g_spent_n < (int)(sizeof g_spent_acquire / sizeof *g_spent_acquire) &&
        vkCreateSemaphore(c->device, &semi, NULL, &acquire) == VK_SUCCESS) {
        g_spent_acquire[g_spent_n++] = g_acquire[slot];
        g_acquire[slot] = acquire;
        return;
    }
    g_acq_state[slot] = e == VK_SUCCESS ? ACQ_WAITED : ACQ_SIGNALLED;
    static int told;
    if (log_some(&told))
        rt_log("gfx: a given-up frame's semaphore could not be replaced (%d times): its slot finishes with it first", told);
}
// The slot's acquire semaphore that abandon_frame kept, made ready for an acquire again: a batch waits it if it is still
// signalled, then the queue is waited for (that batch had no fence). 0 while it cannot be: the frame is skipped.
static int finish_acquire(VkCtx *c, unsigned slot) {
    if (g_acq_state[slot] == ACQ_SIGNALLED) {
        VkResult e = acquire_wait_batch(c, slot, VK_NULL_HANDLE);
        vk_device_fault_report(e);
        if (e != VK_SUCCESS) return 0;
        g_acq_state[slot] = ACQ_WAITED;
    }
    if (g_acq_state[slot] == ACQ_WAITED) {
        vk_queue_lock();
        VkResult e = vkQueueWaitIdle(c->gfx_queue);
        vk_queue_unlock();
        vk_device_fault_report(e);
        if (e != VK_SUCCESS) return 0;
        g_acq_state[slot] = ACQ_CLEAN;
    }
    return 1;
}

static void present_image(VkImage src, VkImageLayout layout, VkFormat fmt, int w, int h, const int crop[4], int defer) {
    int general = layout == VK_IMAGE_LAYOUT_GENERAL;
    gfx_window_start();
    VkCtx *c = vk_ctx();
    plat_rmutex_lock(&g_pl);
    flip_locked();
    if (present_fail_armed("swapchain")) stale("a test");
    if (g_suboptimal && kern_now_ns() >= g_suboptimal_ns) {
        g_suboptimal = 0, g_suboptimal_ns = kern_now_ns() + 1000000000ull;
        stale("the driver called the last one suboptimal");
    }
    if (g_sc && plat_xchg32(&g_display_changed, 0)) {   // HDR switched in the system: no message of its own, and the
        VkSurfaceFormatKHR fmts[64], sf;                // swapchain stayed SDR (or HDR10) until something else renewed it
        VkResult rf;
        uint32_t nf = surface_formats(c, fmts, &rf);
        if (nf && vk_hdr_surface_format(fmts, nf, &sf) != g_sc_hdr) stale("the screen's HDR was switched");
    }
    if (!g_sc || plat_cas32(&g_dirty, 0, 0)) {
        // Age of Decomp: images that given-up frames still hold come back only with a new swapchain: while it cannot be
        // made, the frame is skipped, where before the old swapchain was acquired from again.
        // After eight frames given up in a row, a new swapchain is tried only every 30th present (abandon_frame).
        if (g_skip && (!g_sc || g_sc_held)) {
            g_skip--;
            goto out;
        }
        if (!wsys_minimized() && !create_swapchain() && (!g_sc || g_sc_held)) {
            if (++g_given_up >= 8) g_skip = 30;
            goto out;
        }
    }
    if (wsys_minimized() || !g_sc) goto out;

    unsigned slot = g_frame % FRAMES;
    // a fence reset by a frame given up, with nothing submitted since: nothing would signal it, and it is reset already
    VkResult fw = g_fence_fresh[slot] ? VK_SUCCESS : vkWaitForFences(c->device, 1, &g_fence[slot], VK_TRUE, 5000000000ull);
    if (fw != VK_SUCCESS) {
        vk_device_fault_report(fw);   // Age of Decomp: a lost device is reported as one, not as a timeout
        static int told;
        if (log_some(&told)) rt_log("gfx: present fence wait %s (%d, %d times)", fw == VK_TIMEOUT ? "timed out" : "failed",
                                    (int)fw, told);
        goto out;
    }
    uint64_t tv[2];
    if (g_ts_on[slot] && vkGetQueryPoolResults(c->device, g_ts_pool, 2 * slot, 2, sizeof tv, tv, sizeof tv[0],
                                               VK_QUERY_RESULT_64_BIT) == VK_SUCCESS && tv[1] >= tv[0])
        perf_present_gpu((uint64_t)((double)(tv[1] - tv[0]) * g_ts_period));
    g_ts_on[slot] = 0;
    if (!finish_acquire(c, slot)) goto out;
    uint32_t idx = 0;
    uint32_t fg_frame = g_fg_next;   // the game's frame this image shows (vk_present_frame), 0 when none was named
    g_fg_next = 0;
    VkResult r = aod_fg_acquire(c->device, g_sc, 1000000000ull, g_acquire[slot], VK_NULL_HANDLE, &idx);
    if (r == VK_ERROR_OUT_OF_DATE_KHR) {
        stale("the driver called the last one out of date");
        if (!create_swapchain()) goto out;
        r = aod_fg_acquire(c->device, g_sc, 1000000000ull, g_acquire[slot], VK_NULL_HANDLE, &idx);
    }
    vk_device_fault_report(r);
    static unsigned no_image;   // acquires in a row that gave none
    if (r != VK_SUCCESS && r != VK_SUBOPTIMAL_KHR) {   // lost, not ready: skip the frame
        present_trouble("vkAcquireNextImageKHR", r);
        if (r == VK_ERROR_SURFACE_LOST_KHR) surface_lost();
        // Age of Decomp: eight in a row, and every sixtieth after that, get a new swapchain, where the frames were skipped
        // for good. One that only takes its time (a wait of a second each) may belong to a window that a Wayland desktop
        // does not show: those go on waiting, unless the window is in front.
        else if (++no_image % 60 == 8 && ((r != VK_TIMEOUT && r != VK_NOT_READY) || gfx_window_focused()))
            stale("no image came for eight frames");
        goto out;
    }
    no_image = 0;
    if (r == VK_SUBOPTIMAL_KHR) g_suboptimal = 1;
    int fail_all = 0;   // TOTK_PRESENT_FAIL=resetall: the new fence cannot be made either
    r = present_fail("reset") || (fail_all = present_fail("resetall")) ? VK_ERROR_OUT_OF_DEVICE_MEMORY
                                                                       : g_fence_fresh[slot] ? VK_SUCCESS
                                                                       : vkResetFences(c->device, 1, &g_fence[slot]);
    if (r != VK_SUCCESS) {
        // Age of Decomp: the fence keeps its signal (it is in use by nothing: its wait just returned). A new unsignalled
        // fence takes its place; when that cannot be made either, the frame is given up with the old one kept, its
        // semaphore consumed by a batch without a fence. Before, any failure here ended the game.
        vk_device_fault_report(r);
        if (r == VK_ERROR_DEVICE_LOST) goto out;
        VkFenceCreateInfo fi = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        VkFence fresh = VK_NULL_HANDLE;
        VkResult rc = fail_all ? VK_ERROR_OUT_OF_HOST_MEMORY : vkCreateFence(c->device, &fi, NULL, &fresh);
        static int told;
        if (told++ < 4)
            rt_log("gfx: present fence reset failed (%d): %s", (int)r,
                   rc == VK_SUCCESS ? "a new fence took its place" : "no new fence either: the frame is given up");
        if (rc != VK_SUCCESS) {
            abandon_frame(c, slot, r, 0);
            goto out;
        }
        vkDestroyFence(c->device, g_fence[slot], NULL);
        g_fence[slot] = fresh;
    }
    if (idx >= g_sc_n) {
        // Age of Decomp: an image the swapchain did not say it had has no view nor semaphore: it cannot be drawn into
        static int told;
        if (!told++) rt_log("gfx: the swapchain gave image %u of the %u it said it had: skipped", idx, g_sc_n);
        abandon_frame(c, slot, VK_ERROR_OUT_OF_HOST_MEMORY, 1);
        goto out;
    }
    if (g_sc_hdr && !aod_fg_ready()) vk_hdr_metadata(g_sc, 0);   // a changed peak or white goes to the display
    if (g_th_pending[slot]) {   // that fence has signalled: the thumbnail its submission wrote is complete
        g_th_tag[g_th_pending[slot] % (uint64_t)g_th_n] = g_th_pending[slot];
        g_th_pending[slot] = 0;
    }

    int cx = 0, cy = 0, cw = w, ch = h;
    if (crop && crop[2] > 0 && crop[3] > 0) { cx = crop[0]; cy = crop[1]; cw = crop[2]; ch = crop[3]; }
    if (cx < 0) cx = 0;
    if (cy < 0) cy = 0;
    if (cx + cw > w) cw = w - cx;
    if (cy + ch > h) ch = h - cy;
    if (cw <= 0 || ch <= 0) rt_fatal("gfx: invalid present crop %d,%d %dx%d in %dx%d", cx, cy, cw, ch, w, h);
    window_settings_live();
    // The menu overlay: laid out before recording (its first frame starts the ImGui back end and uploads the font)
    const char *menu_shot = NULL;
    // Age of Decomp (round 8): with HDR the menu draws into an RGBA8 picture of the swapchain's size; it is made once
    // the game shows pictures, as the menu's own set-up (menu.cpp warm_up), not at the menu's first opening. One try
    // per size; TOTK_MENU_EARLY=0 leaves it to the opening.
    static uint32_t hdr_ui_tried;   // width << 16 | height of the last try
    uint32_t hdr_ui_size = g_sc_ext.width << 16 | (g_sc_ext.height & 0xffff);
    if (g_sc_hdr && hdr_ui_tried != hdr_ui_size && __atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED) >= 120 &&
        menu_early()) {
        hdr_ui_tried = hdr_ui_size;
        int made = vk_hdr_ui_prepare(g_sc_ext.width, g_sc_ext.height);
        rt_log("gfx: the menu's HDR target (%ux%u) %s", g_sc_ext.width, g_sc_ext.height,
               made ? "made ahead" : "could not be made ahead: the menu makes it when it opens");
    }
    MenuTarget mt = {c->instance, c->phys, c->device, c->gfx_family, c->gfx_queue,
                     g_sc_hdr ? VK_FORMAT_R8G8B8A8_UNORM : g_sc_fmt, g_sc_ext.width, g_sc_ext.height, cw, ch, g_scaler};
    int overlay = g_sc_view[idx] &&
                  menu_overlay_frame(__atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED), &mt, &menu_shot);
    int cap = (g_capture || menu_shot) && ensure_capture_buffer();
    int thumb = g_th_n && ensure_thumbs();

    VkCommandBuffer cb = g_cb[slot];
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
                                   .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    r = vkResetCommandBuffer(cb, 0);
    if (r == VK_SUCCESS) r = vkBeginCommandBuffer(cb, &bi);
    if (r == VK_SUCCESS && present_fail("begin")) r = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    if (r != VK_SUCCESS) {   // Age of Decomp: nothing is recorded into a command buffer that did not begin
        static int told;
        if (log_some(&told)) rt_log("gfx: present command buffer could not begin (%d, %d times)", (int)r, told);
        if (overlay) menu_overlay_not_drawn();   // the menu laid this frame out; it counts frames that never showed
        abandon_frame(c, slot, r, 1);
        goto out;
    }
    if (perf_gpu_timing() && !g_ts_state) g_ts_state = (g_ts_pool = vk_ts_pool(FRAMES, &g_ts_period)) ? 1 : -1;
    int timed = perf_gpu_timing() && g_ts_state > 0;
    if (timed) {
        vkCmdResetQueryPool(cb, g_ts_pool, 2 * slot, 2);
        vkCmdWriteTimestamp(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, g_ts_pool, 2 * slot);
    }
    uint64_t crumb = __atomic_load_n(&gfx_counters.frames, __ATOMIC_RELAXED);
    vk_crumb(cb, VK_CRUMB_PRESENT, crumb);
    VkFormat encoded = encoded_format(fmt);
    if (encoded) {
        VkImage converted = encoded_source(cb, slot, src, layout, encoded, cx, cy, cw, ch);
        if (converted) {
            src = converted;
            fmt = encoded;
            w = cw; h = ch; cx = cy = 0;
        }
    }
    VkImage dst = g_sc_img[idx];
    sync_barrier(cb, dst, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_PIPELINE_STAGE_2_TRANSFER_BIT, 0,
                 VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT);
    const int rect0[4] = {cx, cy, cw, ch};
    const int *rect = rect0;
    // SMAA (TOTK_ANTIALIASING, vk_smaa.c) on the game-resolution picture; its result takes the game image's place below
    VkImage smaa = VK_NULL_HANDLE;
    VkFormat smaa_fmt = fmt;
    const int srect[4] = {0, 0, cw, ch};
    if (general && vk_smaa_record(cb, src, fmt, rect, 0, &smaa, &smaa_fmt)) {
        src = smaa;
        fmt = smaa_fmt;
        rect = srect;
    }
    int to[4];   // where the picture goes in the swapchain image: {x, y, w, h}
    gfx_fit_rect(cw, ch, (int)g_sc_ext.width, (int)g_sc_ext.height, to);
    if (to[2] != (int)g_sc_ext.width || to[3] != (int)g_sc_ext.height) {   // black bars beside or above and below it
        VkClearColorValue black = {.float32 = {0, 0, 0, 1}};
        VkImageSubresourceRange all = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        vkCmdClearColorImage(cb, dst, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &black, 1, &all);
        sync_barrier(cb, dst, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                     VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                     VK_ACCESS_2_TRANSFER_WRITE_BIT);
    }
    // Colour adjustment (TOTK_COLOR_*, vk_color.c), or on an HDR10 swapchain the PQ encode (vk_hdr.c; the adjustment is
    // for SDR): a copy of the crop takes the game image's place below. The picture holds sRGB-encoded values (the
    // game's display-encoded bytes, through a UNORM format or an RGBA16F copy of them) unless the format decodes.
    int srgb_codes = fmt != VK_FORMAT_R8G8B8A8_SRGB && fmt != VK_FORMAT_B8G8R8A8_SRGB;
    VkImage graded = !general ? VK_NULL_HANDLE : g_sc_hdr ? vk_hdr_encode(cb, slot, src, fmt, srgb_codes, rect)
                                                         : vk_color_record(cb, slot, src, fmt, rect);
    const int grect[4] = {0, 0, cw, ch};
    VkImage psrc = graded ? graded : src;
    VkFormat pfmt = graded ? VK_FORMAT_R16G16B16A16_SFLOAT : fmt;
    const int *prect = graded ? grect : rect;
    // FSR or Lanczos (TOTK_UPSCALER) when the picture's rectangle is larger than the crop; else the bilinear blit
    int fsr = general ? vk_fsr_record(cb, slot, psrc, pfmt, graded || smaa ? cw : w, graded || smaa ? ch : h, prect, dst, to) : 0;
    g_scaler = fsr == 2 ? 3 : fsr ? 2 : cw != to[2] || ch != to[3];
    if (!fsr) {
        if (general)   // a GENERAL source (vk_texture.c images): earlier submissions' writes become visible to the blit here
            sync_barrier(cb, psrc, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_GENERAL, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
                         VK_ACCESS_2_MEMORY_WRITE_BIT, VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_READ_BIT);
        VkImageBlit region = {
            .srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
            .srcOffsets = {{prect[0], prect[1], 0}, {prect[0] + cw, prect[1] + ch, 1}},
            .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .dstOffsets = {{to[0], to[1], 0}, {to[0] + to[2], to[1] + to[3], 1}}};
        vkCmdBlitImage(cb, psrc, general ? VK_IMAGE_LAYOUT_GENERAL : VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, dst,
                       VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region, VK_FILTER_LINEAR);
        if (general)   // later submissions that write the source wait for the blit's read
            sync_barrier(cb, psrc, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_GENERAL, VK_PIPELINE_STAGE_2_TRANSFER_BIT, 0,
                         VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, 0);
    }
    // last: the image's layout, and the stage and access of its last write, as each step leaves it
    VkImageLayout last = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
    VkPipelineStageFlags2 last_stage = VK_PIPELINE_STAGE_2_TRANSFER_BIT;
    VkAccessFlags2 last_write = VK_ACCESS_2_TRANSFER_WRITE_BIT;
    // HDR10: the menu goes into vk_hdr.c's RGBA8 image, which is then blended onto the swapchain image at its white
    VkImageView menu_view = overlay && g_sc_hdr ? vk_hdr_ui_target(cb, g_sc_ext.width, g_sc_ext.height) : VK_NULL_HANDLE;
    if (overlay && g_sc_hdr && !menu_view) overlay = 0, menu_overlay_not_drawn();   // Age of Decomp: the menu knows
    if (overlay) {
        sync_barrier(cb, dst, last, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, last_stage, last_write,
                     VK_PIPELINE_STAGE_2_COLOR_ATTACHMENT_OUTPUT_BIT,
                     VK_ACCESS_2_COLOR_ATTACHMENT_READ_BIT | VK_ACCESS_2_COLOR_ATTACHMENT_WRITE_BIT);
        VkRenderingAttachmentInfo ca = {.sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO,
                                        .imageView = menu_view ? menu_view : g_sc_view[idx],
                                        .imageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
                                        .loadOp = menu_view ? VK_ATTACHMENT_LOAD_OP_CLEAR : VK_ATTACHMENT_LOAD_OP_LOAD,
                                        .storeOp = VK_ATTACHMENT_STORE_OP_STORE};
        VkRenderingInfo ri = {.sType = VK_STRUCTURE_TYPE_RENDERING_INFO, .renderArea = {{0, 0}, g_sc_ext}, .layerCount = 1,
                              .colorAttachmentCount = 1, .pColorAttachments = &ca};
        vkCmdBeginRendering(cb, &ri);
        menu_overlay_draw(cb);
        vkCmdEndRendering(cb);
        if (menu_view) vk_hdr_ui_compose(cb, g_sc_view[idx], g_sc_fmt, g_sc_ext.width, g_sc_ext.height);
        last = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
        last_stage = VK_PIPELINE_STAGE_2_COLOR_ATTACHMENT_OUTPUT_BIT;
        last_write = VK_ACCESS_2_COLOR_ATTACHMENT_WRITE_BIT;
    }
    if (cap) {
        sync_barrier(cb, dst, last, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, last_stage, last_write,
                     VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_READ_BIT);
        VkBufferImageCopy bc = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                                .imageExtent = {g_sc_ext.width, g_sc_ext.height, 1}};
        vkCmdCopyImageToBuffer(cb, dst, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, g_cap_buf, 1, &bc);
        // Age of Decomp: the copy's writes are made visible to the host's reads after the fence (below); before, only
        // the thumbnail's path recorded this dependency, so with thumbnails off the capture had none.
        VkMemoryBarrier2 host = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2, .srcStageMask = VK_PIPELINE_STAGE_2_TRANSFER_BIT,
                                 .srcAccessMask = VK_ACCESS_2_TRANSFER_WRITE_BIT, .dstStageMask = VK_PIPELINE_STAGE_2_HOST_BIT,
                                 .dstAccessMask = VK_ACCESS_2_HOST_READ_BIT};
        VkDependencyInfo hd = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &host};
        vkCmdPipelineBarrier2(cb, &hd);
        g_cap_valid = 0;   // Age of Decomp: the buffer is being written again: no reader until its fence (below)
        last = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        last_stage = VK_PIPELINE_STAGE_2_TRANSFER_BIT;
        last_write = 0;
    }
    if (thumb) {
        if (last != VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL)
            sync_barrier(cb, dst, last, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, last_stage, last_write,
                         VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_READ_BIT);
        last = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        last_stage = VK_PIPELINE_STAGE_2_TRANSFER_BIT;
        last_write = 0;
        record_thumb(cb, dst, slot);
    }
    // With frame generation the image is Streamline's own, which it copies to the real swapchain image: it takes it
    // as a transfer source, not as an image ready to present (Vulkan's validation says so of its commands).
    sync_barrier(cb, dst, last, aod_fg_ready() ? VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL : VK_IMAGE_LAYOUT_PRESENT_SRC_KHR,
                 last_stage, last_write, VK_PIPELINE_STAGE_2_NONE, 0);
    vk_crumb(cb, VK_CRUMB_PRESENT_END, crumb);
    if (timed) vkCmdWriteTimestamp(cb, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, g_ts_pool, 2 * slot + 1);
    VkResult ended = present_fail("end") ? VK_ERROR_OUT_OF_DEVICE_MEMORY : vkEndCommandBuffer(cb);   // Age of Decomp: a command buffer that did not end is not submitted

    VkSemaphoreSubmitInfo wait = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO, .semaphore = g_acquire[slot],
                                  .stageMask = VK_PIPELINE_STAGE_2_TRANSFER_BIT};
    VkSemaphoreSubmitInfo sig = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO, .semaphore = g_render_done[idx],
                                 .stageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT};
    VkCommandBufferSubmitInfo cbi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO, .commandBuffer = cb};
    VkSubmitInfo2 si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO_2, .waitSemaphoreInfoCount = 1, .pWaitSemaphoreInfos = &wait,
                        .commandBufferInfoCount = 1, .pCommandBufferInfos = &cbi, .signalSemaphoreInfoCount = 1,
                        .pSignalSemaphoreInfos = &sig};
    vk_queue_lock();
    r = ended != VK_SUCCESS     ? ended
        : present_fail("submit") || (g_fail_recovery = present_fail("double")) ? VK_ERROR_OUT_OF_DEVICE_MEMORY
                                 : vkQueueSubmit2(c->gfx_queue, 1, &si, g_fence[slot]);
    vk_queue_unlock();
    if (r == VK_SUCCESS) {
        g_fence_fresh[slot] = 0;
        g_ts_on[slot] = (uint8_t)timed;
        g_flip_on = 1;
        g_flip_idx = idx;
        // Frames are generated up to this one only when it is the game's picture alone: our menu over it is no moving
        // scene.
        g_flip_fg = (AodFgPresent){.frame = fg_frame, .generate = !menu_is_open(),
                                   .width = g_sc_ext.width, .height = g_sc_ext.height, .format = g_sc_fmt,
                                   .images = g_sc_n, .rect = {to[0], to[1], to[2], to[3]}};
        if (!defer) flip_locked();
    } else {
        vk_device_fault_report(r);
        static int told;
        if (log_some(&told)) rt_log("gfx: present submit failed (%d, %d times)", (int)r, told);
        if (overlay) menu_overlay_not_drawn();   // recorded with the menu, never run
        abandon_frame(c, slot, r, 1);   // a failed submit leaves nothing pending: the slot is made whole again
    }
    g_frame++;
    if (cap && r == VK_SUCCESS) {
        // Age of Decomp: the capture is complete only when its submission ran and its fence signalled.
        if (vkWaitForFences(c->device, 1, &g_fence[slot], VK_TRUE, 5000000000ull) == VK_SUCCESS) {
            if (vmaInvalidateAllocation(c->vma, g_cap_alloc, 0, VK_WHOLE_SIZE) != VK_SUCCESS) goto out;
            g_cap_w = (int)g_sc_ext.width;
            g_cap_h = (int)g_sc_ext.height;
            g_cap_valid = 1;
            if (menu_shot) save_capture(menu_shot);
        } else {
            rt_log("gfx: the frame's capture did not finish; it is not kept");
        }
    }
out:
    plat_rmutex_unlock(&g_pl);
}

void vk_present_image(VkImage src, VkImageLayout layout, VkFormat fmt, int w, int h, const int crop[4]) {
    present_image(src, layout, fmt, w, h, crop, 0);
}

void vk_present_blit(VkImage src, VkImageLayout layout, VkFormat fmt, int w, int h, const int crop[4]) {
    present_image(src, layout, fmt, w, h, crop, 1);
}

void vk_present_flip(void) {
    plat_rmutex_lock(&g_pl);
    flip_locked();
    plat_rmutex_unlock(&g_pl);
}

void vk_present_frame(uint32_t fg_frame) {
    plat_rmutex_lock(&g_pl);
    g_fg_next = fg_frame;
    plat_rmutex_unlock(&g_pl);
}

void gfx_window_resize(int cw, int chh) {
    gfx_window_start();
    wsys_resize(cw, chh);
    plat_rmutex_lock(&g_pl);
    create_swapchain();
    plat_rmutex_unlock(&g_pl);
}

// Called by vk_shutdown before the device goes away; the window and its thread stay.
void gfx_window_release_vk(void) {
    VkCtx *c = vk_ctx();
    plat_rmutex_lock(&g_pl);
    if (c && g_started) {
        vk_queue_lock();
        aod_fg_pause();
        VkResult idle = present_fail("shutdown") ? VK_ERROR_OUT_OF_HOST_MEMORY : vk_device_idle(c->device);
        vk_queue_unlock();
        if (idle != VK_SUCCESS && idle != VK_ERROR_DEVICE_LOST) {
            // Age of Decomp: the GPU may still use what the window and the menu own (a wait that ran out of memory
            // proves nothing finished): they are left to the end of the process, where before they were destroyed in
            // use. A lost device runs nothing any more, so its objects still go. vk_device.c destroy_all does the same.
            rt_log("gfx: the device did not go idle at shutdown (%d): the window's Vulkan objects are left to the "
                   "process's end", (int)idle);
            vk_device_keep_objects();
            g_sc = VK_NULL_HANDLE; g_surface = VK_NULL_HANDLE; g_pool = VK_NULL_HANDLE; g_sc_n = 0; g_spent_n = 0;
            g_flip_on = 0;
            g_started = 0;
            plat_rmutex_unlock(&g_pl);
            return;
        }
        g_flip_on = 0;   // its blit is done (device idle); the swapchain goes away unpresented
        if (g_ts_pool) vkDestroyQueryPool(c->device, g_ts_pool, NULL);
        g_ts_pool = VK_NULL_HANDLE;
        g_ts_state = 0;
        g_ts_period = 0;
        memset(g_ts_on, 0, sizeof g_ts_on);
        menu_vk_release();
        vk_fsr_release();
        vk_smaa_release();
        vk_color_release();
        vk_hdr_release();
        free_capture();
        free_thumbs();
        for (int i = 0; i < FRAMES; i++) {
            if (g_encoded[i].image) vmaDestroyImage(c->vma, g_encoded[i].image, g_encoded[i].allocation);
            memset(&g_encoded[i], 0, sizeof g_encoded[i]);
            vkDestroySemaphore(c->device, g_acquire[i], NULL);
            vkDestroyFence(c->device, g_fence[i], NULL);
        }
        for (uint32_t i = 0; i < g_sc_n; i++) {
            vkDestroySemaphore(c->device, g_render_done[i], NULL);
            if (g_sc_view[i]) vkDestroyImageView(c->device, g_sc_view[i], NULL);
            g_sc_view[i] = VK_NULL_HANDLE;
        }
        if (g_pool) vkDestroyCommandPool(c->device, g_pool, NULL);
        if (g_sc) aod_fg_destroy_swapchain(c->device, g_sc);
        // abandon_frame's replaced semaphores, now that the device is idle and the swapchain of their acquires went
        // (before, they went first: one of the current swapchain's, from a frame given up just before, with its acquire
        // never waited for; tests/hwaoi/test_present_faults.py)
        reclaim_spent(c);
        if (g_surface) aod_fg_destroy_surface(c->instance, g_surface);
        g_sc = VK_NULL_HANDLE; g_surface = VK_NULL_HANDLE; g_pool = VK_NULL_HANDLE; g_sc_n = 0; g_sc_held = 0;
        free(g_sc_img), free(g_sc_view), free(g_render_done);
        g_sc_img = NULL, g_sc_view = NULL, g_render_done = NULL, g_sc_cap = 0;
        g_started = 0;     // the window and its thread stay; the next gfx_window_start makes a new surface
    }
    plat_rmutex_unlock(&g_pl);
}

void gfx_window_start(void) {
    plat_rmutex_lock(&g_start_lock);
    if (!g_started) {
        if (!vk_init()) rt_fatal("gfx: no usable Vulkan device (see the vk: lines above)");
        VkCtx *c = vk_ctx();
        static int opened;
        if (!opened && !(opened = wsys_open())) rt_fatal("gfx: window creation failed");
        g_surface = wsys_surface(c->instance);
        if (!g_surface) rt_fatal("gfx: no Vulkan surface for the window");

        VkCommandPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                       .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = c->gfx_family};
        // Age of Decomp: each result checked: the present cannot run without them (they were used unchecked).
        VkResult made = vkCreateCommandPool(c->device, &pci, NULL, &g_pool);
        if (made != VK_SUCCESS) rt_fatal("gfx: the present's command pool could not be made (%d)", (int)made);
        VkCommandBufferAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = g_pool,
                                          .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = FRAMES};
        made = vkAllocateCommandBuffers(c->device, &ai, g_cb);
        if (made != VK_SUCCESS) rt_fatal("gfx: the present's command buffers could not be made (%d)", (int)made);
        VkFenceCreateInfo fi = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO, .flags = VK_FENCE_CREATE_SIGNALED_BIT};
        VkSemaphoreCreateInfo semi = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO};
        for (int i = 0; i < FRAMES; i++) {
            made = vkCreateFence(c->device, &fi, NULL, &g_fence[i]);
            if (made == VK_SUCCESS) made = vkCreateSemaphore(c->device, &semi, NULL, &g_acquire[i]);
            if (made != VK_SUCCESS) rt_fatal("gfx: the present's fences and semaphores could not be made (%d)", (int)made);
        }
        g_frame = 0;
        memset(g_acq_state, 0, sizeof g_acq_state);
        memset(g_fence_fresh, 0, sizeof g_fence_fresh);
        g_given_up = g_skip = 0;
        g_surface_lost = 0, g_surface_ns = 0;
        g_started = 1;
        plat_rmutex_lock(&g_pl);
        create_swapchain();
        plat_rmutex_unlock(&g_pl);
        int cw = 0, ch = 0;
        wsys_client_size(&cw, &ch);
        rt_log("gfx: window %dx%d at DPI %u, swapchain %ux%u format %d", cw, ch, gfx_window_dpi(), g_sc_ext.width,
               g_sc_ext.height, (int)g_sc_fmt);
    }
    plat_rmutex_unlock(&g_start_lock);
    vsync_ensure();
}
