"""CPU fixture for a CPU-visible pool whose host import the driver refuses (GitHub #93, vk_memory.c).

The game's 4.6 GiB pool could not be imported on an RX 6800 XT with 8 GB of system memory
(VK_ERROR_INVALID_EXTERNAL_HANDLE) nor on an Arc B580 (VK_ERROR_OUT_OF_DEVICE_MEMORY): the pool had no GPU buffer, every
draw that read it was skipped and the 3D picture stayed black. vk_pool_init, import_pool and shadow_pool are extracted
from production source and run against inert Vulkan and VMA stubs: no GPU or game is needed. Checked: an import the
driver takes stays an import; one it refuses gives the pool shadow storage (a host-visible copy of the guest bytes,
logged with its memory type) and turns the shadow bookkeeping on; a shadow one allocation cannot hold is made of
chunks bound side by side to a sparse buffer, each mapped on its own, with the guest bytes in place; a refused import without room for the shadow, a shadow
whose mapping is shorter than its buffer, or a range that is not guest memory, leaves the pool without a GPU buffer as before; TOTK_IMPORT_REFUSE_MB refuses a pool of
that size or more without asking the driver; shadow mode still gives every pool shadow storage without an import. When
there is no shadow storage either the driver is asked once more, for parts that overlap by little: that is the last way.
With mirrors on neither has shadow storage at once: the pool waits without any buffer for its first GPU use (GitHub #99,
test_staged_mirror.py), unless TOTK_STAGED_MIRROR=0.
A pool larger than the device's largest allocation is imported in parts that overlap by half (GitHub #94), each part
its own buffer and memory at most that size, at the right guest address; a part the driver refuses gives back the parts
made before it; TOTK_IMPORT_PART_MB=0 imports it whole.
Parts that overlap by half count for nearly twice the pool, more than the card may use of the memory of a PC with 16 GB
(RecompLauncher 171357: an RX 9070 GRE's driver refused the last of four, and the pool fell back to shadow storage, 16 to
35 fps). When one is refused, or when they would leave too little of that memory, the pool is imported in parts that
overlap by little, and only when those are refused too does it get shadow storage. TOTK_HOST_BUDGET=<MiB> refuses the
import that goes over it; a pool that goes away gives its share back. Where even the small overlap would leave too little
for what the card gets after it (a PC with 12 GB), the driver is not asked at all.
"""
from pathlib import Path
import platform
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
    return text[a:text.index(end, a) + len(end)]


