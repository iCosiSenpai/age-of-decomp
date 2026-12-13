// Packing idle recording copies beside the game's own recordings (Age of Decomp): the game records, reads and releases
// copies while the packing thread compresses one. The actual runtime/nvn_api_cmd.c; the pages, the codec, the thread and
// the clock are stand-ins, so each case happens at the moment it is about. No game, GPU or generated code.
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "nvn_api.h"
#include "nvn_reclaim.h"
#include "platform/platform.h"

#define PROC(n) void nvnp_##n(Cpu *c)
PROC(nvnCommandBufferInitialize); PROC(nvnCommandBufferFinalize); PROC(nvnCommandBufferAddCommandMemory);
PROC(nvnCommandBufferAddControlMemory); PROC(nvnCommandBufferBeginRecording); PROC(nvnCommandBufferEndRecording);
PROC(nvnCommandBufferSetPointSize);
#define U(p) ((uint64_t)(uintptr_t)(p))
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
static uint64_t call(void (*fn)(Cpu *), const uint64_t args[8]) {
    Cpu c = {0};
    memcpy(c.x, args, 8 * sizeof *args);
    fn(&c);
    return c.x[0];
}
#define CALL(n, ...) call(nvnp_##n, (const uint64_t[8]){__VA_ARGS__})

unsigned rt_trace;
GfxStats gfx_counters;
void nvn_called(uint8_t *seen, const char *name) { (void)seen, (void)name; }
void nvn_mode_trace(unsigned k, uint64_t cb, uint64_t h, uint32_t v, uint64_t s) { (void)k, (void)cb, (void)h, (void)v, (void)s; }
uint64_t gfx_replayed_submits(void) { return 0; }
const GfxBackend *gfx_backend(void) { CHECK(!"a GPU wait"); return NULL; }
const char *cfg_get(const char *name) { (void)name; return NULL; }
void nvn_program_memory_stats(NvnMemoryStats *out) { (void)out; }
static void *handed;   // what the game left to the reclaim thread
static uint64_t handed_copies;
static void (*handed_free)(void *);
int nvn_reclaim_submit(void *p, uint64_t n, uint64_t b, void (*fn)(void *)) {
    CHECK(!handed && b);
    handed = p, handed_copies = n, handed_free = fn;
    return 1;
}
void nvn_reclaim_stats(NvnReclaimStats *out) { memset(out, 0, sizeof *out); }
int kern_core_away(void) { return 0; }
void kern_core_back(int *away) { (void)away; }
void rt_log(const char *fmt, ...) { (void)fmt; }
void rt_fatal(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    exit(73);
}
uint64_t rt_call(Cpu *c, uint64_t fn, int n, ...) { (void)c, (void)fn, (void)n; CHECK(!"a memory callback"); return 0; }
int plat_mem_readable(uint64_t addr, uint64_t size) { (void)addr, (void)size; return 0; }

// Reader and writer locks in a PlatMutex's own bytes, as strict as the platform's.
typedef struct { int writer, readers; } Lock;
_Static_assert(sizeof(Lock) <= sizeof(PlatMutex), "fits the lock");
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static void lock_step(PlatMutex *p, int writer, int reader) {
    Lock *l = (Lock *)(void *)p;
    pthread_mutex_lock(&m);
    while (l->writer || (writer && l->readers)) pthread_cond_wait(&changed, &m);
    l->writer += writer, l->readers += reader;
    pthread_mutex_unlock(&m);
}
static void unlock_step(PlatMutex *p, int writer, int reader) {
    Lock *l = (Lock *)(void *)p;
    pthread_mutex_lock(&m);
    l->writer -= writer, l->readers -= reader;
    pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&m);
}
void plat_mutex_lock(PlatMutex *p) { lock_step(p, 1, 0); }
void plat_mutex_unlock(PlatMutex *p) { unlock_step(p, 1, 0); }
void plat_mutex_lock_shared(PlatMutex *p) { lock_step(p, 0, 1); }
void plat_mutex_unlock_shared(PlatMutex *p) { unlock_step(p, 0, 1); }

static volatile uint64_t clock_ms = 1000;
uint64_t plat_now_ns(void) { return clock_ms * 1000000ull; }

// ---- the pages and the codec
enum { PAGE = 4096, MAX = 1 << 20 };
static int live_pages, pages_freed;
static volatile int reading, packing, game_done, waited_out, calls;
static uint8_t stored[MAX];
static size_t stored_n;
void *nvn_pack_pages(size_t n) { live_pages++; return malloc(n); }
void nvn_pack_pages_free(void *p, size_t n) {
    CHECK(!reading);   // the packing thread still reads them
    memset(p, 0xdd, n);
    free(p);
    live_pages--, pages_freed++;
}
int nvn_pack_pages_drop(void *p, size_t n) { memset(p, 0xee, n); return 1; }
int nvn_pack_pages_restore(void *p, size_t n) { (void)p, (void)n; return 1; }
static void (*scan)(void);
int nvn_pack_thread(void (*fn)(void), uint32_t period) { (void)period; scan = fn; return 1; }
size_t nvn_copy_pack_bound(size_t n) { return n; }

