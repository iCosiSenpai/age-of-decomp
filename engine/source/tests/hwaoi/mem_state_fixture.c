// plat_mem_state against what the system itself says (Age of Decomp): a few thousand random commits, decommits and
// protection changes in reserved ranges, every page compared after each step; and the time one answer takes in a large
// range. The actual runtime/platform file; no game, GPU or generated code.
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/utsname.h>
#endif
#include "platform/platform.h"
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
void rt_log(const char *fmt, ...) { (void)fmt; }
void rt_fatal(const char *fmt, ...) { va_list a; va_start(a, fmt); vfprintf(stderr, fmt, a); va_end(a); exit(70); }

enum { PAGE = 4096, PAGES = 64 };
static uint64_t reserve(uint64_t n, int watch) {
    for (uint64_t at = 0x2000000000ull; at < 0x7000000000ull; at += 0x40000000ull)
        if (plat_mem_reserve(at, n, watch)) return at;
    CHECK(!"a free range");
    return 0;
}

// What the system says of one page.
static int asked(uint64_t a) {
#ifdef _WIN32
    MEMORY_BASIC_INFORMATION m;
    CHECK(VirtualQuery((void *)(uintptr_t)a, &m, sizeof m));
    if (m.State == MEM_RESERVE) return PLAT_MEM_RESERVED;
    if (m.State != MEM_COMMIT) return PLAT_MEM_FREE;
    return m.Protect == PAGE_READWRITE ? PLAT_PROT_RW : m.Protect == PAGE_READONLY ? PLAT_PROT_READ : PLAT_PROT_NONE;
#else
    uint64_t end;
    return plat_mem_state(a, a + PAGE, &end);
#endif
}

static uint32_t seed = 1;
static uint32_t rnd(uint32_t n) { seed = seed * 1664525u + 1013904223u; return (seed >> 8) % n; }

static void compare(uint64_t base) {
    int want[PAGES];
    for (int i = 0; i < PAGES; i++) want[i] = asked(base + (uint64_t)i * PAGE);
    uint64_t end;
    for (int i = 0; i < PAGES; i++) {
        uint64_t a = base + (uint64_t)i * PAGE, stop = a + (1 + rnd((uint32_t)(PAGES - i))) * (uint64_t)PAGE;
        CHECK(plat_mem_state(a, stop, &end) == want[i]);
        int k = i;
        while (k < PAGES && want[k] == want[i]) k++;
        uint64_t run = base + (uint64_t)k * PAGE;
        CHECK(end == (run < stop ? run : stop));   // the run's end, at most the limit
        CHECK(plat_mem_state(a + 100, a + 101, &end) == want[i] && end == a + 101);
        CHECK(plat_mem_readable(a + 8, 16) == (want[i] >= PLAT_PROT_READ));
    }
}

int main(void) {
    uint64_t low = reserve(PAGES * PAGE, 1), other = reserve(PAGES * PAGE, 0);
    compare(low), compare(other);
    for (int step = 0; step < 3000; step++) {
        uint64_t base = rnd(2) ? low : other;
        uint32_t first = rnd(PAGES), n = 1 + rnd(PAGES - first);
        uint64_t a = base + (uint64_t)first * PAGE, bytes = (uint64_t)n * PAGE, end;
        switch (rnd(3)) {
        case 0: CHECK(plat_mem_commit(a, bytes)); break;       // also over pages that have another protection
        case 1: CHECK(plat_mem_decommit(a, bytes)); break;
        default:                                               // committed pages only, as the platform asks
            if (plat_mem_state(a, a + PAGE, &end) == PLAT_MEM_RESERVED) break;
            for (end = a; end < a + bytes && asked(end) != PLAT_MEM_RESERVED; end += PAGE) {}
            CHECK(plat_mem_protect(a, end - a, (int)rnd(3)));
        }
        compare(base);
    }
#ifdef _WIN32
    CHECK(!VirtualProtect((void *)(uintptr_t)low, PAGE, 0xffff, &(DWORD){0}));
    plat_mem_decommit(low, PAGES * PAGE);
    CHECK(!plat_mem_protect(low, PAGE, PLAT_PROT_READ));        // refused by Windows: the table does not change
    compare(low);
#endif
    uint64_t end;
    void *own = plat_mem_alloc(PAGE);                           // memory outside the reserved ranges
    CHECK(own && plat_mem_readable((uintptr_t)own, PAGE) && plat_mem_state((uintptr_t)own, (uintptr_t)own + 1, &end) != PLAT_MEM_RESERVED);

    // One page of a large run of touched pages, as a first write into a frozen region asks for.
    uint64_t big = 1ull << 30, at = reserve(big, 1);
    CHECK(plat_mem_commit(at, big));
    for (uint64_t i = 0; i < big; i += PAGE) *(volatile uint8_t *)(uintptr_t)(at + i) = 1;
    uint64_t t = plat_now_ns();
    for (int i = 0; i < 100; i++)
        CHECK(plat_mem_state(at + (uint64_t)i * PAGE, at + (uint64_t)i * PAGE + (2 << 20), &end) == PLAT_PROT_RW && plat_mem_readable(at, 8));
    double us = (double)(plat_now_ns() - t) / 1e5;
#ifdef _WIN32
    MEMORY_BASIC_INFORMATION m;
    t = plat_now_ns();
    VirtualQuery((void *)(uintptr_t)at, &m, sizeof m);
    printf("one answer %.2f us, VirtualQuery %.0f us\n", us, (double)(plat_now_ns() - t) / 1e3);
#else
    printf("one answer %.2f us\n", us);
#endif
    CHECK(us < 100);

    // Whether the pages written are told at all is what the question about them gets for an answer: every one of them,
    // or that nobody knows, with the reason (Linux before 6.7 cannot).
    uint64_t pages[4];
    int watch = plat_mem_watch();
    *(volatile uint8_t *)(uintptr_t)(at + 5 * PAGE) = 2;
    // Many at a time: every question walks the range from its start (4 at a time took a CI machine 40 to 120 s).
    static uint64_t many[1 << 16];
    while (plat_mem_written(at, big, many, 1 << 16, 1) == 1 << 16) {}
    *(volatile uint8_t *)(uintptr_t)(at + 7 * PAGE) = 3;
    uint64_t n = plat_mem_written(at, big, pages, 4, 1);
    CHECK(watch == PLAT_WATCH_ON ? n == 1 && pages[0] == at + 7 * PAGE : n == UINT64_MAX);
#ifndef _WIN32
    struct utsname u;
    int major = 0, minor = 0;
    CHECK(!uname(&u) && sscanf(u.release, "%d.%d", &major, &minor) == 2);
    CHECK(major * 100 + minor < 607 ? watch == PLAT_WATCH_OLD : watch != PLAT_WATCH_OLD);
    printf("Linux %s: write watch %d\n", u.release, watch);
#else
    CHECK(watch == PLAT_WATCH_ON);
#endif
    puts("page states checked");
    return 0;
}
