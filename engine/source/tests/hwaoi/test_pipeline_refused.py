"""Pipelines the driver has no memory for, and pipelines known before their first draw (tenth audit, findings 5 and 8 of
shaders-draws).

1. A pipeline refused with VK_ERROR_OUT_OF_HOST_MEMORY or _DEVICE_MEMORY was entered like one that cannot be made: what it
   draws was missing for the session, also when a moment later there was memory. It is made again now, at once when a whole
   mirror gives its memory back for it, else after a second and then after ever longer pauses. A shader the driver does not
   take is still tried once.
2. Drivers also say "no memory" for a shader they cannot compile. The whole mirror was given back for that, for a known
   pipeline nobody drew with too, and it was tried again for the whole session, a dispatch's on the replay thread. With
   memory left it is tried three times in all now; only a pipeline that is asked for while memory is nearly used up gets a
   mirror's; and a dispatch builds its own once, the other tries are the background's.
3. The states of the known list (and of a key file) carry the feedback-loop bits of the card that recorded them. On a card
   without the feedback layout such a pipeline had flags the device does not know, and no draw ever asked for it.
The whole of runtime/vk_pipeline.c is the production code, its worker runs when the fixture lets it; the driver and the
shaders are made up. No GPU, no Vulkan loader.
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
INCLUDE = aod_toolchain.GPU_DEPS / "include"

# What vk_pipeline.c calls outside the cases here: defined in a file of its own, and never reached.
NOT_REACHED = """gfx_shader_files_flush gfx_shader_geometry gfx_shader_get gfx_shader_input_id gfx_shader_load_input
gfx_shader_load_private gfx_shader_prepare_seed gfx_shader_prewarm gfx_shader_record_at gfx_shader_record_flush
gfx_shader_release_private gfx_shader_warm_list gfx_shader_words gfx_shader_key plat_file_exists plat_file_read plat_file_sync
plat_file_write_atomic plat_mem_info plat_sleep_ms plat_thread_join plat_thread_join_ns plat_thread_spawn
probe_census_dir rc_vkCmdBindPipeline rc_vkCmdSetCullMode rc_vkCmdSetDepthBiasEnable rc_vkCmdSetDepthCompareOp
rc_vkCmdSetDepthTestEnable rc_vkCmdSetDepthWriteEnable rc_vkCmdSetFrontFace rc_vkCmdSetPrimitiveRestartEnable
rc_vkCmdSetPrimitiveTopology rc_vkCmdSetRasterizerDiscardEnable rc_vkCmdSetStencilOp rc_vkCmdSetStencilTestEnable
rec_blend_enable rec_blend_equation rec_bool rec_polygon_mode rec_vertex_input rec_write_mask vkAllocateCommandBuffers
vkBeginCommandBuffer vkCreateCommandPool vkDestroyCommandPool vkEndCommandBuffer vkGetPipelineCacheData
vkDestroyPipelineCache vk_device_idle vk_memx_bad vk_validation_errors_total rt_config""".split()

FIXTURE = r"""
#include <setjmp.h>
#include "vk_pipeline.c"
#undef CHECK
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
@OLD@
unsigned rt_trace;
const int rt_game_version=1;
int vk_memx_mode;
VkCaps vk_caps;
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
int vk_init(void) {return 1;}
static int logs;
void rt_log(const char *fmt,...) {if(strstr(fmt,"no memory for a pipeline"))logs++;}
const char *cfg_get(const char *k) {(void)k;return NULL;}
const char *cfg_value(const char *k) {(void)k;return "1";}
int cfg_bool(const char *k) {(void)k;return 0;}
uint64_t perf_begin(void) {return 0;}
void perf_end(int k,uint64_t t) {(void)k;(void)t;}
void perf_count(int k) {(void)k;}
// vk_memory.c's side
static int refused_here,back_wanted,whole,full;
int vk_mem_crowded(void) {return full;}
VkResult vk_mem_refused(VkResult r) {if(r==VK_ERROR_OUT_OF_DEVICE_MEMORY||r==VK_ERROR_OUT_OF_HOST_MEMORY){refused_here=1;if(whole)back_wanted=1;}return r;}
int vk_mem_back_wanted(void) {return back_wanted;}
// one thread: the worker runs until it has nothing to do, when somebody waits for it or run_worker is called
static uint64_t now=5000000000ull;
uint64_t plat_now_ns(void) {return now;}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
void plat_mutex_lock_shared(PlatMutex *m) {(void)m;}
void plat_mutex_unlock_shared(PlatMutex *m) {(void)m;}
void plat_cond_signal(PlatCond *c) {(void)c;}
void plat_cond_broadcast(PlatCond *c) {(void)c;}
void plat_thread_priority(int p) {(void)p;}
void plat_thread_set_priority(PlatThread *t,int p) {(void)t;(void)p;}
uint32_t plat_cpu_usable(void) {return 1;}
int plat_exe_path(char *out,size_t cap) {(void)out;(void)cap;return 0;}   // no cache and no key file
static jmp_buf idle;
static int working;
void plat_cond_wait(PlatCond *c,PlatMutex *m) {(void)m;CHECK(working && (c==&work_cv || c==&CSP.more));longjmp(idle,1);}
static void run_worker(void) {working=1;if(!setjmp(idle))pipe_worker(NULL);working=0;U.idle=0;}
static void run_compute(void) {working=1;if(!setjmp(idle))csp_main(NULL);working=0;}
int plat_cond_wait_ns(PlatCond *c,PlatMutex *m,uint64_t ns) {(void)c;(void)m;(void)ns;CHECK(!working);run_worker();return 1;}
PlatThread *plat_thread_new(PlatThreadFn fn,void *arg,const char *name) {(void)fn;(void)arg;(void)name;static int t;return (PlatThread *)&t;}
// shaders without resources or varyings: a header is a whole module
static const uint32_t spirv[5]={0x07230203,0x00010000,0,1,0};
static struct GfxShader {int stage;} vs={GFX_STAGE_VS},fs={GFX_STAGE_FS},cs[8];
int gfx_shader_stage(const GfxShader *s) {return s->stage;}
const uint32_t *gfx_shader_spirv(const GfxShader *s,uint64_t *n) {(void)s;if(n)*n=5;return spirv;}
int gfx_shader_resources(const GfxShader *s,int k,const GfxShaderRes **r) {(void)s;(void)k;*r=NULL;return 0;}
uint32_t gfx_shader_inputs(const GfxShader *s,GfxShaderIo io[32]) {(void)s;(void)io;return 0;}
uint32_t gfx_shader_outputs(const GfxShader *s,GfxShaderIo io[32]) {(void)io;return s->stage==GFX_STAGE_FS;}
void gfx_shader_local_size(const GfxShader *s,uint32_t l[3]) {(void)s;l[0]=l[1]=l[2]=1;}
int tex_vk_format(int f,TexVkFormat *o) {memset(o,0,sizeof *o);o->vk=f?VK_FORMAT_R8G8B8A8_UNORM:VK_FORMAT_UNDEFINED;return f!=0;}
// the driver
enum {MODULE,SET_LAYOUT,LAYOUT,PIPELINE};
static int refuse_at=PIPELINE,refusals,builds,here;                       // here: those the picture waited for
static VkResult answer=VK_ERROR_OUT_OF_HOST_MEMORY;
static VkPipelineCreateFlags flags;
static uintptr_t handles=100;
static VkResult make(int what,void *out) {
    builds+=what==refuse_at,here+=what==refuse_at && !working;
    if(what==refuse_at && refusals) {refusals--;return answer;}
    *(uintptr_t *)out=++handles;return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateShaderModule(VkDevice d,const VkShaderModuleCreateInfo *i,const VkAllocationCallbacks *a,VkShaderModule *o) {(void)d;(void)i;(void)a;return make(MODULE,o);}
VKAPI_ATTR void VKAPI_CALL vkDestroyShaderModule(VkDevice d,VkShaderModule m,const VkAllocationCallbacks *a) {(void)d;(void)m;(void)a;}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorSetLayout(VkDevice d,const VkDescriptorSetLayoutCreateInfo *i,const VkAllocationCallbacks *a,VkDescriptorSetLayout *o) {(void)d;(void)i;(void)a;return make(SET_LAYOUT,o);}
VKAPI_ATTR void VKAPI_CALL vkDestroyDescriptorSetLayout(VkDevice d,VkDescriptorSetLayout l,const VkAllocationCallbacks *a) {(void)d;(void)l;(void)a;}
VKAPI_ATTR VkResult VKAPI_CALL vkCreatePipelineLayout(VkDevice d,const VkPipelineLayoutCreateInfo *i,const VkAllocationCallbacks *a,VkPipelineLayout *o) {(void)d;(void)i;(void)a;return make(LAYOUT,o);}
VKAPI_ATTR void VKAPI_CALL vkDestroyPipelineLayout(VkDevice d,VkPipelineLayout l,const VkAllocationCallbacks *a) {(void)d;(void)l;(void)a;}
VKAPI_ATTR VkResult VKAPI_CALL vkCreatePipelineCache(VkDevice d,const VkPipelineCacheCreateInfo *i,const VkAllocationCallbacks *a,VkPipelineCache *o) {(void)d;(void)i;(void)a;*o=(VkPipelineCache)(uintptr_t)9;return VK_SUCCESS;}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateGraphicsPipelines(VkDevice d,VkPipelineCache c,uint32_t n,const VkGraphicsPipelineCreateInfo *i,const VkAllocationCallbacks *a,VkPipeline *o) {(void)d;(void)c;(void)a;CHECK(n==1);flags=i->flags;return make(PIPELINE,o);}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateComputePipelines(VkDevice d,VkPipelineCache c,uint32_t n,const VkComputePipelineCreateInfo *i,const VkAllocationCallbacks *a,VkPipeline *o) {(void)d;(void)c;(void)a;(void)i;CHECK(n==1);return make(PIPELINE,o);}
VKAPI_ATTR void VKAPI_CALL vkDestroyPipeline(VkDevice d,VkPipeline p,const VkAllocationCallbacks *a) {(void)d;(void)p;(void)a;CHECK(0);}   // none is thrown away here
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceProperties2(VkPhysicalDevice d,VkPhysicalDeviceProperties2 *p) {(void)d;(void)p;}
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceFeatures2(VkPhysicalDevice d,VkPhysicalDeviceFeatures2 *p) {(void)d;(void)p;}
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceFormatProperties(VkPhysicalDevice d,VkFormat f,VkFormatProperties *p) {(void)d;(void)f;memset(p,0xff,sizeof *p);}
VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice d,const char *n) {(void)d;(void)n;return NULL;}

