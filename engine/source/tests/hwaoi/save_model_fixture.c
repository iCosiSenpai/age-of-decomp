// The real runtime/fs_host.c on a disk that exists only in this program's memory, for test_save_commits.py: every
// operation on that disk can be the last one of the process (a kill) or of the PC (a power cut), another program can
// hold any file, the disk can be full, and a copy of the profile folder can be put back as RecompLauncher does it.
// After each of them the game starts again and says which save it finds. No game, no real file: thousands of ends a
// second.
//
//   save_model_fixture <scenario> [seeds]     prints one line per scenario; exit code 1 when a save was lost or mixed
//
// A "save" is three files (one in a folder) whose bytes all are its number, so a mix or half a file is seen at once.
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef _WIN32
#include <ucontext.h>
#endif

// ---- memory of the process that is simulated: gone when it ends, so ends in the middle of anything leak nothing
static char *arena;
static size_t arena_at;
#define ARENA (4u << 20)
static void *m_malloc(size_t n) {
    n = (n + 31) & ~(size_t)15;
    if (arena_at + n > ARENA) {
        printf("the arena is full\n");
        exit(3);
    }
    char *p = arena + arena_at + 16;
    *(size_t *)(void *)(p - 16) = n - 16;
    arena_at += n;
    return p;
}
static void *m_realloc(void *p, size_t n) {
    void *q = m_malloc(n);
    if (p) {
        size_t old = *(size_t *)(void *)((char *)p - 16);
        memcpy(q, p, old < n ? old : n);
    }
    return q;
}
static void *m_calloc(size_t a, size_t b) { return memset(m_malloc(a * b), 0, a * b); }
static char *m_strdup(const char *s) { return strcpy(m_malloc(strlen(s) + 1), s); }
static void m_free(void *p) { (void)p; }
#define malloc m_malloc
#define realloc m_realloc
#define calloc m_calloc
#undef strdup
#define strdup m_strdup
#define free m_free
#ifndef FS_HOST_C
#define FS_HOST_C "fs_host.c"
#endif
#include FS_HOST_C
#undef malloc
#undef realloc
#undef calloc
#undef strdup
#undef free

// ---- the disk
enum { ENTS = 96, INOS = 96, DATA = 192, SNAPS = 200 };
typedef struct { char path[80]; int8_t kind; int8_t gone; int16_t ino; } Ent;   // gone: deleted while a program has it
typedef struct { int16_t refs; int8_t dirty, note; uint16_t size; uint64_t mtime; uint8_t data[DATA]; } Ino;
typedef struct { Ent e[ENTS]; Ino i[INOS]; } Disk;
// Another program that holds the files whose path begins so. HOLD_READ: it lets others delete them (Windows then still
// refuses to rename a folder above them); HOLD_KEEP: not even that; HOLD_ALL: nobody else opens them.
enum { HOLD_NONE, HOLD_READ, HOLD_KEEP, HOLD_ALL };
typedef struct { char prefix[64]; int kind; uint64_t from, until; } Hold;
struct PlatFile { int ino, used; };

// ---- threads: one at a time, switched where a real one would wait (and at any disk operation with a seed)
enum { T_FREE, T_RUN, T_SLEEP, T_WAIT };
typedef struct { void *fiber; int state; void *on; uint64_t wake; PlatThreadFn fn; void *arg; int err; } Thr;   // err: why
enum { THREADS = 24 };

typedef struct {
    Disk now, snap[SNAPS];       // snap: the disk after each change since the last flush, the flushed one first
    int nsnap;
    int64_t capacity;
    Hold hold[4];
    struct PlatFile file[64];
    uint64_t ns, ops, die_at;    // die_at: the process ends before that operation; 0 never
    int dead, exited, fatal, closed;   // closed: the game ended as its window does it
    Thr t[THREADS];
    int cur;
    jmp_buf end;
    unsigned rnd;                // 0: no switches but at waits
    int posix;                   // as on Linux: a folder is renamed whoever has a file in it open
    int cow;                     // as on Btrfs: writing over a file needs room too
    int slow;                    // the game takes its time between two files, and does not flush them
    int refuse;                  // so many reads find their buffer read-only (memory.c froze it)
    int saving;                  // scenario "closing": the game has begun a save
    int says;                    // print the log
    int in_work, committed_gen, ok_gen, told, told_done, failures_said;   // what the game wrote last and committed, what a
                                                                       // commit said is on the disk, what the player
                                                                       // heard
    char fatal_text[600];
} World;
static World *W;
// What the scenarios keep, on the heap like W: every variable of the program goes back at each start (variables_back).
typedef struct {
    int bad, checks, found, reads[2], copy_gen[4];
    Disk base, killed, ended, before, waiting, copy, old, copies[4], cut[SNAPS];
    char *image;
#ifndef _WIN32
    ucontext_t ctx[THREADS];
    char *stacks[THREADS];
#endif
} Keep;
static Keep *K;

static unsigned rnd(void) { return W->rnd = W->rnd * 1664525u + 1013904223u, W->rnd >> 8; }

#ifdef _WIN32
__declspec(dllimport) void *ConvertThreadToFiber(void *);
__declspec(dllimport) void *CreateFiberEx(size_t, size_t, unsigned long, void (*)(void *), void *);
__declspec(dllimport) void SwitchToFiber(void *);
__declspec(dllimport) void DeleteFiber(void *);
static void fiber_entry(void *arg);
static void fiber_make(int i) { W->t[i].fiber = CreateFiberEx(65536, 1 << 20, 0, fiber_entry, (void *)(intptr_t)i); }
static void fiber_to(int from, int to) { (void)from, SwitchToFiber(W->t[to].fiber); }
static void fiber_drop(int i) { DeleteFiber(W->t[i].fiber); }
#else
static void fiber_entry(void *arg);
static void fiber_start(int i) { fiber_entry((void *)(intptr_t)i); }
static void fiber_make(int i) {
    if (!K->stacks[i]) K->stacks[i] = malloc(1 << 20);
    getcontext(&K->ctx[i]);
    K->ctx[i].uc_stack.ss_sp = K->stacks[i], K->ctx[i].uc_stack.ss_size = 1 << 20, K->ctx[i].uc_link = NULL;
    makecontext(&K->ctx[i], (void (*)(void))fiber_start, 1, i);
}
static void fiber_to(int from, int to) { swapcontext(&K->ctx[from], &K->ctx[to]); }
static void fiber_drop(int i) { (void)i; }
#endif

static void switch_to(int i) {
    int from = W->cur;
    if (i == from) return;
    W->cur = i;
    fiber_to(from, i);
    if (W->dead && W->cur == 0) longjmp(W->end, 1);   // the process ended on another thread
}

// The process ends here and now.
static void die(void) {
    W->dead = 1;
    if (W->cur) {
        int from = W->cur;
        W->cur = 0;
        fiber_to(from, 0);
    }
    longjmp(W->end, 1);
}

// Another thread that can run; none: time passes until one can.
static void schedule(void) {
    for (int i = 0; i < THREADS; i++)
        if (W->t[i].state == T_SLEEP && W->t[i].wake <= W->ns) W->t[i].state = T_RUN;
    for (;;) {
        for (int k = 1; k <= THREADS; k++) {
            int i = (W->cur + k) % THREADS;
            if (W->t[i].state == T_RUN) return switch_to(i);
        }
        uint64_t next = UINT64_MAX;
        for (int i = 0; i < THREADS; i++)
            if (W->t[i].state == T_SLEEP && W->t[i].wake < next) next = W->t[i].wake;
        if (next == UINT64_MAX) {
            printf("DEADLOCK: every thread waits\n");
            exit(1);
        }
        if (next > W->ns) W->ns = next;
        for (int i = 0; i < THREADS; i++)
            if (W->t[i].state == T_SLEEP && W->t[i].wake <= W->ns) W->t[i].state = T_RUN;
    }
}

static void fiber_entry(void *arg) {
    int i = (int)(intptr_t)arg;
    W->t[i].fn(W->t[i].arg);
    W->t[i].state = T_FREE;
    for (;;) schedule();
}

