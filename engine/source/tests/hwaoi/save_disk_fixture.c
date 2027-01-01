// The real runtime/fs_host.c on a real disk, with this system's platform file and the runtime's rt_fatal (fatal.inc,
// taken out of dispatch.c), for test_save_commits.py. No game: a save is one file of MIB MiB whose bytes all are its
// number.
//   save_disk_fixture probe                  the runtime's own check of the save storage (--probe-storage)
//   save_disk_fixture look <profile>         starts as the game does and prints "FOUND <n>": 0 no save, -1 a mix
//   save_disk_fixture save <profile> <n>...  saves each number as the game does, then closes as its window does
//   save_disk_fixture play <profile> <n>...  the same, without closing: the process ends after what a line on stdin says
//   save_disk_fixture loop <profile> <n>     saves n, n+1, ... until it is killed; "DISK <n>": that one is on the disk
//   save_disk_fixture fatal <profile> <n>    saves n; the game ends on an error right after its Commit
//   save_disk_fixture why <folder>           the reason plat_fs_why gives after each call that fails, "WHY <call> <n>"
//   save_disk_fixture claim <folder>         prints whether the folder is this process's, and waits for stdin to end
#include <stdarg.h>

#include "fs_host.c"

#ifndef MIB
#define MIB 1
#endif

volatile int rt_fatal_code = 70;
#include "fatal.inc"

static RtConfig config;
const RtConfig *rt_config(void) { return &config; }
void account_uid(uint64_t out[2]) { out[0] = 0x2222, out[1] = 0x1111; }
void rt_log_raw(const char *p, size_t n) { fwrite(p, 1, n, stdout), fflush(stdout); }
void rt_vlogf(const char *fmt, va_list a) { vprintf(fmt, a), fflush(stdout); }
void rt_logf(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    rt_vlogf(fmt, a);
    va_end(a);
}
void rt_log(const char *fmt, ...) {
    char line[2048];
    va_list a;
    va_start(a, fmt);
    vsnprintf(line, sizeof line, fmt, a);
    va_end(a);
    printf("[host] %s\n", line);
    fflush(stdout);
}
void menu_notice(UiTextId head, UiTextId text, unsigned seconds) {
    (void)seconds;
    printf("NOTICE %s / %s\n", ui_text_in("en", head), ui_text_in("en", text));
    fflush(stdout);
}
unsigned rt_trace;
int cfg_bool(const char *name) { return (void)name, 0; }
const char *cfg_value(const char *name) { return (void)name, "en"; }
unsigned cfg_version(void) { return 1; }
const char *ov_language(void) { return "en-US"; }
void mem_thaw(uint64_t a, uint64_t n) { (void)a, (void)n; }
void nvn_guest_written(uint64_t a, uint64_t n) { (void)a, (void)n; }

// ---- the parts of the runtime the probe calls the overrides through
#ifdef _WIN32
__attribute__((section(".ovr$a"), used)) static const RtHostEntry first_override[1];
__attribute__((section(".ovr$z"), used)) static const RtHostEntry last_override[1];
#else
extern const RtHostEntry __start_totk_ovr[], __stop_totk_ovr[];
#define first_override __start_totk_ovr
#define last_override __stop_totk_ovr
#endif
GuestFn hostfn_override(const char *name) {
    const RtHostEntry *p = first_override, *end = last_override;
    __asm__("" : "+r"(p), "+r"(end));
    for (; p < end; p++)
        if (p->name && !strcmp(p->name, name)) return p->fn;
    return NULL;
}
static GuestFn registered[64];
static int nregistered;
uint64_t hostfn_register(const char *name, GuestFn fn) { return (void)name, registered[nregistered] = fn, (uint64_t)nregistered++; }
uint64_t rt_call(Cpu *c, uint64_t pc, int n, ...) {
    va_list a;
    va_start(a, n);
    for (int i = 0; i < n; i++) c->x[i] = va_arg(a, uint64_t);
    va_end(a);
    registered[pc](c);
    return c->x[0];
}
void *mem_kernel_alloc(uint64_t n, uint64_t align) { return plat_aligned_alloc(n, align); }
void mem_kernel_free(void *p, uint64_t n) { (void)n, plat_aligned_free(p); }

