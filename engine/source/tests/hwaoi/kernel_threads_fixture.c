/* The whole of runtime/kernel.c and the platform layer on real threads, without the game (test_kernel_threads.py).
 *
 * Guest threads are C functions here that enter the kernel as svc.c does. What stands for game code that never enters it is
 * game_spin, which has a code range of its own, as the lifted modules have. Each case asks whether something happened at all
 * while a thread that only ends on our word was still running, so a slow or busy PC changes nothing: LIMIT_MS is only how
 * long a broken kernel is waited for. */
#include "platform/platform.h"

/* kernel.c stops threads through these: a case makes a stop take long and looks at what happens meanwhile. */
static int test_intr_stop(PlatIntr *t, uint64_t *rip, uint64_t *rsp);
static void test_intr_free(PlatIntr *t);
#define plat_intr_stop test_intr_stop
#define plat_intr_free test_intr_free
#include "../../runtime/kernel.c"
#undef plat_intr_stop
#undef plat_intr_free

#include <stdarg.h>

#define LIMIT_MS 8000
#define SELF 0xffff8000u
static void say(const char *format, ...) {
    va_list a;
    va_start(a, format);
    vprintf(format, a);
    va_end(a);
    puts("");
    fflush(stdout);
}
#define CHECK(x) do { if (!(x)) { say("line %d: %s", __LINE__, #x); plat_exit_now(1); } } while (0)

/* ---- game code */
extern char gen_lo[], gen_hi[];
void game_spin(volatile uint64_t *until);   /* until *until is not 0 */
uint64_t game_sum(uint64_t n);              /* n + (n - 1) + ... + 1, wrong when an interruption lost a register or a flag */
#ifdef _WIN32
#define GEN_SECTION ".section .gen,\"xr\"\n"
#define GEN_ARGUMENT "%rcx"
#else
#define GEN_SECTION ".section .gen,\"ax\",@progbits\n"
#define GEN_ARGUMENT "%rdi"
#endif
__asm__(GEN_SECTION ".p2align 4\n.globl gen_lo\ngen_lo: ret\n.globl game_spin\ngame_spin:\n1: pause\n cmpq $0, (" GEN_ARGUMENT
        ")\n je 1b\n ret\n.p2align 4\n.globl game_sum\ngame_sum:\n movq " GEN_ARGUMENT ", %rdx\n xorl %eax, %eax\n vmovq %rdx, %xmm5\n"
        "2: addq %rdx, %rax\n subq $1, %rdx\n jnz 2b\n vmovq %xmm5, %r8\n cmpq " GEN_ARGUMENT ", %r8\n je 3f\n xorl %eax, %eax\n3: ret\n"
        ".p2align 4\n.globl gen_hi\ngen_hi: ret\n.text\n");
static const GuestFn gen_fns[2] = {(GuestFn)(uintptr_t)gen_lo, (GuestFn)(uintptr_t)gen_hi};

