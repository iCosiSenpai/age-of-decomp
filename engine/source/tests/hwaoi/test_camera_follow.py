"""The camera's follow at 90 and 120 (recomp/patches-hwaoi196608-rate.txt, tools/camera_sites.py): the lifted sites run with the real
arithmetic against 1 - (1 - share) ^ ticks and the length without the ticks; live state, flags and the switched-off code stay as they were."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "recomp")]
import camera_sites
import gen
import patches
from lifter import Lifter

BASE = 0x7000000000
SHARE = (0x1EB0E44, 0x1EB13BC, 0x1EB1B74, 0x1EB1D70, 0x1EB197C)
LENGTH = (0x1EB0C34, 0x1EB0D34, 0x1EB0DA8)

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
static void kept(const Cpu *c,const Cpu *b,unsigned vs){
 for(unsigned i=0;i<32;i++){if(i!=16)assert(c->x[i]==b->x[i]);if(!(vs>>i&1))assert(c->v[i]==b->v[i]);}
 assert(c->sp==b->sp&&c->pc==b->pc&&c->nzcv==b->nzcv&&c->fpcr==b->fpcr);
}
static const unsigned TEMPS=0x1ff<<18;   // v18..v26
static float share(int site,float p){    // what each site makes of its share p
 Cpu c=fresh(),b;b=c;
 if(site==0){c.v[0]=lane(p);c.v[1]=(u128)bits(1)<<96|(u128)bits(1)<<64|(u128)bits(1)<<32|bits(1);b=c;f_7001eb0e44(&c);kept(&c,&b,TEMPS|1);return flt(c.v[0]);}
 if(site==1){c.v[0]=lane(1);c.v[4]=lane(p);b=c;f_7001eb13bc(&c);kept(&c,&b,TEMPS|1|16);return flt(c.v[0]);}
 if(site==2){c.v[8]=lane(p);c.v[4]=lane(1);b=c;f_7001eb1b74(&c);kept(&c,&b,TEMPS|1<<17|16);return flt(c.v[4]);}
 if(site==3){c.v[8]=lane(p);c.v[3]=lane(1);b=c;f_7001eb1d70(&c);kept(&c,&b,TEMPS|1<<17|8);return flt(c.v[3]);}
 c.v[0]=lane(1);c.v[2]=lane(p);c.v[1]=lane(0);b=c;f_7001eb197c(&c);kept(&c,&b,TEMPS|1|4);return flt(c.v[0]);
}
static float length_of(int site,float dt,float len){
 Cpu c=fresh(),b;c.v[9]=lane(dt);c.v[1]=lane(len);b=c;
 if(site==0)f_7001eb0c34(&c);else if(site==1)f_7001eb0d34(&c);else f_7001eb0da8(&c);
 kept(&c,&b,1u<<1|1u<<19|1u<<20);return flt(c.v[1]);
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
 // switched off, the original instructions
 rt_patch_on[2]=0;set(.5f);
 for(int site=0;site<5;site++)assert(share(site,.3f)==.3f);
 for(int site=0;site<3;site++)assert(length_of(site,.5f,150)==75);
 printf("%u shares passed, worst %.2f %%\n",n,worst*100);
 return 0;
}
'''


class CameraFollowTests(unittest.TestCase):
    def test_the_table_has_the_tools_lines(self):
        table = patches.load(ROOT / "recomp/patches-hwaoi196608-rate.txt", [("main", BASE, 0x29a0000)])
        listed = {a for a, _, _ in camera_sites.SITES}
        self.assertEqual(listed, set(SHARE) | set(LENGTH))
        text = (ROOT / "recomp/patches-hwaoi196608-rate.txt").read_text(encoding="utf-8")
        for line in camera_sites.lines():
            self.assertIn(line, text)
        k = [n for n, _, _ in table.sets].index("hwaoi_ticks")
        self.assertTrue(all(table.sites["main"][a][0] == k for a in listed))

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_the_sites_make_the_share_one_of_the_time(self):
        table = patches.load(ROOT / "recomp/patches-hwaoi196608-rate.txt", [("main", BASE, 0x29a0000)])
        functions = []
        for offset in SHARE + LENGTH:
            pc, word = BASE + offset, table.sites["main"][offset][2]

            class Module:
                lifter = Lifter(BASE, "c")

                def lift(self, address, word=word, pc=pc):
                    return self.lifter.lift(word if address == pc else 0xD65F03C0, address)

            lines, refs = gen.Emitter(Module(), {pc}, patched={pc: table.for_module("main", BASE)[pc]}).function(pc, pc + 8)
            self.assertFalse(refs)
            functions.extend(lines)
        source = SOURCE.replace("@FUNCTIONS@", "\n".join(functions))
        clang = os.environ.get("HWAOI_TOOLS", "F:") + "/llvm-mingw/bin/clang.exe"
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
