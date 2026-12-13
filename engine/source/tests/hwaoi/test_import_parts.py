"""CPU fixture for a pool imported in parts (GitHub #94, vk_memory.c).

On a GTX 1070 Ti with driver 580.88 the device was lost at the first copy of the game's 4.6 GiB pool into its mirror,
and on a GTX 1060 the GPU wrote to an invalid address before its first draw: the pool was one host import larger than
the device's largest allocation (maxMemoryAllocationSize, 4 GiB less 2 MiB on NVIDIA's drivers up to 590), which those
drivers have been seen to keep only modulo 4 GiB. Such a pool is now imported in parts of at most that size that overlap
by half, or by 256 MiB where the halves take too much of the PC's memory (RecompLauncher 171357, an RX 9070 GRE with 16 GB:
7,727 MiB counted for a pool of 4,655, and the last part refused). The production functions import_total, import_layout, import_part, import_part_end, import_span, on_mirror and copy_parts
run here on a stand-in pool record: no GPU or game is needed. Checked: the layout of the game's pools (4655 and 5306 MiB)
at NVIDIA's and AMD's limits and at smaller ones, with both overlaps (every part within the limit, aligned, the last one
ending at the pool's end) and what they count for; an access of up to half a part, or up to the small overlap, anywhere,
lies in the part import_part picks; a span on any part maps back to its offset
in the pool and onto the mirror; copies between the parts and the mirror cover every byte asked for exactly once, from
or to the part that holds it.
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


def source():
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    names = ("static uint32_t import_layout(", "static uint64_t import_total(", "static uint32_t import_part(", "static uint64_t import_part_end(",
             "static int import_span(", "static void on_mirror(", "static int copy_parts(")
    code = "\n".join(function(m, n) for n in names)
    code = "\n".join(line for line in m.splitlines() if line.startswith(("#define IMPORT_OVERLAP ", "#define IMPORT_LEAVES "))) + "\n" + code
    return r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>
#define CHECK(x) do{if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
typedef struct {VkBuffer buffer;VkDeviceSize offset,avail;void *alloc;VkDeviceSize alloc_offset;int cls;void *pool;
                VkDeviceSize want;} VkMemSpan;   // vk.h's fields, without VMA
typedef struct {uint64_t import_lo,import_hi;VkBuffer buf,mbuf;uint32_t nx;uint64_t xstride,xlen;VkBuffer *xbuf;} PoolRec;
static VkBufferCopy *xregions;static int cxregions;
static void grow(void **p,int *cap,size_t size) {*cap=*cap ? *cap*2 : 8;*p=realloc(*p,(size_t)*cap*size);CHECK(*p);}
static uint64_t import_part_end(const PoolRec *r, uint32_t k);
#define MIRROR ((VkBuffer)(uintptr_t)0x77)
static PoolRec *cur;
static uint8_t *hit;   // per 4 KiB page of the small pool: times a copy covered it
static uint64_t copied;
VKAPI_ATTR void VKAPI_CALL vkCmdCopyBuffer(VkCommandBuffer cb,VkBuffer from,VkBuffer to,uint32_t n,const VkBufferCopy *rs) {
    (void)cb;
    int down=to==MIRROR;CHECK(down ? from!=MIRROR : from==MIRROR);
    VkBuffer part=down ? from : to;uint32_t k=0;
    while(k<cur->nx && cur->xbuf[k]!=part)k++;
    CHECK(k<cur->nx);
    uint64_t at=(uint64_t)k*cur->xstride,len=import_part_end(cur,k)-at;
    for(uint32_t i=0;i<n;i++) {
        uint64_t po=down ? rs[i].srcOffset : rs[i].dstOffset,mo=down ? rs[i].dstOffset : rs[i].srcOffset;
        CHECK(rs[i].size && po+rs[i].size<=len && mo==at+po);   // inside the part, at the same guest bytes
        copied+=rs[i].size;
        for(uint64_t p=mo/4096;p<(mo+rs[i].size+4095)/4096;p++)hit[p]++;
    }
}
''' + code + r'''
static uint32_t rng=0x9e3779b9;
static uint32_t rnd(void){rng^=rng<<13;rng^=rng>>17;rng^=rng<<5;return rng;}
static const uint64_t MB=1ull<<20;
// The layout of an n-byte import at limit: parts within the limit, aligned, overlapping by half or by overlap bytes when
// that is less, the last one at the end.
static uint64_t overlap=UINT64_MAX;
static uint32_t layout(PoolRec *r,uint64_t n,uint64_t limit,uint64_t al,VkBuffer *bufs) {
    memset(r,0,sizeof *r);r->import_lo=0x40000000;r->import_hi=r->import_lo+n;r->mbuf=MIRROR;
    uint32_t nx=import_layout(n,limit,al,overlap,&r->xlen,&r->xstride);
    if(!nx)return 0;
    CHECK(nx<=256);r->nx=nx;r->xbuf=bufs;
    for(uint32_t k=0;k<nx;k++)bufs[k]=(VkBuffer)(uintptr_t)(0x1000+k);
    r->buf=bufs[0];
    uint64_t g=al>0x10000 ? al : 0x10000,half=r->xlen/2/g*g,common=r->xlen-r->xstride;
    CHECK(r->xlen<=limit && r->xlen%0x10000==0 && r->xlen%al==0 && r->xstride%g==0 && r->xstride<r->xlen);
    if(overlap<r->xlen-half)CHECK(common>=overlap && common<overlap+g);   // what was asked for, in whole steps
    else CHECK(r->xstride==half);                                         // half a part
    uint64_t sum=0;for(uint32_t k=0;k<nx;k++)sum+=n-(uint64_t)k*r->xstride<r->xlen ? n-(uint64_t)k*r->xstride : r->xlen;
    CHECK(import_total(n,nx,r->xlen,r->xstride)==sum);
    CHECK((uint64_t)(nx-1)*r->xstride<n && (uint64_t)(nx-1)*r->xstride+r->xlen>=n);   // the last part reaches the end
    CHECK(nx==1 || (uint64_t)(nx-2)*r->xstride+r->xlen<n);                           // and no part is left over
    for(uint32_t k=0;k<nx;k++)CHECK(import_part_end(r,k)-(uint64_t)k*r->xstride<=r->xlen);
    CHECK(import_part_end(r,nx-1)==n);
    return nx;
}
int main(void) {
    PoolRec r;VkBuffer bufs[256];
    const uint64_t nv=4292870144ull;   // maxMemoryAllocationSize of NVIDIA's drivers up to 590
    // the game's pool on the GTX 1070 Ti of GitHub #94 (4655 MiB) and on the RTX 5070 Ti here (5306 MiB): two parts
    CHECK(layout(&r,4655*MB,nv,4096,bufs)==2 && r.xlen==4094*MB && r.xstride==2047*MB);
    CHECK(layout(&r,5306*MB,nv,4096,bufs)==2);
    // within the limit, or a limit too small to split: one import
    CHECK(layout(&r,4094*MB,nv,4096,bufs)==0 && layout(&r,200*MB,nv,4096,bufs)==0 && layout(&r,4*MB,0x1ffff,4096,bufs)==0);
    // an Arc's 4 GiB, a smaller limit, a 2 MiB import alignment
    CHECK(layout(&r,4655*MB,4096*MB,4096,bufs)==2 && layout(&r,4655*MB,1024*MB,4096,bufs)==9);
    CHECK(layout(&r,4655*MB,1000*MB,2*MB,bufs)>=9 && r.xlen%(2*MB)==0);
    // AMD's 2 GiB, the pool of an RX 9070 GRE with 16 GB of memory: four parts that count for 7,727 MiB of its 8,153, and
    // three that count for 5,167; the larger pool of 1440p and 4K, 9,402 and 5,818 MiB
    CHECK(layout(&r,4655*MB,2048*MB,4096,bufs)==4 && import_total(4655*MB,4,r.xlen,r.xstride)==7727*MB);
    CHECK(layout(&r,5306*MB,2048*MB,4096,bufs)==5 && import_total(5306*MB,5,r.xlen,r.xstride)==9402*MB);
    CHECK(import_total(4655*MB,0,0,0)==4655*MB);
    overlap=IMPORT_OVERLAP;
    CHECK(layout(&r,4655*MB,2048*MB,4096,bufs)==3 && import_total(4655*MB,3,r.xlen,r.xstride)==5167*MB && r.xstride==1792*MB);
    CHECK(layout(&r,5306*MB,2048*MB,4096,bufs)==3 && import_total(5306*MB,3,r.xlen,r.xstride)==5818*MB);
    // what an import has to leave: the shader pool that comes after it (350 MiB) and the staging memory (160). With 32 GB of
    // RAM (an RX 6750 XT's log: 15,579 MiB, 45 in the pool before) the larger pool keeps its halves; with 16 GB (8,153) both
    // pools fit with the small overlap and neither in halves; with 12 GB (6,100) the larger one does not fit at all
    CHECK(IMPORT_LEAVES>=510*MB && 9402*MB+IMPORT_LEAVES<=(15579-45)*MB);
    CHECK(5818*MB+IMPORT_LEAVES<=(8153-45)*MB && 7727*MB+IMPORT_LEAVES>(8153-45)*MB && 5818*MB+IMPORT_LEAVES>(6100-45)*MB);
    // a GTX 10 card's limit (GitHub #94): 4,911 MiB where the halves count for 6,702; a pool within it stays whole
    CHECK(layout(&r,4655*MB,nv,4096,bufs)==2 && import_total(4655*MB,2,r.xlen,r.xstride)==4911*MB);
    CHECK(layout(&r,4094*MB,nv,4096,bufs)==0);
    // a 2 MiB import alignment, and a limit whose half is smaller than the overlap: half of it then
    CHECK(layout(&r,4655*MB,2047*MB,2*MB,bufs)==3 && layout(&r,4655*MB,300*MB,4096,bufs)>16 && r.xlen-r.xstride==150*MB);
    // an access of up to xlen - xstride bytes anywhere lies in the part import_part picks, and its span maps back
    static const uint64_t limits[]={4292870144ull,1024*MB,300*MB+12345,64*MB,2048*MB,4292870144ull,2048*MB,1024*MB};
    for(int li=0;li<8;li++) {
        overlap=li<5 ? UINT64_MAX : IMPORT_OVERLAP;
        uint32_t nx=layout(&r,5306*MB,limits[li],4096,bufs);CHECK(nx>=2);
        uint64_t n=r.import_hi-r.import_lo,most=r.xlen-r.xstride;
        for(int t=0;t<20000;t++) {
            uint64_t off=((uint64_t)rnd()<<32|rnd())%n,size=1+((uint64_t)rnd()<<32|rnd())%most;
            if(t<64)off=(uint64_t)(t%(int)nx)*r.xstride+(t&1 ? 0 : r.xstride-1);   // part edges
            if(off>=n)off=n-1;
            if(size>n-off)size=n-off;
            uint32_t k=import_part(&r,off);
            uint64_t at=(uint64_t)k*r.xstride;
            CHECK(k<nx && at<=off && off+size<=import_part_end(&r,k));
            CHECK(k+1==nx || off<at+r.xstride);   // the part's own stretch: the cache's top
            VkMemSpan sp={.buffer=r.xbuf[k],.offset=off-at,.avail=import_part_end(&r,k)-off};
            uint64_t back=0;CHECK(import_span(&r,&sp,&back) && back==off);
            on_mirror(&r,&sp,back);CHECK(sp.buffer==MIRROR && sp.offset==off && sp.avail==n-off);
            CHECK(!import_span(&r,&sp,&back));   // on the mirror now
        }
    }
    // a pool imported whole: its span is the import's
    memset(&r,0,sizeof r);r.import_lo=0x1000;r.import_hi=0x9000;r.buf=(VkBuffer)(uintptr_t)5;r.mbuf=MIRROR;
    {VkMemSpan sp={.buffer=r.buf,.offset=0x123};uint64_t o=0;CHECK(import_span(&r,&sp,&o) && o==0x123 && import_part(&r,0x5000)==0);
     CHECK(import_part_end(&r,0)==0x8000);}
    // copies of random page ranges between a pool in parts and its mirror, both ways: every byte asked for, once
    for(int li=0;li<5;li++) {
        static const uint64_t small[]={256*1024,192*1024,128*1024,256*1024,320*1024};
        overlap=li<3 ? UINT64_MAX : 64*1024;   // the last two: parts that share one step
        uint64_t n=(1+li)*MB+7*4096;
        uint32_t nx=layout(&r,n,small[li],4096,bufs);CHECK(nx>=3);cur=&r;
        uint64_t pages=n/4096;hit=calloc(pages,1);CHECK(hit);
        for(int round=0;round<200;round++) {
            VkBufferCopy rs[24];int nr=0;uint64_t want=0,lo=0;
            while(nr<24) {   // sorted, disjoint, as copy_ranges merges them
                lo+=4096*(rnd()%40);if(lo>=n)break;
                uint64_t len=4096*(1+rnd()%80);if(len>n-lo)len=n-lo;
                rs[nr++]=(VkBufferCopy){lo,lo,len};want+=len;lo+=len+4096;
            }
            memset(hit,0,pages);copied=0;
            int rec=copy_parts(VK_NULL_HANDLE,&r,rs,nr,round&1);
            CHECK(copied==want && rec>=(nr ? 1 : 0) && rec<=(int)nx);
            for(int i=0;i<nr;i++)for(uint64_t p=rs[i].srcOffset/4096;p<(rs[i].srcOffset+rs[i].size)/4096;p++)CHECK(hit[p]==1);
            uint64_t sum=0;for(uint64_t p=0;p<pages;p++)sum+=hit[p];CHECK(sum*4096==want);
        }
        free(hit);
    }
    free(xregions);puts("import part checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class ImportPartTests(unittest.TestCase):
    def test_parts_cover_the_pool_and_every_access(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-import-parts-") as temp:
            for opt in ("-O0", "-O2"):
                with self.subTest(opt=opt):
                    p = Path(temp) / "fixture.c"
                    exe = Path(temp) / "fixture.exe"
                    p.write_text(source(), encoding="utf-8")
                    build = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-I", str(DEPS), str(p), "-o",
                                            str(exe)], capture_output=True, text=True)
                    self.assertEqual(build.returncode, 0, build.stderr)
                    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("import part checks passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
