// Achievements (Age of Decomp, GitHub #196): tells RecompLauncher what the player has done, and it does the rest: the
// pop-up, the account, the points. The launcher hands over the events of the list in recomplauncher.json
// (packaging/achievements.json) in HWAOI_ACHIEVEMENTS, so a list can grow without building the game again.
//
// An event is a counter and how far it has to get: "story:28" is the story mission 28 finished, "kos:10000" ten thousand
// enemies defeated. The counters are the game's own, the ones of its Records page, its missions, quests and characters:
// nothing is patched and nothing is counted here. Once a second a thread of this file's reads them from the game's memory.
//
// The channel is RecompLauncher's (docs/SPEC.md of elripalda/RecompAchievements, which lets a game speak it with code of
// its own): a pipe or socket named in RL_SESSION, a JSON object a line. RL_ACH_TEST=1 works without it: the events are only
// written to the log, as they are in every case.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "achievements.h"
#include "cfg.h"
#include "host.h"
#include "platform/platform.h"

// ==== the game's memory, build 659cb288 (1.0.3). main+284e590 leads to the game's one big object; at +0x2036320 it has the
// list of everything a save holds, one object a kind. An object starts with the address of its class, which is how each is
// known to be the right one, and at +0x10 leads to the array of its records.
#define GAME_ROOT 0x284e590u
#define GAME_KINDS 0x2036320u
enum { TIME = 1, PLAYER = 3, CHARACTERS = 4, ASIDES = 5, QUESTS = 13, RECORDS = 50 };   // kinds
#define KIND_CLASS(k) ((k) < 50 ? 0x27bf0b8u + 0x100u * (k) : 0x27c22b8u)

#define MISSIONS 700       // PLAYER +0x1076: a byte a mission: 1 not there yet, 2 open, 3 finished
#define STORY 31           // the first ones are the story's, the challenges come after 100
#define QUEST_COUNT 601    // QUESTS +0: the same for the quests of the map
#define ASIDE_COUNT 351    // ASIDES +0x1e of each: 4 finished
#define PEOPLE 41          // CHARACTERS +0x4c of each: the level, 0 for one who has not joined
#define STATS 45           // RECORDS +0xc8: the numbers of the Records page

// The Records page in its order. A name never changes: lists are made with it.
static const char *const stat_names[STATS] = {
    "kos", NULL, "distance", "special_attacks", "weak_points", "changes", "orders", "interrupts", "dodges", "guards",
    "switch_attacks", "fuse_attacks", "sync_strikes", "chains", "bombs", "ignited", "frozen", "shocked", "rocket_distance",
    "repelled", "cannon_shots", "sludge", "balloons", "beam_kos", "water_frozen", "water_shocked", "outposts", "grass",
    NULL, "trees", "chests", "rations", NULL, "rupees_earned", "rupees_spent", "poes", "enhancements", "arts", "camps",
    "camp_materials", "trades", "timed_missions", "boulders", "capsules", "rockets",
};

typedef struct {
    uint32_t time;              // played, in 60ths of a second
    uint32_t stats[STATS];
    uint8_t missions[MISSIONS], quests[QUEST_COUNT], asides[ASIDE_COUNT], levels[PEOPLE];
} Progress;

static int get(uint64_t at, void *to, size_t n) { return at >= 0x10000 && !(at & 3) && plat_mem_read(at, to, n); }

// The records of a kind: their count, and the address of their addresses.
static uint64_t records_of(uint64_t base, uint64_t kinds, unsigned kind, uint64_t *count) {
    uint64_t object, head[3], inner, list[2];
    if (!get(kinds + 8 * kind, &object, 8) || !get(object, head, sizeof head) || head[0] != base + KIND_CLASS(kind)) return 0;
    if (!get(head[2], &inner, 8) || !get(inner, list, sizeof list)) return 0;
    *count = list[1];
    return list[0];
}

static int record(uint64_t base, uint64_t kinds, unsigned kind, unsigned at, void *out, size_t n) {
    uint64_t count, list = records_of(base, kinds, kind, &count), one;
    return list && count && get(list, &one, 8) && get(one + at, out, n);
}

static int bytes(uint64_t base, uint64_t kinds, unsigned kind, unsigned n, unsigned at, uint8_t *out) {
    uint64_t count, list = records_of(base, kinds, kind, &count), one[ASIDE_COUNT];
    if (!list || count != n || !get(list, one, 8 * n)) return 0;
    for (unsigned i = 0; i < n; i++) {
        uint32_t word;
        if (!get(one[i] + (at & ~3u), &word, 4)) return 0;
        out[i] = (uint8_t)(word >> 8 * (at & 3));
    }
    return 1;
}

