"""A thread that is stopped gets a processor at once, and everybody's host priority is as before afterwards (Windows,
platform/win32.c plat_intr_stop).

GetThreadContext returns only when the thread has run again and stands. Without a processor that took several time slices,
and when the thread that stops lost its own meanwhile the other one stood as long: 98 to 133 ms at worst with 4 processors
and 8 busy threads, 1.2 to 5.5 ms with both raised for the time of it. This test does not measure: it looks at the
priorities at the system calls, which are the real ones behind a hook.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
CC = aod_toolchain.GPU_CC
FIXTURE = r'''
#include <windows.h>
#include <stdio.h>
static DWORD seen_suspend(HANDLE t);
static BOOL seen_get(HANDLE t, CONTEXT *c);
static DWORD seen_resume(HANDLE t);
static BOOL seen_set(HANDLE t, const CONTEXT *c);
#define SuspendThread seen_suspend
#define GetThreadContext seen_get
#define ResumeThread seen_resume
#define SetThreadContext seen_set
#include "platform/win32.c"
#undef SuspendThread
#undef GetThreadContext
#undef ResumeThread
#undef SetThreadContext
#define CHECK(x) do { if (!(x)) { printf("line %d: %s\n", __LINE__, #x); fflush(stdout); ExitProcess(1); } } while (0)
static int active, looks, refuse_get, refuse_set;   // 0 while the thread is being made
static int of(HANDLE t) { return GetThreadPriority(t); }
static int mine(void) { return of(GetCurrentThread()); }
static DWORD seen_suspend(HANDLE t) {
    if (active) CHECK(of(t) == THREAD_PRIORITY_HIGHEST && mine() == THREAD_PRIORITY_HIGHEST);
    return SuspendThread(t);
}
static BOOL seen_get(HANDLE t, CONTEXT *c) {
    if (active) CHECK(of(t) == THREAD_PRIORITY_HIGHEST && mine() == THREAD_PRIORITY_HIGHEST);
    looks++;
    BOOL ok = GetThreadContext(t, c);
    return refuse_get ? 0 : ok;
}
static BOOL seen_set(HANDLE t, const CONTEXT *c) { return refuse_set ? 0 : SetThreadContext(t, c); }
static DWORD seen_resume(HANDLE t) {
    if (active) CHECK(mine() == THREAD_PRIORITY_HIGHEST);   // until the other one is free again
    return ResumeThread(t);
}
static PlatIntr *volatile self;
static volatile LONG quit, arrived;
static void arrive(void) {   // where the thread is sent; it has nothing to go back to
    arrived = of(GetCurrentThread()) == THREAD_PRIORITY_HIGHEST ? 1 : 2;
    plat_intr_settle(self);
    while (!quit) Sleep(1);
    ExitThread(0);
}
static void other(void *arg) {
    plat_thread_priority((int)(intptr_t)arg);
    self = plat_intr_self();
    for (volatile uint64_t n = 0; !quit; n++) { }
}
int main(void) {
    static const int levels[] = {THREAD_PRIORITY_NORMAL, THREAD_PRIORITY_BELOW_NORMAL};
    uint64_t rip, rsp;
    PlatThread *t = plat_thread_new(other, (void *)(intptr_t)THREAD_PRIORITY_NORMAL, "other");
    while (!self) Sleep(1);
    HANDLE h = self->h;
    active = 1;
    for (int i = 0; i < 2; i++) {          // whatever the two had, they have again
        SetThreadPriority(h, levels[i]);
        SetThreadPriority(GetCurrentThread(), levels[1 - i]);
        int stood = 0;
        for (int k = 0; k < 50; k++) {
            if (plat_intr_stop(self, &rip, &rsp)) {
                stood++;
                CHECK(mine() == THREAD_PRIORITY_HIGHEST && of(h) == THREAD_PRIORITY_HIGHEST);
                CHECK(plat_intr_resume(self, 0));
            }
            CHECK(of(h) == levels[i] && mine() == levels[1 - i]);
        }
        CHECK(stood > 0);
    }
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_NORMAL);
    SetThreadPriority(h, THREAD_PRIORITY_NORMAL);
    refuse_get = 1;                        // it does not stand: nothing of the stop is left
    CHECK(!plat_intr_stop(self, &rip, &rsp));
    CHECK(of(h) == THREAD_PRIORITY_NORMAL && mine() == THREAD_PRIORITY_NORMAL);
    refuse_get = 0;
    refuse_set = 1;                        // it cannot be sent: the same
    while (!plat_intr_stop(self, &rip, &rsp)) { }
    CHECK(!plat_intr_resume(self, (uint64_t)(uintptr_t)arrive));
    CHECK(of(h) == THREAD_PRIORITY_NORMAL && mine() == THREAD_PRIORITY_NORMAL);
    refuse_set = 0;
    while (!plat_intr_stop(self, &rip, &rsp)) { }   // sent: it keeps the better priority until it says that it is there
    self->ctx.Rsp = (self->ctx.Rsp - 256) & ~15ull, self->ctx.Rsp -= 8;   // a stack as at a function's start
    CHECK(plat_intr_resume(self, (uint64_t)(uintptr_t)arrive) && mine() == THREAD_PRIORITY_NORMAL);
    while (!arrived) Sleep(1);
    CHECK(arrived == 1);
    while (of(h) != THREAD_PRIORITY_NORMAL) Sleep(1);
    quit = 1;
    plat_thread_join(t);
    printf("passed: %d stops\n", looks);
    fflush(stdout);
    ExitProcess(0);
}
'''


@unittest.skipUnless(aod_toolchain.WINDOWS and CC.is_file(), "Windows: Linux gives a stop up after 0.2 ms and raises nothing")
class ThreadStopTests(unittest.TestCase):
    def test_both_threads_are_raised_for_the_stop_and_only_for_it(self):
        with tempfile.TemporaryDirectory(prefix="thread-stop-") as temporary:
            top = Path(temporary)
            (top / "fixture.c").write_text(FIXTURE, encoding="utf-8")
            exe = top / "fixture.exe"
            build = subprocess.run(
                [str(CC), "-std=gnu11", "-O2", "-march=x86-64-v3", "-w", "-ffunction-sections", "-fdata-sections",
                 *aod_toolchain.platform_include(top), "-I", str(RUNTIME), str(top / "fixture.c"),
                 str(RUNTIME / "platform/common.c"), "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)],
                capture_output=True, text=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
