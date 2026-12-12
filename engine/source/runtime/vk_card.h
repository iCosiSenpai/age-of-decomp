// Age of Decomp: which graphics card runs the game. The choice alone, without a Vulkan call: vk_device.c fills the list
// from its instance, the in-game menu writes card_label's names, and tests/hwaoi/test_gpu_choice.py tries the cases.
//
// A card is chosen by its name (GPU_NAME), not by its number in Vulkan's list: the Windows loader sorts that list by the
// order DXGI gives the program that asks (loader_windows.c windows_read_sorted_physical_devices), and layers of the
// driver may reorder it too, so the launcher, the game and the game of another day can number the same two cards the
// other way round. A player's game started on the Intel chip beside an RTX 3050 Ti that way (RecompLauncher report
// 183797, 0.4.2). A number an older version saved (GPU_INDEX) is still read.
#pragma once
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#define CARD_LABEL_MAX 272   // VK_MAX_PHYSICAL_DEVICE_NAME_SIZE (256) and " (n)"

typedef struct {
    const char *name;      // VkPhysicalDeviceProperties.deviceName
    const char *missing;   // what the game needs and this card lacks; NULL: the card can run the game
    int rank;              // 3 a dedicated card, 2 an integrated one, 1 anything else (a software renderer)
} VkCard;

enum { CARD_AUTO = -1, CARD_GONE = -2 };   // card_wanted: no card is chosen, the chosen one is not there

// A card's name as the settings keep it and the menus show it: the second card of the same name is "name (2)".
static inline void card_label(const VkCard *c, int i, char *out, size_t size) {
    int nth = 1;
    for (int k = 0; k < i; k++) nth += !strcasecmp(c[k].name, c[i].name);
    if (nth > 1) snprintf(out, size, "%s (%d)", c[i].name, nth);
    else snprintf(out, size, "%s", c[i].name);
}

static inline int card_name_has(const char *s, const char *part) {
    for (size_t n = strlen(part); *s; s++)
        if (!strncasecmp(s, part, n)) return 1;
    return 0;
}

// The best card that can run the game, the first of equals; those whose name has `part` only, when there is one.
static inline int card_best(const VkCard *c, int n, const char *part) {
    int best = -1;
    for (int i = 0; i < n; i++)
        if (!c[i].missing && (!part || card_name_has(c[i].name, part)) && (best < 0 || c[i].rank > c[best].rank)) best = i;
    return best;
}

static inline int card_by_name(const VkCard *c, int n, const char *want) {
    char label[CARD_LABEL_MAX];
    for (int i = 0; i < n; i++) {
        card_label(c, i, label, sizeof label);
        if (!strcasecmp(label, want)) return i;
    }
    // "name (2)" with one such card left: that one
    const char *open = strrchr(want, '(');
    if (open && open - want > 1 && open[-1] == ' ' && open[1]) {
        const char *d = open + 1;
        while (*d >= '0' && *d <= '9') d++;
        size_t len = (size_t)(open - 1 - want);
        for (int i = 0; d > open + 1 && !strcmp(d, ")") && i < n; i++)
            if (strlen(c[i].name) == len && !strncasecmp(c[i].name, want, len)) return i;
    }
    // A part of a name, as a settings file written by hand may have it: the best card it fits, one that cannot run the
    // game only when no other does
    int part = card_best(c, n, want);
    for (int i = 0; i < n && part < 0; i++)
        if (card_name_has(c[i].name, want)) part = i;
    return part < 0 ? CARD_GONE : part;
}

// The card the settings ask for: GPU_NAME's, else GPU_INDEX's, the number older versions saved. Either may be NULL or
// empty. An index, CARD_AUTO or CARD_GONE.
static inline int card_wanted(const VkCard *c, int n, const char *name, const char *number) {
    if (name && *name) return card_by_name(c, n, name);
    if (!number || !*number) return CARD_AUTO;
    char *end;
    long i = strtol(number, &end, 10);
    if (end == number || *end || i < 0) return CARD_AUTO;
    return i < n ? (int)i : CARD_GONE;
}

// The card to use: the one asked for when it can run the game, else the best one that can. -1: none can.
static inline int card_pick(const VkCard *c, int n, int wanted) {
    return wanted >= 0 && wanted < n && !c[wanted].missing ? wanted : card_best(c, n, NULL);
}