// ---- no RomFS and no add-ons
int romfs_owns(const char *p) { return (void)p, 0; }
int romfs_handle(uint64_t h) { return (void)h, 0; }
uint32_t romfs_open(uint64_t *o, const char *p, int m) { return (void)o, (void)p, (void)m, 1; }
uint32_t romfs_read(uint64_t *o, uint64_t h, int64_t f, void *b, uint64_t s) { return (void)o, (void)h, (void)f, (void)b, (void)s, 1; }
uint32_t romfs_size(int64_t *o, uint64_t h) { return (void)o, (void)h, 1; }
void romfs_close(uint64_t h) { (void)h; }
uint32_t romfs_entry_type(int *o, const char *p) { return (void)o, (void)p, 1; }
uint64_t romfs_file_count(void) { return 0; }
const char *romfs_entry(uint64_t i, uint64_t *o, uint64_t *s) { return (void)i, (void)o, (void)s, NULL; }
const char *romfs_image_path(void) { return ""; }
size_t romfs_overlay_count(void) { return 0; }
const char *romfs_overlay(size_t k, const char **f, uint64_t *s, int *a) { return (void)k, (void)f, (void)s, (void)a, NULL; }
void fs_trace(const char *w, const char *p) { (void)w, (void)p; }
void fs_init(void) {}
static void entry_none(Cpu *c) { (void)c; }
HOST_OVERRIDE(S_MOUNT_ROM, entry_none);
HOST_OVERRIDE(S_QUERY_CACHE, entry_none);
HOST_OVERRIDE(S_INITIALIZE, entry_none);
int aoc_owns(const char *p) { return (void)p, 0; }
int aoc_handle(uint64_t h) { return (void)h, 0; }
int aoc_unmount(const char *n) { return (void)n, 0; }
uint32_t aoc_open(uint64_t *o, const char *p, int m) { return (void)o, (void)p, (void)m, 1; }
uint32_t aoc_read(uint64_t *o, uint64_t h, int64_t f, void *b, uint64_t s) { return (void)o, (void)h, (void)f, (void)b, (void)s, 1; }
uint32_t aoc_size(int64_t *o, uint64_t h) { return (void)o, (void)h, 1; }
void aoc_close(uint64_t h) { (void)h; }
uint32_t aoc_entry_type(int *o, const char *p) { return (void)o, (void)p, 1; }
int aoc_dir_handle(uint64_t h) { return (void)h, 0; }
uint32_t aoc_open_directory(uint64_t *o, const char *p, int m) { return (void)o, (void)p, (void)m, 1; }
uint32_t aoc_read_directory(int64_t *c, void *e, uint64_t h, int64_t m) { return (void)c, (void)e, (void)h, (void)m, 1; }
void aoc_close_directory(uint64_t h) { (void)h; }

// ---- the game
#define SIZE ((uint32_t)MIB << 20)
#define DATA "save:/DATA.BIN"
static uint8_t bytes[(uint32_t)MIB << 20];

static int game_read(void) {
    uint64_t h, got = 0;
    if (open_file(&h, DATA, FS_OPEN_READ)) return 0;
    uint32_t r = read_file(&got, h, 0, bytes, SIZE);
    close_file(h);
    if (r || got != SIZE) return -1;
    for (uint32_t i = 1; i < SIZE; i++)
        if (bytes[i] != bytes[0]) return -1;
    return bytes[0];
}

