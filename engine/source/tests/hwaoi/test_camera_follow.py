"""The camera at 90 and 120 (recomp/patches-hwaoi196608-rate.txt, tools/camera_sites.py): the lifted sites run with the real arithmetic against
1 - (1 - share) ^ ticks, the length without the ticks and the limit of a camera reset's turn; live state, flags and the switched-off code stay as
they were."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "recomp")]
import camera_sites
import gen
import patches
from lifter import Lifter

BASE = 0x7000000000
SHARE = (0x1EB0E44, 0x1EB13BC, 0x1EB1B74, 0x1EB1D70, 0x1EB197C)
LENGTH = (0x1EB0C34, 0x1EB0D34, 0x1EB0DA8)
LIMIT = (0x1EC986C, 0x1EC9504)

SOURCE = r'''
#include <windows.h>
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "cpu.h"
#include "simd.h"
volatile int g_fnprof=0;uint8_t rt_patch_on[3]={0,0,1};
void fnprof_hit(uint64_t a,uint64_t b,uint64_t d){(void)a;(void)b;(void)d;}
@FUNCTIONS@
static uint8_t *const ticks=(uint8_t*)(uintptr_t)0x7002896000ull;   // the page of main+2896724
static uint32_t bits(float f){uint32_t u;memcpy(&u,&f,4);return u;}
static float flt(u128 v){uint32_t u=(uint32_t)v;float f;memcpy(&f,&u,4);return f;}
static u128 lane(float f){return bits(f);}
static void set(float t){memcpy(ticks+0x724,&t,4);}
static Cpu fresh(void){Cpu c;memset(&c,0xa5,sizeof c);c.nzcv=0x60000000;c.fpcr=0;c.fpsr=0;return c;}
// the registers a site may change: vector ones in vs, general ones in xs besides the ticks' page x16; the flags where a site may (nz)
static void kept(const Cpu *c,const Cpu *b,unsigned vs,unsigned xs,int nz){
 for(unsigned i=0;i<32;i++){if(i!=16&&!(xs>>i&1))assert(c->x[i]==b->x[i]);if(!(vs>>i&1))assert(c->v[i]==b->v[i]);}
 assert(c->sp==b->sp&&c->pc==b->pc&&c->fpcr==b->fpcr&&(nz||c->nzcv==b->nzcv));
}
static const unsigned TEMPS=0x1ff<<18;   // v18..v26
static float share(int site,float p){    // what each site makes of its share p
 Cpu c=fresh(),b;b=c;
 if(site==0){c.v[0]=lane(p);c.v[1]=(u128)bits(1)<<96|(u128)bits(1)<<64|(u128)bits(1)<<32|bits(1);b=c;f_7001eb0e44(&c);kept(&c,&b,TEMPS|1,0,0);return flt(c.v[0]);}
 if(site==1){c.v[0]=lane(1);c.v[4]=lane(p);b=c;f_7001eb13bc(&c);kept(&c,&b,TEMPS|1|16,0,0);return flt(c.v[0]);}
 if(site==2){c.v[8]=lane(p);c.v[4]=lane(1);b=c;f_7001eb1b74(&c);kept(&c,&b,TEMPS|1<<17|16,0,0);return flt(c.v[4]);}
 if(site==3){c.v[8]=lane(p);c.v[3]=lane(1);b=c;f_7001eb1d70(&c);kept(&c,&b,TEMPS|1<<17|8,0,0);return flt(c.v[3]);}
 c.v[0]=lane(1);c.v[2]=lane(p);c.v[1]=lane(0);b=c;f_7001eb197c(&c);kept(&c,&b,TEMPS|1|4,0,0);return flt(c.v[0]);
}
static float length_of(int site,float dt,float len){
 Cpu c=fresh(),b;c.v[9]=lane(dt);c.v[1]=lane(len);b=c;
 if(site==0)f_7001eb0c34(&c);else if(site==1)f_7001eb0d34(&c);else f_7001eb0da8(&c);
 kept(&c,&b,1u<<1|1u<<19|1u<<20,0,0);return flt(c.v[1]);
}
// the limit of a camera reset's turn, degrees: dt is the game's update length (ticks * its other factor), L and T table values
static float pitch_limit(float dt,float L,float T,int pick){
 static float here,other;here=T;other=-1000;Cpu c=fresh(),b;
 c.v[0]=lane(dt);c.v[2]=lane(L);c.x[10]=(uintptr_t)&here;c.x[14]=(uintptr_t)&other;c.x[11]=pick?0x20:0x10;c.x[12]=1;
 if(!pick){other=T;here=-1000;}
 b=c;f_7001ec986c(&c);kept(&c,&b,1u|1u<<19|1u<<20|1u<<21,1u<<16|1u<<17,0);return flt(c.v[0]);
}
static float yaw_limit(float dt,float L,float T,unsigned count,unsigned index){
 static struct{uint8_t pad[0x20];float more[0x80];}first,second;
 static uint64_t list[4];static struct{uint8_t pad[0x18];uint64_t base;uint32_t count;uint32_t end;}entry[4];
 static struct{uint8_t pad[0xdd70];uint64_t at,count;}single;static float fallback;
 float *t0=(float*)((uint8_t*)&first+0xd0),*t1=(float*)((uint8_t*)&second+0xd0);
 memset(&first,0,sizeof first);memset(&second,0,sizeof second);*t0=-1000;*t1=T;fallback=-1000;
 for(int i=0;i<4;i++){list[i]=(uintptr_t)&entry[i];entry[i].base=(uintptr_t)(i==(int)index?&second:&first);entry[i].count=i==(int)index?count:0x1c;}
 single.at=(uintptr_t)list;single.count=4;
 Cpu c=fresh(),b;c.v[0]=lane(dt);c.v[9]=lane(L);c.x[8]=(uintptr_t)&single;c.x[10]=0xffffffff00000000ull|index;c.x[22]=(uintptr_t)&fallback;
 b=c;f_7001ec9504(&c);
 kept(&c,&b,1u|1u<<19|1u<<20|1u<<21,1u<<13|1u<<15|1u<<16|1u<<17,0);return flt(c.v[0]);
}
int main(void){
 uint8_t *const room=(uint8_t*)(uintptr_t)0x7002890000ull;   // 64 KiB: where VirtualAlloc can reserve
 assert(VirtualAlloc(room,65536,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE)==room);
 static const float T[]={.5f,.52f,.56f,.6f,2.0f/3,.75f,.9f,1,1.25f,1.5f,2};
 double worst=0;unsigned n=0;
 for(int site=0;site<5;site++)for(unsigned k=0;k<11;k++)for(int i=1;i<=200;i++){
  float p=(float)i/200;set(T[k]);float got=share(site,p);
  double want=1-pow(1-(double)p,T[k]);
  assert(got>=0&&got<=1.0001f);
  if(p>=.05)worst=fmax(worst,fabs(got-want)/want);
  if(T[k]==1)assert(fabs(got-p)<2e-6);
  n++;
 }
 assert(worst<.045);
 // the original share as it was: exact at 60, and the snap of a whole share stays a snap
 set(1);for(int site=0;site<5;site++){assert(fabs(share(site,1)-1)<2e-6);assert(fabsf(share(site,0))<2e-6);}
 set(.5f);for(int site=0;site<5;site++)assert(fabsf(share(site,1)-1)<2e-6);
 // before the first latch the ticks are 0: no share at all, nothing infinite or not a number
 set(0);for(int site=0;site<5;site++)for(int i=0;i<=20;i++){float g=share(site,(float)i/20);assert(g==g&&g>=0&&g<=1.0001f);}
 // the lengths: the ticks divided out of the update's length (dt is ticks * its other factor)
 for(int site=0;site<3;site++)for(unsigned k=0;k<11;k++){
  set(T[k]);
  assert(fabsf(length_of(site,T[k],150)-150)<.001f);
  assert(fabsf(length_of(site,T[k]*.5f,15)-7.5f)<.0005f);   // slow motion at half speed
 }
 set(0);for(int site=0;site<3;site++){float g=length_of(site,0,150);assert(g==g&&g==0);}
 // the turn of a camera reset: the limit is (L - T) a tick plus the dead band, so a turn far from its end is (L - T) * ticks and the rest stays T away
 for(unsigned k=0;k<11;k++){
  float t=T[k];set(t);
  for(int s=0;s<3;s++){
   const float slow=s==0?1:s==1?.5f:.25f,L=4,Dead=2,dt=t*slow;
   const float want=L*dt+Dead*(1-t);
   assert(fabsf(pitch_limit(dt,L,Dead,1)-want)<1e-5f&&fabsf(pitch_limit(dt,L,Dead,0)-want)<1e-5f);
   assert(fabsf(yaw_limit(dt,L,Dead,0x20,2)-want)<1e-5f);                // the entry's own table
   assert(fabsf(yaw_limit(dt,L,Dead,0x10,1)-(L*dt+(-1000)*(1-t)))<.01f); // a short table: the function's own fallback
   if(slow==1){
    // a turn of 30 degrees: (30 - T) / (L - T) = 14 ticks whatever the updates' length; its end the dead band away
    double err=30,spent=0;unsigned turns=0;
    while(err>Dead+1e-4&&turns<2000){double lim=pitch_limit(dt,L,Dead,1),step=fmin(err,lim)-Dead;if(step<1e-6)break;err-=step;spent+=t;turns++;}
    assert(fabs(err-Dead)<1e-3);
    assert(fabs(spent-14)<1.2); // to an update's length
   }
  }
 }
 set(1);assert(pitch_limit(1,4,2,1)==4&&yaw_limit(1,4,2,0x20,0)==4);
 // switched off, the original instructions
 rt_patch_on[2]=0;set(.5f);
 for(int site=0;site<5;site++)assert(share(site,.3f)==.3f);
 for(int site=0;site<3;site++)assert(length_of(site,.5f,150)==75);
 assert(pitch_limit(.5f,4,2,1)==2&&yaw_limit(.5f,4,2,0x20,3)==2);
 printf("%u shares passed, worst %.2f %%\n",n,worst*100);
 return 0;
}
'''


class CameraFollowTests(unittest.TestCase):
    def test_the_table_has_the_tools_lines(self):
        table = patches.load(ROOT / "recomp/patches-hwaoi196608-rate.txt", [("main", BASE, 0x29a0000)])
        listed = {a for a, _, _ in camera_sites.SITES}
        self.assertEqual(listed, set(SHARE) | set(LENGTH) | set(LIMIT))
        text = (ROOT / "recomp/patches-hwaoi196608-rate.txt").read_text(encoding="utf-8")
        for line in camera_sites.lines():
            self.assertIn(line, text)
        k = [n for n, _, _ in table.sets].index("hwaoi_ticks")
        self.assertTrue(all(table.sites["main"][a][0] == k for a in listed))

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_the_sites_make_the_camera_one_of_the_time(self):
        table = patches.load(ROOT / "recomp/patches-hwaoi196608-rate.txt", [("main", BASE, 0x29a0000)])
        functions = []
        for offset in SHARE + LENGTH + LIMIT:
            pc, word = BASE + offset, table.sites["main"][offset][2]

            class Module:
                lifter = Lifter(BASE, "c")

                def lift(self, address, word=word, pc=pc):
                    return self.lifter.lift(word if address == pc else 0xD65F03C0, address)

            lines, refs = gen.Emitter(Module(), {pc}, patched={pc: table.for_module("main", BASE)[pc]}).function(pc, pc + 8)
            self.assertFalse(refs)
            functions.extend(lines)
        source = SOURCE.replace("@FUNCTIONS@", "\n".join(functions))
        clang = str(aod_toolchain.CLANG)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "camera.c"
            path.write_text(source)
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                built = subprocess.run([clang, opt, "-march=x86-64-v3", "-I", str(ROOT / "runtime"), str(path), "-o", str(exe)], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertIn("shares passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
