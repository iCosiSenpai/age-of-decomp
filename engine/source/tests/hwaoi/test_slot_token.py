#!/usr/bin/env python3
"""vk_texture_slot_token without the texture lock (vk_texture.c), with a thread that registers slots meanwhile.

The replay keeps what a texture handle resolved to under its slot's token and asks for the token again whenever anything
changed. It reads the token without the lock, so the shipped code runs here against a thread that registers, retires and
changes slots under the lock: once a registration has returned, no token read afterwards may be one from before it, and a
token never names another texture. Slots that hold the same texture share its token: what a lookup of one slot gave
is kept for all of them, and must be about that texture also when the slot got another one during the lookup. The same with the counters the replay compares first (vk_texture_slots_gen): who saw the new
counter must not get the old token. The functions are taken from the runtime's sources as they are.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import aod_toolchain

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS


def function(text: str, start: str) -> str:
    begin = text.index("\n" + start) + 1
    return text[begin:text.index("\n}\n", begin) + 3]


def typedef(text: str, name: str) -> str:
    end = text.index("} " + name + ";") + len("} " + name + ";")
    return text[text.rindex("\ntypedef struct", 0, end) + 1:end]


PRELUDE = r"""
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nvn_hmap.h"
#define NVN_DESCRIPTOR_BYTES 32
#define AGEN_N 4096
#define SLOTS 64
#define READS 6000000
typedef struct { uint64_t addr; uint32_t count, pad; } dpool_ref;
typedef struct { uint64_t storage, offset; } VkDescKey;
typedef struct { void *mem; uint64_t serial; } tex_t;
typedef struct { uint64_t v; } view_t;
typedef struct { tex_t t; view_t v; uint8_t used, has_view; } TexSlot;
typedef struct { int used; } SampSlot;
enum { DESC_TEXTURE = 1, DESC_SAMPLER };
void rt_fatal(const char *f, ...) { va_list a; va_start(a, f); vfprintf(stderr, f, a); va_end(a); exit(2); }
static pthread_mutex_t m; static uint64_t locks;   // recursive, as tex_lock
static void lock(void) { pthread_mutex_lock(&m); __atomic_add_fetch(&locks, 1, __ATOMIC_RELAXED); }
static void unlock(void) { pthread_mutex_unlock(&m); }
static uint64_t pool_gen = 1;
uint64_t vk_mem_pool_gen(void) { return __atomic_load_n(&pool_gen, __ATOMIC_ACQUIRE); }
int vk_mem_descriptor_key(uint64_t addr, uint64_t size, VkDescKey *out) { (void)size; *out = (VkDescKey){0, addr}; return 1; }
static nvn_hmap descriptors = {.klen = sizeof(VkDescKey)};
static uint32_t tex_gen = 1, slots_gen = 1, samp_gen = 1, reg_serial, agen[AGEN_N];
"""

MAIN = r"""
static const dpool_ref pool = {0x10000, SLOTS, 0};
// Per slot: how often what it resolves to changed; ver under the lock, told once the change has returned.
static uint64_t ver[SLOTS], told[SLOTS];
static volatile int stop;
static void *mem_of(int id) { return (void *)(uintptr_t)(0x1000000 + 0x10000 * id); }
static void log_limited(volatile int32_t *n, const char *f, ...) { (void)n; (void)f; }
void vk_texture_register(const dpool_ref *pool, int id, const tex_t *t, const view_t *v);
// Every registration is of a texture made anew (serial), as a finalized and initialized one is.
static void reg(int id) {
    static uint64_t made;
    tex_t t = {mem_of(id), ++made};
    lock(); ver[id]++; vk_texture_register(&pool, id, &t, NULL); unlock();
}
static void retire(int id) {   // vk_texture_descriptors_retire for one slot
    lock();
    VkDescKey key = {0, pool.addr + 32u * (unsigned)id};
    DescSlot *d = nvn_hm_del(&descriptors, &key);
    ver[id]++;
    __atomic_store_n(&d->names, 0, __ATOMIC_RELEASE);
    name_drop(d->u.tex);
    d->kind = 0, d->u.spare = spare_slots, spare_slots = d;
    __atomic_store_n(&slots_retired, slots_retired + 1, __ATOMIC_RELEASE), slots_gen_bump(), samp_gen++;
    unlock();
}
static void image_changed(int id) { lock(); ver[id]++; tex_gen_bump((uintptr_t)mem_of(id)); unlock(); }
static void tell(int id) { __atomic_store_n(&told[id], ver[id], __ATOMIC_RELEASE); }
static void *writer(void *arg) {
    (void)arg;
    uint32_t r = 1;
    for (uint64_t n = 0; !stop; n++) {
        r = r * 1664525u + 1013904223u;
        int id = (int)(r >> 16) % SLOTS, other = (id + 1) % SLOTS;
        if (n % 64 == 63) retire(id), retire(other), reg(id), reg(other), tell(other);   // each takes the other's old slot
        else if (n % 3 == 0) image_changed(id);
        else reg(id);
        tell(id);
        if (n % 1024 == 0) __atomic_add_fetch(&pool_gen, 1, __ATOMIC_RELEASE);
        for (volatile int k = (int)(r & 255); k > 0; k--) ;
    }
    return NULL;
}
// The second part: eight textures in 64 slots, and the shipped type_kept (vk_exec_draw.c), whose "type" is here the number of the
// texture that the slot holds during the lookup. truth: the texture each name's serial stands for.
static uint8_t truth[1 << 20];
static void hold(int id, int texture) {
    tex_t t = {mem_of(texture), (uint64_t)texture + 1};
    lock();
    vk_texture_register(&pool, id, &t, NULL);
    DescSlot *d = descriptor_slot(&pool, id, 1u << 20, 0);
    __atomic_store_n(&truth[(d->names >> 32) % sizeof truth], (uint8_t)(texture + 1), __ATOMIC_RELEASE);
    unlock();
}
static void *shuffler(void *arg) {
    (void)arg;
    uint32_t r = 3;
    while (!stop) {
        r = r * 1664525u + 1013904223u;
        hold((int)(r >> 16) % SLOTS, (int)(r >> 24) % 8);
        for (volatile int k = (int)(r & 31); k > 0; k--) ;
    }
    return NULL;
}
void vk_texture_lock(void) { for (volatile int k = 0; k < 60; k++) ; lock(); }   // room for a registration between token and lookup
void vk_texture_unlock(void) { unlock(); }
static uint8_t type_of_handle(const VkExec *ex, uint64_t h) {
    DescSlot *d = descriptor_slot(&ex->tex_pool, (int)(h & 0xfffff), 1u << 20, 0);
    return (uint8_t)(d->u.tex->s.t.serial);
}
static int kept_types(void) {
    VkExec ex = {pool};
    stop = 0;
    for (int i = 0; i < SLOTS; i++) hold(i, i % 8);
    pthread_t w; pthread_create(&w, NULL, shuffler, NULL);
    uint64_t asked = 0, bad = 0;
    uint32_t r = 11;
    for (; asked < READS / 4; asked++) {
        r = r * 1664525u + 1013904223u;
        int id = (int)(r >> 16) % SLOTS, locked = 0;
        if (asked % 64 == 0) memset(TT, 0, sizeof TT);       // evicted now and then, as in a battle
        (void)type_kept(&ex, (uint64_t)id | 1u << 20, &locked);
        if (locked) vk_texture_unlock();
        if (asked % 64 == 63) for (int k = 0; k < TT_N; k++)
            if (TT[k].tok && TT[k].has_type && TT[k].type != truth[(TT[k].tok >> 32) % sizeof truth]) bad++;
    }
    stop = 1; pthread_join(w, NULL);
    printf("%llu types asked for, %llu kept for another texture\n", (unsigned long long)asked, (unsigned long long)bad);
    return bad != 0;
}
int main(void) {
    pthread_mutexattr_t a; pthread_mutexattr_init(&a); pthread_mutexattr_settype(&a, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&m, &a);
    for (int i = 0; i < SLOTS; i++) reg(i), tell(i);
    uint64_t good = 0, bad = 0;
    // Alone: the same token again, without the lock.
    uint64_t t0 = vk_texture_slot_token(&pool, 5), l0 = locks;
    for (int i = 0; i < 1000; i++) bad += vk_texture_slot_token(&pool, 5) != t0;
    if (bad || locks != l0 || !t0) { printf("alone: %llu differ, %llu locks\n", (unsigned long long)bad, (unsigned long long)(locks - l0)); return 1; }
    pthread_t w; pthread_create(&w, NULL, writer, NULL);
    struct { uint64_t tok, ver; uint32_t gen; } kept[SLOTS] = {0};
    uint32_t r = 7;
    for (uint64_t reads = 0; reads < READS; reads++) {
        r = r * 1664525u + 1013904223u;
        int id = (int)(r >> 16) % SLOTS;
        uint64_t had = __atomic_load_n(&told[id], __ATOMIC_ACQUIRE);   // the changes that ended before this look
        uint32_t gen = vk_texture_slots_gen();
        int still = kept[id].tok && kept[id].gen == gen;               // slot_still (vk_exec_draw.c)
        if (!still && kept[id].tok && vk_texture_slot_token(&pool, id) == kept[id].tok) still = 1, kept[id].gen = gen;
        if (still) {
            good++;
            if (kept[id].ver < had) bad++;   // what was kept is from before a change that had ended
            continue;
        }
        kept[id].tok = vk_texture_slot_token(&pool, id), kept[id].gen = gen;   // before the lookup, as every caller
        lock(); kept[id].ver = ver[id]; unlock();
    }
    stop = 1; pthread_join(w, NULL);
    printf("%llu kept lookups used again, %llu of them wrong\n", (unsigned long long)good, (unsigned long long)bad);
    return bad != 0 || kept_types();
}
"""


def source() -> str:
    text = (ROOT / "runtime/vk_texture.c").read_text(encoding="utf-8")
    parts = [PRELUDE, typedef(text, "NameKey"), typedef(text, "TexName"), typedef(text, "DescSlot"), typedef(text, "NearSlot"), typedef(text, "NearPool")]
    for name in ("static NearPool near_pool[2]", "static NearPool token_pool", "static uint32_t slots_retired",
                 "static DescSlot *spare_slots", "static nvn_hmap names", "static TexName *spare_names"):
        begin = text.index("\n" + name) + 1
        parts.append(text[begin:text.index(";", begin) + 1])
    for name in ("static uint32_t agen_idx(", "static void slots_gen_bump("):   # one line each
        begin = text.index("\n" + name) + 1
        parts.append(text[begin:text.index("\n", begin)])
    parts += [function(text, name) for name in (
        "static void tex_gen_bump(", "static int descriptor_key(", "static DescSlot *near_find(", "static void near_keep(",
        "static DescSlot *descriptor_slot(", "static uint32_t new_serial(",
        "static TexName *name_of(", "static void name_drop(", 
        "static void descriptor_registered(")]
    parts.append("uint32_t vk_texture_slots_gen(void) { return __atomic_load_n(&slots_gen, __ATOMIC_ACQUIRE); }")
    parts.append(function(text, "uint64_t vk_texture_slot_token("))
    draw = (ROOT / "runtime/vk_exec_draw.c").read_text(encoding="utf-8")
    begin = draw.index("#define TT_N ")
    end = "static TokenEnt TT[TT_N];\n"
    parts += ["typedef struct { dpool_ref tex_pool; } VkExec;\ntypedef struct { int none; } SubRange;",
              "static struct { unsigned ac_miss; } BS;\nstatic uint64_t descriptor_serial = 1;",
              "static int shader_memo_on(void) { return 1; }\nvoid vk_texture_lock(void);\nvoid vk_texture_unlock(void);",
              "static uint8_t type_of_handle(const VkExec *ex, uint64_t h);",
              function(draw, "static uint64_t token_of("), draw[begin:draw.index(end, begin) + len(end)]]
    parts += [function(draw, name) for name in ("static uint32_t token_hash(", "static TokenEnt *token_ent(", "static uint8_t type_kept(")]
    return "\n".join(parts) + MAIN + function(text, "void vk_texture_register(")


class SlotToken(unittest.TestCase):
    def test_token_read_without_the_lock(self):
        if not (shutil.which(str(CC)) or Path(str(CC)).is_file()):
            self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "token.c", Path(tmp) / ("token.exe" if os.name == "nt" else "token")
            src.write_text(source(), encoding="utf-8")
            built = subprocess.run([str(CC), "-std=gnu11", "-O2", "-Wall", "-Wno-unused", "-pthread", "-static" if os.name == "nt"
                                    else "-pthread", "-I", str(ROOT / "runtime"), str(src), "-o", str(exe)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=300)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertRegex(ran.stdout, r"[1-9]\d* kept lookups used again, 0 of them wrong")
            self.assertRegex(ran.stdout, r"[1-9]\d* types asked for, 0 kept for another texture")


if __name__ == "__main__":
    unittest.main()
