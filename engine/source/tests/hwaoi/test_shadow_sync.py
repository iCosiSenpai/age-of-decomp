"""CPU fixture for the copies into shadow storage (GitHub #92, vk_memory.c "shadow storage").

On a Steam Deck in the import mode every sync of every part of a submission asked the write watch about the whole 4.6 GiB
pool, 31 to 64 ms a frame, because nothing made the snapshots that let idle regions be frozen. The sync, the snapshots
and the freeze pass are extracted from production source and run against guest memory with a page-exact write watch that
refuses to be asked about a frozen region. Over 900 submissions of one to three parts the CPU writes mostly into one of
six 2 MiB regions, now and then into another, before a submission and while it is recorded; the GPU writes into the
shadow, and the callbacks that bring its bytes back run late. Checked at every part: the shadow holds, byte for byte, the
last write to each byte that was made before the submission, the CPU's to bytes the same part writes itself included; at
the end guest memory and the shadow are equal. Also: the idle regions end up frozen and are asked no more, a write into
one thaws it and is seen, and each region is asked once a submission however many parts it has. Asking none of it, or
leaving out the bytes the same part writes (0.4.3), makes the check fail. And a GPU write reported for a staged mirror is
told to who asks whether memory changed (the texture cache: what was rendered there is out of date, also when guest memory
had the same bytes before), in a frozen region too, while the syncs have nothing to copy for it.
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


def between(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


def source(mutation=None):
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    records = between(m, "enum { POOL_IMPORT = 1", "static void mirror_forget(PoolRec *r);")
    tables = between(m, "#define GEN_CHUNK_SHIFT 28", "void vk_guest_written(")
    snaps = between(m, "#define SNAP_SHIFT 21", "// gen_lock held exclusively. Queries the regions r0..r1")
    code = function(m, "void vk_guest_written(") + "\n" + snaps + "\n".join(function(m, n) for n in (
        "static uint64_t snap_regions(", "static int query_stamp(", "static uint8_t *shadow_at(", "static void copy_from_wc(",
        "static void shadow_move(", "static void shadow_touch(PoolRec *r) {", "static void shadow_copy(", "static void shadow_sync_pool(",
        "void vk_mem_shadow_sync(", "void vk_mem_gpu_pending(", "void vk_mem_part_sent(", "static void gpu_told(", "static void gpu_written(", "void vk_gpu_written(",
        "int vk_mem_changed(", "int vk_mem_changed_snap(",
        "static void freeze_pass("))
    if mutation == "no-sync":       # a region asked once is never asked again
        code = code.replace("if (snap_at[r] == epoch) { r++; continue; }", "if (snap_at[r]) { r++; continue; }", 1)
    if mutation == "own-writes":    # up to 0.4.3: the bytes the same part writes later are left out
        code = code.replace(" && spend[i].part != spend_part && ", " && ", 1)
    if mutation == "not-told":      # only the pages whose bytes changed are stamped
        code = code.replace("if (brought) gpu_told(addr, size);", "if (brought) (void)0;", 1)
    if mutation == "all-stamped":   # the syncs take the whole range for written
        code = code.replace("if (brought) gpu_told(addr, size);", "if (brought) vk_guest_written(addr, size);", 1)
    return r'''
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#if defined(__SSE4_1__)
#include <smmintrin.h>
#endif
#include "vk.h"
#include "host.h"
#include "nvn_api.h"
#include "nvn_pool_index.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
''' + records + r'''
typedef struct { uint64_t lo, hi; uint32_t part; } SRange;
static uint32_t spend_part = 1;
static volatile int32_t shadow_any = 1;
static pidx pool_index;
static PlatMutex pool_lock, shadow_lock;
static PoolRec **stouch;
static int nstouch, cstouch, nspend, cspend;
static SRange *spend;
static uint64_t shadow_chunk = 1ull << 30;
uint64_t s_syncs, s_copied, s_queries, s_untracked, s_wb_bytes, s_ticks;
static void grow(void **arr, int *cap, size_t elem) {
 *cap = *cap ? *cap * 2 : 16; *arr = realloc(*arr, (size_t)*cap * elem); CHECK(*arr);
}
void rt_log(const char *fmt, ...) {(void)fmt;}
void rt_fatal(const char *fmt, ...) {va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(2);}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
void plat_mutex_lock_shared(PlatMutex *m) {(void)m;}
void plat_mutex_unlock_shared(PlatMutex *m) {(void)m;}
static uint64_t qpc(void) {return 0;}
// ---- guest memory and its write watch: a bit per page, set by a write, reset by a query; frozen regions
enum { REGIONS = 6, BYTES = REGIONS << 21 };
static uint8_t *guest;
static uint8_t bit[BYTES >> 12], frozen[REGIONS], held[REGIONS];
static uint64_t asked_mib, asked_calls, thaws;
static uint64_t off_of(uint64_t a) {return a-(uintptr_t)guest;}
uint64_t mem_written_pages(uint64_t addr, uint64_t size, uint64_t *pages, uint64_t max) {
 uint64_t n=0,o=off_of(addr);CHECK(o+size<=BYTES);asked_mib+=size>>20;asked_calls++;
 for(uint64_t r=o>>21;r<=(o+size-1)>>21;r++)CHECK(!frozen[r] || held[r]==2);   // 2: the query right after a freeze
 for(uint64_t p=o>>12;p<(o+size)>>12 && n<max;p++)if(bit[p])bit[p]=0,pages[n++]=(uintptr_t)guest+(p<<12);
 return n;
}
int mem_frozen(uint64_t a) {return frozen[off_of(a)>>21] && held[off_of(a)>>21]!=2;}
int mem_freeze(uint64_t a) {uint64_t r=off_of(a)>>21;CHECK(!(off_of(a)&((1u<<21)-1)));if(held[r]==1)return 0;frozen[r]=1;held[r]=2;return 1;}
void mem_thaw(uint64_t a, uint64_t n) {for(uint64_t r=off_of(a)>>21;r<=(off_of(a)+n-1)>>21;r++)frozen[r]=0,held[r]=1;}
int nvn_gpu_only_dummy;
static uint32_t epoch;
uint32_t vk_texture_epoch(void) {return epoch;}
''' + tables + code + r'''
static uint8_t *shadow, *model, *late;   // late: bytes written while the submission is recorded; it may miss them
static uint32_t seed = 0x2468ace;
static uint32_t rnd(uint32_t n) {seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;return seed%n;}
static void cpu_write(uint64_t off, uint64_t size, uint8_t v, int during) {
 for(int i=0;i<nspend;i++)if(spend[i].lo<(uintptr_t)guest+off+size && spend[i].hi>(uintptr_t)guest+off)return;   // the game's race
 for(uint64_t r=off>>21;r<=(off+size-1)>>21;r++)if(frozen[r])frozen[r]=0,held[r]=0,thaws++;   // the write faults and thaws
 for(uint64_t p=off>>12;p<=(off+size-1)>>12;p++)bit[p]=1;
 memset(guest+off,v,size);memset(model+off,v,size);if(during)memset(late+off,1,size);
}
static void some_writes(int n, int during) {
 while(n-->0){
  uint64_t r=rnd(40) ? 2 : rnd(REGIONS-1),off=(r<<21)+rnd((2u<<20)-20000),size=1+rnd(rnd(3) ? 500 : 20000);   // region 5: none
  cpu_write(off,size,(uint8_t)rnd(256),during);}
}
typedef struct { uint64_t off, size; } Note;
static Note notes[8192];
static int nhead, ntail;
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
 shadow=calloc(1,BYTES);model=calloc(1,BYTES);late=calloc(1,BYTES);
 // the pool starts and ends inside a region, as the game's do
 PoolRec r={.kind=POOL_IMPORT,.lo=(uintptr_t)guest+0x3000,.size=BYTES-0x8000,.import_lo=(uintptr_t)guest+0x3000,
            .import_hi=(uintptr_t)guest+BYTES-0x5000,.smap=shadow+0x3000,.buf=(VkBuffer)(uintptr_t)1};
 pidx_ent e={.lo=r.lo,.hi=r.lo+r.size,.base=r.lo,.buf=&r,.key=&r};CHECK(pidx_insert(&pool_index,&e));
 freeze_idle=20;
 uint64_t first_mib=0,last_mib=0;int refrozen=0;
 for(int s=1;s<=900;s++){
  memset(late,0,BYTES);
  some_writes((int)rnd(6),0);
  epoch++;ww_ep++;                                    // vk_texture_new_submit, vk_mem_mirror_begin
  freeze_pass();for(int k=0;k<REGIONS;k++)if(held[k]==2)held[k]=0;
  uint64_t mib=asked_mib,calls=asked_calls;
  for(int part=1+(int)rnd(3);part>0;part--){
   uint64_t off[4],size[4];uint8_t v[4];int n=(int)rnd(4);
   for(int k=0;k<n;k++){off[k]=(1u<<22)+0x3000+rnd((2u<<20)-40000);size[k]=1+rnd(rnd(3) ? 300 : 9000);v[k]=(uint8_t)rnd(256);   // region 2 again
    vk_mem_gpu_pending((uintptr_t)guest+off[k],size[k]);CHECK(ntail<8192);notes[ntail++]=(Note){off[k],size[k]};}
   shadow_touch(&r);vk_mem_shadow_sync();              // the part's prologue
   for(uint64_t i=0x3000;i<BYTES-0x5000;i+=64)if(memcmp(shadow+i,model+i,64))
    for(uint64_t b=i;b<i+64;b++)if(shadow[b]!=model[b] && !late[b]){fprintf(stderr,"submission %d: byte %#llx is %02x, not %02x\n",s,(unsigned long long)b,shadow[b],model[b]);exit(3);}
   vk_mem_part_sent();
   for(int k=0;k<n;k++)memset(shadow+off[k],v[k],size[k]),memset(model+off[k],v[k],size[k]),memset(late+off[k],0,size[k]);   // the GPU
   if(part>1)some_writes((int)rnd(3),1);
  }
  if(s==1)first_mib=asked_mib-mib;
  if(s>700){last_mib+=asked_mib-mib;CHECK(asked_calls-calls<=REGIONS);}
  // the fences' callbacks, late
  for(int k=(int)rnd(9);k>0 && nhead<ntail;k--,nhead++)vk_gpu_written((uintptr_t)guest+notes[nhead].off,notes[nhead].size);
  for(int k=0;k<REGIONS;k++)if(held[k]==1 && !rnd(30))held[k]=0;   // a thaw's hold ends
  refrozen+=frozen[5];
 }
 while(nhead<ntail){vk_gpu_written((uintptr_t)guest+notes[nhead].off,notes[nhead].size);nhead++;}
 epoch++;shadow_touch(&r);vk_mem_shadow_sync();
 CHECK(!nspend && !memcmp(guest+0x3000,model+0x3000,BYTES-0x8000) && !memcmp(shadow+0x3000,model+0x3000,BYTES-0x8000));
 CHECK(first_mib==12 && last_mib/200<=5 && refrozen>700 && thaws>3 && !s_untracked);   // 12 MiB asked at first, a third later
 // a staged mirror's write: region 3 is frozen or asked, the range starts and ends inside a page
 for(int froze=0;froze<2;froze++){
  uint64_t a=(uintptr_t)guest+(3u<<21)+5000,n=9000,reg=a>>REG_SHIFT;uint32_t g,h;
  mem_thaw(a,n);held[3]=0;epoch++;vk_mem_changed(a,n,0,&g);
  if(froze){CHECK(mem_freeze((uintptr_t)guest+(3u<<21)));held[3]=0;CHECK(mem_frozen(a));}
  epoch++;CHECK(!vk_mem_changed(a,n,g,&g) && !vk_mem_changed_snap(a,n,g,epoch,&g));
  uint32_t syncs=reg_max[reg];r.smap=NULL;r.staged=ST_ON;vk_gpu_written(a,n);r.smap=shadow+0x3000;r.staged=ST_NONE;
  epoch++;int told=vk_mem_changed(a,n,g,&h),snap=vk_mem_changed_snap(a,n,g,epoch,&h),edge=vk_mem_changed(a+n+4096,4096,g,&g);
  if(told!=1 || snap!=1 || edge || reg_max[reg]!=syncs){fprintf(stderr,"told %d %d, beside it %d, syncs %u to %u\n",told,snap,edge,syncs,reg_max[reg]);exit(4);}
  CHECK(!vk_mem_changed(a,n,h,&h) && !vk_mem_changed_snap(a,n,h,epoch,&h));
 }
 puts("shadow sync checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class ShadowSyncTests(unittest.TestCase):
    def run_fixture(self, folder, opt, mutation=None):
        path = Path(folder) / "fixture.c"
        path.write_text(source(mutation), encoding="utf-8")
        executable = Path(folder) / f"fixture{opt}{mutation or ''}.exe"
        compiled = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                   "-Wno-unused-variable", "-Wno-unused-but-set-variable", "-Wno-unused-but-set-global",
                                   "-Wno-unknown-warning-option", "-I", str(ROOT / "runtime"), "-I", str(DEPS),
                                   "-I", str(DEPS / "vma"), str(path), "-o", str(executable)],
                                  capture_output=True, text=True)
        self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
        return subprocess.run([str(executable)], capture_output=True, text=True, timeout=300)

    def test_every_byte_and_idle_regions(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-shadow-sync-") as folder:
            run = self.run_fixture(folder, "-O2")
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("shadow sync checks passed", run.stdout)

    def test_the_check_sees_stale_bytes(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-shadow-sync-") as folder:
            for mutation in ("no-sync", "own-writes"):
                with self.subTest(mutation=mutation):
                    run = self.run_fixture(folder, "-O2", mutation)
                    self.assertEqual(run.returncode, 3, run.stdout + run.stderr)
            for mutation in ("not-told", "all-stamped"):
                with self.subTest(mutation=mutation):
                    run = self.run_fixture(folder, "-O2", mutation)
                    self.assertEqual(run.returncode, 4, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
