"""CPU fixtures for a command that is refused memory and runs again (docs/AUDIT.md A-138, the review of pull request #121).

When an allocation is refused while a whole mirror holds gigabytes, the replay gives the mirror back and runs the command
once more (vk_exec.c give_back, test_mirror_give_back.py). Two things have to hold for that:

1. What runs twice must not count twice. A draw or a dispatch that was refused memory while its resources were bound is
   not recorded the first time: blending and storage writes would be applied twice. op_dispatch, op_dispatch_ind, the end
   of prepare_draw and the replay's loop are the production code, with a driver that refuses. A chunk of transient memory
   that was refused and then taken from a finished submission is no reason to run the command again.
2. A texture whose upload was put off is not a checked one. The draw bindings check a texture once per submission, and the
   second run is in the same submission: it must upload the texture then, also through a slot that remembers its check.
   A render target whose storage was not uploaded yet stays the storage's, so that a partial render keeps what it held.
3. A draw that gets no descriptor pool or no transient memory at all is left out, never the end of the game: it runs again
   with a whole mirror's memory, or takes a finished submission's, or is missing from one picture (tenth audit, finding
   4 of shaders-draws). alloc_set and scratch are the production code.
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


def maybe(text, start):
    """The function, or nothing in a source that does not have it yet."""
    return function(text, start) + "\n" if start in text else ""


HEAD = r"""
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vk.h"
#include "vk_exec.h"
#include "nvn_api.h"
#include "nvn_hmap.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
// vk_memory.c's side of it: whether an allocation of the replay was refused, and whether a whole mirror can go
static int refused_here, back_wanted, whole = 1;
VkResult vk_mem_refused(VkResult r) {if(r==VK_ERROR_OUT_OF_DEVICE_MEMORY||r==VK_ERROR_OUT_OF_HOST_MEMORY){refused_here=1;if(whole)back_wanted=1;}return r;}
int vk_mem_refused_here(void) {int was=refused_here;refused_here=0;return was;}
int vk_mem_refused_yet(void) {return refused_here;}
int vk_mem_back_wanted(void) {return back_wanted;}
"""


def left_out_source(d):
    if "static inline int left_out(" not in d:
        return "static int no_memory;\nstatic inline int left_out(VkExec *ex) {(void)ex;return vk_exec_leave_out();}\n"
    return "".join(maybe(d, name) for name in ("static void left_out_note(const char *what) {", "static inline int left_out(")
                   ).join(("static int no_memory;\n", ""))


def short_source():
    x = (ROOT / "runtime/vk_exec.c").read_text(encoding="utf-8")
    d = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    again = between(x, "        if (__builtin_expect(vk_mem_back_wanted(), 0)", "        if (split_draws >= split_n && !only_binds) maybe_split(ex);")
    return HEAD + r"""
VkExecFrame vk_exec_frame;
static _Thread_local int x_here = 1;
static int runs_again, logs;
void rt_log(const char *fmt, ...) {(void)fmt;logs++;}
void rt_fatal(const char *fmt, ...) {va_list a;va_start(a,fmt);fprintf(stderr,"the game ended: ");vfprintf(stderr,fmt,a);va_end(a);fputc('\n',stderr);exit(70);}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
static int forgotten;
void vk_exec_draw_new_cb(void) {forgotten++;}
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
""" + "\n".join(line for line in d.splitlines() if line.startswith("#define CHUNK_BYTES")) + "\n" + \
        between(d, "typedef struct { VkBuffer buf; VmaAllocation alloc; uint8_t *map;", "typedef struct {\n    VkImage image;") + \
        between(d, "typedef struct { uint64_t addr, size; } Range;", "static CbRes *cur;") + \
        between(d, "#define SPARE_POOLS 64", "// State of the command buffer being recorded") + function(d, "static void *grow(") + r"""
