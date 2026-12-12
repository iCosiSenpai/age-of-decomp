"""A thread sent to kern_ap_stub (asynchronous preemption, kernel.c ap_try) always gets there, also when it was in the
middle of a page fault when it was stopped.

Windows takes a SetThreadContext on a thread whose exception it is dispatching and then goes on from its own copy: the
redirection is lost. The kernel then waited for ever for that thread to reach its stub and never interrupted it again:
the likely cause of a picture that stops for good in a loop that only polls (main+0x17e64, RecompLauncher reports 171357
and 187934; the freeze itself was not reproduced in the game).

The fixture links the production platform layer (plat_intr_stop / plat_intr_resume, the fault hook) and the production
kern_ap_stub. One thread writes to one read-only page after another, each write a fault the hook answers by making the
page writable, as the write watch does; the main thread stops it and sends it to the stub as ap_try does. With 0.4.3's
win32.c about 190 of 10,000 redirections were lost in ten seconds.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
CC = aod_toolchain.GPU_CC

FIXTURE = r'''
#include "platform/platform.h"
#include <stdio.h>
#include <stdlib.h>
void kern_ap_stub(void);
@STUB@
#define PAGES 4096u
static uint8_t *pool;
static volatile int pending, quit;
static volatile uint64_t ap_rip;
static uint64_t taken, faults, rounds, wrong;
static PlatIntr *volatile victim_intr;

uint64_t kern_ap_rip(void) { return ap_rip; }
void kern_ap_yield(void) {
    taken++;
    __atomic_store_n(&pending, 0, __ATOMIC_RELEASE);
}

static int thaw(uint64_t address) {
    uint64_t offset = address - (uint64_t)(uintptr_t)pool;
    if (offset >= PAGES * 4096ull) return 0;
    faults++;
    return plat_mem_protect(address & ~4095ull, 4096, PLAT_PROT_RW);
}

// Stands in for lifted code: adds 1 to the first byte of each of n pages, with some work of its own in between.
// Returns how many of the work loops it counted, so a register the stub lost shows.
uint64_t lifted(uint8_t *page, uint64_t n, uint64_t work);
extern char lifted_end[];
__asm__(".text\n.p2align 4\n.globl lifted\n.globl lifted_end\n"
        "lifted:\n"
#ifdef _WIN32
        "    movq %rcx, %r9\n    movq %rdx, %r10\n    movq %r8, %r11\n"
#else
        "    movq %rdi, %r9\n    movq %rsi, %r10\n    movq %rdx, %r11\n"
#endif
        "    xorl %eax, %eax\n"
        "1:  addb $1, (%r9)\n"
        "    movq %r11, %rcx\n"
        "2:  decq %rcx\n"
        "    jnz 2b\n"
        "    incq %rax\n"
        "    addq $4096, %r9\n"
        "    decq %r10\n"
        "    jnz 1b\n"
        "    ret\n"
        "lifted_end:\n");

static void victim(void *arg) {
    uint64_t work = *(uint64_t *)arg;
    PlatIntr *self = plat_intr_self();
    if (!self) exit(3);
    __atomic_store_n(&victim_intr, self, __ATOMIC_RELEASE);
    while (!quit) {
        if (!plat_mem_protect((uint64_t)(uintptr_t)pool, PAGES * 4096ull, PLAT_PROT_READ)) exit(4);
        if (lifted(pool, PAGES, work) != PAGES) wrong++;
        rounds++;
        for (unsigned i = 0; i < PAGES; i++) wrong += pool[i * 4096ull] != (uint8_t)rounds;
    }
}

static void rest(void) { for (int i = 0; i < 200; i++) plat_pause(); }

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    uint64_t want = strtoull(argv[1], NULL, 10), work = strtoull(argv[2], NULL, 10);
    uint64_t lo = (uint64_t)(uintptr_t)lifted, hi = (uint64_t)(uintptr_t)lifted_end;
    pool = plat_mem_alloc(PAGES * 4096ull);
    if (!pool) return 5;
    for (unsigned i = 0; i < PAGES; i++) pool[i * 4096ull] = 0;
    plat_mem_fault_hook(thaw);
    PlatThread *t = plat_thread_new(victim, &work, "victim");
    while (!victim_intr) plat_pause();
    uint64_t sent = 0, lost = 0, refused = 0, outside = 0, end = plat_now_ns() + 60000000000ull;
    while (sent < want && plat_now_ns() < end) {
        uint64_t rip, rsp;
        if (!plat_intr_stop(victim_intr, &rip, &rsp)) {
            refused++;
            rest();
            continue;
        }
        if (rip < lo || rip >= hi) {
            plat_intr_resume(victim_intr, 0);
            outside++;
            rest();
            continue;
        }
        ap_rip = rip;
        __atomic_store_n(&pending, 1, __ATOMIC_RELEASE);
        if (!plat_intr_resume(victim_intr, (uint64_t)(uintptr_t)kern_ap_stub)) return 6;
        sent++;
        uint64_t limit = plat_now_ns() + 2000000000ull;
        while (__atomic_load_n(&pending, __ATOMIC_ACQUIRE) && plat_now_ns() < limit) {
            // ap_try's own answer to a loss: the thread is in lifted code again although it was sent to the stub
            if (plat_intr_stop(victim_intr, &rip, &rsp)) {
                int again = __atomic_load_n(&pending, __ATOMIC_ACQUIRE) && rip >= lo && rip < hi;
                plat_intr_resume(victim_intr, 0);
                if (again) {
                    lost++;
                    pending = 0;
                }
            }
            rest();
        }
        if (pending) return 7;
        rest();
    }
    quit = 1;
    plat_thread_join(t);
    printf("sent %llu taken %llu lost %llu refused %llu outside %llu faults %llu rounds %llu wrong %llu\n",
           (unsigned long long)sent, (unsigned long long)taken, (unsigned long long)lost, (unsigned long long)refused,
           (unsigned long long)outside, (unsigned long long)faults, (unsigned long long)rounds, (unsigned long long)wrong);
    return 0;
}
'''


def stub():
    """kern_ap_stub of this system, as kernel.c has it."""
    source = (RUNTIME / "kernel.c").read_text(encoding="utf-8")
    begin = source.index('#ifdef _WIN32\n__asm__(".text\\n"\n        ".globl kern_ap_stub')
    return source[begin:source.index("#endif", begin) + len("#endif")]


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class PreemptLostRedirectTests(unittest.TestCase):
    def test_every_redirection_reaches_the_stub(self):
        with tempfile.TemporaryDirectory(prefix="preempt-redirect-") as temporary:
            top = Path(temporary)
            (top / "fixture.c").write_text(FIXTURE.replace("@STUB@", stub()), encoding="utf-8")
            exe = top / ("fixture" + aod_toolchain.EXE)
            build = subprocess.run(
                [str(CC), "-std=gnu11", "-O2", "-march=x86-64-v3", "-ffunction-sections", "-fdata-sections",
                 *aod_toolchain.platform_include(top), "-I", str(RUNTIME), str(top / "fixture.c"),
                 str(RUNTIME / "platform" / aod_toolchain.PLATFORM_C), str(RUNTIME / "platform/common.c"),
                 "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)],
                capture_output=True, text=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            for work in ("200", "2000"):   # nearly every stop at a fault; some at the work between two
                with self.subTest(work=work):
                    run = subprocess.run([str(exe), os.environ.get("AOD_REDIRECTS", "3000"), work], capture_output=True,
                                         text=True, timeout=150)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    got = dict(zip(run.stdout.split()[::2], map(int, run.stdout.split()[1::2])))
                    self.assertGreater(got["sent"], 0, run.stdout)
                    self.assertGreater(got["faults"], 1000, run.stdout)
                    self.assertEqual(got["lost"], 0, run.stdout)
                    self.assertEqual(got["taken"], got["sent"], run.stdout)
                    self.assertEqual(got["wrong"], 0, run.stdout)


if __name__ == "__main__":
    unittest.main()
