# Controllers

Age of Decomp reads controllers through **SDL 3.4** — in the game (engine `runtime/input*.c`) and in the launcher
(`apps/launcher/src-tauri/src/gamepad.rs`, SDL loaded from the engine bundle). No Steam Input, no virtual drivers:
SDL's own HIDAPI drivers talk to the pads.

| Controller | Connection | Buttons/sticks | Rumble | Motion | Notes |
|---|---|---|---|---|---|
| Xbox 360 / One / Series | USB, Bluetooth, wireless adapter | ✅ | ✅ (+ trigger rumble on One/Series) | — | XInput / GameInput |
| DualSense, DualSense Edge | USB, Bluetooth | ✅ | ✅ (haptics: see *DualSense haptics*) | ✅ gyro + accel | HIDAPI PS5 |
| DualShock 4 | USB, Bluetooth | ✅ | ✅ | ✅ | HIDAPI PS4 |
| Switch Pro Controller | USB, Bluetooth | ✅ | ✅ HD rumble | ✅ | HIDAPI Switch |
| Joy-Con L/R, pair | Bluetooth | ✅ (pairs combined) | ✅ | ✅ | `PLAYERn_TYPE = dual` makes the game see a Joy-Con pair |
| Switch 2 Pro Controller | USB, Windows Bluetooth | ✅ | ✅ | ✅ | USB uses SDL + libusb. On Windows, open the compiler or game and press Sync for Bluetooth. |
| Joy-Con 2 | USB | ✅ | ✅ | ✅ | Switch 2 HIDAPI over libusb. Bluetooth Joy-Con 2 pairing is outside the included transport. |
| NSO GameCube (Switch 2) | USB, Bluetooth | ✅ | ✅ | — | HIDAPI GameCube |

## Rules

- **SDL build**: `SDL3.dll` in the engine bundle is SDL 3.4.20 built from the official source with
  `SDL_HIDAPI_LIBUSB=ON` (libusb loaded at run time from `libusb-1.0.dll`, shipped beside the game and the launcher's
  SDL). The game turns on every HIDAPI driver (`runtime/input.c` `hidapi_hints`); `SDL_*` environment variables still
  override them.