// The compression: says that it has begun, lets the game go on (two seconds or so at most) and only then reads the copy.
size_t nvn_copy_pack(void *dst, size_t cap, const void *src, size_t n) {
    calls++;
    CHECK(n <= MAX && cap >= 8);
    reading = 1, packing = 1;
    struct timespec t = {0, 1000000};
    for (time_t end = time(NULL) + 3; !game_done && time(NULL) < end;) nanosleep(&t, NULL);
    if (!game_done) waited_out = 1;
    memcpy(stored, src, n);
    stored_n = n;
    memset(dst, 0x5a, 8);
    reading = 0;
    return 8;
}
int nvn_copy_unpack(void *dst, size_t n, const void *src, size_t z) {
    CHECK(z == 8 && ((const uint8_t *)src)[0] == 0x5a && n == stored_n);
    memcpy(dst, stored, n);
    return 1;
}

static NvnMemoryStats stats(void) { NvnMemoryStats s; nvn_runtime_memory_stats(&s); return s; }
static uint8_t control[2][65536];
static void begin(NVNcommandBuffer *c, int k) {
    memset(c, 0, sizeof *c);
    CALL(nvnCommandBufferInitialize, U(c), 0);
    CALL(nvnCommandBufferAddCommandMemory, U(c), 0, 0, 1 << 20);
    CALL(nvnCommandBufferAddControlMemory, U(c), U(control[k]), sizeof control[k]);
}
static uint64_t record(NVNcommandBuffer *c, int commands) {
    CALL(nvnCommandBufferBeginRecording, U(c));
    for (int i = 0; i < commands; i++) {
        Cpu r = {0};
        r.x[0] = U(c);
        nvnp_nvnCommandBufferSetPointSize(&r);
    }
    return CALL(nvnCommandBufferEndRecording, U(c));
}
static void *pack_main(void *arg) { (void)arg; scan(); return NULL; }

// The game's control memory comes round: the copies recorded in it go all at once, and not on the game's thread.
static void ring(void) {
    NVNcommandBuffer a;
    begin(&a, 0);
    uint64_t h[40];
    for (int i = 0; i < 40; i++) h[i] = record(&a, 2000);
    CHECK(live_pages == 40);
    CALL(nvnCommandBufferAddControlMemory, U(&a), U(control[0]), sizeof control[0]);
    for (int i = 0; i < 40; i++) CHECK(!nvn_handle_live(h[i]));
    CHECK(pages_freed == 0 && handed && handed_copies == 40);   // up to 0.4.4 they were freed here, 0.2 ms each
    handed_free(handed);
    CHECK(pages_freed == 40 && live_pages == 0);
    handed = NULL;
    uint64_t few[2] = {record(&a, 2000), record(&a, 1)};        // a few are not worth a thread
    CALL(nvnCommandBufferAddControlMemory, U(&a), U(control[0]), sizeof control[0]);
    CHECK(!handed && !nvn_handle_live(few[0]) && !nvn_handle_live(few[1]) && pages_freed == 41);
    puts("ring: the game did not wait");
}

int main(int argc, char **argv) {
    CHECK(argc == 2);
    const char *name = argv[1];
    if (!strcmp(name, "ring")) return ring(), 0;
    NVNcommandBuffer a, b;
    begin(&a, 0), begin(&b, 1);
    uint64_t h = record(&a, 4000), n = nvn_handle_bytes(h);
    CHECK(n > 4 * PAGE && live_pages == 1 && scan);
    uint8_t *want = malloc(n);
    memcpy(want, (void *)(uintptr_t)h, n);
    clock_ms += 2500;   // idle
    pthread_t t;
    CHECK(!pthread_create(&t, NULL, pack_main, NULL));
    while (!packing) { struct timespec s = {0, 100000}; nanosleep(&s, NULL); }

    if (!strcmp(name, "record")) {            // a recording ends and control memory comes round while a copy is packed
        uint64_t small = record(&b, 1);
        CHECK(nvn_handle_live(small));
        CALL(nvnCommandBufferAddControlMemory, U(&b), U(control[1]), sizeof control[1]);
        CHECK(!nvn_handle_live(small));
    } else if (!strcmp(name, "release")) {    // the copy itself is released
        CALL(nvnCommandBufferAddControlMemory, U(&a), U(control[0]), sizeof control[0]);
        CHECK(!nvn_handle_live(h) && !pages_freed);
    } else if (!strcmp(name, "read")) {       // the copy is read: the packing is cancelled
        CHECK(nvn_handle_bytes(h) == n && !memcmp((void *)(uintptr_t)h, want, n));
    } else if (!strcmp(name, "read-release")) {
        CHECK(nvn_handle_bytes(h) == n);
        CALL(nvnCommandBufferAddControlMemory, U(&a), U(control[0]), sizeof control[0]);
        CHECK(!pages_freed);
    } else CHECK(!"a known case");
    game_done = 1;
    pthread_join(t, NULL);
    CHECK(!waited_out);   // else the game waited for the packing to end
    CHECK(calls == 1);

    NvnMemoryStats s = stats();
    if (strstr(name, "release")) {
        CHECK(pages_freed == 1 && live_pages == 0 && s.packed_copies == 0 && s.copies == 0);
        clock_ms += 2500, scan();             // nothing of it is left in the queue
        CHECK(calls == 1);
    } else if (!strcmp(name, "record")) {
        CHECK(s.packed_copies == 1 && s.packs == 1);
        CHECK(nvn_handle_bytes(h) == n && !memcmp((void *)(uintptr_t)h, want, n) && stats().unpacks == 1);
        CALL(nvnCommandBufferAddControlMemory, U(&a), U(control[0]), sizeof control[0]);
        CHECK(pages_freed == 1 && live_pages == 0);
    } else {
        CHECK(s.packed_copies == 0 && s.packs == 0 && !memcmp((void *)(uintptr_t)h, want, n));
    }
    free(want);
    printf("%s: the game did not wait\n", name);
    return 0;
}
