"""Exercise descriptor-table switches through actual replay cache functions.

The original providers return inert image/sampler tokens and fixed registration
generations. No Vulkan loader or GPU is linked. JSON/shader compilation, registry
storage, view creation and pipeline range discovery are outside this CPU seam.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess

from nvn2_compute_c0_test import function

ROOT = Path(__file__).resolve().parents[1]


def source():
    draw = (ROOT / 'runtime/vk_exec_draw.c').read_text()
    replay = (ROOT / 'runtime/vk_exec.c').read_text()
    prelude = r'''
#include <stdarg.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vk_exec.h"
#include "memx.h"
#include "vk_temporal.h"
int vk_memx_mode = 1;   // the inline compares and copies (TOTK_MEMX=1)
void vk_memx_bad(const char *file, int line, size_t n) { (void)file; (void)line; (void)n; abort(); }
#define NVN_STAGE_VS 0
#define NVN_STAGE_FS 1
#define NVN_STAGE_GS 2
#define NVN_STAGE_CS 5
#define TD_N 8192
#define RS_PTRS 4
static struct { unsigned ac_miss, fm_miss, td_miss; } BS;
static int g_tjit;   // no upscaling: no draw takes the LOD bias
static int samples_with_bias(const GfxShaderRes *r) { (void)r; return 0; }
float vk_temporal_lod_bias(void) { return 0; }
static uint64_t bind_gen=1;
static uint32_t c0_binst;
static uint8_t geometry_input;
static uint64_t map_generation=1, submissions;   // the pools' map; vk_mem_gen counts submissions too
static uint32_t epoch=1, slots_generation=7;
static int check_changes;   // the storage check of a submission changes what the slot resolves to
static unsigned remapped, lookup_count, full_count, locked;
static unsigned checks, failures;
#define CHECK(c,message) do { checks++; if (!(c)) { failures++; fprintf(stderr,"FAIL: %s\n",message); } } while (0)
#define HANDLE ((UINT64_C(257)<<20)|UINT64_C(257))
static const dpool_ref table_a={UINT64_C(0x10000000),259,0};
static const dpool_ref table_b={UINT64_C(0x20000000),259,0};
static const dpool_ref sampler_a={UINT64_C(0x30000000),259,0};
static const dpool_ref sampler_b={UINT64_C(0x40000000),259,0};
static int view_failed, refuse_view;   // the driver has no memory for a view: a stand-in is bound
static int renamed;                 // the handles' slot is another one with the same texture and view
static const VkTexImage images[]={
    {.image=(VkImage)(uintptr_t)101,.view_type=VK_IMAGE_VIEW_TYPE_1D,.levels=1,.layers=1,.samples=1},
    {.image=(VkImage)(uintptr_t)202,.view_type=VK_IMAGE_VIEW_TYPE_2D,.levels=1,.layers=1,.samples=1}
};
static const GfxShaderRes resource={.slot=0,.type=GFX_TEX_2D};
void rt_fatal(const char *fmt,...) { (void)fmt; abort(); }
uint64_t vk_mem_gen(void) { return map_generation+submissions; }
uint64_t vk_mem_pool_gen(void) { return map_generation; }
uint64_t vk_usnap_gen(void) { return 1; }
uint32_t vk_texture_slots_gen(void) { return slots_generation; }
uint32_t vk_texture_epoch(void) { return epoch; }
uint32_t vk_sampler_gen(void) { return 9; }
void vk_texture_lock(void) { if (locked++) abort(); }
void vk_texture_unlock(void) { if (!locked--) abort(); }
uint64_t vk_texture_slot_token(const dpool_ref *pool,int id) {
    if ((id!=257 && id!=258) || id>=(int)pool->count) return 0;
    if (id==258) id=257;            // slot 258 holds what slot 257 holds
    return (pool->addr+32u*(unsigned)id)^map_generation^(uint64_t)slots_generation<<40;
}
const VkTexImage *vk_texture_by_id_locked(const dpool_ref *pool,int id,view_t *view,int *has_view) {
    if (!locked) abort();
    lookup_count++;
    if (view) memset(view,0,sizeof *view);
    if (has_view) *has_view=0;
    if ((id!=257 && id!=258) || id>=(int)pool->count) return NULL;
    if (check_changes) check_changes=0, remapped=1, slots_generation++;
    if (pool->addr==table_a.addr) return &images[remapped];
    if (pool->addr==table_b.addr) return &images[1];
    return NULL;
}
static VkSampler sample_token(const dpool_ref *pool) {
    if (pool->count<=257) return VK_NULL_HANDLE;
    if (pool->addr==sampler_a.addr) return (VkSampler)(uintptr_t)(remapped?505:303);
    if (pool->addr==sampler_b.addr) return (VkSampler)(uintptr_t)404;
    return VK_NULL_HANDLE;
}
static uint8_t buffer_type(const dpool_ref *pool,uint64_t h) { (void)pool; (void)h; return 0; } // no buffer textures
int vk_pipeline_tex_type(int target) { (void)target; abort(); } // No view target overrides.
void vk_pipeline_answers(const VkPipeState *s,GfxShaderAnswers *vs,GfxShaderAnswers *fs) {
    (void)s; (void)vs; (void)fs;
}
int gfx_shader_resources(const GfxShader *s,int kind,const GfxShaderRes **out) {
    if (s!=(const GfxShader *)&resource || kind!=GFX_RES_TEX) abort();
    *out=&resource; return 1;
}
int gfx_shader_stage(const GfxShader *s) {
    if (s!=(const GfxShader *)&resource) abort();
    return GFX_STAGE_FS;   // this original provider represents one fragment texture binding
}
static int shader_memo_on(void) { return 1; }
static int td_mode(void) { return 1; }
// Full descriptor construction is a bounded provider: this test checks whether
// the production TD lookup reuses or rebuilds it for the active tables.
static void tex_info_full(VkExec *ex,const GfxShaderRes *r,uint64_t h,int storage,int separate,
                          VkDescriptorImageInfo *out,VkImage *image) {
    (void)r;
    if (storage || separate) abort();
    const VkTexImage *img=vk_texture_by_id_locked(&ex->tex_pool,(int)(h&0xfffff),NULL,NULL);
    *image=img?img->image:VK_NULL_HANDLE;
    *out=(VkDescriptorImageInfo){sample_token(&ex->samp_pool),(VkImageView)*image,VK_IMAGE_LAYOUT_GENERAL};
    if (refuse_view) refuse_view=0, view_failed=1, out->imageView=(VkImageView)(uintptr_t)999;
    full_count++;
}
static void support_in(const VkExec *ex,float in[3]) { (void)ex; (void)in; abort(); }
static uint64_t ubo_ptr(const VkExec *ex,int st,const GfxShaderRes *r) { (void)ex; (void)st; (void)r; abort(); }
'''
    serial = next(line for line in draw.splitlines() if line.startswith('static uint64_t descriptor_serial'))
    sub = function(draw, 'typedef struct { VkImage image; uint32_t l0,') + ' SubRange;\n'
    tt_start = draw.index('#define TT_N ')
    tt_end = 'static TokenEnt TT[TT_N];\n'
    tt = draw[tt_start:draw.index(tt_end, tt_start) + len(tt_end)]
    td_start = draw.index('#define TD_N ')
    td_begin = draw.index('typedef struct {', td_start)
    td = draw[td_begin:draw.index('static TexDescEnt TD[TD_N];', td_begin) + len('static TexDescEnt TD[TD_N];')]
    memo_end = draw.index('} MemoKey;')
    memo = draw[draw.rfind('typedef struct {', 0, memo_end):memo_end + len('} MemoKey;')]
    sm = function(draw, 'static struct { int on, valid, has_fs') + ' SM = {.on=-1};\n'
    range_types = '\n'.join(function(draw, prefix) + suffix for prefix, suffix in (
        ('typedef struct { uint32_t off, len;', ' RsRange;'),
        ('typedef struct { int st; const GfxShaderRes *res;', ' RsPtr;'),
        ('typedef struct { uint32_t n, bytes; uint8_t sup, c0, ok, np;', ' RsList;')))
    # Only the fields consumed by bind_sig are needed; pipeline range discovery
    # supplies one original fragment texture handle range, without a GPU pipeline.
    adapters = r'''
static struct {
    uint64_t h[32],gen;
    uint32_t hn;
    const VkPipeInfo *info;
    int on;
    uint8_t body[16];
} RS;
static const RsList *rs_list(const VkExec *ex,const VkPipeInfo *info) {
    (void)ex; (void)info;
    static RsList *list;
    if (!list) {
        list=calloc(1,sizeof *list+sizeof *list->r);
        if (!list) abort();
        list->ok=1; list->n=1; list->bytes=8;
        list->r[0]=(RsRange){offsetof(VkExec,tex[NVN_STAGE_FS][0]),8};
    }
    return list;
}
'''
    pieces = [function(draw, prefix) for prefix in (
        'static int nvn_stage_of(', 'static int gfx_type_of(', 'static uint64_t token_of(', 'static uint32_t token_hash(',
        'static TokenEnt *token_ent(',
        'static uint8_t type_of_handle(', 'static uint8_t type_kept(', 'static int slot_checked(', 'static int in_fbl(', 'static SubRange sub_of(',
        'static uint32_t attached_as(', 'static void descriptor_state(VkExec *ex) {', 'static void answers_for(',
        'static SubRange sampled_sub(', 'static uint32_t feedback_scan(', 'static TexDescEnt *td_place(', 'static int td_holds(',
        'static VkImageLayout td_layout(', 'static int tex_info_kept(', 'static void tex_info_lookup(',
        'static void memo_key(', 'static int memo_match(', 'static int bind_sig(')]
    # These are the exact production replay cases, not a replacement pool setter.
    cases = '\n'.join(line for line in replay.splitlines()
                      if line.strip().startswith(('case OP_SET_TEX_POOL:', 'case OP_SET_SAMP_POOL:')))
    selection = 'static void select_pool(VkExec *ex,int op,const p_set_pool *a) {\n switch(op) {\n' + cases + '\n default: abort();\n }\n}\n'
    tests = r'''
static void select_table(VkExec *ex,int op,dpool_ref pool) {
    p_set_pool payload={pool};
    select_pool(ex,op,&payload);
    payload.pool=(dpool_ref){0};
}
static uint64_t handle_now(void) { return HANDLE+(uint64_t)renamed; }
static void expect(VkExec *ex,unsigned type,unsigned image,unsigned sampler,unsigned feedback) {
    GfxShaderAnswers answers;
    answers_for(ex,NVN_STAGE_FS,NULL,1,&answers);
    CHECK(answers.tex_type[0]==type && answers.img_type[0]==type,"unchanged handles select active-table texture/image types");
    CHECK(!answers.tex_type[1] && !answers.img_type[1],"unqueried slots remain zero");
    VkDescriptorImageInfo out;
    vk_texture_lock();
    tex_info_lookup(ex,&resource,handle_now(),0,0,&out);
    vk_texture_unlock();
    CHECK((uintptr_t)out.imageView==image && (uintptr_t)out.sampler==sampler &&
          out.imageLayout==VK_IMAGE_LAYOUT_GENERAL,"sampled descriptor uses active texture and sampler tables");
    // Once looked up, the descriptor is there without the texture lock (tex_info_kept), and the same.
    VkDescriptorImageInfo kept={0};
    int has=tex_info_kept(ex,&resource,handle_now(),0,&kept);
    CHECK(has==(vk_texture_slot_token(&ex->tex_pool,257)!=0),"the kept descriptor needs no lock");
    CHECK(!has || (kept.imageView==out.imageView && kept.sampler==out.sampler && kept.imageLayout==out.imageLayout),
          "the kept descriptor is the looked up one");
    CHECK(feedback_scan(ex,(const GfxShader *)&resource)==feedback,"feedback resolves the active image's attachment");
}
int main(void) {
    VkExec ex={0}; prog_t prog={.serial=17}; VkPipeInfo info={0};
    ex.prog=&prog; ex.tex[NVN_STAGE_FS][0]=HANDLE; ex.img[NVN_STAGE_FS][0]=HANDLE;
    ex.pass_ncolor=2;
    ex.color[0]=(VkExecTarget){.image=images[0].image,.layers=1};
    ex.color[1]=(VkExecTarget){.image=images[1].image,.layers=1};
    select_table(&ex,OP_SET_TEX_POOL,table_a);
    select_table(&ex,OP_SET_SAMP_POOL,sampler_a);
    CHECK(ex.tex_pool.addr==table_a.addr && ex.samp_pool.addr==sampler_a.addr,"replay owns table snapshots by value");
    expect(&ex,GFX_TEX_1D,101,303,1);
    GfxShaderAnswers vertex;
    ex.tex[NVN_STAGE_VS][0]=HANDLE; ex.img[NVN_STAGE_VS][0]=HANDLE;
    answers_for(&ex,NVN_STAGE_VS,NULL,1,&vertex);
    CHECK(vertex.tex_type[0]==GFX_TEX_1D && vertex.img_type[0]==GFX_TEX_1D,"vertex stage warms its independent texture-type cache");
    unsigned lookups=lookup_count,builds=full_count;
    expect(&ex,GFX_TEX_1D,101,303,1);
    CHECK(lookup_count==lookups && full_count==builds,"unchanged tables reuse AC, TD and feedback memos");
    CHECK(!bind_sig(&ex,&info) && bind_sig(&ex,&info),"graphics signature warms then reuses unchanged inputs");
    memo_key(&ex,7,&SM.k); SM.valid=1;
    CHECK(memo_match(&ex,7,&SM.k),"shader memo reuses unchanged table state");

    select_table(&ex,OP_SET_TEX_POOL,table_b);
    CHECK(!memo_match(&ex,7,&SM.k),"table B invalidates shader memo despite unchanged numeric handles");
    CHECK(!bind_sig(&ex,&info) && bind_sig(&ex,&info),"table B rebuilds graphics bindings once");
    expect(&ex,GFX_TEX_2D,202,303,2);
    answers_for(&ex,NVN_STAGE_VS,NULL,1,&vertex);
    CHECK(vertex.tex_type[0]==GFX_TEX_2D && vertex.img_type[0]==GFX_TEX_2D,"table B also refreshes the previously warmed vertex cache");
    memo_key(&ex,7,&SM.k); SM.valid=1;
    select_table(&ex,OP_SET_TEX_POOL,table_a);
    CHECK(!memo_match(&ex,7,&SM.k),"return to table A cannot reuse table B shader memo");
    CHECK(!bind_sig(&ex,&info),"return to table A changes graphics signature");
    expect(&ex,GFX_TEX_1D,101,303,1);

    memo_key(&ex,7,&SM.k); SM.valid=1;
    select_table(&ex,OP_SET_SAMP_POOL,sampler_b);
    CHECK(!memo_match(&ex,7,&SM.k),"sampler table switch invalidates combined-descriptor shader memo");
    CHECK(!bind_sig(&ex,&info),"sampler table switch changes graphics signature");
    expect(&ex,GFX_TEX_1D,101,404,1);
    select_table(&ex,OP_SET_SAMP_POOL,sampler_a);
    expect(&ex,GFX_TEX_1D,101,303,1);

    memo_key(&ex,7,&SM.k); SM.valid=1;
    dpool_ref short_table=table_a; short_table.count=257;
    select_table(&ex,OP_SET_TEX_POOL,short_table);
    CHECK(!memo_match(&ex,7,&SM.k),"table count change invalidates shader memo at the same address");
    CHECK(!bind_sig(&ex,&info),"table count change alters graphics signature");
    expect(&ex,0,0,303,0);
    select_table(&ex,OP_SET_TEX_POOL,table_a);
    expect(&ex,GFX_TEX_1D,101,303,1);

    memo_key(&ex,7,&SM.k); SM.valid=1;
    CHECK(!bind_sig(&ex,&info) && bind_sig(&ex,&info),"sampler A warms graphics signature before remapping");
    remapped=1; map_generation++;
    CHECK(!memo_match(&ex,7,&SM.k),"same table addresses with new backing invalidate shader memo");
    CHECK(!bind_sig(&ex,&info),"mapping generation changes graphics signature");
    expect(&ex,GFX_TEX_2D,202,505,2);
    lookups=lookup_count; builds=full_count;
    expect(&ex,GFX_TEX_2D,202,505,2);
    CHECK(lookup_count==lookups && full_count==builds,"remapped tables can warm caches again");
    CHECK(ex.tex[NVN_STAGE_FS][0]==HANDLE && ex.img[NVN_STAGE_FS][0]==HANDLE &&
          vk_texture_slots_gen()==7 && vk_sampler_gen()==9,"handles and registration generations stayed unchanged");

    // A new submission: the buffers' mirrors count as new (vk_mem_gen), the descriptors' bytes do not. Only the storage
    // check of the slot's texture is due, once.
    memo_key(&ex,7,&SM.k); SM.valid=1;
    ex.pass_serial++; submissions++; epoch++;
    lookups=lookup_count; builds=full_count;
    VkDescriptorImageInfo unchecked;
    CHECK(!tex_info_kept(&ex,&resource,HANDLE,0,&unchecked),"a new submission's storage check is not left out");
    CHECK(memo_match(&ex,7,&SM.k),"a new submission keeps the shader memo");
    expect(&ex,GFX_TEX_2D,202,505,2);
    CHECK(full_count==builds && lookup_count==lookups+1,"a new submission keeps the descriptor and checks its storage once");
    expect(&ex,GFX_TEX_2D,202,505,2);
    CHECK(full_count==builds && lookup_count==lookups+1,"the storage check is made once a submission");
    // That check can end what the slot resolved to (an upload put off, a texture dropped): the descriptor is built again.
    remapped=0; slots_generation++;
    expect(&ex,GFX_TEX_1D,101,303,1);
    submissions++; epoch++; check_changes=1;
    vk_texture_lock();
    VkDescriptorImageInfo checked;
    tex_info_lookup(&ex,&resource,HANDLE,0,0,&checked);
    vk_texture_unlock();
    CHECK(!check_changes && (uintptr_t)checked.imageView==202,"a storage check that changed the slot rebuilds the descriptor");
    // The game's ring: the same texture and view registered in another slot, bound through a new handle. All that was kept
    // of it is found.
    expect(&ex,GFX_TEX_2D,202,505,2);
    renamed=1; ex.tex[NVN_STAGE_FS][0]=handle_now(); ex.img[NVN_STAGE_FS][0]=handle_now(); ex.tex_serial++;
    lookups=lookup_count; builds=full_count;
    expect(&ex,GFX_TEX_2D,202,505,2);
    CHECK(lookup_count==lookups && full_count==builds,"the same texture in a new slot needs no lookup");
    // A view the driver refused is asked for again at the next draw: the stand-in is not kept.
    map_generation++; refuse_view=1;
    for (int i=0;i<2;i++) {
        VkDescriptorImageInfo got; vk_texture_lock();
        tex_info_lookup(&ex,&resource,handle_now(),0,0,&got); vk_texture_unlock();
        CHECK((uintptr_t)got.imageView==(i?202u:999u),"a refused view's stand-in lasts one draw");
    }
    CHECK(!locked,"texture lock balanced");
    printf("descriptor pool caches: %u checks, %u failures\n",checks,failures);
    return failures!=0;
}
'''
    return '\n'.join((prelude, serial, sub, tt, td, memo, sm, range_types, adapters,
                      'static void descriptor_state(VkExec *ex);', *pieces, selection, tests))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=os.environ.get('CC') or shutil.which('clang') or shutil.which('gcc'))
    parser.add_argument('--deps', type=Path, required=True, help='runtime dependency root with include/vulkan and include/vma')
    args = parser.parse_args()
    if not args.cc:
        parser.error('pass --cc with a C compiler')
    out = ROOT / 'build/test/descriptor-pool-cache'
    out.mkdir(parents=True, exist_ok=True)
    src = out / 'cache.c'
    src.write_text(source())
    failed = 0
    for opt in ('-O0', '-O2'):
        exe = out / ('cache' + opt + ('.exe' if os.name == 'nt' else ''))
        command = [args.cc, opt, '-Wall', '-Wextra', '-Werror', '-I', str(ROOT / 'runtime'),
                   '-I', str(args.deps / 'include'), '-I', str(args.deps / 'include/vma'), str(src), '-o', str(exe)]
        run = subprocess.run(command, capture_output=True, text=True)
        (out / (opt + '-compile.log')).write_text(run.stdout + run.stderr)
        if run.returncode:
            print(run.stdout + run.stderr)
            return run.returncode
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        (out / (opt + '-run.log')).write_text(run.stdout + run.stderr)
        print(opt, run.stdout + run.stderr)
        failed |= run.returncode
    return failed


if __name__ == '__main__':
    raise SystemExit(main())
