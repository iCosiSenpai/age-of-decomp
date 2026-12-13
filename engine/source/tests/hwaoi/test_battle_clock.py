"""The battle's clock at 90 and 120 (recomp/patches-hwaoi196608-rate.txt, set hwaoi_ticks: GitHub #68, #83, #85): the lifted sites
run in a battle's order of things, update after update, with the whole ticks the latch gives. The timers that ask "has the clock
moved?" must count every tick at any rate and stand still in a pause; a walking unit must not be taken for one that is stuck, and
one that a wall holds must be. With the sites as the game has them all of it goes wrong as soon as an update has no whole tick."""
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
import gen
import patches
from lifter import Lifter

BASE = 0x7000000000
CLOCK, GLIDE, STUCK, CHOICE, WHOLE, LENGTH = SITES = (0x11B1ED4, 0x11B26E8, 0x124E4B8, 0x1213340, 0x1248FA4, 0x1248FC4)
# the timers' own question (main+12b86ac): cmp w2,w1; ldr w3,[x12]; csel w1,wzr,w3,eq
TIMER, TIMER_WORDS = 0x12B86AC, (0x6B01005F, 0xB9400183, 0x1A8303E1)

SOURCE = r'''
#include <windows.h>
#include <assert.h>
#include <stdio.h>
#include "cpu.h"
#include "simd.h"
volatile int g_fnprof=0;uint8_t rt_patch_on[3]={0,0,1};
void fnprof_hit(uint64_t a,uint64_t b,uint64_t d){(void)a;(void)b;(void)d;}
@FUNCTIONS@
static uint8_t *const page=(uint8_t*)(uintptr_t)0x70029a0000ull;
static uint32_t whole;   // the ticks of this update: main+2896720, and the patch page's copy
static void ticks(uint32_t w){whole=w;memcpy(page+0x114,&w,4);}
static Cpu fresh(void){Cpu c;memset(&c,0xa5,sizeof c);c.nzcv=0x60000000;c.fpcr=0;c.fpsr=0;return c;}
// only the registers in xs and the vector ones in vs may change
static void kept_v(const Cpu *c,const Cpu *b,unsigned xs,unsigned vs){
 for(unsigned i=0;i<32;i++){if(!(xs>>i&1))assert(c->x[i]==b->x[i]);if(!(vs>>i&1))assert(c->v[i]==b->v[i]);}
 assert(c->sp==b->sp&&c->pc==b->pc&&c->fpcr==b->fpcr&&c->nzcv==b->nzcv);
}
static void kept(const Cpu *c,const Cpu *b,unsigned xs){kept_v(c,b,xs,0);}
typedef struct{uint32_t pad[7],now,before;}Battle;   // +0x1c, +0x20
static void clock_start(Battle *t){   // main+11b1ec4 and the site after it
 Cpu c=fresh(),b;c.x[0]=(uintptr_t)t;c.x[8]=t->now;b=c;f_70011b1ed4(&c);kept(&c,&b,1u<<8|1u<<10|1u<<11);
}
static uint32_t timer_step(const Battle *t){   // what a timer adds: the game's own code, not patched
 Cpu c=fresh();c.x[2]=t->now;c.x[1]=t->before;c.x[12]=(uintptr_t)&whole;f_70012b86ac(&c);assert(c.x[1]<=2);return(uint32_t)c.x[1];
}
static uint32_t glide(uint32_t now,uint32_t before){Cpu c=fresh(),b;c.x[9]=now;c.x[10]=before;c.x[20]=whole;b=c;f_70011b26e8(&c);kept(&c,&b,1u<<9);return(uint32_t)c.x[9];}
static int second_passed(uint32_t walked){   // main+124e4a8..e4c8: walked % 60 == 0
 Cpu c=fresh(),b;c.x[8]=walked;c.x[9]=0xeeeeeeef;b=c;f_700124e4b8(&c);kept(&c,&b,1u<<9|1u<<11);
 uint32_t w=(uint32_t)c.x[9];return(w>>2|w<<30)<=0x4444444;
}
static int choose(uint32_t now,uint32_t n){   // main+121333c..3344: now % (60 n) == 0
 Cpu c=fresh(),b;c.x[9]=n*60;c.x[12]=now/(n*60);c.x[19]=now;b=c;f_7001213340(&c);kept(&c,&b,1u<<9|1u<<12);return(uint32_t)c.x[9]==0;
}

static u128 lane(float f){uint32_t u;memcpy(&u,&f,4);return u;}
static float flt(u128 v){uint32_t u=(uint32_t)v;float f;memcpy(&f,&u,4);return f;}
// main+1248fa0..8fe8: is a unit that moved `moved` in this update blocked? part: the update's ticks (main+2896724), pace: its own factor
static int blocked(float moved,float speed,float part,float pace){
 memcpy((uint8_t*)(uintptr_t)0x7002896724ull,&part,4);
 Cpu c=fresh(),b;c.v[0]=lane(1.0f*part*pace);b=c;f_7001248fa4(&c);kept_v(&c,&b,1u<<8|1u<<9,1u|1u<<16);
 const float length=speed*(float)(uint32_t)((uint32_t)c.x[8]*2);   // main+1246954
 c=fresh();c.v[0]=lane(length);b=c;f_7001248fc4(&c);kept_v(&c,&b,1u<<9,1u|1u<<2);
 return moved*moved<flt(c.v[0]);
}
static void blocked_units(int fixed){
 static const float part[]={1,2,.5f,2.f/3,.6f,.5022f,1.25f};
 for(unsigned i=0;i<7;i++)for(int pace=1;pace<3;pace++){
  const float t=part[i],v=7;   // v a tick: held by a wall, pushed back, as fast as it can, thrown
  if(fixed||t==1||t==2){assert(blocked(0.01f,v,t,(float)pace)&&blocked(v*t*(float)pace*.9f,v,t,(float)pace)&&!blocked(v*t*(float)pace*2.2f,v,t,(float)pace));}
  else if(t<1&&pace==1)assert(!blocked(0.01f,v,t,1));   // as the game has it: never blocked
 }
}

typedef struct{uint32_t updates,ticks,timer,cancels,seconds,choices,glided;}Run;
// `updates` updates of a battle; steps[]: whole ticks in turn. Paused from update p0 to p1 (the clock returns before it adds).
static Run play(const uint32_t *steps,unsigned n,unsigned updates,float part,unsigned p0,unsigned p1){
 Run r={0};Battle t={.now=1000,.before=999};
 const float speed=30;float at=0,seen=0;const uint32_t start=t.now;   // a unit that walks `speed` a tick from tick 1000 on
 for(unsigned u=0;u<updates;u++){
  ticks(steps[u%n]);const int paused=u>=p0&&u<p1;r.updates++;
  // the units: they move by the fraction, then the one check a second (distance since the last one against two ticks' way)
  if(!paused){
   at+=speed*part;
   const uint32_t walked=t.now-start;
   if(walked&&second_passed(walked)){r.seconds++;if(walked>=120&&at-seen<speed*(float)(whole*2))r.cancels++;seen=at;}
   if(choose(t.now,2))r.choices++;
  }
  r.timer+=timer_step(&t);
  clock_start(&t);   // the clock, last
  if(!paused){const uint32_t before=t.before;t.now+=whole;r.ticks+=whole;r.glided+=glide(t.now,before);}
 }
 return r;
}
static const uint32_t S60[]={1},S120[]={1,0},S120b[]={0,1},S90[]={1,1,0},S30[]={2},S100[]={1,0,1,1,0},SLOW[]={1,0,1,0,1,0,1,2,0,0,1};
static void rate(const char *name,const uint32_t *s,unsigned n,float part,int fixed){
 unsigned sum=0,twos=0;for(unsigned i=0;i<n;i++){sum+=s[i];twos+=s[i]>1;}
 const unsigned updates=n*1200;Run r=play(s,n,updates,part,~0u,0);
 // the battle's first timer step is not one of the clock's: at most the ticks of one update apart
 const int timers=abs((int)r.timer-(int)r.ticks)<=2;
 // each multiple once; below 60 fps an update of two ticks among others may step over one, which then waits for the next
 const unsigned secs=r.ticks/60,two=(1000+r.ticks)/120-1000/120;
 const int once=twos&&twos<n?r.seconds<=secs&&r.choices<=two:secs-r.seconds<=1&&two-r.choices<=1;
 printf("%s: %u updates, %u ticks, timers %u, checks %u, cancelled %u, choices %u\n",name,r.updates,r.ticks,r.timer,r.seconds,r.cancels,r.choices);
 assert(r.ticks==sum*1200);
 if(fixed){assert(timers&&once&&r.cancels==0&&r.glided==r.ticks);}
 else assert(!timers&&r.cancels>0);   // the report: what the fix is for
}
int main(void){setvbuf(stdout,0,_IONBF,0);
 assert(VirtualAlloc(page,4096,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE)==page);
 uint8_t *const room=(uint8_t*)(uintptr_t)0x7002890000ull;assert(VirtualAlloc(room,65536,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE)==room);   // main+2896724
 blocked_units(1);
 rate("60",S60,1,1,1);rate("30",S30,1,2,1);rate("120",S120,2,.5f,1);rate("120, other phase",S120b,2,.5f,1);
 rate("90",S90,3,2.f/3,1);rate("100",S100,5,.6f,1);rate("uneven",SLOW,11,7.f/11,1);
 // a pause: the timers stop with the clock, whichever update it begins in
 for(unsigned p0=600;p0<606;p0++)for(unsigned s=0;s<4;s++){
  const uint32_t *st=s==0?S60:s==1?S120:s==2?S90:S100;const unsigned n=s==0?1:s==1?2:s==2?3:5;
  Run r=play(st,n,3000,.5f,p0,p0+1200);assert(abs((int)r.timer-(int)r.ticks)<=2);
 }
 // as the game has it: right at 60 and at 30, the timers dead at a steady 120, half as fast at 90, every walk cancelled
 rt_patch_on[2]=0;blocked_units(0);
 rate("60 without",S60,1,1,1);rate("30 without",S30,1,2,1);rate("120 without",S120,2,.5f,0);rate("90 without",S90,3,2.f/3,0);
 {Run r=play(S120,2,12000,.5f,~0u,0);assert(r.timer<=1);}   // the one the battle starts with
 puts("battle clock passed");return 0;
}
'''


