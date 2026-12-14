// The platform side of packing idle recording copies (nvn_api_cmd.c, "packing idle copies"): own pages for a copy,
// decommitting and recommitting them, the low-priority thread and the zstd codec. Kept apart so the tests that build
// nvn_api_cmd.c alone need neither zstd nor these platform calls: there its weak fallbacks never pack.
#include <stddef.h>
#include <stdint.h>
#include <zstd.h>

#include "nvn_api.h"
#include "platform/platform.h"

#ifdef __linux__
#include <stdio.h>
#include <sys/mman.h>

#include "host.h"

// Age of Decomp: Linux allows a process vm.max_map_count mappings (65530 on many distributions, far more on SteamOS),
// and a process at that limit fails its next mmap or mprotect, whoever makes it: the graphics driver, the C library,
// the game's own memory. A copy in its own pages is one mapping, and two once packed (its first page and the rest have
// different protections), so these copies may take at most an eighth of the limit; the others stay in the heap, whole.
static int64_t pages_budget = -1, pages_live;

static int64_t pages_budget_get(void) {
    int64_t budget = __atomic_load_n(&pages_budget, __ATOMIC_ACQUIRE);
    if (budget >= 0) return budget;
    long limit = 65530;   // the kernel's default
    FILE *f = fopen("/proc/sys/vm/max_map_count", "r");
    if (f) {
        if (fscanf(f, "%ld", &limit) != 1 || limit < 0) limit = 65530;
        fclose(f);
    }
    budget = limit / 16;
    int64_t unset = -1;
    if (__atomic_compare_exchange_n(&pages_budget, &unset, budget, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        rt_log("nvn: at most %lld recording copies in pages of their own (vm.max_map_count %ld)", (long long)budget, limit);
    return __atomic_load_n(&pages_budget, __ATOMIC_ACQUIRE);
}

void *nvn_pack_pages(size_t n) {
    int64_t budget = pages_budget_get();
    if (__atomic_add_fetch(&pages_live, 1, __ATOMIC_ACQ_REL) > budget) {
        __atomic_sub_fetch(&pages_live, 1, __ATOMIC_ACQ_REL);
        return NULL;
    }
    void *p = plat_mem_alloc(n);
    if (!p) __atomic_sub_fetch(&pages_live, 1, __ATOMIC_ACQ_REL);
    return p;
}

void nvn_pack_pages_free(void *p, size_t n) {
    if (!p) return;
    plat_mem_free(p, n);
    __atomic_sub_fetch(&pages_live, 1, __ATOMIC_ACQ_REL);
}

// The protection first: mprotect fails when the pages must become a mapping of their own and the process is at
// vm.max_map_count, and the copy then stays whole and in use (the packing thread keeps it as it was); plat_mem_decommit
// drops the contents first, for the game's own memory, where a failure ends the game anyway.
int nvn_pack_pages_drop(void *p, size_t n) {
    if (mprotect(p, n, PROT_NONE)) return 0;
    if (!madvise(p, n, MADV_DONTNEED)) return 1;
    if (mprotect(p, n, PROT_READ | PROT_WRITE))   // joins the two mappings again: nothing to stop it
        rt_fatal("nvn: a recording copy's pages could not be made readable again (%zu bytes)", n);
    return 0;
}
int nvn_pack_pages_restore(void *p, size_t n) { return !mprotect(p, n, PROT_READ | PROT_WRITE); }
#else
void *nvn_pack_pages(size_t n) { return plat_mem_alloc(n); }
void nvn_pack_pages_free(void *p, size_t n) { plat_mem_free(p, n); }
int nvn_pack_pages_drop(void *p, size_t n) { return plat_mem_decommit((uintptr_t)p, n); }
int nvn_pack_pages_restore(void *p, size_t n) { return plat_mem_commit((uintptr_t)p, n); }
#endif

static void (*scan_fn)(void);
static uint32_t scan_period;

static void pack_main(void *arg) {
    (void)arg;
    for (;;) {
        plat_sleep_ms(scan_period);
        scan_fn();
    }
}

int nvn_pack_thread(void (*scan)(void), uint32_t period_ms) {
    scan_fn = scan, scan_period = period_ms;
    return plat_thread_spawn(pack_main, NULL, "nvn copy pack", 0);
}

size_t nvn_copy_pack_bound(size_t n) { return ZSTD_compressBound(n); }

// Age of Decomp: the lowest priority for the compression alone. With it for the whole pass the thread could lose its
// processor to the game while it held a lock the game waits for. (Linux lets no thread raise its priority again without
// a privilege: there it stays low after the first copy, as it was.)
size_t nvn_copy_pack(void *dst, size_t cap, const void *src, size_t n) {
    plat_thread_priority(PLAT_PRIO_LOWEST);
    size_t z = ZSTD_compress(dst, cap, src, n, 1);
    plat_thread_priority(PLAT_PRIO_NORMAL);
    return ZSTD_isError(z) ? 0 : z;
}

int nvn_copy_unpack(void *dst, size_t n, const void *src, size_t z) {
    size_t got = ZSTD_decompress(dst, n, src, z);
    return !ZSTD_isError(got) && got == n;
}
