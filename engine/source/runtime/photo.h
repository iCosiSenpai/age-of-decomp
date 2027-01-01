// Photo mode (photo.c; Age of Decomp, GitHub #192).
#pragma once
#include <stdint.h>
int photo_offered(void);          // this game was built with it, and a battle's camera is there
int photo_on(void);
void photo_toggle(void);          // the menu's row
int photo_key(void);              // F9 pressed: 1 when it is photo mode's, 0 when the player bound the key to something else
// What player 1 presses, once an update, while it is on (input.c): the game gets none of it.
void photo_input(uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry);
typedef struct { int hints, paused, speed, view, swapped; } PhotoHints;   // for the menu: speed and field of view in percent;
                                                                         // swapped: B stops and goes on, A leaves
int photo_hints(PhotoHints *h);   // 1 while the lines with the controls are to be drawn