int plat_thread_spawn(PlatThreadFn fn, void *arg, const char *name, size_t stack) {
    (void)name, (void)stack;
    for (int i = 1; i < THREADS; i++)
        if (W->t[i].state == T_FREE) {
            if (W->t[i].fiber) fiber_drop(i);
            W->t[i] = (Thr){.state = T_RUN, .fn = fn, .arg = arg};
            fiber_make(i);
            if (!W->t[i].fiber) W->t[i].fiber = W;
            return 1;
        }
    return 0;
}
uint32_t plat_thread_id(void) { return (uint32_t)W->cur + 1; }
void plat_mutex_lock(PlatMutex *m) {
    if (W->rnd && !(rnd() % 8)) schedule();
    while (m->p) {
        if (m->p == (void *)(uintptr_t)(W->cur + 1)) {
            printf("DEADLOCK: a lock taken twice\n");
            exit(1);
        }
        W->t[W->cur].state = T_WAIT, W->t[W->cur].on = m;
        schedule();
    }
    m->p = (void *)(uintptr_t)(W->cur + 1);
}
void plat_mutex_unlock(PlatMutex *m) {
    m->p = NULL;
    for (int i = 0; i < THREADS; i++)
        if (W->t[i].state == T_WAIT && W->t[i].on == m) W->t[i].state = T_RUN;
}
void plat_mutex_lock_shared(PlatMutex *m) { plat_mutex_lock(m); }
void plat_mutex_unlock_shared(PlatMutex *m) { plat_mutex_unlock(m); }
void plat_cond_wait(PlatCond *c, PlatMutex *m) {
    plat_mutex_unlock(m);
    W->t[W->cur].state = T_WAIT, W->t[W->cur].on = c;
    schedule();
    plat_mutex_lock(m);
}
void plat_cond_broadcast(PlatCond *c) {
    for (int i = 0; i < THREADS; i++)
        if (W->t[i].state == T_WAIT && W->t[i].on == c) W->t[i].state = T_RUN;
}
void plat_once(PlatOnce *o, void (*fn)(void *), void *arg) {
    if (!o->state) o->state = 1, fn(arg);
}
void plat_sleep_ms(uint32_t ms) {
    W->t[W->cur].state = T_SLEEP, W->t[W->cur].wake = W->ns + ms * 1000000ull;
    schedule();
}
uint64_t plat_now_ns(void) { return W->ns += 1000; }
uint64_t plat_unix_time_ns(void) { return 1800000000ull * 1000000000u + W->ns; }
int plat_gmtime(int64_t s, struct tm *out) {
    int64_t day = s / 86400, sec = s % 86400;   // days enough for names that sort: no calendar
    *out = (struct tm){.tm_year = 127 + (int)(day / 372) % 60, .tm_mon = (int)(day / 31 % 12), .tm_mday = (int)(day % 31) + 1,
                       .tm_hour = (int)(sec / 3600), .tm_min = (int)(sec / 60 % 60), .tm_sec = (int)(sec % 60)};
    return 1;
}

// ---- disk operations. Paths are "P/...": the profile folder is the disk's root.
static const char *rel(const char *path) { return path[1] == '/' ? path + 2 : ""; }
static int find(const char *r) {
    for (int i = 0; i < ENTS; i++)
        if (W->now.e[i].kind != PLAT_FS_MISSING && !strcmp(W->now.e[i].path, r)) return i;
    return -1;
}
static int held(const char *r) {
    int kind = 0;
    for (int i = 0; i < 4; i++) {
        const Hold *h = &W->hold[i];
        if (h->kind > kind && W->ns >= h->from && W->ns < h->until && !strncmp(r, h->prefix, strlen(h->prefix))) kind = h->kind;
    }
    return kind;
}
static int under(const char *r, const char *dir) {
    size_t n = strlen(dir);
    return !strncmp(r, dir, n) && r[n] == '/';
}
// Files deleted while a program held them go when it lets go.
static void settle(void) {
    for (int i = 0; i < ENTS; i++)
        if (W->now.e[i].kind != PLAT_FS_MISSING && W->now.e[i].gone && !held(W->now.e[i].path)) {
            W->now.i[W->now.e[i].ino].refs--;
            W->now.e[i].kind = PLAT_FS_MISSING;
        }
}
static void step(void) {
    if (++W->ops == W->die_at) die();
    W->ns += 1000;
    settle();
    if (W->rnd && !(rnd() % 8)) schedule();
}
static int why(int e) { return W->t[W->cur].err = e; }   // plat_fs_why: this thread's last failure
static void changed(void) {   // a change of names: in the disk's journal until the next flush, or until that is full
    if (W->nsnap == SNAPS) memmove(W->snap, W->snap + 1, sizeof *W->snap * (size_t)--W->nsnap);
    W->snap[W->nsnap++] = W->now;
}
static void flushed(void) { W->snap[0] = W->now, W->nsnap = 1; }
static int64_t used(void) {   // 24 bytes stand for the game's 8 MiB: a note of 150 counts as one
    int64_t n = 0;
    for (int i = 0; i < INOS; i++)
        if (W->now.i[i].refs > 0) n += W->now.i[i].note ? 1 : W->now.i[i].size;
    return n;
}
static int add(const char *r, int kind, int ino) {
    for (int i = 0; i < ENTS; i++)
        if (W->now.e[i].kind == PLAT_FS_MISSING) {
            if (strlen(r) >= sizeof W->now.e[i].path) {
                printf("a path too long for the disk: %s\n", r);
                exit(3);
            }
            strcpy(W->now.e[i].path, r);
            W->now.e[i].kind = (int8_t)kind, W->now.e[i].ino = (int16_t)ino, W->now.e[i].gone = 0;
            return i;
        }
    printf("the disk has no room for another name\n");
    exit(3);
}
static int new_ino(void) {
    for (int i = 0; i < INOS; i++) {
        int open = 0;   // a deleted file is there for those who have it open
        for (int k = 0; k < 64; k++) open |= W->file[k].used && W->file[k].ino == i;
        if (W->now.i[i].refs <= 0 && !open) {
            W->now.i[i] = (Ino){.refs = 1, .mtime = plat_unix_time_ns() / (1000000000u / PLAT_FILE_TIME_HZ)};
            return i;
        }
    }
    printf("the disk has no room for another file\n");
    exit(3);
}
static int parent_there(const char *r) {
    char up[80];
    strcpy(up, r);
    char *s = strrchr(up, '/');
    if (!s) return 1;
    *s = 0;
    int i = find(up);
    return i >= 0 && W->now.e[i].kind == PLAT_FS_DIR;
}

