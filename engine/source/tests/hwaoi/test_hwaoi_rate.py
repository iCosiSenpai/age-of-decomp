"""Original rate-period cases; gameplay speed remains a separate runtime check."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT=Path(__file__).resolve().parents[2]
CC=aod_toolchain.GPU_CC
sys.path.insert(0,str(ROOT/"tests"))
from nvn2_compute_c0_test import function


@unittest.skipUnless(CC.is_file(),"C compiler required (aod_toolchain.GPU_CC)")
class HwaoiRateTests(unittest.TestCase):
    def test_native_step_profile_guard_and_live_rate_word(self):
        source = r'''
#include <assert.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include "frame_rate.c"
const int rt_game_version=0;
uint64_t rt_guest_start_ns;unsigned rt_trace;
static uint8_t page[4096];static unsigned version=1;static const char *rate="60";
static int has_step=1,has_ticks=1,rate_on=1,player=0,at60=0,coop=0;
static void ticks(float lo,float hi,float fixed){ // the words the scheduler's step and the tick latch read
 float w[3];memcpy(w,page+0x108,sizeof w);assert(w[0]==lo&&w[1]==hi&&w[2]==fixed);
}
const char *cfg_get(const char *key){
 if(!strcmp(key,"TOTK_RATE_UNLOCK"))return player||at60?NULL:"1";
 if(!strcmp(key,"TOTK_FPS_LIMIT"))return rate;
 return NULL;
}
const char *cfg_value(const char *key){const char *v=cfg_get(key);return v?v:"60";}
int cfg_bool(const char *key){assert(!strcmp(key,"TOTK_COOP_60"));return coop;}
int cfg_int(const char *key){(void)key;return 0;}
unsigned cfg_version(void){return version;}
int rt_patch_set(const char *name){
 if(player)return -1;
 return !strcmp(name,"hwaoi_rate")?0:!strcmp(name,"hwaoi_step")&&has_step?1:!strcmp(name,"hwaoi_ticks")&&has_ticks?2:-1;
}
int rt_patch_enabled(int set){return at60?0:set==0?rate_on:set==1||set==2;}
void *rt_patch_page(void){return page;}
void rt_patch_disable(int set){(void)set;assert(0);}
void rt_patch_switch(int set,int on){(void)set;(void)on;assert(0);}
double gfx_window_refresh_hz(void){return 60;}
uint64_t kern_now_ns(void){return 0;}
int plat_mem_read(uint64_t a,void *out,size_t n){(void)a;(void)out;(void)n;assert(0);return 0;}
void rt_log(const char *fmt,...){(void)fmt;}
void rt_fatal(const char *fmt,...){(void)fmt;exit(73);}
int main(int argc,char **argv){
 assert(argc==2);if(!strcmp(argv[1],"stale"))has_step=0;
 if(!strcmp(argv[1],"no_ticks"))has_ticks=0;
 if(!strcmp(argv[1],"step_only"))rate_on=0;
 if(!strcmp(argv[1],"player"))player=1; // a game built before the rate profile was in every game
 if(!strcmp(argv[1],"at60"))at60=1;     // built with it, and a developer turned the sets off (RATE_UNLOCK=0)
 memset(page,0xa5,sizeof page);frame_step_init();
 if(player||at60){ // 30 or 60; a faster limit waits for a restart, an unknown value plays at 60: nothing stops the game
  assert(!frame_step_native_rate());assert(frame_step_fast_rates()==at60);
  const char *in[]={"30","60","90","120","45","144","30"};
  const uint64_t cap[]={33333333,16666667,16666667,16666667,16666667,16666667,33333333};const int restart[]={0,0,1,1,0,0,0};
  for(unsigned r=0;r<7;r++){rate=in[r];version++;assert(frame_step_cap_ns()==cap[r]);assert(frame_step_restart_needed()==(at60&&restart[r]));}
  for(unsigned i=0;i<sizeof page;i++)assert(page[i]==0xa5);
  puts("player rates passed");return 0;
 }
 assert(has_step&&has_ticks&&rate_on);ticks(0,0,1);
 assert(!frame_step_realtime()&&frame_step_native_rate()&&frame_step_fast_rates()); // node clock, no borrowed host/TotK clock
 uint64_t now=1000000000;frame_step_present(now,1);
 const char *rates[]={"30","60","90","120","144","60"};   // started fast: every limit applies at once, an unknown one is 60
 const unsigned hz[]={30,60,90,120,60,60};
 for(unsigned r=0;r<6;r++){
  rate=rates[r];version++;frame_step_cap_ns();assert(!frame_step_restart_needed());
  assert(*(uint32_t*)(page+0xb0)==hz[r]);
  // 60: one interval an update, whatever the clock says; 30: two ticks; above: the measured length, at most two ticks
  if(hz[r]==60)ticks(0,0,1);else if(hz[r]==30)ticks(2,2,0);else ticks(60.0f/(float)hz[r],2,0);
  frame_step_present(now,1);
  for(unsigned i=0;i<8;i++){now+=1000000000/hz[r];frame_step_present(now,1);}
 }
 // Presents and loading gaps never write a guessed step into another game's
 // patch words. Only the native scheduler's target word and the three tick words are host-controlled.
 now+=1000000000;frame_step_present(now,1);
 for(unsigned i=0;i<sizeof page;i++)if((i<0xb0||i>=0xb4)&&(i<0x108||i>=0x114))assert(page[i]==0xa5);
 // COOP_60 (GitHub #140): with two players at 60 an update lasts as long as it took, 1 to 2 ticks; with one player, or
 // without the choice, it is the game's own interval. At 30 and above 60 the players change nothing.
 ticks(0,0,1);frame_step_players(2);ticks(0,0,1);frame_step_players(1);
 coop=1;frame_step_players(1);ticks(0,0,1);frame_step_players(2);ticks(1,2,0);frame_step_players(2);ticks(1,2,0);
 rate="30";version++;frame_step_cap_ns();ticks(2,2,0);rate="120";version++;frame_step_cap_ns();ticks(0.5f,2,0);
 rate="60";version++;frame_step_cap_ns();ticks(1,2,0);frame_step_players(1);ticks(0,0,1);
 // A PC that does not make 60 pictures a second (GitHub #155): the updates follow the clock while it lasts. now: the
 // display times as the pacer gives them.
 #define SHOW(n,ms) for(int i=0;i<(n);i++){now+=(uint64_t)((ms)*1e6);frame_step_present(now,1);}
 coop=0;frame_step_players(1);SHOW(300,16.6667);ticks(0,0,1);
 for(int i=0;i<20;i++){SHOW(1,25);SHOW(1,8.3334);SHOW(40,16.6667);}ticks(0,0,1);  // late pictures that are made up for
 SHOW(3,400);ticks(0,0,1);SHOW(100,16.6667);ticks(0,0,1);     // a loading's gaps
 SHOW(40,25);ticks(1,2,0);                                   // 40 a second
 SHOW(200,16.6667);ticks(1,2,0);SHOW(100,16.6667);ticks(0,0,1);  // 60 again: for four seconds first
 SHOW(40,17.3);ticks(1,2,0);SHOW(400,16.8);ticks(1,2,0);SHOW(400,16.6667);ticks(0,0,1); // 58 a second is less than 60
 SHOW(40,55);ticks(1,2,0);frame_step_players(2);ticks(0,0,1);frame_step_players(1);ticks(1,2,0); // two at the game's own 30
 rate="30";version++;frame_step_cap_ns();ticks(2,2,0);rate="120";version++;frame_step_cap_ns();ticks(0.5f,2,0);SHOW(50,25);ticks(0.5f,2,0);
 rate="60";version++;frame_step_cap_ns();SHOW(500,16.6667);ticks(0,0,1);
 for(unsigned i=0;i<sizeof page;i++)if((i<0xb0||i>=0xb4)&&(i<0x108||i>=0x114))assert(page[i]==0xa5);
 puts("native step guard and live rate word passed");return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="hwaoi-measured-step-") as tmp:
            folder=Path(tmp); path=folder/"fixture.c";path.write_text(source,encoding="utf-8")
            (folder/"layout.h").write_text("#define MOD_MAIN_BASE 0x7000000000ull\n",encoding="ascii")
            for opt in ("-O0","-O2"):
                exe=folder/"fixture.exe"
                result=subprocess.run([str(CC),opt,"-march=x86-64-v3","-I",str(ROOT/"runtime"),"-I",str(folder),str(path),"-o",str(exe),*aod_toolchain.LIBM],capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                for mode,code in (("good",0),("stale",73),("no_ticks",73),("step_only",73),("player",0),("at60",0)):
                    result=subprocess.run([str(exe),mode],capture_output=True,text=True,timeout=10)
                    self.assertEqual(result.returncode,code,result.stdout+result.stderr)

    def test_actual_present_policy_and_default_behavior(self):
        policy=function((ROOT/"runtime/nvn_api_obj.c").read_text(encoding="utf-8"),"static uint64_t present_period(")
        source=r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
#include "hwaoi_rate.h"
#define RT_TARGET_HWAOI 1
#define VSYNC_HZ 60ull
typedef struct {int interval;} win_t;
static int experiment,realtime,native_rate;static const char *value;
static const char *cfg_get(const char *key){
 if(!strcmp(key,"TOTK_EXPERIMENTAL_RATE"))return experiment ? "1" : NULL;
 assert(!strcmp(key,"TOTK_FPS_LIMIT"));return value;
}
static const char *cfg_value(const char *key){const char *v=cfg_get(key);return v&&*v?v:"60";}
static int frame_step_realtime(void){return realtime;}
static int frame_step_native_rate(void){return native_rate;}
static uint64_t frame_step_cap_ns(void){return 1234567;}
static int64_t plat_xchg64(volatile int64_t *p,int64_t v){int64_t old=*p;*p=v;return old;}
static void rt_log(const char *fmt,...){(void)fmt;}
''' + policy + r'''
int main(void){
 win_t window={2};
 for(int i=-1;i<=4;i++){window.interval=i;uint64_t game=(uint64_t)(i>0?i:1)*1000000000/60;
  assert(present_period(&window)==(game>16666667?game:16666667));}
 realtime=1;window.interval=1;assert(present_period(&window)==16666667); // no borrowed TotK step
 value="30";assert(present_period(&window)==33333333);
 value="120";assert(present_period(&window)==16666667); // without an experiment faster values play at 60
 value="45";assert(present_period(&window)==16666667);value="144";assert(present_period(&window)==16666667);
 experiment=1;
 const char *rates[]={"30","60","90","120"};uint64_t periods[]={33333333,16666667,11111111,8333333};
 for(int i=0;i<4;i++){value=rates[i];assert(present_period(&window)==periods[i]);}
 value="144";assert(present_period(&window)==16666667); // no value ends the game
 experiment=0;native_rate=1;value="120";assert(present_period(&window)==8333333);
 value="45";assert(present_period(&window)==16666667);value="display";assert(present_period(&window)==16666667);
 value=NULL;assert(present_period(&window)==16666667);return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="hwaoi-present-policy-") as temp:
            p=Path(temp)/"fixture.c";p.write_text(source,encoding="utf-8")
            for opt in ("-O0","-O2"):
                exe=Path(temp)/"fixture.exe"
                build=subprocess.run([str(CC),opt,"-Wall","-Wextra","-Werror","-I",str(ROOT/"runtime"),
                    str(p),"-o",str(exe),*aod_toolchain.LIBM],capture_output=True,text=True)
                self.assertEqual(build.returncode,0,build.stderr)
                run=subprocess.run([str(exe)],capture_output=True,text=True,timeout=5)
                self.assertEqual(run.returncode,0,run.stdout+run.stderr)

    def test_every_game_starts_with_the_rate_sets(self):
        source=r'''
#include <assert.h>
#include <stdarg.h>
#include "patches.c"
static const char *unlock,*limit;static int logged;
const char *cfg_get(const char *key){return !strcmp(key,"TOTK_RATE_UNLOCK")?unlock:NULL;}
const char *cfg_value(const char *key){return !strcmp(key,"TOTK_FPS_LIMIT")?limit:"100";}
const CfgMeta *cfg_meta(const char *key){(void)key;return NULL;}
int cfg_bool(const char *key){(void)key;assert(0);return 0;}
int cfg_int(const char *key){(void)key;return 0;}
int plat_mem_commit(uint64_t a,uint64_t n){(void)a;(void)n;return 1;}
void rt_log(const char *fmt,...){(void)fmt;logged++;}
void rt_fatal(const char *fmt,...){(void)fmt;exit(73);}
static void check(const char *u,const char *l,int on){
 unlock=u;limit=l;rt_patches_init();
 assert(rt_patch_enabled(rt_patch_set("hwaoi_rate"))==on&&rt_patch_enabled(rt_patch_set("hwaoi_step"))==on&&rt_patch_enabled(rt_patch_set("hwaoi_ticks"))==on);
 assert(rt_patch_enabled(rt_patch_set("other"))==1);
}
int main(void){
 // at every limit: without them a PC that misses 60 plays in slow motion (GitHub #155)
 check(NULL,"30",1);check(NULL,"60",1);check(NULL,"90",1);check(NULL,"120",1);check(NULL,"144",1);check(NULL,"",1);check("","120",1);
 check("1","60",1);check("1","120",1);check("0","120",0);check("0","60",0);   // a developer's choice wins
 assert(logged==11);
 puts("rate sets passed");return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="hwaoi-rate-sets-") as temp:
            folder=Path(temp);path=folder/"fixture.c";path.write_text(source,encoding="utf-8")
            (folder/"patches.h").write_text('#define RT_PATCH_COUNT 4\n#define RT_PATCH_PAGE 0x70029a0000ull\n'
                '#define RT_PATCH_SETS(X) X(0,other,"TOTK_OTHER",1) X(1,hwaoi_rate,"TOTK_RATE_UNLOCK",0) '
                'X(2,hwaoi_step,"TOTK_RATE_UNLOCK",0) X(3,hwaoi_ticks,"TOTK_RATE_UNLOCK",0)\n',encoding="ascii")
            for opt in ("-O0","-O2"):
                exe=folder/"fixture.exe"
                build=subprocess.run([str(CC),opt,"-I",str(folder),"-I",str(ROOT/"runtime"),str(path),"-o",str(exe),*aod_toolchain.LIBM],capture_output=True,text=True)
                self.assertEqual(build.returncode,0,build.stderr)
                run=subprocess.run([str(exe)],capture_output=True,text=True,timeout=5)
                self.assertEqual(run.returncode,0,run.stdout+run.stderr)
                self.assertIn("rate sets passed",run.stdout)

    def test_periods_and_unsupported_modes(self):
        source=r'''
#include <assert.h>
#include <stdio.h>
#include "hwaoi_rate.h"
int main(void){
 uint64_t out=0;
 const char *rates[]={"30","60","90","120"};
 const uint64_t periods[]={33333333,16666667,11111111,8333333};
 for(int i=0;i<4;i++){assert(hwaoi_rate_period(rates[i],&out));assert(out==periods[i]);}
 assert(hwaoi_rate_period(NULL,&out) && out==periods[1]);
 const char *bad[]={"0","-60","75","90fps","120.0","144","display","999999999999999999999999999999"};
 for(unsigned i=0;i<sizeof bad/sizeof *bad;i++){out=42;assert(!hwaoi_rate_period(bad[i],&out));assert(out==42);assert(!hwaoi_rate_fast(bad[i]));}
 assert(hwaoi_rate_fast("90")&&hwaoi_rate_fast("120")&&!hwaoi_rate_fast("30")&&!hwaoi_rate_fast("60")&&!hwaoi_rate_fast("")&&!hwaoi_rate_fast(NULL));
 puts("rate period checks passed");return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="hwaoi-rate-") as temp:
            p=Path(temp)/"fixture.c";p.write_text(source,encoding="utf-8")
            for opt in ("-O0","-O2"):
                exe=Path(temp)/"fixture.exe"
                build=subprocess.run([str(CC),opt,"-Wall","-Wextra","-Werror","-I",str(ROOT/"runtime"),
                    str(p),"-o",str(exe),*aod_toolchain.LIBM],capture_output=True,text=True)
                self.assertEqual(build.returncode,0,build.stderr)
                run=subprocess.run([str(exe)],capture_output=True,text=True,timeout=5)
                self.assertEqual(run.returncode,0,run.stdout+run.stderr)


if __name__=="__main__":unittest.main()
