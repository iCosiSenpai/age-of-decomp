"""With the asynchronous replay the uniform blocks of a submission are copied at the submit call (vk_usnap.c vk_usnap_take).

The game goes on as soon as nvnQueueSubmitCommands returns and rewrites uniform blocks the GPU has not read yet (HWAoI about
62 KiB in every frame of a battle, from 1 ms after the submit), while the replay of that submission may start up to a
frame later. A copy made there had the next frame's bytes in it. The whole of runtime/vk_usnap.c runs here on made-up
recordings, without a GPU: "video memory" is ordinary memory, and the test plays the game, the queue and the GPU's writes."""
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
MAIN = r"""
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "host.h"
#include "nvn_api.h"
#include "vk.h"
#include "platform/platform.h"
#define CHECK(x) do { checks++; if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
static int checks, on = 1, copied_by_recorder;
static uint64_t done;                      // the submissions the GPU finished
unsigned rt_trace;
void rt_log(const char *f, ...) { (void)f; }
void rt_fatal(const char *f, ...) { va_list a; va_start(a, f); vfprintf(stderr, f, a); va_end(a); exit(70); }
int rt_knob(const char *n, const char *d) { (void)n, (void)d; return on; }
int rt_ab(void) { return 1; }
uint64_t kern_now_ns(void) { return 1; }
void plat_mutex_lock(PlatMutex *m) { CHECK(!m->p); m->p = m; }
void plat_mutex_unlock(PlatMutex *m) { m->p = NULL; }
uint64_t vk_sync_fence_done(void) { return done; }
static VkCtx ctx;
VkCtx *vk_ctx(void) { return &ctx; }
VkResult vk_mem_refused(VkResult r) { return r; }
void rec_copy(void *to, const void *from, size_t n) { copied_by_recorder++; memcpy(to, from, n); }
static _Alignas(4096) uint8_t guest[1 << 20];
int vk_mem_resolve(uint64_t addr, uint64_t size, VkMemSpan *out) {
    uint64_t lo = (uintptr_t)guest;
    if (addr < lo || addr + size > lo + sizeof guest) return 0;
    *out = (VkMemSpan){.buffer = (VkBuffer)(uintptr_t)1, .avail = lo + sizeof guest - addr, .cls = VK_MCLS_HOST_CACHED, .pool = guest};
    return 1;
}
static uint8_t *made[8]; static int nmade;
VkResult vmaCreateBuffer(VmaAllocator a, const VkBufferCreateInfo *b, const VmaAllocationCreateInfo *i, VkBuffer *o, VmaAllocation *m, VmaAllocationInfo *f) {
    (void)a, (void)i; CHECK(nmade < 8);
    made[nmade] = malloc(b->size); f->pMappedData = made[nmade]; *m = (VmaAllocation)(uintptr_t)(nmade + 1); *o = (VkBuffer)(uintptr_t)(++nmade); return VK_SUCCESS;
}
void vmaDestroyBuffer(VmaAllocator a, VkBuffer b, VmaAllocation m) { (void)a, (void)b, (void)m; }
VkResult vmaFlushAllocation(VmaAllocator a, VmaAllocation m, VkDeviceSize o, VkDeviceSize n) { (void)a, (void)m, (void)o, (void)n; return VK_SUCCESS; }
void vmaGetAllocationMemoryProperties(VmaAllocator a, VmaAllocation m, VkMemoryPropertyFlags *f) { (void)a, (void)m; *f = VK_MEMORY_PROPERTY_HOST_COHERENT_BIT; }
static struct { uint64_t fence; void (*fn)(void *); void *arg; } later[16]; static int nlater;
void vk_completion_add(uint64_t fence, void (*fn)(void *), void *arg) { CHECK(nlater < 16); later[nlater].fence = fence, later[nlater].fn = fn, later[nlater++].arg = arg; }
static void gpu_finished(uint64_t fence) {
    done = fence;
    int n = 0;
    for (int i = 0; i < nlater; i++) if (later[i].fence <= fence) later[i].fn(later[i].arg); else later[n++] = later[i];
    nlater = n;
}
// A recording that binds uniform blocks: offset and size in guest memory.
static uint64_t recording(uint64_t *at, int n, const int (*b)[2]) {
    uint8_t *p = (uint8_t *)at;
    op_hdr *h = (op_hdr *)p; h->op = OP_BEGIN, h->size = sizeof *h, p += h->size;
    for (int i = 0; i < n; i++) {
        h = (op_hdr *)p; h->op = OP_BIND_UBO, h->size = sizeof *h + sizeof(p_bind_buf);
        p_bind_buf u; memset(&u, 0, sizeof u);
        u.addr = (uintptr_t)guest + (unsigned)b[i][0], u.size = (uint64_t)b[i][1];
        memcpy(h + 1, &u, sizeof u); p += h->size;
    }
    h = (op_hdr *)p; h->op = OP_END, h->size = sizeof *h;
    return (uintptr_t)at;
}
static int seen(int off) {   // the byte a draw reads at guest + off through the copy; -1: it reads live memory
    VkDescriptorBufferInfo bi;
    if (!vk_usnap_find((uintptr_t)guest + (unsigned)off, 256, 256, &bi)) return -1;
    return made[(uintptr_t)bi.buffer - 1][bi.offset];
}
static void game_writes(int off, int n, int v) { memset(guest + off, v, (size_t)n); }
int main(void) {
    static uint64_t a[64], b[64];
    static const int first[][2] = {{0x1000, 0x400}, {0x8000, 0x200}}, second[][2] = {{0x8000, 0x200}, {0x20000, 0x10000}};
    uint64_t ra = recording(a, 2, first), rb = recording(b, 2, second);
    game_writes(0, sizeof guest, 1);
    // Queued: two submissions wait while the game writes the next frame over what they read.
    VkUsnap *sa = vk_usnap_take(&ra, 1), *sb = vk_usnap_take(&rb, 1);
    CHECK(sa && sb && !copied_by_recorder);
    game_writes(0x1000, 0x400, 2), game_writes(0x20000, 0x10000, 2);
    vk_usnap_given(sa), vk_usnap_begin(&ra, 1, 10);
    CHECK(seen(0x1000) == 1 && seen(0x8000) == 1 && seen(0x20000) == -1);
    // What the replay reads itself (the camera for DLSS and FSR) is of the same moment as what the draws read.
    uint8_t cam[64];
    CHECK(vk_usnap_read((uintptr_t)guest + 0x1010, cam, sizeof cam) && cam[0] == 1 && cam[63] == 1 && guest[0x1010] == 2);
    CHECK(!vk_usnap_read((uintptr_t)guest + 0x13f0, cam, sizeof cam) && !vk_usnap_read((uintptr_t)guest + 0x20000, cam, 8));
    // Its replay makes the GPU write a block the second one binds: that copy is older than the write, though the write is done by
    // the time the second one's turn comes.
    vk_usnap_drop((uintptr_t)guest + 0x8000, 0x100);
    CHECK(seen(0x8000) == -1 && seen(0x1000) == 1 && !vk_usnap_read((uintptr_t)guest + 0x8000, cam, 8));
    vk_usnap_end(10);
    CHECK(seen(0x1000) == -1);
    gpu_finished(10);
    vk_usnap_given(sb), vk_usnap_begin(&rb, 1, 11);
    CHECK(seen(0x8000) == -1 && seen(0x20000) == 1 && seen(0x2ff00) == 1);
    vk_usnap_end(11);
    // A copy taken after that write was done has it.
    game_writes(0x8000, 0x200, 3);
    VkUsnap *sc = vk_usnap_take(&rb, 1);
    game_writes(0x8000, 0x200, 4);
    vk_usnap_given(sc), vk_usnap_begin(&rb, 1, 12);
    CHECK(seen(0x8000) == 3);
    vk_usnap_end(12), gpu_finished(12);
    // Replayed by the submitting thread: the copy is made at the replay's start, by the recorder.
    copied_by_recorder = 0;
    vk_usnap_begin(&rb, 1, 13);
    CHECK(seen(0x8000) == 4 && copied_by_recorder == 2 && !vk_usnap_read((uintptr_t)guest + 0x8000, cam, 8));   // live memory is as of the submit
    vk_usnap_end(13), gpu_finished(13);
    // One submission after another uses the memory and the lists of those before.
    int before = nmade;
    for (int i = 0; i < 200; i++) {
        int v = i % 251;
        game_writes(0x1000, 0x400, v);
        VkUsnap *s = vk_usnap_take(&ra, 1);
        game_writes(0x1000, 0x400, 255);
        vk_usnap_given(s), vk_usnap_begin(&ra, 1, 20 + (uint64_t)i);
        CHECK(seen(0x1000) == v);
        vk_usnap_end(20 + (uint64_t)i), gpu_finished(20 + (uint64_t)i);
    }
    CHECK(nmade == before);
    // Work without a recording has no copy, and leaves the next one's alone.
    VkUsnap *sd = vk_usnap_take(&ra, 1);
    vk_usnap_begin(NULL, 0, 300); CHECK(seen(0x1000) == -1); vk_usnap_end(300);
    vk_usnap_given(sd), vk_usnap_begin(&ra, 1, 301); CHECK(seen(0x1000) == 255); vk_usnap_end(301), gpu_finished(301);
    // An empty submission is never recorded: its copy goes back when the next one is given, and the next one's counts.
    VkUsnap *empty = vk_usnap_take(NULL, 0);
    vk_usnap_given(empty);
    game_writes(0x1000, 0x400, 7);
    VkUsnap *after = vk_usnap_take(&ra, 1);
    CHECK(after != empty);
    vk_usnap_given(after), vk_usnap_begin(&ra, 1, 302); CHECK(seen(0x1000) == 7); vk_usnap_end(302), gpu_finished(302);
    VkUsnap *one = vk_usnap_take(NULL, 0), *two = vk_usnap_take(NULL, 0);
    CHECK((one == empty || two == empty) && one != two && nmade == before);
    vk_usnap_shutdown();
    printf("%d checks passed\n", checks);
    return 0;
}
"""


@unittest.skipUnless(CC.is_file() and (INCLUDE / "vulkan/vulkan.h").is_file(),
                     "no C compiler or no Vulkan headers (aod_toolchain.GPU_CC, GPU_DEPS)")
class UsnapAtSubmit(unittest.TestCase):
    def test_a_queued_submission_reads_what_was_there_when_it_was_submitted(self):
        with tempfile.TemporaryDirectory(prefix="aod-usnap-") as folder:
            out = Path(folder)
            (out / "main.c").write_text(MAIN, encoding="utf-8")
            exe = out / ("usnap" + aod_toolchain.EXE)
            built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Wno-unused",
                                    "-Wno-missing-field-initializers", "-march=x86-64-v3", "-I", str(ROOT / "runtime"),
                                    "-I", str(INCLUDE), "-I", str(INCLUDE / "vma"), str(out / "main.c"),
                                    str(ROOT / "runtime/vk_usnap.c"), "-o", str(exe)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertRegex(run.stdout, r"\d+ checks passed")


if __name__ == "__main__":
    unittest.main()
