"""CPU fixture for the partial mirror of a pool too large for video memory (GitHub #74, vk_memory.c).

The page bookkeeping, eviction, bind batches and prologue filter are extracted from production source and run against
inert Vulkan and VMA stubs: no GPU or game is needed. Checked: an access binds exactly the pages it covers and queues
their copies; a batch sends each page's last bind or unbind once and waits for the batch before it; pages used by an
unfinished submission are never unbound, the longest unused go first; an unbound page's memory is freed only after
its batch is done; nothing is bound when no page can be freed; copies queued for pages unbound since are dropped; the
last page ends with the buffer, whose size is a multiple of the driver's own sparse page alone (RADV: 4 KiB). A pool
without a copy in system memory (GitHub #99, "staged mirror") frees pages when there is none for an access, and only then
asks for one, between two commands; one with a buffer of its own is read there from then on while its mirror rests, but
not when the submission has written into the mirror; reads of unknown length stay on a staged pool's pages. What a refused
bind batch does, and random work with refused pages, is in test_pool_memory.py.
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


def source():
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    state = between(m, "typedef struct PPage {", "static int partial_available(")
    names = ("static void grow(void **arr, int *cap, size_t elem) {", "static void range_add(", "static uint64_t partial_room(", "static void pb_put(",
             "static VkResult page_bind(", "static void page_unbind(", "static int sub_done(", "static int pcand_cmp(",
             "static int partial_evict(", "static void partial_reclaim(", "static void partial_bound_now(", "static int mem_short(VkResult r) {", "static void finish_and_collect(", "static VkResult page_again(",
             "static int partial_fallback(", "static int partial_touch(",
             "static void partial_filter(", "static VkResult sparse_send(", "static VkResult sparse_pieces(", "static VkResult sparse_again(",
             "uint64_t vk_mem_sparse_flush(", "static int import_span(",
             "static uint32_t import_part(", "static uint64_t import_part_end(",
             "static void on_mirror(", "static void own_buffer(", "static int resting(", "static void mirror_rest(PoolRec *r) {", "int vk_mem_back_wanted(",
             "static void partial_refused(", "static void first_use(",
             "void vk_mem_use_unsized(", "void vk_mem_use(", "void vk_mem_pick(")
    code = between(m, "enum { BACK_WHOLE = 1", "\n// The job of the submission")
    code += "\n".join(line for line in m.splitlines() if line.startswith(("#define REST_SUBS", "#define BIND_TRY_NS", "static uint32_t pages_out;")))
    code += "\n" + "\n".join(function(m, n) for n in names)
    return r'''
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include "vk.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
typedef struct PoolRec {
 uint64_t lo,size,import_lo,import_hi;unsigned char partial;uint32_t pgshift,ptypes;struct PPage *pg;uint64_t npg;
 uint64_t psize;VkSparseMemoryBind *pb;int npb,cpb;VkBuffer mbuf,buf;unsigned mstate;uint32_t acc_sub;uint8_t no_shadow, staged;
 uint32_t nx;uint64_t xstride,xlen;VkBuffer *xbuf;   // nx 0: imported whole
 uint32_t imp_part,rest;uint8_t due,apart;
} PoolRec;
typedef struct {PoolRec *r;uint64_t off,size;} MRange;
enum {MS_NONE,MS_ON};
enum {ST_NONE,ST_WAIT,ST_ON};
#define STAGED_GUESS (5ull<<16)
static MRange *wbl;static int nwbl;   // the GPU's writes into mirrors this submission
static void mirror_create(PoolRec *r) {(void)r;CHECK(0);}
static uint32_t spend_part=1;static int staged_only;
static volatile int32_t n_whole;static uint64_t mirror_gen;
static int collected;
void vk_mem_collect(void) {collected++;}
int vk_mem_collect_try(void) {return 1;}
uint64_t kern_now_ns(void) {return 0;}
void plat_sleep_ms(uint32_t ms) {(void)ms;CHECK(0);}
void vk_queue_lock(void) {}
void vk_queue_unlock(void) {}
VkResult vkQueueWaitIdle(VkQueue q) {(void)q;CHECK(0);return VK_SUCCESS;}
static int lates;   // shadow storage made after all
static void shadow_late(PoolRec *r,const char *why) {CHECK(r->staged==ST_ON && why);r->staged=ST_NONE;r->buf=(VkBuffer)(uintptr_t)0x88;lates++;}
static uint32_t msub;
static void mirror_sync(PoolRec *r) {r->acc_sub=msub;}
typedef struct {uint64_t first_n,first_bytes;} MirrorAcc;
static MirrorAcc mrep;
static MRange *pend;static int npend,cpend;
void rt_fatal(const char *fmt,...) {va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(2);}
static int logs;
void rt_log(const char *fmt,...) {(void)fmt;logs++;}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
const char *cfg_get(const char *key) {(void)key;return NULL;}
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
static volatile int64_t president;   // vk_memory.c's, a tentative definition before its own
static uint64_t vram_other,vram_budget;   // used = the resident pages and the rest
int vk_mem_vram(uint64_t *used,uint64_t *budget,int *exact) {*used=(uint64_t)president+vram_other;*budget=vram_budget;*exact=1;return 1;}
void vk_device_fault_report(VkResult r) {(void)r;CHECK(0);}
static int allocs,frees,fail_alloc;
VkResult vmaAllocateMemory(VmaAllocator a,const VkMemoryRequirements *req,const VmaAllocationCreateInfo *ci,
                           VmaAllocation *out,VmaAllocationInfo *info) {
 (void)a;CHECK(req->size==65536 && req->alignment==65536 && req->memoryTypeBits==0x6);
 CHECK(ci->requiredFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
 if(fail_alloc)return VK_ERROR_OUT_OF_DEVICE_MEMORY;
 allocs++;*out=(VmaAllocation)(uintptr_t)(0x1000+allocs);
 memset(info,0,sizeof *info);info->deviceMemory=(VkDeviceMemory)(uintptr_t)0x77;info->offset=(VkDeviceSize)allocs<<16;
 return VK_SUCCESS;
}
void vmaFreeMemory(VmaAllocator a,VmaAllocation x) {(void)a;CHECK(x);frees++;}
static uint64_t timeline_done,binds_done;   // timeline_done: the fences whose callbacks have run
uint64_t vk_sync_fence_done(void) {return timeline_done;}
static uint64_t issued;static int fence_waits;
uint64_t vk_sync_issued(void) {return issued;}
int vk_sync_fence_wait(uint64_t v,uint64_t ns) {(void)ns;CHECK(v==issued);fence_waits++;if(v>timeline_done)timeline_done=v;return 1;}
VkResult vkWaitSemaphores(VkDevice d,const VkSemaphoreWaitInfo *w,uint64_t ns) {(void)d;(void)ns;if(*w->pValues>binds_done)binds_done=*w->pValues;return VK_SUCCESS;}
VkResult vkGetSemaphoreCounterValue(VkDevice d,VkSemaphore s,uint64_t *v) {
 (void)d;CHECK(s==(VkSemaphore)(uintptr_t)0x51);*v=binds_done;return VK_SUCCESS;   // never the GPU's own timeline
}
static int batches,last_count,last_wait;static uint64_t last_signal;static VkSparseMemoryBind last_binds[64];
VkResult vkQueueBindSparse(VkQueue q,uint32_t n,const VkBindSparseInfo *b,VkFence f) {
 (void)q;(void)f;CHECK(n==1 && b->bufferBindCount>=1 && b->bufferBindCount<=2 && b->signalSemaphoreCount==1);   // the first pool's binds are looked at
 const VkTimelineSemaphoreSubmitInfo *t=b->pNext;CHECK(t && t->signalSemaphoreValueCount==1);
 last_wait=b->waitSemaphoreCount?(int)t->pWaitSemaphoreValues[0]:0;CHECK(b->waitSemaphoreCount==t->waitSemaphoreValueCount);
 last_signal=t->pSignalSemaphoreValues[0];last_count=(int)b->pBufferBinds[0].bindCount;
 CHECK(last_count<=64);memcpy(last_binds,b->pBufferBinds[0].pBinds,sizeof *last_binds*(size_t)last_count);
 batches++;return VK_SUCCESS;
}
''' + state + code + r'''
#define PG 65536ull
static int resident(PoolRec *r,uint64_t p) {return r->pg[p].a!=NULL;}
int main(void) {
 ctx.timeline=(VkSemaphore)(uintptr_t)0x50;psem=(VkSemaphore)(uintptr_t)0x51;
 PoolRec r={.lo=0x100000,.size=64*PG,.import_lo=0x100000,.import_hi=0x100000+64*PG-100,.partial=1,.pgshift=16,
            .ptypes=0x6,.npg=64,.psize=64*PG,.mbuf=(VkBuffer)(uintptr_t)9,.buf=(VkBuffer)(uintptr_t)8,.mstate=MS_ON};
 r.pg=calloc(64,sizeof *r.pg);for(int i=0;i<64;i++)r.pg[i].pend=-1;
 plist=calloc(4,sizeof *plist);plist[0]=&r;npl=1;cpl=4;
 vram_budget=16*PG;vram_other=6*PG;pcap=8*PG;msub=1;   // room: 16 - 16/8 - 6 = 8 pages
 // an access binds the pages it covers, once, and queues their copies (merged)
 CHECK(partial_touch(&r,PG+16,2*PG));
 CHECK(!resident(&r,0) && resident(&r,1) && resident(&r,2) && resident(&r,3) && !resident(&r,4));
 CHECK(allocs==3 && president==(int64_t)(3*PG) && r.npb==3 && nppend==1 && mrep.first_n==3);
 CHECK(npend==1 && pend[0].off==PG && pend[0].size==3*PG);
 CHECK(partial_touch(&r,PG,PG) && allocs==3 && r.npb==3);
 // an access past the pool keeps the imported buffer
 CHECK(!partial_touch(&r,64*PG,4) && allocs==3);
 // the batch: three binds, no wait for a batch before it, then every page's entry cleared
 VkSemaphore s;uint64_t v=vk_mem_sparse_flush(&s);
 CHECK(v==1 && s==psem && batches==1 && last_count==3 && last_wait==0 && last_signal==1);
 for(int i=0;i<3;i++)CHECK(last_binds[i].memory==(VkDeviceMemory)(uintptr_t)0x77 && last_binds[i].size==PG);
 CHECK(r.npb==0 && nppend==0 && r.pg[1].pend==-1 && r.pg[3].pend==-1);
 // with nothing new, a part still waits for the last batch
 CHECK(vk_mem_sparse_flush(&s)==1 && batches==1);
 // submission 1 ended at timeline value 10; submissions 2..4 use pages 10..14
 sub_fence[1]=10;
 for(msub=2;msub<=4;msub++){CHECK(partial_touch(&r,(uint64_t)(8+msub)*PG,PG));sub_fence[msub&255]=10+msub;}
 msub=5;CHECK(president==(int64_t)(6*PG));
 // the room is 8 pages: 3 more need 1 page freed (and an eighth of the room, 1 page): only pages whose submission
 // finished go; with the timeline at 11 only submission 1's pages (1..3) may go, page 1..3 are the longest unused
 timeline_done=11;npend=0;
 CHECK(partial_touch(&r,40*PG,3*PG));
 CHECK(resident(&r,40) && resident(&r,41) && resident(&r,42));
 int unbound=0;for(int i=1;i<=3;i++)unbound+=!resident(&r,i);
 CHECK(unbound==1 && resident(&r,10) && resident(&r,11) && resident(&r,12) && president<=(int64_t)(8*PG));
 CHECK(frees==0 && npfree==1 && pfree[0].val==0);
 // the batch sends the binds and the unbind, waits for batch 1; the freed page's memory waits for batch 2 to end
 v=vk_mem_sparse_flush(&s);CHECK(v==2 && last_wait==1 && last_count==7);   // pages 10-12 and 40-42 bound, one of 1-3 unbound
 int unbinds=0;for(int i=0;i<last_count;i++)unbinds+=last_binds[i].memory==VK_NULL_HANDLE;
 CHECK(unbinds==1 && frees==0 && pfree[0].val==2);
 binds_done=2;msub=6;CHECK(partial_touch(&r,40*PG,PG));v=vk_mem_sparse_flush(&s);
 CHECK(v==2 && frees==0);   // nothing new: no batch, no free yet
 CHECK(partial_touch(&r,50*PG,PG));v=vk_mem_sparse_flush(&s);CHECK(v==3 && frees==1 && npfree==1 && pfree[0].val==3);
 // over the room with nothing that may be freed (every page used by this submission): bound anyway, since an
 // access through the imported buffer beside the others through the mirror would not see their writes in order
 timeline_done=100;msub=7;sub_fence[6]=50;
 for(uint64_t p=0;p<64;p++)if(resident(&r,p))r.pg[p].last=msub;
 int before=allocs;CHECK(partial_touch(&r,20*PG,2*PG) && allocs==before+2 && president>(int64_t)(8*PG));
 v=vk_mem_sparse_flush(&s);CHECK(v==4 && r.npb==0);
 // a span far larger than the room too (no more "half the room" limit)
 before=allocs;CHECK(partial_touch(&r,24*PG,6*PG) && allocs==before+6);
 v=vk_mem_sparse_flush(&s);CHECK(v==5);
 // a page unbound and bound again before its batch is one entry, the last: page 50, unused since submission 2,
 // goes first; bound again, its unbind becomes a bind
 sub_fence[7]=60;msub=8;r.pg[50].last=2;
 CHECK(partial_touch(&r,30*PG,PG) && !resident(&r,50) && resident(&r,30));
 int found=0;for(int i=0;i<r.npb;i++)if(r.pb[i].resourceOffset==50*PG){found++;CHECK(r.pb[i].memory==VK_NULL_HANDLE);}
 CHECK(found==1);
 int entries=r.npb;CHECK(partial_touch(&r,50*PG,PG) && resident(&r,50));
 found=0;for(int i=0;i<r.npb;i++)if(r.pb[i].resourceOffset==50*PG){found++;CHECK(r.pb[i].memory!=VK_NULL_HANDLE);}
 CHECK(found==1 && r.npb>=entries);
 // no video memory for a page: the imported buffer at once, with no second eviction after the failed page (what it
 // frees would come back only after its unbind batch, GitHub #102); the one that makes room for the span stays
 {int64_t ev=p_evictions;fail_alloc=1;CHECK(!resident(&r,60) && !partial_touch(&r,60*PG,PG) && !resident(&r,60));
  fail_alloc=0;CHECK(p_evictions<=ev+1);}
 // a span larger than the whole room keeps the imported buffer at once: no page bound, none evicted
 // (GitHub #102: a binding with no size reached 3715 MiB on a 4 GB card and bound and evicted pages at every draw)
 // (a budget of 64 pages: room 64 - 64/8 - 6 = 50, the whole pool's 64 pages do not fit)
 {vram_budget=64*PG;int b0=allocs;int64_t ev=p_evictions,unb=p_unbinds;
  CHECK(!resident(&r,44) && !partial_touch(&r,0,64*PG-100));
  CHECK(allocs==b0 && p_evictions==ev && p_unbinds==unb && !resident(&r,44) && pcap==50*PG);vram_budget=16*PG;}
 // pages an access already has are this submission's: an eviction for the rest of its span does not take them
 {msub=9;sub_fence[8]=70;timeline_done=200;for(uint64_t q=0;q<64;q++)if(resident(&r,q))r.pg[q].last=1;
  CHECK(resident(&r,21) && !resident(&r,22));pcap=0;
  CHECK(partial_touch(&r,21*PG,2*PG) && resident(&r,21) && resident(&r,22) && r.pg[21].last==9 && r.pg[22].last==9);}
 // an empty access binds its first page
 CHECK(!resident(&r,5) && partial_touch(&r,5*PG+8,0) && resident(&r,5));
 // copies queued for pages unbound since are dropped; the pool's last page is not copied past its end
 npend=0;range_add(&pend,&npend,&cpend,&r,62*PG,2*PG);range_add(&pend,&npend,&cpend,&r,21*PG,PG);
 CHECK(!resident(&r,62) && !resident(&r,63) && resident(&r,21));
 partial_filter();CHECK(npend==1 && pend[0].off==21*PG && pend[0].size==PG);
 // an indexed indirect draw's indices: the imported buffer, unless the GPU wrote into the mirror there in this
 // submission; then the mirror, with the written range resident
 VkMemSpan ib={.buffer=r.buf,.offset=56*PG+64,.pool=&r};
 MRange w[2]={{&r,2*PG,PG},{&r,57*PG,3*PG}};wbl=w;nwbl=1;
 vk_mem_use_unsized(&ib,PG);CHECK(ib.buffer==r.buf && !resident(&r,56) && !resident(&r,59));
 nwbl=2;vk_mem_use_unsized(&ib,PG);
 CHECK(ib.buffer==r.mbuf && resident(&r,56) && resident(&r,57) && resident(&r,58) && resident(&r,59));
 // the last page of a buffer that ends inside it: the bind ends there too
 {PoolRec q={.lo=0x100000,.size=3*PG-0x5800,.import_lo=0x100000,.import_hi=0x100000+3*PG-0x5800,.partial=1,.pgshift=16,
             .ptypes=0x6,.npg=3,.psize=3*PG-0x5000,.mbuf=(VkBuffer)(uintptr_t)11,.mstate=MS_ON,.staged=ST_ON};
  q.pg=calloc(3,sizeof *q.pg);for(int i=0;i<3;i++)q.pg[i].pend=-1;
  plist[1]=&q;npl=2;vram_budget=64*PG;pcap=partial_room();msub=10;sub_fence[9]=210;
  VkMemSpan sp={.offset=PG+5,.pool=&q,.want=2*PG};   // no buffer of its own in the span
  vk_mem_use(&sp);CHECK(sp.buffer==q.mbuf && sp.offset==PG+5 && resident(&q,1) && resident(&q,2) && !resident(&q,0));
  CHECK(q.npb==2 && q.pb[0].size==PG && q.pb[1].resourceOffset==2*PG && q.pb[1].size==PG-0x5000);
  // a read of unknown length: the mirror with at most STAGED_GUESS bytes of it, not the whole guess; its first page here
  VkMemSpan u={.offset=8,.pool=&q};nwbl=0;vk_mem_use_unsized(&u,UINT64_MAX);
  CHECK(u.buffer==q.mbuf && resident(&q,0) && !lates);
  // no memory for a page: the pool gets shadow storage, and this access and the next ones that fail take it
  partial_evict(3*PG);CHECK(resident(&q,0));   // this submission's
  sub_fence[10]=300;msub=11;timeline_done=299;partial_evict(UINT64_MAX);CHECK(resident(&q,0));   // its callbacks have not run
  timeline_done=300;partial_evict(UINT64_MAX);CHECK(!resident(&q,0) && !resident(&q,1) && !resident(&q,2));
  // refused, and there is nothing to free: no buffer for the access, and vk_mem_give_back is asked for; until it has been
  // there nothing is tried again, and for the rest of the submission no page is freed in vain
  fail_alloc=1;issued=300;VkMemSpan e={.offset=PG,.pool=&q,.want=4};vk_mem_pick(&e);
  CHECK(!lates && !e.buffer && q.staged==ST_ON && q.apart && back_wanted==BACK_APART && refused_here && fence_waits==1 && collected==1);
  VkMemSpan e2={.offset=PG,.pool=&q,.want=4};vk_mem_use(&e2);CHECK(!e2.buffer && fence_waits==1);
  q.apart=0;VkMemSpan e3={.offset=PG,.pool=&q,.want=4};vk_mem_use(&e3);CHECK(!e3.buffer && q.apart && fence_waits==1);
  // what it does then: the pool has a buffer of its own, the mirror rests, and comes back later
  q.apart=0;back_wanted=refused_here=0;shadow_late(&q,"a test");mirror_rest(&q);
  VkMemSpan f={.offset=PG,.pool=&q,.want=4};vk_mem_pick(&f);
  CHECK(lates==1 && q.staged==ST_NONE && f.buffer==q.buf && f.offset==PG);
  VkMemSpan g={.buffer=q.buf,.offset=PG,.pool=&q,.want=4};vk_mem_use(&g);CHECK(lates==1 && g.buffer==q.buf);fail_alloc=0;
  msub+=REST_SUBS;vk_mem_use(&g);CHECK(g.buffer==q.buf);msub++;
  vk_mem_use(&g);CHECK(g.buffer==q.mbuf && resident(&q,1));   // room again: the mirror
  // a pool with a buffer of its own: read there from now on, unless this submission has written into the mirror
  fail_alloc=1;uint64_t gen=mirror_gen;VkMemSpan h={.buffer=q.buf,.offset=2*PG,.pool=&q,.want=4};vk_mem_use(&h);
  CHECK(h.buffer==q.buf && !q.apart && !back_wanted && !refused_here && resting(&q) && mirror_gen>gen);
  q.rest=0;MRange own={&q,PG,4};wbl=&own;nwbl=1;vk_mem_use(&h);
  CHECK(!h.buffer && q.apart && back_wanted==BACK_APART && refused_here && !resting(&q));nwbl=0;
 }
 CHECK(logs>0 && cpl==4);
 puts("partial mirror checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class PartialMirrorTests(unittest.TestCase):
    def test_pages_binds_and_evictions(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-partial-mirror-") as folder:
            path = Path(folder) / "fixture.c"
            path.write_text(source(), encoding="utf-8")
            for opt in ("-O0", "-O2"):
                with self.subTest(opt=opt):
                    executable = Path(folder) / f"fixture{opt}.exe"
                    compiled = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                               "-Wno-unused-variable", "-I", str(ROOT / "runtime"), "-I", str(DEPS),
                                               "-I", str(DEPS / "vma"), str(path), "-o", str(executable)],
                                              capture_output=True, text=True)
                    self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
                    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=20)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("partial mirror checks passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