int plat_fs_kind(const char *path) {
    step();
    const char *r = rel(path);
    if (!*r) return PLAT_FS_DIR;
    int i = find(r);
    return i < 0 ? PLAT_FS_MISSING : W->now.e[i].kind;
}
int plat_fs_mkdir(const char *path) {
    step();
    const char *r = rel(path);
    if (!*r || find(r) >= 0) return why(PLAT_FS_EXISTS);
    if (!parent_there(r)) return why(PLAT_FS_NOT_FOUND);
    add(r, PLAT_FS_DIR, -1);
    changed();
    return 0;
}
int plat_fs_rmdir(const char *path) {
    step();
    const char *r = rel(path);
    int d = find(r);
    if (d < 0) return why(PLAT_FS_NOT_FOUND);
    for (int i = 0; i < ENTS; i++)
        if (W->now.e[i].kind != PLAT_FS_MISSING && under(W->now.e[i].path, r)) return why(PLAT_FS_NOT_EMPTY);
    W->now.e[d].kind = PLAT_FS_MISSING;
    changed();
    return 0;
}
int plat_fs_unlink(const char *path) {
    step();
    const char *r = rel(path);
    int i = find(r);
    if (i < 0) return why(PLAT_FS_NOT_FOUND);
    if (held(r) >= HOLD_KEEP) return why(PLAT_FS_BUSY);
    if (held(r)) W->now.e[i].gone = 1;   // its name stays until the other program closes it
    else W->now.i[W->now.e[i].ino].refs--, W->now.e[i].kind = PLAT_FS_MISSING;
    changed();
    return 0;
}
void plat_file_delete(const char *path) { plat_fs_unlink(path); }
int plat_fs_rename(const char *from, const char *to, int durable) {
    step();
    const char *a = rel(from), *b = rel(to);
    int f = find(a);
    if (f < 0 || !parent_there(b)) return why(PLAT_FS_NOT_FOUND);
    if (find(b) >= 0) return why(PLAT_FS_EXISTS);
    size_t n = strlen(a);
    for (int i = 0; i < ENTS; i++) {
        const Ent *e = &W->now.e[i];
        if (e->kind != PLAT_FS_FILE || W->posix || (strcmp(e->path, a) && !under(e->path, a))) continue;
        if (held(e->path) || e->gone) return why(PLAT_FS_BUSY);
        for (int k = 0; k < 64; k++)   // our own open files refuse it too
            if (W->file[k].used && W->file[k].ino == e->ino) return why(PLAT_FS_BUSY);
    }
    for (int i = 0; i < ENTS; i++) {
        Ent *e = &W->now.e[i];
        if (e->kind == PLAT_FS_MISSING || (strcmp(e->path, a) && !under(e->path, a))) continue;
        char moved[80];
        if (snprintf(moved, sizeof moved, "%s%s", b, e->path + n) >= (int)sizeof moved) exit(3);
        strcpy(e->path, moved);
    }
    changed();
    if (durable) flushed();
    return 0;
}
int plat_fs_link(const char *existing, const char *path) {
    step();
    int f = find(rel(existing));
    if (f < 0 || W->now.e[f].kind != PLAT_FS_FILE) return why(PLAT_FS_NOT_FOUND);
    if (held(rel(existing)) == HOLD_ALL || W->now.e[f].gone) return why(PLAT_FS_BUSY);
    if (find(rel(path)) >= 0) return why(PLAT_FS_EXISTS);
    W->now.i[W->now.e[f].ino].refs++;
    add(rel(path), PLAT_FS_FILE, W->now.e[f].ino);
    changed();
    return 0;
}
int plat_fs_links(const char *path) {
    int f = find(rel(path));
    return f < 0 ? 0 : W->now.i[W->now.e[f].ino].refs;
}
void plat_fs_sync_dir(const char *path) { (void)path, step(), flushed(); }
void plat_fs_busy_reason(const char *dir, char *out, size_t cap) { (void)dir, snprintf(out, cap, "%s", ""); }
int plat_fs_why(char *out, size_t cap) {
    static const char *const text[] = {"ok", "not found", "exists", "not empty", "in use", "input/output error", "disk full"};
    int e = W->t[W->cur].err;
    snprintf(out, cap, "%s", text[e]);
    return e;
}
int plat_fs_list(const char *dir, int (*cb)(const char *, int, uint64_t, void *), void *ctx) {
    step();
    const char *r = rel(dir);
    if (*r && find(r) < 0) return why(PLAT_FS_NOT_FOUND);
    size_t n = strlen(r);
    for (int i = 0; i < ENTS; i++) {
        const Ent *e = &W->now.e[i];
        if (e->kind == PLAT_FS_MISSING || (n && !under(e->path, r))) continue;
        const char *name = e->path + (n ? n + 1 : 0);
        if (strchr(name, '/')) continue;
        if (!cb(name, e->kind, e->kind == PLAT_FS_FILE ? W->now.i[e->ino].size : 0, ctx)) break;
    }
    return 0;
}
static PlatFile *handle(int ino) {
    for (int k = 0; k < 64; k++)
        if (!W->file[k].used) {
            W->file[k] = (struct PlatFile){ino, 1};
            return &W->file[k];
        }
    printf("too many open files\n");
    exit(3);
}
PlatFile *plat_fs_open(const char *path, int write, int *err) {
    step();
    int f = find(rel(path)), e = f < 0 || W->now.e[f].kind != PLAT_FS_FILE ? PLAT_FS_NOT_FOUND
                               : held(rel(path)) == HOLD_ALL || W->now.e[f].gone ? PLAT_FS_BUSY : 0;
    (void)write;
    if (err) *err = e;
    if (e) return why(e), NULL;
    return handle(W->now.e[f].ino);
}
PlatFile *plat_file_open(const char *path) { return plat_fs_open(path, 0, NULL); }
PlatFile *plat_fs_create(const char *path, int *err) {
    step();
    int e = find(rel(path)) >= 0 ? PLAT_FS_EXISTS : !parent_there(rel(path)) ? PLAT_FS_NOT_FOUND
          : W->capacity - used() < 1 ? PLAT_FS_FULL : 0;   // a full disk has no room for another name either
    if (err) *err = e;
    if (e) return why(e), NULL;
    int ino = new_ino();
    add(rel(path), PLAT_FS_FILE, ino);
    changed();
    return handle(ino);
}
void plat_file_close(PlatFile *f) { f->used = 0; }
int64_t plat_file_pread(PlatFile *f, void *buf, uint32_t n, uint64_t off) {
    step();
    const Ino *i = &W->now.i[f->ino];
    if (W->refuse > 0 && W->refuse--) return -2;
    if (off >= i->size) return 0;
    if (n > i->size - off) n = (uint32_t)(i->size - off);
    memcpy(buf, i->data + off, n);
    return n;
}
int64_t plat_file_pwrite(PlatFile *f, const void *buf, uint32_t n, uint64_t off) {
    step();
    Ino *i = &W->now.i[f->ino];
    if (off + n > DATA) exit(3);
    if (off + n > i->size) {
        int64_t room = W->capacity - used();
        if (room < (int64_t)(off + n - i->size)) {
            if (room <= 0 || off + (uint64_t)room <= off) return why(PLAT_FS_FULL), -1;
            n = (uint32_t)(i->size + (uint64_t)room - off);
        }
        i->size = (uint16_t)(off + n);
    } else if (W->cow && W->capacity - used() < n) {
        if (n > 8) memcpy(i->data + off, buf, 8), i->dirty = 1;   // a part of it went in
        return why(PLAT_FS_FULL), -1;
    }
    memcpy(i->data + off, buf, n);
    i->dirty = 1, i->mtime = plat_unix_time_ns() / (1000000000u / PLAT_FILE_TIME_HZ);
    return n;
}
int plat_file_set_size(PlatFile *f, uint64_t size) {
    step();
    Ino *i = &W->now.i[f->ino];
    if (size > i->size && (int64_t)(size - i->size) > W->capacity - used()) return why(PLAT_FS_FULL);
    if (size > i->size) memset(i->data + i->size, 0, size - i->size);
    i->size = (uint16_t)size, i->dirty = 1;
    return 0;
}
int plat_file_fsync(PlatFile *f) {
    step();
    W->now.i[f->ino].dirty = 0;
    flushed();
    return 1;
}
int plat_file_id(PlatFile *f, PlatFileId *out) {
    const Ino *i = &W->now.i[f->ino];
    *out = (PlatFileId){1, (uint64_t)f->ino + 1, i->size, i->mtime, 0};
    return 1;
}
int plat_fs_space(const char *path, uint64_t *total, uint64_t *available) {
    (void)path;
    *total = (uint64_t)W->capacity, *available = (uint64_t)(W->capacity - used());
    return 0;
}
int plat_file_write_atomic(const char *path, const void *data, size_t n) {
    step();
    const char *r = rel(path);
    if (W->capacity - used() < 1 || n > DATA) return why(PLAT_FS_FULL), 0;
    int f = find(r);
    if (f >= 0 && held(r)) return why(PLAT_FS_BUSY), 0;
    if (f >= 0) W->now.i[W->now.e[f].ino].refs--, W->now.e[f].kind = PLAT_FS_MISSING;
    int ino = new_ino();
    memcpy(W->now.i[ino].data, data, n), W->now.i[ino].size = (uint16_t)n, W->now.i[ino].note = 1;
    add(r, PLAT_FS_FILE, ino);
    changed(), flushed();
    return 1;
}
uint8_t *plat_file_read(const char *path, uint64_t *size) {
    step();
    int f = find(rel(path));
    if (f < 0 || W->now.e[f].kind != PLAT_FS_FILE || held(rel(path)) == HOLD_ALL) return NULL;
    const Ino *i = &W->now.i[W->now.e[f].ino];
    uint8_t *p = m_malloc(i->size + 1u);
    memcpy(p, i->data, i->size), p[i->size] = 0;
    *size = i->size;
    return p;
}
int plat_temp_dir(char *out, size_t cap) { return snprintf(out, cap, "T") < (int)cap; }
uint32_t plat_process_id(void) { return 1; }
_Noreturn void plat_exit(int code) {
    (void)code;
    W->exited = 1;
    die();
    exit(3);
}