/* ---- what kernel.c takes from the rest of the runtime */
unsigned rt_trace;
void rt_log(const char *format, ...) {
    if (!getenv("KERNEL_LOG")) return;
    va_list a;
    va_start(a, format);
    vprintf(format, a);
    va_end(a);
    puts("");
}
void rt_fatal(const char *format, ...) {
    va_list a;
    va_start(a, format);
    vprintf(format, a);
    va_end(a);
    say(" (fatal)");
    plat_exit_now(70);
}
const char *cfg_get(const char *name) { (void)name; return NULL; }
const char *cfg_value(const char *name) { (void)name; return "1"; }
int cfg_bool(const char *name) { (void)name; return 0; }
int cfg_int(const char *name) { (void)name; return 20; }
int rt_linked_modules(RtModule *m, int n) {
    (void)n;
    memset(m, 0, sizeof *m);
    m->fns = (void *)gen_fns, m->count = 2;
    return 1;
}
void *mem_kernel_alloc(uint64_t size, uint64_t align) {
    void *p = plat_aligned_alloc(size, align < 16 ? 16 : align);
    CHECK(p);
    return memset(p, 0, size);
}
void mem_kernel_free(void *p, uint64_t size) { (void)size; plat_aligned_free(p); }
const RtGuestLayout *mem_layout(void) {
    static RtGuestLayout L;
    if (!L.stack.size) L.stack.size = 1 << 20, L.stack.base = (uint64_t)(uintptr_t)plat_mem_alloc(1 << 20);
    return &L;
}
const char *ldr_describe(uint64_t a, char *out, int n) { snprintf(out, (size_t)n, "%llx", (unsigned long long)a); return out; }
uint64_t ldr_symbol(const char *name) { (void)name; return 0; }
void perf_main_thread(void) {}
int64_t frame_step_world_us(void) { return 0; }
void rt_svc(Cpu *c, uint32_t imm, uint64_t pc) { (void)c; (void)imm; (void)pc; }
void rt_dispatch(Cpu *c) { (void)c; }
void ipc_handle_closed(int kind, void *obj) { (void)kind; (void)obj; }
void ipc_session_retain(struct IpcSession *s) { (void)s; }
uint64_t rt_call(Cpu *c, uint64_t fn, int n, ...) {
    (void)n;
    ((void (*)(Cpu *))(uintptr_t)fn)(c);
    return 0;
}

/* ---- guest threads */
static uint64_t svc(Cpu *c, uint32_t imm, uint64_t a, uint64_t b, uint64_t d, uint64_t e) {   /* svc.c rt_svc */
    kern_checkpoint();
    int *depth = kern_host_depth(c->thread);
    __atomic_store_n(depth, *depth + 1, __ATOMIC_RELAXED);
    c->x[0] = a, c->x[1] = b, c->x[2] = d, c->x[3] = e;
    kern_svc(c, imm);
    __atomic_store_n(depth, *depth - 1, __ATOMIC_RELAXED);
    return c->x[0];
}
static uint32_t create(Cpu *c, void (*fn)(Cpu *), int prio, int core) {
    static char stacks[64][4096];
    static int n;
    c->x[0] = 0, c->x[1] = (uint64_t)(uintptr_t)fn, c->x[2] = 0;
    c->x[3] = (uint64_t)(uintptr_t)stacks[++n % 64], c->x[4] = (uint64_t)prio, c->x[5] = (uint64_t)core;
    CHECK(kern_svc(c, 0x08) && !c->x[0]);
    return (uint32_t)c->x[1];
}
static void start(Cpu *c, uint32_t h) { CHECK(!svc(c, 0x09, h, 0, 0, 0)); }
static void leave(Cpu *c) { svc(c, 0x0A, 0, 0, 0, 0); }
static RtThread *thread(uint32_t h) {
    lock();
    RtThread *t = h_peek(h, O_THREAD);
    unlock();
    return t;
}
static int waits_for_a_core(uint32_t h) {
    lock();
    int yes = 0;
    for (RtThread *w = g_core_wait; w; w = w->cnext) yes |= w->handle == h;
    unlock();
    return yes;
}
static int until(volatile uint64_t *flag) {   /* whether it was set within LIMIT_MS; host time, the kernel is left alone */
    for (uint64_t end = plat_now_ms() + LIMIT_MS; !*flag && plat_now_ms() < end;) plat_sleep_ms(1);
    return *flag != 0;
}
#define UNTIL(x) do { uint64_t end_ = plat_now_ms() + LIMIT_MS; while (!(x)) { CHECK(plat_now_ms() < end_ && #x); plat_sleep_ms(1); } } while (0)

