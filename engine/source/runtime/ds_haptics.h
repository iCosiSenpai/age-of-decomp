// The DualSense's own haptics: the game's HD rumble as sound for the controller's two voice coils. The maths alone, without
// a controller or SDL (pad_haptics.c has those); tests/hwaoi/test_ds_haptics.py compares it with the original's waves.
//
// A Switch controller gets two notes a hand, a low and a high one, each with a strength and a pitch. The DualSense has a
// coil in each grip that plays any sound: over USB they are channels 3 and 4 of its sound card, over Bluetooth 3 kHz
// samples in an output report. So each hand's notes are two sine waves, and rain, gravel and a hit stay different, which
// two motors of a fixed pitch cannot do (rumble_update in ov_input.c, still used for every other controller).
//
// Ported from RenHDrum 0.9.2 (https://github.com/trzz1214/RenHDrum, src/dualsense/haptics.rs, src/dualsense/bt_haptics.rs,
// src/encoding/crisp_notes.rs), whose author tuned it by hand on a DualSense; it follows Ryuhdr. Left out: its sounds for
// the controller's speaker, its trigger effects and its stronger motors, which the game does not ask for, and its curve for
// Switch 2 games: this one sends strengths up to 0.7 and 1, as a Switch game does (a battle recorded with
// VIBRATION_RECORD, 2027-01-01), and that curve would play every one of them at full scale. The Bluetooth report's layout is
// from SAxense by egormanga, as described there.
//
// Copyright (c) 2026 Three-Dola
//
// Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation
// files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy,
// modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
// Software is furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
// Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
// WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
// COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
// ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>

enum { DS_RATE = 48000, DS_CHANNELS = 4, DS_LEFT = 2 };
enum { DS_SLOT = 256 };            // frames a target is held for (5.3 ms), whatever the sound card asks for at once
enum { DS_STALE = DS_RATE / 4 };   // a hand the game has not updated for 250 ms is silent (ov_input.c RUMBLE_STALE_NS)
#define DS_CEILING 0.8f            // of full scale: the most the coils get for long

typedef struct { float low, low_hz, high, high_hz; } DsNotes;   // one hand, as the game sends it: 0..1 and Hz
typedef struct {
    float gain;            // DS_CEILING times the player's strength
    int crisp;             // a note starts a little stronger (10 ms) and then eases (30 ms); for the cable only
    DsNotes game[2];       // the newest of each hand
    uint32_t since[2];     // frames since then
    int onset[2];          // slots since its note began, -1 while silent
    DsNotes slot[2];       // what this slot plays towards
    struct { double low_at, high_at; DsNotes is; } voice[2];
    uint32_t left;         // frames left of this slot
} DsHaptics;

static inline void ds_haptics_init(DsHaptics *d, int crisp) {
    *d = (DsHaptics){.gain = DS_CEILING, .crisp = crisp, .onset = {-1, -1}};
    for (int h = 0; h < 2; h++) d->voice[h].is = (DsNotes){0, 160, 0, 320};
}

// strength 0..1. Live.
static inline void ds_haptics_strength(DsHaptics *d, float strength) {
    d->gain = DS_CEILING * (strength > 0 ? (strength < 1 ? strength : 1) : 0);
}

static inline void ds_haptics_set(DsHaptics *d, int hand, const DsNotes *n) { d->game[hand] = *n, d->since[hand] = 0; }

static inline float ds_hz(float hz, float usual) { return hz > 0 ? (hz < 20 ? 20 : hz > 1000 ? 1000 : hz) : usual; }
static inline float ds_amp(float a) { return isfinite(a) && a > 0 ? (float)sqrt(a < 1 ? a : 1) : 0; }

// What a hand plays for the game's notes: the strength's square root (a hand feels a weak one more than half as much as
// one twice as strong), both notes together within full scale.
static inline DsNotes ds_shape(DsNotes n) {
    DsNotes s = {ds_amp(n.low), ds_hz(n.low_hz, 160), ds_amp(n.high), ds_hz(n.high_hz, 320)};
    if (s.low + s.high > 1) {
        float k = 1 / (s.low + s.high);
        s.low *= k, s.high *= k;
    }
    return s;
}

static inline DsNotes ds_crisp(int *onset, DsNotes n) {
    enum { ACCENT = 2, DIP = 6 };
    if (n.low * 65535.0f < 1 && n.high * 65535.0f < 1) { *onset = -1; return n; }
    if (*onset < 0) *onset = 0;
    float k = *onset < ACCENT ? 1.41f : *onset < ACCENT + DIP ? 0.71f : 1;
    if (*onset < ACCENT + DIP) ++*onset;
    if (k == 1) return n;
    float most = n.low + n.high;
    n.low = fminf(1, n.low * k), n.high = fminf(1, n.high * k);
    if (most < 1) most = 1;
    if (k > 1 && n.low + n.high > most) {
        k = most / (n.low + n.high);
        n.low *= k, n.high *= k;
    }
    return n;
}

