"""The completion thread's own loop (runtime/vk_sync.c completion_main) when the GPU's timeline reads a value no
submission signalled: after a lost device it must stop before any callback runs for work the GPU never did (the
"GPU QUADS indirect conversion not written" lines before every lost device in GitHub #16 and #64), and keep running
callbacks in order on a working device. The function is taken from the runtime's source and run against stubs: no
GPU, no Vulkan loader, only the Vulkan headers.

A wait or a counter read that found no memory is no lost device: it is made again for 20 s, and what ends the game then
says memory (up to 0.4.5 the first one ended it, with "device lost?"). A lost device ends the game with 72
(vk_device.c vk_device_fault_report, dispatch.c rt_fatal), and a message box says so when no launcher waits to."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
INCLUDE = aod_toolchain.GPU_DEPS / "include"
EXE = aod_toolchain.EXE


def function(source: str, start: str) -> str:
    begin = source.index(start)
    at = source.index("{", begin) + 1
    depth = 1
    while depth:
        depth += (source[at] == "{") - (source[at] == "}")
        at += 1
    return source[begin:at]


FIXTURE = r'''
#ifdef _WIN32
#include <windows.h>
static DWORD WINAPI windows_thread(LPVOID fn) { return ((void (*)(void))fn)(), 0; }
static void start_thread(void (*fn)(void)) { CreateThread(NULL, 0, windows_thread, (void *)fn, 0, NULL); }
static void sleep_ms(unsigned ms) { Sleep(ms); }
#else
#include <pthread.h>
#include <time.h>
static void *posix_thread(void *fn) { return ((void (*)(void))fn)(), NULL; }
static void start_thread(void (*fn)(void)) { pthread_t t; pthread_create(&t, NULL, posix_thread, (void *)fn); }
static void sleep_ms(unsigned ms) { nanosleep(&(struct timespec){.tv_sec = ms / 1000, .tv_nsec = ms % 1000 * 1000000l}, NULL); }
#endif
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>
#include "ui_text.h"

#define RT_EXIT_DEVICE_LOST 72
typedef struct { VkDevice device; VkPhysicalDevice phys; VkSemaphore timeline; void *vma; int has_device_fault; } VkCtx;
typedef int PlatMutex;
typedef int PlatCond;
static PlatMutex st_lock;
static PlatCond cv_work, cv_done;
static uint64_t issued, done, reserved;
static int stop, sync_diagnostics;
static uint64_t callback_ns, timestamp_callback_ns, callback_count, timestamp_callback_count, collection_ns;
@PENDING@
static Pending queue[8];
static int qhead, qn;

static VkResult wait_result = VK_SUCCESS, counter_result = VK_SUCCESS;
static uint64_t counter;
static int no_memory_waits, no_memory_reads;   // so many of each answer out of memory first
static uint64_t slept_ms;
static void plat_sleep_ms(uint32_t ms) {
    slept_ms += ms;
    if (ms >= 1000) sleep_ms(ms);   // rt_fatal's second thread
}
static void plat_mutex_lock(PlatMutex *m) { (void)m; }
static void plat_mutex_unlock(PlatMutex *m) { (void)m; }
static void plat_cond_wait(PlatCond *c, PlatMutex *m) { (void)c, (void)m; stop = 1; }   // nothing left: end the run
static void plat_cond_broadcast(PlatCond *c) { (void)c; }
static uint64_t kern_now_ns(void) { return slept_ms * 1000000; }
static uintptr_t plat_exe_base(void) { return 0; }
static int plat_cond_wait_ns(PlatCond *c, PlatMutex *m, uint64_t ns) { (void)c, (void)m, (void)ns; return 0; }
static int taken, tries;   // the upload lock is taken for so many tries
static int vk_mem_collect_try(void) { return tries++ >= taken; }
static void ts_read_cb(void *arg) { (void)arg; }
static void rt_vlogf(const char *fmt, va_list ap) { vprintf(fmt, ap); }
static void rt_log_raw(const char *p, size_t n) { fwrite(p, 1, n, stdout); }
static void rt_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("LOG ");
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
}
static int32_t plat_xchg32(volatile int32_t *p, int32_t v) { return __atomic_exchange_n(p, v, __ATOMIC_SEQ_CST); }
static void plat_commit_info(double *a, double *b, double *c) { *a = *b = *c = 1; }
static void fs_save_finish(uint32_t ms) { printf("save %u\n", ms); }
__attribute__((noreturn)) static void plat_exit(int code) { fflush(stdout), _Exit(code); }
const char *menu_text(UiTextId id) { return id == UI_MENU_DRIVER_STOPPED ? "head" : id == UI_MENU_DRIVER_STOPPED_TEXT ? "text" : "?"; }
__attribute__((noreturn)) void rt_fatal(const char *fmt, ...);
static void also_fatal(void) { rt_fatal("vk: vkQueueSubmit2 of value 9 failed (-4)"); }
static void plat_message(const char *title, const char *text, unsigned seconds) {
    printf("BOX %s | %s | %u\n", title, text, seconds);
    start_thread(also_fatal);   // another thread meets the loss while the box is up
    sleep_ms(300);
    printf("box closed\n");
}
volatile int rt_fatal_code = 70;
@FATAL@
static VkCtx *vk_ctx(void) { return NULL; }
static void vk_crumbs_report(void) { printf("fault report\n"); }
typedef struct { uint64_t usage, budget; struct { uint64_t blockBytes; } statistics; } VmaBudget;
static void vmaGetHeapBudgets(void *vma, VmaBudget *b) { (void)vma, (void)b; }
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceMemoryProperties(VkPhysicalDevice p, VkPhysicalDeviceMemoryProperties *m) { (void)p, (void)m; }
VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice d, const char *n) { (void)d, (void)n; return NULL; }
static const char *fault_address_type(VkDeviceFaultAddressTypeEXT t) { (void)t; return ""; }
#define PLAT_MUTEX_INIT 0
@REPORT@
VKAPI_ATTR VkResult VKAPI_CALL vkWaitSemaphores(VkDevice d, const VkSemaphoreWaitInfo *w, uint64_t timeout) {
    (void)d, (void)w, (void)timeout;
    if (no_memory_waits) return no_memory_waits--, VK_ERROR_OUT_OF_HOST_MEMORY;
    return wait_result;
}
VKAPI_ATTR VkResult VKAPI_CALL vkGetSemaphoreCounterValue(VkDevice d, VkSemaphore s, uint64_t *value) {
    (void)d, (void)s;
    if (no_memory_reads) return no_memory_reads--, VK_ERROR_OUT_OF_DEVICE_MEMORY;
    *value = counter;
    return counter_result;
}

static void ran(void *arg) { printf("callback %d\n", (int)(intptr_t)arg); }

@COMPLETION@

int main(int argc, char **argv) {
    // Three submissions issued, three more handed out to the asynchronous replay, a callback for each and one for a
    // value never submitted.
    issued = 3, reserved = 6;
    for (int i = 1; i <= 4; i++) queue[qn++] = (Pending){i == 4 ? 9 : (uint64_t)i, ran, (void *)(intptr_t)i};
    const char *mode = argc > 1 ? argv[1] : "";
    counter = 3;
    if (!strcmp(mode, "in-flight")) counter = 7;                        // the next submission ended before issued moved
    if (!strcmp(mode, "past")) counter = 8;                             // no submission signals 8 yet
    if (!strcmp(mode, "max")) counter = UINT64_MAX;
    if (!strcmp(mode, "counter-lost")) counter_result = VK_ERROR_DEVICE_LOST;
    if (!strcmp(mode, "wait-lost")) wait_result = VK_ERROR_DEVICE_LOST;
    if (!strcmp(mode, "lock-taken")) taken = 7;
    if (!strcmp(mode, "wait-memory")) no_memory_waits = 5;
    if (!strcmp(mode, "counter-memory")) no_memory_reads = 5;
    if (!strcmp(mode, "no-memory")) no_memory_waits = 1 << 30;
    VkCtx c = {0};
    completion_main(&c);
    printf("done %llu\ntries to collect %d\n", (unsigned long long)done, tries);
    return 0;
}
'''


@unittest.skipUnless(CC.is_file() and (INCLUDE / "vulkan/vulkan.h").is_file(),
                     "no C compiler or no Vulkan headers (aod_toolchain.GPU_CC, GPU_DEPS)")
class CompletionDeviceLostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sync = (ROOT / "runtime/vk_sync.c").read_text(encoding="utf-8")
        pending = next(line for line in sync.splitlines() if line.endswith("} Pending;"))
        device = (ROOT / "runtime/vk_device.c").read_text(encoding="utf-8")
        dispatch = (ROOT / "runtime/dispatch.c").read_text(encoding="utf-8")
        code = FIXTURE.replace("@PENDING@", pending).replace("@COMPLETION@", function(sync, "static void completion_main("))
        code = code.replace("@REPORT@", function(device, "void vk_device_fault_report("))
        code = code.replace("@FATAL@", function(dispatch, "void rt_fatal("))
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        (out / "fixture.c").write_text(code, encoding="utf-8")
        cls.exe = out / ("completion" + EXE)
        built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(INCLUDE),
                                "-I", str(ROOT / "runtime"), str(out / "fixture.c"), *([] if EXE else ["-pthread"]), "-o",
                                str(cls.exe)], capture_output=True, text=True)
        if built.returncode:
            cls.tmp.cleanup()
            raise AssertionError(built.stdout + built.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_mode(self, mode="", launcher="75"):
        env = {k: v for k, v in os.environ.items() if k != "AOD_RESTART_EXIT"} | ({"AOD_RESTART_EXIT": launcher} if launcher else {})
        run = subprocess.run([str(self.exe), *([mode] if mode else [])], capture_output=True, text=True, timeout=15, env=env)
        return run.returncode, run.stdout

    def test_callbacks_run_in_order_up_to_the_value_reached(self):
        code, out = self.run_mode()
        self.assertEqual(code, 0, out)
        self.assertIn("callback 1\ncallback 2\ncallback 3\ndone 3", out)
        self.assertNotIn("callback 4", out)

    def test_a_collection_the_upload_lock_kept_back_is_made_later(self):
        for mode, tries in (("", 1), ("lock-taken", 8)):
            with self.subTest(mode):
                code, out = self.run_mode(mode)
                self.assertEqual(code, 0, out)
                self.assertIn(f"callback 3\ndone 3\ntries to collect {tries}\n", out)

    def test_the_next_submission_ending_early_is_not_a_lost_device(self):
        code, out = self.run_mode("in-flight")
        self.assertEqual(code, 0, out)
        self.assertIn("callback 3\ndone 3", out)   # clamped to issued, as before

    def test_a_value_no_submission_signalled_stops_before_any_callback(self):
        for mode, read in (("past", "8"), ("max", str(2**64 - 1))):
            with self.subTest(mode):
                code, out = self.run_mode(mode)
                self.assertEqual(code, 72, out)
                self.assertNotIn("callback", out)
                self.assertIn("fault report", out)
                self.assertIn(f"timeline read {read} (result 0), the newest value submitted is 6: device lost", out)

    def test_a_failed_counter_read_stops_before_any_callback(self):
        code, out = self.run_mode("counter-lost")
        self.assertEqual(code, 72, out)
        self.assertNotIn("callback", out)
        self.assertIn("(result -4)", out)

    def test_a_failed_wait_is_still_reported_as_before(self):
        code, out = self.run_mode("wait-lost")
        self.assertEqual(code, 72, out)
        self.assertNotIn("callback", out)
        self.assertIn("vkWaitSemaphores failed (-4; device lost?)", out)
        self.assertNotIn("BOX", out)   # the launcher says it

    def test_a_lost_device_says_so_itself_when_no_launcher_does(self):
        code, out = self.run_mode("wait-lost", launcher=None)
        self.assertEqual(code, 72, out)
        self.assertRegex(out, r"save 20000\r?\nBOX head \| text \| \d+\r?\n")
        self.assertIn("vkQueueSubmit2 of value 9 failed", out)   # the second thread's end neither closes the box
        self.assertIn("box closed", out)
        self.assertEqual(out.count("BOX"), 1, out)               # nor opens another

    def test_a_moment_without_memory_does_not_end_the_game(self):
        for mode in ("wait-memory", "counter-memory"):
            with self.subTest(mode):
                code, out = self.run_mode(mode)
                self.assertEqual(code, 0, out)
                self.assertIn("callback 1\ncallback 2\ncallback 3\ndone 3", out)
                self.assertNotIn("fault report", out)
                self.assertEqual(out.count("LOG "), 2, out)   # said once, and that it is over

    def test_a_shortage_that_lasts_says_memory_and_not_device_lost(self):
        code, out = self.run_mode("no-memory", launcher=None)
        self.assertEqual(code, 70, out)
        self.assertIn("FATAL: vk: out of memory for 20 s: the wait for the graphics card failed (-1)", out)
        self.assertNotIn("device lost", out)
        self.assertNotIn("BOX", out)


if __name__ == "__main__":
    unittest.main()
