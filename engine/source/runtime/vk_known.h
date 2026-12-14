// Shaders the game is known to use, prepared when it registers them (vk_known.c, Age of Decomp).
#pragma once
#include <stdint.h>

// A stage as the game gave it, at its registration. 1 when the list knows it: it is on its way to the workers.
int vk_known_stage(const uint8_t *control, uint32_t control_size, const uint8_t *code, uint32_t code_size);
uint64_t vk_known_hash(const uint8_t *control, uint32_t control_size, const uint8_t *code, uint32_t code_size);
