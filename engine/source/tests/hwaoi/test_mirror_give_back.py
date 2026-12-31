"""CPU fixture for a whole mirror given back when memory runs short (GitHub #71, vk_memory.c "whole mirrors given back").

0.4.3 gave every Radeon a whole mirror of the game's pool again, 5.3 GB of video memory, and a player's RX 6750 XT then
refused every allocation, a staging buffer of 43 KB included: the game ended while the mirror kept its 5.3 GB. The
production functions are extracted from source and run against a driver that says no. Checked: AMD's largest allocation
(2 GiB) counts, so that its pool is imported in parts and gets a partial mirror; a whole mirror must leave 3 GiB of the
budget (an 8 GB card gets a partial one, 12 GB a whole one); a refused allocation asks for the memory only while there is
a whole mirror; a budget down to what is in use, and a Windows commit nearly used up (with what the page files can grow by
only on a card with no partial mirror, as when the mirror was made: A-206), have to last a second; giving back
destroys the large whole mirrors alone, after their views and before the partial ones are made, and falls back to the import;
a pool the game finalizes meanwhile is let go once; another thread waits for the replay and the GPU first, or gives up;
the replay runs the command that was refused memory once more, and no other one.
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


# The largest allocation is the driver's word, AMD's 2 GiB included: 0.4.3 took none for AMD.
LIMIT = r"""
static const char *part_mb;
const char *cfg_get(const char *k) {CHECK(!strcmp(k,"TOTK_IMPORT_PART_MB"));return part_mb;}
static uint32_t vendor;static uint64_t largest;
VKAPI_ATTR void VKAPI_CALL vkGetPhysicalDeviceProperties2(VkPhysicalDevice d, VkPhysicalDeviceProperties2 *p) {
 (void)d;p->properties.vendorID=vendor;((VkPhysicalDeviceMaintenance3Properties *)p->pNext)->maxMemoryAllocationSize=largest;
}
"""
LIMIT_MAIN = r"""
int main(void) {
 static VkCtx ctx;
 vendor=0x1002;largest=MiB(2048);CHECK(import_limit(&ctx)==MiB(2048));
 vendor=0x10de;largest=MiB(4094);CHECK(import_limit(&ctx)==MiB(4094));largest=0;CHECK(import_limit(&ctx)==UINT64_MAX);
 part_mb="2048";CHECK(import_limit(&ctx)==MiB(2048));part_mb="0";CHECK(import_limit(&ctx)==UINT64_MAX);
 puts("import limit checks passed");return 0;
}
"""
HEAD = r"""
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vk.h"
#include "host.h"
#include "nvn_api.h"
#include "nvn_pool_index.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
#define MiB(n) ((uint64_t)(n) << 20)
"""


def limit_source():
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    return HEAD + LIMIT + function(m, "static uint64_t import_limit(") + LIMIT_MAIN


def source():
    m = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
    x = (ROOT / "runtime/vk_exec.c").read_text(encoding="utf-8")
    records = between(m, "enum { POOL_IMPORT = 1", "static void mirror_forget(PoolRec *r);")
    room = between(m, "enum { BACK_WHOLE = 1", "\n// The job of the submission")
    room += between(m, "#define WHOLE_LARGE ", "static void pool_way(const PoolRec *r, const char *why) {")
    room += between(m, "#define WHOLE_ROOM ", "static int whole_fits(") + function(m, "static int whole_fits(")
    back = between(m, "#define WHOLE_LEFT ", "static void mirror_forget(PoolRec *r) {")
    code = "\n".join((room, back, function(m, "static void mirror_forget(PoolRec *r) {")))
    again = between(x, "        if (__builtin_expect(vk_mem_back_wanted(), 0)", "        if (split_draws >= split_n && !only_binds) maybe_split(ex);")
    return HEAD + records + r'''
static void mirror_forget(PoolRec *r);
static PlatMutex pool_lock;
static uint64_t mirror_gen;
static PoolRec *mlist[8];
static int nm;
static volatile int32_t n_whole;
static volatile int64_t m_live_n, m_live_bytes;
enum { MR_BUDGET };
static char last_log[512], events[256];
static void ev(char c) {size_t n=strlen(events);CHECK(n+2<sizeof events);events[n]=c;events[n+1]=0;}
void rt_log(const char *fmt, ...) {va_list a;va_start(a,fmt);vsnprintf(last_log,sizeof last_log,fmt,a);va_end(a);}
static int held;
void plat_mutex_lock(PlatMutex *m) {CHECK(m==&pool_lock && !held);held=1;}
void plat_mutex_unlock(PlatMutex *m) {CHECK(m==&pool_lock && held);held=0;}
static VkCtx ctx;
VkCtx *vk_ctx(void) {return &ctx;}
static uint64_t used, budget, now = 1000000000ull;static int exact = 1;
int vk_mem_vram(uint64_t *u, uint64_t *b, int *e) {*u=used;*b=budget;*e=exact;return budget!=0;}
uint64_t kern_now_ns(void) {return now;}
static double commit_used = 20000, commit_limit = 57270;
void plat_commit_info(double *p, double *u, double *l) {*p=1;*u=commit_used;*l=commit_limit;}
double plat_commit_growth_mb(void) {return 4000;}
static int recording, hold_ok = 1, hold;
uint64_t vk_exec_recording_fence(void) {return recording ? 7 : 0;}
int vk_sync_hold(uint32_t ms) {CHECK(ms && !hold);hold=hold_ok;return hold;}
void vk_sync_release(void) {CHECK(hold);hold=0;}
void vk_queue_lock(void) {}
void vk_queue_unlock(void) {}
VKAPI_ATTR VkResult VKAPI_CALL vkQueueWaitIdle(VkQueue q) {(void)q;ev('w');return VK_SUCCESS;}
void vk_exec_draw_buffer_gone(VkBuffer b) {CHECK(b);ev('v');}
static void wbd_untrack_all(PoolRec *r, int now) {(void)r;(void)now;}   // no write-back tracks here
void vmaDestroyBuffer(VmaAllocator v, VkBuffer b, VmaAllocation a) {(void)v;(void)a;CHECK(b && !held);ev('d');}
static int partial_ok = 1;static uint64_t least_seen;static PoolRec *finalize;
static int partial_create(PoolRec *r, uint64_t n, const char *why, uint64_t least) {
 CHECK(n==r->import_hi-r->import_lo && *why && !r->mbuf && r->held);least_seen=least;ev('p');
 if(finalize==r)r->orphan=1;                       // vk_pool_fini on another thread, meanwhile
 if(!partial_ok)return 0;
 r->partial=1;r->mbuf=(VkBuffer)(uintptr_t)99;r->mstate=MS_ON;mlist[nm++]=r;m_live_n++;return 1;
}
static void refuse(PoolRec *r, int why, const char *what) {(void)why;CHECK(*what);r->mstate=MS_REFUSED;ev('r');}
static void partial_forget(PoolRec *r) {CHECK(r->partial);}
static void stage_settle(PoolRec *r) {CHECK(r->staged==ST_ON && r->mbuf && !held);ev('s');}
static void shadow_late(PoolRec *r, const char *why) {CHECK(r->staged && *why && (!r->mbuf || r->partial));r->staged=ST_NONE;ev('l');}
static uint32_t pages_out = 9;
static void mirror_rest(PoolRec *r) {CHECK(r->partial && !r->staged && r->held);ev('q');}
static void pool_let_go(VkCtx *c, PoolRec *r) {(void)c;CHECK(r->orphan && !r->held);ev('g');}
''' + code + r'''
// ---- the replay's loop, with commands that need memory
typedef struct VkExec VkExec;
typedef struct Toy { int runs, refusals; struct Toy *call; int n; } Toy;
static int gave;
static int give_back(VkExec *ex) {(void)ex;int again=vk_mem_refused_here();vk_mem_give_back("a test");gave++;return again;}
static void walk(VkExec *ex, Toy *op, int n) {
    int twice = 0;
    for (Toy *h = op; h < op + n;) {
        h->runs++;
        if (h->call) walk(ex, h->call, h->n);
        else if (h->refusals) h->refusals--, vk_mem_refused(VK_ERROR_OUT_OF_DEVICE_MEMORY);
''' + again + r'''
        h++;
    }
}
static PoolRec *whole(uint64_t lo, uint64_t n) {
 PoolRec *r=calloc(1,sizeof *r);r->lo=r->import_lo=lo;r->size=n;r->import_hi=lo+n;r->mstate=MS_ON;
 r->mbuf=(VkBuffer)(uintptr_t)(nm+1);mlist[nm++]=r;m_live_n++;m_live_bytes+=(int64_t)n;if(n>=WHOLE_LARGE)n_whole++;return r;
}
static void ask(int n) {for(int i=0;i<n;i++){now+=WHOLE_ASK_NS;CHECK(!whole_crowded());}}
int main(void) {
 // what a whole mirror has to leave: used, mirror, budget in MiB
 CHECK(!whole_fits(MiB(1000),MiB(4655),MiB(7400)));        // an RTX 5060, 8 GB, 1080p: 1000 + 4655 + an eighth did fit
 CHECK(!whole_fits(MiB(900),MiB(4655),MiB(5226)));         // 6 GB
 CHECK(whole_fits(MiB(1385),MiB(5306),MiB(11474)));        // 12 GB, 1440p
 CHECK(whole_fits(MiB(1300),MiB(5306),MiB(15227)));
 CHECK(whole_fits(MiB(1000),MiB(1000),MiB(5072)) && !whole_fits(MiB(1000),MiB(1000),MiB(5071)));   // 3 GiB, exactly
 CHECK(!whole_fits(MiB(4000),MiB(20000),MiB(27000)));      // an eighth where that is more
 CHECK(whole_fits(MiB(3000),MiB(45),MiB(3500)));           // a small pool: an eighth, as before
 CHECK(!whole_fits(MiB(9000),MiB(100),MiB(8000)) && !whole_fits(0,UINT64_MAX,MiB(8000)));
 // nobody has anything to give back: a refused allocation asks for nothing
 CHECK(vk_mem_refused(VK_SUCCESS)==VK_SUCCESS && !vk_mem_refused_here());
 CHECK(vk_mem_refused(VK_ERROR_OUT_OF_DEVICE_MEMORY)==VK_ERROR_OUT_OF_DEVICE_MEMORY && !vk_mem_back_wanted());
 CHECK(vk_mem_refused_here() && !vk_mem_refused_here() && !vk_mem_make_room() && !whole_crowded());
 PoolRec *small=whole(MiB(100),MiB(45)), *big=whole(MiB(200),MiB(5306));
 CHECK(n_whole==1);
 vk_mem_refused(VK_ERROR_DEVICE_LOST);CHECK(!vk_mem_back_wanted());
 // nearly used up at this moment (a pipeline's refusal asks): the numbers alone, and nothing is asked for
 used=MiB(6000);budget=MiB(6256);CHECK(!vk_mem_crowded());budget--;CHECK(vk_mem_crowded());
 exact=0;CHECK(!vk_mem_crowded());exact=1;budget=0;CHECK(!vk_mem_crowded());budget=MiB(11474);
#ifdef _WIN32
 commit_used=57270-1024;CHECK(!vk_mem_crowded());commit_used++;CHECK(vk_mem_crowded());
 // no partial mirror on this card: the page files' 4000 MiB of growth count, as they did when the mirror was made
 growth_counts=1;CHECK(!vk_mem_crowded());commit_used=57270+2977;CHECK(vk_mem_crowded());commit_used--;CHECK(!vk_mem_crowded());
 growth_counts=0;commit_used=57270-1023;CHECK(vk_mem_crowded());   // a card with partial mirrors: the limit alone
 commit_limit=NAN;CHECK(!vk_mem_crowded());commit_limit=-1;CHECK(!vk_mem_crowded());commit_limit=57270;commit_used=20000;
#endif
 CHECK(!vk_mem_back_wanted() && !vk_mem_refused_here());
 // the budget falls to what is in use (the player's logs): it goes once that has lasted
 used=MiB(6000);budget=MiB(11474);ask(8);
 budget=used;ask(WHOLE_ASKS-1);budget=MiB(11474);ask(1);budget=used;ask(WHOLE_ASKS-1);
 for(int i=0;i<50;i++)CHECK(!whole_crowded());             // not asked again before its time
 now+=WHOLE_ASK_NS;const char *why=whole_crowded();CHECK(why && strstr(why,"budget"));
 exact=0;ask(12);exact=1;budget=MiB(11474);ask(1);          // a guess of the budget decides nothing
#ifdef _WIN32
 commit_used=57270-900;ask(WHOLE_ASKS-1);now+=WHOLE_ASK_NS;why=whole_crowded();CHECK(why && strstr(why,"commit") && strstr(last_log,"56370 of 57270") && strstr(last_log,"by 4000 MiB"));
 commit_used=20000;commit_limit=NAN;ask(12);commit_limit=57270;
#endif
 // a refused allocation: at once. Views first, then the memory, then the partial mirror, with room of its own
 vk_mem_refused(VK_ERROR_OUT_OF_HOST_MEMORY);CHECK(vk_mem_back_wanted() && whole_crowded());
 uint64_t gen=mirror_gen;events[0]=0;vk_mem_give_back("a test");
 CHECK(!strcmp(events,"vdp") && least_seen==MiB(5306)/4 && mirror_gen>gen && !vk_mem_back_wanted() && !n_whole);
 CHECK(big->partial && big->mstate==MS_ON && !big->held && small->mstate==MS_ON && !small->partial && nm==2);
 CHECK(m_live_bytes==(int64_t)MiB(45) && m_live_n==2 && strstr(last_log,"given back: a test"));
 events[0]=0;vk_mem_give_back("a test");CHECK(!*events);
 // no partial mirror on this device: the pool is read where it is
 nm=1;m_live_n=1;PoolRec *b2=whole(MiB(200),MiB(4700));partial_ok=0;events[0]=0;vk_mem_give_back("a test");
 CHECK(!strcmp(events,"vdpr") && b2->mstate==MS_REFUSED && !b2->mbuf && nm==1 && m_live_n==1);partial_ok=1;
 // a pool with no copy in system memory: what the GPU wrote comes back first; without a partial mirror it gets that copy
 PoolRec *b4=whole(MiB(200),MiB(4700));b4->staged=ST_ON;events[0]=0;vk_mem_give_back("a test");
 CHECK(!strcmp(events,"svdp") && b4->staged==ST_ON && b4->mstate==MS_ON && b4->partial);
 nm=1;m_live_n=1;b4=whole(MiB(200),MiB(4700));b4->staged=ST_ON;partial_ok=0;events[0]=0;vk_mem_give_back("a test");
 CHECK(!strcmp(events,"svdprl") && b4->staged==ST_NONE && b4->mstate==MS_REFUSED);partial_ok=1;nm=1;m_live_n=1;
 // finalized meanwhile: off the list, let go once
 PoolRec *b3=whole(MiB(200),MiB(4700));finalize=b3;events[0]=0;vk_mem_give_back("a test");finalize=NULL;
 CHECK(!strcmp(events,"vdpg") && nm==1 && mlist[0]==small && !b3->held);
 // pools whose partial mirror could not hold an access: a staged one gets a buffer of its own, those that have one rest,
 // and no whole mirror goes for it. With a whole one gone the staged one's command asks for its pages again first
 nm=0;PoolRec *p1=whole(MiB(200),MiB(4700)),*p2=whole(MiB(6000),MiB(100)),*p3=whole(MiB(7000),MiB(100)),*p4=whole(MiB(8000),MiB(100));
 p1->partial=p2->partial=p3->partial=1;p1->staged=p3->staged=ST_ON;p1->apart=1;back_wanted=BACK_APART;events[0]=0;vk_mem_give_back("a test");
 CHECK(!strcmp(events,"lqq") && !p1->apart && p1->staged==ST_NONE && p3->staged==ST_ON && !p4->partial && !back_wanted && !pages_out && !p1->held && !p2->held);
 p1->staged=ST_ON;p1->apart=1;back_wanted=BACK_APART|BACK_WHOLE;events[0]=0;vk_mem_give_back("a test");
 CHECK(!strcmp(events,"vdpqq") && !p1->apart && p1->staged==ST_ON && p4->partial);nm=1;mlist[0]=small;m_live_n=1;n_whole=0;
 // another thread: not while a submission is recorded by it, not when the replay does not get there; the GPU waited for
 whole(MiB(200),MiB(4700));vk_mem_refused(VK_ERROR_OUT_OF_DEVICE_MEMORY);events[0]=0;
 recording=1;CHECK(!vk_mem_make_room());recording=0;hold_ok=0;CHECK(!vk_mem_make_room() && !*events);hold_ok=1;
 CHECK(vk_mem_make_room() && !strcmp(events,"wvdp") && !hold && !vk_mem_make_room());
 // the replay: the refused command runs twice, a second refusal ends it, the others run once
 nm=1;whole(MiB(200),MiB(4700));vk_mem_refused_here();
 Toy inner[3]={{0},{0,1,0,0},{0}}, op[4]={{0},{0,0,inner,3},{0},{0}};
 walk(NULL,op,4);CHECK(gave==1 && op[0].runs==1 && op[1].runs==1 && op[2].runs==1 && op[3].runs==1);
 CHECK(inner[0].runs==1 && inner[1].runs==2 && inner[2].runs==1);
 nm=1;whole(MiB(200),MiB(4700));Toy two[2]={{0,5,0,0},{0}};walk(NULL,two,2);CHECK(gave==2 && two[0].runs==2 && two[1].runs==1);
 vk_mem_refused_here();nm=1;whole(MiB(200),MiB(4700));__atomic_store_n(&back_wanted,1,__ATOMIC_RELEASE);   // another thread's
 Toy one[1]={{0}};walk(NULL,one,1);CHECK(gave==3 && one[0].runs==1);
 puts("mirror give-back checks passed");return 0;
}
'''


@unittest.skipUnless(CC.is_file() and DEPS.is_dir(), "C compiler and Vulkan headers required (aod_toolchain.GPU_CC, GPU_DEPS)")
class MirrorGiveBackTests(unittest.TestCase):
    def run_fixture(self, text, done):
        with tempfile.TemporaryDirectory(prefix="hwaoi-mirror-back-") as folder:
            path = Path(folder) / "fixture.c"
            path.write_text(text, encoding="utf-8")
            for opt in ("-O0", "-O2"):
                with self.subTest(opt=opt):
                    executable = Path(folder) / f"fixture{opt}.exe"
                    compiled = subprocess.run([str(CC), opt, "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                               "-Wno-unused-variable", "-I", str(ROOT / "runtime"), "-I", str(DEPS),
                                               "-I", str(DEPS / "vma"), str(path), "-o", str(executable),
                                               *aod_toolchain.LIBM], capture_output=True, text=True)
                    self.assertEqual(compiled.returncode, 0, compiled.stderr[-4000:])
                    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn(done, run.stdout)

    def test_amd_imports_its_pool_in_parts(self):
        self.run_fixture(limit_source(), "import limit checks passed")

    def test_memory_comes_back_and_the_command_runs_again(self):
        self.run_fixture(source(), "mirror give-back checks passed")


if __name__ == "__main__":
    unittest.main()
