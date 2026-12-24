"""CPU fixtures for the accesses that name no length (GitHub #102, docs/AUDIT.md A-137).

On a 4 GB card an attack's effect stopped the picture for seconds: its indexed indirect draws read arguments a compute
shader of the same submission writes, the replay guessed the length of their index buffer from what guest memory still
held there (4294967295 indices), and the partial mirror tried to bind 3.7 GB of pages. The game makes an NVNbuffer of
its exact size for every buffer, so the one that holds the address bounds the access.

1. nvn_live_bufs.h, the table of live buffers: against a plain list over 200,000 random steps (made, made again without
   Finalize, finalized, unknown object finalized), then the cases that matter by hand.
2. The front end and the replay, from production source: nvnBufferInitialize / nvnBufferFinalize feed the table, and
   op_draw_idx_ind asks for the index buffer's own bytes whatever the arguments hold, and only guesses where no buffer
   holds the address; a vertex stream and a storage buffer bound with size 0 end with their buffer too.
No GPU or game is needed.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS / "include"
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

CHECK = r'''
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
'''

TABLE = r'''
#include <stdio.h>
#include "nvn_live_bufs.h"
''' + CHECK + r'''
enum { OBJ = 600 };
static struct { uint64_t lo, size; int live; } model[OBJ];
static uint32_t seed = 12345;
static uint32_t rnd(void) { seed ^= seed << 13, seed ^= seed >> 17, seed ^= seed << 5; return seed; }
int main(void) {
    static char obj[OBJ];   // the objects: only their addresses count
    nvn_live_bufs x = {0};
    CHECK(nvn_bufs_reach(&x, 0x1000) == 0 && !nvn_bufs_del(&x, &obj[0]));
    for (int step = 0; step < 200000; step++) {
        int o = (int)(rnd() % OBJ);
        uint64_t before = x.gen;
        if (rnd() % 3) {   // made, or made again without Finalize; one in 16 empty
            uint64_t lo = 0x100000 + rnd() % 4096 * 64, size = rnd() % 16 ? 1 + rnd() % 9000 : 0;
            int was = model[o].live;
            CHECK(nvn_bufs_put(&x, &obj[o], lo, size));
            model[o].lo = lo, model[o].size = size, model[o].live = size != 0;
            CHECK((x.gen != before) == (was || size));
        } else {
            CHECK(nvn_bufs_del(&x, &obj[o]) == model[o].live);
            CHECK((x.gen != before) == model[o].live);
            model[o].live = 0;
        }
        uint64_t at = 0x100000 + rnd() % (4096 * 64 + 9000), want = 0;
        int live = 0;
        for (int i = 0; i < OBJ; i++) {
            live += model[i].live;
            if (model[i].live && at >= model[i].lo && at - model[i].lo < model[i].size &&
                model[i].lo + model[i].size - at > want) want = model[i].lo + model[i].size - at;
        }
        CHECK(x.n == live);
        CHECK(nvn_bufs_reach(&x, at) == want);
    }
    // by hand: the ends, one inside another, one that would wrap
    nvn_live_bufs y = {0};
    CHECK(nvn_bufs_put(&y, &obj[0], 0x2000, 0x1000));
    CHECK(nvn_bufs_reach(&y, 0x1fff) == 0 && nvn_bufs_reach(&y, 0x2000) == 0x1000);
    CHECK(nvn_bufs_reach(&y, 0x2fff) == 1 && nvn_bufs_reach(&y, 0x3000) == 0);
    CHECK(nvn_bufs_put(&y, &obj[1], 0x2800, 0x100));   // inside the first: the first's end counts
    CHECK(nvn_bufs_reach(&y, 0x2880) == 0x780);
    CHECK(nvn_bufs_del(&y, &obj[0]) && nvn_bufs_reach(&y, 0x2880) == 0x80);
    CHECK(nvn_bufs_put(&y, &obj[2], UINT64_MAX - 4, 8) && y.n == 1);
    puts("live buffer table checks passed");
    return 0;
}
'''


def replay_source():
    core = (ROOT / "runtime/nvn_api_core.c").read_text(encoding="utf-8")
    draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    state = core[core.index("static nvn_live_bufs bufs;"):core.index("uint64_t nvn_buffer_reach(")]
    front = "\n".join(function(core, s) for s in (
        "uint64_t nvn_buffer_reach(", "NVN_API(nvnBufferInitialize) {", "NVN_API(nvnBufferFinalize) {"))
    # the storage binding's own lines: ssbo_info's whole context is not needed to see what it asks bind_range for
    ssbo = function(draw, "static VkDescriptorBufferInfo ssbo_info(")
    a = ssbo.index("        uint64_t lead = ")
    ssbo = ssbo[a:ssbo.index("written, guarded, &bi)) {", a)] + "written, guarded, &bi)) return 1;\n"
    vertex = function(draw, "static void bind_vertex_buffers(")
    a = vertex.index("        uint64_t size = r->size ?")
    vertex = vertex[a:vertex.index("        VK_MEM_USE(sp, n);", a)]
    return r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nvn_api.h"
#include "nvn_live_bufs.h"
#include "vk_exec.h"
#include "platform/platform.h"
''' + CHECK + r'''
#define BUF_MAGIC MAGIC('B', 'U', 'F', 0)
void nvn_called(uint8_t *seen, const char *name) { (void)seen; (void)name; }
void plat_mutex_lock(PlatMutex *m) { (void)m; }
void plat_mutex_unlock(PlatMutex *m) { (void)m; }
void plat_mutex_lock_shared(PlatMutex *m) { (void)m; }
void plat_mutex_unlock_shared(PlatMutex *m) { (void)m; }
static uint64_t buf_address(const buf_t *o) { return (uintptr_t)o->pool->mem + (uint64_t)o->off; }
''' + state + front + r'''
// the replay's side
enum { W_INDEX, W_INDIRECT };
unsigned rt_trace;
int vk_mirror_on = 1;
VkExecFrame vk_exec_frame;
int vk_exec_leave_out(void) { return 0; }
uint32_t c0_binst;
static int warned;
static void warn_once(int key, const char *fmt, ...) { (void)key; (void)fmt; warned++; }
static int restart_for(const VkExec *ex, int prim, int itype) { (void)ex; (void)prim; (void)itype; return 0; }
static int prepare_draw(VkExec *ex, int prim, int32_t n, int restart) { (void)ex; (void)prim; (void)n; (void)restart; return 1; }
static void note_work(const VkExec *ex, int kind, uint64_t work) { (void)ex; (void)kind; (void)work; }
int vk_sync_noting(void) { return 0; }
void vk_sync_note_args(uint64_t a) { (void)a; CHECK(0); }
void vk_mem_count(int cls, int use, uint64_t bytes) { (void)cls; (void)use; (void)bytes; }
void vk_mem_bound_note(void *p, uint64_t o, uint64_t n) { (void)p; (void)o; (void)n; CHECK(0); }
enum { POOL = 1 << 20 };
static _Alignas(4096) uint8_t mem[POOL];
static int pool_record;
int vk_mem_resolve(uint64_t addr, uint64_t size, VkMemSpan *out) {
    uint64_t base = (uintptr_t)mem;
    if (addr < base || addr + size > base + POOL) return 0;
    *out = (VkMemSpan){.buffer = (VkBuffer)(uintptr_t)1, .offset = addr - base, .avail = POOL - (addr - base), .pool = &pool_record};
    return 1;
}
static uint64_t used[4], guessed[4];
static int nused, nguessed;
void vk_mem_use(VkMemSpan *sp) { CHECK(nused < 4); used[nused++] = sp->want; sp->buffer = (VkBuffer)(uintptr_t)2; }
void vk_mem_use_unsized(VkMemSpan *sp, uint64_t guess) { CHECK(nguessed < 4); guessed[nguessed++] = guess; sp->buffer = (VkBuffer)(uintptr_t)3; }
static VkBuffer index_from;
void rc_vkCmdBindIndexBuffer(VkCommandBuffer cb, VkBuffer b, VkDeviceSize off, VkIndexType t) { (void)cb; (void)off; (void)t; index_from = b; }
void rc_vkCmdDrawIndexedIndirect(VkCommandBuffer cb, VkBuffer b, VkDeviceSize off, uint32_t n, uint32_t stride) {
    (void)cb; (void)off; CHECK(b == (VkBuffer)(uintptr_t)2 && n == 1 && stride == 20);
}
''' + function(draw, "static uint64_t indirect_index_bytes(") + function(draw, "static void op_draw_idx_ind(") + r'''
// what ssbo_info and bind_vertex_buffers ask for
static struct { uint32_t sbuf_align; } caps;
#define vk_caps caps
static uint64_t asked_addr, asked_size;
static int bind_range(VkExec *ex, uint64_t addr, uint64_t size, uint64_t align, uint64_t max, int use, int written,
                      int direct_only, VkDescriptorBufferInfo *out) {
    (void)ex; (void)align; (void)max; (void)use; (void)written; (void)direct_only; (void)out;
    asked_addr = addr, asked_size = size;
    return 1;
}
static int storage(uint64_t address, uint64_t size_, int guarded) {
    VkExec *ex = NULL;
    p_bind_buf buf = {.addr = address, .size = size_}, *b = &buf;
    uint64_t align = 16, max = 1u << 30;
    int ubo = 0, written = 0;
    VkDescriptorBufferInfo bi;
''' + ssbo + r'''
    return 0;
}
static uint64_t vertex(uint64_t address, uint64_t size_) {
    NVNbufferRange range = {address, size_}, *r = &range;
    VkMemSpan sp;
    CHECK(vk_mem_resolve(address, 1, &sp));
''' + vertex + r'''
    return n;
}
static void draw_at(uint64_t ibuf, uint64_t args) {
    VkExec ex = {0};
    p_draw_idx_ind d = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .itype = NVN_INDEX_TYPE_UNSIGNED_INT, .ibuf = ibuf, .ind = args};
    nused = nguessed = 0;
    op_draw_idx_ind(&ex, &d);
    CHECK(!warned && ex.recorded == 2);
}
int main(void) {
    uint64_t base = (uintptr_t)mem;
    pool_t pool = {.magic = NVN_POOL_MAGIC, .mem = mem, .size = POOL};
    buf_builder_t make = {.pool = &pool, .off = 0x20000, .size = 0x3000};
    buf_t index = {0}, other = {0};
    Cpu c = {0};
    c.x[0] = (uintptr_t)&index, c.x[1] = (uintptr_t)&make;
    nvnp_nvnBufferInitialize(&c);
    CHECK(c.x[0] == 1 && nvn_buffer_reach(base + 0x20000) == 0x3000 && nvn_buffer_reach(base + 0x21000) == 0x2000);
    CHECK(nvn_buffer_reach(base + 0x23000) == 0 && nvn_buffer_reach(base + 0x1ffff) == 0);
    // arguments the GPU has not written yet: whatever they hold, the draw asks for the index buffer's own bytes
    uint32_t *args = (uint32_t *)(void *)(mem + 0x8000);
    memset(args, 0xff, 20);
    draw_at(base + 0x21000, base + 0x8000);
    CHECK(nused == 2 && used[0] == 20 && used[1] == 0x2000 && !nguessed && index_from == (VkBuffer)(uintptr_t)2);
    memset(args, 0, 20);
    draw_at(base + 0x20000, base + 0x8000);
    CHECK(nused == 2 && used[1] == 0x3000 && !nguessed);
    // no NVNbuffer there: the guess from the arguments, cut at the backing's end, as before
    memset(args, 0xff, 20);
    draw_at(base + 0x40000, base + 0x8000);
    CHECK(nused == 1 && nguessed == 1 && guessed[0] == POOL - 0x40000 && index_from == (VkBuffer)(uintptr_t)3);
    // storage buffers with no size end with their buffer, the bytes before an unaligned address included; a size of
    // their own stays, and so does a guarded candidate's lack of one
    caps.sbuf_align = 16;
    storage(base + 0x21008, 0, 0);
    CHECK(asked_addr == base + 0x21000 && asked_size == 0x2000);
    storage(base + 0x21008, 0x40, 0);
    CHECK(asked_addr == base + 0x21000 && asked_size == 0x48);
    storage(base + 0x21008, 0, 1);
    CHECK(asked_size == 0);
    storage(base + 0x50000, 0, 0);
    CHECK(asked_size == 0);   // unknown: bind_range takes the rest of the backing
    // vertex streams
    CHECK(vertex(base + 0x22000, 0) == 0x1000 && vertex(base + 0x22000, 0x100) == 0x100);
    CHECK(vertex(base + 0x50000, 0) == POOL - 0x50000);
    // the same object made again elsewhere without Finalize, then finalized: the old range is forgotten at once
    make.off = 0x60000, make.size = 0x100;
    c.x[0] = (uintptr_t)&index, c.x[1] = (uintptr_t)&make;
    nvnp_nvnBufferInitialize(&c);
    CHECK(nvn_buffer_reach(base + 0x20000) == 0 && nvn_buffer_reach(base + 0x60080) == 0x80);
    make.off = 0x60000, make.size = 0x1000;
    c.x[0] = (uintptr_t)&other, c.x[1] = (uintptr_t)&make;
    nvnp_nvnBufferInitialize(&c);
    CHECK(nvn_buffer_reach(base + 0x60080) == 0xf80);
    c.x[0] = (uintptr_t)&other;
    nvnp_nvnBufferFinalize(&c);
    CHECK(nvn_buffer_reach(base + 0x60080) == 0x80 && !other.magic);
    c.x[0] = (uintptr_t)&index;
    nvnp_nvnBufferFinalize(&c);
    CHECK(nvn_buffer_reach(base + 0x60080) == 0 && bufs.n == 0 && bufs_made == 3 && bufs_gone == 2);
    // a buffer outside its pool is refused and unknown
    make.off = POOL - 0x10, make.size = 0x20;
    c.x[0] = (uintptr_t)&index, c.x[1] = (uintptr_t)&make;
    nvnp_nvnBufferInitialize(&c);
    CHECK(c.x[0] == 0 && bufs.n == 0);
    puts("buffer reach checks passed");
    return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class BufferReachTests(unittest.TestCase):
    def build_and_run(self, text, expected):
        with tempfile.TemporaryDirectory(prefix="hwaoi-buffer-reach-") as folder:
            path = Path(folder) / "fixture.c"
            path.write_text(text, encoding="utf-8")
            for opt in ("-O0", "-O2"):
                with self.subTest(opt=opt):
                    executable = Path(folder) / f"fixture{opt}.exe"
                    compiled = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                               "-Wno-unused-variable", "-Wno-unused-parameter", "-I", str(ROOT / "runtime"),
                                               "-I", str(DEPS), "-I", str(DEPS / "vma"), str(path), "-o", str(executable)],
                                              capture_output=True, text=True)
                    self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
                    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn(expected, run.stdout)

    def test_table_against_a_plain_list(self):
        self.build_and_run(TABLE, "live buffer table checks passed")

    def test_front_end_and_replay(self):
        self.build_and_run(replay_source(), "buffer reach checks passed")


if __name__ == "__main__":
    unittest.main()