// ---- the rest of the runtime
static RtConfig config = {.profile = "P"};
const RtConfig *rt_config(void) { return &config; }
void account_uid(uint64_t out[2]) { out[0] = 0x2222, out[1] = 0x1111; }
void rt_log(const char *fmt, ...) {
    char line[1600];
    va_list a;
    va_start(a, fmt);
    vsnprintf(line, sizeof line, fmt, a);
    va_end(a);
    if (W->says) printf("    %9.3f s [%d] %s\n", W->ns / 1e9, W->cur, line);
    if (!strncmp(line, "fs commit save: ", 16) && !strstr(line, "nothing changed")) W->ok_gen = W->in_work;
}
void rt_fatal(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    vsnprintf(W->fatal_text, sizeof W->fatal_text, fmt, a);
    va_end(a);
    if (W->says) printf("    FATAL: %s\n", W->fatal_text);
    W->fatal = 1;
    die();
    exit(3);
}
void menu_notice(UiTextId head, UiTextId text, unsigned seconds) {
    (void)text, (void)seconds;
    if (W->says) printf("    the player reads: %s\n", ui_text_in("en", head));
    if (head == UI_MENU_SAVE_DONE) W->told_done++;
    else W->told++;
}
void plat_message(const char *title, const char *text, unsigned seconds) {
    (void)text, (void)seconds;
    if (W->says) printf("    a box: %s\n", title);
    W->told++;
}
unsigned rt_trace;
int cfg_bool(const char *name) { return (void)name, 0; }
const char *cfg_value(const char *name) { return (void)name, ""; }
unsigned cfg_version(void) { return 1; }
const char *ov_language(void) { return "en-US"; }
const char *plat_ui_language(void) { return "en"; }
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
void mem_thaw(uint64_t a, uint64_t n) { (void)a, (void)n; }
void nvn_guest_written(uint64_t a, uint64_t n) { (void)a, (void)n; }
void *mem_kernel_alloc(uint64_t n, uint64_t a) { return (void)a, m_malloc(n); }
void mem_kernel_free(void *p, uint64_t n) { (void)p, (void)n; }
void *plat_aligned_alloc(size_t n, size_t a) { return (void)a, m_malloc(n); }
void plat_aligned_free(void *p) { (void)p; }
GuestFn hostfn_override(const char *n) { return (void)n, NULL; }
uint64_t hostfn_register(const char *n, GuestFn f) { return (void)n, (void)f, 0; }
uint64_t rt_call(Cpu *c, uint64_t pc, int n, ...) { return (void)c, (void)pc, (void)n, 0; }

// ---- the game
#define A "save:/a.sav"
#define B "save:/b.sav"
#define C "save:/dir/c.sav"
enum { SIZE = 24 };
static const uint64_t user[2] = {0x2222, 0x1111};

static void game_start(void) {
    if (mount_save("save", user)) {
        printf("the save mount was refused\n");
        exit(1);
    }
}

static int write_one(const char *path, int g) {
    uint8_t bytes[SIZE];
    uint64_t h;
    int32_t flush = !W->slow;
    int type;
    memset(bytes, g, SIZE);
    if (W->slow) plat_sleep_ms(rnd() % 200);
    if (entry_type(&type, path) == FS_R_PATH_NOT_FOUND && create_file(path, SIZE)) return 0;
    if (open_file(&h, path, FS_OPEN_WRITE | FS_OPEN_APPEND)) return 0;
    uint32_t r = write_file(h, 0, bytes, SIZE, &flush);
    close_file(h);
    return !r;
}

// As the game does it: the files, then CommitSaveData, whose answer it does not look at. A file it cannot write: no
// Commit.
static void game_save(int g) {
    int type;
    if (entry_type(&type, "save:/dir") == FS_R_PATH_NOT_FOUND) create_directory("save:/dir");
    W->in_work = 0;
    if (!write_one(A, g) || !write_one(B, g) || !write_one(C, g)) return;
    W->in_work = W->committed_gen = g;
    commit("save");
}

// The number of the save the game finds; 0 none, -1 a mix, half a file or a part of it.
static int game_read(void) {
    static const char *const path[] = {A, B, C};
    int g = -2;
    for (int i = 0; i < 3; i++) {
        uint8_t bytes[SIZE + 1];
        uint64_t h, got = 0;
        int v = 0;
        if (!open_file(&h, path[i], FS_OPEN_READ)) {
            if (read_file(&got, h, 0, bytes, sizeof bytes)) got = 0;
            close_file(h);
            v = got == SIZE ? bytes[0] : -1;
            for (int k = 1; k < SIZE && v > 0; k++)
                if (bytes[k] != v) v = -1;
        }
        if (g == -2) g = v;
        else if (g != v) return -1;
    }
    return g;
}
static void pass(uint32_t ms) { plat_sleep_ms(ms); }

// ---- running it
// The program's own variables, those of fs_host.c among them.
static void variables(char **from, size_t *n) {
#ifdef _WIN32
    __declspec(dllimport) void *GetModuleHandleW(const void *);
    char *exe = GetModuleHandleW(NULL), *pe = exe + *(int32_t *)(void *)(exe + 0x3c);
    char *section = pe + 24 + *(uint16_t *)(void *)(pe + 20);
    for (int i = *(uint16_t *)(void *)(pe + 6); i > 0; i--, section += 40)
        if (!strncmp(section, ".data", 6)) {
            *from = exe + *(uint32_t *)(void *)(section + 12), *n = *(uint32_t *)(void *)(section + 8);
            return;
        }
    exit(3);
#else
    extern char __data_start[], _end[];
    *from = __data_start, *n = (size_t)(_end - __data_start);
#endif
}
// A new process has them as the program file does (copy_buf, large and always written before it is read, stays).
static void variables_back(int save) {
    char *from, *skip = (char *)copy_buf;
    size_t n, k = sizeof copy_buf;
    variables(&from, &n);
    if (skip < from || skip + k > from + n) skip = from, k = 0;
    size_t first = (size_t)(skip - from), rest = n - first - k;
    if (save) {
        K->image = malloc(first + rest);
        memcpy(K->image, from, first), memcpy(K->image + first, skip + k, rest);
    } else {
        memcpy(from, K->image, first), memcpy(skip + k, K->image + first, rest);
    }
}

// One process: what fn does until it returns, the process ends itself or die_at ends it. 1 when it was ended.
static int run(void (*fn)(void *), void *arg, uint64_t die_at) {
    World *w = W;
    variables_back(0);   // W, K and arena are as they always were
    w->ops = 0, w->die_at = die_at, w->dead = w->exited = w->fatal = w->closed = 0, w->cur = 0;
    memset(w->file, 0, sizeof w->file);
    for (int i = 1; i < THREADS; i++) w->t[i].state = T_FREE;
    w->t[0].state = T_RUN;
    if (!setjmp(w->end)) fn(arg);
    memset(w->file, 0, sizeof w->file);
    return w->dead && !w->exited;
}

// The power goes: of the changes since the last flush only the first k are on the disk, and what was written into files
// and not flushed is noise.
static void power_cut(int k) {
    Disk d = W->snap[k];
    for (int i = 0; i < INOS; i++)
        if (W->now.i[i].dirty || d.i[i].dirty) memset(d.i[i].data, 0xEE, DATA), d.i[i].dirty = 0;
    for (int i = 0; i < ENTS; i++) d.e[i].gone = 0;
    W->now = d;
    flushed();
}
static void unplug_all(void) { memset(W->hold, 0, sizeof W->hold); }

static void start_and_read(void *arg) {
    (void)arg;
    game_start();
    K->found = game_read();
}
// What a start finds; ended again by a kill once it has read.
static int look(void) {
    int before = W->ok_gen;
    K->found = -9;
    if (run(start_and_read, NULL, 0) && W->fatal) K->found = -5;
    W->ok_gen = before;
    return K->found;
}
static void save_flush(void *arg) {
    game_start();
    game_save(*(int *)arg);
    fs_save_flush();
}

