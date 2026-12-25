"""The write-back of a VRAM mirror's large written ranges by changed pages (GitHub #167, runtime/vk_wbdiff.c, wb_diff.comp).

In a sky battle of chapter 3 the game's compute shaders bind a 400 MB storage buffer as writable every frame; up to 0.4.6
all of it went back from the mirror into guest memory each frame, for about 1.6 % of its pages that had changed. Now a
pass sums each 4 KiB page on the GPU and copies a page only when its sum changed or it was invalidated. The production
file runs on the local GPU with the validation layer and its synchronization checks:
- a fresh track copies every page; a second pass over unchanged bytes copies none (a byte changed in guest memory alone
  stays: the whole-range copy put the mirror over it);
- a changed word, two pieces swapped, changes that cancel out in a plain sum, the last word: each page is copied, no other;
- an invalidated page (the CPU's bytes went into the mirror) is copied though its bytes did not change;
- only the bytes of the pass's ranges are written, also in a window that does not start the track;
- a sums-only pass (a fresh track's first, whose ranges go back as a buffer copy) writes nothing into guest memory and
  makes its pages valid: the next pass copies only the page that changed;
- the planning: overlapping and touching ranges merge, ranges that share a page go into one span (at most four), windows
  split at their largest size and at an import's parts.
Mutations: every page invalid before each pass (what the whole-range copy did), no dispatch, the ranges ignored, no
invalidation, a sums-only pass that copies; each makes a check fail.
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
DEPS = aod_toolchain.GPU_DEPS   # Vulkan/VMA headers and loader
EXE = aod_toolchain.EXE


def source(mutation=None):
    module = (ROOT / "runtime/vk_wbdiff.c").read_text(encoding="utf-8")
    direct = r'''
#undef vkCmdBindPipeline
#undef vkCmdPushConstants
#undef vkCmdDispatch
#undef vkCmdFillBuffer
#undef vkCmdPipelineBarrier2
'''
    module = module.replace('#include "wb_diff_spv.h"', '#include "wb_diff_spv.h"\n' + direct)
    if mutation == "no-dispatch":
        module = module.replace("    vkCmdDispatch(cb, pages < WBD_GROUPS ? (uint32_t)pages : WBD_GROUPS, 1, 1);\n", "", 1)
    if mutation == "no-ranges":   # every byte of the window's pages
        module = module.replace("for (int i = 0; i < w->n; i++) p.r[i][0] = (uint32_t)(w->r[i].lo - lo), p.r[i][1] = (uint32_t)(w->r[i].hi - lo);",
                                "p.nr = 1, p.r[0][0] = 0, p.r[0][1] = (uint32_t)bytes;", 1)
    if mutation == "mode-ignored":   # the sums-only pass copies as well
        module = module.replace("sums_only ? 1u : 0u", "((void)sums_only, 0u)", 1)
    if mutation == "no-invalidate":
        module = module.replace("    vkCmdFillBuffer(cb, t->buf, t->valid_off + (p0 - t->p0) * 4, (p1 - p0) * 4, 0);\n    return 1;",
                                "    (void)cb;\n    return 1;", 1)
    support = r'''
#include <stdio.h>
#include <stdarg.h>
#include <windows.h>
#define CHECK(x) do{if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
#define VK(x) CHECK((x)==VK_SUCCESS)
static VkCtx context;
VkCtx *vk_ctx(void){return &context;}
void rt_fatal(const char *fmt,...){va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);fputc('\n',stderr);fflush(stderr);fixture_exit(73);}
void rt_log(const char *fmt,...){va_list a;va_start(a,fmt);vprintf(fmt,a);va_end(a);putchar('\n');fflush(stdout);}
VkResult vk_mem_refused(VkResult r){return r;}
typedef struct {VkDeviceMemory memory;void *map;} Allocation;
static unsigned allocated,freed;
static uint32_t type_for(uint32_t bits,VkMemoryPropertyFlags flags){
 for(uint32_t i=0;i<context.mem_props.memoryTypeCount;i++)if((bits&(1u<<i)) &&
  (context.mem_props.memoryTypes[i].propertyFlags&flags)==flags)return i;
 rt_fatal("no memory type");return 0;
}
VkResult vmaCreateBuffer(VmaAllocator allocator,const VkBufferCreateInfo *bi,const VmaAllocationCreateInfo *ai,
 VkBuffer *b,VmaAllocation *allocation,VmaAllocationInfo *info){
 (void)allocator;VK(vkCreateBuffer(context.device,bi,NULL,b));VkMemoryRequirements r;vkGetBufferMemoryRequirements(context.device,*b,&r);
 Allocation *a=calloc(1,sizeof *a);CHECK(a);VkMemoryAllocateInfo mi={.sType=VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
  .allocationSize=r.size,.memoryTypeIndex=type_for(r.memoryTypeBits,ai->requiredFlags)};
 VK(vkAllocateMemory(context.device,&mi,NULL,&a->memory));VK(vkBindBufferMemory(context.device,*b,a->memory,0));
 if(ai->flags&VMA_ALLOCATION_CREATE_MAPPED_BIT)VK(vkMapMemory(context.device,a->memory,0,VK_WHOLE_SIZE,0,&a->map));
 if(info){memset(info,0,sizeof *info);info->pMappedData=a->map;}*allocation=(VmaAllocation)a;allocated++;return VK_SUCCESS;
}
void vmaDestroyBuffer(VmaAllocator allocator,VkBuffer b,VmaAllocation allocation){
 (void)allocator;Allocation *a=(Allocation *)allocation;if(a->map)vkUnmapMemory(context.device,a->memory);
 vkDestroyBuffer(context.device,b,NULL);vkFreeMemory(context.device,a->memory,NULL);free(a);freed++;
}
static VkBuffer deferred[16];static VmaAllocation deferred_alloc[16];static unsigned ndeferred;
void vk_defer_buffer(VkBuffer b,VmaAllocation a){CHECK(ndeferred<16);deferred[ndeferred]=b;deferred_alloc[ndeferred++]=a;}
typedef struct{void(*fn)(void*);void *arg;} Callback;
static Callback callbacks[64];static unsigned ncallbacks;
void vk_completion_add(uint64_t f,void(*fn)(void*),void *arg){CHECK(f && ncallbacks<64);callbacks[ncallbacks++]=(Callback){fn,arg};}
void rec_push(PFN_vkCmdPushDescriptorSetKHR fn,VkCommandBuffer cb,VkPipelineBindPoint bp,VkPipelineLayout l,
 uint32_t set,uint32_t n,const VkWriteDescriptorSet *w){fn(cb,bp,l,set,n,w);}
'''
    support = support.replace("#include <windows.h>\n", aod_toolchain.GPU_SHIM_HEAD)
    every_page_invalid = "1" if mutation == "all-invalid" else "0"
    main = r'''
#define PAGES 64u
#define PAGE 4096u
static unsigned validation_errors;
static VKAPI_ATTR VkBool32 VKAPI_CALL debug(VkDebugUtilsMessageSeverityFlagBitsEXT severity,
 VkDebugUtilsMessageTypeFlagsEXT type,const VkDebugUtilsMessengerCallbackDataEXT *data,void *user){
 (void)type;(void)user;if(severity&VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT){validation_errors++;fprintf(stderr,"validation: %s\n",data->pMessage);}return VK_FALSE;
}
static VkBuffer host_buffer(VkDeviceSize bytes,VmaAllocation *allocation,uint8_t **map){
 VkBufferCreateInfo bi={.sType=VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,.size=bytes,
  .usage=VK_BUFFER_USAGE_STORAGE_BUFFER_BIT|VK_BUFFER_USAGE_TRANSFER_DST_BIT|VK_BUFFER_USAGE_TRANSFER_SRC_BIT};
 VmaAllocationCreateInfo ai={.requiredFlags=VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
  .flags=VMA_ALLOCATION_CREATE_MAPPED_BIT};VkBuffer b;VmaAllocationInfo info;VK(vmaCreateBuffer(context.vma,&bi,&ai,&b,allocation,&info));
 *map=info.pMappedData;return b;
}
static VkQueue queue;static VkCommandBuffer cb;static uint64_t fence;
static void barrier(VkPipelineStageFlags2 ss,VkAccessFlags2 sa,VkPipelineStageFlags2 ds,VkAccessFlags2 da){
 VkMemoryBarrier2 m={.sType=VK_STRUCTURE_TYPE_MEMORY_BARRIER_2,.srcStageMask=ss,.srcAccessMask=sa,.dstStageMask=ds,.dstAccessMask=da};
 VkDependencyInfo d={.sType=VK_STRUCTURE_TYPE_DEPENDENCY_INFO,.memoryBarrierCount=1,.pMemoryBarriers=&m};vkCmdPipelineBarrier2(cb,&d);
}
static void begin(void){VK(vkResetCommandBuffer(cb,0));VkCommandBufferBeginInfo bi={.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
 VK(vkBeginCommandBuffer(cb,&bi));
 barrier(VK_PIPELINE_STAGE_2_HOST_BIT,VK_ACCESS_2_HOST_WRITE_BIT,VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,VK_ACCESS_2_MEMORY_READ_BIT|VK_ACCESS_2_MEMORY_WRITE_BIT);}
static void finish(void){
 barrier(VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,VK_ACCESS_2_MEMORY_WRITE_BIT,VK_PIPELINE_STAGE_2_HOST_BIT|VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
  VK_ACCESS_2_HOST_READ_BIT|VK_ACCESS_2_MEMORY_READ_BIT|VK_ACCESS_2_MEMORY_WRITE_BIT);
 VK(vkEndCommandBuffer(cb));VkSubmitInfo s={.sType=VK_STRUCTURE_TYPE_SUBMIT_INFO,.commandBufferCount=1,.pCommandBuffers=&cb};
 VK(vkQueueSubmit(queue,1,&s,VK_NULL_HANDLE));VK(vkQueueWaitIdle(queue));
 for(unsigned i=0;i<ncallbacks;i++)callbacks[i].fn(callbacks[i].arg);ncallbacks=0;
}
static VkBuffer mirror,imp;static uint8_t *m,*g;static int sums_only;
// One write-back as vk_mem_mirror_end records it: the counter and a fresh track's zeros, a barrier, the passes.
static uint64_t pass(WbdTrack *t,const WbdSpan *w,int n){
 begin();
 if(@ALL_INVALID@)vk_wbd_invalidate(cb,t,t->p0*PAGE,t->p1*PAGE);
 vk_wbd_begin(cb,++fence);vk_wbd_prepare(cb,t);
 barrier(VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,VK_ACCESS_2_MEMORY_WRITE_BIT,VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT,
  VK_ACCESS_2_SHADER_STORAGE_READ_BIT|VK_ACCESS_2_SHADER_STORAGE_WRITE_BIT);
 for(int i=0;i<n;i++)vk_wbd_record(cb,t,&w[i],mirror,imp,w[i].p0*PAGE,!i,sums_only);
 finish();return vk_wbd_copied();
}
static void fill(uint8_t *p,size_t n,uint32_t seed){for(size_t i=0;i<n;i++){seed=seed*1664525u+1013904223u;p[i]=(uint8_t)(seed>>24);}}
static int same(size_t lo,size_t hi){return !memcmp(m+lo,g+lo,hi-lo);}
int main(void){
 context.vma=(VmaAllocator)(uintptr_t)1;
 const char *layer="VK_LAYER_KHRONOS_validation",*extension=VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
 VkApplicationInfo app={.sType=VK_STRUCTURE_TYPE_APPLICATION_INFO,.apiVersion=VK_API_VERSION_1_3};
 VkDebugUtilsMessengerCreateInfoEXT debug_info={.sType=VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT,
  .messageSeverity=VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT,.messageType=VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT,
  .pfnUserCallback=debug};
 VkValidationFeatureEnableEXT sync_validation=VK_VALIDATION_FEATURE_ENABLE_SYNCHRONIZATION_VALIDATION_EXT;
 VkValidationFeaturesEXT validation={.sType=VK_STRUCTURE_TYPE_VALIDATION_FEATURES_EXT,.pNext=&debug_info,
  .enabledValidationFeatureCount=1,.pEnabledValidationFeatures=&sync_validation};
 VkInstanceCreateInfo ici={.sType=VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,.pApplicationInfo=&app,
  .enabledLayerCount=1,.ppEnabledLayerNames=&layer,.enabledExtensionCount=1,.ppEnabledExtensionNames=&extension,.pNext=&validation};
 VK(vkCreateInstance(&ici,NULL,&context.instance));
 PFN_vkCreateDebugUtilsMessengerEXT create_debug=(PFN_vkCreateDebugUtilsMessengerEXT)vkGetInstanceProcAddr(context.instance,"vkCreateDebugUtilsMessengerEXT");
 VkDebugUtilsMessengerEXT messenger;VK(create_debug(context.instance,&debug_info,NULL,&messenger));
 uint32_t n=0;VK(vkEnumeratePhysicalDevices(context.instance,&n,NULL));CHECK(n);VkPhysicalDevice *devices=calloc(n,sizeof *devices);
 VK(vkEnumeratePhysicalDevices(context.instance,&n,devices));context.phys=devices[0];free(devices);
 vkGetPhysicalDeviceMemoryProperties(context.phys,&context.mem_props);vkGetPhysicalDeviceProperties(context.phys,&context.props);
 vkGetPhysicalDeviceQueueFamilyProperties(context.phys,&n,NULL);VkQueueFamilyProperties *families=calloc(n,sizeof *families);
 vkGetPhysicalDeviceQueueFamilyProperties(context.phys,&n,families);uint32_t q=0;while(q<n && !(families[q].queueFlags&VK_QUEUE_COMPUTE_BIT))q++;CHECK(q<n);free(families);
 float priority=1;VkDeviceQueueCreateInfo qi={.sType=VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,.queueFamilyIndex=q,.queueCount=1,.pQueuePriorities=&priority};
 VkPhysicalDeviceSynchronization2Features sync={.sType=VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES,.synchronization2=VK_TRUE};
 const char *push=VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME;
 VkDeviceCreateInfo dci={.sType=VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,.pNext=&sync,.queueCreateInfoCount=1,.pQueueCreateInfos=&qi,
  .enabledExtensionCount=1,.ppEnabledExtensionNames=&push};VK(vkCreateDevice(context.phys,&dci,NULL,&context.device));
 vkGetDeviceQueue(context.device,q,0,&queue);
 VkCommandPoolCreateInfo pi={.sType=VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,.flags=VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,.queueFamilyIndex=q};
 VkCommandPool pool;VK(vkCreateCommandPool(context.device,&pi,NULL,&pool));
 VkCommandBufferAllocateInfo ca={.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,.commandPool=pool,.level=VK_COMMAND_BUFFER_LEVEL_PRIMARY,.commandBufferCount=1};
 VK(vkAllocateCommandBuffers(context.device,&ca,&cb));
 unsigned checks=0;

 // Planning, no GPU.
 {WbdRange r[8]={{3000,9000},{0,100},{100,300},{9000,12000},{40960,41000},{41100,45000},{45000,45056},{8191,20000}};
  WbdSpan s[8];WbdRange rest[8];int nrest;int k=vk_wbd_spans(r,8,1u<<20,s,rest,&nrest);
  // [0,300) merged (touch) and shares page 0 with [3000,20000) (overlap, touch); [40960,41000) and [41100,45056) share page 10
  CHECK(k==2 && !nrest);CHECK(s[0].p0==0 && s[0].p1==5 && s[0].n==2 && s[0].r[0].lo==0 && s[0].r[0].hi==300 && s[0].r[1].lo==3000 && s[0].r[1].hi==20000);
  CHECK(s[1].p0==10 && s[1].p1==11 && s[1].n==2 && s[1].r[1].lo==41100 && s[1].r[1].hi==45056);checks+=3;
  WbdRange r2[6]={{0,10},{20,30},{40,50},{60,70},{80,90},{1u<<20,(1u<<20)+10}};
  k=vk_wbd_spans(r2,6,1u<<20,s,rest,&nrest);CHECK(k==1 && s[0].n==4 && nrest==1 && rest[0].lo==80);checks++;   // clipped at lim
  WbdSpan big={3,40,2,{{3*4096+16,20*4096},{20*4096,40*4096-8}}},w[16];
  int nw=vk_wbd_windows(&big,8,16,w,16);   // at most 8 pages, never across page 16 or 32
  CHECK(nw==5 && w[0].p0==3 && w[0].p1==11 && w[1].p0==11 && w[1].p1==16 && w[2].p0==16 && w[2].p1==24 && w[3].p1==32 && w[4].p1==40);
  CHECK(w[0].r[0].lo==3*4096+16 && w[2].n==2 && w[2].r[0].hi==20*4096 && w[2].r[1].lo==20*4096 && w[4].n==1 && w[4].r[0].hi==40*4096-8);checks+=2;}

 CHECK(vk_wbd_ready());
 VmaAllocation ma,ga;mirror=host_buffer(PAGES*PAGE,&ma,&m);imp=host_buffer(PAGES*PAGE,&ga,&g);
 fill(m,PAGES*PAGE,1);memset(g,0,PAGES*PAGE);
 WbdTrack *t=vk_wbd_track_new(0,PAGES);CHECK(t && t->fresh);
 WbdSpan whole={0,PAGES,1,{{0,PAGES*PAGE}}};
 // A fresh track: every page goes back.
 uint64_t c=pass(t,&whole,1);CHECK(c==PAGES && same(0,PAGES*PAGE));checks+=2;
 // Nothing changed: nothing goes back; a byte the CPU changed in guest memory alone stays.
 memset(g+5*PAGE+100,0xee,64);c=pass(t,&whole,1);CHECK(c==0);CHECK(g[5*PAGE+100]==0xee && g[5*PAGE+163]==0xee);checks+=2;
 // Changes: one word; two 16-byte pieces swapped; +1 and -1 in two words (a plain sum cancels); the last word.
 m[3*PAGE+1000]^=1;
 {uint8_t tmp[16];memcpy(tmp,m+10*PAGE+32,16);memcpy(m+10*PAGE+32,m+10*PAGE+2048,16);memcpy(m+10*PAGE+2048,tmp,16);}
 {uint32_t a,b;memcpy(&a,m+20*PAGE+8,4);memcpy(&b,m+20*PAGE+3000,4);a++;b--;memcpy(m+20*PAGE+8,&a,4);memcpy(m+20*PAGE+3000,&b,4);}
 m[PAGES*PAGE-1]^=0x80;
 c=pass(t,&whole,1);CHECK(c==4);CHECK(same(3*PAGE,4*PAGE) && same(10*PAGE,11*PAGE) && same(20*PAGE,21*PAGE) && same((PAGES-1)*PAGE,PAGES*PAGE));
 CHECK(g[5*PAGE+100]==0xee);checks+=3;
 // Invalidated pages 30 and 31 (a copy into the mirror covered part of 30 and all of 31) go back unchanged.
 memset(g+31*PAGE,0x55,PAGE);
 begin();CHECK(vk_wbd_invalidate(cb,t,30*PAGE+100,32*PAGE));finish();
 c=pass(t,&whole,1);CHECK(c==2 && same(31*PAGE,32*PAGE));checks+=2;
 // A window of its own (pages 40..43) with two ranges: only their bytes are written.
 fill(m+40*PAGE,4*PAGE,7);memset(g+40*PAGE,0x77,4*PAGE);
 WbdSpan part={40,44,2,{{40*PAGE+8,41*PAGE+100},{42*PAGE+4000,43*PAGE+4}}};
 c=pass(t,&part,1);CHECK(c==4);
 CHECK(same(40*PAGE+8,41*PAGE+100) && same(42*PAGE+4000,43*PAGE+4));
 for(size_t i=40*PAGE;i<44*PAGE;i++)if((i<40*PAGE+8)||(i>=41*PAGE+100 && i<42*PAGE+4000)||i>=43*PAGE+4)CHECK(g[i]==0x77);
 CHECK(g[5*PAGE+100]==0xee);checks+=3;
 // Two windows in one write-back, the second starting mid-track.
 m[12*PAGE]^=2;m[50*PAGE+4092]^=4;
 WbdSpan two[2]={{0,32,1,{{0,32*PAGE}}},{32,PAGES,1,{{32*PAGE,PAGES*PAGE}}}};
 c=pass(t,two,2);CHECK(c==2 && same(12*PAGE,13*PAGE) && same(50*PAGE,51*PAGE));checks++;

 // A fresh track's first pass in production: the sums alone (its ranges go back as a buffer copy beside it); the next
 // pass copies only what changed since.
 WbdTrack *t2=vk_wbd_track_new(0,8);CHECK(t2);fill(m,8*PAGE,11);memset(g,0x33,8*PAGE);
 WbdSpan eight={0,8,1,{{0,8*PAGE}}};sums_only=1;c=pass(t2,&eight,1);CHECK(c==0 && g[0]==0x33 && g[8*PAGE-1]==0x33);
 sums_only=0;m[2*PAGE+64]^=8;c=pass(t2,&eight,1);CHECK(c==1 && same(2*PAGE,3*PAGE) && g[PAGE]==0x33 && g[5*PAGE]==0x33);checks+=2;
 vk_wbd_track_free(t2);
 vk_wbd_track_free(t);for(unsigned i=0;i<ndeferred;i++)vmaDestroyBuffer(context.vma,deferred[i],deferred_alloc[i]);
 vmaDestroyBuffer(context.vma,mirror,ma);vmaDestroyBuffer(context.vma,imp,ga);vk_wbd_shutdown();CHECK(allocated==freed);
 vkDestroyCommandPool(context.device,pool,NULL);vkDestroyDevice(context.device,NULL);
 PFN_vkDestroyDebugUtilsMessengerEXT destroy_debug=(PFN_vkDestroyDebugUtilsMessengerEXT)vkGetInstanceProcAddr(context.instance,"vkDestroyDebugUtilsMessengerEXT");
 destroy_debug(context.instance,messenger,NULL);vkDestroyInstance(context.instance,NULL);CHECK(!validation_errors);
 printf("write-back by changed pages: %u checks, no validation errors\n",checks);return 0;
}
'''.replace("@ALL_INVALID@", every_page_invalid)
    return module + support + main


def build_and_run(test, folder, mutation=None):
    path = folder / "test.c"
    path.write_text(source(mutation), encoding="utf-8")
    exe = folder / ("test" + EXE)
    command = [str(CC), "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers", "-march=x86-64-v3",
               "-I", str(ROOT / "runtime"), "-I", str(DEPS / "include"), "-I", str(DEPS / "include/vma"),
               str(path), "-L", str(DEPS / "lib"), *aod_toolchain.VULKAN_LIBS, "-o", str(exe)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    test.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    try:
        result = subprocess.run([str(exe)], cwd=folder, env=aod_toolchain.vulkan_env(), capture_output=True, text=True,
                                timeout=60)
    except subprocess.TimeoutExpired as error:
        test.fail(f"GPU fixture timeout: {error.stdout!r} {error.stderr!r}")
    aod_toolchain.skip_without_vulkan(test, result)
    return result


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "local Vulkan GPU and compiler required")
class WriteBackByChangedPages(unittest.TestCase):
    def test_changed_pages_go_back_and_nothing_else(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-wbdiff-") as tmp:
            result = build_and_run(self, Path(tmp))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("no validation errors", result.stdout)

    def test_mutations_fail(self):
        for mutation in ("all-invalid", "no-dispatch", "no-ranges", "no-invalidate", "mode-ignored"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory(prefix="hwaoi-wbdiff-m-") as tmp:
                result = build_and_run(self, Path(tmp), mutation)
                self.assertNotEqual(result.returncode, 0, f"{mutation} passed:\n{result.stdout}{result.stderr}")


if __name__ == "__main__":
    unittest.main()