static void game_save(int n) {   // as main+1e5e020: nothing is done about an answer but the one of CreateFile
    uint64_t h;
    int32_t flush = 1;
    int type;
    if (entry_type(&type, DATA) == FS_R_PATH_NOT_FOUND) {
        uint32_t r = create_file(DATA, SIZE);
        if (r) printf("CREATE %#x\n", r);
    }
    memset(bytes, n, SIZE);
    if (open_file(&h, DATA, FS_OPEN_WRITE | FS_OPEN_APPEND)) return;
    uint32_t r = write_file(h, 0, bytes, SIZE, &flush);
    close_file(h);
    if (!r) commit("save");
}

// Each call fails after one that failed for another reason, and nobody asks for its own: fs_host.c's copies do so.
static int listed(const char *name, int kind, uint64_t size, void *ctx) { return (void)name, (void)kind, (void)size, (void)ctx, 1; }
static void whys(const char *dir) {
    char file[1100], folder[1100], none[1100], in[1110], text[600];
    snprintf(file, sizeof file, "%s/file", dir), snprintf(folder, sizeof folder, "%s/folder", dir);
    snprintf(none, sizeof none, "%s/none", dir), snprintf(in, sizeof in, "%s/x", folder);
    PlatFile *f = plat_fs_create(file, NULL);
    if (f) plat_file_close(f);
    plat_fs_mkdir(folder), plat_fs_mkdir(in);
#define WHY(call, before) (before, call, printf("WHY %s %d\n", #call, plat_fs_why(text, sizeof text)))
    WHY(plat_fs_open(none, 0, NULL), plat_fs_mkdir(folder));
    WHY(plat_fs_open(none, 1, NULL), plat_fs_mkdir(folder));
    WHY(plat_fs_create(file, NULL), plat_fs_unlink(none));
    WHY(plat_fs_mkdir(folder), plat_fs_unlink(none));
    WHY(plat_fs_rmdir(folder), plat_fs_unlink(none));
    WHY(plat_fs_unlink(none), plat_fs_mkdir(folder));
    WHY(plat_fs_rename(file, folder, 0), plat_fs_unlink(none));
    WHY(plat_fs_link(none, file), plat_fs_rmdir(folder));
    WHY(plat_fs_list(none, listed, NULL), plat_fs_mkdir(folder));
}

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "";
    setvbuf(stdout, NULL, _IONBF, 0);
    if (!strcmp(mode, "probe")) return probe_save_storage();
    if (argc < 3) return 2;
    if (!strcmp(mode, "claim")) {
        printf("CLAIM %d\n", plat_folder_claim(argv[2]));
        while (getchar() != EOF) printf("CLAIM %d\n", plat_folder_claim(argv[2]));
        return 0;
    }
    if (!strcmp(mode, "why")) return whys(argv[2]), 0;
    config.profile = argv[2];
    static const uint64_t user[2] = {0x2222, 0x1111};
    if (mount_save("save", user)) return 3;
    if (!strcmp(mode, "look")) {
        printf("FOUND %d\n", game_read());
        plat_exit(0);
    }
    int n = argc > 3 ? atoi(argv[3]) : 1;
    if (!strcmp(mode, "loop"))
        for (;; n++) {
            game_save(1 + n % 250);
            save_wait_commit();
            printf("DISK %d\n", 1 + n % 250);
        }
    for (int i = 3; i < argc; i++) game_save(atoi(argv[i]));
    if (!strcmp(mode, "fatal")) rt_fatal("vk: vkWaitSemaphores failed (-4; device lost?)");
    if (!strcmp(mode, "play")) {   // a line on stdin: a number to save, "wait <ms>", "close" or "kill"
        char line[64];
        printf("PLAYING\n");
        while (fgets(line, sizeof line, stdin)) {
            if (!strncmp(line, "wait ", 5)) plat_sleep_ms((uint32_t)atoi(line + 5));
            else if (!strncmp(line, "close", 5)) break;
            else if (!strncmp(line, "kill", 4)) plat_exit(9);
            else game_save(atoi(line));
            printf("DID %s", line);
        }
    }
    fs_save_flush();
    plat_exit(0);
}