#define EXPECT(cond, ...) do { K->checks++; if (!(cond)) { if (K->bad++ < 12) { printf("  WRONG: " __VA_ARGS__); putchar('\n'); } } } while (0)

static void blank(void) {
    memset(&W->now, 0, sizeof W->now);
    for (int i = 0; i < ENTS; i++) W->now.e[i].kind = PLAT_FS_MISSING;
    W->capacity = 1 << 20, W->ns = 1000000000ull, W->ok_gen = W->committed_gen = W->in_work = W->told = W->told_done = 0;
    unplug_all();
    flushed();
}
static void saves(int from, int to) {
    for (int g = from; g <= to; g++) {
        run(save_flush, &g, 0);
        W->ns += 60000000000ull;
    }
}
static int count_under(const char *dir, int kind) {
    int n = 0;
    for (int i = 0; i < ENTS; i++)
        n += W->now.e[i].kind == kind && under(W->now.e[i].path, dir) && !strchr(W->now.e[i].path + strlen(dir) + 1, '/');
    return n;
}

// ---- scenarios
// 1. The process or the PC ends before any operation of a save, then before any operation of the start after it.
static void every_end(void) {
    int ends = 0, news = 0;
    for (int first = 0; first < 2; first++) {   // the player's very first save, and one after four others
        blank();
        if (!first) saves(1, 4);
        int old = first ? 0 : 4, new = 5;
        K->base = W->now;
        for (uint64_t k = 1;; k++) {
            W->now = K->base, flushed(), W->ok_gen = old;
            if (!run(save_flush, &new, k)) break;
            int done = W->ok_gen == new, cuts = W->nsnap;
            K->killed = W->now;
            memcpy(K->cut, W->snap, sizeof *K->cut * (size_t)cuts);
            for (int c = -1; c < cuts; c++) {   // -1: a kill, else a power cut after c changes
                W->now = K->killed;
                if (c < 0) flushed();
                else memcpy(W->snap, K->cut, sizeof *K->cut * (size_t)cuts), power_cut(c);
                K->ended = W->now;
                int v = look();
                ends++;
                EXPECT(v == new || (v == old && !done), "a%s end before operation %llu%s: the next start finds save %d (old %d, new %d%s)",
                       first ? " first save's" : "n", (unsigned long long)k, c < 0 ? "" : " (power cut)", v, old, new, done ? ", done" : "");
                news += v == new;
                int again = look();
                EXPECT(again == v, "a second start finds save %d, the first one found %d", again, v);
                if (c > 0 && c < cuts - 1) continue;
                for (uint64_t k2 = 1;; k2 += 1 + k2 / 24) {   // the start itself ends at any point
                    W->now = K->ended, flushed();
                    if (!run(start_and_read, NULL, k2)) break;
                    int w = look();
                    ends++;
                    EXPECT(w == v, "an end before operation %llu, then before operation %llu of the next start: save %d, without it %d",
                           (unsigned long long)k, (unsigned long long)k2, w, v);
                }
                W->now = K->ended, flushed();
                int next = 6;
                run(save_flush, &next, 0);
                v = look();
                EXPECT(v == next, "a save made after an end before operation %llu: the next start finds %d", (unsigned long long)k, v);
                EXPECT(count_under("save-backup", PLAT_FS_DIR) <= 3, "%d backups", count_under("save-backup", PLAT_FS_DIR));
            }
        }
    }
    printf("ends: %d ends of the game or the PC, %d times the new save, else the one before it whole\n", ends, news);
}

// 2. Another program holds files, from before or during a save until some time later.
typedef struct { int g, how; uint32_t wait; } Session;
static void session(void *arg) {
    const Session *s = arg;
    game_start();
    game_save(s->g);
    pass(300);
    int v = game_read();
    if (W->in_work && v != s->g) printf("  the game reads %d after saving %d\n", v, s->g), K->bad++;
    game_save(s->g + 1);
    pass(s->wait);
    if (s->how) fs_save_flush();
}
static void holds(void) {
    static const char *const where[] = {"save/", "save-tx/ready-", "save-tx/new", "save-tx/work", "save-tx/old", "save-backup/",
                                        "save-tx/", "save"};
    static const uint64_t last[] = {150, 1500, 9000, 60000, 100000000};   // ms after it began; the last: over several starts
    int n = 0, waited = 0, told = 0;
    blank(), saves(1, 4);
    K->base = W->now;
    uint64_t t0 = W->ns;
    for (int p = 0; p < 8; p++)
        for (int kind = HOLD_READ; kind <= HOLD_ALL; kind++)
            for (int l = 0; l < 5; l++)
                for (int how = 0; how < 2; how++)
                    for (int begin = 0; begin < 3; begin++) {
                        W->now = K->base, flushed(), W->ok_gen = 4, W->ns = t0, W->told = W->told_done = 0;
                        unplug_all();
                        uint64_t from = t0 + (uint64_t)begin * 40000000ull;
                        W->hold[0] = (Hold){.kind = kind, .from = from, .until = from + last[l] * 1000000ull};
                        strcpy(W->hold[0].prefix, where[p]);
                        Session s = {5, how, 20000};
                        run(session, &s, 0);
                        n++;
                        const char *name = where[p];
                        if (W->fatal) {   // only a program that lets nobody read the save, for longer than the start waits
                            EXPECT(kind == HOLD_ALL && last[l] > 4000, "the game ends (%s) with %s held (%d) for %llu ms", W->fatal_text,
                                   name, kind, (unsigned long long)last[l]);
                            unplug_all();
                            int v = look();
                            EXPECT(v >= W->ok_gen && v >= 4, "after that end the next start finds %d", v);
                            continue;
                        }
                        int ok = W->ok_gen;
                        EXPECT(ok == 6 || W->told, "save 6 is not on the disk (%d is) and the player does not know: %s held (%d) for %llu ms",
                               ok, name, kind, (unsigned long long)last[l]);
                        EXPECT(last[l] > 9000 || ok == 6, "save 6 not made after %s was held (%d) for %llu ms", name, kind,
                               (unsigned long long)last[l]);
                        told += W->told > 0;
                        waited += count_under("save-tx", PLAT_FS_DIR) > 1;
                        W->ns += 1000000000ull;
                        int v = look();   // with what is still held then
                        EXPECT(v >= ok || v == -5, "with %s held (%d) for %llu ms (begin %d, %s) the next start finds %d, on the disk was %d", name,
                               kind, (unsigned long long)last[l], begin, how ? "closed" : "killed", v, ok);
                        unplug_all();
                        v = look();
                        EXPECT(v >= ok && v > 0, "%s held (%d) for %llu ms, then let go: the next start finds %d, on the disk was %d", name, kind,
                               (unsigned long long)last[l], v, ok);
                        EXPECT(!how || kind == HOLD_ALL || v == 6 || (p >= 6 && W->told),
                               "%s held (%d) for %llu ms: closed after save 6, the next start finds %d", name, kind,
                               (unsigned long long)last[l], v);
                        v = look();
                        EXPECT(v >= ok, "a start later it finds %d", v);
                        EXPECT(count_under("save-tx", PLAT_FS_DIR) <= 1, "%d folders left in save-tx", count_under("save-tx", PLAT_FS_DIR));
                    }
    printf("holds: %d sessions with files held by another program, %d left something waiting, %d told the player\n", n, waited, told);
}

