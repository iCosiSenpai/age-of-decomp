// 5.1 PCM16 to stereo for an output device with fewer than six channels (audout.c).
//
// Interleaved frames of FL, FR, FC, LFE, BL, BR in, frames of L, R out, as Ryujinx's audio back ends do for a stereo
// device (Ryujinx.Audio/Backends/CompatLayer/Downmixing.cs, DownMixSurroundToStereo; MIT, Ryujinx Team and
// Contributors; the behaviour is ported, not its code): each side takes its front at 1.0, the centre and its back at
// 0.707 (-3 dB) and the LFE at 0.251 (-12 dB), in 16.16 fixed point, rounded and clamped to 16 bits. A sound the game
// plays on the front pair alone keeps its level. SDL's own 5.1-to-stereo conversion weighs the fronts 0.29 (about
// -10.6 dB), which made the whole game about a third as loud on headphones and stereo speakers.
#pragma once
#include <stddef.h>
#include <stdint.h>

static inline int16_t audio_sat16(int64_t v) { return (int16_t)(v < -32768 ? -32768 : v > 32767 ? 32767 : v); }

static inline void audio_downmix_51(const int16_t *in, int16_t *out, size_t frames) {
    enum { ONE = 1 << 16, HALF = 1 << 15, M3DB = 46333, M12DB = 16449 };   // (int)(0.707f * ONE), (int)(0.251f * ONE)
    for (size_t i = 0; i < frames; i++, in += 6) {
        int64_t shared = (int64_t)M3DB * in[2] + (int64_t)M12DB * in[3] + HALF;
        int64_t l = (int64_t)ONE * in[0] + (int64_t)M3DB * in[4] + shared;
        int64_t r = (int64_t)ONE * in[1] + (int64_t)M3DB * in[5] + shared;
        out[2 * i] = audio_sat16(l >> 16);       // an arithmetic shift with clang and gcc: the floor, after the half
        out[2 * i + 1] = audio_sat16(r >> 16);
    }
}
