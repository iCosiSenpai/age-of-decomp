"""The frame producer and guest main never wait for each other for ever (RecompLauncher reports 171357 and 187934).

How the game stood in those two logs: a job worker (any core, priority 44) holds virtual core 0 in a loop that only
polls until guest main takes its frame (main+0x17e64), and guest main (core 0 only, priority 44) waits in core_take for
that core. Asynchronous preemption has to move the worker to an idle core. This fixture runs that with real threads: the
scheduler functions are taken from kernel.c, kern_ap_stub and the platform layer are the production ones, and the
worker first writes to read-only pages the fault hook thaws, as game threads do under the write watch. With 0.4.3's
kernel.c and win32.c it stops for good after 3 to 58 rounds, in the state of the two logs: the producer on core 0, marked
as sent to the stub and never there, guest main waiting. Either change alone (win32.c plat_intr_stop, kernel.c ap_try)
ends that: 5000 of 5000 rounds.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402
from test_core_relocation import function  # noqa: E402
from test_preempt_lost_redirect import stub  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
CC = aod_toolchain.GPU_CC

HEAD = r'''
#include "platform/platform.h"
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define NCORE 6
#define RT_TRACE_SCHED 1
#define AP_FIRST_NS 250000ull   // as kernel.c
#define AP_GAP_NS 1000000ull
#define AP_RESCUE_NS 100000000ull
#define AP_LOG_N 0
enum { S_RUN, S_CORE, DG_GAME, DG_HOST };
enum { AP_NONE, AP_RETRY, AP_SENT };
typedef struct Cpu { uint64_t pc, x[31]; } Cpu;
typedef struct RtThread RtThread;
struct DgRel { uint64_t kick, host_end, pc, lr; int host, pre, prio; uint32_t h; };
struct RtThread {
    int preempt, host_depth, prio, core, cur_core;
    uint32_t handle, tid;
    uint64_t mask, cseq, csince, pre_since, npre, grant_at, lg_ns, lg_n, lg_max;
    uint64_t dg_since, dg_kick, dg_host_end, dg_pc, dg_lr;
    int dg_host_kick, dg_cls;
    struct DgRel dg_rel;
    RtThread *cnext, *target;
    Cpu *cur;
    uint8_t tlr[0x200];
    PlatCond cv;
    PlatIntr *hthr;
    int ap_pending, ap_stop, ap_ending;
    uint64_t ap_last, ap_rip;
};
static PlatMutex G = PLAT_MUTEX_INIT;
static RtThread *g_core_owner[NCORE], *g_core_wait;
static _Thread_local RtThread *tcur;
static struct DgRel g_dg_rel;
static int g_held_max, g_diag, rt_trace, g_ap = 1, g_ap_int = 1, g_ap_can = 1, g_ap_log;
static uint64_t g_wseq, g_pre_n, g_pre_ns, g_pre_max, g_pre_req, g_ap_spin_ok, g_ap_host, g_ap_deferred, g_ap_fail;
static uint64_t g_ap_pc, g_ap_sent, g_ap_taken, g_ap_lost, g_stop_frame, g_stop_most;
static uintptr_t g_gen_lo, g_gen_hi;
static void lock(void) { plat_mutex_lock(&G); }
static void unlock(void) { plat_mutex_unlock(&G); }
static uint64_t kern_now_ns(void) { return plat_now_ns(); }
static uint64_t kspin_ns(void) { return 0; }
static int kspin(const int *p, int at_least, uint64_t ns) { (void)p; (void)at_least; (void)ns; return 0; }
static int eff_prio(const RtThread *t) { return t->prio; }
static void priority_diag_site(unsigned site) { (void)site; }
static int cores_enabled(void) { return 1; }
static void acct(RtThread *t, int st) { (void)t; (void)st; }
static int dg_class0(RtThread *t) { (void)t; return 0; }
static void dg_done(RtThread *t) { (void)t; }
static void dg_sample(RtThread *t) { (void)t; }
static int dg_in_host(const RtThread *t) { return t->host_depth > 0; }
static void rt_log(const char *format, ...) { (void)format; }
static void rt_fatal(const char *format, ...) { (void)format; abort(); }
void kern_ap_stub(void);
static void core_kick(void);
'''

TAIL = r'''
#define PAGES 600u   // still writing to frozen pages when the first interruption comes (AP_FIRST_NS)
static uint8_t *pool;
static volatile int frame_ready, frame_taken;   // the producer's frame: +0x130 of the game's graphics system
static volatile uint64_t rounds;
static uint64_t want, faults;
static RtThread producer_thread, main_thread;

uint64_t kern_ap_rip(void) { return tcur->ap_rip; }

static int thaw(uint64_t address) {
    if (address - (uint64_t)(uintptr_t)pool >= PAGES * 4096ull) return 0;
    faults++;
    return plat_mem_protect(address & ~4095ull, 4096, PLAT_PROT_RW);
}

// Stands in for the lifted job: writes one byte into each of n pages, then polls until *taken is set.
void produce(uint8_t *page, uint64_t n, volatile int *taken);
extern char produce_end[];
__asm__(".text\n.p2align 4\n.globl produce\n.globl produce_end\n"
        "produce:\n"
#ifdef _WIN32
        "    movq %rcx, %r9\n    movq %rdx, %r10\n    movq %r8, %r11\n"
#else
        "    movq %rdi, %r9\n    movq %rsi, %r10\n    movq %rdx, %r11\n"
#endif
        "1:  movb $1, (%r9)\n"
        "    addq $4096, %r9\n"
        "    decq %r10\n"
        "    jnz 1b\n"
        "2:  lock orl $0, (%rsp)\n"
        "    cmpl $0, (%r11)\n"
        "    je 2b\n"
        "    ret\n"
        "produce_end:\n");

static void host(int depth) { __atomic_store_n(&tcur->host_depth, depth, __ATOMIC_SEQ_CST); }
static void take(void) { lock(); core_take(tcur); unlock(); }
static void put(void) { lock(); core_put(tcur); unlock(); }

static void producer(void *arg) {
    (void)arg;
    tcur = &producer_thread;
    tcur->hthr = plat_intr_self();
    if (!tcur->hthr) exit(3);
    host(1);
    while (rounds < want) {
        if (!plat_mem_protect((uint64_t)(uintptr_t)pool, PAGES * 4096ull, PLAT_PROT_READ)) exit(4);
        take();   // core 0, its first choice: guest main gave it up
        frame_taken = 0;
        __atomic_store_n(&frame_ready, 1, __ATOMIC_SEQ_CST);
        host(0);
        produce(pool, PAGES, &frame_taken);
        host(1);
        put();
        while (__atomic_load_n(&frame_taken, __ATOMIC_SEQ_CST)) plat_pause();   // guest main is off its core again
    }
}

static void present_loop(void *arg) {
    (void)arg;
    tcur = &main_thread;
    host(1);
    while (rounds < want) {
        while (!__atomic_load_n(&frame_ready, __ATOMIC_SEQ_CST)) {   // off its core, as in a present
            if (rounds >= want) return;
            plat_pause();
        }
        frame_ready = 0;
        take();
        frame_taken = 1;
        put();
        rounds++;
        uint64_t end = plat_now_ns() + 2000000000ull;   // until the producer saw it
        while (producer_thread.cur_core >= 0 && plat_now_ns() < end) plat_pause();
        __atomic_store_n(&frame_taken, 0, __ATOMIC_SEQ_CST);
    }
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    want = strtoull(argv[1], NULL, 10);
    plat_timer_1ms();   // as the game (main.c): a timed wait of 1 ms is 15.6 ms long on Windows without it
    g_gen_lo = (uintptr_t)produce, g_gen_hi = (uintptr_t)produce_end - 1;
    pool = plat_mem_alloc(PAGES * 4096ull);
    if (!pool) return 5;
    memset(pool, 0, PAGES * 4096ull);
    plat_mem_fault_hook(thaw);
    RtThread *t[2] = {&producer_thread, &main_thread};
    for (int i = 0; i < 2; i++) {
        t[i]->prio = 44, t[i]->cur_core = -1, t[i]->handle = 0x1001 + i;
        t[i]->cv = (PlatCond)PLAT_COND_INIT;
    }
    producer_thread.mask = 0x3f, main_thread.mask = 1;   // the masks the game sets
    if (!plat_thread_spawn(producer, NULL, "producer", 0) || !plat_thread_spawn(present_loop, NULL, "main", 0)) return 6;
    uint64_t last = 0, since = plat_now_ns();
    while (rounds < want) {
        plat_sleep_ms(20);
        uint64_t now = plat_now_ns();
        if (rounds != last) last = rounds, since = now;
        else if (now - since > 5000000000ull) break;
    }
    printf("rounds %llu of %llu%s: %llu interrupted, %llu gave up, %llu lost, %llu refused in a fault, faults %llu; "
           "producer on core %d, sent %d; main on core %d\n", (unsigned long long)rounds, (unsigned long long)want,
           rounds < want ? ", FROZEN" : "", (unsigned long long)g_ap_sent, (unsigned long long)g_ap_taken,
           (unsigned long long)g_ap_lost, (unsigned long long)g_ap_fail, (unsigned long long)faults,
           producer_thread.cur_core, producer_thread.ap_pending, main_thread.cur_core);
    fflush(stdout);
    plat_exit(rounds < want ? 9 : 0);
}
'''


def build(top, kernel, platform, name="fixture"):
    source = "\n".join(kernel.splitlines()[:6]) + "\n" + HEAD + stub() + "\n"
    for signature in ("static int core_allowed(", "static int prio_of(", "static volatile uint16_t *ap_tlr(",
                      "static int ap_disabled(", "static int stop_begin(", "static void stop_end(", "static int ap_try(",
                      "static void core_count(",
                      "static void core_grant(", "static void core_put(", "static int core_can_relocate(",
                      "static int core_better_waiter(", "static void core_kick(", "static void core_take(",
                      "void kern_ap_yield("):
        source += function(kernel, signature)
    path = top / (name + ".c")
    path.write_text(source + TAIL, encoding="utf-8")
    exe = top / (name + aod_toolchain.EXE)
    done = subprocess.run(
        [str(CC), "-std=gnu11", "-O2", "-march=x86-64-v3", "-ffunction-sections", "-fdata-sections",
         *aod_toolchain.platform_include(top), "-I", str(RUNTIME), str(path), str(platform),
         str(RUNTIME / "platform/common.c"), "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)],
        capture_output=True, text=True, timeout=180)
    if done.returncode:
        raise AssertionError(done.stdout + done.stderr)
    return exe


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class PreemptProducerFreezeTests(unittest.TestCase):
    def test_main_always_gets_its_core_from_the_polling_producer(self):
        with tempfile.TemporaryDirectory(prefix="preempt-freeze-") as temporary:
            exe = build(Path(temporary), (RUNTIME / "kernel.c").read_text(encoding="utf-8"),
                        RUNTIME / "platform" / aod_toolchain.PLATFORM_C)
            run = subprocess.run([str(exe), os.environ.get("AOD_ROUNDS", "5000")], capture_output=True, text=True,
                                 timeout=150, env={**os.environ, "HWAOI_CORE_STALL_DIAG": "0"})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("rounds 5000 of 5000:" if "AOD_ROUNDS" not in os.environ else "rounds", run.stdout)


if __name__ == "__main__":
    unittest.main()
