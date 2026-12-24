// A stand-in for a graphics driver, SDL or an overlay, for test_game_ends.py: every way such a library can end the
// game.
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#define API __declspec(dllexport)
#else
#include <pthread.h>
#include <signal.h>
#include <unistd.h>
#define API __attribute__((visibility("default")))
#endif

static volatile int after;   // written after a call that does not return: the call is no jump then, and this library is
                             // seen in the stack
API void end_fault(void) { *(volatile int *)16 = 1; }
static __attribute__((noinline)) int deep(volatile char *p, int n) {
    volatile char b[512];
    b[0] = p ? p[0] : 0;
    b[n & 511] = (char)n;
    return deep(b, n + 1) + b[1];
}
API void end_overflow(void) { deep(NULL, 0); }
static void (*volatile call_abort)(void) = abort;
static void (*volatile call_exit)(int) = exit;
API void end_abort(void) { call_abort(), after = 1; }
API void end_exit(void) { call_exit(4), after = 1; }
API void end_breakpoint(void) {
#ifdef _WIN32
    __debugbreak();
#else
    raise(SIGTRAP), after = 1;
#endif
}
#ifdef _WIN32
static void(WINAPI *volatile call_exit_process)(UINT) = ExitProcess;
API void end_exit_process(void) { call_exit_process(3), after = 1; }
API void end_cpp(void) {
    ULONG_PTR a[4] = {0x19930520, 0, 0, 0};
    RaiseException(0xE06D7363, EXCEPTION_NONCONTINUABLE, 4, a), after = 1;
}
API void end_handle(void) { RaiseException(0xC0000008, 0, 0, NULL), after = 1; }
API void end_missing_function(void) { RaiseException(0xC06D007F, 0, 0, NULL), after = 1; }
API void end_heap(void) {
    char *a = HeapAlloc(GetProcessHeap(), 0, 64), *b = HeapAlloc(GetProcessHeap(), 0, 64);
    memset(a - 16, 0x41, 16);
    HeapFree(GetProcessHeap(), 0, a);
    HeapFree(GetProcessHeap(), 0, b);
}
API void end_after_filter(void) {   // another module's crash handler takes the place of the game's; the fault comes later
    SetUnhandledExceptionFilter(NULL);
    Sleep(2500);
    end_fault();
}
#endif