static VkPipeState state(int n) {VkPipeState s;vk_pipe_state_defaults(&s);s.vs=&vs;s.fs=&fs;s.samples=(uint8_t)n;s.color_fmt[0]=1;return s;}
// One picture's draw with state s: its pipeline, 0 when it is on its way, -1 when it is left out for want of memory, -2
// when it cannot be made. The worker has the time until the next picture.
static long draw(const VkPipeState *s) {
    const VkPipeInfo *info;int pending;
    VkPipeline p=vk_pipeline_graphics_async(s,&info,&pending,0);
    long r=p?(long)(intptr_t)p:pending?0:vk_pipeline_no_memory(info)?-1:-2;
    if(p)CHECK(info && info->pipeline==p);
    run_worker();return r;
}
static long dispatch(int n) {
    const VkPipeInfo *info;cs[n].stage=GFX_STAGE_CS;
    VkPipeline p=vk_pipeline_compute(&cs[n],&info);
    long r=p?(long)(intptr_t)p:vk_pipeline_no_memory(info)?-1:-2;
    run_compute();return r;
}
// short_: memory is nearly used up; mirror: there is a whole one
static void expect(int at,int n,VkResult r,int short_,int mirror) {refuse_at=at;refusals=n;answer=r;builds=here=0;full=short_;whole=mirror;refused_here=back_wanted=0;}
static void refused(void) {
    // refused once: left out, a second later made, and no try in between
    for(int at=MODULE;at<=PIPELINE;at++) {
        VkPipeState s=state(at==SET_LAYOUT?1:at==LAYOUT?1:at==MODULE?2:4);
        // the layout, which all share, is made in the first case: here it is made anew
        if(at==SET_LAYOUT||at==LAYOUT)memset(layouts,0,sizeof layouts),s.samples=(uint8_t)(at==LAYOUT?8:1);
        expect(at,1,at&1?VK_ERROR_OUT_OF_DEVICE_MEMORY:VK_ERROR_OUT_OF_HOST_MEMORY,at&2,0);
        long r=draw(&s);CHECK(r==(at==SET_LAYOUT||at==LAYOUT?-1:0));   // a layout is made at the lookup, the rest by the worker
        int tried=builds;CHECK(!refusals);                             // of modules a pipeline has two
        for(int i=0;i<500;i++)CHECK(draw(&s)==-1);
        CHECK(builds==tried);
        now+=1000000000;CHECK(draw(&s)==0 && draw(&s)>0);
        int after=builds;for(int i=0;i<500;i++)CHECK(draw(&s)>0);
        CHECK(builds==after);
    }
    // no memory for ten minutes: tried a few times, then once a minute; made within a minute of the memory
    VkPipeState s=state(16);
    expect(PIPELINE,1<<30,VK_ERROR_OUT_OF_DEVICE_MEMORY,1,0);
    for(int i=0;i<36000;i++,now+=16666667)CHECK(draw(&s)<=0);
    CHECK(builds>=12 && builds<=16 && logs<40);
    refusals=0;int i=0;while(draw(&s)<=0) {CHECK(i++<3601);now+=16666667;}
    // the memory of a whole mirror: this command runs again with it, without a second's wait
    s=state(32);
    expect(PIPELINE,1,VK_ERROR_OUT_OF_DEVICE_MEMORY,1,1);
    CHECK(draw(&s)==0 && back_wanted);back_wanted=whole=0;               // vk_exec.c give_back
    CHECK(draw(&s)==0 && draw(&s)>0 && builds==2);
    // a one-shot draw refused while it waits: left out, and it runs again
    const VkPipeInfo *info;int pending;
    CHECK(!vk_pipeline_no_memory(NULL));
    s=state(64);expect(PIPELINE,1,VK_ERROR_OUT_OF_DEVICE_MEMORY,1,1);
    CHECK(!vk_pipeline_graphics_async(&s,&info,&pending,30000) && !pending);refused_here=0;
    CHECK(vk_pipeline_no_memory(info) && refused_here && back_wanted);back_wanted=whole=0;
    CHECK(vk_pipeline_graphics_async(&s,&info,&pending,30000) && builds==2);
    // what the driver does not take is broken: one try, as before
    s=state(65);expect(PIPELINE,1<<30,VK_ERROR_INITIALIZATION_FAILED,1,1);
    CHECK(draw(&s)==0);for(i=0;i<36000;i++,now+=16666667)CHECK(draw(&s)==-2);
    CHECK(builds==1 && !back_wanted);
    // dispatches, which make theirs themselves
    expect(PIPELINE,1,VK_ERROR_OUT_OF_HOST_MEMORY,0,0);
    for(i=0;i<500;i++)CHECK(dispatch(0)==-1);
    CHECK(builds==1);now+=1000000000;CHECK(dispatch(0)==-1 && builds==2 && dispatch(0)>0 && builds==2 && here==1);
    expect(PIPELINE,1,VK_ERROR_OUT_OF_DEVICE_MEMORY,1,1);
    CHECK(dispatch(1)==-1 && refused_here && back_wanted);back_wanted=whole=0;CHECK(dispatch(1)>0 && builds==2);
    expect(PIPELINE,1<<30,VK_ERROR_UNKNOWN,1,1);
    for(i=0;i<500;i++,now+=1000000000)CHECK(dispatch(2)==-2);
    CHECK(builds==1 && !back_wanted);
    expect(PIPELINE,1<<30,VK_ERROR_OUT_OF_HOST_MEMORY,1,0);              // no memory for ten minutes
    for(i=0;i<36000;i++,now+=16666667)CHECK(dispatch(3)==-1);
    CHECK(builds>=12 && builds<=16 && here==1);
    refusals=0;for(i=0;dispatch(3)<=0;i++,now+=16666667)CHECK(i<3601);
    CHECK(here==1);
}
static void memory_left(void) {
    // "no memory" for a shader the driver cannot compile, with memory left: three tries, no mirror, then it is broken
    VkPipeState bad=state(33);
    expect(PIPELINE,1<<30,VK_ERROR_OUT_OF_HOST_MEMORY,0,1);
    CHECK(draw(&bad)==0 && draw(&bad)==-1);
    for(int i=0;i<36000;i++,now+=16666667)CHECK(draw(&bad)<=0 && !back_wanted && !refused_here);
    CHECK(builds==3 && draw(&bad)==-2);
    expect(PIPELINE,1<<30,VK_ERROR_OUT_OF_DEVICE_MEMORY,0,1);
    for(int i=0;i<36000;i++,now+=16666667)CHECK(dispatch(4)<0 && !back_wanted && !refused_here);
    CHECK(builds==3 && here==1 && dispatch(4)==-2);
    CSP.off=1;                                                              // CS_PREBUILD=0: nobody else can
    expect(PIPELINE,1<<30,VK_ERROR_OUT_OF_DEVICE_MEMORY,0,1);
    for(int i=0;i<36000;i++,now+=16666667)CHECK(dispatch(5)<0 && !back_wanted);
    CHECK(builds==3 && dispatch(5)==-2);CSP.off=0;
}
static void not_asked_for(void) {
    // a known pipeline that nobody draws with: no mirror, neither with memory left nor without; the draw gets it
    for(full=0;full<2;full++) {
        VkPipeState k=state(full?35:34);
        expect(PIPELINE,2,VK_ERROR_OUT_OF_DEVICE_MEMORY,full,1);
        vk_pipeline_known(&k);run_worker();
        for(int i=0;i<600;i++,now+=1000000000)vk_pipeline_known(&k),run_worker();
        CHECK(builds==1 && !back_wanted);
        CHECK(draw(&k)==0 && builds==2 && back_wanted==full);back_wanted=whole=0;now+=(uint64_t)!full*2000000000;
        CHECK(draw(&k)==0 && draw(&k)>0 && builds==3);
    }
}
static void feedback_flags(int feedback) {
    // A known pipeline of a pass that samples its own depth, and the draw that asks for it on this card.
    expect(PIPELINE,0,VK_SUCCESS,0,0);
    VkPipeState known=state(1);known.depth_fmt=1;known.feedback=2;
    vk_pipeline_known(&known);run_worker();CHECK(builds==1);
    CHECK(flags==(feedback==VK_FEEDBACK_LAYOUT?VK_PIPELINE_CREATE_DEPTH_STENCIL_ATTACHMENT_FEEDBACK_LOOP_BIT_EXT:0u));
    known.feedback=feedback==VK_FEEDBACK_LAYOUT?2:0;                        // vk_exec_draw.c feedback_prepare
    CHECK(draw(&known)>0 && builds==1);
}
int main(int argc,char **argv) {
    CHECK(argc==3);int feedback=atoi(argv[1]),which=atoi(argv[2]);
    ctx.feedback=feedback;
    vk_pipeline_async_enable();CHECK(vk_pipeline_async_on() && ensure_init());
    if(which==0)refused();
    if(which==1)memory_left();
    if(which==2)not_asked_for();
    if(which==3)feedback_flags(feedback);
    puts("pipelines checked");return 0;
}
"""


@unittest.skipUnless(CC.is_file() and (INCLUDE / "vulkan/vulkan.h").is_file(),
                     "no C compiler or no Vulkan headers (aod_toolchain.GPU_CC, GPU_DEPS)")
class PipelineRefused(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-pipeline-refused-")
        cls.addClassCleanup(cls.tmp.cleanup)
        out = Path(cls.tmp.name)
        old = "" if "vk_pipeline_no_memory" in (ROOT / "runtime/vk.h").read_text(encoding="utf-8") else (
            "static int vk_pipeline_no_memory(const VkPipeInfo *i) {(void)i;return 0;}")
        (out / "fixture.c").write_text(FIXTURE.replace("@OLD@", old), encoding="utf-8")
        (out / "none.c").write_text("#include <stdlib.h>\n" + "".join(f"void {n}(void) {{abort();}}\n" for n in NOT_REACHED),
                                    encoding="utf-8")
        cls.exe = out / ("fixture" + aod_toolchain.EXE)
        built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wno-unused-function", "-march=x86-64-v3",
                                "-I", str(ROOT / "runtime"), "-I", str(INCLUDE), "-I", str(INCLUDE / "vma"),
                                str(out / "fixture.c"), str(out / "none.c"), "-o", str(cls.exe), *aod_toolchain.LIBM],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        if built.returncode:
            raise AssertionError(built.stdout + built.stderr)

    def check(self, feedback, which):
        run = subprocess.run([str(self.exe), str(feedback), str(which)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("pipelines checked", run.stdout)

    def test_a_pipeline_refused_for_memory_is_made_later_and_a_broken_one_is_not(self):
        self.check(2, 0)                                     # VK_FEEDBACK_LAYOUT

    def test_with_memory_left_it_is_tried_three_times_and_no_mirror_goes(self):
        self.check(2, 1)

    def test_a_known_pipeline_nobody_draws_with_takes_no_mirror(self):
        self.check(2, 2)

    def test_known_pipelines_have_the_feedback_flags_of_the_card(self):
        self.check(2, 3)
        self.check(1, 3)                                     # VK_FEEDBACK_RESTART: none


if __name__ == "__main__":
    unittest.main()
