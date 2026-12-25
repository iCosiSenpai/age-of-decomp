"""CPU fixture for a pool whose mirror has no copy in system memory beside it (GitHub #99, vk_memory.c "staged mirror").

On Linux, and where a driver refuses to import a pool, the game's 4.6 GiB pool was in memory three times: guest memory, a
shadow of it the GPU can read, and the mirror in video memory. With a mirror the shadow is gone: the pages written go
through transient host memory. The staged section, copy_ranges and the bookkeeping of pending GPU writes are
extracted from production source and run against a small machine of their own: guest memory, a mirror, a GPU that runs
the recorded copies and writes late (up to three submissions behind), fences whose callbacks run in order. Over 4,000
random submissions the CPU writes anywhere except in a declared range whose write-back has not arrived (it puts back what
the mirror has there, in every mode), often in the same page as one, and the GPU writes anywhere, half of the time only a part of the range its shader declares, or
nothing of it (a list it appends to, whose filled part only the GPU knows). Checked at every submission the GPU runs: the
mirror holds, byte for byte, the last write to each byte in order, the ones the CPU made to bytes the same submission
writes itself included, and the ones it made to declared bytes the GPU left alone as soon as the write-back had arrived,
reported or not; at the end guest memory does too. A CPU write into a page a write-back is done with, while it is still at
the others, reaches the mirror a submission later. A write-back that changes nothing makes no page look written, and one
that changes a word only that word's page. Also: a new mirror starts with zeros
where nothing was ever written, the chunks are reused and given back, a pool finalized meanwhile gets no bytes and its
memory is not read any more, a pool that gets no mirror has shadow storage with its bytes in place, one with a partial
mirror gets that only for an access its pages cannot hold, a mirror given back in the middle of a submission (GitHub #71)
loses no write of the GPU's, a range written before and after that included, every report tells the texture cache of the
whole range, a driver that refuses all new memory for 120 submissions in a row changes nothing, and
leaving out any of these rules makes the check fail. One thread, one pool: lock order and two pools at once are not covered.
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
    staged = between(m, "#define STAGE_CHUNK ", "static int copy_ranges(")
    small = staged.replace("#define STAGE_CHUNK (8ull << 20)", "#define STAGE_CHUNK (10ull << 10)")
    small = small.replace("#define STAGE_BULK (64ull << 20)", "#define STAGE_BULK (40ull << 10)")
    assert small != staged
    code = "\n".join(function(m, n) for n in (
        "static void range_add(MRange **a", "static int range_cmp(", "static int copy_parts(", "static uint32_t import_part(",
        "static uint64_t import_part_end(")) + "\n" + small
    code += "\n".join(function(m, n) for n in (
        "static int copy_ranges(", "void vk_mem_gpu_pending(", "void vk_mem_part_sent(", "static void gpu_written(", "void vk_gpu_written(", "static void mirror_create(",
        "static void own_buffer("))
    draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    notes = between(draw, "typedef struct { uint64_t addr, size; } Range;", "static CbRes *cur;")
    code += "\n" + "\n".join(function(draw, n) for n in ("void vk_exec_draw_given_back(", "static void note_written("))
    code = code.replace("r->written = grow(r->written,", "r->written = grow_notes(r->written,")
    plain = code
    if mutation == "pending":     # the bytes of GPU writes on their way are no longer left out
        code = code.replace("if (spend[i].lo < b && spend[i].hi > a && spend[i].part != spend_part && (int32_t)(spend[i].part - r->back_part) > 0) {", "if (0) {", 1)
    if mutation == "own-writes":  # up to 0.4.3: the bytes the same submission writes later are left out as well
        code = code.replace(" && spend[i].part != spend_part && ", " && ", 1)
    if mutation == "late-data":   # the GPU's bytes reach guest memory after the write was reported
        code = code.replace("vk_completion_add(fence, stage_done, stage_job);", "late_job = stage_job;", 1)
    if mutation == "settled":     # after a give-back the copies still leave out what guest memory has got
        code = code.replace(" && (int32_t)(spend[i].part - r->back_part) > 0) {", ") {", 1)
    if mutation == "not-again":   # what a copy leaves out is not asked for again
        code = code.replace("    stamp_range(a & ~0xfffull, b, ++gen_now);\n", "    (void)a, (void)b;\n", 1)
    if mutation == "not-arrived":   # the copies leave out what guest memory has got until it is reported
        code = code.replace("            b->r->back_part = j->part;\n", "            (void)0;\n", 1)
    if mutation == "missed":      # a page whose difference is not seen: the GPU's bytes never reach guest memory
        code = code.replace("if (!bytes_differ(g, s, b - a)) continue;", "if (!bytes_differ(g, s, (b - a) / 2)) continue;", 1)
    if mutation == "all-stamped":   # up to now: everything declared looks written when the write-back arrives
        code = code.replace("if (brought) gpu_told(addr, size);", "if (brought) vk_guest_written(addr, size);", 1)
    if mutation == "not-told":      # the texture cache hears of no write that changed nothing
        code = code.replace("if (brought) gpu_told(addr, size);", "if (brought) (void)0;", 1)
    if mutation == "one-note":      # a range written again after a give-back keeps its old note, which has arrived
        code = code.replace("int i = r->noted;", "int i = 0;", 1)
    if mutation == "all-copied":    # and every byte of it was written into guest memory again
        code = code.replace("if (!bytes_differ(g, s, b - a)) continue;", "", 1)
    if mutation == "no-settle":   # the parts sent of the submission being recorded are not brought back
        code = code.replace("""        stage_bring(stage_job);
        if (stage_job->part)""", "        if (stage_job->part)", 1)
    assert mutation is None or code != plain, mutation
    return r'''
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include "vk.h"
#include "host.h"
#include "cfg.h"
#include "nvn_api.h"
#include "nvn_pool_index.h"
#include "vk_exec.h"
#include "platform/platform.h"
#include "write_census.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
const char *cfg_get(const char *name) {CHECK(!strcmp(name,"TOTK_WRITE_CENSUS"));return "1";}
uintptr_t plat_exe_base(void) {return 0;}
''' + records + r'''
typedef struct { uint64_t lo, hi; uint32_t part; } SRange;
static uint32_t spend_part = 1, sub_part = 1;
typedef struct { PoolRec *r; uint64_t off, size; } MRange;
typedef struct { uint64_t first_n, first_bytes; } MirrorAcc;
#define GEN_PAGE_SHIFT 12
#define GEN_CHUNK_SHIFT 28
#define GEN_PER_CHUNK (1u << (GEN_CHUNK_SHIFT - GEN_PAGE_SHIFT))
#define SNAP_SHIFT 21
static uint32_t gen_now;
static uint32_t *gen_chunk[(1ull << 39) >> GEN_CHUNK_SHIFT];
static uint32_t reg_max[(1ull << 39) >> SNAP_SHIFT];
static volatile int32_t shadow_any = 1, n_staged;
static int32_t n_imports, n_import_failures;
static pidx pool_index;
static PlatMutex pool_lock, gen_lock, shadow_lock;
static uint64_t pool_gen, mirror_gen;
static SRange *spend;
static int nspend, cspend;
uint64_t s_wb_bytes;
static MRange *pend, *wbl;
static int npend, cpend, nwbl, cwbl;
static VkBufferCopy *mregions, *xregions;
static int cregions, cxregions;
static MirrorAcc mrep;
static uint32_t msub;
static void grow(void **arr, int *cap, size_t elem) {
 *cap = *cap ? *cap * 2 : 16; *arr = realloc(*arr, (size_t)*cap * elem); CHECK(*arr);
}
static char last_log[512];
void rt_log(const char *fmt, ...) {va_list a;va_start(a,fmt);vsnprintf(last_log,sizeof last_log,fmt,a);va_end(a);}
void rt_fatal(const char *fmt, ...) {va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(2);}
static int shadow_held;
void plat_mutex_lock(PlatMutex *m) {if(m==&shadow_lock){CHECK(!shadow_held);shadow_held=1;}}
void plat_mutex_unlock(PlatMutex *m) {if(m==&shadow_lock){CHECK(shadow_held);shadow_held=0;}}
void plat_mutex_lock_shared(PlatMutex *m) {(void)m;}
void plat_mutex_unlock_shared(PlatMutex *m) {(void)m;}
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}

// ---- the machine: guest memory, the mirror, and buffers of host memory known by their handles
enum { PAGES = 24, BYTES = PAGES * 4096 };
static uint8_t *guest, *model;       // the pool's memory; the last write to every byte, in order
static uint8_t *mirror;
typedef struct { uint8_t *at; uint64_t size; int live; } Buf;
static Buf bufs[4096];
static int nbufs = 1, live_chunks;
static uint8_t *mem_of(VkBuffer b) {CHECK(bufs[(uintptr_t)b].live);return bufs[(uintptr_t)b].at;}
static VkBuffer new_buf(uint8_t *at, uint64_t size) {CHECK(nbufs<4096);bufs[nbufs]=(Buf){at,size,1};return (VkBuffer)(uintptr_t)nbufs++;}
static int refusing, refused;            // the driver has no memory for anything new (GitHub #71)
static int mem_short(VkResult r) {return r==VK_ERROR_OUT_OF_DEVICE_MEMORY;}
VkResult vmaCreateBuffer(VmaAllocator v, const VkBufferCreateInfo *bi, const VmaAllocationCreateInfo *ai, VkBuffer *b,
                         VmaAllocation *out, VmaAllocationInfo *info) {
 (void)v;CHECK(ai->flags & VMA_ALLOCATION_CREATE_MAPPED_BIT);
 if(refusing){refused++;return VK_ERROR_OUT_OF_DEVICE_MEMORY;}
 memset(info,0,sizeof *info);info->pMappedData=malloc((size_t)bi->size);CHECK(info->pMappedData);
 *b=new_buf(info->pMappedData,bi->size);*out=(VmaAllocation)(void *)*b;live_chunks++;return VK_SUCCESS;
}
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {
 (void)v;CHECK((void *)a==(void *)b);free(mem_of(b));bufs[(uintptr_t)b].live=0;live_chunks--;
}
VkResult vmaFlushAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize n) {(void)v;(void)a;(void)o;(void)n;return VK_SUCCESS;}
VkResult vmaInvalidateAllocation(VmaAllocator v, VmaAllocation a, VkDeviceSize o, VkDeviceSize n) {(void)v;(void)a;(void)o;(void)n;return VK_SUCCESS;}
// what command buffers hold: copies, fills and the test's own GPU writes
typedef struct { int kind; VkBuffer from, to; VkBufferCopy c; uint8_t value; } Op;   // kind 0 copy, 1 fill, 2 write, 3 check
typedef struct { Op *op; int n, cap; } Cmd;
static void put(Cmd *c, Op o) {if(c->n==c->cap)grow((void **)&c->op,&c->cap,sizeof *c->op);c->op[c->n++]=o;}
VKAPI_ATTR void VKAPI_CALL vkCmdCopyBuffer(VkCommandBuffer cb, VkBuffer from, VkBuffer to, uint32_t n, const VkBufferCopy *r) {
 CHECK(n);for(uint32_t i=0;i<n;i++){
  CHECK(r[i].size && r[i].srcOffset+r[i].size<=bufs[(uintptr_t)from].size && r[i].dstOffset+r[i].size<=bufs[(uintptr_t)to].size);
  put((Cmd *)cb,(Op){0,from,to,r[i],0});}
}
VKAPI_ATTR void VKAPI_CALL vkCmdFillBuffer(VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, VkDeviceSize n, uint32_t v) {
 CHECK(!o && n==VK_WHOLE_SIZE && !v);put((Cmd *)cb,(Op){1,VK_NULL_HANDLE,b,{0},0});
}
static void mbarrier(VkCommandBuffer cb, VkPipelineStageFlags2 ss, VkAccessFlags2 sa, VkPipelineStageFlags2 ds, VkAccessFlags2 da) {
 (void)cb;(void)ss;(void)sa;(void)ds;(void)da;
}
// ---- fences and their callbacks, in the order they were added
typedef struct { uint64_t fence; void (*fn)(void *); void *arg; } Pending;
static Pending queue[65536];
static int qhead, qtail;
static uint64_t issued;
static void *late_job;
uint64_t vk_sync_issued(void) {return issued;}
void vk_completion_add(uint64_t fence, void (*fn)(void *), void *arg) {
 CHECK(qtail<65536 && (qtail==qhead || queue[qtail-1].fence<=fence));queue[qtail++]=(Pending){fence,fn,arg};
}
// upload batches: here the GPU first runs all that was submitted, then the batch
static Cmd upload;
static int bulk_batches;
static void catch_up(void);
VkCommandBuffer vk_upload_begin(void) {return (VkCommandBuffer)(void *)&upload;}
void vk_upload_end(void) {}
static void run(Cmd *c);
uint64_t vk_upload_flush(int wait) {CHECK(wait && !shadow_held);catch_up();run(&upload);bulk_batches++;return 0;}
static int bound_now;                   // a partial mirror's pages bound ahead of the part (partial_bound_now)
void vk_queue_lock(void) {CHECK(!shadow_held);}
void vk_queue_unlock(void) {}
uint64_t vk_mem_sparse_flush(VkSemaphore *s) {*s=(VkSemaphore)(uintptr_t)5;return 9;}
VKAPI_ATTR VkResult VKAPI_CALL vkWaitSemaphores(VkDevice d, const VkSemaphoreWaitInfo *w, uint64_t ns) {
 (void)d;(void)ns;CHECK(w->semaphoreCount==1 && *w->pValues==9);bound_now++;return VK_SUCCESS;
}
void vk_device_fault_report(VkResult r) {(void)r;CHECK(0);}
static int waited, settling;
static void complete(uint64_t upto, int n);
int vk_sync_fence_wait(uint64_t value, uint64_t ns) {(void)ns;CHECK(value==issued);waited++;CHECK(!shadow_held);if(settling||refusing)complete(issued,-1);return 1;}
// ---- the write watch: the pages written since the last submission took them
static uint8_t dirty[PAGES];
void mem_thaw(uint64_t a, uint64_t n) {   // what is written right after it: the fence's copy into guest memory
 CHECK(a>=(uintptr_t)guest && a+n<=(uintptr_t)guest+BYTES);
 for(uint64_t p=(a-(uintptr_t)guest)>>12;p<=(a+n-1-(uintptr_t)guest)>>12;p++)dirty[p]=1;
}
static void (*meanwhile)(void);       // what happens while stage_bring is at a page that changed
void vk_guest_written(uint64_t a, uint64_t n) {
 mem_thaw(a,n);if(meanwhile){void (*f)(void)=meanwhile;meanwhile=NULL;f();}
}
static void stamp_range(uint64_t lo, uint64_t hi, uint32_t g) {CHECK(g==gen_now && shadow_held);mem_thaw(lo,hi-lo);}
int mem_prepare_range(uint64_t a, uint64_t n) {CHECK(a>=(uintptr_t)guest && a+n<=(uintptr_t)guest+BYTES);return 1;}
static void shadow_move(const PoolRec *r, uint64_t a, uint64_t n, int to_guest) {(void)r;(void)a;(void)n;(void)to_guest;CHECK(0);}
static int shadow_room = 1;
static uint8_t shadow_bytes[BYTES];
static int shadow_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {
 (void)c;CHECK(addr==r->lo && size==r->size);if(!shadow_room)return 0;
 memcpy(shadow_bytes,guest,BYTES);r->buf=new_buf(shadow_bytes,BYTES);r->smap=shadow_bytes;r->sgen=7;n_imports++;return 1;
}
// where there is no shadow storage the pool is imported, which is refused too unless a case says so
static int import_ok;
static int import_last(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {
 (void)c;CHECK(addr==r->lo && size==r->size);if(!import_ok)return 0;
 r->buf=new_buf(guest,BYTES);r->mem=(VkDeviceMemory)(uintptr_t)77;n_imports++;return 1;
}
static void pool_way(const PoolRec *r, const char *why) {(void)r;CHECK(why);}
void vk_mem_collect(void) {CHECK(!shadow_held);}
static void shadow_late(PoolRec *r, const char *why);
static void own_buffer(const PoolRec *r, VkMemSpan *sp);
static void partial_refused(PoolRec *r, VkMemSpan *sp) {   // what vk_mem_give_back does for it before its command runs again
 if(!r->no_shadow)shadow_late(r,"its partial mirror cannot hold an access");own_buffer(r,sp);
}
static int given;    // mirrors given back
static int decide;   // mirror_decide's answer: 0 refused, 1 partial, 2 whole
static void staged_first(PoolRec *r);
static void mirror_decide(PoolRec *r) {
 r->mstate=decide ? MS_ON : MS_REFUSED;r->partial=decide==1;
 if(decide==2){r->mbuf=new_buf(mirror,BYTES);r->staged=ST_ON;staged_first(r);}
}
// the notes of GPU writes, one list a submission, reported when its fence is reached (vk_exec_draw.c)
typedef struct Chunk Chunk;
''' + notes + r'''
static CbRes *cur;
static uint64_t cur_fence;
static VkExec ex;
static void *grow_notes(void *p, int *cap, size_t elem) {grow(&p,cap,elem);return p;}
static void notes_cb(void *arg);
static CbRes *cb_res(VkExec *e) {
 if(cur && cur_fence==e->fence)return cur;
 cur=calloc(1,sizeof *cur);cur_fence=e->fence;vk_completion_add(e->fence,notes_cb,cur);return cur;
}
static uint64_t told_lo, told_hi;
static void gpu_told(uint64_t a, uint64_t n) {told_lo=a;told_hi=a+n;}
''' + code + r'''
static uint32_t seed = 0x1234567;
static uint32_t rnd(uint32_t n) {seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;return seed%n;}
static void run(Cmd *c) {
 for(int i=0;i<c->n;i++){Op *o=&c->op[i];
  if(o->kind==0)memcpy(mem_of(o->to)+o->c.dstOffset,mem_of(o->from)+o->c.srcOffset,(size_t)o->c.size);
  else if(o->kind==1)memset(mem_of(o->to),0,BYTES);
  else memset(mirror+o->c.dstOffset,o->value,(size_t)o->c.size);}   // only what the shader stores of the range it declares
 free(c->op);c->op=NULL;c->n=c->cap=0;
}
typedef struct { uint64_t off, size; } Note;
typedef struct { Note n[8]; int k; } Notes;
static void notes_cb(void *arg) {
 CbRes *x=arg;for(int i=0;i<x->nwritten;i++)vk_gpu_written(x->written[i].addr,x->written[i].size);if(cur==x)cur=NULL;free(x->written);free(x);
}
enum { LAG = 3 };
typedef struct { Cmd pro, main; uint8_t *want; Notes declared; } Sub;   // want: the mirror as the submission's own work must find it
static Sub subs[8192];
static uint64_t ran, arrived;   // submissions the GPU ran; the last one whose first callback did (stage_done)
// The GPU runs submissions up to this one; then the callbacks of the fences reached, at most n of them: the rest wait
// while the next submission is recorded, as on the completion thread.
static void complete(uint64_t upto, int n) {
 while(ran<upto){Sub *s=&subs[++ran];run(&s->pro);
  for(int i=0;i<BYTES;i++)if(mirror[i]!=s->want[i]){fprintf(stderr,"submission %d: byte %#x is %02x, not %02x\n",(int)ran,i,mirror[i],s->want[i]);exit(3);}
  free(s->want);run(&s->main);}
 while(n-- && qhead<qtail && queue[qhead].fence<=ran){queue[qhead].fn(queue[qhead].arg);arrived=queue[qhead].fence;qhead++;}
}
static void catch_up(void) {complete(issued,0);}
static int early;                    // CPU writes to a declared range whose write-back arrived and is not reported yet
static int in_flight(uint64_t lo, uint64_t hi) {
 for(uint64_t s=arrived+1;s<=issued;s++)for(int i=0;i<subs[s].declared.k;i++)
  if(subs[s].declared.n[i].off<hi && subs[s].declared.n[i].off+subs[s].declared.n[i].size>lo)return 1;
 for(int i=0;i<nspend;i++)if(spend[i].lo<(uintptr_t)guest+hi && spend[i].hi>(uintptr_t)guest+lo){early++;break;}
 return 0;
}
static void stamp(uint64_t page) {
 uint64_t a=(uintptr_t)guest+page*4096;uint32_t **c=&gen_chunk[a>>GEN_CHUNK_SHIFT];
 if(!*c)*c=calloc(GEN_PER_CHUNK,4);(*c)[(a>>12)&(GEN_PER_CHUNK-1)]=1;reg_max[a>>SNAP_SHIFT]=1;
}
// Guest memory lies below 2^39, where the page tables of vk_memory.c reach; malloc's does not.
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
// A GPU write of submission u: all of the range it declares, a part of it, or nothing.
static void gpu_write(PoolRec *r, Sub *u, uint32_t most) {
 uint64_t off=rnd(BYTES-1),size=1+rnd(most);if(size>BYTES-off)size=BYTES-off;
 if(u->declared.k && !rnd(3)){Note again=u->declared.n[rnd((uint32_t)u->declared.k)];off=again.off,size=again.size;}
 uint8_t v=(uint8_t)rnd(256);uint64_t at=off,n=size;
 if(rnd(2))at+=rnd((uint32_t)size),n=rnd((uint32_t)(off+size-at)+1);
 note_written(&ex,(uintptr_t)guest+off,size);u->declared.n[u->declared.k++]=(Note){off,size};
 range_add(&wbl,&nwbl,&cwbl,r,off,size);
 if(n)put(&u->main,(Op){2,VK_NULL_HANDLE,VK_NULL_HANDLE,{0,at,n},v});
 memset(model+at,v,n);
}
static PoolRec *pool;
static Cmd cpu_cmd;
// What the write watch tells goes into the mirror with the submission being recorded.
static void sync_pages(Cmd *c) {
 uint64_t b=0,n=0;stage_open();
 for(int p=0;p<PAGES;p++)if(dirty[p])dirty[p]=0,range_add(&pend,&npend,&cpend,pool,(uint64_t)p*4096,4096);
 copy_ranges((VkCommandBuffer)(void *)c,pend,npend,1,&b,&n);npend=0;
}
static void cpu_write(void) {guest[2*4096+9]^=0x5a;dirty[2]=1;sync_pages(&cpu_cmd);}
static int dirty_pages(void) {int n=0;for(int p=0;p<PAGES;p++)n+=dirty[p];return n;}
int main(void) {
 guest=low_memory(BYTES);CHECK(guest && !((uintptr_t)guest>>39));
 mirror=malloc(BYTES);model=calloc(1,BYTES);memset(mirror,0xee,BYTES);   // new video memory holds anything
 PoolRec r={.kind=POOL_IMPORT,.lo=(uintptr_t)guest,.size=BYTES,.import_lo=(uintptr_t)guest,.import_hi=(uintptr_t)guest+BYTES,
            .storage_serial=9,.staged=ST_WAIT};
 n_staged=1;n_imports=1;
 pidx_ent e={.lo=r.lo,.hi=r.lo+r.size,.base=r.lo,.buf=&r,.key=&r};CHECK(pidx_insert(&pool_index,&e));
 // written before the first GPU use: pages 3 and 9, in part; the rest was never touched
 memset(guest+3*4096+100,0x31,900);memset(guest+9*4096,0x32,4096);memcpy(model,guest,BYTES);stamp(3);stamp(9);
 for(uint64_t s=1;s<=4000;s++){
  // the CPU's turn: up to six writes anywhere but where a GPU write has not come back
  for(int k=(int)rnd(7);k>0 && s>1;k--){
   uint64_t off=rnd(BYTES-1),size=1+rnd(rnd(4) ? 300 : 9000);if(size>BYTES-off)size=BYTES-off;
   if(in_flight(off,off+size))continue;
   uint8_t v=(uint8_t)rnd(256);memset(guest+off,v,size);memset(model+off,v,size);
   for(uint64_t p=off>>12;p<=(off+size-1)>>12;p++)dirty[p]=1;
  }
  // the submission: its callbacks' place in line, the pages written so far, then the work
  stage_open();CHECK(stage_fence==s);sub_part=spend_part;
  refusing=s>1 && s%300<120;     // whole stretches without new memory: the chunks there are have to do
  r.partial=s>1 && s%600>=300;   // the same with the rules of a partial mirror, whose pages are all there here
  Sub *u=&subs[s];
  if(s==1){decide=2;mirror_create(&r);CHECK(r.staged==ST_ON && r.mstate==MS_ON && !r.buf && strstr(last_log,"the mirror alone"));}
  else for(int p=0;p<PAGES;p++)if(dirty[p])dirty[p]=0,range_add(&pend,&npend,&cpend,&r,(uint64_t)p*4096,4096);
  u->want=malloc(BYTES);memcpy(u->want,model,BYTES);
  ex.fence=s;
  for(int k=(int)rnd(5);k>0;k--)gpu_write(&r,u,refusing ? 3000 : rnd(4) ? 200 : 12000);   // into the mirror
  uint64_t b=0,c=0;
  copy_ranges((VkCommandBuffer)(void *)&u->main,wbl,nwbl,0,&b,&c);nwbl=0;        // vk_mem_mirror_end
  copy_ranges((VkCommandBuffer)(void *)&u->pro,pend,npend,1,&b,&c);npend=0;      // the prologue, recorded after the part
  vk_mem_part_sent();
  CHECK(!nstage_regions && !shadow_held);
  if(s%89==5){   // given back between two parts (vk_mem_give_back): the first one is sent and waited for, the mirror goes,
   complete(issued,0);run(&u->pro);   // and the new one's pages are copied from guest memory
   for(int i=0;i<BYTES;i++)if(mirror[i]!=u->want[i]){fprintf(stderr,"first part of %d: byte %#x\n",(int)s,i);exit(3);}
   run(&u->main);settling=1;stage_settle(&r);settling=0;vk_exec_draw_given_back(&ex);memset(mirror,0xee,BYTES);memcpy(u->want,model,BYTES);
   for(int p=0;p<PAGES;p++)range_add(&pend,&npend,&cpend,&r,(uint64_t)p*4096,4096);
   for(int k=(int)rnd(4);k>0;k--)gpu_write(&r,u,refusing ? 3000 : 9000);
   copy_ranges((VkCommandBuffer)(void *)&u->main,wbl,nwbl,0,&b,&c);nwbl=0;
   copy_ranges((VkCommandBuffer)(void *)&u->pro,pend,npend,1,&b,&c);npend=0;vk_mem_part_sent();given++;
  }
  issued=s;
  if(late_job)vk_completion_add(s,stage_done,late_job),late_job=NULL;             // the mutation's order
  if(s>LAG)complete(s-rnd(LAG+1),(int)rnd(8));
 }
 refusing=0;complete(4000,-1);CHECK(refused>100 && bound_now>5 && bound_now<bulk_batches);r.partial=0;
 CHECK(early>40);
 CHECK(given==45 && !nspend && !memcmp(mirror,model,BYTES) && !memcmp(guest,model,BYTES));waited=0;
 CHECK(stage_nidle[0]<=STAGE_KEEP && stage_nidle[1]<=STAGE_KEEP && stage_nidle[0] && stage_nidle[1]);
 CHECK(live_chunks==stage_nidle[0]+stage_nidle[1]+1 && stage_host==(uint64_t)live_chunks*STAGE_CHUNK);   // the big ones went back; the spare
 CHECK(bulk_batches>50 && stage_peak<=(uint64_t)40*STAGE_CHUNK);   // large uploads went in batches, not in as much memory
 // a buffer declared written over 16 pages: nothing stored, the bytes it had stored again, one word of it
 for(int kind=0;kind<3;kind++){
  memset(dirty,0,sizeof dirty);stage_changed=0;stage_open();
  Cmd y={0};uint64_t bb=0,cc=0;MRange d={&r,4096+64,15*4096};uint32_t word;memcpy(&word,guest+9*4096+20,4);
  if(kind==1)memcpy(mirror+4096+64,guest+4096+64,15*4096);
  if(kind==2)word^=0x10000,memcpy(mirror+9*4096+20,&word,4);
  ex.fence=issued+1;note_written(&ex,(uintptr_t)guest+d.off,d.size);told_lo=told_hi=0;
  copy_ranges((VkCommandBuffer)(void *)&y,&d,1,0,&bb,&cc);run(&y);
  CHECK(vk_mem_write_census());write_mark(&stage_job->marks,(uintptr_t)guest+d.off,d.size,(WriteTag){7,0,8});   // what the census tells of it
  write_mark(&stage_job->marks,(uintptr_t)guest+d.off,d.size,(WriteTag){7,0,8});
  vk_mem_part_sent();issued++;ran++;complete(issued,-1);
  if(told_lo!=(uintptr_t)guest+d.off || told_hi!=told_lo+d.size){fputs("the texture cache was not told of the range\n",stderr);exit(4);}
  if(dirty_pages()!=(kind==2) || (kind==2 && !dirty[9]) || stage_changed!=(kind==2 ? 4096 : 0)){
   fprintf(stderr,"declared written, kind %d: %d pages look written, %llu bytes\n",kind,dirty_pages(),(unsigned long long)stage_changed);exit(4);}
  CHECK(!nspend && !memcmp(guest,mirror,BYTES));
  const WriteRow *w=&wcensus->row[0];
  CHECK(wcensus->n==1 && w->tag.origin==7 && w->marks==(uint64_t)kind+1 && w->bytes==w->marks*15*4096 && w->pages>=w->marks*16);   // a page cut between two chunks counts twice
  CHECK(w->words==(kind==2) && w->page_hits==(kind==2) && w->idle==(uint64_t)(kind==2 ? 2 : kind+1) && wcensus->all.words==w->words);
 }
 // the same with a word of page 9; before the write-back is done the CPU writes into page 2, and the next submission is recorded
 {memset(dirty,0,sizeof dirty);stage_open();Cmd y={0};uint64_t bb=0,cc=0;MRange d={&r,4096+64,15*4096};mirror[9*4096+20]^=0x10;
  ex.fence=issued+1;note_written(&ex,(uintptr_t)guest+d.off,d.size);copy_ranges((VkCommandBuffer)(void *)&y,&d,1,0,&bb,&cc);run(&y);vk_mem_part_sent();
  pool=&r;meanwhile=cpu_write;issued++;ran++;complete(issued,-1);CHECK(!meanwhile);
  run(&cpu_cmd);issued++;ran++;complete(issued,-1);     // the CPU's byte was left out of this one
  sync_pages(&y);run(&y);issued++;ran++;complete(issued,-1);
  if(memcmp(guest,mirror,BYTES)){fputs("a CPU write during a write-back never reached the mirror\n",stderr);exit(3);}}
 // the whole pool at once: nothing in the prologue, every byte in the mirror; then a pool finalized before its fence:
 // no byte reaches the memory, the game's again
 stage_open();
 Cmd x={0};uint64_t b=0,c=0;MRange big={&r,0,BYTES};memset(guest,0x55,BYTES);
 copy_ranges((VkCommandBuffer)(void *)&x,&big,1,1,&b,&c);CHECK(b==BYTES && !x.n && !memcmp(mirror,guest,BYTES));
 memset(mirror,0x66,BYTES);big=(MRange){&r,0,BYTES};copy_ranges((VkCommandBuffer)(void *)&x,&big,1,0,&b,&c);run(&x);
 CHECK(pidx_remove(&pool_index,&r,NULL));issued++;ran++;complete(issued,-1);
 for(int i=0;i<BYTES;i++)CHECK(guest[i]==0x55);
 // the same address, another pool: still not its bytes
 CHECK(pidx_insert(&pool_index,&e));stage_open();big=(MRange){&r,0,4096};copy_ranges((VkCommandBuffer)(void *)&x,&big,1,0,&b,&c);run(&x);
 r.storage_serial=10;issued++;ran++;complete(issued,-1);CHECK(guest[0]==0x55);
 // finalized with copies still queued: its memory is not read, few bytes or all of it
 {PoolRec q=r;q.gone=1;Cmd y={0};stage_open();memset(mirror,0x66,BYTES);
  big=(MRange){&q,0,4096};copy_ranges((VkCommandBuffer)(void *)&y,&big,1,1,&b,&c);
  big=(MRange){&q,0,BYTES};copy_ranges((VkCommandBuffer)(void *)&y,&big,1,1,&b,&c);CHECK(!y.n);
  for(int i=0;i<BYTES;i++)CHECK(mirror[i]==0x66);
  issued++;ran++;complete(issued,-1);}
 // no mirror: shadow storage, with the guest bytes; a partial one is all the pool has, until it cannot hold an access
 for(decide=0;decide<2;decide++){
  PoolRec q=r;q.staged=ST_WAIT;q.buf=q.mbuf=VK_NULL_HANDLE;q.smap=NULL;q.mstate=MS_NONE;n_staged=1;n_imports=1;uint64_t g=pool_gen;
  VkMemSpan sp={.pool=&q};mirror_create(&q);own_buffer(&q,&sp);
  if(decide){CHECK(q.mstate==MS_ON && q.staged==ST_ON && !q.buf && !q.smap && !sp.buffer && n_staged==1);partial_refused(&q,&sp);}
  CHECK(q.staged==ST_NONE && q.smap && q.buf && sp.buffer==q.buf && q.sgen==7 && !n_staged && n_imports==1 && pool_gen>g && waited==decide);
  CHECK(q.mstate==(decide ? MS_ON : MS_REFUSED) && !memcmp(shadow_bytes,guest,BYTES) && strstr(last_log,"it has shadow storage"));
 }
 shadow_room=0;decide=0;{PoolRec q=r;q.staged=ST_WAIT;q.buf=VK_NULL_HANDLE;q.smap=NULL;n_staged=1;mirror_create(&q);
  CHECK(!q.buf && q.staged==ST_NONE && n_import_failures==1 && strstr(last_log,"no GPU buffer"));}
 // no memory for that storage either: the partial mirror stays all the pool has, the access is left out, and nothing is asked again
 decide=1;{PoolRec q=r;q.staged=ST_WAIT;q.buf=q.mbuf=VK_NULL_HANDLE;q.smap=NULL;q.mstate=MS_NONE;n_staged=1;mirror_create(&q);
  VkMemSpan sp={.pool=&q};partial_refused(&q,&sp);CHECK(!sp.buffer && q.staged==ST_ON && q.mstate==MS_ON && n_staged==1 && strstr(last_log,"left out"));
  last_log[0]=0;partial_refused(&q,&sp);CHECK(!sp.buffer && !*last_log);}
 // no memory for it, but the driver takes the import: the pool is read there, beside its mirror
 import_ok=1;for(decide=0;decide<2;decide++){PoolRec q=r;q.staged=ST_WAIT;q.buf=q.mbuf=VK_NULL_HANDLE;q.mem=VK_NULL_HANDLE;q.smap=NULL;q.mstate=MS_NONE;n_staged=1;n_imports=1;
  VkMemSpan sp={.pool=&q};mirror_create(&q);own_buffer(&q,&sp);if(decide)partial_refused(&q,&sp);
  CHECK(sp.buffer==q.buf && q.buf && q.mem && !q.smap && q.staged==ST_NONE && !n_staged && n_imports==1 && strstr(last_log,"so it is imported"));}
 import_ok=0;
 // an access after the pool was in use waits for the GPU's writes first
 {shadow_room=1;decide=0;PoolRec q=r;q.staged=ST_ON;q.buf=VK_NULL_HANDLE;q.smap=NULL;n_staged=1;waited=0;shadow_late(&q,"why");CHECK(waited==1 && q.buf);}
 // a write-back of this submission's earlier parts, on its way: in guest memory before the shadow is made from it, and not again
 {Cmd y={0};stage_open();r.staged=ST_ON;r.buf=VK_NULL_HANDLE;r.smap=NULL;n_staged=1;memset(guest,0x55,BYTES);memset(mirror,0x77,BYTES);
  big=(MRange){&r,4096,4096};copy_ranges((VkCommandBuffer)(void *)&y,&big,1,0,&b,&c);run(&y);shadow_late(&r,"why");
  for(int i=0;i<BYTES;i++)CHECK(guest[i]==(i>=4096 && i<8192 ? 0x77 : 0x55) && shadow_bytes[i]==guest[i]);
  memset(guest,0x11,BYTES);issued++;ran++;complete(issued,-1);for(int i=0;i<BYTES;i++)CHECK(guest[i]==0x11);}
 stage_shutdown(&ctx);CHECK(!live_chunks && !stage_host);
 puts("staged mirror checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class StagedMirrorTests(unittest.TestCase):
    def run_fixture(self, folder, opt, mutation=None):
        path = Path(folder) / "fixture.c"
        path.write_text(source(mutation), encoding="utf-8")
        executable = Path(folder) / f"fixture{opt}{mutation or ''}.exe"
        compiled = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                   "-Wno-unused-variable", "-I", str(ROOT / "runtime"), "-I", str(DEPS),
                                   "-I", str(DEPS / "vma"), str(path), "-o", str(executable)],
                                  capture_output=True, text=True)
        self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
        return subprocess.run([str(executable)], capture_output=True, text=True, timeout=120)

    def test_every_byte_in_order(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-staged-mirror-") as folder:
            for opt in ("-O0", "-O2"):
                with self.subTest(opt=opt):
                    run = self.run_fixture(folder, opt)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("staged mirror checks passed", run.stdout)

    def test_the_check_sees_stale_bytes(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-staged-mirror-") as folder:
            for mutation in ("pending", "own-writes", "late-data", "settled", "no-settle", "not-again",
                             "not-arrived", "missed", "one-note"):
                with self.subTest(mutation=mutation):
                    run = self.run_fixture(folder, "-O2", mutation)
                    self.assertEqual(run.returncode, 3, run.stdout + run.stderr)

    def test_bytes_that_stay_the_same_are_not_written_again(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-staged-mirror-") as folder:
            for mutation in ("all-stamped", "all-copied", "not-told"):
                with self.subTest(mutation=mutation):
                    run = self.run_fixture(folder, "-O2", mutation)
                    self.assertEqual(run.returncode, 4, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