static volatile uint32_t mutex;
static void mutex_lock(Cpu *c) {   /* as the SDK's: the kernel hands the word over, or says that it has changed */
    uint32_t me = ((RtThread *)c->thread)->handle;
    for (;;) {
        uint32_t v = 0;
        if (__atomic_compare_exchange_n(&mutex, &v, me, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return;
        if (!(v & WAITERS_BIT) &&
            !__atomic_compare_exchange_n(&mutex, &v, v | WAITERS_BIT, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) continue;
        CHECK(!svc(c, 0x1A, v & ~WAITERS_BIT, (uint64_t)(uintptr_t)&mutex, me, 0));
        if ((__atomic_load_n(&mutex, __ATOMIC_SEQ_CST) & ~WAITERS_BIT) == me) return;
    }
}
static void mutex_unlock(Cpu *c) {
    uint32_t me = ((RtThread *)c->thread)->handle;
    if (!__atomic_compare_exchange_n(&mutex, &me, 0, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST))
        svc(c, 0x1B, (uint64_t)(uintptr_t)&mutex, 0, 0, 0);
}

static volatile uint64_t f[8];      /* each case's own flags */
static volatile uint64_t stop_spin; /* what game_spin waits for */
static uint32_t ha, hb, hc;
static void spinner(Cpu *c) { f[7] = 1; game_spin(&stop_spin); leave(c); }

/* ---- the computed priority is acted on */
/* L (50) has the mutex and waits for core 0, M (44) too; H (30) runs there and blocks on the mutex. */
static void donate_l(Cpu *c) {
    mutex_lock(c);
    f[0] = 1;
    while (!f[1]) svc(c, 0x0C, 0, SELF, 0, 0);   /* gives the core to H at one of these */
    mutex_unlock(c);
    leave(c);
}
static void donate_h(Cpu *c) {
    f[1] = 1;
    start(c, hc);
    UNTIL(waits_for_a_core(ha) && waits_for_a_core(hc));
    mutex_lock(c);
    f[2] = 1;
    mutex_unlock(c);
    leave(c);
}
static int case_donate(Cpu *c) {
    ha = create(c, donate_l, 50, 0), hb = create(c, donate_h, 30, 0), hc = create(c, spinner, 44, 0);
    start(c, ha);
    CHECK(until(&f[0]));
    start(c, hb);
    return until(&f[2]);   /* H has the mutex while M still has game code to run */
}

static void ran(Cpu *c) { f[0] = 1; leave(c); }
static int case_set_priority(Cpu *c) {
    ha = create(c, spinner, 44, 0), hb = create(c, ran, 50, 0);
    start(c, ha);
    CHECK(until(&f[7]));
    start(c, hb);
    UNTIL(waits_for_a_core(hb));
    CHECK(!svc(c, 0x0D, hb, 30, 0, 0));
    return until(&f[0]);
}
static int case_core_mask(Cpu *c) {   /* core 1 is idle */
    ha = create(c, spinner, 44, 0), hb = create(c, ran, 50, 0);
    start(c, ha);
    CHECK(until(&f[7]));
    start(c, hb);
    UNTIL(waits_for_a_core(hb));
    CHECK(!svc(c, 0x0F, hb, 1, 3, 0));
    return until(&f[0]);
}

/* L (50) has the mutex and core 0, at 30 as H waits for it; W (45) waits for core 0. L unlocks: it is 50 again. */
static void unlock_l(Cpu *c) {
    mutex_lock(c);
    f[0] = 1;
    while (!f[1]) plat_sleep_ms(1);
    mutex_unlock(c);
    game_spin(&stop_spin);
    leave(c);
}
static void unlock_h(Cpu *c) { mutex_lock(c); game_spin(&stop_spin); leave(c); }
static void unlock_w(Cpu *c) { f[2] = 1; leave(c); }
static int case_unlock(Cpu *c) {
    ha = create(c, unlock_l, 50, 0), hb = create(c, unlock_h, 30, 1), hc = create(c, unlock_w, 45, 0);
    start(c, ha);
    CHECK(until(&f[0]));
    start(c, hb);
    UNTIL(kern_thread_state(hb) == KERN_WAIT_LOCK);
    start(c, hc);
    UNTIL(waits_for_a_core(hc));
    f[1] = 1;
    return until(&f[2]);
}

/* T (30) waits for a condition variable, L (50) has its mutex and waits for core 0, where M (44) runs. The signal makes T
 * wait for the mutex. */
static uint32_t key;
static void condvar_t(Cpu *c) {
    mutex_lock(c);
    svc(c, 0x1C, (uint64_t)(uintptr_t)&mutex, (uint64_t)(uintptr_t)&key, ((RtThread *)c->thread)->handle, (uint64_t)-1);
    f[2] = 1;
    mutex_unlock(c);
    leave(c);
}
static int case_condvar(Cpu *c) {
    ha = create(c, donate_l, 50, 0), hb = create(c, condvar_t, 30, 1), hc = create(c, spinner, 44, 0);
    start(c, hb);
    UNTIL(kern_thread_state(hb) == KERN_WAIT_CONDVAR);
    start(c, ha);
    CHECK(until(&f[0]));
    start(c, hc);
    CHECK(until(&f[7]));   /* M has taken the core from L */
    f[1] = 1;
    UNTIL(waits_for_a_core(ha));
    svc(c, 0x1D, (uint64_t)(uintptr_t)&key, 1, 0, 0);
    return until(&f[2]);
}

/* ---- a stop that takes long */
enum { STOP_PLAIN, STOP_SVCS, STOP_END };
static volatile int stop_kind;
static volatile uint64_t svcs, freed, stops, stops_ok;
static int test_intr_stop(PlatIntr *t, uint64_t *rip, uint64_t *rsp) {
    int kind = stops++ ? STOP_PLAIN : stop_kind;   /* the first one */
    if (kind == STOP_SVCS) {        /* as when the owner has no processor: does anybody get into the kernel? */
        uint64_t from = svcs, end = plat_now_ms() + LIMIT_MS;
        while (svcs < from + 50 && plat_now_ms() < end) plat_sleep_ms(1);
        stops_ok = svcs >= from + 50;
    } else if (kind == STOP_END) {  /* the owner ends meanwhile: it is not gone before we are done with it */
        f[0] = 1;
        uint64_t end = plat_now_ms() + LIMIT_MS;
        while (!f[1] && plat_now_ms() < end) plat_sleep_ms(1);
        for (int i = 0; i < 100 && !freed; i++) plat_sleep_ms(5);
        stops_ok = f[1] && !freed;
        if (freed) return 0;
    }
    return plat_intr_stop(t, rip, rsp);
}
static void test_intr_free(PlatIntr *t) {
    if (tcur == NULL && f[1]) freed = 1;   /* thread_finish of the case's owner */
    plat_intr_free(t);
}
static void svc_loop(Cpu *c) {
    while (!stop_spin) svc(c, 0x0C, 0, SELF, 0, 0), svcs++;
    leave(c);
}
static void stop_waiter(Cpu *c) { f[2] = 1; leave(c); }
static int case_stop_lets_others_in(Cpu *c) {
    stop_kind = STOP_SVCS;
    ha = create(c, spinner, 50, 0), hb = create(c, svc_loop, 44, 1), hc = create(c, stop_waiter, 44, 0);
    start(c, ha), start(c, hb);
    CHECK(until(&f[7]));
    start(c, hc);
    return until(&f[2]) && stops_ok;
}
static void ending_owner(Cpu *c) {
    f[7] = 1;
    game_spin(&f[0]);
    f[1] = 1;
    leave(c);
}
static int case_owner_ends_in_a_stop(Cpu *c) {
    stop_kind = STOP_END;
    ha = create(c, ending_owner, 50, 0), hc = create(c, stop_waiter, 44, 0);
    CHECK(!svc(c, 0x0F, ha, 0, 3, 0));   /* it gives core 0 to the waiter on its way out and ends on core 1 */
    start(c, ha);
    CHECK(until(&f[7]));
    CHECK(!svc(c, 0x16, ha, 0, 0, 0));   /* its handle is closed: it is freed as it ends */
    start(c, hc);
    return until(&f[2]) && stops_ok;
}

/* ---- events */
static uint32_t event_w[24], event_r[24], waiters[24];
static volatile uint64_t results[24];
static volatile int32_t next_waiter;
static void event_new(Cpu *c, int i) {
    svc(c, 0x45, 0, 0, 0, 0);
    event_w[i] = (uint32_t)c->x[1], event_r[i] = (uint32_t)c->x[2];
}
static void event_waiter(Cpu *c) {
    int i = plat_inc32(&next_waiter) - 1;
    uint32_t h = event_r[i];
    for (;;) {
        uint32_t r = (uint32_t)svc(c, 0x18, 0, (uint64_t)(uintptr_t)&h, 1, (uint64_t)-1);
        if (r) { results[i] = r; leave(c); }
        svc(c, 0x17, h, 0, 0, 0);
        plat_inc64((volatile int64_t *)&results[i]);
    }
}
static int case_events(Cpu *c) {
    enum { N = 20, ROUNDS = 40 };
    for (int i = 0; i < N; i++) event_new(c, i);
    for (int i = 0; i < N; i++) start(c, waiters[i] = create(c, event_waiter, 44, i % 2));
    for (int i = 0; i < N; i++) UNTIL(kern_thread_state(waiters[i]) == KERN_WAIT_SYNC);
    uint64_t before = 0, after = 0;
    int first = -1;   /* the thread that took event 0 */
    svc(c, 0x11, event_w[0], 0, 0, 0);
    UNTIL(results[0] == 1);
    for (int i = 0; i < N; i++) UNTIL(kern_thread_state(waiters[i]) == KERN_WAIT_SYNC);
    for (int i = 0; i < N; i++) if (thread(waiters[i])->nblk == 2) first = i;
    CHECK(first >= 0);
    for (int i = 0; i < N; i++) if (i != first) before += thread(waiters[i])->nblk;
    for (uint64_t k = 2; k < ROUNDS + 2; k++) {
        svc(c, 0x11, event_w[0], 0, 0, 0);
        UNTIL(results[0] == k);
        UNTIL(kern_thread_state(waiters[first]) == KERN_WAIT_SYNC);
    }
    for (int i = 0; i < N; i++) if (i != first) after += thread(waiters[i])->nblk;
    say("%d signals of one event woke the %d other waiters %llu times", ROUNDS, N - 1, (unsigned long long)(after - before));
    if (after != before) return 0;
    /* A handle that is closed under a waiter: an answer at the next signal, as before. Each waiter's own event wakes it. */
    CHECK(!svc(c, 0x16, event_r[1], 0, 0, 0));
    svc(c, 0x11, event_w[2], 0, 0, 0);
    UNTIL(results[1] == KERN_R_BAD_HANDLE && results[2] == 1);
    for (int i = 3; i < N; i++) svc(c, 0x11, event_w[i], 0, 0, 0);
    for (int i = 3; i < N; i++) UNTIL(results[i] == 1);
    return 1;
}

/* ---- what the log says of a slow frame */
static void frame_signal(Cpu *c) {
    UNTIL(kern_thread_state(g_main->handle) == KERN_WAIT_SYNC);
    plat_sleep_ms(20);
    svc(c, 0x11, event_w[0], 0, 0, 0);
    leave(c);
}
static void frame_release(void *arg) {
    (void)arg;
    UNTIL(g_main && waits_for_a_core(g_main->handle));
    plat_sleep_ms(40);
    stop_spin = 1;
}
static int case_frame(Cpu *c) {
    KernFrame k;
    event_new(c, 0);
    uint64_t a0 = plat_now_ns();
    kern_frame_take(&k);
    uint64_t a1 = plat_now_ns();
    svc(c, 0x0B, 40000000, 0, 0, 0);                              /* asleep */
    start(c, create(c, frame_signal, 44, 1));
    CHECK(!svc(c, 0x18, 0, (uint64_t)(uintptr_t)&event_r[0], 1, (uint64_t)-1));   /* another thread's event */
    int away = kern_core_away();
    plat_sleep_ms(30);                                            /* the host, without the core */
    kern_core_back(&away);
    plat_sleep_ms(50);                                            /* on a core */
    uint64_t b0 = plat_now_ns();
    kern_frame_take(&k);
    uint64_t b1 = plat_now_ns();
    const KernTimes *g = &k.game;
    say("ran %.1f core %.1f others %.1f host %.1f slept %.1f of %.1f ms", g->run / 1e6, g->core / 1e6, g->others / 1e6,
        g->host / 1e6, g->sleep / 1e6, (b0 - a1) / 1e6);
    uint64_t sum = g->run + g->core + g->others + g->host + g->sleep;
    CHECK(g->sleep >= 39000000 && g->others >= 19000000 && g->host >= 29000000 && g->run >= 49000000);
    CHECK(sum >= b0 - a1 && sum <= b1 - a0);                      /* nothing is counted twice or left out */
    CHECK(!memcmp(&k.present, &k.game, sizeof k.game));           /* one thread is both here */
    /* Waiting for a core: this thread moves to core 0, which the spinner (30) has until 40 ms after that. */
    start(c, create(c, spinner, 30, 0));
    CHECK(until(&f[7]));
    CHECK(plat_thread_spawn(frame_release, NULL, "release", 0));
    svc(c, 0x0F, SELF, 0, 1, 0);
    kern_frame_take(&k);
    CHECK(k.game.core >= 39000000);
    return 1;
}

/* ---- everything at once: threads of all priorities that take the mutex, run game code, sleep, wait for events and
 * conditions, change each other's priority and end, while new ones begin. Nothing may be lost, stand still or be freed early. */
enum { CROWD = 12, TURNS = 60 };
static uint64_t guarded[2];         /* under the mutex: always equal */
static volatile uint64_t sections, generations;
static volatile uint32_t crowd[CROWD];
static uint32_t dice(uint32_t *seed) { return *seed ^= *seed << 13, *seed ^= *seed >> 17, *seed ^= *seed << 5; }
static void crowd_thread(Cpu *c) {
    uint32_t seed = ((RtThread *)c->thread)->handle * 2654435761u + (uint32_t)plat_inc64((volatile int64_t *)&generations) * 977u + 1;
    for (int turn = 0; turn < TURNS; turn++) {
        uint32_t roll = dice(&seed), i = dice(&seed) % CROWD;
        uint64_t n = 1000 + dice(&seed) % 400000;   /* up to a few tenths of a millisecond */
        switch (roll % 8) {
        case 0: case 1:
            mutex_lock(c);
            CHECK(guarded[0]++ == guarded[1]);
            CHECK(game_sum(n) == n * (n + 1) / 2);
            guarded[1]++;
            mutex_unlock(c);
            plat_inc64((volatile int64_t *)&sections);
            break;
        case 2: CHECK(game_sum(n) == n * (n + 1) / 2); break;
        case 3: svc(c, 0x0B, dice(&seed) % 300000, 0, 0, 0); break;
        case 4:
            svc(c, 0x11, event_w[i], 0, 0, 0);
            break;
        case 5:
            if (!svc(c, 0x18, 0, (uint64_t)(uintptr_t)&event_r[i], 1, 400000)) svc(c, 0x17, event_r[i], 0, 0, 0);
            break;
        case 6:
            if (crowd[i]) svc(c, 0x0D, crowd[i], 28 + dice(&seed) % 32, 0, 0);
            break;
        case 7:
            if (roll & 64) { svc(c, 0x1D, (uint64_t)(uintptr_t)&key, 1, 0, 0); break; }
            mutex_lock(c);
            if (svc(c, 0x1C, (uint64_t)(uintptr_t)&mutex, (uint64_t)(uintptr_t)&key, ((RtThread *)c->thread)->handle, 400000))
                mutex_lock(c);   /* it timed out without the mutex */
            CHECK(guarded[0] == guarded[1]);
            mutex_unlock(c);
            break;
        }
    }
    leave(c);
}
static int case_crowd(Cpu *c) {
    const char *more = getenv("KERNEL_CROWD");   /* for a longer run by hand */
    const uint64_t THREADS = more ? strtoull(more, NULL, 10) : 400;
    uint32_t seed = 1;
    for (int i = 0; i < CROWD; i++) event_new(c, i);
    uint64_t t0 = plat_now_ns(), ended = 0;
    for (uint64_t made = 0; ended < THREADS;) {
        for (int i = 0; i < CROWD && made < THREADS; i++) {
            if (crowd[i]) continue;
            uint32_t h = create(c, crowd_thread, 28 + (int)(dice(&seed) % 32), (int)(dice(&seed) % 2));
            if (dice(&seed) % 2) CHECK(!svc(c, 0x0F, h, 0, 3, 0));
            crowd[i] = h, made++;
            start(c, h);
        }
        uint32_t of[CROWD], n = 0;
        for (int i = 0; i < CROWD; i++) if (crowd[i]) of[n++] = crowd[i];
        uint32_t r = (uint32_t)svc(c, 0x18, 0, (uint64_t)(uintptr_t)of, n, 30000000000);   /* any of them ends */
        if (r) { say("none of %u threads ended in 30 s: %#x", n, r); kern_cores_report(); return 0; }
        uint32_t h = of[c->x[1]];
        for (int i = 0; i < CROWD; i++) if (crowd[i] == h) crowd[i] = 0;
        svc(c, 0x16, h, 0, 0, 0), ended++;
    }
    say("%llu threads, %llu sections, %.1f s: %llu interrupted, %llu gave their core up there, %llu lost", (unsigned long long)ended,
        (unsigned long long)sections, (double)(plat_now_ns() - t0) / 1e9, (unsigned long long)g_ap_sent,
        (unsigned long long)g_ap_taken, (unsigned long long)g_ap_lost);
    lock();
    int left = 0;
    for (RtThread *t = g_all; t; t = t->all) left++;
    unlock();
    return guarded[0] == sections && guarded[0] == guarded[1] && !g_ap_lost && left == 1;   /* each was freed */
}

static const struct { const char *name; int (*fn)(Cpu *); } cases[] = {
    {"donate", case_donate}, {"set-priority", case_set_priority}, {"core-mask", case_core_mask}, {"unlock", case_unlock},
    {"condvar", case_condvar}, {"stop-lets-others-in", case_stop_lets_others_in},
    {"owner-ends-in-a-stop", case_owner_ends_in_a_stop}, {"events", case_events}, {"frame", case_frame}, {"crowd", case_crowd}};
static const char *name;
static void boot(Cpu *c) {
    CHECK(!svc(c, 0x0F, SELF, 2, 4, 0));   /* this thread keeps to core 2; 0 and 1 are the cases' */
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        if (strcmp(cases[i].name, name)) continue;
        int ok = cases[i].fn(c);
        say("%s: %s (%llu stops)", name, ok ? "passed" : "FAILED", (unsigned long long)stops);
        plat_exit_now(!ok);
    }
    say("no case %s", name);
    plat_exit_now(2);
}
int main(int argc, char **argv) {
    if (argc != 2) return 2;
    name = argv[1];
    plat_timer_1ms();
    const char *few = getenv("KERNEL_PROCESSORS");   /* hold this process to so many, by hand: several at once crowd them */
    if (few) CHECK(plat_process_affinity((1ull << atoi(few)) - 1));
    kern_run_on_guest_main(boot);
    return 3;
}
