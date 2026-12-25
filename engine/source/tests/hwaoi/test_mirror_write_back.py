"""CPU fixture for the bytes a mirror writes back (GitHub #167, vk_memory.c gpu_written, vk_exec_draw.c note_written_back).

In a sky battle of chapter 3 the game's compute shaders write, every frame for about seven seconds, into a storage
buffer whose declared size is 400 MB. What the GPU writes into a pool's mirror goes back into the pool's own buffer, which
is guest memory, at the end of the submission; when its fence was reached the write was reported like a CPU write
(vk_guest_written), so the mirror's next sync took all of it for written by the CPU and copied it into the mirror again:
64 MiB a frame each way over 600 frames in the player's log, frames of 118 ms on an RTX 3050 Laptop GPU and of 77 ms on an
RTX 5070 Ti here. The notes of a submission, their report at the fence (cb_done), the generation tables, the write watch's
snapshots and the mirror's sync are extracted from production source and run against guest memory with a page-exact write
watch. Checked: a write the GPU made into the mirror and reported at its fence leaves the sync nothing to copy, and is told
to who asks whether the memory changed (the texture cache), also when the same range was noted twice; a write through the
pool's own buffer, a fill or copy reported without the mirror, and a CPU write into the same pages after the report are
still copied. Reporting a mirror's write as a CPU write (up to 0.4.6), or not telling the texture cache of it, makes the
check fail. No GPU or game is needed.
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


def between(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


def source(mutation=None):
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    d = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    records = between(m, "enum { POOL_IMPORT = 1", "static void mirror_forget(PoolRec *r);")
    tables = between(m, "#define GEN_CHUNK_SHIFT 28", "void vk_guest_written(")
    snaps = between(m, "#define SNAP_SHIFT 21", "// gen_lock held exclusively. Queries the regions r0..r1")
    mirror = between(m, "typedef struct { PoolRec *r; uint64_t off, size; } MRange;", "static VkBufferCopy *mregions;") + \
        between(m, "typedef struct {\n    uint64_t subs, syncs,", "static MirrorAcc macc;")
    code = "\n".join(function(m, n) for n in (
        "void vk_guest_written(", "static uint64_t snap_regions(", "static void gpu_told(", "void vk_mem_gpu_pending(",
        "static void gpu_written(", "void vk_gpu_written(", "void vk_gpu_wrote_back(", "int vk_mem_changed(",
        "static void range_add(", "static void mirror_flush_drain(", "static void mirror_sync("))
    pages = between(m, "typedef struct PPage {", "typedef struct { VmaAllocation a; uint64_t val; } PFree;")
    note_types = "\n".join(line for line in d.splitlines() if line.startswith("#define CHUNK_BYTES")) + "\n" + \
        between(d, "typedef struct { VkBuffer buf; VmaAllocation alloc; uint8_t *map;", "typedef struct {\n    VkImage image;") + \
        between(d, "typedef struct { uint64_t addr, size; } Range;", "static CbRes *cur;") + \
        between(d, "#define SPARE_POOLS 64", "// State of the command buffer being recorded")
    notes = "\n" + "\n".join(function(d, n) for n in ("static void cb_done(", "static void note_written(", "static void note_written_back("))
    notes = notes.replace("= grow(r->", "= grow_notes(r->")
    if mutation == "as-cpu":      # up to 0.4.6: a mirror's write-back is reported like a CPU write
        code = code.replace("else if (back) gpu_told(addr, size);", "else if (back) vk_guest_written(addr, size);", 1)
    if mutation == "untold":      # the texture cache does not hear of it
        code = code.replace("else if (back) gpu_told(addr, size);", "else if (back) (void)0;", 1)
    if mutation == "one-report":  # cb_done reports every note the old way
        notes = notes.replace("vk_gpu_wrote_back(r->back[i].addr, r->back[i].size)", "vk_gpu_written(r->back[i].addr, r->back[i].size)", 1)
    return r'''
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include "vk.h"
#include "vk_exec.h"
#include "host.h"
#include "nvn_api.h"
#include "nvn_pool_index.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
''' + records + r'''
typedef struct { uint64_t lo, hi; uint32_t part; } SRange;
static uint32_t spend_part = 1;
static volatile int32_t shadow_any;   // no pool has shadow storage here
static pidx pool_index;
static PlatMutex pool_lock, shadow_lock;
static int nspend, cspend;
static SRange *spend;
static uint64_t s_wb_bytes;
static void grow(void **arr, int *cap, size_t elem) {
 *cap = *cap ? *cap * 2 : 16; *arr = realloc(*arr, (size_t)*cap * elem); CHECK(*arr);
}
static void *grow_notes(void *p, int *cap, size_t elem) {grow(&p,cap,elem);return p;}
void rt_log(const char *fmt, ...) {(void)fmt;}
void rt_fatal(const char *fmt, ...) {va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(2);}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
void plat_mutex_lock_shared(PlatMutex *m) {(void)m;}
void plat_mutex_unlock_shared(PlatMutex *m) {(void)m;}
static uint64_t qpc(void) {return 0;}
static void shadow_move(const PoolRec *r, uint64_t a, uint64_t n, int to_guest) {(void)r;(void)a;(void)n;(void)to_guest;CHECK(0);}
void mem_thaw(uint64_t a, uint64_t n) {(void)a;(void)n;CHECK(0);}
int mem_frozen(uint64_t a) {(void)a;return 0;}
int mem_freeze(uint64_t a) {(void)a;return 0;}
// ---- guest memory and its write watch: a bit per page, set by a CPU write, reset by a query
enum { REGIONS = 4, BYTES = REGIONS << 21 };
static uint8_t *guest;
static uint8_t bit[BYTES >> 12];
uint64_t mem_written_pages(uint64_t addr, uint64_t size, uint64_t *pages, uint64_t max) {
 uint64_t n=0,o=addr-(uintptr_t)guest;CHECK(o+size<=BYTES);
 for(uint64_t p=o>>12;p<(o+size)>>12 && n<max;p++)if(bit[p])bit[p]=0,pages[n++]=(uintptr_t)guest+(p<<12);
 return n;
}
static void cpu_write(uint64_t page) {bit[page]=1;guest[page<<12]^=1;}
''' + pages + "\n" + tables + "\n" + snaps + "\n" + mirror + "\n" + note_types + r'''
static PlatMutex flush_lock;
static uint32_t mepoch;
static uint32_t msub;
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
VKAPI_ATTR VkResult VKAPI_CALL vkResetDescriptorPool(VkDevice d, VkDescriptorPool p, VkDescriptorPoolResetFlags f) {(void)d;(void)p;(void)f;CHECK(0);return VK_SUCCESS;}
VKAPI_ATTR void VKAPI_CALL vkDestroyDescriptorPool(VkDevice d, VkDescriptorPool p, const VkAllocationCallbacks *a) {(void)d;(void)p;(void)a;CHECK(0);}
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {(void)v;(void)b;(void)a;CHECK(0);}
static CbRes *res;
static CbRes *cb_res(VkExec *ex) {(void)ex;if(!res)res=calloc(1,sizeof *res);CHECK(res);return res;}
''' + code + "\n" + notes + r'''
// the next submission's first access to the pool: its sync queues the pages written since the last one
static uint64_t sync_pages(PoolRec *r) {
 msub++;mepoch++;npend=0;mirror_sync(r);
 uint64_t n=0;for(int i=0;i<npend;i++){CHECK(pend[i].r==r);n+=pend[i].size>>12;}
 return n;
}
static void fence(void) {cb_done(res);res=NULL;}   // the submission's callbacks
#ifdef _WIN32
__declspec(dllimport) void *__stdcall VirtualAlloc(void *at, size_t n, unsigned long type, unsigned long protect);
static uint8_t *low_memory(size_t n) {
 for(uint64_t at=0x300000000ull;at<0x8000000000ull;at+=0x40000000){uint8_t *m=VirtualAlloc((void *)(uintptr_t)at,n,0x3000,4);if(m)return m;}
 return NULL;
}
#else
#include <sys/mman.h>
static uint8_t *low_memory(size_t n) {
 for(uint64_t at=0x300000000ull;at<0x8000000000ull;at+=0x40000000){
  void *m=mmap((void *)(uintptr_t)at,n,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
  if(m==(void *)(uintptr_t)at)return m;if(m!=MAP_FAILED)munmap(m,n);}
 return NULL;
}
#endif
int main(void) {
 guest=low_memory(BYTES);CHECK(guest && !((uintptr_t)guest>>39) && !((uintptr_t)guest&((1u<<21)-1)));
 PoolRec r={.kind=POOL_IMPORT,.lo=(uintptr_t)guest,.size=BYTES,.import_lo=(uintptr_t)guest,.import_hi=(uintptr_t)guest+BYTES,
            .buf=(VkBuffer)(uintptr_t)1,.mbuf=(VkBuffer)(uintptr_t)2,.mstate=MS_ON};
 pidx_ent e={.lo=r.lo,.hi=r.lo+r.size,.base=r.lo,.buf=&r,.key=&r};CHECK(pidx_insert(&pool_index,&e));
 VkExec ex;memset(&ex,0,sizeof ex);ex.fence=7;
 CHECK(sync_pages(&r)==0);
 // the CPU writes a page: the sync copies it
 cpu_write(5);CHECK(sync_pages(&r)==1 && pend[0].off==5<<12);
 CHECK(sync_pages(&r)==0);
 // a compute shader writes 100 pages of the mirror (its storage binding twice, one note): the write-back brings them to
 // guest memory, the mirror has them; the texture cache hears of them
 uint32_t since=0,now=0;vk_mem_changed((uintptr_t)guest+(64<<12),100<<12,0,&since);
 note_written_back(&ex,(uintptr_t)guest+(64<<12),100<<12);note_written_back(&ex,(uintptr_t)guest+(64<<12),100<<12);
 CHECK(res && res->nback==1 && !res->nwritten);
 fence();
 CHECK(sync_pages(&r)==0);
 CHECK(vk_mem_changed((uintptr_t)guest+(64<<12),100<<12,since,&now)==1);
 CHECK(vk_mem_changed((uintptr_t)guest+(300<<12),10<<12,now,&since)==0);
 // the same write every frame for a while: never copied again
 for(int f=0;f<30;f++){note_written_back(&ex,(uintptr_t)guest+(64<<12),100<<12);fence();CHECK(sync_pages(&r)==0);}
 // the CPU writes into those pages after the report: copied
 cpu_write(70);cpu_write(71);CHECK(sync_pages(&r)==2 && pend[0].off==70<<12);
 // a write through the pool's own buffer (no mirror for it): the mirror needs its pages
 note_written(&ex,(uintptr_t)guest+(200<<12),3<<12);CHECK(res->nwritten==1 && !res->nback);fence();
 CHECK(sync_pages(&r)==3 && pend[0].off==200<<12);
 // a copy or fill into the mirror (vk_exec_xfer.c reports it itself) and one that was not
 vk_gpu_wrote_back((uintptr_t)guest+(400<<12),8<<12);CHECK(sync_pages(&r)==0);
 vk_gpu_written((uintptr_t)guest+(400<<12),8<<12);CHECK(sync_pages(&r)==8);
 // a staged mirror's or a shadow's bytes keep their own way (vk_mem_gpu_wrote returns 0 for them): nothing else changed
 CHECK(!nspend);
 puts("mirror write-back checks passed");
 return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class MirrorWriteBackTests(unittest.TestCase):
    def run_fixture(self, folder, mutation=None):
        src = Path(folder) / f"fixture-{mutation or 'real'}.c"
        exe = src.with_suffix(".exe")
        src.write_text(source(mutation), encoding="utf-8")
        compiled = subprocess.run([str(CC), "-std=c11", "-O1", "-Wall", "-Werror", "-Wno-unused-function",
                                   "-Wno-unused-variable", "-Wno-unused-but-set-variable", "-I", str(ROOT / "runtime"),
                                   "-I", str(DEPS), "-I", str(DEPS / "vma"), str(src), "-o", str(exe)],
                                  capture_output=True, text=True)
        self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)

    def test_a_mirror_write_back_is_not_copied_again(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-mirror-wb-") as folder:
            run = self.run_fixture(folder)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("mirror write-back checks passed", run.stdout)

    def test_the_check_sees_the_old_report(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-mirror-wb-") as folder:
            for mutation in ("as-cpu", "untold", "one-report"):
                with self.subTest(mutation=mutation):
                    run = self.run_fixture(folder, mutation)
                    self.assertNotEqual(run.returncode, 0, mutation + ": " + run.stdout)


if __name__ == "__main__":
    unittest.main()
