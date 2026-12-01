"""Linux pages of packed recording copies (Age of Decomp): the budget of mappings, and dropping and restoring a copy's
pages, also at vm.max_map_count, where the copy must stay whole and in use. runtime/nvn_copy_codec.c with the system's
clang and zstd; no game, GPU or Windows tool."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CC = shutil.which("clang")

SOURCE = r'''
#include <errno.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include "nvn_api.h"
#include "platform/platform.h"
#define CHECK(x) do{if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);exit(1);}}while(0)
static char logged[256];
void rt_log(const char *fmt,...){va_list a;va_start(a,fmt);vsnprintf(logged,sizeof logged,fmt,a);va_end(a);}
void rt_fatal(const char *fmt,...){va_list a;va_start(a,fmt);vfprintf(stderr,fmt,a);va_end(a);exit(73);}
void *plat_mem_alloc(size_t n){   // platform/linux.c
    void *p=mmap(NULL,n,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS|MAP_NORESERVE,-1,0);return p==MAP_FAILED?NULL:p;}
void plat_mem_free(void *p,size_t n){if(p)munmap(p,n);}
int plat_mem_commit(uint64_t a,size_t n){(void)a;(void)n;CHECK(!"the Linux pages are restored by the codec");return 0;}
int plat_mem_decommit(uint64_t a,uint64_t n){(void)a;(void)n;CHECK(!"the Linux pages are dropped by the codec");return 0;}
void plat_thread_priority(int p){(void)p;}
void plat_sleep_ms(uint32_t ms){(void)ms;}
int plat_thread_spawn(void (*fn)(void *),void *arg,const char *name,size_t stack){(void)fn;(void)arg;(void)name;(void)stack;return 1;}

enum{PAGE=4096,PAGES=16};
static void fill(uint8_t *p,size_t n,uint8_t seed){for(size_t i=0;i<n;i++)p[i]=(uint8_t)(seed+i*7);}
static int same(const uint8_t *p,size_t n,uint8_t seed){for(size_t i=0;i<n;i++)if(p[i]!=(uint8_t)(seed+i*7))return 0;return 1;}

int main(int argc,char **argv){
    CHECK(argc==2);long limit=atol(argv[1]);
    uint8_t *copy=nvn_pack_pages(PAGES*PAGE);CHECK(copy);
    char want[128];snprintf(want,sizeof want,"at most %ld recording copies in pages of their own (vm.max_map_count %ld)",limit/16,limit);
    CHECK(strstr(logged,want));
    // Dropped: the first page stays, the rest reads as zeros once restored, and takes writes again.
    fill(copy,PAGES*PAGE,1);
    CHECK(nvn_pack_pages_drop(copy+PAGE,(PAGES-1)*PAGE));
    CHECK(same(copy,PAGE,1));
    CHECK(nvn_pack_pages_restore(copy+PAGE,(PAGES-1)*PAGE));
    for(size_t i=PAGE;i<PAGES*PAGE;i++)CHECK(copy[i]==0);
    fill(copy,PAGES*PAGE,2);CHECK(same(copy,PAGES*PAGE,2));
    // The budget: an eighth of the limit's mappings at most (a packed copy is two).
    if(limit/16<=20000){
        size_t budget=(size_t)(limit/16),n=0;void **pages=calloc(budget+1,sizeof *pages);CHECK(pages);
        while(n<=budget && (pages[n]=nvn_pack_pages(PAGE)))n++;
        CHECK(n==budget-1);   // the copy above is one of them
        nvn_pack_pages_free(pages[0],PAGE);CHECK((pages[0]=nvn_pack_pages(PAGE)));CHECK(!nvn_pack_pages(PAGE));
        for(size_t i=0;i<n;i++)nvn_pack_pages_free(pages[i],PAGE);
        free(pages);
        printf("budget %zu checked\n",budget);
    }
    // At vm.max_map_count: the drop cannot split the copy's mapping, so it fails and the copy stays whole and writable.
    if(limit<=300000){
        size_t cap=(size_t)limit+16,n=0;void **fillers=malloc(cap*sizeof *fillers);CHECK(fillers);
        for(;n<cap;n++){   // alternate protections, so that no two neighbours merge into one mapping
            void *p=mmap(NULL,PAGE,n&1?PROT_READ:PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS|MAP_NORESERVE,-1,0);
            if(p==MAP_FAILED){CHECK(errno==ENOMEM);break;}
            fillers[n]=p;
        }
        CHECK(n<cap);
        int dropped=nvn_pack_pages_drop(copy+PAGE,(PAGES-1)*PAGE);
        int whole=same(copy,PAGES*PAGE,2);
        fill(copy,PAGES*PAGE,3);int written=same(copy,PAGES*PAGE,3);
        for(size_t i=0;i<n;i++)munmap(fillers[i],PAGE);
        free(fillers);
        CHECK(!dropped && whole && written);
        printf("map limit checked after %zu mappings\n",n);
    }
    nvn_pack_pages_free(copy,PAGES*PAGE);
    puts("copy pages checked");return 0;
}
'''


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux only: Windows packs through VirtualAlloc")
@unittest.skipUnless(CC, "clang required")
class CopyPackPagesTests(unittest.TestCase):
    def test_budget_drop_restore_and_the_map_limit(self):
        limit = int(Path("/proc/sys/vm/max_map_count").read_text())
        with tempfile.TemporaryDirectory(prefix="aod-copy-pages-") as tmp:
            folder = Path(tmp)
            (folder / "fixture.c").write_text(SOURCE, encoding="utf-8")
            built = subprocess.run([CC, "-std=gnu17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "runtime"),
                                    str(folder / "fixture.c"), str(ROOT / "runtime/nvn_copy_codec.c"), "-lzstd",
                                    "-o", str(folder / "fixture")], capture_output=True, text=True, timeout=60)
            if built.returncode and "zstd.h" in built.stderr:
                self.skipTest("zstd's headers required (libzstd-dev)")
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(folder / "fixture"), str(limit)], capture_output=True, text=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("copy pages checked", run.stdout)
            if limit <= 300000:
                self.assertIn("map limit checked", run.stdout)


if __name__ == "__main__":
    unittest.main()
