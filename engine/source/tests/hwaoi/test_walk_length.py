"""The way a unit goes in one update, at 90 and 120 (recomp/patches-hwaoi196608-rate.txt and -ticks.txt, set hwaoi_ticks: GitHub #200).
The game makes it from the update's whole ticks: with none of them it was 0, and a character that walks a way for the game's orders had
no direction in that update, one in three at 90 and every other one at 120. The lifted sites run here in the order of things the
game has around them (main+12bbcb8, 1246954, 1dadc50, 1238680); with the sites as the game has them every rate above 60 goes wrong."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402
from test_battle_clock import BASE, ROOT, lifted  # noqa: E402  (puts recomp/ and tools/ on the path)
import patches  # noqa: E402

STEP, ARRIVED, CORNER, CORNER2_TICKS, CORNER2 = SITES = (0x12BCEAC, 0x12BCB2C, 0x1248644, 0x124B74C, 0x124B758)
# the stop distance of a unit that follows: ldr s0,[x8]; ucvtf s0,s0, both in the generated table
STOP = {0x1238788: 0xBD400100, 0x1238794: 0x7E21D800}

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
static uint32_t *const word=(uint32_t*)(uintptr_t)0x7002896720ull;   // the update's whole ticks, and after them its length
static void update(uint32_t whole,float part){word[0]=whole;memcpy(&word[1],&part,4);}
static Cpu fresh(void){Cpu c;memset(&c,0xa5,sizeof c);c.nzcv=0x60000000;c.fpcr=0;c.fpsr=0;return c;}
static void kept(const Cpu *c,const Cpu *b,unsigned xs,unsigned vs){
 for(unsigned i=0;i<32;i++){if(!(xs>>i&1))assert(c->x[i]==b->x[i]);if(!(vs>>i&1))assert(c->v[i]==b->v[i]);}
 assert(c->sp==b->sp&&c->pc==b->pc&&c->fpcr==b->fpcr&&c->nzcv==b->nzcv);
}
static u128 lane(float f){uint32_t u;memcpy(&u,&f,4);return u;}
static float flt(u128 v){uint32_t u=(uint32_t)v;float f;memcpy(&f,&u,4);return f;}

// speed: a unit's way in one tick. What each of the four places makes of it in this update
static float way(int place,float speed){
 Cpu c=fresh(),b;
 if(place<3){   // lsl w19|w20|w21,...,#1, then the site, then fmul
  static void (*const site[3])(Cpu*)={f_70012bceac,f_70012bcb2c,f_7001248644};
  c.x[19+place]=word[0]*2;c.v[0]=lane(speed);b=c;site[place](&c);kept(&c,&b,1u<<9,2);return speed*flt(c.v[1]);
 }
 c.x[8]=word[0];b=c;f_700124b74c(&c);kept(&c,&b,2,0);
 const float length=speed*(float)(uint32_t)c.x[1];   // main+1246954
 c=fresh();c.v[0]=lane(length);b=c;f_700124b758(&c);kept(&c,&b,1u<<9,2);return flt(c.v[1]);
}
static float stop_distance(uint16_t speed){   // main+1238788..12387a8
 Cpu c=fresh(),b;c.x[8]=(uintptr_t)word;b=c;f_7001238788(&c);kept(&c,&b,0,1);b=c;f_7001238794(&c);kept(&c,&b,0,1);
 return (float)((int)(flt(c.v[0])*(float)speed)+50);
}

typedef struct{unsigned updates,lost,turns;float ticks;int there;}Walk;
// A character walks a way of five points, 600 apart (main+12bbcb8): the next point of the way once it is within a step, else a point a step
// ahead; it turns there, and goes `speed` a tick in its direction. It is there within three steps of the last point (12bc55c).
static Walk walk(const uint32_t *whole,unsigned n,float part){
 const float goal=3000,speed=8;float at=0;unsigned next=1;Walk r={0};int going=1;
 for(unsigned u=0;u<6000&&!r.there;u++){
  update(whole[u%n],part);r.updates++;r.ticks+=part;
  const float step=way(0,speed);
  if(next<5&&600.f*(float)next-at<=step)next++;
  const float target=600.f*(float)next-at<=step?600.f*(float)next:at+step;
  const int direction=target!=at;   // none: the heading 0x40c90fdb
  if(!direction)r.lost++;
  if(direction!=going){r.turns++;going=direction;}
  if(direction)at+=speed*part;
  r.there=goal-at<=3*step;
 }
 return r;
}
static const uint32_t S60[]={1},S30[]={2},S120[]={1,0},S90[]={1,1,0},S75[]={1,1,1,1,0},SLOW[]={1,0,1,0,1,0,1,2,0,0,1};
static void rate(const char *name,const uint32_t *s,unsigned n,float part,int fixed){
 Walk r=walk(s,n,part);
 printf("%s: %u updates, %.0f ticks, without a direction %u, changes %u\n",name,r.updates,(double)r.ticks,r.lost,r.turns);
 assert(r.there);
 if(fixed)assert(!r.lost&&!r.turns&&fabsf(r.ticks-370)<=6);   // as at 60: 2952 of 3000 units at 8 a tick
 else assert(r.lost*n+n>=r.updates&&r.turns>20&&r.ticks>400);   // one update in n at least, and a slower walk
 // the corner of a way and "is it there" take the same way; a unit that keeps 55 from who it follows stays with one answer
 unsigned zero=0,walking=0;const float first=part*2*8;
 for(unsigned u=0;u<n;u++){
  update(s[u],part);
  for(int place=0;place<4;place++){const float w=way(place,8);zero+=w==0;if(fixed)assert(w==first);}
  walking+=55>stop_distance(8);
 }
 if(fixed)assert(!zero&&(walking==0||walking==n));else assert(zero>=4&&walking>0&&walking<n);
}
int main(void){setvbuf(stdout,0,_IONBF,0);
 uint8_t *const room=(uint8_t*)(uintptr_t)0x7002890000ull;assert(VirtualAlloc(room,65536,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE)==room);
 rate("60",S60,1,1,1);rate("120",S120,2,.5f,1);rate("90",S90,3,2.f/3,1);rate("75",S75,5,.8f,1);
 rate("30",S30,1,2,1);rate("uneven",SLOW,11,7.f/11,1);
 // at 60 and 30 each place gives what the game's own instructions give, to the bit
 for(uint32_t t=1;t<3;t++)for(int place=0;place<4;place++)for(float v=.37f;v<50;v*=1.7f){
  update(t,(float)t);rt_patch_on[2]=1;const float on=way(place,v),stop=stop_distance((uint16_t)v);rt_patch_on[2]=0;
  const float off=way(place,v);assert(!memcmp(&on,&off,4)&&stop==stop_distance((uint16_t)v));
 }
 // as the game has it: right at 60 and 30, stop and go above 60
 rate("60 without",S60,1,1,1);rate("30 without",S30,1,2,1);
 rate("120 without",S120,2,.5f,0);rate("90 without",S90,3,2.f/3,0);rate("75 without",S75,5,.8f,0);
 puts("walk length passed");return 0;
}
'''


class WalkLengthTests(unittest.TestCase):
    def table(self, folder):
        """The rate table, with the two lines of the generated one that the stop distance is made of."""
        ticks = (ROOT / "recomp/patches-hwaoi196608-ticks.txt").read_text(encoding="utf-8").splitlines()
        lines = []
        for address in STOP:
            row = next((line for line in ticks if f"{address:08x}" in line.split()), None)
            self.assertIsNotNone(row, f"main+{address:x} is not in the generated table")
            first = 4 if row.startswith("reload") else 3
            lines.append(" ".join(row.split()[:first] + [f"{address:08x}"]))
        path = Path(folder) / "table.txt"
        path.write_text((ROOT / "recomp/patches-hwaoi196608-rate.txt").read_text(encoding="utf-8") + "\n".join(lines) + "\n", encoding="utf-8")
        table = patches.load(path, [("main", BASE, 0x29a0000)])

        class Module:   # the words the table says the game has, and the two of the generated lines
            base = BASE
            words = {**{at: word for at, (_, _, word) in table.sites["main"].items()}, **STOP}
            def in_text(self, a): return True
            def word(self, a): return self.words[a - BASE]
        patches.check(table, Module(), "main")
        return table

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_a_character_under_orders_walks_without_a_stop_at_any_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            table = self.table(tmp)
            functions = [line for site in (*SITES, *STOP) for line in lifted(table, site, [table.sites["main"][site][2]])]
            path = Path(tmp) / "walk.c"
            path.write_text(SOURCE.replace("@FUNCTIONS@", "\n".join(functions)))
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                built = subprocess.run([str(aod_toolchain.CLANG), opt, "-march=x86-64-v3", "-I", str(ROOT / "runtime"), str(path), "-o",
                                        str(exe)], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertIn("walk length passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