def lifted(table, offset, words):
    """The C of a function made of these instructions, with the table's site on its first one when it has one."""
    pc = BASE + offset

    class Module:
        lifter = Lifter(BASE, "c")

        def lift(self, address):
            i = (address - pc) // 4
            return self.lifter.lift(words[i] if i < len(words) else 0xD65F03C0, address)

    sites = table.for_module("main", BASE)
    lines, refs = gen.Emitter(Module(), {pc}, patched={pc: sites[pc]} if pc in sites else {}).function(pc, pc + 4 * len(words) + 4)
    assert not refs
    return lines


class BattleClockTests(unittest.TestCase):
    def table(self):
        return patches.load(ROOT / "recomp/patches-hwaoi196608-rate.txt", [("main", BASE, 0x29a0000)])

    def test_the_sites_belong_to_the_ticks(self):
        table = self.table()
        k = [n for n, _, _ in table.sets].index("hwaoi_ticks")
        for site in SITES:
            self.assertEqual(table.sites["main"][site][0], k, hex(site))
        self.assertNotIn(TIMER, table.sites["main"])

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_a_battle_counts_every_tick_at_any_rate(self):
        table = self.table()
        functions = [line for site in SITES for line in lifted(table, site, [table.sites["main"][site][2]])]
        functions += lifted(table, TIMER, TIMER_WORDS)
        source = SOURCE.replace("@FUNCTIONS@", "\n".join(functions))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clock.c"
            path.write_text(source)
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                built = subprocess.run([str(aod_toolchain.CLANG), opt, "-march=x86-64-v3", "-I", str(ROOT / "runtime"), str(path), "-o",
                                        str(exe)], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertIn("battle clock passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
