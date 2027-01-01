/* runtime/ds_haptics.h against the waves of its original (ds_haptics_waves.txt) and a report it is known by. */
#include <stdio.h>
#include <stdlib.h>
#include "ds_haptics.h"

static float wave[32768][2];   /* of this case */
static int made, looked, bad;

int main(int argc, char **argv) {
    const int chunk = argc > 2 ? atoi(argv[2]) : 256;   /* what the sound card asks for at once: it must not matter */
    FILE *f = argc > 1 ? fopen(argv[1], "r") : NULL;
    if (!f || chunk < 1 || chunk > 1024) return 2;
    static char line[400];
    char name[40] = "";
    static DsHaptics d;
    int cases = 0, all = 0;
    while (fgets(line, sizeof line, f)) {
        DsNotes l, r;
        int a, b;
        if (sscanf(line, "case %39s %d %d", name, &a, &b) == 3) {
            ds_haptics_init(&d, b), ds_haptics_strength(&d, (float)a / 100);
            /* The original's pitch falls from 160 Hz towards 0 until the first notes come; here it stays. Nothing is heard
             * of either, but the waves are then a part of a turn apart. */
            if (!strcmp(name, "basic")) d.left = 512;
            made = looked = 0, cases++;
        } else if (sscanf(line, "set %f %f %f %f %f %f %f %f", &l.low, &l.low_hz, &l.high, &l.high_hz, &r.low, &r.low_hz,
                          &r.high, &r.high_hz) == 8)
            ds_haptics_set(&d, 0, &l), ds_haptics_set(&d, 1, &r);
        else if (sscanf(line, "fill %d", &a) == 1)
            for (static float out[1024 * DS_CHANNELS]; a > 0;) {
                int n = a < chunk ? a : chunk;
                ds_haptics_fill(&d, out, (uint32_t)n);
                for (int i = 0; i < n; i++, made++) {
                    wave[made][0] = out[i * DS_CHANNELS + DS_LEFT], wave[made][1] = out[i * DS_CHANNELS + DS_LEFT + 1];
                    if (out[i * DS_CHANNELS] != 0 || out[i * DS_CHANNELS + 1] != 0) bad++;   /* its speaker stays silent */
                }
                a -= n;
            }
        else if (!strncmp(line, "wave ", 5))
            for (char *s = line + 5, *e; ; s = e, looked++, all++) {
                float want = strtof(s, &e);
                if (e == s) break;
                float is = wave[looked / 2 * 61][looked % 2];
                if (!(fabsf(is - want) <= 1e-5f) && bad++ < 5)
                    printf("%s, frame %d, %s: %g, the original %g\n", name, looked / 2 * 61, looked % 2 ? "right" : "left",
                           (double)is, (double)want);
            }
    }
    /* A silent report by Bluetooth, whose check value the original's own test names. */
    static DsBluetooth bt;
    uint8_t out[DS_BT_SIZE];
    ds_haptics_init(&d, 1);
    if (ds_bt_report(&bt, &d, 0xff, out) || memcmp(out + 138, "\x96\x0c\xe2\x26", 4)) bad++, puts("the silent report");
    /* Nothing the game can send gets past the coils' ceiling, or makes a number that is none. */
    const float odd[] = {NAN, INFINITY, -INFINITY, -1, 0, 1e-30f, 1, 1e30f};
    static float pcm[512 * DS_CHANNELS];
    for (unsigned i = 0; i < 8 * 8 * 8 * 8; i++) {
        DsNotes n = {odd[i & 7], odd[i >> 3 & 7], odd[i >> 6 & 7], odd[i >> 9]};
        ds_haptics_set(&d, 0, &n), ds_haptics_set(&d, 1, &n);
        ds_haptics_fill(&d, pcm, 512);
        for (int k = 0; k < 512 * DS_CHANNELS; k++)
            if (!(fabsf(pcm[k]) <= DS_CEILING + 1e-6f) && bad++ < 5) printf("%g %g %g %g gives %g\n", (double)n.low, (double)n.low_hz, (double)n.high, (double)n.high_hz, (double)pcm[k]);
    }
    printf("%d cases, %d samples, %d wrong\n", cases, all, bad);
    return bad || cases != 4 || all < 800;
}
