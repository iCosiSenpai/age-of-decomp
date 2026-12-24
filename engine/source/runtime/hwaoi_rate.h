// The frame limits HWAoI takes. Above 60 the game needs the rate sets (recomp/patches-hwaoi196608-rate.txt).
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <errno.h>
#include <string.h>

static inline int hwaoi_rate_period(const char *value, uint64_t *period) {
    if (!value || !*value) value = "60";
    char *end; errno = 0;
    long rate = strtol(value, &end, 10);
    if (errno || end == value || *end || (rate != 30 && rate != 60 && rate != 90 && rate != 120)) return 0;
    *period = (UINT64_C(1000000000) + (uint64_t)rate / 2) / (uint64_t)rate;
    return 1;
}

static inline int hwaoi_rate_fast(const char *value) { return value && (!strcmp(value, "90") || !strcmp(value, "120")); }

// The limits and choices whose rate sets the game must start with: also COOP_60 (two players at 60, GitHub #140), whose
// updates last as long as they took, so that a PC that does not reach 60 there plays at full speed down to 30.
static inline int hwaoi_rate_sets_wanted(const char *limit, int coop_60) { return coop_60 || hwaoi_rate_fast(limit); }
