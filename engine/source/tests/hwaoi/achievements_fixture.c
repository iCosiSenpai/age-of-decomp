// runtime/achievements.c on a game's memory made here, for test_achievements.py. Commands on stdin, a line each:
//   time <60ths> | stat <n> <value> | mission <id> <state> | quest <n> <state> | aside <n> <state> | level <who> <level>
//   look <ms since the last look> | pump | class <kind> (the kind's object is of another class) | count <what>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include "platform/platform.h"
#define plat_thread_spawn(fn, arg, name, stack) ((void)(fn), (void)(arg), 1)
#include "../../runtime/achievements.c"
#undef plat_thread_spawn

static RtLoaded game = {.name = "main"};
const RtLoaded *ldr_module(int i) { return i ? NULL : &game; }
int cfg_int(const char *name) { const char *v = getenv(name); return v ? atoi(v) : 0; }
void rt_log(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    vprintf(fmt, a);
    va_end(a);
    putchar('\n');
}

static uint64_t at(const void *p) { return (uint64_t)(uintptr_t)p; }
static uint8_t *kinds[RECORDS + 1];   // the records of each kind, one after another
static uint64_t *objects[RECORDS + 1];
static void kind(uint64_t *list, unsigned k, unsigned n, unsigned size) {
    uint64_t *object = objects[k] = calloc(8, 8), *inner = calloc(1, 8), *array = calloc(2, 8), *each = calloc(n, 8);
    kinds[k] = calloc(n, size);
    for (unsigned i = 0; i < n; i++) each[i] = at(kinds[k] + i * size);
    array[0] = at(each), array[1] = n, *inner = at(array);
    object[0] = game.base + KIND_CLASS(k), object[2] = at(inner);
    list[k] = at(object);
}

int main(void) {
    uint64_t *root = calloc(1, 8), *list = calloc(RECORDS + 7, 8);
    uint8_t *image = calloc(1, GAME_ROOT + 16), *big = calloc(1, GAME_KINDS + 16);
    char l[128], what[16];
    unsigned a, b;
    uint64_t now = 1000000;
    game.base = at(image);
    *root = at(big);
    *(uint64_t *)(image + GAME_ROOT) = at(root);
    ((uint64_t *)(big + GAME_KINDS))[0] = at(list);
    ((uint64_t *)(big + GAME_KINDS))[1] = RECORDS + 7;
    kind(list, TIME, 1, 64), kind(list, PLAYER, 1, 0x2000), kind(list, CHARACTERS, PEOPLE, 0x70), kind(list, ASIDES, ASIDE_COUNT, 0x20);
    kind(list, QUESTS, 1, 1024), kind(list, RECORDS, 1, 1024);
    memset(kinds[PLAYER] + 0x1076, 1, MISSIONS);
    memset(kinds[QUESTS], 1, QUEST_COUNT);
    achievements_start();
    while (fgets(l, sizeof l, stdin)) {
        a = b = 0;
        sscanf(l, "%15s %u %u", what, &a, &b);
        if (!strcmp(what, "time")) memcpy(kinds[TIME], &a, 4);
        else if (!strcmp(what, "stat")) memcpy(kinds[RECORDS] + 0xc8 + 4 * a, &b, 4);
        else if (!strcmp(what, "mission")) kinds[PLAYER][0x1076 + a - 1] = (uint8_t)b;
        else if (!strcmp(what, "quest")) kinds[QUESTS][a] = (uint8_t)b;
        else if (!strcmp(what, "aside")) kinds[ASIDES][a * 0x20 + 0x1e] = (uint8_t)b;
        else if (!strcmp(what, "level")) kinds[CHARACTERS][a * 0x70 + 0x4c] = (uint8_t)b;
        else if (!strcmp(what, "class")) objects[a][0] ^= 0x100;
        else if (!strcmp(what, "look")) {
            Progress p;
            now += a;
            puts(progress_read(game.base, &p) ? "read" : "not read");
            if (progress_read(game.base, &p)) look(&p, now);
        } else if (!strcmp(what, "pump")) again_at = 0, channel_pump();
        printf(". %s", l);
        fflush(stdout);
    }
    return 0;
}
