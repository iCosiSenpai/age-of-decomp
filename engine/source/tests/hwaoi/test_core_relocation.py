"""Exercise real virtual-core eligibility and safe-point handoff without a ROM.

The fixture extracts the production scheduler functions. Only platform waits,
clock/interrupt APIs, accounting and the priority-inheritance oracle are mocked.
It fails on an unexpected blocking wait; successful relocation runs the actual
core_grant/core_put/core_take path, not a second scheduler implementation.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
def function(source, signature):
    begin = source.index(signature)
    while ";" in source[begin:source.index("{", begin)]:
        begin = source.index(signature, begin + len(signature))
    end = source.index("{", begin) + 1
    depth = 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[begin:end] + "\n"


HEAD = r'''
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <stdarg.h>
#define NCORE 6
#define RT_TRACE_SCHED 1
#define AP_FIRST_NS 100
#define AP_GAP_NS 100
#define AP_RESCUE_NS 100000000ull
#define AP_LOG_N 10
enum { S_RUN, S_CORE, DG_GAME, DG_HOST, AP_NONE, AP_RETRY, AP_SENT };
typedef struct Cpu { uint64_t pc, x[31]; } Cpu;
typedef struct RtThread RtThread;
struct DgRel { uint64_t kick, host_end, pc, lr; int host, pre, prio; uint32_t h; };
struct RtThread {
    int preempt, host_depth, prio, effective, core, cur_core;
    uint32_t handle, tid;
    uint64_t mask, cseq, csince, pre_since, npre, grant_at, lg_ns, lg_n, lg_max;
    uint64_t dg_since, dg_kick, dg_host_end, dg_pc, dg_lr;
    int dg_host_kick, dg_cls, cv;
    struct DgRel dg_rel;
    RtThread *cnext, *target;
    Cpu *cur;
    uint8_t tlr[0x200];
    void *hthr;
    int ap_pending, ap_stop, ap_ending;
    uint64_t ap_last, ap_rip;
};
typedef void PlatIntr;
static uint64_t g_stop_frame, g_stop_most;
static RtThread *g_core_owner[NCORE], *g_core_wait, *tcur;
static struct DgRel g_dg_rel;
static int g_held_max, g_diag, rt_trace, g_ap = 1, g_ap_int, g_ap_can, G;
static uint64_t g_wseq, g_pre_n, g_pre_ns, g_pre_max, g_pre_req, g_pre_stale;
static uint64_t g_ap_spin_ok, g_ap_host, g_ap_deferred, g_ap_fail, g_ap_pc, g_ap_sent, g_ap_taken, g_ap_lost;
static int g_ap_log;
static uint64_t g_gen_lo = 0x1000, g_gen_hi = 0x2000;
static uint64_t now = 100000, stop_rip = 0x1500;
static int lock_depth, signals, stop_calls, resume_calls, stop_result = 1, resume_result = 1;
static uint64_t resume_to;
static RtThread *host_transition;
static void (*during_stop)(void);   // what the others do while a stop is waited for
static int settles;                 // plat_intr_settle calls: a sent thread has its own host priority again
static int checks;
#define CHECK(c) do { checks++; if (!(c)) { fprintf(stderr, "line %d: %s\n", __LINE__, #c); abort(); } } while (0)
static uint64_t kern_now_ns(void) { return ++now; }
static void lock(void) { CHECK(!lock_depth); lock_depth++; }
static void unlock(void) { CHECK(lock_depth == 1); lock_depth--; }
static uint64_t kspin_ns(void) { return 0; }   // the poll before a sleep is off in these fixtures
static int kspin(const int *p, int at_least, uint64_t ns) { (void)p; (void)at_least; (void)ns; return 0; }
static int eff_prio(const RtThread *t) { return t->effective; }
static void priority_diag_site(unsigned site) { (void)site; }
static int cores_enabled(void) { return 1; }
static void acct(RtThread *t, int st) { (void)t; (void)st; }
static void plat_cond_signal(int *cv) { (*cv)++; signals++; }
static void (*untimed_wait)(void);   // the same for a wait without an end
static void plat_cond_wait(int *cv, int *mutex) {
    (void)cv; (void)mutex;
    CHECK(untimed_wait && "unexpected scheduler block");
    untimed_wait();
}
static int timed_waits, timed_ms[8];
static void (*timed_wait)(void);   // what happens while the waiter sleeps ms; unset: no timed wait is expected
static void plat_cond_wait_ms(int *cv, int *mutex, uint32_t ms) {
    if (!timed_wait) { plat_cond_wait(cv, mutex); return; }
    CHECK(timed_waits < 8);
    timed_ms[timed_waits++] = (int)ms;
    now += ms * 1000000ull;
    timed_wait();
}
static void plat_pause(void) { }
static int dg_class0(RtThread *t) { (void)t; return 0; }
static void dg_done(RtThread *t) { (void)t; }
static void dg_sample(RtThread *t) { (void)t; }
static int dg_in_host(const RtThread *t) { return t->host_depth > 0; }
static void rt_log(const char *format, ...) { (void)format; }
static void rt_fatal(const char *format, ...) { (void)format; abort(); }
static uintptr_t plat_exe_base(void) { return 0; }
static int plat_intr_stop(void *thread, uint64_t *rip, uint64_t *rsp) {
    (void)thread; stop_calls++; *rip = stop_rip; *rsp = 0x3000;
    CHECK(!lock_depth);   // it may take as long as the thread has no processor: nobody waits for G meanwhile
    if (host_transition) host_transition->host_depth = 1;
    if (during_stop) { void (*others)(void) = during_stop; during_stop = NULL; others(); }
    return stop_result;
}
static int plat_intr_resume(void *thread, uint64_t to) {
    CHECK(!lock_depth);   // and the thread stands, perhaps with a lock: the resume waits for nothing
    (void)thread; resume_calls++; resume_to = to; return resume_result;
}
static void plat_intr_settle(void *thread) { (void)thread; settles++; }
static void kern_ap_stub(void) { }
static void core_kick(void);
'''

TAIL = r'''
static RtThread owner, waiter, third, other[NCORE];
static void reset(void) {
    memset(g_core_owner, 0, sizeof g_core_owner);
    memset(&owner, 0, sizeof owner); memset(&waiter, 0, sizeof waiter);
    memset(&third, 0, sizeof third); memset(other, 0, sizeof other);
    owner.prio = owner.effective = waiter.prio = waiter.effective = third.prio = third.effective = 44;
    owner.mask = 0x3f; waiter.mask = third.mask = 1;
    owner.cur_core = owner.core = 0; waiter.cur_core = third.cur_core = -1;
    owner.hthr = &owner; owner.handle = 0x108d; waiter.handle = 0x1001;
    owner.cseq = 0; waiter.cseq = 1; third.cseq = 2;
    g_core_owner[0] = &owner; g_core_wait = &waiter; tcur = &owner;
    g_diag = rt_trace = g_ap_int = lock_depth = signals = stop_calls = resume_calls = 0;
    g_ap = stop_result = resume_result = 1; g_ap_can = 0; resume_to = 0; host_transition = NULL;
    g_pre_n = g_pre_ns = g_pre_max = g_pre_req = g_pre_stale = 0;
    g_ap_deferred = g_ap_host = g_ap_fail = g_ap_pc = g_ap_sent = g_ap_taken = g_ap_lost = 0;
    stop_rip = 0x1500;
}
static void request(void) { lock(); core_kick(); unlock(); }
static int try_(RtThread *w) { lock(); int r = ap_try(w); unlock(); CHECK(!owner.ap_stop); return r; }
// While the owner is being stopped ...
static void gives_up_by_itself(void) {   // ... it gives its core to the waiter and takes the idle one
    RtThread *self = tcur;
    tcur = &owner; kern_checkpoint(); tcur = self;
    CHECK(waiter.cur_core == 0 && owner.cur_core == 1);
}
static void second_waiter(void) {        // ... another one who wants its core comes
    third.target = &owner;
    now += AP_GAP_NS;
    lock(); CHECK(ap_try(&third) == AP_RETRY); unlock();
    CHECK(stop_calls == 1 && owner.ap_stop);
}
// The owner during a timed sleep of the waiter (which drops G): it polls in lifted code, and gives its core up only in
// kern_ap_stub, where ap_try sent it.
static void poll_owner(void) {
    if (!owner.ap_pending) return;
    RtThread *self = tcur;
    unlock(); tcur = &owner; kern_ap_yield(); tcur = self; lock();
}
static void full(void) {
    for (int c = 1; c < NCORE; c++) { other[c].prio = other[c].effective = 44; other[c].mask = 1ull << c; other[c].cur_core = c; g_core_owner[c] = &other[c]; }
}
int main(void) {
    // Exhaust all six-core affinity/occupancy combinations. Specification:
    // the origin does not count; only a different idle permitted core counts.
    for (unsigned mask = 0; mask < 64; mask++) for (unsigned busy = 0; busy < 64; busy++) for (int from = 0; from < 6; from++) {
        reset(); owner.mask = mask;
        for (int c = 0; c < 6; c++) g_core_owner[c] = busy & (1u << c) ? &other[c] : NULL;
        unsigned available = mask & ~busy & 63u & ~(1u << from);
        CHECK(core_can_relocate(&owner, from) == !!available);
    }
    reset(); request();
    CHECK(owner.preempt && waiter.target == &owner && owner.cur_core == 0 && waiter.cur_core == -1);
    kern_checkpoint();
    CHECK(waiter.cur_core == 0 && owner.cur_core == 1 && g_core_owner[0] == &waiter && g_core_owner[1] == &owner);
    CHECK(!owner.preempt && !g_core_wait && signals == 2 && waiter.cv == 2 && !lock_depth);
    reset(); rt_trace = RT_TRACE_SCHED; g_diag = 1; request(); CHECK(g_pre_req == 1); kern_checkpoint();
    CHECK(g_pre_n == 1 && g_pre_ns > 0 && waiter.cur_core == 0 && owner.cur_core == 1);
    // A different mask must put the owner on core 5, not an arbitrary free core.
    reset(); owner.mask = 0x21; request(); kern_checkpoint(); CHECK(owner.cur_core == 5 && waiter.cur_core == 0);
    reset(); owner.mask = 1; request(); CHECK(!owner.preempt && !waiter.target && !core_better_waiter(&owner, 0));
    reset(); owner.mask = 0x41; request(); CHECK(!owner.preempt && !core_can_relocate(&owner, 0));
    reset(); full(); request(); CHECK(!owner.preempt && !core_better_waiter(&owner, 0));
    // Capacity can appear after the pinned waiter entered an untimed wait.
    // Releasing core1 cannot directly grant mask1, but must request relocation
    // from core0 and wake the waiter so async-preemption retries can start.
    reset(); full(); request(); CHECK(!waiter.target && !owner.preempt && waiter.cv == 0);
    lock(); core_put(&other[1]); unlock();
    CHECK(waiter.target == &owner && owner.preempt && waiter.cv == 1 && waiter.cur_core == -1);
    request(); CHECK(waiter.cv == 1); // unchanged outstanding request is not signalled repeatedly
    kern_checkpoint(); CHECK(waiter.cur_core == 0 && owner.cur_core == 1 && waiter.cv == 2);
    // Same target, previously requested then dropped after its spare was
    // occupied: a later free core must renew both request and wakeup.
    reset(); request(); CHECK(waiter.cv == 1); full(); kern_checkpoint();
    CHECK(waiter.target == &owner && !owner.preempt && waiter.cur_core == -1);
    lock(); core_put(&other[1]); unlock();
    CHECK(waiter.target == &owner && owner.preempt && waiter.cv == 2);
    kern_checkpoint(); CHECK(waiter.cur_core == 0 && owner.cur_core == 1 && waiter.cv == 3);
    reset(); full(); owner.mask = 1; request(); lock(); core_put(&other[1]); unlock();
    CHECK(!owner.preempt && !waiter.target && waiter.cv == 0);
    reset(); waiter.mask = 2; request(); CHECK(!owner.preempt && !core_better_waiter(&owner, 0));
    reset(); waiter.effective = 45; request(); CHECK(!owner.preempt && !core_better_waiter(&owner, 0));
    // Existing strict-priority preemption works even without relocation space.
    reset(); full(); waiter.effective = 43; request(); CHECK(owner.preempt && core_better_waiter(&owner, 0));
    reset(); owner.effective = 30; request(); CHECK(!owner.preempt && !core_better_waiter(&owner, 0));
    reset(); owner.prio = 59; owner.effective = 44; request(); CHECK(owner.preempt);
    // A request is advisory: capacity and waiter liveness are checked again.
    reset(); request(); full(); kern_checkpoint(); CHECK(owner.cur_core == 0 && waiter.cur_core == -1 && !owner.preempt && g_pre_stale == 1);
    reset(); request(); g_core_wait = NULL; kern_checkpoint(); CHECK(owner.cur_core == 0 && !owner.preempt && g_pre_stale == 1);
    reset(); request(); owner.mask = 1; kern_checkpoint(); CHECK(owner.cur_core == 0 && !owner.preempt);
    reset(); request(); waiter.effective = 45; kern_checkpoint(); CHECK(owner.cur_core == 0 && !owner.preempt);
    // Two owners can initially see the same spare core. Only the first may
    // consume it; the other's request must become stale at its safe point.
    reset(); owner.mask = 5; third.mask = 2; waiter.cnext = &third;
    other[1].prio = other[1].effective = 44; other[1].mask = 6;
    other[1].core = other[1].cur_core = 1; g_core_owner[1] = &other[1];
    request(); CHECK(owner.preempt && other[1].preempt);
    kern_checkpoint(); CHECK(owner.cur_core == 2 && waiter.cur_core == 0);
    tcur = &other[1]; kern_checkpoint();
    CHECK(other[1].cur_core == 1 && third.cur_core == -1 && !other[1].preempt && g_pre_stale == 1);
    // Deferred kernel switching retains guest disable/interrupt-flag semantics.
    reset(); ap_tlr(&owner)[0] = 1; request(); kern_checkpoint();
    CHECK(owner.cur_core == 0 && waiter.cur_core == -1 && ap_tlr(&owner)[1] == 1 && !owner.preempt && g_ap_deferred == 1);
    ap_tlr(&owner)[0] = 0; ap_sync(&owner); CHECK(owner.cur_core == 1 && waiter.cur_core == 0);
    // Grant order remains priority then queue sequence, not linked-list order.
    reset(); waiter.cnext = &third; third.effective = 43; request(); kern_checkpoint();
    CHECK(third.cur_core == 0 && owner.cur_core == 1 && g_core_wait == &waiter);
    reset(); waiter.cnext = &third; third.cseq = 0; request(); kern_checkpoint();
    CHECK(third.cur_core == 0 && owner.cur_core == 1 && g_core_wait == &waiter);
    // Actual async interrupt gate: host code and disable counts forbid redirect.
    reset(); request(); owner.host_depth = 1; CHECK(try_(&waiter) == AP_RETRY && stop_calls == 0 && g_ap_host == 1);
    reset(); request(); ap_tlr(&owner)[0] = 1; CHECK(try_(&waiter) == AP_RETRY && !stop_calls && ap_tlr(&owner)[1] == 1);
    reset(); request(); host_transition = &owner; CHECK(try_(&waiter) == AP_RETRY && stop_calls == 1 && resume_calls == 1 && resume_to == 0);
    reset(); request(); stop_rip = 0x3000; CHECK(try_(&waiter) == AP_RETRY && resume_to == 0 && g_ap_pc == 1);
    reset(); request(); stop_result = 0; CHECK(try_(&waiter) == AP_RETRY && !resume_calls && g_ap_fail == 1);
    reset(); request(); CHECK(try_(&waiter) == AP_SENT && owner.ap_pending && resume_calls == 1 && resume_to != 0);
    kern_ap_yield(); CHECK(!owner.ap_pending && owner.cur_core == 1 && waiter.cur_core == 0 && g_ap_taken == 1);
    reset(); request(); CHECK(try_(&waiter) == AP_SENT); full(); kern_ap_yield();
    CHECK(owner.cur_core == 0 && waiter.cur_core == -1 && !owner.ap_pending && !g_ap_taken);
    // Sent to the stub and on its way through it (host code): left alone, however long it takes.
    reset(); request(); CHECK(try_(&waiter) == AP_SENT && owner.ap_rip == 0x1500);
    for (int i = 0; i < 3; i++) {
        now += AP_GAP_NS; stop_rip = 0x3000;
        CHECK(try_(&waiter) == AP_RETRY && resume_to == 0 && owner.ap_rip == 0x1500 && owner.ap_pending);
    }
    // In lifted code again without having been there: the redirection was lost, and the next one goes out. Before, an
    // owner whose redirection was lost was never interrupted again and its core never came back.
    now += AP_GAP_NS; stop_rip = 0x1600;
    CHECK(try_(&waiter) == AP_SENT && g_ap_lost == 1 && g_ap_sent == 2 && resume_to != 0 && owner.ap_rip == 0x1600);
    now += AP_GAP_NS; stop_rip = 0x1700; CHECK(try_(&waiter) == AP_SENT && g_ap_lost == 2 && owner.ap_rip == 0x1700);
    kern_ap_yield(); CHECK(!owner.ap_pending && owner.cur_core == 1 && waiter.cur_core == 0 && g_ap_taken == 1);
    CHECK(g_ap_lost == 2);
    // An owner that gives its core up by itself with the flag still set was never in the stub: counted, and reachable
    // again the next time it owns a core.
    reset(); request(); CHECK(try_(&waiter) == AP_SENT && owner.ap_pending);
    lock(); core_put(&owner); unlock();
    CHECK(!owner.ap_pending && g_ap_lost == 1 && owner.cur_core == -1 && waiter.cur_core == 0);
    CHECK(g_ap_spin_ok == 0);
    // What can happen while a stop is waited for, now that the kernel lock is free meanwhile. The owner gives its core up
    // by itself: found in host code it goes on untouched; found in game code on its next core it is sent to the stub all
    // the same, and kern_ap_yield, which asks again, keeps the core.
    reset(); request(); during_stop = gives_up_by_itself; stop_rip = 0x3000;
    CHECK(try_(&waiter) == AP_RETRY && resume_calls == 1 && resume_to == 0 && !owner.ap_pending);
    reset(); request(); during_stop = gives_up_by_itself; settles = 0;
    CHECK(try_(&waiter) == AP_SENT && owner.ap_pending && owner.cur_core == 1);
    kern_ap_yield(); CHECK(owner.cur_core == 1 && !owner.ap_pending && !g_ap_taken && settles == 1);
    // A second waiter leaves the owner to the first one.
    reset(); request(); during_stop = second_waiter;
    CHECK(try_(&waiter) == AP_SENT && resume_calls == 1);
    // The redirection is refused: the owner goes on where it stood and counts as never sent.
    reset(); request(); resume_result = 0; CHECK(try_(&waiter) == AP_RETRY && !owner.ap_pending && g_ap_fail == 1);
    // The waiter is given the core in that time: its signal found nobody asleep, so core_take looks again and does not
    // sleep at all.
    reset(); g_ap_int = g_ap_can = 1; g_core_wait = NULL; waiter.prio = waiter.effective = 43; tcur = &waiter;
    during_stop = gives_up_by_itself;
    lock(); core_take(&waiter); unlock();
    CHECK(waiter.cur_core == 0 && owner.cur_core == 1 && stop_calls == 1 && !lock_depth);
    // Without asynchronous preemption (TOTK_ASYNC_PREEMPT=0 and 2) an owner that only polls is left alone for
    // AP_RESCUE_NS and then interrupted all the same: the wait always ends.
    reset(); g_ap = 0; g_ap_can = 1; g_core_wait = NULL; timed_wait = poll_owner; timed_waits = 0;
    waiter.prio = waiter.effective = 43; tcur = &waiter;
    lock(); core_take(&waiter); unlock();
    CHECK(waiter.cur_core == 0 && owner.cur_core == 1 && stop_calls == 1 && g_ap_sent == 1 && g_ap_taken == 1);
    CHECK(timed_waits == 2 && timed_ms[0] == 100 && timed_ms[1] == 1);
    // With it the first interruption comes at once.
    reset(); g_ap_int = g_ap_can = 1; g_core_wait = NULL; timed_waits = 0;
    waiter.prio = waiter.effective = 43; tcur = &waiter;
    lock(); core_take(&waiter); unlock();
    CHECK(waiter.cur_core == 0 && owner.cur_core == 1 && timed_waits == 1 && timed_ms[0] == 1);
    timed_wait = NULL;
    printf("core relocation: %d checks passed\n", checks);
    return 0;
}
'''


# A thread that ends while two wait for its core: the better one gets it, the other one still had asked for it.
EXIT_HEAD = r'''
typedef struct PlatFiber PlatFiber;
#define S_OFF 9
#define TLR_SIZE 0x200
#define THREAD_OBJ_SIZE 0x400
#define TLS_SIZE 0x2000
static RtThread *g_all, *g_main, *g_render;
static void plat_fiber_unself(void) { }
static void plat_intr_free(void *t) { (void)t; }
static void wake_sync_waiters(void) { }
static void mem_kernel_free(void *p, uint64_t n) { (void)p; (void)n; }
static void plat_aligned_free(void *p) { (void)p; }
#define free(p) memset(p, 0xdd, sizeof(RtThread))   // what another allocation would write there
'''
EXIT_MAIN = r'''
#undef free
static RtThread *exiting;
static void stop_ends(void) {
    CHECK(lock_depth == 1 && exiting->hthr && !exiting->exited && exiting->prio == 50);   // nothing of it is gone yet
    unlock(); untimed_wait = NULL;
    stop_end(exiting, 5);
    CHECK(exiting->cv == 1 && g_stop_frame == 5 && g_stop_most == 5);
}
int main(void) {
    static Cpu cpu;
    RtThread *owner = calloc(1, sizeof *owner), *waiter = calloc(1, sizeof *waiter), *better = calloc(1, sizeof *better);
    RtThread *all[] = {owner, waiter, better};
    for (int i = 0; i < 3; i++) all[i]->all = g_all, g_all = all[i], all[i]->mask = 1, all[i]->cur_core = -1, all[i]->cseq = i;
    owner->prio = owner->effective = 50, waiter->prio = waiter->effective = 44, better->prio = better->effective = 40;
    owner->cur_core = 0, owner->closed = 1, owner->cpu = &cpu, owner->hthr = owner;
    g_core_owner[0] = tcur = owner;
    lock(); g_core_wait = waiter; core_kick();
    CHECK(waiter->target == owner && owner->preempt);
    better->cnext = waiter, g_core_wait = better; core_kick(); unlock();
    CHECK(better->target == owner && waiter->target == owner);
    exiting = owner, owner->ap_stop = 1, untimed_wait = stop_ends;   // the other one is stopping it right now
    thread_finish(owner);   // ended and closed: freed, once the stop is over
    CHECK(!untimed_wait);
    CHECK(better->cur_core == 0 && g_core_owner[0] == better && g_core_wait == waiter);
    CHECK(owner->prio == (int)0xdddddddd);
    CHECK(!waiter->target);   // ap_try reads it every millisecond: which core it has, its TLR, its host thread to stop
    lock(); CHECK(ap_try(waiter) == AP_NONE && !stop_calls); core_kick(); unlock();
    CHECK(waiter->target == better || !waiter->target);
    printf("core relocation: %d checks passed\n", checks);
    return 0;
}
'''


@unittest.skipUnless(CC.is_file(), "C compiler required (aod_toolchain.GPU_CC)")
class CoreRelocationTests(unittest.TestCase):
    def test_a_thread_that_ended_is_nobodys_target(self):
        kernel = (ROOT / "runtime/kernel.c").read_text(encoding="utf-8")
        head = HEAD.replace("    uint64_t ap_last, ap_rip;\n};", "    uint64_t ap_last, ap_rip;\n    struct RtThread *all;\n    int exited, "
                            "closed;\n    void *base_fiber, *tls;\n    Cpu *cpu;\n};")
        self.assertNotEqual(head, HEAD)
        source = "\n".join(kernel.splitlines()[:6]) + "\n" + head + EXIT_HEAD
        for signature in ("static int core_allowed(", "static int prio_of(", "static volatile uint16_t *ap_tlr(",
                          "static int stop_begin(", "static void stop_end(", "static int ap_try(",
                          "static void core_count(", "static void core_grant(", "static void core_put(",
                          "static int core_can_relocate(", "static void core_kick(", "static void thr_free(",
                          "static void thread_finish("):
            source += function(kernel, signature)
        with tempfile.TemporaryDirectory(prefix="core-target-") as temporary:
            path = Path(temporary) / "fixture.c"
            path.write_text(source + EXIT_MAIN, encoding="utf-8")
            exe = path.with_name("fixture.exe")
            build = subprocess.run([str(CC), "-std=gnu11", "-O1", "-w", str(path), "-o", str(exe)], capture_output=True, text=True,
                                   timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("checks passed", run.stdout)

    def test_affinity_priority_stale_requests_and_safe_point_progress(self):
        kernel = (ROOT / "runtime/kernel.c").read_text(encoding="utf-8")
        # Preserve source attribution in the temporary native extraction.
        source = "\n".join(kernel.splitlines()[:6]) + "\n" + HEAD
        for signature in (
            "static int core_allowed(", "static int prio_of(", "static volatile uint16_t *ap_tlr(",
            "static int ap_disabled(", "static int stop_begin(", "static void stop_end(", "static int ap_try(",
            "static void core_count(",
            "static void core_grant(", "static void core_put(", "static int core_can_relocate(",
            "static int core_better_waiter(", "static void core_kick(", "static void core_take(",
            "void kern_checkpoint(", "void kern_ap_yield(", "static void ap_sync(",
        ):
            source += function(kernel, signature)
        source += TAIL
        with tempfile.TemporaryDirectory(prefix="core-relocation-") as temporary:
            path = Path(temporary) / "fixture.c"
            path.write_text(source, encoding="utf-8")
            for optimization in ("0", "2"):
                with self.subTest(optimization=optimization):
                    exe = path.with_name(f"fixture-{optimization}.exe")
                    build = subprocess.run([str(CC), "-std=gnu11", f"-O{optimization}", "-Wall", "-Wextra", "-Werror",
                                            str(path), "-o", str(exe)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
                    env = dict(os.environ)
                    env["HWAOI_CORE_STALL_DIAG"] = "0"
                    run = subprocess.run([str(exe)], env=env, capture_output=True, text=True, timeout=15)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("checks passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
