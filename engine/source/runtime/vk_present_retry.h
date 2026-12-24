// The images the present's own passes need (SMAA, FSR 1, the colour adjustment) when memory for them is refused: the
// frames go out without the pass for 5 s, then one tries again. Each try waits for the whole device; up to 0.4.5 there
// was one at every frame, and no line said why the pass was missing. Present path only.
#pragma once
#include "host.h"

typedef struct { uint64_t until; } PresentRetry;   // 0: nothing was refused

static inline int present_waits(const PresentRetry *r) { return r->until && kern_now_ns() < r->until; }

// made: what this try came to. Returns it.
static inline int present_tried(PresentRetry *r, const char *what, int made) {
    if (made && r->until) rt_log("vk: %s is on again", what);
    if (!made && !r->until) rt_log("vk: no memory for %s: off, and tried again every 5 s", what);
    r->until = made ? 0 : kern_now_ns() + 5000000000ull;
    return made;
}