static inline float ds_next(DsHaptics *d, int h, float k) {
    DsNotes *is = &d->voice[h].is;
    const DsNotes *to = &d->slot[h];
    is->low += (to->low - is->low) * k, is->high += (to->high - is->high) * k;   // 4 ms, so that nothing clicks
    is->low_hz += (to->low_hz - is->low_hz) * k, is->high_hz += (to->high_hz - is->high_hz) * k;
    double *l = &d->voice[h].low_at, *u = &d->voice[h].high_at;
    *l += (double)is->low_hz / DS_RATE, *u += (double)is->high_hz / DS_RATE;
    if (*l >= 1) *l -= 1;
    if (*u >= 1) *u -= 1;
    double v = is->low * sin(2 * 3.14159265358979323846 * *l) + is->high * sin(2 * 3.14159265358979323846 * *u);
    return (float)((v < -1 ? -1 : v > 1 ? 1 : v) * d->gain);
}

// Frames of four channels for the controller's sound card: its headphones and speaker silent, then the two coils.
static inline void ds_haptics_fill(DsHaptics *d, float *out, uint32_t frames) {
    const float k = (float)(1 - exp(-1000.0 / (DS_RATE * 4.0)));
    for (; frames; frames--, out += DS_CHANNELS) {
        if (!d->left) {
            for (int h = 0; h < 2; h++) {
                if ((d->since[h] += DS_SLOT) >= DS_STALE) d->game[h] = (DsNotes){0}, d->since[h] = DS_STALE;
                d->slot[h] = ds_shape(d->crisp ? ds_crisp(&d->onset[h], d->game[h]) : d->game[h]);
            }
            d->left = DS_SLOT;
        }
        d->left--;
        out[0] = out[1] = 0;
        out[DS_LEFT] = ds_next(d, 0, k), out[DS_LEFT + 1] = ds_next(d, 1, k);
    }
}

// ---- Bluetooth: output report 0x32, one every 10.667 ms
enum { DS_BT_SIZE = 142, DS_BT_FRAMES = 32, DS_BT_MEAN = 16 };
#define DS_BT_PERIOD_NS 10666666ull
typedef struct { uint8_t seq, count; } DsBluetooth;

static inline uint32_t ds_bt_crc(const uint8_t *p, size_t n) {   // as every Sony Bluetooth report, begun with its HID header 0xA2
    uint32_t c = ~0u;
    for (size_t i = 0; i <= n; i++) {
        c ^= i ? p[i - 1] : 0xa2;
        for (int b = 0; b < 8; b++) c = c >> 1 ^ (0xedb88320u & -(c & 1));
    }
    return ~c;
}

// The next 10.667 ms as a report. 0 when nothing in it moves. buffer: how much the controller keeps before it plays; 64
// is the original's newest value.
static inline int ds_bt_report(DsBluetooth *b, DsHaptics *d, uint8_t buffer, uint8_t out[DS_BT_SIZE]) {
    float pcm[DS_BT_FRAMES * DS_BT_MEAN * DS_CHANNELS];
    ds_haptics_fill(d, pcm, DS_BT_FRAMES * DS_BT_MEAN);
    memset(out, 0, DS_BT_SIZE);
    out[0] = 0x32, out[1] = (uint8_t)(b->seq << 4);
    out[2] = 0x91, out[3] = 7, out[4] = 0xfe, out[9] = buffer, out[10] = b->count;   // packet 0x11: no microphone
    out[11] = 0x92, out[12] = DS_BT_FRAMES * 2;                                      // packet 0x12: the samples
    int moves = 0;
    for (int f = 0; f < DS_BT_FRAMES; f++)
        for (int h = 0; h < 2; h++) {
            float sum = 0;
            for (int i = 0; i < DS_BT_MEAN; i++) sum += pcm[(f * DS_BT_MEAN + i) * DS_CHANNELS + DS_LEFT + h];
            int v = (int)lroundf(sum / DS_BT_MEAN * 127);
            out[13 + f * 2 + h] = (uint8_t)(int8_t)v;
            moves |= v != 0;
        }
    uint32_t c = ds_bt_crc(out, DS_BT_SIZE - 4);
    for (int i = 0; i < 4; i++) out[DS_BT_SIZE - 4 + i] = (uint8_t)(c >> 8 * i);
    b->seq = (b->seq + 1) & 15, b->count++;
    return moves;
}
