// The real runtime/main.c with this system's platform file, for test_game_ends.py: main starts the "game" below, which
// ends as END says, on END_THREADS threads at once (1). No game, no game data; everything else main.c calls is a stub
// (stubs.c, written by the test).
//   END=own_fault | own_overflow | own_abort | <a function of game_ends_library.c without "end_">
//   END=stand        stands at a step of its start          END=stop   shows five pictures, then none
//   END=play         runs until stdin ends
//   END=race         a thread faults while the hang watch looks at the clock
//   END=reports      two threads ask for the report of every thread again and again
#include "platform/platform.h"
static uint64_t fixture_now_ns(void);
static void fixture_crash_keep(void);
void fixture_message(const char *title, const char *text, unsigned seconds);
#define main game_main
#define plat_message fixture_message
#define plat_now_ns fixture_now_ns
#define plat_crash_keep fixture_crash_keep
#include "main.c"
#undef main
#undef plat_message
#undef plat_now_ns
#undef plat_crash_keep
#ifdef _WIN32
#include <windows.h>
#undef CHECK
#else
#include <pthread.h>
#endif

const char rt_default_exefs[] = "exefs", rt_default_romfs[] = "romfs", rt_default_profile[] = "profile";
const int rt_game_version;
const char *cfg_get(const char *name) { return getenv(name); }
const char *cfg_value(const char *name) { return getenv(name) ? getenv(name) : ""; }
int cfg_bool(const char *name) { return !strcmp(name, "TOTK_ASSUME_FOCUS"); }
int cfg_is_set(const char *name) { return getenv(name) != NULL; }
unsigned cfg_version(void) { return 1; }
const char *ov_language(void) { return "en-US"; }
void mem_init(void) {}
static volatile uint64_t pictures;
GfxStats gfx_stats(void) { return (GfxStats){.frames = pictures}; }
int gfx_window_focused(void) { return 1; }
Cpu *kern_cpu(void) { return NULL; }
void kern_cores_report(void) { rt_log("hang: virtual cores"); }
int rt_linked_modules(RtModule *out, int max) { return (void)out, (void)max, 0; }
static int racing;
void fs_save_finish(uint32_t ms) {
    if (racing) plat_sleep_ms(200);
    rt_log("the save gets %u ms", ms);
}
void fixture_message(const char *title, const char *text, unsigned seconds) { rt_log("BOX %s | %s | %u", title, text, seconds); }
void rt_fatal(const char *fmt, ...) { rt_log("rt_fatal %s", fmt), plat_exit(70); }

static __attribute__((noinline)) int deep(volatile char *p, int n) {
    volatile char b[512];
    b[0] = p ? p[0] : 0;
    b[n & 511] = (char)n;
    return deep(b, n + 1) + b[1];
}
static void own_overflow(void) { deep(NULL, 0); }
static void own_fault(void) { *(volatile int *)16 = 1; }

// The hang watch sets the crash handler anew and then looks at the crash's time and at the clock: right there, after the
// clock was read, another thread faults.
static __thread int watching;
static volatile int32_t race_go;
static void fixture_crash_keep(void) { plat_crash_keep(), watching = 1; }
static uint64_t fixture_now_ns(void) {
    uint64_t now = plat_now_ns();
    if (!watching || !racing || plat_xchg32(&race_go, 1)) return now;
    while (!plat_cas64(&crash_ns, 0, 0)) plat_pause();
    return now;
}
static void race_fault(void *arg) {
    (void)arg;
    while (!race_go) plat_pause();
    own_fault();
}

// What a report says of a thread must not change while it is read, and nobody may be missing from it.
static volatile int32_t reports_wrong, reports_done;
static void report_line(const PlatThreadStack *t, void *arg) {
    PlatThreadStack was = *t;
    plat_sleep_ms(1);
    if (memcmp(&was, t, sizeof was)) plat_inc32(&reports_wrong);
    ++*(int *)arg;
}
static void reporter(void *arg) {
    (void)arg;
    for (int i = 0; i < 20; i++) {
        int n = 0;
        if (plat_threads_report(report_line, &n) != n || n < 2) plat_inc32(&reports_wrong);
    }
    plat_inc32(&reports_done);
}

static void (*volatile way)(void);
static volatile int32_t ready_threads, go;
static void run(void *arg) {
    (void)arg;
    plat_inc32(&ready_threads);
    while (!go) plat_pause();
    way();
}
// A thread the runtime did not start: a driver's.
#ifdef _WIN32
static DWORD WINAPI run_foreign(LPVOID arg) { return run(arg), 0; }
static void start_foreign(void) { CreateThread(NULL, 0, run_foreign, NULL, 0, NULL); }
#else
static void *run_foreign(void *arg) { return run(arg), NULL; }
static void start_foreign(void) {
    pthread_t t;
    pthread_create(&t, NULL, run_foreign, NULL);
}
#endif

void rt_boot(void) {
    const char *end = getenv("END"), *threads = getenv("END_THREADS");
    int n = threads ? atoi(threads) : 1;
    rt_log("the game runs, profile %s", cfg.profile);
    if (!strcmp(end, "play")) {
        while (getchar() != EOF) {}
        plat_exit(0);
    }
    if (!strcmp(end, "stand") || !strcmp(end, "stop")) {
        rt_boot_step("reading the shaders");
        plat_sleep_ms(500);
        rt_boot_step("opening the window");
        for (int i = 0; !strcmp(end, "stop") && i < 5; i++) pictures++, plat_sleep_ms(200);
        plat_sleep_ms(60000);
        plat_exit(3);
    }
    if (!strcmp(end, "race")) {
        racing = 1;
        plat_thread_spawn(race_fault, NULL, "worker", 0);
        plat_sleep_ms(30000);
        plat_exit(4);
    }
    if (!strcmp(end, "reports")) {
        plat_thread_spawn(reporter, NULL, "pad watch", 0);
        plat_thread_spawn(reporter, NULL, "other watch", 0);
        while (reports_done < 2) plat_sleep_ms(10);
        rt_log("two reporters, %d wrong", reports_wrong);
        plat_exit(0);
    }
    char name[64];
    snprintf(name, sizeof name, "end_%s", end);
    void *lib = plat_lib_open(getenv("END_LIBRARY"));
    way = !strcmp(end, "own_fault") ? own_fault : !strcmp(end, "own_overflow") ? own_overflow : !strcmp(end, "own_abort") ? abort
        : (void (*)(void))plat_lib_sym(lib, name);
    if (!way) rt_fatal("no such end");
    for (int i = 0; i < n; i++)
        if (getenv("END_FOREIGN")) start_foreign();
        else plat_thread_spawn(run, NULL, "worker", 0);
    while (ready_threads < n) plat_sleep_ms(1);
    go = 1;
    plat_sleep_ms(30000);
    rt_log("the game went on");
    plat_exit(4);
}

int main(int argc, char **argv) {
#ifdef _WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
#endif
    return game_main(argc, argv);
}
