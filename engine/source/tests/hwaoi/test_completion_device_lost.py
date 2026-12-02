"""The completion thread's own loop (runtime/vk_sync.c completion_main) when the GPU's timeline reads a value no
submission signalled: after a lost device it must stop before any callback runs for work the GPU never did (the
"GPU QUADS indirect conversion not written" lines before every lost device in GitHub #16 and #64), and keep running
callbacks in order on a working device. The function is taken from the runtime's source and run against stubs: no
GPU, no Vulkan loader, only the Vulkan headers."""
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
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

typedef struct { VkDevice device; VkSemaphore timeline; } VkCtx;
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
static void plat_mutex_lock(PlatMutex *m) { (void)m; }
static void plat_mutex_unlock(PlatMutex *m) { (void)m; }
static void plat_cond_wait(PlatCond *c, PlatMutex *m) { (void)c, (void)m; stop = 1; }   // nothing left: end the run
static void plat_cond_broadcast(PlatCond *c) { (void)c; }
static uint64_t kern_now_ns(void) { return 0; }
static uintptr_t plat_exe_base(void) { return 0; }
static void vk_mem_collect(void) {}
static void ts_read_cb(void *arg) { (void)arg; }
static void rt_log(const char *fmt, ...) { (void)fmt; }
__attribute__((noreturn)) static void rt_fatal(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("FATAL: ");
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
    exit(70);
}
static void vk_device_fault_report(VkResult r) { printf("fault report %d\n", (int)r); }
VKAPI_ATTR VkResult VKAPI_CALL vkWaitSemaphores(VkDevice d, const VkSemaphoreWaitInfo *w, uint64_t timeout) {
    (void)d, (void)w, (void)timeout;
    return wait_result;
}
VKAPI_ATTR VkResult VKAPI_CALL vkGetSemaphoreCounterValue(VkDevice d, VkSemaphore s, uint64_t *value) {
    (void)d, (void)s;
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
    VkCtx c = {0};
    completion_main(&c);
    printf("done %llu\n", (unsigned long long)done);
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
        code = FIXTURE.replace("@PENDING@", pending).replace("@COMPLETION@", function(sync, "static void completion_main("))
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        (out / "fixture.c").write_text(code, encoding="utf-8")
        cls.exe = out / ("completion" + EXE)
        built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(INCLUDE),
                                str(out / "fixture.c"), "-o", str(cls.exe)], capture_output=True, text=True)
        if built.returncode:
            cls.tmp.cleanup()
            raise AssertionError(built.stdout + built.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_mode(self, mode=""):
        run = subprocess.run([str(self.exe), *([mode] if mode else [])], capture_output=True, text=True, timeout=15)
        return run.returncode, run.stdout

    def test_callbacks_run_in_order_up_to_the_value_reached(self):
        code, out = self.run_mode()
        self.assertEqual(code, 0, out)
        self.assertIn("callback 1\ncallback 2\ncallback 3\ndone 3", out)
        self.assertNotIn("callback 4", out)

    def test_the_next_submission_ending_early_is_not_a_lost_device(self):
        code, out = self.run_mode("in-flight")
        self.assertEqual(code, 0, out)
        self.assertIn("callback 3\ndone 3", out)   # clamped to issued, as before

    def test_a_value_no_submission_signalled_stops_before_any_callback(self):
        for mode, read in (("past", "8"), ("max", str(2**64 - 1))):
            with self.subTest(mode):
                code, out = self.run_mode(mode)
                self.assertEqual(code, 70, out)
                self.assertNotIn("callback", out)
                self.assertIn("fault report -4", out)
                self.assertIn(f"timeline read {read} (result 0), the newest value submitted is 6: device lost", out)

    def test_a_failed_counter_read_stops_before_any_callback(self):
        code, out = self.run_mode("counter-lost")
        self.assertEqual(code, 70, out)
        self.assertNotIn("callback", out)
        self.assertIn("(result -4)", out)

    def test_a_failed_wait_is_still_reported_as_before(self):
        code, out = self.run_mode("wait-lost")
        self.assertEqual(code, 70, out)
        self.assertNotIn("callback", out)
        self.assertIn("vkWaitSemaphores failed (-4; device lost?)", out)


if __name__ == "__main__":
    unittest.main()