// 3. The disk is full: at a save, for good or until the player makes room.
typedef struct { int g, room_after, how, left; } Full;
static void full_session(void *arg) {
    const Full *f = arg;
    game_start();
    W->capacity = used() + f->left;   // room for one of the three files, or for nothing at all
    game_save(f->g);
    pass(4000);
    if (f->room_after) W->capacity += 1 << 16;
    pass(8000);
    if (f->how) fs_save_flush();
}
static void full(void) {
    int n = 0, roomed = 0;
    for (int before = 0; before <= 6; before++)   // how many saves there are: none, and as many backups as fit
        for (int left = 0; left < 2; left++)
        for (int room = 0; room < 2; room++)
            for (int how = 0; how < 2; how++) {
                blank();
                saves(1, before);
                W->told = W->told_done = 0, W->ok_gen = before;
                Full f = {before + 1, room, how, left * SIZE};
                run(full_session, &f, 0);
                n++;
                EXPECT(!W->fatal, "the game ends on a full disk: %s", W->fatal_text);
                int ok = W->ok_gen == f.g;
                roomed += ok && !room;
                EXPECT(!room || ok || !before, "save %d is not made after there was room again", f.g);
                EXPECT(ok || W->told, "save %d is not on the disk and the player does not know", f.g);
                EXPECT(!(ok && W->told) || W->told_done, "the player was told that save %d failed and not that it is made", f.g);
                EXPECT(before < 4 || ok, "with three backups there is room for save %d, and it is not made", f.g);
                int told = W->told, v = look();   // the disk still full: there may be no room for the working copy either
                EXPECT(v == f.g || v == before || (v == -5 && W->told > told), "a full disk, %d saves before: the next start "
                       "finds %d", before, v);
                W->capacity = 1 << 20;
                v = look();       // a kill and not even room for the note: the save before it, as the player was told
                EXPECT(v == f.g || !before || (!how && !left && v == before), "a full disk, %d saves before, %s: the next start "
                       "finds %d, the game had saved %d", before, how ? "closed" : "killed", v, f.g);
            }
    printf("full: %d sessions on a full disk, %d saves made in the room of the oldest backup\n", n, roomed);
}

// A disk that refuses the game's own write: the game goes on as if it had saved, and half of it is in the working copy.
static void refused_session(void *arg) {
    const Full *f = arg;
    game_start();
    W->cow = 1, W->capacity = used() + f->left;
    game_save(f->g);
    pass(500);
    K->found = game_read();
    W->capacity = 1 << 20;
    if (f->room_after) game_save(f->g + 1);
    pass(3000);
    if (f->how) fs_save_flush();
}
static void refused_read(void *arg) {
    (void)arg;
    game_start();
    W->refuse = 4;
    K->found = game_read();
}
static void refused(void) {
    int n = 0;
    for (int left = 0; left < 2; left++)
        for (int next = 0; next < 2; next++)
            for (int how = 0; how < 2; how++) {
                blank();
                saves(1, 2);
                W->told = 0, W->ok_gen = 2;
                Full f = {3, next, how, left * SIZE / 2};
                run(refused_session, &f, 0);
                W->cow = 0;
                n++;
                EXPECT(!W->fatal && W->told, "the disk refused the game's write (%s) and the player does not know", W->fatal_text);
                EXPECT(K->found == 2, "after a write the disk refused the game reads %d, not the save before it", K->found);
                int v = look();
                EXPECT(v == (next ? 4 : 2), "after a write the disk refused %s: the next start finds %d",
                       next ? "and a save after it" : "", v);
            }
    W->ok_gen = 0;
    run(refused_read, NULL, 0);
    EXPECT(!W->fatal && K->found == 4, "a read whose buffer was read-only: %s, the game reads %d", W->fatal_text, K->found);
    printf("refused: %d writes of the game the disk refused\n", n);
}

// The disk refuses the write into a file the last save does not have (a player's first save, or a new slot). There is
// room again and the game saves: that one is there, or the player knows.
static void first_session(void *arg) {
    game_start();
    W->cow = 1, W->capacity = used() + 3 * SIZE + *(int *)arg;   // the files can be made, writing into them needs room again
    game_save(1);
    W->capacity = 1 << 20;
    K->found = W->told;
    W->told = 0;
    pass(5000);
    game_save(2);
    pass(5000);
    K->reads[0] = game_read();
    fs_save_flush();
}
// A write was refused, and two threads look for the save at once, each in its own way: neither may see the other make
// the working copy anew.
static void reader(void *arg) {
    int64_t n = (int64_t)(intptr_t)arg;
    int type;
    pass(1);
    if (n && entry_type(&type, A)) return;   // no save: reads stays -9
    K->reads[n] = game_read();
}
static void together_session(void *arg) {
    (void)arg;
    game_start();
    W->cow = 1, W->capacity = used();
    game_save(3);
    W->capacity = 1 << 20, W->cow = 0;
    plat_thread_spawn(reader, (void *)0, "a", 0);
    plat_thread_spawn(reader, (void *)1, "b", 0);
    pass(20000);
}
static void torn(int seeds) {
    for (int left = 0; left < SIZE; left += 13) {
        blank();
        run(first_session, &left, 0);
        W->cow = 0, W->capacity = 1 << 20;
        EXPECT(!W->fatal && K->found && K->reads[0] == 2, "the first save's write was refused (told %d): saved again, the game reads "
               "%d (%s)", K->found, K->reads[0], W->fatal_text);
        int v = look();
        EXPECT(v == 2, "the first save's write was refused, then saved again: the next start finds %d", v);
    }
    int ends = 0;
    for (int seed = 1; seed <= seeds; seed++) {
        blank(), saves(1, 2);
        W->rnd = (unsigned)(seed * 7919) | 1, W->ok_gen = 2, K->reads[0] = K->reads[1] = -9;
        run(together_session, NULL, 0);
        ends += W->fatal;
        EXPECT(!W->fatal && K->reads[0] == 2 && K->reads[1] == 2, "seed %d: two threads look for the save after a refused write: "
               "they read %d and %d (%s)", seed, K->reads[0], K->reads[1], W->fatal_text);
        W->rnd = 0;
        int v = look();
        EXPECT(v == 2, "seed %d: the next start finds %d", seed, v);
    }
    printf("torn: %d sessions with two threads after a refused write, %d ended by it\n", seeds, ends);
}

// 4. The window is closed, or the game killed, while it goes on saving, on a disk that is full now and then: its threads
// run until the process has ended, some time after fs_save_flush (the pipeline cache is written there).
static void saver(void *arg) {
    int *g = arg;
    for (;;) {
        if (rnd() % 2) W->capacity = used() + (int64_t)(rnd() % 3) * SIZE;
        W->saving = 1;
        game_save(++*g);
        pass(rnd() % 2 ? rnd() % 20 : rnd() % 1500);
        if (rnd() % 3 == 0) W->capacity = 1 << 20;
    }
}
static void closing_session(void *arg) {
    game_start();
    game_read();
    plat_thread_spawn(saver, arg, "game", 0);
    pass(1 + rnd() % 4000);
    if (rnd() % 4)   // at any point of a save, not only between two
        for (W->saving = 0; !W->saving;) W->ns += 100000, schedule();
    if (rnd() % 3 == 0) {   // killed at any point, also where a save that failed is tried again
        for (int i = (int)(rnd() % 400); i > 0; i--) plat_fs_kind("P/save");
        plat_exit(9);
    }
    int before = W->committed_gen;
    fs_save_flush();
    if (W->ok_gen < before && !W->told) W->closed = before;   // the save that is lost without a word
    pass(rnd() % 40);
    plat_exit(0);
}
static void closing(int seeds) {
    int n = 0, lost = 0;
    for (int seed = 1; seed <= seeds; seed++)
        for (int posix = 0; posix < 2; posix++) {
            blank();
            saves(1, 2);
            W->posix = posix, W->slow = seed % 4 > 1, W->rnd = (unsigned)(seed * 7919) | 1;
            W->told = 0, W->ok_gen = W->committed_gen = 2, W->in_work = 2;
            int g = 2;
            run(closing_session, &g, 0);
            n++;
            int ok = W->ok_gen, silent = W->closed;
            W->slow = 0;
            EXPECT(!W->fatal, "seed %d: the game ends: %s", seed, W->fatal_text);
            if (seed % 2) power_cut(W->nsnap - 1);   // right after it: what was not flushed is noise
            W->capacity = 1 << 20, W->rnd = 0, W->ns += 60000000000ull;
            int v = look();
            EXPECT(v >= ok && v <= g, "seed %d%s: closed while it saved: the next start finds %d, %d was on the disk", seed,
                   posix ? " (Linux)" : "", v, ok);
            EXPECT(!silent || v >= silent, "seed %d%s: save %d was made before the window closed, the next start finds %d and the "
                   "player was not told", seed, posix ? " (Linux)" : "", silent, v);
            lost += v < g;
        }
    W->posix = 0;
    printf("closing: %d windows closed while the game saved, %d without its last save\n", n, lost);
}

