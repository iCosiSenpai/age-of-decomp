// The RomFS with mods (runtime/romfs.c mods_load, GitHub #67) on a made-up image: test_romfs_mods.py writes romfs.bin,
// romfs-index.bin and romfs_config.h, this file gives romfs.c the few runtime calls it makes, and the real platform
// file lists the mods' folders. No game and no game data.
//   fixture <path> ...   mounts rom:, then prints "file <path> <size> <bytes>" or "missing <path> <result>" for each,
//                        "dir <path>" when the path is a folder, and "overlays <n>" first.
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "fs.h"
#include "host.h"
#include "sha256.h"

unsigned rt_trace;

void rt_log(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    fputs("[host] ", stdout);
    vprintf(fmt, a);
    putchar('\n');
    va_end(a);
    fflush(stdout);
}

void rt_fatal(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    fputs("fatal ", stdout);
    vprintf(fmt, a);
    putchar('\n');
    va_end(a);
    fflush(stdout);
    exit(70);
}

void rt_sha256(const void *p, size_t n, uint8_t out[32]) { sha256(p, n, out); }

void mem_thaw(uint64_t a, uint64_t n) { (void)a, (void)n; }   // no guest memory here: reads go into the fixture's own
static uint64_t told_at, told_n;   // what the graphics side heard was written
void nvn_guest_written(uint64_t a, uint64_t n) { told_at = a, told_n = n; }

const char *cfg_get(const char *name) { return getenv(name); }

const char *cfg_value(const char *name) {
    const char *v = getenv(name);
    return v ? v : "";
}

uint64_t res_heap_extra_kib(void) { return 0; }
int res_heapdef_build(const void *in, size_t n, void **out, size_t *out_n) {
    (void)in, (void)n, (void)out, (void)out_n;
    return 0;
}
void res_heapdef_served(void) {}
int res_wants_wide_overlay(const unsigned out[2]) {
    (void)out;
    return 0;
}
void res_wanted(unsigned out[2]) { out[0] = 1920, out[1] = 1080; }

const RtConfig *rt_config(void) {
    static RtConfig c;
    c.romfs = getenv("FIXTURE_ROMFS");
    c.profile = getenv("FIXTURE_PROFILE");
    return &c;
}

int main(int argc, char **argv) {
    if (romfs_mount("rom")) return 1;
    printf("overlays %zu\n", romfs_overlay_count());
    for (int i = 1; i < argc; i++) {
        char path[4200];
        snprintf(path, sizeof path, "rom:/%s", argv[i]);
        int type = -1;
        if (romfs_entry_type(&type, path) == 0 && type == FS_ENTRY_DIRECTORY) {
            printf("dir %s\n", argv[i]);
            continue;
        }
        uint64_t h = 0;
        uint32_t r = romfs_open(&h, path, FS_OPEN_READ);
        if (r) {
            printf("missing %s %#x\n", argv[i], r);
            continue;
        }
        int64_t size = -1;
        char buf[256] = {0};
        uint64_t got = 0;
        if (romfs_size(&size, h) || size < 0 || size >= (int64_t)sizeof buf ||
            romfs_read(&got, h, 0, buf, (uint64_t)size) || got != (uint64_t)size) {
            printf("unreadable %s\n", argv[i]);
        } else if (size && (told_at != (uintptr_t)buf || told_n != got)) {
            printf("the graphics side does not hear of the read of %s\n", argv[i]);
        } else {
            printf("file %s %lld %s\n", argv[i], (long long)size, buf);
        }
        romfs_close(h);
    }
    fflush(stdout);
    return 0;
}
