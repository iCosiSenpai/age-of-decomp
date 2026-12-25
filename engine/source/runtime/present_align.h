// Present times on the display's refreshes for mailbox ("Fast", TOTK_VK_PRESENT=mailbox): GitHub #154.
//
// With mailbox the desktop compositor (or the display, in full screen) shows the window's latest picture at each refresh.
// The game's pacer (nvn_api_obj.c) counts its frames by its own clock, and a picture went to the screen as soon as the
// game had made it, so how far into a refresh it arrived changed with every frame's work. Where a refresh began inside
// that spread, two pictures came in one refresh and the first was never shown, and the next refresh showed the old
// picture again: at 60 FPS on a 60 Hz monitor 1 to 3 % of the pictures on a battle's info screen and while walking here
// (`TRACE=present` lines, gfx_present.c vb_note). When the frame limit is a whole number of refreshes, the pacer now puts
// its slots on the refreshes the compositor counts (plat_display_vblank) and the back end holds each picture until
// ALIGN_MARGIN_NS before its slot: one picture per slot, each in a refresh of its own, as long as it is ready by then.
// Pure functions: tests/hwaoi/test_present_align.py runs them with the pacer's own pace().
#ifndef PRESENT_ALIGN_H
#define PRESENT_ALIGN_H

#include <stdint.h>

// Before the refresh a picture is due at, the back end sends it this much earlier: the compositor takes what arrived
// before the refresh begins, and the present itself takes well under a millisecond once the blit is on the queue.
#define ALIGN_MARGIN_NS 2000000ull

// How many refreshes of `refresh` ns a frame of `period` ns lasts, when that is a whole number of them to within an
// eighth of a refresh (60 FPS at 60 Hz or 59.94 Hz, 30 FPS at 60 Hz, 60 FPS at 120 Hz); else 0: no alignment (60 FPS at
// 144 Hz, which cannot show every picture for as long as the others).
static inline uint64_t align_refreshes(uint64_t period, uint64_t refresh) {
    if (!refresh || !period || period + refresh / 2 < refresh) return 0;
    uint64_t n = (period + refresh / 2) / refresh;
    uint64_t whole = n * refresh, off = whole > period ? whole - period : period - whole;
    return off * 8 <= refresh ? n : 0;
}

// The first refresh at or after t - ALIGN_SLACK_NS on the grid of period `refresh` through `vblank` (one refresh began
// then). A slot already on the grid stays where it is, whatever the compositor's vblank time jitters by; one off it (the
// first, or after late pictures) moves later, never earlier: the next frame, which starts at the slot as the pacer had
// it, keeps its whole period.
#define ALIGN_SLACK_NS 1000000ull
static inline uint64_t align_next(uint64_t t, uint64_t vblank, uint64_t refresh) {
    t = t > ALIGN_SLACK_NS ? t - ALIGN_SLACK_NS : 0;
    if (t >= vblank) return vblank + (t - vblank + refresh - 1) / refresh * refresh;
    return vblank - (vblank - t) / refresh * refresh;
}

#endif