static int progress_read(uint64_t base, Progress *p) {
    uint64_t root, big, kinds[2];
    uint8_t missions[MISSIONS + 2];   // from a multiple of four
    if (!get(base + GAME_ROOT, &root, 8) || !get(root, &big, 8) || !get(big + GAME_KINDS, kinds, sizeof kinds)) return 0;
    if (kinds[1] <= RECORDS || !record(base, kinds[0], TIME, 0, &p->time, 4) ||
        !record(base, kinds[0], RECORDS, 0xc8, p->stats, sizeof p->stats) ||
        !record(base, kinds[0], PLAYER, 0x1074, missions, sizeof missions) ||
        !record(base, kinds[0], QUESTS, 0, p->quests, sizeof p->quests) ||
        !bytes(base, kinds[0], ASIDES, ASIDE_COUNT, 0x1e, p->asides) ||
        !bytes(base, kinds[0], CHARACTERS, PEOPLE, 0x4c, p->levels)) return 0;
    memcpy(p->missions, missions + 2, MISSIONS);
    return 1;
}

// ==== the events
enum { E_STORY = STATS, E_CHALLENGE, E_STORIES, E_CHALLENGES, E_QUESTS, E_ASIDES, E_ALLIES, E_LEVEL, E_ALLIES_AT, E_HOURS };
static const struct { const char *name; int what; } others[] = {
    {"story", E_STORY},           // this story mission finished, 1 to 31
    {"challenge", E_CHALLENGE},   // this challenge finished, by the game's number, 101 to 700
    {"stories", E_STORIES},       // so many story missions, challenges, quests of the map, aside quests
    {"challenges", E_CHALLENGES}, {"quests", E_QUESTS}, {"asides", E_ASIDES},
    {"allies", E_ALLIES},         // characters who have joined; "allies.50": who have and are at level 50 or more
    {"level", E_LEVEL},           // the highest level
    {"hours", E_HOURS},
};

typedef struct { char name[48]; int what; uint32_t level, want; uint8_t sent, met; } Event;
#define EVENTS 300   // the most a list can have
static Event events[EVENTS];
static int event_count;

static int event_read(const char *s, size_t n, Event *e) {
    char *colon, *dot, *end;
    if (!n || n >= sizeof e->name) return 0;
    *e = (Event){.what = -1};
    memcpy(e->name, s, n);
    char word[sizeof e->name];
    memcpy(word, e->name, sizeof word);
    if (!(colon = strchr(word, ':')) || colon[1] < '0' || colon[1] > '9') return 0;
    *colon = 0;
    e->want = (uint32_t)strtoul(colon + 1, &end, 10);
    if (*end || !e->want) return 0;
    if ((dot = strchr(word, '.'))) {
        *dot = 0;
        e->level = (uint32_t)strtoul(dot + 1, &end, 10);
        if (*end || !e->level || strcmp(word, "allies")) return 0;
        e->what = E_ALLIES_AT;
        return 1;
    }
    for (int i = 0; i < STATS; i++) if (stat_names[i] && !strcmp(word, stat_names[i])) e->what = i;
    for (size_t i = 0; i < sizeof others / sizeof *others; i++) if (!strcmp(word, others[i].name)) e->what = others[i].what;
    if (e->what == E_STORY && e->want > STORY) return 0;
    if (e->what == E_CHALLENGE && (e->want <= 100 || e->want > MISSIONS)) return 0;
    return e->what >= 0;
}

static uint32_t count_of(const uint8_t *b, unsigned n, uint8_t least, uint8_t most) {
    uint32_t c = 0;
    for (unsigned i = 0; i < n; i++) c += b[i] >= least && b[i] <= most;
    return c;
}

static int event_met(const Event *e, const Progress *p) {
    uint32_t have = 0;
    switch (e->what) {
    case E_STORY: case E_CHALLENGE: return p->missions[e->want - 1] == 3;
    case E_STORIES: have = count_of(p->missions, STORY, 3, 3); break;
    case E_CHALLENGES: have = count_of(p->missions + 100, MISSIONS - 100, 3, 3); break;
    case E_QUESTS: have = count_of(p->quests, QUEST_COUNT, 3, 3); break;
    case E_ASIDES: have = count_of(p->asides, ASIDE_COUNT, 4, 4); break;
    case E_ALLIES: have = count_of(p->levels, PEOPLE, 1, 255); break;
    case E_ALLIES_AT: have = e->level > 255 ? 0 : count_of(p->levels, PEOPLE, (uint8_t)e->level, 255); break;
    case E_LEVEL: for (int i = 0; i < PEOPLE; i++) if (p->levels[i] > have) have = p->levels[i]; break;
    case E_HOURS: have = p->time / (60 * 3600); break;
    default: have = p->stats[e->what];
    }
    return have >= e->want;
}

// ==== the channel: what waits to be sent, whole lines. A line cut off when the connection breaks goes again whole.
static char out[48 << 10], in[4096];
static size_t out_n, out_done;   // out_done: bytes of the first line already sent
static PlatPipe *channel;
static const char *session;
static uint64_t again_at;

static void line(const char *text) {
    size_t n = strlen(text);
    if (!session || out_n + n + 1 > sizeof out) return;
    memcpy(out + out_n, text, n);
    out[out_n + n] = '\n';
    out_n += n + 1;
}