// 5. A copy of the profile folder is put back over a save that waits: files of the copy written, others deleted (their
// folders stay), one of them refused because a program holds it.
static void put_back(int clears, const char *refused) {
    const Disk *copy = &K->copy;
    for (int i = 0; i < ENTS; i++) {
        Ent *e = &W->now.e[i];
        if (e->kind != PLAT_FS_FILE) continue;
        int in_copy = 0;
        for (int k = 0; k < ENTS; k++) in_copy |= copy->e[k].kind == PLAT_FS_FILE && !strcmp(copy->e[k].path, e->path);
        if (in_copy || !clears || (*refused && !strncmp(e->path, refused, strlen(refused)))) continue;
        W->now.i[e->ino].refs--, e->kind = PLAT_FS_MISSING;
    }
    for (int k = 0; k < ENTS; k++) {
        if (copy->e[k].kind != PLAT_FS_FILE) continue;
        char up[80];
        strcpy(up, copy->e[k].path);
        for (char *s = strchr(up, '/'); s; s = strchr(s + 1, '/')) {
            *s = 0;
            if (find(up) < 0) add(up, PLAT_FS_DIR, -1);
            *s = '/';
        }
        int at = find(copy->e[k].path);
        if (at >= 0) W->now.i[W->now.e[at].ino].refs--, W->now.e[at].kind = PLAT_FS_MISSING;
        int ino = new_ino();
        uint64_t t = W->now.i[ino].mtime;
        W->now.i[ino] = copy->i[copy->e[k].ino];
        W->now.i[ino].refs = 1, W->now.i[ino].mtime = t, W->now.i[ino].dirty = 0;
        add(copy->e[k].path, PLAT_FS_FILE, ino);
        W->ns += 20000000ull;
    }
    flushed();
}
static void one_save(void *arg) {
    game_start();
    game_save(*(int *)arg);
    pass(3000);
}
static void restores(void) {
    int n = 0;
    for (int of = 1; of <= 6; of++)               // the copy: after save 1 to 4, or with 5 or 6 waiting in it
        for (int clears = 0; clears < 2; clears++)
            for (int keep = 0; keep < 4; keep++) {
                static const char *const refused[] = {"", "save-tx/ready-", "save-tx/ready-0000000001/a", "save-tx/"};
                blank();
                for (int g = 1; g <= 6; g++) {
                    if (g > 4) W->hold[0] = (Hold){.prefix = "save/", .kind = HOLD_READ, .until = UINT64_MAX};
                    run(one_save, &g, 0);
                    W->ns += 60000000000ull;
                    if (g == of) K->copy = W->now;
                }
                unplug_all();
                EXPECT(count_under("save-tx", PLAT_FS_DIR) > 1, "nothing waits in save-tx");
                W->ns += 5000000000ull;
                put_back(clears, refused[keep]);
                int v = look();
                n++;
                // what waits is still whole, and so is what it was made after: the save 4 of these copies
                int same = of >= 4 && of < 6 && (!clears || *refused[keep]);
                EXPECT(v == of || (same && v == 6), "save %d put back%s%s over a save 6 that waits: the next start finds %d", of,
                       clears ? "" : " without deleting anything", *refused[keep] && clears ? " (a file could not be deleted)" : "", v);
                W->ns += 1000000000ull;
                EXPECT(look() == v, "a start later it finds another save");
            }
    printf("copies put back: %d over a finished save that waited\n", n);
}

// 6. What older versions of the game left in save-tx.
static void put(const char *path, int g, int size, int age_s) {
    char up[80];
    strcpy(up, path);
    for (char *s = strchr(up, '/'); s; s = strchr(s + 1, '/')) {
        *s = 0;
        if (find(up) < 0) add(up, PLAT_FS_DIR, -1);
        *s = '/';
    }
    int ino = new_ino();
    memset(W->now.i[ino].data, g, (size_t)size), W->now.i[ino].size = (uint16_t)size;
    W->now.i[ino].mtime -= (uint64_t)age_s * PLAT_FILE_TIME_HZ;
    add(path, PLAT_FS_FILE, ino);
}
static void put_save(const char *dir, int g, int age_s) {
    char p[80];
    static const char *const name[] = {"a.sav", "b.sav", "dir/c.sav"};
    for (int i = 0; i < 3; i++) snprintf(p, sizeof p, "%s/%s", dir, name[i]), put(p, g, SIZE, age_s);
}
#define SAVE "save/00000000000011110000000000002222"
static void note_ready2(void *arg) { (void)arg, note_write("P/save-tx/ready-0000000002", "P/no-save-before-it"); }
static void leftovers(void) {
    static const struct { const char *what; int save, ready1, ready2, half1, old, new, empty1, want; } c[] = {
        {"a finished save that waits", 200, 100, 0, 0, 0, 0, 0, 2},
        {"two finished saves that wait", 300, 200, 100, 0, 0, 0, 0, 3},
        {"an empty ready folder beside the good save", 100, 0, 0, 0, 0, 0, 1, 1},
        {"an older finished save that could not be deleted", 100, 900, 0, 0, 0, 0, 0, 1},
        {"what is left of an older finished save", 100, 0, 0, 900, 0, 0, 0, 1},
        {"half a staging copy", 100, 0, 0, 0, 0, 50, 0, 1},
        {"an end between the two renames", 0, 100, 0, 0, 200, 0, 0, 2},
        {"an end after them", 100, 0, 0, 0, 200, 0, 0, 1},
        {"the replaced save alone", 0, 0, 0, 0, 200, 0, 0, 5},
        {"only a finished save", 0, 100, 0, 0, 0, 0, 0, 2},
        {"half a staging copy, and the save deleted by hand", 0, 0, 0, 0, 0, 50, 0, 0},
    };
    int n = (int)(sizeof c / sizeof *c);
    for (int i = 0; i < n; i++) {
        blank();
        W->ns += 3600000000000ull;
        if (c[i].save) put_save(SAVE, 1, c[i].save);
        if (c[i].ready1) put_save("save-tx/ready-0000000001", 2, c[i].ready1);
        if (c[i].ready2) put_save("save-tx/ready-0000000002", 3, c[i].ready2);
        if (c[i].half1) put("save-tx/ready-0000000001/b.sav", 2, SIZE, c[i].half1);
        if (c[i].old) put_save("save-tx/old", 5, c[i].old);
        if (c[i].new) put("save-tx/new/a.sav", 6, SIZE / 2, c[i].new);
        if (c[i].empty1) add("save-tx", PLAT_FS_DIR, -1), add("save-tx/ready-0000000001", PLAT_FS_DIR, -1);
        put("save-tx/work/a.sav", 9, SIZE / 2, 50);
        flushed();
        int v = look();
        EXPECT(v == c[i].want, "%s: the game finds %d, not %d", c[i].what, v, c[i].want);
        EXPECT(look() == c[i].want, "%s: a start later it finds another save", c[i].what);
    }
    // The finished save that is the committed one already (its folder could not be deleted), and an older one beside it.
    blank();
    put_save(SAVE, 3, 100), put_save("save-tx/ready-0000000002", 3, 100), put_save("save-tx/ready-0000000001", 2, 101);
    flushed();
    run(note_ready2, NULL, 0);
    int v = look();
    EXPECT(v == 3, "a finished save that is the committed one, and an older one: the game finds %d, not 3", v);
    printf("leftovers: %d kinds of an older version's\n", n + 1);
}

// The save in save/<uid> itself, whatever waits beside it.
static int in_save(const Disk *d) {
    for (int i = 0; i < ENTS; i++)
        if (d->e[i].kind == PLAT_FS_FILE && !strcmp(d->e[i].path, SAVE "/a.sav")) return d->i[d->e[i].ino].data[0];
    return 0;
}

