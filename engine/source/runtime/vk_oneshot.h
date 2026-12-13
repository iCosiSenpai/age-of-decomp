// Which render targets belong to the picture that is drawn every frame (vk_exec.c, vk_exec_draw.c). A draw whose
// shaders are still being made is left out there and comes back with the next frame; into any other target it waits, for
// a texture drawn once (a volume, a lookup table) would stay empty for the session.
#pragma once
#include <stdint.h>

// The scene's render size: the largest colour target drawn, with a depth target of its own size, in two presented frames
// in a row.
typedef struct {
    uint32_t w, h;
    uint64_t at;                                           // the presented frame that last confirmed it
    uint32_t next_w, next_h;                               // the largest of frame next_at, once it is out of date
    uint64_t next_at;
} VkSceneSize;

// 1 when the target changes the size. view: it is a colour target and the pass has a depth target as large. The game's
// shadow maps, 2048x2048 and depth alone, are larger than a 1920x1080 or a 2560x1440 picture: they took its place in
// every battle, and then each draw of a new scene or effect into the picture's own targets waited for its shaders, one
// after the other. The map's panels (1800x1024, 1432x360) have no depth.
static inline int vk_scene_size_note(VkSceneSize *s, uint32_t w, uint32_t h, uint32_t level, int view, uint64_t frame) {
    uint64_t area = (uint64_t)w * h, have = (uint64_t)s->w * s->h;
    if (!view || level || area < 64 * 64) return 0;
    if (area <= have && (w != s->w || h != s->h)) {
        // Not drawn for ten seconds (another resolution): the largest of one whole frame takes its place, not the first
        // one that comes along.
        if (frame - s->at <= 600) return 0;
        int whole = s->next_at && s->next_at + 1 == frame;
        if (s->next_at != frame) {
            uint32_t lw = s->next_w, lh = s->next_h;
            s->next_at = frame, s->next_w = w, s->next_h = h;
            if (!whole) return 0;
            s->w = lw, s->h = lh, s->at = frame;
            return 1;
        }
        if (area > (uint64_t)s->next_w * s->next_h) s->next_w = w, s->next_h = h;
        return 0;
    }
    int changed = w != s->w || h != s->h;
    s->w = w, s->h = h, s->at = frame;
    return changed;
}

// Whether a pass with a colour and a depth target of this size is a view of the scene: 640x360 or more, or of the scene's
// shape and a quarter of its width and height or more. The game draws many of its effects at that quarter. With a fixed 640x360 a
// 2560x1440 picture's effects were views and a 1920x1080 picture's (480x270) were not, and a new one stopped that
// picture for as long as all its shaders took: 22.5 seconds for a player (RecompLauncher report 171357).
static inline int vk_scene_view(const VkSceneSize *s, uint32_t w, uint32_t h) {
    if (w >= 640 && h >= 360) return 1;
    uint64_t a = (uint64_t)w * s->h, b = (uint64_t)h * s->w, off = a > b ? a - b : b - a;
    return s->w && (uint64_t)w * 4 >= s->w && (uint64_t)h * 4 >= s->h && off * 32 <= b;
}