static CbRes res;
static CbRes *cb_res(VkExec *ex) {(void)ex;return &res;}
#define STAND_IN ((VkBuffer)(uintptr_t)0x2e20)
static VkBuffer zero_buffer(void) {return STAND_IN;}
// a submission the GPU finishes: what it used comes back when it is waited for
static int in_flight, waits;
static uint8_t memory[CHUNK_BYTES + 4096];
uint64_t vk_sync_issued(void) {return 9;}
int vk_sync_fence_wait(uint64_t v, uint64_t ns) {
    CHECK(v==9 && ns);waits++;
    if (in_flight) in_flight--, spare_pool[nspare_pool++]=(VkDescriptorPool)(uintptr_t)77,
                   spare_chunk[nspare_chunk++]=(Chunk){.buf=(VkBuffer)(uintptr_t)78,.map=memory,.size=CHUNK_BYTES};
    return 1;
}
static int refuse_pools, refuse_sets, refuse_buffers, pools, sets;
VKAPI_ATTR VkResult VKAPI_CALL vkCreateDescriptorPool(VkDevice v, const VkDescriptorPoolCreateInfo *i, const VkAllocationCallbacks *a, VkDescriptorPool *o) {
    (void)v;(void)i;(void)a;if(refuse_pools){refuse_pools--;return VK_ERROR_OUT_OF_DEVICE_MEMORY;}
    *o=(VkDescriptorPool)(uintptr_t)(100+pools++);sets=0;return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkAllocateDescriptorSets(VkDevice v, const VkDescriptorSetAllocateInfo *i, VkDescriptorSet *o) {
    (void)v;(void)i;if(refuse_sets){refuse_sets--;return VK_ERROR_OUT_OF_HOST_MEMORY;}
    if(sets>=2){sets=0;return VK_ERROR_OUT_OF_POOL_MEMORY;}
    *o=(VkDescriptorSet)(uintptr_t)(1000+sets++);return VK_SUCCESS;
}
VkResult vmaCreateBuffer(VmaAllocator a, const VkBufferCreateInfo *b, const VmaAllocationCreateInfo *i, VkBuffer *o, VmaAllocation *m, VmaAllocationInfo *f) {
    (void)a;(void)i;(void)m;if(refuse_buffers){refuse_buffers--;return VK_ERROR_OUT_OF_DEVICE_MEMORY;}
    CHECK(b->size<=sizeof memory);*o=(VkBuffer)(uintptr_t)79;f->pMappedData=memory;return VK_SUCCESS;
}
""" + maybe(x, "int vk_exec_runs_again(void) {") + maybe(x, "int vk_exec_leave_out(void) {") + left_out_source(d) + "\n".join(
        function(d, name) if name in d else "" for name in (
            "static int chunk_back(", "static uint8_t *scratch_none(", "static uint8_t *scratch(", "static VkDescriptorPool pool_back(void) {",
            "static VkDescriptorSet alloc_set(")) + r"""
enum { SET, BYTES, MANY_BYTES };
static int recorded, gave;
// what bind_resources does with them; a draw is recorded with a set and a buffer of its own or not at all
static void draw(VkExec *ex, int kind) {
    VkDescriptorSet set=VK_NULL_HANDLE;VkBuffer b=VK_NULL_HANDLE;VkDeviceSize o=0;
    if(kind==SET)set=alloc_set(ex,VK_NULL_HANDLE);
    else {uint64_t n=kind==BYTES?512:CHUNK_BYTES+256;memset(scratch(ex,n,&b,&o),0x5a,n);}
    if(left_out(ex))return;
    CHECK(kind==SET ? set!=VK_NULL_HANDLE : b!=VK_NULL_HANDLE && b!=STAND_IN);
    recorded++;
}
static int give_back(VkExec *ex) {(void)ex;int again=vk_mem_refused_here();CHECK(back_wanted);back_wanted=whole=0;gave++;
    refuse_pools=refuse_sets=refuse_buffers=0;return again;}   // there is memory now
static void walk(VkExec *ex, int kind, int n) {
    int twice=0;
    for(int h=0;h<n;) {
        runs_again=!twice;
        draw(ex,kind);
""" + again + r"""
        h++;
    }
    runs_again=0;
}
static int told;
static void run(int kind, int refused, int mirror, int flying, int want, int left) {
    VkExec *ex=calloc(1,sizeof *ex);CHECK(ex);
    whole=mirror;back_wanted=refused_here=recorded=gave=pools=sets=logs=waits=forgotten=0;nspare_pool=nspare_chunk=0;in_flight=flying;
    memset(&res,0,sizeof res);memset(&vk_exec_frame,0,sizeof vk_exec_frame);
    refuse_pools=kind==SET?refused:0;refuse_buffers=kind!=SET?refused:0;refuse_sets=0;
    walk(ex,kind,3);
    if(recorded!=want || (int)vk_exec_frame.left_memory!=left || gave!=(mirror&&refused) || (!left && logs)) {
        fprintf(stderr,"kind %d, %d refused, whole mirror %d, %d in flight: %d recorded, %d left out, %d given back, %d log lines\n",
                kind,refused,mirror,flying,recorded,(int)vk_exec_frame.left_memory,gave,logs);exit(1);
    }
    CHECK(!refused || flying || forgotten);   // what is bound is forgotten with the command
    told+=logs;
    free(ex);
}
int main(void) {
    for(int kind=SET;kind<=MANY_BYTES;kind++) {
        run(kind,0,1,0,3,0);
        run(kind,1,1,0,3,0);     // left out, given back, recorded
        run(kind,99,1,0,3,0);
        run(kind,99,0,0,0,3);    // nothing to give back: missing from the picture, and the game goes on
        run(kind,1,0,0,2,1);
    }
    run(SET,99,0,1,2,1);         // the third needs another pool, and no submission is left to take one of
    run(SET,99,0,2,3,0);
    run(BYTES,99,0,1,3,0);
    CHECK(told>=8 && told<13);   // the first eight, then fewer
    // a pool that has no memory for one more set: another pool is asked for one
    VkExec *ex=calloc(1,sizeof *ex);memset(&res,0,sizeof res);nspare_pool=sets=pools=refuse_pools=whole=0;
    CHECK(alloc_set(ex,VK_NULL_HANDLE) && pools==1);refuse_sets=1;
    CHECK(alloc_set(ex,VK_NULL_HANDLE) && pools==2 && !no_memory);
    refuse_sets=9;CHECK(!alloc_set(ex,VK_NULL_HANDLE) && no_memory);
    puts("no memory at all checks passed");
    return 0;
}
"""


def replay_source():
    x = (ROOT / "runtime/vk_exec.c").read_text(encoding="utf-8")
    d = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    again = between(x, "        if (__builtin_expect(vk_mem_back_wanted(), 0)", "        if (split_draws >= split_n && !only_binds) maybe_split(ex);")
    first = "        runs_again = !twice;\n" if "        runs_again = !twice;\n" in x else ""
    prepare = function(d, "static int prepare_draw(")
    tail = prepare[prepare.index("    bind_vertex_buffers(ex);"):]
    scratch = function(d, "static uint8_t *scratch(")
    chunk = between(scratch, "        VmaAllocationInfo info;", "        r->nchunks++;\n    }\n    *buf = c->buf;")
    return HEAD + r"""
unsigned rt_trace;
VkExecFrame vk_exec_frame;
static _Thread_local int x_here = 1;
static int runs_again;
int twin_dispatch;
enum { W_PROGRAM, W_INDIRECT };
static void warn_once(int key, const char *fmt, ...) {(void)key;(void)fmt;CHECK(0);}
void rt_fatal(const char *fmt, ...) {(void)fmt;CHECK(0);abort();}
static struct {int c0_valid[6];VkBuffer c0_buf[6];VkDeviceSize c0_off[6];} B;
static uint32_t c0_dim[3];static int c0_lay;
static int refusals, bound, recorded, crumbs, queries;
static void cb_res(VkExec *ex) {(void)ex;}
static void dummies_init(void) {}
static VkPipeline compute_ready(VkExec *ex, const GfxShader **cs, const VkPipeInfo **info) {(void)ex;*cs=NULL;*info=NULL;return (VkPipeline)(uintptr_t)1;}
int vk_temporal_dispatch(VkExec *ex, const GfxShader *cs, const VkPipeInfo *info, const int32_t g[3]) {(void)ex;(void)cs;(void)info;(void)g;return 0;}
void vk_exec_barrier(VkExec *ex) {(void)ex;}
static void bind_pipeline(VkExec *ex, VkPipelineBindPoint p, VkPipeline v) {(void)ex;(void)p;(void)v;}
static void c0_lay_set(VkExec *ex, const GfxShader *cs) {(void)ex;(void)cs;}
static void need_memory(void) {bound++;if(refusals)refusals--,vk_mem_refused(VK_ERROR_OUT_OF_DEVICE_MEMORY);}
static void bind_resources(VkExec *ex, const VkPipeInfo *info) {(void)ex;(void)info;need_memory();}
static void bind_vertex_buffers(VkExec *ex) {(void)ex;need_memory();}
int vk_crumbs_draws(void) {return 1;}
static void dispatch_crumb(VkExec *ex, const int32_t *g) {(void)ex;(void)g;crumbs++;}
static void draw_crumb(VkExec *ex, int32_t n, uint8_t after, uint32_t sampled) {(void)ex;(void)n;(void)after;(void)sampled;crumbs++;}
void vk_exec_draw_new_cb(void) {}
void rt_log(const char *fmt, ...) {(void)fmt;}
static void note_work(const VkExec *ex, int kind, uint64_t work) {(void)ex;(void)kind;(void)work;}
int vk_dump_armed, vk_mirror_on;
void vk_dump_dispatch(VkExec *ex, const GfxShader *cs, VkPipeline p, const VkPipeInfo *i, const p_dispatch *d) {(void)ex;(void)cs;(void)p;(void)i;(void)d;CHECK(0);}
void vk_dump_draw(VkExec *ex, const VkPipeState *s, VkPipeline p, const VkPipeInfo *i) {(void)ex;(void)s;(void)p;(void)i;CHECK(0);}
void vk_exec_oq_draw(VkExec *ex) {(void)ex;queries++;}
static int indirect_batch_on(void) {return 0;}
static int pipeline_storage_writes(const VkPipeInfo *i) {(void)i;return 0;}
int vk_mem_resolve(uint64_t addr, uint64_t size, VkMemSpan *out) {(void)size;*out=(VkMemSpan){.buffer=(VkBuffer)(uintptr_t)addr};return 1;}
void vk_mem_use(VkMemSpan *sp) {(void)sp;}
void vk_mem_count(int cls, int use, uint64_t n) {(void)cls;(void)use;(void)n;}
void vk_mem_bound_note(void *p, uint64_t o, uint64_t n) {(void)p;(void)o;(void)n;}
void rc_vkCmdDispatch(VkCommandBuffer cb, uint32_t a, uint32_t b, uint32_t c) {(void)cb;CHECK(a==1&&b==2&&c==3);recorded++;}
void rc_vkCmdDispatchIndirect(VkCommandBuffer cb, VkBuffer b, VkDeviceSize o) {(void)cb;(void)b;(void)o;recorded++;}
void rc_vkCmdCopyBuffer(VkCommandBuffer cb, VkBuffer a, VkBuffer b, uint32_t n, const VkBufferCopy *r) {(void)cb;(void)a;(void)b;(void)n;(void)r;}
""" + maybe(x, "int vk_exec_runs_again(void) {") + maybe(x, "int vk_exec_leave_out(void) {") + \
        left_out_source(d) + function(d, "static void op_dispatch(VkExec *ex") + "\n" + function(d, "static void op_dispatch_ind(") + r"""
static int draw_end(VkExec *ex, int32_t count) {
    VkPipeState s;memset(&s,0,sizeof s);
    VkPipeline p = (VkPipeline)(uintptr_t)1;const VkPipeInfo *info = NULL;const GfxShader *fs = NULL;uint8_t crumb_after = 0;
    (void)p;(void)info;
""" + tail + r"""
static void op_draw(VkExec *ex) {if (!draw_end(ex, 3)) return;recorded++;}   // blending: what is recorded twice is seen twice
// transient memory: refused, and one of a finished submission found
typedef struct { VkBuffer buf; VmaAllocation alloc; uint8_t *map; uint64_t size, used; } Chunk;
static int chunk_refused;
static int chunk_back(Chunk *c, uint64_t n) {(void)n;c->used=0;return 1;}
VkResult vmaCreateBuffer(VmaAllocator a, const VkBufferCreateInfo *b, const VmaAllocationCreateInfo *i, VkBuffer *o, VmaAllocation *m, VmaAllocationInfo *f) {
    (void)a;(void)b;(void)i;(void)o;(void)m;f->pMappedData=NULL;return chunk_refused ? VK_ERROR_OUT_OF_DEVICE_MEMORY : VK_SUCCESS;
}
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
static uint8_t *scratch_none(uint64_t size, VkBuffer *buf, VkDeviceSize *off) {(void)size;(void)buf;(void)off;CHECK(0);return NULL;}
static uint8_t *new_chunk(void) {
    Chunk one = {0}, *c = &one;uint64_t n = 1 << 20, size = n;
    VkBuffer buffer, *buf = &buffer;VkDeviceSize offset, *off = &offset;(void)size;(void)buf;(void)off;
    VkBufferCreateInfo bi = {0};VmaAllocationCreateInfo ai = {0};
""" + chunk + r"""
    return c->map;
}
// the replay's loop
enum { DISPATCH, DISPATCH_IND, DRAW, DRAW_CHUNK, TEXTURE_THEN_CHUNK };
static int gave;
static int give_back(VkExec *ex) {(void)ex;int again=vk_mem_refused_here();CHECK(back_wanted);back_wanted=whole=0;gave++;return again;}
static void walk(VkExec *ex, const int *op, int n) {
    int twice = 0;
    for (const int *h = op; h < op + n;) {
""" + first + r"""        p_dispatch d = {.x=1,.y=2,.z=3};p_dispatch_ind i = {.ind=16};
        switch (*h) {
        case DISPATCH: op_dispatch(ex,&d);break;
        case DISPATCH_IND: op_dispatch_ind(ex,&i);break;
        case DRAW: op_draw(ex);break;
        case DRAW_CHUNK: op_draw(ex);chunk_refused=1;new_chunk();chunk_refused=0;break;   // an index buffer after prepare_draw
        case TEXTURE_THEN_CHUNK: need_memory();chunk_refused=1;new_chunk();chunk_refused=0;
            if(!refused_here)recorded++;break;
        }
""" + again + r"""
        h++;
    }
    runs_again = 0;
}
static void run(int op, int refuse, int mirror, int want, int want_gave) {
    VkExec *ex = calloc(1, sizeof *ex);prog_t *prog = calloc(1, sizeof *prog);CHECK(ex && prog);
    ex->prog = prog;
    whole=mirror;back_wanted=refused_here=0;refusals=refuse;recorded=crumbs=queries=gave=0;
    int ops[3] = {op, op, op};
    walk(ex, ops, 3);
    if (recorded!=want || gave!=want_gave) {
        fprintf(stderr,"op %d, %d refused, whole mirror %d: recorded %d times, not %d; %d given back\n",op,refuse,mirror,recorded,want,gave);
        exit(1);
    }
    CHECK(op > DRAW || crumbs==want);
    free(prog);free(ex);
}
int main(void) {
    for (int op = DISPATCH; op <= DRAW; op++) {
        run(op, 0, 1, 3, 0);
        run(op, 1, 1, 3, 1);   // the first is left out once and recorded once
        run(op, 2, 1, 3, 1);   // refused again on its second run: recorded as it is, never left out for good
        run(op, 1, 0, 3, 0);   // nothing to give back: as before
    }
    run(DRAW_CHUNK, 0, 1, 3, 1);
    // refused before the chunk was found: it runs again, and the chunk does not hide that
    run(TEXTURE_THEN_CHUNK, 1, 1, 3, 1);
    puts("refused command checks passed");
    return 0;
}
"""


def texture_source():
    t = (ROOT / "runtime/vk_texture.c").read_text(encoding="utf-8")
    written = function(t, "void vk_texture_gpu_written(")
    return HEAD + r"""
#include "gfx.h"
#include "nvn_tex.h"
#include "tex.h"
""" + between(t, "typedef struct {\n    uint64_t addr;\n    nvn_texdesc d;", "static PlatRMutex tex_lock;") + r"""
static uint32_t submit_epoch = 1, tex_gen = 1, slots_gen = 1;
static uint64_t n_checks, gpu_writes;
#define MADE(e) """ + ("(e)->owed = 0" if "e->owed = 0" in t else "(void)0") + "\n" + between(t, "#define AGEN_N 4096", "static volatile int32_t tex_ready;") + r"""
static Tex tex;
static TexName name;
static DescSlot slot = {.kind = DESC_TEXTURE};
static DescSlot *descriptor_slot(const dpool_ref *pool, int id, uint32_t limit, int create) {(void)pool;(void)id;(void)limit;(void)create;return &slot;}
static Tex *slot_resolve(TexSlot *s, view_t *v, int *hv) {(void)s;memset(v,0,sizeof *v);*hv=0;return &tex;}
static Tex *entry_of(const tex_t *t) {(void)t;return &tex;}
static int prompts_stale(const Tex *e) {(void)e;return 0;}
static int upload_rows(Tex *e,uint32_t since) {(void)e;(void)since;return 0;}   // what it does when it cannot: the whole upload
static uint32_t page_gen = 5, gen_now = 5;   // the storage was written at page_gen
int vk_mem_changed(uint64_t a, uint64_t n, uint32_t since, uint32_t *now) {(void)a;(void)n;*now=++gen_now;return page_gen>since;}
int vk_mem_changed_snap(uint64_t a, uint64_t n, uint32_t since, uint32_t ep, uint32_t *now) {(void)a;(void)n;(void)ep;*now=gen_now;return page_gen>since;}
// The end of upload() that has no staging memory is production code; the copy itself is a counter.
static int refuse, uploads, runs_again = 1;
int vk_exec_runs_again(void) {return runs_again;}
uint64_t vk_exec_recording_fence(void) {return 7;}
static void vk_upload_end_(void) {}
#define vk_upload_end vk_upload_end_
static int upload(Tex *e) {
    void *ar = NULL, *rg = NULL;uint8_t *stg = refuse ? NULL : (uint8_t *)&uploads;
    if (refuse) refuse--, vk_mem_refused(VK_ERROR_OUT_OF_DEVICE_MEMORY);
""" + between(t, "    if (!stg && vk_exec_", "    if (!stg) stg = vk_staging(").replace("return;", "return 0;") + r"""
    uploads++;e->uploaded=1;MADE(e);
    return 1;
}
static void lock(void) {}
static void unlock(void) {}
void vk_exec_frame_written(const tex_t *t) {(void)t;}
static int storage_rewritten(const Tex *e, uint32_t since, uint32_t *now) {(void)e;(void)since;*now=gen_now;return 0;}
enum { SNAP_MAX = 4096 };
static int wb_exact, small_pending;static uint64_t wb_limit;
static int fills_no_page(const Tex *e) {(void)e;return 0;}
static void wb_cfg_init(void) {}
static void own_add(Tex *e) {(void)e;}
int cfg_bool(const char *k) {(void)k;return 0;}
void rt_fatal(const char *fmt, ...) {(void)fmt;CHECK(0);abort();}
static void log_limited(volatile int32_t *n, const char *fmt, ...) {(void)n;(void)fmt;}
""" + "\n".join((function(t, "static int gpu_keeps(Tex *e) {"), function(t, "static int make_fresh(Tex *e) {" if "static int make_fresh(Tex *e) {" in t else "static void make_fresh(Tex *e) {"),
                  function(t, "static int make_fresh_snap(Tex *e) {" if "static int make_fresh_snap(Tex *e) {" in t else "static void make_fresh_snap(Tex *e) {"),
                  function(t, "const VkTexImage *vk_texture_by_id_locked("), written)) + r"""
static void fresh(void) {   // a new entry over storage the game wrote
    memset(&tex,0,sizeof tex);memset(&name,0,sizeof name);slot.u.tex=&name;
    tex.pub.mirrored=1;tex.pub.addr=tex.key.addr=0x10000;tex.t.L.size=0x2000;name.s.t.mem=(void *)(uintptr_t)0x10000;
    submit_epoch++;uploads=0;whole=1;back_wanted=refused_here=0;
}
static void given_back(void) {back_wanted=whole=0;vk_mem_refused_here();}
int main(void) {
    dpool_ref pool;memset(&pool,0,sizeof pool);view_t v;int hv;
    tex_t t;memset(&t,0,sizeof t);t.mem=(void *)(uintptr_t)0x10000;
    // bound by a draw: one upload per submission at most
    fresh();
    for (int i=0;i<3;i++) CHECK(vk_texture_by_id_locked(&pool,1,&v,&hv)==&tex.pub);
    CHECK(uploads==1);
    // first use refused: the second run, in the same submission, uploads it, once
    fresh();refuse=1;
    uint32_t seen=slots_gen;
    vk_texture_by_id_locked(&pool,1,&v,&hv);
    CHECK(!uploads && refused_here && back_wanted);
    CHECK(slots_gen!=seen);   // a draw's own memory of this slot (tex_info_lookup) is out of date
    given_back();
    vk_texture_by_id_locked(&pool,1,&v,&hv);CHECK(uploads==1 && tex.uploaded);
    vk_texture_by_id_locked(&pool,1,&v,&hv);CHECK(uploads==1);
    // uploaded before and written since: the same
    fresh();tex.uploaded=1;tex.wgen=page_gen-1;refuse=1;
    vk_texture_by_id_locked(&pool,1,&v,&hv);CHECK(!uploads);
    given_back();
    vk_texture_by_id_locked(&pool,1,&v,&hv);CHECK(uploads==1);
    // a render target: not the GPU's before its storage is in the image, and then for good
    fresh();refuse=1;
    vk_texture_gpu_written(&t);CHECK(!uploads && !tex.pub.gpu_owned);
    given_back();
    vk_texture_gpu_written(&t);CHECK(uploads==1 && tex.pub.gpu_owned && tex.gpu_dirty);
    // its storage written since it was uploaded, and that upload put off when the command looked the target up: nothing
    // was drawn into it, and the command's second run gets the bytes
    fresh();tex.uploaded=1;tex.wgen=page_gen-1;refuse=2;
    vk_texture_by_id_locked(&pool,1,&v,&hv);vk_texture_gpu_written(&t);
    CHECK(!uploads && !tex.pub.gpu_owned);
    given_back();
    vk_texture_by_id_locked(&pool,1,&v,&hv);vk_texture_gpu_written(&t);
    CHECK(uploads==1 && tex.pub.gpu_owned);
    // one that was uploaded before stays a render target: the passes before this one drew into it
    fresh();tex.uploaded=1;tex.wgen=page_gen-1;refuse=1;
    vk_texture_gpu_written(&t);CHECK(tex.pub.gpu_owned);
    puts("put-off upload checks passed");
    return 0;
}
"""


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class RefusedCommandTests(unittest.TestCase):
    def build_and_run(self, text, expected):
        with tempfile.TemporaryDirectory(prefix="hwaoi-refused-command-") as folder:
            path = Path(folder) / "fixture.c"
            path.write_text(text, encoding="utf-8")
            for opt in ("-O0", "-O2"):
                with self.subTest(opt=opt):
                    executable = Path(folder) / f"fixture{opt}.exe"
                    compiled = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                               "-Wno-unused-variable", "-Wno-unused-parameter", "-Wno-unused-but-set-variable",
                                               "-I", str(ROOT / "runtime"), "-I", str(DEPS), "-I", str(DEPS / "vma"),
                                               str(path), "-o", str(executable), *aod_toolchain.LIBM],
                                              capture_output=True, text=True)
                    self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
                    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn(expected, run.stdout)

    def test_a_refused_draw_or_dispatch_is_recorded_once(self):
        self.build_and_run(replay_source(), "refused command checks passed")

    def test_a_draw_without_a_pool_or_transient_memory_is_left_out(self):
        self.build_and_run(short_source(), "no memory at all checks passed")

    def test_a_put_off_upload_is_made_by_the_second_run(self):
        self.build_and_run(texture_source(), "put-off upload checks passed")


if __name__ == "__main__":
    unittest.main()