def source():
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    records = between(m, "enum { POOL_IMPORT = 1", "} PoolRec;")
    names = ("static VkBufferUsageFlags pool_usage(", "static int memory_type(", "static uint64_t import_limit(",
             "static uint32_t import_layout(", "static uint64_t import_total(", "static uint64_t import_part_end(",
             "static uint64_t host_budget_test(", "static uint64_t import_room(", "static void import_free(",
             "static int import_range(", "static int import_parts(", "static int import_memory(", "static int import_pool(",
             "static int import_last(", "static void destroy_rec(",
             "static uint8_t *shadow_at(", "static void copy_from_wc(", "static void shadow_move(",
             "static int type_uncached(", "static void shadow_placement(",
             "static int shadow_single(", "static uint32_t shadow_room_types(", "static int shadow_chunked(",
             "static int shadow_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {",
             "static int shadow_or_wait(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {", "int vk_pool_init(",
             "void vk_mem_gpu_pending(")
    code = function(m, "static const VmaAllocationCreateInfo shadow_ai = {") + ";\n"
    code += "\n".join(function(m, n) for n in names)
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
static volatile int64_t import_bytes;
#define IMPORT_OVERLAP (128ull << 10)   // vk_memory.c's 256 and 768 MiB, at this fixture's size
#define IMPORT_LEAVES (256ull << 10)
static void partial_free(VkCtx *c, PoolRec *r) {(void)c;(void)r;CHECK(0);}
static void wbd_untrack_all(PoolRec *r, int now) {(void)r;(void)now;}   // no write-back tracks here
static int shadow_on, no_watch, mirror_uma, staged_only;
static void freeze_off(void) {}
static volatile int32_t shadow_any, n_staged;
static void limits_log(VkCtx *c) {(void)c;}
static void pool_way(const PoolRec *r, const char *why) {(void)r;(void)why;}
int vk_mirror_on;
static int32_t n_imports, n_import_failures;
static PFN_vkGetMemoryHostPointerPropertiesEXT p_host_props;
static pidx pool_index;
static PlatMutex pool_lock, gen_lock, shadow_lock;
static uint32_t gen_now = 5;
static int64_t s_live_n, s_live_bytes;
static uint64_t storage_serial;
static PoolRec **phys_list;
static int nphys, cap_phys;
static SRange *spend;
static int nspend, cspend;
static int shadow_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size);
static int shadow_or_wait(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size);
static void grow(void **arr, int *cap, size_t elem) {
 *cap = *cap ? *cap * 2 : 16; *arr = realloc(*arr, (size_t)*cap * elem); CHECK(*arr);
}
static char last_log[512], all_log[8192];   // all_log: since a case emptied it
void rt_log(const char *fmt, ...) {
 va_list a;va_start(a,fmt);vsnprintf(last_log,sizeof last_log,fmt,a);va_end(a);
 size_t at=strlen(all_log);snprintf(all_log+at,sizeof all_log-at,"%s\n",last_log);
}
void rt_fatal(const char *fmt, ...) {va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(2);}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
void plat_mutex_lock_shared(PlatMutex *m) {(void)m;}
void plat_mutex_unlock_shared(PlatMutex *m) {(void)m;}
static const char *refuse_mb;
static const char *shadow_type;
static const char *part_mb;
static const char *staged_mirror;
static const char *host_mb;
const char *cfg_get(const char *key) {   // TOTK_SHADOW_DEVICE unset
 return !strcmp(key, "TOTK_IMPORT_REFUSE_MB") ? refuse_mb : !strcmp(key, "TOTK_SHADOW_TYPE") ? shadow_type :
        !strcmp(key, "TOTK_IMPORT_PART_MB") ? part_mb : !strcmp(key, "TOTK_STAGED_MIRROR") ? staged_mirror :
        !strcmp(key, "TOTK_HOST_BUDGET") ? host_mb : NULL;
}
static int guest_ok = 1;
int mem_prepare_range(uint64_t addr, uint64_t size) {(void)addr;(void)size;return guest_ok;}
void mem_thaw(uint64_t a, uint64_t n) {(void)a;(void)n;}
void vk_pool_fini(pool_t *p) {(void)p;CHECK(0);}
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
static PoolRec *last;
static void index_put(PoolRec *r) {last = r;}
static int alloc_physical(VkCtx *c, PoolRec *r) {(void)c;(void)r;CHECK(0);return 0;}
// The driver: host pointers importable into type 0; vkAllocateMemory answers refuse (0: success).
static VkResult refuse; static int allocs, mem_frees, buffers, buffer_frees;
static int refuse_from = -1;   // the allocations from this count on are refused (a part of an import)
static int refuse_one = -1;    // this one alone is
static uint64_t import_at[16], import_n[16];   // each import's host pointer and size
static VkResult VKAPI_CALL host_props(VkDevice d, VkExternalMemoryHandleTypeFlagBits t, const void *p,
                                       VkMemoryHostPointerPropertiesEXT *out) {
 (void)d;(void)t;(void)p;out->memoryTypeBits=1;return VK_SUCCESS;
}
PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice d, const char *name) {
 (void)d;CHECK(!strcmp(name,"vkGetMemoryHostPointerPropertiesEXT"));return (PFN_vkVoidFunction)host_props;
}
static VkDeviceSize sparse_size;
static int sparse_ok; static uint32_t sparse_types = 0x6;   // type 1 device-local only, type 2 host-visible
static uint8_t *chunk_map[64]; static VkDeviceSize chunk_len[64]; static int nchunk_alloc, chunk_frees, chunk_fail_at = -1;
static uint64_t chunk_short = UINT64_MAX;   // a chunk mapping's writable bytes when below its size
VkResult VKAPI_CALL vkCreateBuffer(VkDevice d, const VkBufferCreateInfo *bi, const VkAllocationCallbacks *a, VkBuffer *b) {
 (void)d;(void)a;buffers++;*b=(VkBuffer)(uintptr_t)(0x100+buffers);
 if(bi->flags & VK_BUFFER_CREATE_SPARSE_BINDING_BIT){*b=(VkBuffer)(uintptr_t)(0x8000+buffers);sparse_size=bi->size;}
 return VK_SUCCESS;
}
void VKAPI_CALL vkDestroyBuffer(VkDevice d, VkBuffer b, const VkAllocationCallbacks *a) {(void)d;(void)a;CHECK(b);buffer_frees++;}
void VKAPI_CALL vkGetBufferMemoryRequirements(VkDevice d, VkBuffer b, VkMemoryRequirements *req) {
 (void)d;memset(req,0,sizeof *req);req->memoryTypeBits=1;
 if((uintptr_t)b>=0x8000){req->memoryTypeBits=sparse_types;req->alignment=0x10000;req->size=(sparse_size+0xffff)&~(VkDeviceSize)0xffff;}
}
VkResult VKAPI_CALL vkAllocateMemory(VkDevice d, const VkMemoryAllocateInfo *ai, const VkAllocationCallbacks *a,
                                     VkDeviceMemory *m) {
 (void)d;(void)a;CHECK(ai->pNext);
 const VkImportMemoryHostPointerInfoEXT *im=ai->pNext;
 import_at[allocs%16]=(uint64_t)(uintptr_t)im->pHostPointer;import_n[allocs%16]=ai->allocationSize;allocs++;
 if(refuse)return refuse;
 if((refuse_from>=0 && allocs>refuse_from) || allocs-1==refuse_one)return VK_ERROR_OUT_OF_DEVICE_MEMORY;
 *m=(VkDeviceMemory)(uintptr_t)(0x900+allocs);return VK_SUCCESS;
}
static int bind_fails;   // the next bind fails
VkResult VKAPI_CALL vkBindBufferMemory(VkDevice d, VkBuffer b, VkDeviceMemory m, VkDeviceSize o) {
 (void)d;(void)b;(void)m;(void)o;return bind_fails && bind_fails-- ? VK_ERROR_OUT_OF_DEVICE_MEMORY : VK_SUCCESS;
}
void VKAPI_CALL vkFreeMemory(VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *a) {(void)d;(void)a;CHECK(m);mem_frees++;}
// VMA: host-visible memory of type 2 (device-local too, as Resizable BAR) unless shadow_room is 0.
static int shadow_room = 1, shadows;
static uint32_t last_shadow_type, short_types_stub;   // the types whose mapping is short_map long
VkResult vmaCreateBuffer(VmaAllocator v, const VkBufferCreateInfo *bi, const VmaAllocationCreateInfo *ai, VkBuffer *b,
                         VmaAllocation *out, VmaAllocationInfo *info) {
 (void)v;
 CHECK((ai->requiredFlags & (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) ==
       (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) && (ai->flags & VMA_ALLOCATION_CREATE_MAPPED_BIT));
 if(!shadow_room)return VK_ERROR_OUT_OF_DEVICE_MEMORY;
 // two host-visible types, as on an RTX 5070 Ti: 3 cached (preferred), 2 uncached; memoryTypeBits 0 = any
 uint32_t allowed = (ai->memoryTypeBits ? ai->memoryTypeBits : ~0u) & 0xc;
 if(!allowed)return VK_ERROR_FEATURE_NOT_PRESENT;
 uint32_t type = (allowed & 0x8) && (ai->preferredFlags & VK_MEMORY_PROPERTY_HOST_CACHED_BIT) ? 3 : (allowed & 0x4) ? 2 : 3;
 shadows++;*b=(VkBuffer)(uintptr_t)(0x500+shadows);*out=(VmaAllocation)(uintptr_t)(0x700+shadows);
 memset(info,0,sizeof *info);info->memoryType=type;info->size=bi->size;info->pMappedData=calloc(1,(size_t)bi->size);
 CHECK(info->pMappedData);last_shadow_type=type;return VK_SUCCESS;
}
static int vma_frees;
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {(void)v;CHECK(b && a);vma_frees++;}
static uint64_t short_map = UINT64_MAX;   // plat_mem_writable's answer when below the size asked
static int is_chunk(uint64_t addr) {for(int k=0;k<nchunk_alloc;k++)if(chunk_map[k]==(uint8_t *)(uintptr_t)addr)return 1;return 0;}
uint64_t plat_mem_writable(uint64_t addr, uint64_t n) {
 uint64_t lim = is_chunk(addr) ? chunk_short : (short_types_stub >> last_shadow_type & 1) ? short_map : UINT64_MAX;
 return n < lim ? n : lim;
}
static uint64_t shadow_chunk = 1ull << 30;
void VKAPI_CALL vkGetPhysicalDeviceFeatures(VkPhysicalDevice p, VkPhysicalDeviceFeatures *f) {
 (void)p;memset(f,0,sizeof *f);f->sparseBinding=(VkBool32)sparse_ok;
}
void VKAPI_CALL vkGetPhysicalDeviceQueueFamilyProperties(VkPhysicalDevice p, uint32_t *n, VkQueueFamilyProperties *q) {
 (void)p;CHECK(*n>=1);*n=1;memset(q,0,sizeof *q);q->queueFlags=VK_QUEUE_GRAPHICS_BIT|VK_QUEUE_SPARSE_BINDING_BIT;
}
// chunk allocations: their mappings, and the binds that reached the queue
VkResult vmaAllocateMemory(VmaAllocator v, const VkMemoryRequirements *req, const VmaAllocationCreateInfo *ci,
                           VmaAllocation *out, VmaAllocationInfo *info) {
 (void)v;CHECK(req->alignment==0x10000 && req->memoryTypeBits==0x4 && (ci->flags & VMA_ALLOCATION_CREATE_MAPPED_BIT));
 if(nchunk_alloc==chunk_fail_at)return VK_ERROR_OUT_OF_DEVICE_MEMORY;
 int k=nchunk_alloc++;CHECK(k<64);chunk_len[k]=req->size;chunk_map[k]=calloc(1,(size_t)req->size);CHECK(chunk_map[k]);
 *out=(VmaAllocation)(uintptr_t)(0x2000+k);memset(info,0,sizeof *info);info->memoryType=2;info->size=req->size;
 info->deviceMemory=(VkDeviceMemory)(uintptr_t)(0x3000+k);info->offset=0x10000;info->pMappedData=chunk_map[k];
 return VK_SUCCESS;
}
void vmaFreeMemory(VmaAllocator v, VmaAllocation a) {(void)v;CHECK(a);chunk_frees++;}
// heap budgets (shadow_room_types): room everywhere unless a case says otherwise
static uint64_t heap_usage[2], heap_budget[2] = {1ull << 40, 1ull << 40};
void vmaGetHeapBudgets(VmaAllocator v, VmaBudget *b) {
 (void)v;for(int i=0;i<2;i++){memset(&b[i],0,sizeof b[i]);b[i].usage=heap_usage[i];b[i].budget=heap_budget[i];}
}
static VkSparseMemoryBind binds[64]; static int nbinds, bind_calls;
VkResult VKAPI_CALL vkQueueBindSparse(VkQueue q, uint32_t n, const VkBindSparseInfo *si, VkFence f) {
 (void)q;CHECK(n==1 && f && si->bufferBindCount==1 && si->pBufferBinds[0].buffer);bind_calls++;
 nbinds=(int)si->pBufferBinds[0].bindCount;CHECK(nbinds<=64);
 memcpy(binds,si->pBufferBinds[0].pBinds,(size_t)nbinds*sizeof *binds);return VK_SUCCESS;
}
VkResult VKAPI_CALL vkCreateFence(VkDevice d, const VkFenceCreateInfo *fi, const VkAllocationCallbacks *a, VkFence *f) {
 (void)d;(void)fi;(void)a;*f=(VkFence)(uintptr_t)0x77;return VK_SUCCESS;
}
VkResult VKAPI_CALL vkWaitForFences(VkDevice d, uint32_t n, const VkFence *f, VkBool32 all, uint64_t t) {
 (void)d;(void)all;(void)t;CHECK(n==1 && *f);return VK_SUCCESS;
}
void VKAPI_CALL vkDestroyFence(VkDevice d, VkFence f, const VkAllocationCallbacks *a) {(void)d;(void)a;CHECK(f);}
static int queue_locked;
void vk_queue_lock(void) {CHECK(!queue_locked);queue_locked=1;}
void vk_queue_unlock(void) {CHECK(queue_locked);queue_locked=0;}
void vk_device_fault_report(VkResult r) {(void)r;CHECK(0);}
void VKAPI_CALL vkGetPhysicalDeviceProperties2(VkPhysicalDevice p, VkPhysicalDeviceProperties2 *p2) {
 (void)p;VkPhysicalDeviceMaintenance3Properties *m3=p2->pNext;
 CHECK(m3 && m3->sType==VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES);m3->maxMemoryAllocationSize=1ull<<32;
}
// VK_EXT_memory_budget's answer for the heap imports go to (memory type 0)
static uint64_t drv_usage, drv_budget;
void VKAPI_CALL vkGetPhysicalDeviceMemoryProperties2(VkPhysicalDevice p, VkPhysicalDeviceMemoryProperties2 *p2) {
 (void)p;VkPhysicalDeviceMemoryBudgetPropertiesEXT *b=p2->pNext;
 CHECK(b && b->sType==VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT);
 b->heapUsage[0]=drv_usage;b->heapBudget[0]=drv_budget;b->heapUsage[1]=0;b->heapBudget[1]=0;
}
void vmaGetAllocationInfo(VmaAllocator v, VmaAllocation a, VmaAllocationInfo *info) {
 (void)v;CHECK(a);memset(info,0,sizeof *info);info->memoryType=last_shadow_type;
}
''' + code + r'''
static pool_t pool(uint64_t size, unsigned char fill) {
 uint8_t *base = malloc((size_t)size + 0x1000); CHECK(base);   // never freed; page aligned below
 uint8_t *m = (uint8_t *)(((uintptr_t)base + 0xfff) & ~(uintptr_t)0xfff); memset(m, fill, (size_t)size);
 m[size - 1] = (uint8_t)(fill + 1);
 pool_t p; memset(&p, 0, sizeof p); p.flags = 0xa2; p.mem = m; p.size = size; return p;
}
int main(void) {
 ctx.device=(VkDevice)(uintptr_t)0x10;ctx.vma=(VmaAllocator)(uintptr_t)0x20;ctx.min_imported_host_alignment=0x1000;
 ctx.mem_props.memoryTypeCount=4;ctx.mem_props.memoryHeapCount=2;
 ctx.mem_props.memoryTypes[0]=(VkMemoryType){VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,0};
 ctx.mem_props.memoryTypes[1]=(VkMemoryType){VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT,1};
 ctx.mem_props.memoryTypes[2]=(VkMemoryType){VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT|VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|
                                             VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,1};
 ctx.mem_props.memoryTypes[3]=(VkMemoryType){VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT|
                                             VK_MEMORY_PROPERTY_HOST_CACHED_BIT,0};
 const uint64_t MB = 1ull << 20;
 // shadow chunks keep room in a heap (GitHub #93: the system heap of 4050 MiB, with the staging pool in it, was filled):
 // a quarter of a system memory heap but at least 1 GiB, 2 GiB of a video memory heap; with room in neither, both
 ctx.mem_props.memoryHeaps[0]=(VkMemoryHeap){4050*MB,0};
 ctx.mem_props.memoryHeaps[1]=(VkMemoryHeap){16368*MB,VK_MEMORY_HEAP_DEVICE_LOCAL_BIT};
 heap_budget[0]=4050*MB;heap_budget[1]=16368*MB;heap_usage[0]=400*MB;heap_usage[1]=2600*MB;
 CHECK(shadow_room_types(&ctx,0x5,1024*MB)==0x5);                  // 400 + 1024 + 1024 of 4050: both
 heap_usage[0]=2448*MB;CHECK(shadow_room_types(&ctx,0x5,1024*MB)==0x4);   // the third chunk: video memory only
 heap_usage[1]=15000*MB;CHECK(shadow_room_types(&ctx,0x5,1024*MB)==0x5);  // room in neither: as before
 ctx.mem_props.memoryHeaps[0]=ctx.mem_props.memoryHeaps[1]=(VkMemoryHeap){0,0};
 heap_budget[0]=heap_budget[1]=1ull<<40;heap_usage[0]=heap_usage[1]=0;
 // an import the driver takes: no shadow, no shadow bookkeeping
 pool_t a = pool(MB, 0x11);
 CHECK(vk_pool_init(&a)==1 && last->kind==POOL_IMPORT && last->buf && last->mem && !last->smap && !last->salloc);
 CHECK(import_bytes==(int64_t)MB);
 CHECK(n_imports==1 && !shadow_any && allocs==1 && shadows==0);
 vk_mem_gpu_pending((uintptr_t)a.mem, 64);CHECK(nspend==0);
 // the driver refuses it (GitHub #93): the import's buffer goes, the pool gets shadow storage with the guest bytes
 refuse=VK_ERROR_INVALID_EXTERNAL_HANDLE;
 pool_t b = pool(MB, 0x22);
 int frees=buffer_frees;
 CHECK(vk_pool_init(&b)==1 && last->kind==POOL_IMPORT && last->buf && !last->mem && last->salloc && last->smap);
 CHECK(buffer_frees==frees+1 && mem_frees==0 && shadows==1 && n_imports==2 && n_import_failures==0);
 CHECK(last->import_lo==(uintptr_t)b.mem && last->import_hi==(uintptr_t)b.mem+MB && last->sgen==gen_now);
 CHECK(!memcmp(last->smap, b.mem, (size_t)MB) && s_live_n==1 && s_live_bytes==(int64_t)MB);
 CHECK(shadow_any==1 && !last->swc &&
       strstr(last_log,"the import was refused, so it has shadow storage instead (memory type 3, heap 0, flags 0xe)"));
 vk_mem_gpu_pending((uintptr_t)b.mem, 64);CHECK(nspend==1 && spend[0].lo==(uintptr_t)b.mem && spend[0].hi==(uintptr_t)b.mem+64);
 // an Arc B580's answer, with no room for the shadow either: no GPU buffer, as before the fix
 refuse=VK_ERROR_OUT_OF_DEVICE_MEMORY;shadow_room=0;
 pool_t c = pool(MB, 0x33);
 CHECK(vk_pool_init(&c)==1 && !last->buf && !last->smap && n_import_failures==1 && strstr(last_log,"has no GPU buffer (1 so far)"));
 // a range that is not guest memory is no driver refusal: no shadow is tried
 refuse=0;shadow_room=1;guest_ok=0;
 int before=shadows;pool_t d = pool(MB, 0x44);
 CHECK(vk_pool_init(&d)==1 && !last->buf && shadows==before && n_import_failures==2);
 guest_ok=1;
 // TOTK_IMPORT_REFUSE_MB: 1 MiB or more is refused without asking the driver; 2 MiB or more lets this one through
 refuse_mb="1";before=allocs;
 pool_t e = pool(MB, 0x55);
 CHECK(vk_pool_init(&e)==1 && last->smap && allocs==before && !memcmp(last->smap, e.mem, (size_t)MB));
 refuse_mb="2";
 pool_t f = pool(MB, 0x66);
 CHECK(vk_pool_init(&f)==1 && last->mem && !last->smap && allocs==before+1);
 // a range: 1 MiB up to, not including, 2 MiB is refused; up to 1 MiB is not
 refuse_mb="1-2";before=allocs;
 pool_t f2 = pool(MB, 0x67);CHECK(vk_pool_init(&f2)==1 && last->smap && allocs==before);
 refuse_mb="0-1";
 pool_t f3 = pool(MB, 0x68);CHECK(vk_pool_init(&f3)==1 && last->mem && !last->smap && allocs==before+1);
 refuse_mb=NULL;
 // a shadow whose mapping is shorter than its buffer is given back before the copy faults, and made again in the
 // other host-visible type (GitHub #93: cached system memory mapped short on an RTX 5070 Ti, uncached all of it)
 refuse=VK_ERROR_INVALID_EXTERNAL_HANDLE;short_map=MB/2;short_types_stub=0x8;before=shadows;
 int vfrees=vma_frees,fails=n_import_failures;
 pool_t h = pool(MB, 0x88);
 CHECK(vk_pool_init(&h)==1 && last->buf && last->smap && last_shadow_type==2 && shadows==before+2 && vma_frees==vfrees+1);
 CHECK(!memcmp(last->smap, h.mem, (size_t)MB) && n_import_failures==fails && s_live_n==4);
 // uncached memory is read back with streaming loads where the compiler has SSE4.1: the same bytes, any alignment
 CHECK(last->swc && strstr(last_log,"(memory type 2, heap 1, flags 0x7)"));
 for (int i = 0; i < 8192; i++) last->smap[i] = (uint8_t)(i * 13 + 5);
 static const uint64_t at[][2] = {{0, 8192}, {3, 5000}, {0x11, 127}, {0x40, 128}, {0x7f1, 0x7f1}, {4095, 1}};
 for (int t = 0; t < 6; t++) {
  memset(h.mem, 0xee, 8192);
  shadow_move(last, (uintptr_t)h.mem + at[t][0], at[t][1], 1);
  for (uint64_t i = 0; i < 8192; i++)
   CHECK(h.mem[i]==(i >= at[t][0] && i < at[t][0] + at[t][1] ? (uint8_t)(i * 13 + 5) : 0xee));
 }
 // short in every type: no GPU buffer
 short_types_stub=0xc;before=shadows;vfrees=vma_frees;
 pool_t h2 = pool(MB, 0x89);
 CHECK(vk_pool_init(&h2)==1 && !last->buf && !last->smap && !last->salloc && shadows==before+2 && vma_frees==vfrees+2);
 CHECK(n_import_failures==fails+1 && s_live_n==4);
 // TOTK_SHADOW_TYPE: that type alone, so a short mapping there leaves no other to try
 shadow_type="3";short_types_stub=0x8;before=shadows;vfrees=vma_frees;
 pool_t h3 = pool(MB, 0x8a);
 CHECK(vk_pool_init(&h3)==1 && !last->buf && shadows==before+1 && vma_frees==vfrees+1 && n_import_failures==fails+2);
 CHECK(strstr(last_log, "has no GPU buffer"));
 shadow_type="2";before=shadows;
 pool_t h4 = pool(MB, 0x8b);
 CHECK(vk_pool_init(&h4)==1 && last->buf && last_shadow_type==2 && shadows==before+1 && s_live_n==5);
 shadow_type=NULL;
 refuse=0;short_map=UINT64_MAX;short_types_stub=0;
 // a shadow one allocation cannot hold (GitHub #93, an Arc B580; NVIDIA's 32-bit mappings): chunks of shadow_chunk
 // bound side by side to a sparse buffer, each mapped on its own; the binds go to the queue once and are waited for
 shadow_chunk=0x40000;sparse_ok=1;refuse=VK_ERROR_OUT_OF_DEVICE_MEMORY;shadow_room=0;
 const uint64_t CN = MB + 0x123;   // 1 MiB + 4 KiB of buffer: 4 chunks of 256 KiB and one of 64 KiB
 pool_t ch = pool(CN, 0x99);
 for (uint64_t i = 0; i < CN; i++) ch.mem[i] = (uint8_t)(i * 7 + (i >> 12));
 fails=n_import_failures;
 CHECK(vk_pool_init(&ch)==1 && last->buf && (uintptr_t)last->buf>=0x8000 && !last->salloc && last->nschunk==5);
 CHECK(nchunk_alloc==5 && bind_calls==1 && nbinds==5 && !queue_locked && n_import_failures==fails);
 for (int k = 0; k < 5; k++) {
  CHECK(binds[k].resourceOffset==(VkDeviceSize)k*0x40000 && binds[k].memory==(VkDeviceMemory)(uintptr_t)(0x3000+k));
  CHECK(binds[k].memoryOffset==0x10000 && binds[k].size==(k<4 ? 0x40000 : 0x10000) && chunk_len[k]==binds[k].size);
 }
 for (uint64_t i = 0; i < CN; i++) CHECK(chunk_map[i / 0x40000][i % 0x40000]==ch.mem[i]);   // the guest bytes, in place
 CHECK(strstr(last_log,"the import was refused, so it has shadow storage instead (5 chunks)") && shadow_any);
 // the GPU's bytes back into guest memory across a chunk boundary, the CPU's into the shadow across another
 memset(chunk_map[0] + 0x3fff0, 0xab, 0x10); memset(chunk_map[1], 0xcd, 0x10);
 shadow_move(last, (uintptr_t)ch.mem + 0x3fff0, 0x20, 1);
 for (int i = 0; i < 0x20; i++) CHECK(ch.mem[0x3fff0 + i]==(i < 0x10 ? 0xab : 0xcd));
 memset(ch.mem + 0x7fff8, 0x5a, 0x10); shadow_move(last, (uintptr_t)ch.mem + 0x7fff8, 0x10, 0);
 CHECK(chunk_map[1][0x3fff8]==0x5a && chunk_map[2][7]==0x5a && chunk_map[2][8]==(uint8_t)(0x80008 * 7 + (0x80008 >> 12)));
 // no host-visible type for a sparse buffer, a chunk that cannot be allocated, a chunk mapped short, no sparse binding:
 // nothing is left allocated and the pool has no GPU buffer, as before
 int allocated=nchunk_alloc;sparse_types=0x2;
 pool_t ci = pool(CN, 0x11);CHECK(vk_pool_init(&ci)==1 && !last->buf && nchunk_alloc==allocated);sparse_types=0x6;
 chunk_fail_at=allocated+2;int freed=chunk_frees;
 pool_t cj = pool(CN, 0x12);CHECK(vk_pool_init(&cj)==1 && !last->buf && chunk_frees==freed+2 && bind_calls==1);
 chunk_fail_at=-1;chunk_short=0x1000;allocated=nchunk_alloc;freed=chunk_frees;
 pool_t ck = pool(CN, 0x13);CHECK(vk_pool_init(&ck)==1 && !last->buf && nchunk_alloc==allocated+1 && chunk_frees==freed+1);
 chunk_short=UINT64_MAX;sparse_ok=0;
 pool_t cl = pool(CN, 0x14);CHECK(vk_pool_init(&cl)==1 && !last->buf && strstr(last_log,"has no GPU buffer"));
 refuse=0;shadow_room=1;shadow_chunk=1ull<<30;
 // shadow mode: every CPU-visible pool gets shadow storage, the driver is never asked
 shadow_on=1;before=allocs;
 pool_t g = pool(MB + 0x123, 0x77);
 CHECK(vk_pool_init(&g)==1 && last->smap && allocs==before && last->import_hi==(uintptr_t)g.mem+MB+0x1000);
 CHECK(!memcmp(last->smap, g.mem, (size_t)(MB + 0x123)));
 shadow_on=0;
 // larger than the device's largest allocation (1 MiB here): 2.5 MiB in 4 parts of 1 MiB, one every 512 KiB, each
 // imported from its own guest address; the last one ends at the pool's end (GitHub #94)
 part_mb="1";before=allocs;int bufs=buffers;
 const uint64_t PN = 2*MB + MB/2;
 pool_t x = pool(PN, 0x31);
 CHECK(vk_pool_init(&x)==1 && last->kind==POOL_IMPORT && last->nx==4 && last->xlen==MB && last->xstride==MB/2);
 CHECK(allocs==before+4 && buffers==bufs+4 && last->buf==last->xbuf[0] && last->mem==last->xmem[0] && !last->smap);
 for (int k = 0; k < 4; k++) {
  CHECK(import_at[(before+k)%16]==(uintptr_t)x.mem+(uint64_t)k*(MB/2) && import_n[(before+k)%16]==MB);
  for (int j = 0; j < k; j++) CHECK(last->xbuf[j]!=last->xbuf[k] && last->xmem[j]!=last->xmem[k]);
 }
 CHECK(strstr(last_log,"imported in 4 parts of up to 1 MiB, one every 0 MiB") || strstr(last_log,"imported in 4 parts of up to 1 MiB, one every 1 MiB"));
 // a last part shorter than the others: 2.25 MiB in 4 parts, the last one 768 KiB
 before=allocs;
 pool_t x2 = pool(2*MB + MB/4, 0x32);
 CHECK(vk_pool_init(&x2)==1 && last->nx==4 && import_n[(before+3)%16]==MB*3/4 && import_n[(before+2)%16]==MB);
 // the driver refuses the third part: the two made are given back, and the pool is imported in parts that overlap by
 // 128 KiB, which count for 2.75 MiB instead of 4: no shadow storage
 before=allocs;frees=buffer_frees;int mfrees=mem_frees;int64_t counted=import_bytes;int shadows0=shadows;
 refuse_one=allocs+2;all_log[0]=0;
 pool_t y = pool(PN, 0x36);
 CHECK(vk_pool_init(&y)==1 && last->nx==3 && last->xlen==MB && last->xstride==MB-MB/8 && !last->smap && shadows==shadows0);
 CHECK(allocs==before+6 && mem_frees==mfrees+2 && buffer_frees==frees+3 && import_bytes==counted+(int64_t)(MB*11/4));
 for (int k = 0; k < 3; k++)
  CHECK(import_at[(before+3+k)%16]==(uintptr_t)y.mem+(uint64_t)k*(MB-MB/8) && import_n[(before+3+k)%16]==(k<2 ? MB : MB*3/4));
 CHECK(strstr(all_log,"part 3 of 4 of its import was refused (4 MiB of system memory in all"));
 CHECK(strstr(last_log,"imported in 3 parts of up to 1 MiB"));
 refuse_one=-1;PoolRec *yr=last;
 // every import refused from the third part on: the second layout is tried as well, then the pool gets shadow storage
 before=allocs;frees=buffer_frees;mfrees=mem_frees;refuse_from=allocs+2;counted=import_bytes;
 pool_t x3 = pool(PN, 0x33);
 CHECK(vk_pool_init(&x3)==1 && !last->nx && last->smap && last->salloc && allocs==before+4);
 CHECK(mem_frees==mfrees+2 && buffer_frees==frees+4 && !memcmp(last->smap, x3.mem, (size_t)PN) && import_bytes==counted);
 refuse_from=-1;
 // the memory the card may still use (VK_EXT_memory_budget): the halves' 4 MiB would leave less than IMPORT_LEAVES, so the
 // small overlap is taken at once; with that much left, or where the driver does not say, the halves as before
 ctx.has_memory_budget=1;drv_usage=100*MB;drv_budget=104*MB+MB/4-1;before=allocs;all_log[0]=0;
 pool_t y2 = pool(PN, 0x37);CHECK(vk_pool_init(&y2)==1 && last->nx==3 && allocs==before+3);
 CHECK(strstr(all_log,"parts that overlap by half would count for 4 MiB"));
 drv_budget++;before=allocs;
 pool_t y3 = pool(PN, 0x38);CHECK(vk_pool_init(&y3)==1 && last->nx==4 && allocs==before+4);
 // room for the small overlap's 2.75 MiB and IMPORT_LEAVES, then one byte less, then none (more in use than the budget):
 // the last two have no import and the driver is not asked; the pool gets shadow storage, as after a refusal
 drv_budget=drv_usage+3*MB;before=allocs;
 pool_t y4 = pool(PN, 0x39);CHECK(vk_pool_init(&y4)==1 && last->nx==3 && allocs==before+3);
 for (int t = 0; t < 2; t++) {
  drv_budget=t ? drv_usage-1 : drv_usage+3*MB-1;before=allocs;counted=import_bytes;all_log[0]=0;
  pool_t y8 = pool(PN, (unsigned char)(0x3d+t));
  CHECK(vk_pool_init(&y8)==1 && !last->nx && last->smap && allocs==before && import_bytes==counted);
  CHECK(strstr(all_log,"not imported: its parts would count for 3 MiB at least"));
 }
 ctx.has_memory_budget=0;
 // TOTK_HOST_BUDGET: 3 MiB more than the live imports count for is room for the small overlap alone, 1 MiB for neither; a
 // pool within the largest allocation is refused as the driver would
 char budget[32];
 #define HOST_MB(more) (snprintf(budget,sizeof budget,"%llu",(unsigned long long)((uint64_t)import_bytes+(more)*MB+MB-1)/MB),host_mb=budget)
 HOST_MB(3);before=allocs;   // up to 4 MiB: the live imports' bytes are rounded up
 pool_t y5 = pool(PN, 0x3a);CHECK(vk_pool_init(&y5)==1 && last->nx==3 && allocs==before+3 && !last->smap);
 counted=import_bytes;HOST_MB(1);before=allocs;
 pool_t y6 = pool(PN, 0x3b);CHECK(vk_pool_init(&y6)==1 && !last->nx && last->smap && import_bytes==counted && allocs==before);
 part_mb=NULL;host_mb="1";before=allocs;
 pool_t y7 = pool(MB, 0x3c);CHECK(vk_pool_init(&y7)==1 && last->smap && allocs==before);
 part_mb="1";host_mb=NULL;
 // a bind that fails: that part's memory goes too, and nothing of it is counted
 before=allocs;mfrees=mem_frees;counted=import_bytes;bind_fails=1;
 pool_t y9 = pool(PN, 0x3f);
 CHECK(vk_pool_init(&y9)==1 && last->nx==3 && allocs==before+4 && mem_frees==mfrees+1 && import_bytes==counted+(int64_t)(MB*11/4));
 // a pool that goes away: every part's buffer and memory go, and what they counted for
 counted=import_bytes;mfrees=mem_frees;frees=buffer_frees;
 destroy_rec(&ctx,yr);
 CHECK(import_bytes==counted-(int64_t)(MB*11/4) && mem_frees==mfrees+3 && buffer_frees==frees+3);
 // within the limit, or TOTK_IMPORT_PART_MB=0: one import, as before
 part_mb="3";before=allocs;
 pool_t x4 = pool(PN, 0x34);CHECK(vk_pool_init(&x4)==1 && !last->nx && last->mem && allocs==before+1 && import_n[before%16]==PN);
 part_mb="0";before=allocs;
 pool_t x5 = pool(PN, 0x35);CHECK(vk_pool_init(&x5)==1 && !last->nx && allocs==before+1);
 part_mb=NULL;
 // with mirrors on a refused import and shadow mode make nothing yet: the first GPU use decides
 vk_mirror_on=1;refuse=VK_ERROR_INVALID_EXTERNAL_HANDLE;before=shadows;int64_t live=s_live_n;int32_t made=n_imports;
 pool_t w = pool(MB + 0x123, 0x41);
 CHECK(vk_pool_init(&w)==1 && last->kind==POOL_IMPORT && last->staged==ST_WAIT && !last->buf && !last->mem && !last->smap);
 CHECK(last->import_lo==(uintptr_t)w.mem && last->import_hi==(uintptr_t)w.mem+MB+0x1000 && shadows==before && s_live_n==live);
 CHECK(n_staged==1 && n_imports==made+1 && shadow_any && strstr(last_log,"the import was refused: at its first GPU use"));
 shadow_on=1;allocs=0;
 pool_t w2 = pool(MB, 0x42);CHECK(vk_pool_init(&w2)==1 && last->staged==ST_WAIT && !allocs && n_staged==2);
 staged_mirror="0";
 pool_t w3 = pool(MB, 0x43);
 CHECK(vk_pool_init(&w3)==1 && last->staged==ST_NONE && last->smap && n_staged==2 && !memcmp(last->smap, w3.mem, (size_t)MB));
 puts("import refusal checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class ImportRefusedTests(unittest.TestCase):
    def test_shadow_storage_after_a_refused_import(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-import-refused-") as folder:
            path = Path(folder) / "fixture.c"
            path.write_text(source(), encoding="utf-8")
            opts = [["-O0"], ["-O2"]]
            if platform.machine().lower() in ("x86_64", "amd64"):
                opts.append(["-O2", "-msse4.1"])   # copy_from_wc's streaming loads
            for opt in opts:
                with self.subTest(opt=" ".join(opt)):
                    executable = Path(folder) / f"fixture{''.join(opt)}.exe"
                    compiled = subprocess.run([str(CC), *opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                               "-Wno-unused-variable", "-I", str(ROOT / "runtime"), "-I", str(DEPS),
                                               "-I", str(DEPS / "vma"), str(path), "-o", str(executable)],
                                              capture_output=True, text=True)
                    self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
                    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=20)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("import refusal checks passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