- **One thread for the gamepads** (`runtime/input.c` `pad_main`): every SDL call on a gamepad is made there, once a
  millisecond, because SDL waits for drivers inside those calls. Windows' DirectInput lists its devices again whenever
  any HID device comes or goes (about 100 ms, three times), opening a Switch controller takes a dozen commands, and a
  driver may never answer. (The log of GitHub #149 ends at this start; its cause is not known yet.) The game's, the
  graphics' and the menu's threads read the last state and leave rumble for it: none of them calls SDL on a gamepad, not
  even for a hint. A state older than a second counts as let go. In the
  log: `input: SDL starts the gamepads` and `SDL is ready after … ms`; a step that takes more than 100 ms (`… takes its
  time`, `… took … s`); one that still runs after five seconds, on Windows with the modules it waits in; and each
  gamepad that connects or disconnects, with SDL's type, the connection, the USB ids and SDL's reason when it gives one
  (GitHub #153). `engine/source/tests/hwaoi/test_input_pads.py` runs all of it with a stand-in for SDL that waits for
  seconds in every step.
- **Switch 2 Pro Controller over Bluetooth** uses the included Windows transport adapted from iCosiSenpai's
  NxToWin. Close other controller bridge apps and press **Sync** next to the PC. One Pro Controller 2 can connect
  this way, with standard controls, motion and rumble. It requires no separate app, driver or Steam Input.

- **Confirm / back in the launcher**: the button marked **A** confirms: the right one on a pad that has A there
  (Switch controllers), the bottom one on the others (Xbox A, PlayStation ✕, the GameCube pad's big A); the other of
  the two goes back. The launcher asks SDL what is printed on the buttons (`SDL_GetGamepadButtonLabel`), as the game
  does. The hint bar and the page hints show the buttons of the device used last: the pad that was pressed, or the
  keyboard after a key or a mouse button (`pad-active` event, `app.lastUsed`).
- **In game**: every button is where a Switch controller has it, on every maker's pad: the game's A is the right
  button (B on an Xbox pad, circle on a PlayStation one) and its B the bottom one. The game shows the face buttons
  by position in many places (its combo list, the dots, the skill wheels), so this is the layout where the button it
  draws is the one to press; the pictures show what the pad prints there. The menus confirm with the bottom button
  (below). `PAD_LAYOUT` and its Button layout row are gone in 0.2.0 (its *A at the bottom* choice made the drawn
  button another than the one to press); an older settings file's value is ignored. Up to 0.1.2 a pad that is not a
  Nintendo one had A at the bottom. Xbox, DualShock 4 and
  DualSense button images and each maker's button names (LB, L1, ZL) appear in the launcher and in Age of Decomp's
  own menu. That menu is moved with the game's own A and B, so it confirms with the button the game confirms with.
- **Confirm and back in the game's menus**: `CONFIRM_BUTTON`, *Confirm button in menus*. `auto` (default): on an
  Xbox, PlayStation or other pad the menus confirm with the bottom button (the game's B) and go back with the right
  one (its A), as most PC games do; a Switch controller and the keyboard and mouse keep the game's way. `bottom`: so
  on every pad. `right`: the game's way everywhere. It follows the device in use, at once. Battle keeps every button
  where a Switch controller has it: the game asks for confirm and back as actions of their own (9 and 10 of its button
  table), apart from the battle's, and only those two change places (engine: the generated patch set
  `hwaoi_confirm`, switched by `runtime/input.c` `input_confirm_bottom`). The menus' button guide follows: its
  confirm and back icons change places (the guide's battle entries, dodge and special attack, keep theirs), and the
  pictures then show the buttons that do it. The Options' Controls panel puts Choose and Back beside the buttons that
  do them (the game places each label by the button of its action, `main+155c6ac`, which then answers 9 with the
  button of 10 and the other way), and the map's Enter hint beside a place shows the confirm button (GitHub #18).
  Texts that name a battle button (tutorials, the controls list) keep the game's icons, which are the battle buttons.
  Age of Decomp's own menu confirms with the same button. A guide already on screen when the device changes keeps its
  icons until the screen is opened again.
- **Battle buttons of their own**: `BATTLE_A`, `BATTLE_B`, `BATTLE_X`, `BATTLE_Y`, `BATTLE_L`, `BATTLE_R`, `BATTLE_ZL`,
  `BATTLE_ZR` (Controls, advanced: special move, dodge, strong attack, attack, L, special actions, block, ZR), each
  `same` (default) or the game button `a b x y l r zl zr` that does that battle action instead, named where a Switch
  controller has it (GitHub #20). Only battle moves: the game's battle actions (rows of its button table in the groups
  0x2d and 0x2f) read their button through a table the runtime writes (`runtime/ov_input.c` `battle_table`, patch set
  `hwaoi_battle`, switched on only while a value is not `same`); menus, the map and the bindings of the device's
  buttons to game buttons stay as they are. A button that another battle action keeps does both, so moving dodge to
  R wants special actions moved too (`BATTLE_B=r BATTLE_R=zr`). The pictures that only battle uses follow
  (`runtime/hud_prompts.c` `plan_battle`: the battle HUD's sheet and the skill wheel's sheet, where a moved button's
  disc gets the picture of the button that does its actions, as drawn for the device, or the game's own look when it
  keeps the game's pictures); the glyph set, which the menus share, keeps every button's own picture, and so do the
  camp's three-disc wheels and the second wheel sheet. The battle's list of hints names the moved button: the game's
  guides read their icon codes at main+15d641c through two tables (patch set `hwaoi_guide`, `runtime/ov_input.c`
  `guide_icons`), the battle's for the labels only battle guides show and the menus' for the rest, which also turns
  the menus' confirm and back icons (`CONFIRM_BUTTON`).
- **Mapping tools** (DS4Windows, DSX, Steam Input, reWASD, JoyToKey): they can send keys or mouse motion while the pad
  is used, for a touchpad, a gyro mouse or a button mapped to a key. Those keys must not make the keyboard the device
  in use, or the menus' confirm and the pictures would flip back to the keyboard's at every press (GitHub #18). The
  game takes keys pressed within 250 ms of the same player's pad input (`KB_WITH_PAD_KEYS_NS`), and mouse motion
  alone once a pad was used, as the pad's: they still act, and the pad stays the device in use. The log says so once
  per kind (`input: keys together with a gamepad's input`). A key pressed on its own later switches to the keyboard
  as before, and so does a mouse button.
- **The game's own button pictures** (its hints, tutorials and HUD) follow the device in use: `BUTTON_PROMPTS`,
  *Buttons shown in the game*, engine `runtime/hud_prompts.c`. The game keeps them in three textures: its glyph set,
  a white mask it tints, for hints, tutorials and most of the HUD; the battle HUD's own sheet, with copies of the
  four face buttons, a stick click, R and ZR (the discs of the skill wheel's buttons that have a skill); and the
  skill wheel's sheet, where the four letters are part of the wheel's dark discs. When one of them goes to the
  graphics card, the pictures that are wrong for the player are drawn again in it, in the game's style and with our
  own drawings only (discs, boxes, strokes, letters of Roboto Medium): nothing is copied from the game or from a
  controller's maker, and the game's files and memory are not changed.
  - `auto` (default): the pad used last, each game button shown as the button that does it: the letter or sign
    printed there as SDL reports it (A B X Y, cross circle square triangle), LB / RT or L1 / R2 for the shoulders,
    the two menu buttons, and the dots that show where a face button is. With the keyboard and mouse in use: the
    key of each game button, the four keys that move for the left stick and the mouse for the right one.
  - `xbox`, `playstation`, `nintendo`: one maker's buttons for a pad that reports another (a PlayStation pad behind
    an Xbox wrapper). `game`: the game's own pictures.
  - A Switch controller with the game's own buttons changes nothing. Pictures are redrawn by group (the four face
    buttons, the four shoulder buttons, plus and minus), so one style is never mixed inside a group. A binding or a
    setting changed in the game's menu shows at once, with no restart.
  - Not followed: the drawings of a whole Switch controller the game has, the stick and d-pad pictures on a gamepad
    (they look the same on every maker's pad), and player 2's own pad: one texture serves both players and shows the
    device used last.
  - Each texture is known by its SHA-256, so only this game version's are touched (`sheets` in `hud_prompts.c`,
    with the place of every picture; `engine/source/tests/hwaoi/test_hud_prompts.py` draws them without the game).
  - The tutorials' pictures are screenshots of the game (1024 x 512, the picture in a 768 x 432 corner) with its
    button discs in them: the hints' cream discs, the item bar's dark discs, the skill wheel's, the combo list's, a
    menu's plus, the character wheel's arrow disc, and the HUD's group of four, where the buttons without a skill are
    letters without a disc. `runtime/hud_prompts_shots.h` lists 159 of them, each language's, by the SHA-256 of their
    blocks, with 543 discs and 82 plain letters: centre, radius, the button, and the colours of the disc, its sign and
    around it, measured in the game's own pictures by a search of every tutorial picture of the player's dump
    (TUTORIAL-SHOTS research tools; nothing of the pictures is in the repository). A disc to draw again is painted over
    in colour, its blocks encoded again. Not done yet: the shoulder buttons' rounded boxes (ZR on an item, L and R),
    the skill wheel when all four of its letters are dim, and pictures of a whole controller.
- **Players**: `PLAYER1_DEVICE` / `PLAYER2_DEVICE` = `auto | keyboard | none | pad:<SDL GUID>:<k>`, k counting the
  connected pads of that GUID from 0 (`runtime/input.c` `pad_value`). Launchers up to 0.1.2 counted from 1: the game
  still finds the pad such a value meant when it is the last of its model. A pad chosen on its cable is found over
  Bluetooth too, and the other way (SDL's GUID contains the connection): the first free one of its model. The launcher's
  *Controls* page shows each device with the player it is and assigns it with one button.
- **A gamepad that drops** (`runtime/input.c` `assign`): a connected gamepad keeps its player. While the game has two
  players the place of a dropped one waits for it, or for another gamepad that connects; with one player another
  connected gamepad takes over at once. The one that comes back (known by its serial number, else its model) gets its
  player again, unless the one that took over has been used since. When two players are chosen in the game with one
  device, a notice says what to connect.
- **Steam's gamepads** (a Steam Deck's own buttons, Steam Controllers, the HORIPAD for Steam; SDL's type `steam`) have
  Xbox names and the bottom button confirms. `runtime/input.c`, `runtime/ui/binds_page.cpp`, `gamepad.rs` and
  `controls.ts` each say whose buttons a pad has and who plays with it; `tests/hwaoi/test_controls_mirror.py` compares
  their answers.
- **The Controls page** (launcher, `src/lib/pages/Pads.svelte`) and the game menu's Controls page list the
  keyboard and mouse and every connected controller, with what each has. What the launcher says about the game
  (who plays with what, where each game button is, the default keys, whose buttons the game's pictures show) comes
  from `src/lib/controls.ts`, a mirror of `runtime/input.c`, `runtime/input_map.c` and `runtime/hud_prompts.c`:
  change both sides together. The settings are shared by every
  controller; a controller only lists the ones it has the hardware for.
- **Not used by the game**: touchpads, controller lights, the Home and Share / Capture buttons. Back buttons
  (paddles) have no game button until the player gives them one in the game menu.
- **Motion** (`MOTION`): the gyro and the accelerometer of a pad run only while the game has its six-axis sensor started
  and the setting is on; turned off, they stop.
- **Rumble** is on in Age of Decomp (`HWAOI_RUMBLE=1`; the upstream launcher forces it off). Strength 0–300 %,
  curve, Xbox trigger rumble in *Controls*.
- **DualSense haptics** (`dualsense_haptics`, off by default, experimental: no DualSense here to try it on). The game sends
  each hand a low and a high note, each with a strength and a pitch; every other controller gets them as the strength of two
  motors. With it on, the DualSense's own two coils play the notes: by cable through the controller's sound card (channels 3
  and 4 of 4), by Bluetooth in output reports, 94 a second while something plays. The plain rumble is off meanwhile and comes
  back when they do not work; the log says which (`haptics on (its sound card)`, `haptics on (Bluetooth)`, `no haptics (…)`).
  *Vibration strength* 130 % is their full strength. Two DualSense controllers on cables keep the plain rumble: nothing says
  yet which sound card is whose. After [RenHDrum](https://github.com/trzz1214/RenHDrum) by Three-Dola (MIT).
- **While the game runs** the compiler gives the game exclusive input. The game reuses the compiler's open Switch 2
  Bluetooth connection through private pipes. A game launched directly opens its own connection.
- **RecompLauncher**: `RECOMPLAUNCHER_PAD` supplies an Xbox or PlayStation default before SDL detects the real
  controller. Gamepad input follows window focus by default so the launcher overlay can use the pad.

## Test matrix (fill in with real hardware — task C-5)

| Pad | Windows USB | Windows BT | Linux USB | Linux BT | Tester |
|---|---|---|---|---|---|
| Switch 2 Pro | ✅ 2026-11-17 (maintainer): SDL Switch 2 driver, rumble and motion | ✅ 2026-11-19: detected by the compiler and game; live handoff awaits hardware verification | | | in game |
| Joy-Con 2 pair | | | | | |
| Switch Pro | | | | | |
| DualSense | | | | | |
| DualShock 4 | | | | | |
| Xbox Series | | | | | |