// A save that failed is at the next start the newest save where it is, a program holds a file in it; the save made on it
// fails too. Each start ends anywhere.
static void chain_session(void *arg) {
    game_start();
    K->found = game_read();
    W->capacity = used() + 2;   // room for a note, not for a copy
    game_save(*(int *)arg);
    pass(10000);
    plat_exit(9);
}
static void chain(void) {
    int n = 0;
    for (int kind = HOLD_READ; kind <= HOLD_KEEP; kind++) {
        blank(), saves(1, 1);
        for (int g = 2; g <= 4; g++) {
            run(chain_session, &g, 0);
            EXPECT(K->found == g - 1 && !W->fatal, "failed saves on each other: the start before save %d finds %d", g, K->found);
            W->capacity = 1 << 20, W->ns += 60000000000ull;
            W->hold[0] = (Hold){.prefix = "save-tx/work", .kind = kind, .until = UINT64_MAX};
        }
        K->base = W->now;
        for (int held = 0; held < 2; held++)
            for (uint64_t k = 1;; k++, n++) {   // the next start ends before any operation, then one that does not
                W->now = K->base, flushed(), W->capacity = 1 << 20;
                if (!held) unplug_all();
                else W->hold[0] = (Hold){.prefix = "save-tx/work", .kind = kind, .until = UINT64_MAX};
                int more = run(start_and_read, NULL, k);
                int v = look();
                EXPECT(v == 4, "failed saves on each other, still held %d, a start ended before operation %llu: save %d, not 4",
                       held, (unsigned long long)k, v);
                unplug_all();
                EXPECT((v = look()) == 4, "and let go: save %d", v);
                if (!more) break;
            }
    }
    printf("chain: %d ends of a start with two saves that failed on each other\n", n);
}

// 7. Anything after anything: seeds of random sessions, with threads switched at random operations.
static void random_session(void *arg) {
    int *g = arg;
    game_start();
    int v = game_read();
    if (v < 0) printf("  the game finds a mix\n"), K->bad++;
    K->found = v;
    int saves = (int)(rnd() % 4);
    for (int i = 0; i < saves; i++) {
        if (rnd() % 5 == 0) W->capacity = used() + (int64_t)(rnd() % 160);
        game_save(++*g);
        if (rnd() % 3 == 0) pass(rnd() % 9000);
        if (rnd() % 4 == 0) W->capacity = 1 << 20;
    }
    if (rnd() % 2) fs_save_flush(), W->closed = 1;
    else if (rnd() % 2) pass(rnd() % 20000);
}
static void randoms(int seeds) {
    int sessions = 0, ended = 0, lost = 0;
    for (int seed = getenv("SAVE_MODEL_SEED") ? atoi(getenv("SAVE_MODEL_SEED")) : 1; seed <= seeds; seed++) {
        blank();
        int g = 0, low = 0, ncopies = 0, unseen = 0;   // unseen: a copy was put back and no start got through since; a
                                                       // copy of that says nothing any more about what was when
        for (int s = 0; s < 14; s++) {
            W->rnd = (unsigned)(seed * 7919 + s * 104729) | 1;
            static const char *const where[] = {"save/", "save-tx/ready-", "save-tx/new", "save-tx/work", "save-tx/old", "save-backup/"};
            unplug_all();
            for (int h = 0; h < 2; h++)
                if (rnd() % 3 == 0) {
                    W->hold[h] = (Hold){.kind = 1 + (int)(rnd() % 2), .from = W->ns + rnd() % 2000 * 1000000ull};
                    W->hold[h].until = W->hold[h].from + (rnd() % 4 ? rnd() % 4000 * 1000000ull : 40000000000ull);
                    strcpy(W->hold[h].prefix, where[rnd() % 6]);
                }
            W->told = 0, W->ok_gen = low;
            uint64_t die_at = rnd() % 2 ? 1 + rnd() % (rnd() % 2 ? 1500 : 250) : 0;
            int cut = rnd() % 3 == 0;
            K->found = -9;
            int first = g;
            run(random_session, &g, die_at);
            int closed = W->closed;
            sessions++;
            ended += W->dead;
            EXPECT(!W->fatal, "seed %d session %d: the game ends: %s", seed, s, W->fatal_text);
            if (K->found != -9) unseen = 0;
            if (K->found != -9) EXPECT(K->found >= low, "seed %d session %d: the start finds %d, %d was on the disk", seed, s, K->found, low);
            if (W->ok_gen > low) low = W->ok_gen;
            else if (K->found > low) low = K->found;
            if (cut && W->dead) power_cut((int)(rnd() % (unsigned)W->nsnap));
            else if (cut) power_cut(W->nsnap - 1);
            W->capacity = 1 << 20;
            W->ns += (uint64_t)(20 + rnd() % 600) * 1000000000ull;
            unplug_all();
            W->rnd = 0;
            K->before = W->now;
            int v = look();
            EXPECT(v >= low && v <= g, "seed %d session %d: the next start finds %d, %d was on the disk", seed, s, v, low);
            EXPECT(v == g || W->told || !closed || g == first, "seed %d session %d: closed after save %d, the next start finds %d and "
                   "the player was not told", seed, s, g, v);
            lost += v < g;
            W->now = K->before, flushed();
            W->rnd = (unsigned)(seed * 31337 + s * 271) | 1;
            if (rnd() % 4 == 0 && !unseen) K->copies[ncopies % 4] = W->now, K->copy_gen[ncopies++ % 4] = v;
            else if (rnd() % 6 == 0 && ncopies) {
                unseen = 1;
                int k = (int)(rnd() % (unsigned)(ncopies < 4 ? ncopies : 4));
                K->copy = K->copies[k];
                // what waits and cannot be deleted stays the newest save when the copy has the save it was made after, or
                // nothing in save/<uid> (its first save waited too, or there was none)
                int refuses = rnd() % 2, of = in_save(&K->copy), same = refuses && of == in_save(&W->now);
                put_back(1, refuses ? "save-tx/ready-" : "");
                W->rnd = 0;
                K->before = W->now;
                int was = v;
                v = look();
                if (W->says && v != K->copy_gen[k]) {   // the disk before this start
                    for (int i = 0; i < ENTS; i++)
                        if (K->before.e[i].kind != PLAT_FS_MISSING)
                            printf("    %s%s: %d, %d bytes\n", K->before.e[i].path, K->before.e[i].kind == PLAT_FS_DIR ? "/" : "",
                                   K->before.e[i].kind == PLAT_FS_DIR ? 0 : K->before.i[K->before.e[i].ino].data[0],
                                   K->before.e[i].kind == PLAT_FS_DIR ? 0 : K->before.i[K->before.e[i].ino].size);
                }
                EXPECT(v == K->copy_gen[k] || (same && v == was) || (refuses && !of && v > 0 && v <= g),
                       "seed %d session %d: save %d was put back, the next start finds %d", seed, s, K->copy_gen[k], v);
                W->now = K->before, flushed();
                low = v;
            } else low = v > low ? v : low;
            W->ns += 30000000000ull;
        }
        W->rnd = 0;
    }
    printf("random: %d sessions of %d profiles, %d ended by a kill, a crash or a power cut, %d before their last save was on the "
           "disk\n", sessions, seeds, ended, lost);
}

int main(int argc, char **argv) {
    const char *what = argc > 1 ? argv[1] : "all";
    int seeds = argc > 2 ? atoi(argv[2]) : 60;
    setvbuf(stdout, NULL, _IONBF, 0);
    arena = malloc(ARENA);
    W = calloc(1, sizeof *W);
    K = calloc(1, sizeof *K);
    W->says = getenv("SAVE_MODEL_SAYS") != NULL;
#ifdef _WIN32
    W->t[0].fiber = ConvertThreadToFiber(NULL);
#else
    W->t[0].fiber = W;
#endif
    variables_back(1);
#define SCENARIO(name, call) if (!strcmp(what, "all") || !strcmp(what, name)) call
    SCENARIO("ends", every_end());
    SCENARIO("holds", holds());
    SCENARIO("full", full());
    SCENARIO("full", refused());
    SCENARIO("torn", torn(seeds));
    SCENARIO("chain", chain());
    SCENARIO("copies", restores());
    SCENARIO("closing", closing(seeds));
    SCENARIO("leftovers", leftovers());
    SCENARIO("random", randoms(seeds));
    printf("%d checks, %d wrong\n", K->checks, K->bad);
    return K->bad || !K->checks;
}
