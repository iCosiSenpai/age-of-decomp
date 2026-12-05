"""CPU fixture for a CPU-visible pool whose host import the driver refuses (GitHub #93, vk_memory.c).

The game's 4.6 GiB pool could not be imported on an RX 6800 XT with 8 GB of system memory
(VK_ERROR_INVALID_EXTERNAL_HANDLE) nor on an Arc B580 (VK_ERROR_OUT_OF_DEVICE_MEMORY): the pool had no GPU buffer, every
draw that read it was skipped and the 3D picture stayed black. vk_pool_init, import_pool and shadow_pool are extracted
from production source and run against inert Vulkan and VMA stubs: no GPU or game is needed. Checked: an import the
driver takes stays an import; one it refuses gives the pool shadow storage (a host-visible copy of the guest bytes,
logged with its memory type) and turns the shadow bookkeeping on; a refused import without room for the shadow, a shadow
whose mapping is shorter than its buffer, or a range that is not guest memory, leaves the pool without a GPU buffer as before; TOTK_IMPORT_REFUSE_MB refuses a pool of
that size or more without asking the driver; shadow mode still gives every pool shadow storage without an import.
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
    return text[a:text.index(end, a) + len(end)]


def source():
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    records = between(m, "enum { POOL_IMPORT = 1", "} PoolRec;")
    names = ("static VkBufferUsageFlags pool_usage(", "static int memory_type(", "static int import_pool(",
             "static int shadow_pool(VkCtx *c, PoolRec *r, uint64_t addr, uint64_t size) {", "int vk_pool_init(", "void vk_mem_gpu_pending(")
    code = "\n".join(function(m, n) for n in names)
    return r'''
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include "vk.h"
#include "host.h"
#include "nvn_api.h"
#include "nvn_pool_index.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
''' + records + r'''
typedef struct { uint64_t lo, hi; } SRange;
static int shadow_on;
static volatile int32_t shadow_any;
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
static void grow(void **arr, int *cap, size_t elem) {
 *cap = *cap ? *cap * 2 : 16; *arr = realloc(*arr, (size_t)*cap * elem); CHECK(*arr);
}
static char last_log[512];
void rt_log(const char *fmt, ...) {va_list a;va_start(a,fmt);vsnprintf(last_log,sizeof last_log,fmt,a);va_end(a);}
void rt_fatal(const char *fmt, ...) {va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(2);}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
void plat_mutex_lock_shared(PlatMutex *m) {(void)m;}
void plat_mutex_unlock_shared(PlatMutex *m) {(void)m;}
static const char *refuse_mb;
const char *cfg_get(const char *key) {return strcmp(key, "TOTK_IMPORT_REFUSE_MB") ? NULL : refuse_mb;}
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
static VkResult VKAPI_CALL host_props(VkDevice d, VkExternalMemoryHandleTypeFlagBits t, const void *p,
                                       VkMemoryHostPointerPropertiesEXT *out) {
 (void)d;(void)t;(void)p;out->memoryTypeBits=1;return VK_SUCCESS;
}
PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice d, const char *name) {
 (void)d;CHECK(!strcmp(name,"vkGetMemoryHostPointerPropertiesEXT"));return (PFN_vkVoidFunction)host_props;
}
VkResult VKAPI_CALL vkCreateBuffer(VkDevice d, const VkBufferCreateInfo *bi, const VkAllocationCallbacks *a, VkBuffer *b) {
 (void)d;(void)bi;(void)a;buffers++;*b=(VkBuffer)(uintptr_t)(0x100+buffers);return VK_SUCCESS;
}
void VKAPI_CALL vkDestroyBuffer(VkDevice d, VkBuffer b, const VkAllocationCallbacks *a) {(void)d;(void)a;CHECK(b);buffer_frees++;}
void VKAPI_CALL vkGetBufferMemoryRequirements(VkDevice d, VkBuffer b, VkMemoryRequirements *req) {
 (void)d;(void)b;memset(req,0,sizeof *req);req->memoryTypeBits=1;
}
VkResult VKAPI_CALL vkAllocateMemory(VkDevice d, const VkMemoryAllocateInfo *ai, const VkAllocationCallbacks *a,
                                     VkDeviceMemory *m) {
 (void)d;(void)a;CHECK(ai->pNext);allocs++;
 if(refuse)return refuse;
 *m=(VkDeviceMemory)(uintptr_t)0x900;return VK_SUCCESS;
}
VkResult VKAPI_CALL vkBindBufferMemory(VkDevice d, VkBuffer b, VkDeviceMemory m, VkDeviceSize o) {
 (void)d;(void)b;(void)m;(void)o;return VK_SUCCESS;
}
void VKAPI_CALL vkFreeMemory(VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *a) {(void)d;(void)a;CHECK(m);mem_frees++;}
// VMA: host-visible memory of type 2 (device-local too, as Resizable BAR) unless shadow_room is 0.
static int shadow_room = 1, shadows;
VkResult vmaCreateBuffer(VmaAllocator v, const VkBufferCreateInfo *bi, const VmaAllocationCreateInfo *ai, VkBuffer *b,
                         VmaAllocation *out, VmaAllocationInfo *info) {
 (void)v;
 CHECK((ai->requiredFlags & (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) ==
       (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) && (ai->flags & VMA_ALLOCATION_CREATE_MAPPED_BIT));
 if(!shadow_room)return VK_ERROR_OUT_OF_DEVICE_MEMORY;
 shadows++;*b=(VkBuffer)(uintptr_t)(0x500+shadows);*out=(VmaAllocation)(uintptr_t)(0x700+shadows);
 memset(info,0,sizeof *info);info->memoryType=2;info->size=bi->size;info->pMappedData=calloc(1,(size_t)bi->size);
 CHECK(info->pMappedData);return VK_SUCCESS;
}
static int vma_frees;
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {(void)v;CHECK(b && a);vma_frees++;}
static uint64_t short_map = UINT64_MAX;   // plat_mem_writable's answer when below the size asked
uint64_t plat_mem_writable(uint64_t addr, uint64_t n) {(void)addr;return n < short_map ? n : short_map;}
void VKAPI_CALL vkGetPhysicalDeviceFeatures(VkPhysicalDevice p, VkPhysicalDeviceFeatures *f) {(void)p;memset(f,0,sizeof *f);}
void VKAPI_CALL vkGetPhysicalDeviceProperties2(VkPhysicalDevice p, VkPhysicalDeviceProperties2 *p2) {
 (void)p;VkPhysicalDeviceMaintenance3Properties *m3=p2->pNext;
 CHECK(m3 && m3->sType==VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES);m3->maxMemoryAllocationSize=1ull<<32;
}
void vmaGetAllocationInfo(VmaAllocator v, VmaAllocation a, VmaAllocationInfo *info) {
 (void)v;CHECK(a);memset(info,0,sizeof *info);info->memoryType=2;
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
 ctx.mem_props.memoryTypeCount=3;ctx.mem_props.memoryHeapCount=2;
 ctx.mem_props.memoryTypes[0]=(VkMemoryType){VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,0};
 ctx.mem_props.memoryTypes[1]=(VkMemoryType){VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT,1};
 ctx.mem_props.memoryTypes[2]=(VkMemoryType){VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT|VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|
                                             VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,1};
 const uint64_t MB = 1ull << 20;
 // an import the driver takes: no shadow, no shadow bookkeeping
 pool_t a = pool(MB, 0x11);
 CHECK(vk_pool_init(&a)==1 && last->kind==POOL_IMPORT && last->buf && last->mem && !last->smap && !last->salloc);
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
 CHECK(shadow_any==1 && strstr(last_log,"the import was refused, so it has shadow storage instead (memory type 2, heap 1, flags 0x7)"));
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
 refuse_mb=NULL;
 // a shadow whose mapping is shorter than its buffer is given back before the copy faults: no GPU buffer
 refuse=VK_ERROR_INVALID_EXTERNAL_HANDLE;short_map=MB/2;before=shadows;int vfrees=vma_frees,fails=n_import_failures;
 pool_t h = pool(MB, 0x88);
 CHECK(vk_pool_init(&h)==1 && !last->buf && !last->smap && !last->salloc && shadows==before+1 && vma_frees==vfrees+1);
 CHECK(n_import_failures==fails+1 && s_live_n==2);
 refuse=0;short_map=UINT64_MAX;
 // shadow mode: every CPU-visible pool gets shadow storage, the driver is never asked
 shadow_on=1;before=allocs;
 pool_t g = pool(MB + 0x123, 0x77);
 CHECK(vk_pool_init(&g)==1 && last->smap && allocs==before && last->import_hi==(uintptr_t)g.mem+MB+0x1000);
 CHECK(!memcmp(last->smap, g.mem, (size_t)(MB + 0x123)));
 puts("import refusal checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class ImportRefusedTests(unittest.TestCase):
    def test_shadow_storage_after_a_refused_import(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-import-refused-") as folder:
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
                    self.assertIn("import refusal checks passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
