// The DualSense's own haptics in place of its two motors (ds_haptics.h says what they play). input.c opens one for each
// DualSense it may have (DUALSENSE_HAPTICS) and sends it the game's notes; while it works that gamepad gets no plain rumble.
#pragma once
#include <stdint.h>
#include <SDL3/SDL.h>
#include "ds_haptics.h"

typedef struct PadHaptics PadHaptics;
enum { PAD_CABLE, PAD_BLUETOOTH };
int pad_haptics_fits(uint16_t vendor, uint16_t product);   // a DualSense or a DualSense Edge
// The gamepads' thread. NULL with *why, a sentence's end for the log, when there is no way in now.
PadHaptics *pad_haptics_open(SDL_Gamepad *g, int link, const char **why);
int pad_haptics_works(PadHaptics *h);      // 0 when its way in is gone: close it, and the plain rumble goes on
void pad_haptics_close(PadHaptics *h);
// Any thread: what one hand (0 left, 1 right) plays from now on. 250 ms without another one end it.
void pad_haptics_play(PadHaptics *h, int hand, const DsNotes *n);
