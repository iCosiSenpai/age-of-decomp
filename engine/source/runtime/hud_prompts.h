// The game's own button pictures follow the device in use: its maker's signs and the player's bindings (hud_prompts.c).
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "input.h"

// vk_texture.c upload(): blocks is level 0 of a BC3 texture of w x h texels on its way to the GPU, 16 bytes a block in
// row order. When it is one of the game's three textures with button pictures (its atlas, the battle HUD's sheet, the
// skill wheel's), the pictures of the buttons the player presses otherwise than the game draws them are drawn again
// in it. Returns 1 for such a texture, with *gen the hud_prompts_gen() it was drawn for: the caller uploads the
// texture again when that number changes.
int hud_prompts_patch(uint8_t *blocks, size_t size, uint32_t w, uint32_t h, uint32_t *gen);
// Changes when the pictures do: another device in use, another layout or binding, the setting. Any thread; it looks at
// the devices a few times a second.
uint32_t hud_prompts_gen(void);

// The font of the pictures' letters, a TrueType file in memory that stays there (hud_prompts_font.c embeds Roboto
// Medium; a test gives its own). NULL: the letters are left out.
const unsigned char *hud_prompts_font(size_t *size);

// For the tests: the pictures of one state of the devices drawn into blocks, a texture of the size of one of the
// sheets, whatever it holds (1024 x 1024 the atlas, 2048 x 1024 the HUD's sheet, 2048 x 512 the skill wheel's). mode is
// a TOTK_BUTTON_PROMPTS value. Returns how many pictures it drew.
int hud_prompts_draw(uint8_t *blocks, uint32_t w, uint32_t h, const InputPromptState *in, const char *mode);
// The same for a sheet by its number: 0 the atlas, 1 the HUD's sheet, 2 the skill wheel's, 3 the three-disc wheels,
// 4 the second skill wheel sheet (the last two are 2048 x 1024 as the HUD's).
int hud_prompts_draw_sheet(int sheet, uint8_t *blocks, const InputPromptState *in, const char *mode);
// The tutorials' pictures (1024 x 512, a screenshot with the game's button discs in it): how many the table knows, the
// discs of one (x, y and r in 1/16 texel, the Switch button, the colours of the disc, its sign and around it, RGB 5:6:5,
// then 1 for a letter without a disc; 0 when i is past its last), and the discs of one drawn into blocks of that size
// for a state of the devices. Returns how many it drew.
int hud_prompts_shot_count(void);
int hud_prompts_shot_marks(int shot, int i, uint16_t out[8]);
int hud_prompts_draw_shot(int shot, uint8_t *blocks, const InputPromptState *in, const char *mode);
// Sixteen colours through a BC3 block's colour half and back, as the tutorials' discs are stored (0..255).
void hud_prompts_colour_block(const float in[16][3], float out[16][3]);
