// Age of Decomp: which sound output plays the game (AUDIO_DEVICE, the launcher's and the menu's "Audio output"). Empty is
// the one the system uses, which SDL follows by itself when the player changes it; else the name SDL gives the output
// (Jay, Discord 2026-12-25: the game went from headphones to speakers by itself). The launcher lists them through this
// same SDL (src-tauri/src/gamepad.rs outputs), so both have one name for an output. An output that is not there is no
// error: the system's plays until it is back (audout.c out_step). tests/hwaoi/test_audout.py tries the cases.
//
// A headset's name can hold its owner's ("Anna's AirPods"), and players put their logs on GitHub: no log has one.
#pragma once
#include <stdio.h>
#include <string.h>
#include <SDL3/SDL.h>

#define AUDIO_OUTPUT_MAX 32
#define AUDIO_OUTPUT_NAME 272
typedef struct { SDL_AudioDeviceID id; char name[AUDIO_OUTPUT_NAME]; } AudioOutput;

// The outputs there are now, in the order they came (SDL's ids grow; its list has no order of its own), the second of a
// name as "name (2)". SDL's audio must be up: 0 without it.
static inline int audio_outputs(AudioOutput *out, int max) {
    int count = 0, n = 0;
    SDL_AudioDeviceID *ids = SDL_GetAudioPlaybackDevices(&count);
    for (int i = 1; ids && i < count; i++)
        for (int k = i; k > 0 && ids[k] < ids[k - 1]; k--) {
            SDL_AudioDeviceID t = ids[k];
            ids[k] = ids[k - 1], ids[k - 1] = t;
        }
    char base[AUDIO_OUTPUT_MAX][AUDIO_OUTPUT_NAME - 8];
    for (int i = 0; ids && i < count && n < max && n < AUDIO_OUTPUT_MAX; i++) {
        const char *name = SDL_GetAudioDeviceName(ids[i]);
        if (!name) continue;   // gone since the list was made
        while (*name == ' ') name++;
        snprintf(base[n], sizeof base[n], "%s", name);
        size_t len = strlen(base[n]);
        while (len && base[n][len - 1] == ' ') base[n][--len] = 0;   // the settings file keeps no spaces around a value
        if (!len) continue;
        int nth = 1;
        for (int k = 0; k < n; k++) nth += !strcmp(base[k], base[n]);
        if (nth > 1) snprintf(out[n].name, sizeof out[n].name, "%s (%d)", base[n], nth);
        else snprintf(out[n].name, sizeof out[n].name, "%s", base[n]);
        out[n++].id = ids[i];
    }
    SDL_free(ids);
    return n;
}

// SDL's id of the output called `name`: its default one for no name, 0 when none has it now.
static inline SDL_AudioDeviceID audio_output_by_name(const char *name) {
    if (!name || !*name) return SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK;
    AudioOutput all[AUDIO_OUTPUT_MAX];
    int n = audio_outputs(all, AUDIO_OUTPUT_MAX);
    for (int i = 0; i < n; i++)
        if (!strcmp(all[i].name, name)) return all[i].id;
    return 0;
}
