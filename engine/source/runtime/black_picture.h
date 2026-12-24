// Whether the game runs without a picture, and why (Age of Decomp). Several players had a game with sound and a black
// picture, and neither the screen nor the log said a word. vk_backend.c asks black_why every BLACK_WINDOW_MS with what
// it has counted since the start, and tells the player. Nothing of Vulkan here: tests/hwaoi/test_black_picture.py puts
// made-up counters in.
//
// A false alarm is worse than a late one. A first start on a slow PC makes shaders for minutes, and the game's own
// loadings, fades and movies are black at times. What they have in common is that the game asks for draws and gets them,
// or that shaders and pipelines keep being finished; every rule looks at that and none at a black picture alone, but the
// last, which waits a minute with everything drawn and ends for good at the first picture that is not black.
#pragma once
#include <stdint.h>

typedef struct {
    uint64_t ms, presents;                               // now
    uint64_t drawn;                                      // draws that went to the graphics card
    uint64_t shader, wait, pipeline, memory;             // draws and dispatches left out: their shader could not be made,
                                                         // it or the pipeline is on its way, the driver refused the
                                                         // pipeline, no memory for what they read
    uint64_t made;                                       // translations and pipeline builds that ended, however
    uint64_t xlate_lost, xlate_answers;                  // gfx_shader_translator
    int xlate_down;
    int pools;                                           // memory pools of the game without a GPU buffer
    uint64_t looked;                                     // pictures looked at, all of them black
    int seen;                                            // one was not, or there is nothing to look at them with
} BlackCounts;

enum { BLACK_NO, BLACK_TRANSLATOR, BLACK_SHADERS, BLACK_WAITING, BLACK_PIPELINES, BLACK_MEMORY, BLACK_DRAWN, BLACK_REASONS };

typedef struct {
    BlackCounts last;
    int asked;                                           // 0: never asked
    int nothing, memory;                                 // windows in a row that rule 2 and rule 3 hold
    uint64_t idle_ms;                                    // for how long nothing was finished
    uint64_t black_ms, black_presents;                   // for how long all was drawn and black
} BlackState;

#define BLACK_WINDOW_MS 5000u
#define BLACK_DRAWS 200u       // a window with fewer draws says nothing
#define BLACK_STUCK_MS 180000u // what a translator at work may take for one shader (gfx_shader.c watch_main): a slow PC's
                               // wait, not a stuck one's. One that does nothing is ended after a minute, for rule 1
#define BLACK_LONG_MS 60000u
#define BLACK_LONG_PRESENTS 600u

static inline int black_why(BlackState *s, const BlackCounts *n) {
    const BlackCounts l = s->last;
    s->last = *n;
    if (!s->asked) return s->asked = 1, BLACK_NO;
    // A window counts for twice its length at most: a game that stood still, or a PC that slept, was not black meanwhile.
    uint64_t ms = n->ms - l.ms < 2 * BLACK_WINDOW_MS ? n->ms - l.ms : 2 * BLACK_WINDOW_MS;
    uint64_t drawn = n->drawn - l.drawn, shader = n->shader - l.shader, wait = n->wait - l.wait,
             pipeline = n->pipeline - l.pipeline, memory = n->memory - l.memory;
    uint64_t draws = drawn + shader + wait + pipeline + memory;   // without those the game itself leaves out
    s->idle_ms = n->made != l.made ? 0 : s->idle_ms + ms;

    // 2. Nothing is drawn, for two windows.
    s->nothing = draws >= BLACK_DRAWS && drawn * 100 < draws ? s->nothing + 1 : 0;
    // 3. What the game draws lies in memory the driver gave no buffer for: the texts may still be there.
    s->memory = n->pools && draws >= BLACK_DRAWS && memory * 4 >= draws ? s->memory + 1 : 0;
    // 4. All of it is drawn, and it is black. While something is still on its way the picture may lack just that.
    if (!n->seen && n->looked > l.looked && draws >= BLACK_DRAWS && wait * 100 < draws)
        s->black_ms += ms, s->black_presents += n->presents - l.presents;
    else s->black_ms = s->black_presents = 0;

    // 1. No translator has answered in this run, two or more were tried, and a draw needs one: known at once. A game whose
    // shaders are all in the cache draws without one.
    if (n->xlate_down && !n->xlate_answers && n->xlate_lost >= 2 && shader) return BLACK_TRANSLATOR;
    if (s->nothing >= 2) {
        if (memory >= shader && memory >= pipeline && memory >= wait) return BLACK_MEMORY;
        if (pipeline >= shader && pipeline >= wait) return BLACK_PIPELINES;
        if (shader >= wait) return n->xlate_down ? BLACK_TRANSLATOR : BLACK_SHADERS;
        if (s->idle_ms >= BLACK_STUCK_MS) return BLACK_WAITING;
    }
    if (s->memory >= 2) return BLACK_MEMORY;
    if (s->black_ms >= BLACK_LONG_MS && s->black_presents >= BLACK_LONG_PRESENTS) return BLACK_DRAWN;
    return BLACK_NO;
}
