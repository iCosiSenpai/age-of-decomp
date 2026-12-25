"""Real mirror admission policy: low Windows commit, a page file that may still grow (counted only on a card with no
partial mirror), explicit overrides and unknown readings; and a whole mirror it makes is never one the give-back check
(crowded_now) would take back for the commit at once (A-206)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.CLANG
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function


@unittest.skipUnless(os.name == "nt" and CC.is_file(), "Windows Clang required")
class MirrorCommitBudgetTests(unittest.TestCase):
    def test_low_commit_refusal_preserves_explicit_modes_and_other_targets(self):
        memory = (ROOT / "runtime/vk_memory.c").read_text(encoding="utf-8")
        policy = function(memory, "static int mirror_commit_room(") + function(memory, "static int crowded_now(")
        head = r'''
#include <stdint.h>
#include <string.h>
#include <math.h>
#include <assert.h>
#include <stdio.h>
static const char *mode="auto";
static double used,limit,growth;
static volatile int growth_counts=1;   // a card with no partial mirror (mirror_decide)
static unsigned queries;
#define WHOLE_LEFT (256ull << 20)
#define WHOLE_COMMIT_MB 1024.0
static int vk_mem_vram(uint64_t *u,uint64_t *b,int *e){(void)u;(void)b;(void)e;return 0;}
static const char *cfg_value(const char *key){assert(!strcmp(key,"TOTK_MEMORY"));return mode;}
static void plat_commit_info(double *p,double *u,double *l){*p=15555;*u=used;*l=limit;queries++;}
static double plat_commit_growth_mb(void){return growth;}
'''
        main = r'''
int main(void){
 double available;
 const uint64_t pool=4655ull<<20;
 used=10000;limit=17728;assert(mirror_commit_room(pool,&available));assert(available==7728);
 limit=17727;assert(mirror_commit_room(pool,&available)); // exact 4655+3072 MiB boundary
 limit=17726;assert(!mirror_commit_room(pool,&available));
 limit=48804;used=26349;assert(mirror_commit_room(pool,&available)); // 5070 Ti log has ample commit
 limit=36636;used=36332;assert(!mirror_commit_room(pool,&available));assert(available==304);
 used=limit+1;assert(!mirror_commit_room(0,&available) && available==0);
 limit=0;assert(mirror_commit_room(pool,&available) && available==-1);
 limit=NAN;assert(mirror_commit_room(pool,&available) && available==-1);
 limit=INFINITY;assert(mirror_commit_room(pool,&available) && available==-1);
 used=-1;limit=30000;assert(mirror_commit_room(pool,&available) && available==-1);
 used=10000;limit=20000;assert(!mirror_commit_room(UINT64_MAX,&available));
 // GitHub #15: 16 GB of RAM, 2482 MiB of commit left; a page file Windows manages may still grow, so it counts
 limit=19300;used=16818;growth=0;assert(!mirror_commit_room(pool,&available));assert(available==2482);
 growth=5244;assert(!mirror_commit_room(pool,&available));assert(available==7726);  // one MiB short
 growth=5245;assert(mirror_commit_room(pool,&available));assert(available==7727);
 growth=44000;assert(mirror_commit_room(pool,&available));
 growth=-1;assert(!mirror_commit_room(pool,&available));assert(available==2482);  // unknown: not counted
 growth=NAN;assert(!mirror_commit_room(pool,&available));assert(available==2482);
 growth=INFINITY;assert(!mirror_commit_room(pool,&available));assert(available==2482);
 used=limit+1;growth=8000;assert(mirror_commit_room(pool,&available));assert(available==8000);  // over the limit now
 // a card with partial mirrors: the page files' growth does not count, a partial mirror is made instead (A-206: an RTX
 // 5070 Ti, 5.4 GB of commit free and 184129 MiB of growth; GitHub #94: 73752 of 74754 MB, device lost)
 growth_counts=0;limit=77270;used=77270-5400;growth=184129;assert(!mirror_commit_room(pool,&available));assert(available==5400);
 limit=74754;used=73752;growth=44000;assert(!mirror_commit_room(pool,&available));assert(available==1002);
 limit=48804;used=26349;assert(mirror_commit_room(pool,&available));assert(available==22455);  // ample commit: whole
 growth_counts=1;limit=74754;used=73752;assert(mirror_commit_room(pool,&available));assert(available==45002);
 // what is made is kept: right after its charge the give-back check finds the commit not nearly used up, with or
 // without growth counted, whatever the page files and the commit say (0.4.6 made it with growth counted and gave it
 // back a second later without)
 const double growths[]={0,1000,3071,4000,5244,184129,-1,NAN,INFINITY};
 for(int gc=0;gc<2;gc++)for(unsigned g=0;g<sizeof growths/sizeof *growths;g++)for(double free=-3000;free<20000;free+=37){
  growth_counts=gc;growth=growths[g];limit=40000;used=limit-free;
  if(!mirror_commit_room(pool,&available))continue;
  used+=4655;double commit[2];
  if(crowded_now(commit)){printf("made then crowded: growth_counts %d growth %g free %g\n",gc,growth,free);return 1;}
 }
 growth_counts=1;growth=0;
 const char *overrides[]={"import","mirror","verify"};
 used=30000;limit=30001;
 for(unsigned i=0;i<3;i++){mode=overrides[i];unsigned before=queries;assert(mirror_commit_room(pool,&available));
  assert(queries==before && available==-1);}
 puts("mirror commit policy passed");return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="hwaoi-mirror-commit-") as tmp:
            folder = Path(tmp)
            source = folder / "fixture.c"
            source.write_text(head + policy + main, encoding="utf-8")
            for opt in ("-O0", "-O2"):
                exe = folder / "fixture.exe"
                result = subprocess.run([str(CC), opt, "-DRT_TARGET_HWAOI=1", "-Wall", "-Wextra", "-Werror",
                                         str(source), "-o", str(exe)], capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            source.write_text(head + policy + r'''
int main(void){double available;used=999;limit=1000;assert(mirror_commit_room(1ull<<40,&available));
 assert(!queries && available==-1);(void)cfg_value;(void)plat_commit_info;(void)plat_commit_growth_mb;(void)growth;
 (void)crowded_now;
 return 0;}
''', encoding="utf-8")
            result = subprocess.run([str(CC), "-O2", "-DRT_TARGET_HWAOI=0", "-Wall", "-Wextra", "-Werror",
                                     str(source), "-o", str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(subprocess.run([str(exe)], timeout=10).returncode, 0)


if __name__ == "__main__":
    unittest.main()
