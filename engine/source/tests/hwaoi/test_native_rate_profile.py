"""Exact-build refusal and execution of the production scheduler-rate selector."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "recomp")]
import hwaoi
import patches
import gen
from lifter import Lifter


class NativeRateProfileTests(unittest.TestCase):
    def table(self):
        return patches.load(ROOT / "recomp/patches-hwaoi196608-rate.txt",
                            [("main", 0x7000000000, 0x29a0000)])

    def test_exact_main_and_instruction_required(self):
        words = {off: row[2] for off, row in self.table().sites["main"].items()}
        class Module:
            sha256 = json.loads(hwaoi.PROFILE.read_text())["modules"]["main"]
            def code(self, address, size):
                assert size == 4
                return struct.pack("<I", words[address])
        module = Module()
        with patch("hwrecomp.nso.Nso", return_value=module):
            self.assertTrue(hwaoi.rate_profile(Path("unused")).is_file())
            for address in words:
                words[address] ^= 1
                with self.assertRaisesRegex(ValueError, "instruction mismatch"):
                    hwaoi.rate_profile(Path("unused"))
                words[address] ^= 1
            module.sha256 = "0" * 64
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                hwaoi.rate_profile(Path("unused"))

    def test_decoded_selector_uses_no_flags_and_stays_opt_in(self):
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        self.assertEqual(table.sets, [("hwaoi_rate", "TOTK_RATE_UNLOCK", 0), ("hwaoi_step", "TOTK_RATE_UNLOCK", 0),
                                      ("hwaoi_ticks", "TOTK_RATE_UNLOCK", 0)])
        pc = 0x70006c281c
        _, words = table.for_module("main", 0x7000000000)[pc]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM); dis.detail = True
        ins = [next(dis.disasm(struct.pack("<I", word), pc)) for word in words]
        self.assertEqual([i.mnemonic for i in ins], ["ldr", "adrp", "ldr", "eor", "clz", "lsr", "neg", "eor", "and", "eor"])
        self.assertTrue(all(not i.update_flags for i in ins))
        self.assertEqual(ins[0].reg_name(ins[0].operands[1].mem.base), "x27")
        self.assertEqual(ins[0].operands[1].mem.disp, 0x30)
        self.assertEqual(ins[1].operands[1].imm, table.page)
        self.assertEqual(ins[2].operands[1].mem.disp, 0xb0)
        self.assertEqual(ins[3].operands[2].imm, 60)
        self.assertEqual(ins[5].operands[2].imm, 5)

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_lifted_selector_exhaustive_inputs_and_preserved_state(self):
        table = self.table(); pc = 0x70006c281c
        class Module:
            lifter = Lifter(0x7000000000, "c")
            def lift(self, address):
                return self.lifter.lift(0xb9403368 if address == pc else 0xd65f03c0, address)
        emitter = gen.Emitter(Module(), {pc}, patched=table.for_module("main", 0x7000000000))
        lines, refs = emitter.function(pc, pc + 8)
        self.assertFalse(refs)
        source = r'''
#include <windows.h>
#include <assert.h>
#include <stdio.h>
#include "cpu.h"
#include "simd.h"
volatile int g_fnprof=0;uint8_t rt_patch_on[1];
void fnprof_hit(uint64_t a,uint64_t b,uint64_t d){(void)a;(void)b;(void)d;}
''' + "\n".join(lines) + r'''
static unsigned checks;
static uint8_t node[64] __attribute__((aligned(16)));
static void check(uint32_t original,uint32_t target,int enabled){
 Cpu c,before;memset(&c,0xa5,sizeof c);c.x[27]=(uintptr_t)node;c.nzcv=0x90000000;
 memcpy(node+0x30,&original,4);*(uint32_t*)(uintptr_t)0x70029a00b0ull=target;
 rt_patch_on[0]=(uint8_t)enabled;before=c;f_70006c281c(&c);
 assert(c.x[8]==(enabled&&original==60?target:original));
 for(unsigned i=0;i<32;i++)if(i!=8&&(!enabled||(i!=9&&i!=10)))assert(c.x[i]==before.x[i]);
 assert(c.sp==before.sp&&c.pc==before.pc&&c.nzcv==before.nzcv);
 assert(c.fpcr==before.fpcr&&c.fpsr==before.fpsr&&!memcmp(c.v,before.v,sizeof c.v));checks++;
}
int main(void){
 void *page=VirtualAlloc((void*)(uintptr_t)0x70029a0000ull,4096,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE);assert(page);
 const uint32_t rates[]={30,60,90,120},edges[]={0x7fffffff,0x80000000,0xffffffc3,0xffffffff};
 for(unsigned r=0;r<4;r++)for(int enabled=0;enabled<2;enabled++){
  for(uint32_t original=0;original<65536;original++)check(original,rates[r],enabled);
  for(unsigned i=0;i<4;i++)check(edges[i],rates[r],enabled);
 }
 assert(checks==524320);VirtualFree(page,0,MEM_RELEASE);puts("524320 native selector cases passed");
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rate.c"; path.write_text(source)
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                built = subprocess.run([str(aod_toolchain.CLANG), opt, "-march=x86-64-v3", "-I", str(ROOT / "runtime"),
                                        str(path), "-o", str(exe)], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertIn("524320 native selector cases passed", run.stdout)

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_inherited_and_fixed_steps_preserve_time_scale_and_live_state(self):
        table = self.table(); base = 0x7000000000
        functions = []
        for offset in (0x6c2b50, 0x6c2b80):
            pc = base + offset
            word = table.sites["main"][offset][2]
            class Module:
                lifter = Lifter(base, "c")
                def lift(self, address):
                    return self.lifter.lift(word if address == pc else 0xd65f03c0, address)
            emitter = gen.Emitter(Module(), {pc}, patched=table.for_module("main", base))
            lines, refs = emitter.function(pc, pc + 8)
            self.assertFalse(refs)
            functions.extend(lines)
        source = r'''
#include <windows.h>
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "cpu.h"
#include "simd.h"
volatile int g_fnprof=0;uint8_t rt_patch_on[3];
void fnprof_hit(uint64_t a,uint64_t b,uint64_t d){(void)a;(void)b;(void)d;}
''' + "\n".join(functions) + r'''
static unsigned checks;
static uint32_t bits(float f){uint32_t u;memcpy(&u,&f,4);return u;}
static uint8_t *const page=(uint8_t*)(uintptr_t)0x70029a0000ull;
static const float modes[4][3]={{0,0,1},{2,2,0},{60.0f/90,2,0},{.5f,2,0}}; // 60, 30, 90 and 120 (frame_rate.c)
static void check(uint32_t original,float seconds,float parent,int enabled,int inherited,const float m[3]){
 Cpu c,before;uint8_t node[64]={0},owner[64]={0};memset(&c,0xa5,sizeof c);
 c.x[8]=(uintptr_t)owner;c.x[10]=(uintptr_t)node;c.nzcv=0x90000000;c.fpcr=0;c.fpsr=0;
 c.x[26]=31250000;c.x[28]=1000000000;c.x[0]=c.x[28]+(uint64_t)(seconds*c.x[26]);
 memcpy(node+0x30,&original,4);memcpy(owner+0x3c,&parent,4);
 float hz=original>1?(float)original:1.0f;
 c.v[0]=bits(hz);c.v[1]=bits(1.0f);
 float elapsed=(float)((double)(c.x[0]-c.x[28])/(double)c.x[26]);
 float ratio=elapsed*60.0f,ticks=ratio;
 memcpy(page+0x108,m,12);memset(page+0x100,0xa5,4);
 if(ticks<m[0])ticks=m[0];
 if(ticks>m[1])ticks=m[1];
 ticks+=m[2];
 rt_patch_on[1]=(uint8_t)enabled;before=c;
 if(inherited)f_70006c2b50(&c);else f_70006c2b80(&c);
 float expected=inherited?parent:1.0f/hz;
 if(enabled)expected*=original==60?ticks:1.0f;
 // the length of the update is left for the tick latch, whatever the node's rate
 assert(*(uint32_t*)(page+0x100)==(enabled?bits(ratio):0xa5a5a5a5u));assert(!memcmp(page+0x108,m,12));
 if((uint32_t)c.v[0]!=bits(expected))fprintf(stderr,"step mismatch: hz=%u seconds=%.9g parent=%.9g enabled=%d inherited=%d actual=%08x expected=%08x\n",original,seconds,parent,enabled,inherited,(uint32_t)c.v[0],bits(expected));
 assert((uint32_t)c.v[0]==bits(expected));assert(!(c.v[0]>>32));
 for(unsigned i=0;i<32;i++){
  if(!enabled||(i!=8&&i!=12&&i!=13))assert(c.x[i]==before.x[i]);
  if(i!=0&&(!enabled||(i!=1&&i!=2)))assert(c.v[i]==before.v[i]);
 }
 assert(c.sp==before.sp&&c.pc==before.pc&&c.nzcv==before.nzcv);
 assert(c.fpcr==before.fpcr&&c.fpsr==before.fpsr);checks++;
}
int main(void){
 assert(VirtualAlloc(page,4096,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE)==page);
 const float seconds[]={1.0f/30,1.0f/60,1.0f/90,1.0f/120,.011f,1.0f/15,0,.25f,1};
 const float scales[]={0,.25f,.5f,1,2,-1};
 const uint32_t edges[]={0x7fffffff,0x80000000,0xffffffc3,0xffffffff};
 for(unsigned k=0;k<4;k++)for(unsigned t=0;t<9;t++)for(unsigned s=0;s<6;s++)for(int enabled=0;enabled<2;enabled++)
 for(int inherited=0;inherited<2;inherited++){
  for(uint32_t hz=0;hz<1024;hz++)check(hz,seconds[t],scales[s]/60.0f,enabled,inherited,modes[k]);
  for(unsigned e=0;e<4;e++)check(edges[e],seconds[t],scales[s]/60.0f,enabled,inherited,modes[k]);
 }
 VirtualFree(page,0,MEM_RELEASE);printf("%u independent step cases passed\n",checks);return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "step.c"; path.write_text(source)
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                built = subprocess.run([str(aod_toolchain.CLANG), opt, "-march=x86-64-v3", "-I", str(ROOT / "runtime"),
                                        str(path), "-o", str(exe)], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("888192 independent step cases passed", result.stdout)

    @unittest.skipUnless(os.name == "nt", "Windows native semantic fixture")
    def test_tick_latch_action_table_and_hand_written_readers(self):
        table = self.table(); base = 0x7000000000
        functions = []
        for offset, (k, _, word) in sorted(table.sites["main"].items()):
            if table.sets[k][0] != "hwaoi_ticks":
                continue
            pc = base + offset
            class Module:
                lifter = Lifter(base, "c")
                def lift(self, address, word=word, pc=pc):   # tst is followed by cset w0,eq: its flags are live
                    tail = [0x1a9f17e0, 0xd65f03c0] if word == 0x7200051f else [0xd65f03c0]
                    return self.lifter.lift(word if address == pc else tail[(address - pc) // 4 - 1], address)
            end = pc + (12 if word == 0x7200051f else 8)
            lines, refs = gen.Emitter(Module(), {pc}, patched={pc: table.for_module("main", base)[pc]}).function(pc, end)
            self.assertFalse(refs)
            functions.extend(lines)
        source = r'''
#include <windows.h>
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "cpu.h"
#include "simd.h"
volatile int g_fnprof=0;uint8_t rt_patch_on[3]={0,0,1};
void fnprof_hit(uint64_t a,uint64_t b,uint64_t d){(void)a;(void)b;(void)d;}
''' + "\n".join(functions) + r'''
static uint8_t *const page=(uint8_t*)(uintptr_t)0x70029a0000ull;
static uint32_t bits(float f){uint32_t u;memcpy(&u,&f,4);return u;}
static float flt(uint64_t v){uint32_t u=(uint32_t)v;float f;memcpy(&f,&u,4);return f;}
static void words(float lo,float hi,float fixed){const float w[3]={lo,hi,fixed};memcpy(page+0x108,w,12);}
static void kept(const Cpu *c,const Cpu *b,unsigned xs,unsigned vs){
 for(unsigned i=0;i<32;i++){if(!(xs>>i&1))assert(c->x[i]==b->x[i]);if(!(vs>>i&1))assert(c->v[i]==b->v[i]);}
 assert(c->sp==b->sp&&c->pc==b->pc&&c->nzcv==b->nzcv&&c->fpcr==b->fpcr);
}
static Cpu fresh(void){Cpu c;memset(&c,0xa5,sizeof c);c.nzcv=0x60000000;c.fpcr=0;c.fpsr=0;return c;}
static uint32_t whole;static float part;
static void latch(float ratio,uint32_t interval){   // one update
 uint32_t word[2]={77,77},requested=interval;Cpu c=fresh(),b;
 memcpy(page+0x100,&ratio,4);c.x[8]=(uintptr_t)word;c.x[9]=(uintptr_t)&requested;b=c;
 f_7001af5b18(&c);kept(&c,&b,1u<<10|1u<<19,7);
 assert(word[0]==77&&requested==interval);whole=(uint32_t)c.x[19];part=flt(word[1]);
 assert(*(uint32_t*)(page+0x114)==whole);
}
static uint32_t add(unsigned site,uint32_t hold,uint32_t ticks){   // the action table's four sites
 Cpu c=fresh(),b;c.x[15]=hold;c.x[8]=hold;c.x[20]=ticks;b=c;
 if(site==0){f_700141f160(&c);kept(&c,&b,3u<<16,0);}
 else if(site==1){f_700141f17c(&c);kept(&c,&b,3u<<16,0);}
 else if(site==2){f_700141f298(&c);kept(&c,&b,3u<<8,0);}
 else{f_700141f2b8(&c);kept(&c,&b,3u<<8,0);}
 return (uint32_t)c.x[site<2?16:8];
}
int main(void){
 assert(VirtualAlloc(page,4096,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE)==page);
 // 60: the interval, whatever the clock measured; nothing left over
 words(0,0,1);
 for(unsigned i=0;i<1000;i++){latch(.2f+.01f*(float)i,1+i%2);assert(whole==1+i%2&&part==(float)(1+i%2)&&!*(uint32_t*)(page+0x104));}
 // 30: two ticks an update, with one or two players
 words(2,2,0);
 for(unsigned i=0;i<100;i++){latch(.5f+.05f*(float)i,1+i%2);assert(whole==2&&part==2);}
 // 120 exact: a whole tick every other update
 words(.5f,2,0);
 for(unsigned i=0;i<1000;i++){latch(.5f,1);assert(whole==(i&1)&&part==.5f);}
 // 90: two whole ticks in three updates
 words(60.0f/90,2,0);double sum=0;unsigned n=0;
 for(unsigned i=0;i<9000;i++){latch(60.0f/90,1);n+=whole;assert(whole<=1);}
 assert(n>=5999&&n<=6001);
 // real frames: never shorter than the target's period, never longer than two ticks, no time lost
 words(.5f,2,0);sum=0;n=0;unsigned seed=1;
 for(unsigned i=0;i<20000;i++){
  seed=seed*1103515245u+12345u;float r=(float)(seed>>16&0x7fff)/8000.0f;latch(r,1);
  float want=r<.5f?.5f:r>2?2:r;assert(part==want&&whole<=3);n+=whole;sum+=part;
  assert(fabs(sum-(double)n)<1.5);
 }
 latch(2.0f,2);assert(part==2); // two players at their own 30 updates a second under a target of 120
 // the action table: ticks while held, 0 only in the update of the press; falling while up, -1 only in the release's
 for(uint32_t t=0;t<3;t++)for(uint32_t h=0;h<9;h++){
  assert(add(0,h,t)==(h+t?h+t:1));assert(add(2,h,t)==(h+t?h+t:1));
  uint32_t up=0u-1u-h,down=up-t==0xffffffffu?0xfffffffeu:up-t;
  assert(add(1,up,t)==down);assert(add(3,up,t)==down);
 }
 // a held action repeats every 4 ticks from the 16th, once for each hold value: not in an update without a whole tick
 for(uint32_t t=0;t<3;t++)for(uint32_t h=16;h<40;h++)for(int k=0;k<2;k++){
  Cpu q=fresh(),o;q.x[8]=h;memcpy(page+0x114,&t,4);o=q;if(k)f_700141ea80(&q);else f_700141e690(&q);
  o.nzcv=q.nzcv;kept(&q,&o,3u<<8|1,0);assert(q.x[0]==(t&&!(h&3)));
 }
 // work shared out by the battle's counters: the remainder, or one no index has in an update without a whole tick
 for(uint32_t t=0;t<3;t++)for(uint32_t n=0;n<500;n++){
  Cpu q=fresh(),o;uint32_t r=n%60|(t?0:64);memcpy(page+0x114,&t,4);
  q.x[10]=n;q.x[11]=n/60;q.x[13]=60;o=q;f_70011d3b50(&q);kept(&q,&o,1u<<10|1u<<16,0);assert(q.x[10]==r);
  q=fresh();q.x[9]=n;q.x[11]=60;q.x[12]=n/60;o=q;f_7001215660(&q);kept(&q,&o,1u<<11|1u<<13,0);assert(q.x[11]==r);
  q=fresh();q.x[8]=n;q.x[9]=n/60;q.x[10]=60;o=q;f_700121659c(&q);kept(&q,&o,3u<<8,0);assert(q.x[8]==r);
  q=fresh();q.x[14]=n*0x38e38e39u;o=q;f_700123f008(&q);kept(&q,&o,1u<<14|1u<<16,0);
  assert(((uint32_t)q.x[14]<=0x38e38e3u)==(t&&n%72==0));
 }
 uint32_t word[2]={1,bits(.5f)};Cpu c,b;
 c=fresh();b=c;f_70011d3c04(&c);kept(&c,&b,0,0);
 c=fresh();c.x[10]=41;c.x[9]=1;c.x[8]=0;b=c;f_70011d05c4(&c);kept(&c,&b,1u<<10,0);assert(c.x[10]==41);
 c=fresh();c.x[28]=(uintptr_t)word;b=c;f_7000eafaa8(&c);kept(&c,&b,0,2);assert(c.v[1]==bits(.5f));
 c=fresh();c.v[1]=bits(.25f);b=c;f_7000eafab8(&c);kept(&c,&b,0,6);assert(c.v[1]==bits(4));
 c=fresh();c.x[9]=1000;c.x[11]=word[1];b=c;f_7001714bdc(&c);kept(&c,&b,0,0);f_7001714be0(&c);kept(&c,&b,0,3);assert(c.v[0]==bits(500));
 // switched off, the original instructions
 rt_patch_on[2]=0;
 {uint32_t w[2]={0,77},q=2;c=fresh();c.x[8]=(uintptr_t)w;c.x[9]=(uintptr_t)&q;b=c;f_7001af5b18(&c);kept(&c,&b,1u<<19,0);assert(c.x[19]==2&&w[1]==77);}
 assert(add(0,0,0)==0&&add(1,0xffffffffu,0)==0xffffffffu);
 VirtualFree(page,0,MEM_RELEASE);puts("tick latch and readers passed");return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ticks.c"; path.write_text(source)
            for opt in ("-O0", "-O2"):
                exe = path.with_suffix(".exe")
                built = subprocess.run([str(aod_toolchain.CLANG), opt, "-march=x86-64-v3", "-I", str(ROOT / "runtime"),
                                        str(path), "-o", str(exe)], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("tick latch and readers passed", result.stdout)

    def test_derived_lines_follow_the_module_and_refuse_anything_else(self):
        self.assertEqual(patches.reloaded(0xbd400121, 4), 0xbd400521)        # ldr s1,[x9] -> [x9,#4]
        self.assertEqual(patches.reloaded(0xb9472108, -120), 0xb946a908)     # ldr w8,[x8,#0x720] -> #0x6a8
        self.assertEqual(patches.reloaded(0xb9400129, -120), 0xb8588129)     # ldr w9,[x9] -> ldur w9,[x9,#-0x78]
        self.assertEqual(patches.reloaded(0xbd4002a0, -120), 0xbc5882a0)     # ldr s0,[x21] -> ldur s0
        for word in (0xf9400121, 0xb9000121, 0x79400121, 0xfd400121, 0xd503201f, 0xb8404521):   # x, str, ldrh, d, nop, post-index
            self.assertIsNone(patches.reloaded(word, 4))
        self.assertIsNone(patches.reloaded(0xb9400129, -300))
        self.assertEqual(patches.unconverted(0x7e21d821), 0x1e204021)        # ucvtf s1,s1 -> fmov s1,s1
        self.assertEqual(patches.unconverted(0x5e21d980), 0x1e204180)        # scvtf s0,s12
        self.assertEqual(patches.unconverted(0x1e230101), 0x1e270101)        # ucvtf s1,w8 -> fmov s1,w8
        self.assertEqual(patches.unconverted(0x1e220121), 0x1e270121)
        for word in (0x7e61d821, 0x1e630101, 0x9e230101, 0x1e204021, 0x1ee30101):               # d, from x, fmov
            self.assertIsNone(patches.unconverted(word))

        class Module:
            base = 0x7000000000
            words = {0x10: 0xbd400121, 0x14: 0x7e21d821, 0x18: 0xb9472108}
            def in_text(self, a): return 0 <= a - self.base < 0x100
            def word(self, a): return self.words.get(a - self.base, 0xd503201f)
        layout = [("main", 0x7000000000, 0x1000)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.txt"
            path.write_text("set t ENV 0\nreload t main 4 10\nisfloat t main 14\nreload t main -120 18\n")
            table = patches.load(path, layout)
            self.assertEqual(table.sites, {})
            patches.check(table, Module(), "main"); patches.check(table, Module(), "main")
            self.assertEqual(table.for_module("main", 0x7000000000),
                             {0x7000000010: (0, [0xbd400521]), 0x7000000014: (0, [0x1e204021]), 0x7000000018: (0, [0xb946a908])})
            for text, error in (("reload t main 4 14\n", "not an instruction for reload"), ("isfloat t main 10\n", "not an instruction"),
                                ("reload t main 4 100\n", "outside .text")):
                path.write_text("set t ENV 0\n" + text)
                with self.assertRaisesRegex(patches.PatchError, error):
                    patches.check(patches.load(path, layout), Module(), "main")
            for text in ("reload t main 4 10 10\n", "reload t main 4 10\nisfloat t main 10\n",
                         "site t main 10 bd400121 bd400521\nreload t main 4 10\n", "reload t main 4 10\nsite t main 10 bd400121 bd400521\n"):
                path.write_text("set t ENV 0\n" + text)
                with self.assertRaisesRegex(patches.PatchError, "patched twice"):
                    patches.load(path, layout)
            for text in ("reload u main 4 10\n", "reload t sdk 4 10\n", "isfloat t main\n"):
                path.write_text("set t ENV 0\n" + text)
                with self.assertRaises(patches.PatchError):
                    patches.load(path, layout)

    def test_tick_table_is_whole_and_counted(self):
        self.assertTrue(hwaoi.ticks_profile(Path("unused")).is_file())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "combined.txt"
            path.write_text("\n".join((ROOT / f"recomp/patches-hwaoi196608-{n}.txt").read_text(encoding="utf-8")
                                      for n in ("display", "rate", "ticks")), encoding="utf-8")
            table = patches.load(path, [("main", 0x7000000000, 0x29a0000)])   # no address in two lines
        self.assertEqual(len(table.derived["main"]), sum(hwaoi.TICK_LINES.values()))
        ticks = [n for n, _, _ in table.sets].index("hwaoi_ticks")
        self.assertEqual({k for k, _, _ in table.derived["main"].values()}, {ticks})
        text = (ROOT / "recomp/patches-hwaoi196608-ticks.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp, patch.object(hwaoi, "ROOT", Path(tmp)):
            (Path(tmp) / "recomp").mkdir()
            for changed in (text.replace("00dbbcc8 ", "", 1), text + "reload hwaoi_ticks main 4 00dbbcc8\n",
                            text + "site hwaoi_ticks main 00000010 d503201f d503201f\n", text.replace("main -120", "main -116", 1)):
                (Path(tmp) / "recomp/patches-hwaoi196608-ticks.txt").write_text(changed, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "tick profile"):
                    hwaoi.ticks_profile(Path("unused"))

    def test_incomplete_or_stale_generation_cannot_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp); inputs = out / "hwaoi-input.json"; inputs.write_text('{"profile":"fixture"}')
            with self.assertRaisesRegex(ValueError, "missing"):
                hwaoi.require_successful_generation(out)
            record = {"status": "generating", "input_sha256": hwaoi.sha256(inputs)}
            (out / "hwaoi-generation.json").write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, "incomplete"):
                hwaoi.require_successful_generation(out)
            record["status"] = "pass"; (out / "hwaoi-generation.json").write_text(json.dumps(record))
            hwaoi.require_successful_generation(out)
            inputs.write_text('{"profile":"different"}')
            with self.assertRaisesRegex(ValueError, "different inputs"):
                hwaoi.require_successful_generation(out)


if __name__ == "__main__":
    unittest.main()
