// A film on a picture wider than 16:9 (GitHub #194). The story's films are 1920x1080 pictures that the game copies over its
// whole scene with one draw, so at 21:9 and 32:9 they were pulled apart. vk_exec_draw.c film_draw finds that copy and gives
// it the viewport from here, with black at both sides. The title's film is a pane of the 2D layer and has its shape already.
#pragma once

// Where a pw x ph picture goes in an area of w x h: as high as the area, in its own shape, in the middle. 0 when the area
// is not wider than the picture's shape (by a pixel or more on each side): the copy fills it, as the game does.
static inline int film_fit(int w, int h, int pw, int ph, int *x, int *fw) {
    if (w <= 0 || h <= 0 || pw <= 0 || ph <= 0) return 0;
    int f = (int)(((long long)h * pw + ph / 2) / ph);
    f += (w - f) & 1;   // equal bars
    if (f + 2 > w) return 0;
    return *x = (w - f) / 2, *fw = f, 1;
}