static void channel_pump(void) {
    if (!session) return;
    if (!channel) {
        static int told;
        static const char hello[] = "{\"t\":\"hello\",\"sdk\":1,\"console\":\"\",\"memory\":false,\"game\":\"age-of-decomp\"}\n";
        if (plat_now_ms() < again_at) return;
        again_at = plat_now_ms() + 2000;
        if (!(channel = plat_pipe_open(session))) return;
        if (!told++) rt_log("achievements: connected to RecompLauncher");
        out_done = 0;
        if (out_n + sizeof hello - 1 <= sizeof out) {   // before everything that waits
            memmove(out + sizeof hello - 1, out, out_n);
            memcpy(out, hello, sizeof hello - 1);
            out_n += sizeof hello - 1;
        }
    }
    int r;
    while ((r = plat_pipe_read(channel, in, sizeof in)) > 0) {}   // the list and "quiet": nothing of it is needed here
    while (r >= 0 && out_n) {
        const char *end = memchr(out, '\n', out_n);
        size_t n = (size_t)(end - out) + 1;
        long w = plat_pipe_write(channel, out + out_done, n - out_done);
        if (w < 0) { r = -1; break; }
        if ((out_done += (size_t)w) < n) return;   // RecompLauncher has not read it yet: the rest next time
        memmove(out, out + n, out_n -= n);
        out_done = 0;
    }
    if (r >= 0) return;
    plat_pipe_close(channel);
    channel = NULL;
    out_done = 0;
}

static void event_send(Event *e, uint32_t time, int earlier) {
    char text[128];
    e->sent = 1;
    snprintf(text, sizeof text, "{\"t\":\"event\",\"name\":\"%s\",\"frame\":%u%s}", e->name, time, earlier ? ",\"earlier\":true" : "");
    line(text);
    if (!earlier) rt_log("achievements: %s", e->name);
}

// ==== once a second
// A save that is loaded brings what its player did before: RecompLauncher keeps that apart ("earlier") from what is done
// now. The time played tells them apart: it runs with the clock while the game is played and stands still otherwise, so a
// step that is longer, or back, is another save. The save's parts do not arrive in one instant: an event waits for the
// next look before it counts as done now, and the looks after a load count as the load.
static void look(const Progress *p, uint64_t now_ms) {
    static int known, settling;
    static uint32_t last;
    static uint64_t last_ms;
    uint64_t most = (uint64_t)last + (now_ms - last_ms) * 60 / 1000 * 2 + 300;
    int loaded = known ? p->time < last || p->time > most : p->time > 300;
    if (loaded) {
        int n = 0;
        char text[64];
        snprintf(text, sizeof text, "{\"t\":\"save_loaded\",\"frame\":%u}", p->time);
        line(text);
        for (int i = 0; i < event_count; i++) events[i].sent = events[i].met = 0;
        for (int i = 0; i < event_count; i++) n += event_met(&events[i], p);
        rt_log("achievements: a save was loaded, %d of the list's %d done in it", n, event_count);
        settling = 3;
    }
    for (int i = 0; i < event_count; i++) {
        Event *e = &events[i];
        if (e->sent) continue;
        int met = event_met(e, p);
        if (met && (settling || e->met)) event_send(e, p->time, settling > 0);
        e->met = (uint8_t)met;
    }
    if (settling) settling--;
    known = 1;
    last = p->time;
    last_ms = now_ms;
}

static void worker(void *arg) {
    static Progress p;
    uint64_t base = (uint64_t)(uintptr_t)arg;
    int seen = 0;
    for (;;) {
        plat_sleep_ms(1000);
        if (progress_read(base, &p)) {
            if (!seen++) rt_log("achievements: the game's records are read");
            look(&p, plat_now_ms());
        }
        channel_pump();
    }
}

void achievements_start(void) {
    const char *list = getenv("HWAOI_ACHIEVEMENTS"), *test = getenv("RL_ACH_TEST");
    session = getenv("RL_SESSION");
    if (session && !*session) session = NULL;
    if (!list || !*list || (!session && !(test && *test))) return;
    for (const char *s = list; *s;) {
        size_t n = strcspn(s, ",");
        if (event_count < EVENTS && event_read(s, n, &events[event_count])) event_count++;
        else rt_log("achievements: %.*s is not an event this game knows", (int)n, s);
        s += n + (s[n] == ',');
    }
    static const char *const cheats[] = {"TOTK_CHEAT_RUPEES", "TOTK_CHEAT_HEALTH", "TOTK_CHEAT_BATTERY",
                                         "TOTK_CHEAT_MATERIALS", "TOTK_CHEAT_EXP"};
    for (size_t i = 0; i < sizeof cheats / sizeof *cheats; i++) {
        if (!cfg_int(cheats[i])) continue;
        line("{\"t\":\"casual\",\"reason\":\"cheats\"}");
        rt_log("achievements: a cheat is on: what is earned now does not count as Ranked");
        break;
    }
    const RtLoaded *game = ldr_module(0);
    if (!event_count || !game) return;
    rt_log("achievements: %d events watched, %s", event_count, session ? "for RecompLauncher" : "for the log only");
    plat_thread_spawn(worker, (void *)(uintptr_t)game->base, "achievements", 256 << 10);
}
