# What Age of Decomp added to the engine

What this project changed in the engine it imported from hwaoi-recomp (`engine/ORIGIN.md`) and since, with the files, the
switches a developer may need, the measurements behind a choice and the tests. It is one long list in the order things
were added: search it for the file, the setting or the issue you work on before changing something. `AGENTS.md` had it
until 2026-12-23. A `TOTK_` switch is set as `HWAOI_<name>` in the environment or as a line of `hwaoi.ini`.

Add an entry here when a change adds a switch, a rule another part relies on or a finding that must not be lost.

## Which way a memory pool goes to the GPU

`runtime/vk_memory.c`; `tests/hwaoi/test_pool_memory.py` keeps every row, on a made-up card, and
`test_pool_memory_gpu.py` on the drivers of the PC. The log's `mem: limits:` line has what the driver allows, and one
`mem: the pool of 4655 MiB at ...` line each way taken and why (again when it changes). For the game's large pool:

| PC | Way |
|---|---|
| dedicated card | imported, and a whole or a partial mirror from its first GPU use |
| integrated GPU, Windows, room for an import | imported (`IMPORT_LEAVES` stays free); none of the mirrors' bookkeeping runs |
| integrated GPU, Windows, no room or refused | partial mirror and no other copy (`staged_only`): AMD's driver calls a third of the memory system memory, too little in 24 of 44 public reports. Mirrors go on at the next submission's start |
| Linux 6.7 or newer | partial or whole mirror and no other copy |
| no write watch (`plat_mem_watch`: Linux before 6.7) | imported, on an integrated GPU counted against all of its heaps |
| none of these can be made (a driver without buffers over 4 GiB, no sparse buffers) | shadow storage, and where that fails too an import whatever spoke against it (`import_last`) |

- To see an AMD integrated GPU's way on any card: `MEMORY_CLASS=uma IMPORT_PART_MB=2048 HOST_BUDGET=5426`.
- Within a submission a pool's bytes have one way: what the GPU writes into a mirror is in the pool's own buffer only at the
  submission's end. An access a partial mirror cannot hold sends the whole pool to its own buffer, at once when the
  submission has not written into the mirror, else between two commands (`partial_refused`, `vk_mem_give_back`), and the
  mirror rests for `REST_SUBS` submissions. The random work of `test_pool_memory.py` finds any other way out.
- What the GPU writes into a mirror comes back at the submission's end and is reported at its fence with
  `vk_gpu_wrote_back` (`vk_mem_gpu_wrote` returns 1; `note_written_back`, `note_gpu_write`'s `back`): the texture cache
  hears of it (`gpu_told`), the mirror's next sync does not copy it in again. Reported as a CPU write up to 0.4.6, a sky
  battle's compute shaders (a guarded storage buffer of 400,000,024 declared bytes, about 1.6 % of its pages changed)
  sent 400 MB back and the same 400 MB in again every frame (GitHub #167; `tests/hwaoi/test_mirror_write_back.py`).
- A range of 8 MiB or more that a submission wrote into a whole or partial mirror (not a staged one) goes back by changed
  4 KiB pages (`vk_wbdiff.c`, `shaders/wb_diff.comp`, `vk_memory.c wbd_plan`): a 128-bit sum per page on the GPU, compared
  with the page's sum after the last pass, and only the pass's byte ranges of a changed or invalid page are written. A
  pool keeps up to 4 tracks of pages with their sums; the prologue's copies into the mirror invalidate the pages they
  cover (`wbd_invalidate`), which is what keeps a valid page's mirror bytes equal to its guest memory. Ranges that share a
  page go into one pass (two passes would compare the page twice), at most 4 of them; windows stop at the storage buffer
  range (1 GiB at most) and at an import's parts. A fresh track's first pass takes the sums alone and its ranges go back
  as a buffer copy. The shader's writes into guest memory go over PCIe and must be 16 bytes a thread side by side: a
  first version's 4-byte writes 32 bytes apart took 8 s for 464 MB and about 100 ms for the 5 MB a frame of the sky
  battle changes. `TOTK_WB_DIFF_MB=<n>` (a test switch): ranges of n MiB or more, 0 none.
  The `mem: mirror frame` line says the passes, the bytes they compared and the pages they copied
  (`tests/hwaoi/test_wb_diff_gpu.py`).
- A refused allocation of a staged mirror frees memory before it costs shadow storage (`page_again`: unbound pages, unused
  ones, a whole mirror), and one of transient memory never makes a command run again (`mem_short` against
  `vk_mem_refused`: walk would run a whole called command buffer twice).
- A whole mirror is made and given back by one commit rule (`growth_counts`, A-206): what Windows' page files can still
  grow by counts only on a card with no partial mirror, in `mirror_commit_room` and in `crowded_now` alike; a card with
  partial mirrors weighs the commit limit alone, and gets a partial mirror where a whole one would need the page files to
  grow (0.4.6 made a whole one there and gave it back a second later). `test_mirror_commit_budget.py` checks that nothing
  it makes is given back for the commit at once.
- `vkQueueBindSparse` out of memory: the binds go again in pieces (`sparse_again`). A page refused alone for `BIND_TRY_NS`
  ends the game: its commands are recorded, and zeros from there would go into the game's memory.
- The completion thread never waits for the upload lock (`vk_mem_collect_try`): who holds it may wait for the callbacks of
  every submission on its way (`stage_settle`). A value is done before what was retired for it is freed: who waits for a
  value to get memory collects itself (`finish_and_collect`). What is retired when nothing is on its way goes with the end
  of the next submission.

## Everything else, in the order it was added

What we added to the engine before and after the import, with the switches a developer may need: Linux x86-64 build in
`compiler/backend.py`; SDL HIDAPI hints for every supported pad; the menu on a synthetic Vulkan scene
(`tests/menu_preview*`, no game needed); the menu redesign "Seal of the Imprisoned" (`runtime/ui/`, Inter + Cinzel
embedded) in English, Italian, Russian and Simplified Chinese (`MENU_LANG`); the menu's own layout checks, which
`tests/menu_preview_test.py` fails on (`menu.cpp`: the side bar's tabs under the version line, its two tab hints over each
other, a description or the status line cut), the side bar's title left out where the tab hints leave it no room and
the hints drawn smaller where they would touch, and the tab hints of a pad SDL knows by no maker named as the game's HUD
names its buttons (LB, LT, LS: `binds_pad_hint`; the bindings page keeps the words); the present scaler's third choice, `UPSCALER=lanczos` (`runtime/shaders/lanczos.comp`, our own Lanczos-3 with full anti-ringing, no RCAS; `vk_fsr_record` returns 2 for it and the performance overlay says Lanczos; `--probe-present-color` checks it against a reference in doubles, `test_present_color_gpu.py`); Age of Decomp's name in everything a player
reads; the integrated Windows Bluetooth input (`runtime/aod_nintendo.c` + `apps/nintendo-bridge`); controller button
images and each maker's button names; foreground-only input; volume up to 300 %, mute in the background, audio latency,
the silent sample clock without an audio device; 30, 60 and, experimental, 90 and 120 FPS for players (every game is built with the rate profile; its patch sets are on in every game since 0.4.6, see the end of this file: `patches.c`, `frame_rate.c`, `recomp/patches-hwaoi196608-rate.txt`); the setup step's shader preparation (`compiler/backend.py prepare_shaders`: `hwaoi --prepare-shaders` on the shader-answers.bin / shader-programs.bin the game recorded in play, kept across builds; a first build has none); compute pipelines and stage libraries that take the driver 250 ms or more named in the log wherever they are built (`vk_pipeline.c build_slow`; a dispatch's own wait: `cs_slow`; GitHub #83, #85) and `TOTK_PIPELINE_COLD=1`, which gives every shader module an unused constant new to the process so the driver compiles it as on a player's first start after an update (`runtime/spirv_cold.h`, `tests/hwaoi/test_spirv_cold.py`; with `--prepare-shaders` it times every prepared variant, and pipeline-cache.bin is left alone); two guesses prefetched for a compute program at its registration, all buffers and typed (slots 0 and 1 unsigned buffers, 2 a 3D texture, 29 a signed buffer), the second only when the first translation read a slot where they differ, and two shaders per code in the alternate table (`vk_exec_program_registered`, `gfx_shader.c` `alt_put` / `alt_get` / `also_needed`, `tests/hwaoi/test_prefetch_variants.py`; GitHub #83, #85); a shader met for the first time without a stop (RecompLauncher report 171357, GitHub #129): the stages of programs a command list binds for the first time go to the translators when its recording ends, with the vertex formats, targets and textures the list gives them (`runtime/vk_ahead.c`: `vk_ahead_new` at nvnCommandBufferBindProgram, `vk_ahead_recording` at EndRecording; `gfx_shader_ahead`, behind what draws ask for and before the guesses: `XQ_DEMAND`, `XQ_AHEAD`, `XQ_GUESS`), then their stage libraries (`gfx_shader_ahead_ready`) or their compute pipeline, before the other compute pipelines, which are built the largest first (`csp_next`); `xlate_prefetch = 0` or `XLATE_AHEAD=0` off. The shaders real play is known to use are made while the title loads: `runtime/vk_known.c` knows them by a hash of
what the game registers (`vk_known_list.h`, 860 stages in 2,051 uses: numbers and state only, no game code; the story's
missions recorded on 2026-12-14, 23 Challenges battles of every level group on 2026-12-24), with the
answers their translation asked for, so also a compute program that fits neither guess is right (`KNOWN_SHADERS=0` off).
The list is made by `tools/known_shaders.py --map <KNOWN_MAP files> --build <build folders>` from what the game records
beside its executable in play: add to it after playing something new, and after a change of the translator's input hash
start it again with `--fresh` (`tests/hwaoi/test_known_shaders.py`). A prepared shader also serves answers that differ only in name (`types_agree`; when none fits the log names the slots: "was prepared with other answers"), and those it was made with are what is recorded as met. A translator the game waits for runs at normal priority (`svc_raise`, `plat_child_priority`), up to three are started and warmed at boot (`gfx_shader_ready_start`), and a thread of its own writes a translation's cache files (`files_queue`; the exit gives it 3 s, `gfx_shader_files_flush`): eight disk waits a shader. The scene's size is that of the largest colour target with a depth target as large (the 2048x2048 shadow map took its place at 1080p and 1440p), and a new pass at a quarter of it or more shares the 250 ms of waiting a frame (`runtime/vk_oneshot.h`). `tests/hwaoi/test_shader_first_use.py`, `test_recorded_draws_ahead.py`, `test_oneshot_passes.py`; automatic builds with all processors but one in eight (`tools/hostmem.py build_threads`, used by `recomp/gen.py` and `tools/build_game.py`; the memory checks still lower it) below normal priority (the setup's job object in `prepare.rs`, `nice 10` on Linux), and generated units of 4 MiB or more compiled with LLVM's loop rotation, machine sinking and block placement turned down (`build_game.py LARGE_UNIT_FLAGS`: 1.0.3's main_0163.c is one cold game function of 100,473 lines, 278 s at plain -O1, 107 s so); the Ampere lowering's additions for GitHub #13 (`runtime/third_party/eglantine/.../ampere/lower_to_maxwell.h`, each marked "Age of Decomp": the warp state save 0xf55 / write 0xf56 around quad shuffles, F2F from a constant or a uniform register, .NDV on FSWZADD and on a general TEX, MOV with a quad lane mask through the lane id; `tests/hwaoi_ampere_lowering.cpp`; a census of all 101,235 NVN 2 stages of the game's G2S packs through the lowering takes 22 s: `plan&activity/research/tools/shader-census/`); keyboard and mouse defaults for a PC (`input_map.c DEFAULT_KEYS`, mirrored in the launcher's `controls.ts`: left button Y, right button X, Space B, Left Shift and Z ZL, middle button and C the right stick's click); the character wheel's arrow discs redrawn as keys (`hud_prompts.c G_ARROWS`); the rumble rows' preview (`input_rumble_preview`, the launcher's `rumblePreview`); the motion row greyed without a gyro; a GPU QUADS indirect record left unconverted is logged and drawn as nothing instead of rt_fatal (`vk_quad.c block_done`, GitHub #16); the GPU pool's VRAM mirror weighed against Windows' commit with the page files' growth room (`plat_commit_growth_mb`, GitHub #15: device-local memory is charged to the commit 1:1) and the player's choice `memory = auto|mirror|import` (catalogue "Memory for the game's graphics data"); a pool whose whole mirror does not fit (the game's 4.6 GiB pool on a 6 GB card, GitHub #74) gets a partial mirror instead, a sparse buffer with device-local pages of at least 64 KiB (RADV's are 4 KiB) bound where VK_MEM_USE / VK_MEM_PICK say an access reads or writes (both take its size), unbound least recently used when the VRAM room is full (what is left over is bound anyway: a submission never mixes the mirror and the imported buffer for one pool, but where a page cannot be allocated or for the indices of an indexed indirect draw that lie in no NVNbuffer, `vk_mem_use_unsized`, which read the imported buffer unless the GPU wrote into the mirror there in that submission); an access that names no length (an indexed indirect draw's indices, a storage or vertex buffer bound with size 0) ends with the live NVNbuffer its address lies in (`nvn_live_bufs.h`, fed by nvnBufferInitialize / Finalize, `nvn_buffer_reach`: the game makes one of exact size for every buffer in its 4.6 GiB pool, about 16,000 in a battle), no longer with the pool or with arguments the GPU has not written yet (GitHub #102, AUDIT A-137; `tests/hwaoi/test_buffer_reach.py`), the binds sent before each part by `vk_mem_sparse_flush` (`vk_memory.c` "partial mirror"; `TOTK_PARTIAL_MIRROR=0` off, `TOTK_PARTIAL_MB` the room, `TOTK_MIRROR_MAX_MB=4000` simulates a 6 GB card, `TOTK_VERIFY_RANGE=<lo>-<hi>` makes `TOTK_MEMORY=verify` compare one range at every submission; `tests/hwaoi/test_partial_mirror.py`); a CPU-visible pool whose host import the driver refuses (the game's 4.6 GiB pool on an RX 6800 XT with 8 GB of RAM and on an Arc B580, GitHub #93) gets the shadow storage of Linux's shadow mode instead of no GPU buffer, and the shadow bookkeeping runs for it alone (`vk_pool_init`, `shadow_any`); with a device-local mirror such a pool, and in shadow mode (Linux) every CPU-visible one, has no shadow at all ("staged mirror", GitHub #99: on Linux the 4.6 GiB pool was three times in memory): the pool waits without a buffer until its first GPU use (`PoolRec.staged` ST_WAIT; `vk_mem_resolve` then gives a span with a pool and no buffer, `vk_mem_backed`, and VK_MEM_USE / VK_MEM_PICK fill it in, so code tests `.buffer` only after them), then the pages the write watch names go into the mirror through transient host memory of 8 MiB chunks (`staged_up`; more than 64 MiB at once, while loading, through one chunk in upload batches, `staged_bulk`), the GPU's writes come back the same way and the submission's first completion callback copies them into guest memory (`stage_done`), and a pool that gets no mirror, or a partial one that cannot hold an access, gets its shadow storage then (`shadow_late`); `TOTK_STAGED_MIRROR=0` = a shadow at once, as up to 0.4.3; on an integrated GPU without imports (a Steam Deck) Automatic now uses mirrors too, partial ones for pools of 64 MiB or more (`UMA_PARTIAL`, GitHub #92: its GPU took 51 to 113 ms a frame reading the shadow and 17 to 30 ms with a partial mirror); `TOTK_SHADOW=1` gives Windows Linux's layout, with `TOTK_MEMORY_CLASS=uma` a Steam Deck's; a shadow is synced from the submission's write-watch snapshots like a mirror, so idle regions freeze (`shadow_sync_pool`), and a copy into a shadow or a staged mirror leaves out the GPU writes of earlier parts alone, not those of the part it is made for (`spend_part`, `vk_mem_part_sent`: the CPU's bytes there were lost up to 0.4.3); a staged mirror's write-back puts only the bytes that differ into guest memory and stamps only their pages (`bring_changed`; the texture cache still hears of the whole range, in a table of its own that the mirror's syncs do not read, `gpu_told`: over 99 % of what came back in a battle was unchanged, the game's append lists of 4 to 8 MiB, and all of it went up again), with `TOTK_WRITE_CENSUS=1` logging per shader what it marks as written and what differs (`write_census.h`); the translator's written flag is right and stays (`tests/hwaoi/test_storage_written_flag.py`); `tests/hwaoi/test_staged_mirror.py`, `test_shadow_sync.py`; a shadow is one host-visible allocation whose mapping must be writable to its end (`plat_mem_writable`: on an RTX 5070 Ti with 621.47 a 5306 MiB mapping of cached system memory had only 4314 to 4794 MiB writable, uncached all of it), made again in each other host-visible memory type when it is not (`shadow_single`), and a shadow over `shadow_chunk` (1 GiB) is first tried as 1 GiB chunks bound to a sparse buffer (`shadow_chunked`: NVIDIA's sparse buffers take device-local memory only, so it falls back there to one allocation); `TOTK_IMPORT_REFUSE_MB=<n>` or `<lo>-<hi>` refuses every pool of n MiB or more (or in [lo, hi) MiB) on any card, `TOTK_SHADOW_DEVICE=1` prefers video memory the CPU can map for it (`tests/hwaoi/test_import_refused.py`; measured on the PC with its 5306 MiB pool refused, under the pool's device-local mirror: the right picture at 60 fps, about 4 MiB a frame copied in and as much written back; an uncached shadow is read back with SSE4.1 streaming loads, `copy_from_wc` after Mesa's util_streaming_load_memcpy: with plain loads that read-back took 12 ms a frame, 41 fps); a pool larger than the device's largest allocation (maxMemoryAllocationSize: 4 GiB less 2 MiB on NVIDIA's drivers up to 590, no limit from 595, as 621.47 on the RTX 5070 Ti here; 2 GiB on AMD's for Windows: 0.4.3 ignored that and gave Radeon cards a whole mirror again, and an RX 6750 XT's driver cut the game's budget and then refused every allocation, GitHub #71) is imported in parts of at most that size, one every half part, so that an access of up to half a part lies in one, or, where those halves leave the card less than 768 MiB of the system memory it may use or the driver refuses one, with 256 MiB in common, and not at all where even those leave less (`import_pool`, `import_layout`: a pool in halves counts nearly twice, 7,727 MiB for 4,655 at AMD's 2 GiB, of 8,153 on a PC with 16 GB; `TOTK_HOST_BUDGET=<MiB>` gives the imports that much, as such a PC), and gets a partial mirror instead of one allocation over the limit (`mirror_create`): `vk_mem_resolve` gives the part an address picks (`import_part`, its offsets its own), the mirror's copies are cut where the part changes (`copy_parts`), and a span on a part goes back to pool offsets on the mirror (`import_span`, `on_mirror`; GitHub #94 and #26: a GTX 1070 Ti and a GTX 1060 lost the device with the game's pool imported whole, and NVIDIA's and Khronos' forums report its drivers of that limit keeping a host import over 4 GiB modulo 4 GiB; `TOTK_IMPORT_PART_MB=<n>` takes n MiB for the limit, 0 none; `tests/hwaoi/test_import_parts.py`), and the copies into the mirrors before a part of a submission have GPU breadcrumbs of their own (VK_CRUMB_MIRROR); a whole mirror has to leave 3 GiB of the VRAM budget (`whole_fits`: 8 GB cards get a partial one) and is given back, a partial one in its place, when the budget or Windows' commit is nearly used up for a second (`whole_crowded`) or an allocation is refused (`vk_mem_refused`, which every allocation made in play passes its result to): the replay does it between two commands and runs the refused one once more (`vk_exec.c give_back`; a draw or dispatch is left out before it is recorded the first time, `vk_exec_leave_out`, and a texture whose upload was put off is not a checked one, `tests/hwaoi/test_refused_command.py`), another thread through `vk_mem_make_room`; `TOTK_ALLOC_REFUSE=<MiB>@<frame>` refuses every allocation from that frame on while more than that is allocated, `TOTK_VRAM_BUDGET=<MiB>@<frame>` cuts the budget (`tests/hwaoi/test_mirror_give_back.py`); VMA's blocks are 256 MiB on AMD's own driver whatever `SMALL_MEMORY_POOLS` says; Streamline's repeated messages limited and the DLSS history mask sent only with `TOTK_DLSS_MASK` (Streamline 2.14 cannot describe R8_UNORM: four errors a frame); colour profiles chosen outside the
game (`runtime/color_presets.h`, with OLED); the menu's Restart (exit code from `AOD_RESTART_EXIT`,
`TOTK_MENU_TEST_SET=<frame>:RESTART=1` in tests); `RENDER_SCALE=game` = the game's own 1600x900 path (elsewhere the scene is as large as
the output, and a menu's 3D picture is then read through its sRGB view, main+1c98b68 in set `hwaoi_display`, GitHub #98); NVIDIA DLSS and
DLAA through Streamline on the temporal path (`TEMPORAL=dlss`, `DLSS_QUALITY`; `runtime/vk_dlss.c`, `aod_dlss.cpp`, MIT
headers in `runtime/third_party/streamline/`; the signed Streamline DLLs in `<exe>/streamline`, the player's
`nvngx_dlss.dll` there, in `<exe>/ngx` or at `TOTK_DLSS_NGX`; never ship nvngx; on the linear picture DLSS gets the game's
own exposure, GitHub #128: `vk_temporal.c game_exposure`, `TOTK_DLSS_EXPOSURE=auto` without); what DLSS and FSR share in
`vk_temporal.c`: a new history at a cut, after a film or a loading screen (the limits, 1.5 times the fastest a battle's camera went
in our logs, are the `HWAOI_CUT_*` of `hwaoi_temporal_scene.h`; `TOTK_TEMPORAL_LOG=1` says each and every 600 scenes how near to
them the camera came), a rest and another try after a failure (`trouble`; `vk_temporal_upscales` is what the menu shows), and
below the output size log2(scene / output) more LOD bias for the scene's 2D textures (`VK_TEMPORAL_LOD`: the bias of the draw is
in the keys of both descriptor memos of `vk_exec_draw.c`, and a new memo needs it too; `TOTK_UPSCALE_LOD=<n>` adds n, -1 is what
NVIDIA and AMD recommend, `none` leaves the bias out; the frame dump prints the bias in use;
`tests/hwaoi/test_temporal_history.py`, `test_scene_lod_bias.py`); FSR 3 told what moves by itself (`vk_temporal.c
fsr3_step`, `temporal_reactive.comp`; not FSR 4, not DLSS; `TOTK_TEMPORAL_REACTIVE=0` off): it holds its history loosest where no motion
is told, so with a still camera characters and names were cut into slices; the stencil's characters get its two masks, names and
markers, drawn over the finished picture, go past it and are put back at the output's size (`test_fsr_reactive_gpu.py`, with AMD's
own library where it is found); two players' battle, a whole scene for each
in every picture, one after the other, both in the upper half of the same targets (viewport 0 0 1706 480 of 1706x960; the
grading's scissor then says whose half of the picture a scene goes to, and one EASU scales both together): each has a run of its own,
camera, motion, last depth, jitter, history, cuts (`vk_temporal.c Run`, `scene_place`), with a Streamline viewport or an FSR
context each, and the second one's goes when one player is back; frame generation, which takes one camera a frame, rests
(`test_dlss_players.py`; the log counts the pictures of two players and each one's new histories); NVIDIA DLSS frame generation up to
6x with Reflex through the same Streamline (`FRAME_GEN=off|2..6`, with or without an upscaler; the swapchain and the
present are Streamline's then, each game frame has a number for its token, depth and motion vectors come from the
temporal path, the player's `nvngx_dlssg.dll` is found like the DLSS file or at `TOTK_FRAME_GEN_NGX`; frames are
generated only while the game's window is in front, so a test brings it there; `TOTK_DLSS_LOG=verbose` logs what DLSS-G
does every two seconds; never ship `NvLowLatencyVk.dll`, NVIDIA's SDK licence); `OUTPUT_RES=auto` (the screen's size
when the graphics card has the memory, `runtime/resolution.c`); the swapchain made again when the window changed size
while it was created (`gfx_present.c`), each new one a line of the log with its reason, once a second at most for a driver that
calls every present suboptimal, and with a new surface when the window lost its own (`tests/hwaoi/test_present_faults.py`);
`EXCLUSIVE_FULLSCREEN=off`, which forbids the graphics driver its own exclusive full screen (GitHub #145, the cause not proven;
`auto` asks for neither the extension nor the structure); a lost device ends the game with 72 whichever call meets it
(`vk_device.c vk_device_fault_report`), with a box when no launcher waits (`dispatch.c rt_fatal`); the game window's own icon; Intel's pipeline cache copied only between
pipeline builds; a fault outside the executable reported with module and frames (exit 71) and a report of every
thread when frames stop, with who holds and who waits for each virtual core first (`TOTK_HANG_SECONDS`,
`TOTK_HANG_TEST=<frame>`); no job of ours makes the game wait in play: idle recording copies are packed without a
lock held and a ring of them is given back on the reclaim thread (`nvn_api_cmd.c pack_one`, `garbage_free`,
`nvn_reclaim.c`, `tests/hwaoi/test_copy_pack_lock.py`), and the state of the game's pages comes from a table in
`platform/win32.c` as on Linux, never from VirtualQuery, which walks the whole run of equal pages, 10 ms a GiB
(`plat_mem_state`, `plat_mem_readable`, `tests/hwaoi/test_mem_state.py`); to find such a wait: `TOTK_PROFILE=<path>` with
`TOTK_PROFILE_SLOW=25`, one dump of every thread's stacks per slow picture; a rebuild from a moved NUP that is the same
copy; other games' save data answered for the data-link bonuses (`linked_saves`); the account of the profile
folder's only save taken when `account.uid` is missing or names an account without one (`runtime/save_identity.c`,
`ov_system.c` `load_uid`); the frame rate overlay under the
game's corner label; the Controls page's connected devices and the device in use (`runtime/input.c` `input_pads`,
`runtime/ui/menu.cpp` `devices_rows`, and its row for `BUTTON_PROMPTS`); every button where a Switch controller has it
on every maker's pad (`PAD_LAYOUT=auto`, `input_pad_layout_pick`; `xbox` = A at the bottom: the game shows positions
in its combo list, dots and skill wheel, so only the first makes the button drawn the one to press); the menus'
confirm on the bottom button of a pad of another maker than Nintendo (`CONFIRM_BUTTON=auto|bottom|right`; patch set
`hwaoi_confirm`: the game's button check main+141debc answers its confirm action 9 with back's row 10 and the other
way, and its button guide main+15d52c0 swaps the ^00 / ^01 icons except under the battle labels (set `hwaoi_guide`: the
icon code read through the menus' or the battle's table, `ov_input.c guide_icons`, which also shows moved battle
buttons in the battle's hints), the map's
cursor hints main+18eaa1c take icon ^01 and the controls panels' "button of an action" main+155c6ac swaps 9 and 10 too;
`input.c input_confirm_bottom` switches it at every controller read; `plan&activity/research/confirm-back.md`); battle
buttons of their own (`BATTLE_A|B|X|Y|L|R|ZL|ZR`, GitHub #20: patch set `hwaoi_battle` at main+141dfa4 reads a battle
row's pad button, groups 0x2d and 0x2f of table #46, through 32 bytes at page +0x200 that `ov_input.c battle_table`
writes; `input.c input_battle_button` is the one reading of those keys, and `hud_prompts.c plan_battle` draws a moved
button's picture on the battle-only sheets, the HUD's and the skill wheel's; the glyph set keeps its own); the infinite rupees cheat (`CHEAT_RUPEES`, GitHub #65: set `aod_cheat_rupees` leaves out the store of the 9 inlined rupee spends, `str w9, [x8, #8]` after a clamp to 9,999,999; the 6 adds stay); the infinite health cheat (`CHEAT_HEALTH`, GitHub #65: set `aod_cheat_health` makes the health setter main+11c59a0 store the maximum (+0x54 of the unit's 0x74-byte entry) at +0x4c for a unit a player controls and, at its other exit, for a kind of 3 or less in the team's list, w10, chosen without flags; enemies are kind 4); the infinite battery cheat (`CHEAT_BATTERY`, GitHub #65: set `aod_cheat_battery` makes the device cost function main+11c9c90 store max(new, the battery it read into s1) at main+11c9e94, the battery a f32 per player at +0xfc of a battle object, 300 a cell); the camera speed (`CAMERA_SPEED` 60..300 %, GitHub #19: patch
set `hwaoi_camera_speed` multiplies the turn rate the battle cameras give their stick readers main+1e9d320 / 1e9d700
by the float at page +0x220, `ov_input.c camera_rate`; the stick itself is not scaled); the game's own
button pictures drawn again for the device in use and its
bindings (`runtime/hud_prompts.c`: the game's three textures with button pictures, each known by its SHA-256 (its
glyph set, the battle HUD's sheet, the skill wheel's sheet, whose letters are colour in the wheel's discs), are redrawn when
`vk_texture.c` uploads them and again when the device, a binding or `BUTTON_PROMPTS=auto|xbox|playstation|nintendo|game`
changes; the tutorials' 1024x512 screenshots with button discs in them too, 159 pictures by SHA-256 with 625 discs and
plain letters and 50 dark ZL / ZR badges (found from three of them, `badges.py`) in `runtime/hud_prompts_shots.h`, made by the TUTORIAL-SHOTS research tools from the player's dump
(`plan&activity/research/tools/tutorial-shots/`), painted over in colour and their BC3 colour blocks encoded again; our own drawings and Roboto Medium only; `tests/hwaoi/test_hud_prompts.py` draws them without the game, and
`TOTK_TEST_PAD=0,0,0,0` gives a real start a gamepad (`TEST_PAD=` empty: the keyboard); the rules are in `docs/CONTROLLERS.md`); the 2D layer above
1080p (`recomp/patches-hwaoi196608-display.txt`, set `hwaoi_ui_canvas`: the game's 2D recorder gets its quads,
rectangles and lines scaled by the output's height over 1080 (sets `hwaoi_ui_quads`, `hwaoi_ui_shapes`), and the text
texture the menus share is laid out at the canvas's own scale (set `hwaoi_ui_text`, GitHub #23: main+b2cedc / b2cee4);
`docs/hwaoi/ui-canvas-notes.md`); a picture made between each two of a 30 fps movie (`MOVIE_SMOOTH=1`, GitHub #36: `runtime/movie_smooth.c`, block matching
both ways on the processor, handed over by `ov_movie.c`; `tests/hwaoi/test_movie_smooth.py`; measure a change by leaving
out every second picture of a real movie and making it again); 21:9 and 32:9 game resolutions (2560x1080, 3440x1440,
3840x1600, 5120x2160, 5120x1440; GitHub
#8: the canvas is 1080 high and of the output's shape, `hwaoi_display_canvas`, the map's quads move right by
`hwaoi_display_quad_offset` at page +0xc0, the HUD stays in the 16:9 middle unless `HUD_POSITION=edges`: set `hwaoi_hud_edges` at main+affe80, where a pane's
matrix is built (main+affbc0), moves the battle screen root's parts (a NULL_root with 59 children) and the minimap's frames by side, dx at page
+0x700 from `resolution.c res_hud_live`, GitHub #44; the presented window's three textures,
3840x2160 in the game, are as wide as a wider output, `hwaoi_display_window` at page +0x90, read where the graphics
system's descriptor gets its largest window, main+6fd25c, 6fd974 and 19eb054);
what the game culls with on a wider picture (set `hwaoi_wide_cull`, GitHub #103 and #85: its scene view has a constant 16:9
aspect, so the six calls that build its frustum through main+952c44 get the view's matrix with clip x times page +0x740),
the menus' render-target panes parked left of a 16:9 screen moved out of the wider one (`hwaoi_wide_parked`, GitHub #104:
class vtable main+2762370, at main+affe84, page +0x750) and the fade's pane as wide as the canvas (`hwaoi_wide_fade`,
main+affc9c, page +0x770), the world map's frame at the wider picture's edges (`hwaoi_wide_frame`, GitHub #104: panes known
by their name hashes, moved at main+affe8c and widened at main+affca0, page +0x780), in the same set the bars and the
shade of the preparations before a battle and the shade behind the map's lists (page +0x8c0) and the map left out while a shop's
or the dispenser's full-screen picture covers it (`hwaoi_wide_cover`: main+b04548 marks the frame, main+afe400 gives the
map's pane no children, the frame count from `res_frame`), and the bounds between which a marker counts as on the screen
(`hwaoi_wide_onscreen`, main+160fd1c and main+161056c), all six off at 16:9 (`docs/hwaoi/ui-canvas-notes.md`); the field
of view (set `fov`, GitHub #21: the factor at page +0x3c times the angle where the frustum reads it, main+2cf234, and in
the FOV setter, main+2cf474; the camera update's copy for the projection, main+2e74bc, is scaled only for the cameras
the battle view main+1e98f9c updates (the return address of the update's caller's frame in main+1e99bcc..1e9a330,
page +0xd8), so the Plus menu's 3D model keeps its size; the units' labels have a projection of their own, scaled at
main+84acf8 only when the caller's frame returns to the scene view update, page +0xd0; both take {factor, 1.0} at page
+0xe0); `TOTK_DUMP_TEX` writes
a block-compressed texture's own bytes as `..._blocks.bin`; `TOTK_SWAPCHAIN_TEST=1` resizes the window while its
swapchain is made, to check that case in the log; the recorder thread off on AMD's own driver for every card
generation and an `sfence` before it publishes its progress (`runtime/vk_rec.c`: `VK_RECORDER=auto|0|1`, catalogue
`vk_recorder`; the fence is MKW Recomp's pull request #281, the default DKB Recomp's; not run on a Radeon here); a GPU
breadcrumb per draw and per compute dispatch for the report of a lost device (`DRAW_CRUMBS=1`, catalogue `draw_crumbs`;
`runtime/vk_crumbs.c` keeps a note of the last 65536 and the report lists the unfinished ones with their shaders; a
crumb goes before its command, so one that names N for both codes puts the hang in N or right after it;
`TOTK_DRAW_CRUMBS_TEST=<frame>` writes that list once, with the count of marked dispatches and the last one's line
(`DRAW_CRUMBS_TEST=<frame>` to `smoke_game.py`, which adds `HWAOI_`); VK_AMD_buffer_marker is there on NVIDIA's driver too, so it
runs on this PC); every game module declaring fp32 denormals flushed to zero, as the console's NVIDIA instructions do (.FTZ), on Intel's
Windows driver (`runtime/spirv_denorm.h`, `vk_caps.c ftz32`, `TOTK_FTZ=auto|0|1`: auto = Intel's own driver, 1 = any driver
that can declare it; NVIDIA has no such control and AMD is left alone, rule 11): without it Intel keeps denormals, and the
sky's scattering shader (fs NVN 2 62cf5300038c4195), drawn into the environment cube at a map's load, gave a blue of
39,936 where NVIDIA gives 80, which every lit surface then took (Arrow Lake iGPU, driver 101.9261, 2026-12-24;
`tests/hwaoi/test_spirv_denorm.py`); compute modules for AMD's LLPC compiler (RDNA 3 and 4 on Windows, AMDVLK) with each load of a fixed word
of shared memory behind OpGroupNonUniformBroadcastFirst (`runtime/spirv_shared_uniform.h`, GitHub #81: its LLVM loses a
condition that rests on one, llvm/llvm-project#215745; `VK_SHARED_UNIFORM=0` off, and never on for an NVIDIA card: one
program loses the device there); GitHub #64's test switches `CS_TEST=<NVN 2 names as the crumbs print them>` with
`CS_TEST_MODE=noopt|reconverge|skip` (joined with +): those compute stages' pipelines built again without the driver's
optimiser or with MaximallyReconvergesKHR (`runtime/spirv_reconverge.h`; VK_KHR_shader_maximal_reconvergence is turned on
only in that mode), or their dispatches left out (`vk_exec_draw.c compute_ready`, `vk_pipeline_compute_test`). Imported from upstream pull requests: #20 (@PrimeWalkerVN, AMD RDNA 3 recorder
default) and #22 to #26 (@ripps818: 1440p/4K layout, SMAA, HDR10, FSR 3.1/4, Linux client).

## Since the tenth audit (0.4.6)

- **`hwaoi_load_signal`** (`LOAD_SIGNAL=0` turns it off): a task that sets the loading's "finished" word may end before
  its starter clears that word; the clear now comes first (main+154fd20 / 154fd48, main+1548448 / 1548470).
- **`hwaoi_wide_menu`** (`WIDE_MENU=0`): what menus show behind themselves on a picture wider than 16:9, the abilities'
  strip, the shades that end at a 16:9 edge. `ui-canvas-notes.md` has the panes; a new one is a name hash in
  `resolution.c wide_panes_page`.
- **Two players** (GitHub #140): `COOP_60` (30 or up to 60 updates) and `COOP_ENEMIES` (the mission's limit for one
  player), both chosen in main+11b00c0. With COOP_60 the game starts with the rate sets, and `frame_step_players`
  switches the tick words to 1..2 while two players play. To try it alone: `PLAYER2_DEVICE=keyboard`, the map's left
  stick click, *Split Screen*.
- **`menu_notice(head, text, seconds)`** (`ui/menu.h`): two catalogue texts over the game from any thread.
- **Exit codes**: `rt_fatal_code` before `rt_fatal` (72, the graphics driver stopped), 73 for a second copy on one save
  folder. Each needs its sentence in the launcher and in `release.py`.
- **Saves** (`fs_host.c`): a finished save waits in `save-tx/ready-<n>` with `ready-<n>.txt`, the SHA-256 of itself and of
  the save it replaces; one that cannot be put in place is tried again and told. `rt_fatal` and the crash handler wait up
  to 20 s for a running one. `test_save_commits.py` runs the file on a disk in memory: change nothing there without it.
- **The gamepads' thread** (`input.c pad_main`): every SDL gamepad call is made there; everybody else reads its last
  state and leaves rumble and lights for it. Nothing else may call SDL's gamepad functions.
- **The shader translator's outages** (`gfx_shader.c`): a translator that dies or does not answer is tried again after 5,
  15 and 60 s, one process at a time; what was asked for meanwhile comes back by itself. Its exit code and stderr are in
  the log. `black_picture.h` decides when a picture counts as black and why; `vk_backend.c` asks it every 5 s.
  An outage that four bad programs in a row began: a trial that one of them ends again says nothing about the translator,
  so only such programs wait longer after it, and any other is tried at once (`svc_trial_told_nothing`;
  `test_translator_lost.py` die-row-alone and die-row-late).
- **A child process is made in a job** on Windows (`win32.c child_create`): CreateProcessW lets it run last, and a game that
  ended before that left it suspended for good, with the log and the translator's file open (`test_exit.py`).
- **The hang report** watches from the start on: `HANG_SECONDS` for a picture, nine times that for one step of the start
  (`rt_boot_step` names it).
- **The game's speed below 60** (GitHub #155): the game makes 60 updates of one tick a second and leaves none out.
  Pictures that wait for the screen do not slow it (20 a second: 60 ticks), updates that take longer than 1/60 s do. The
  rate sets are therefore always on (`RATE_UNLOCK=0` off), and `frame_rate.c rate_seen` lets an update last 1 to 2 ticks
  while fewer than 60 pictures a second come; at a steady 60 the words give exactly the game's own arithmetic.
  `SLOW_TEST=<ms>` adds that much work to every update. Measured with the battle's clock (battle object +0x1c).
- **`plat_timer_1ms`** refuses Windows 11's throttling of a process without a visible window.
- **Mailbox pictures on the monitor's refreshes** (GitHub #154, `runtime/present_align.h`, `nvn_api_obj.c align_grid`):
  with *Fast* (mailbox) and a frame limit that is a whole number of refreshes (60 at 60 or 59.94 Hz, 30 at 60 Hz, 60 at
  120 Hz) the pacer's slots go on the refreshes the desktop compositor counts (`plat_display_vblank`, Windows:
  DwmGetCompositionTimingInfo; none on Linux) and the back end holds each picture until `ALIGN_MARGIN_NS` (2 ms) before
  its slot (`PresentJob.hold`, `nvn_present_aligned`); a picture made after its slot goes out at once, as before. The
  compositor's grid is used only when its refresh is the window's monitor's. `TRACE=present` logs where each host present
  fell among the refreshes (`gfx_present.c vb_note`) and, every 300, how many came 0, 1, 2 or more refreshes after the one
  before. VK_KHR_present_wait is no display time on NVIDIA's Windows driver (it returned 1 to 6 ms after each present,
  with FIFO too). Tests: `tests/hwaoi/test_present_align.py`.

## What a setup after an update reads and compiles again

`compiler/cache.py` (`Hashes`, `prepare_tools`, `compiler_stamp`), `compiler/backend.py`, `tools/build_game.py`;
`tests/hwaoi/test_compiler_cache.py` and `test_build_speed.py` keep it. Research and timings:
`plan&activity/research/rebuild-on-update-2026-12-26.md`.

- `work/file-hashes.json` in the game folder remembers the SHA-256 of every file a setup hashed, with its size,
  modification and change times and file ID (as git's index). A file with the same four is not read again; a file
  modified less than 2 s before it was hashed is not remembered. It answers for the copies in the game folder (the
  compiler, the sources, the 665 MB of generated C), which an update leaves as they are; the bundle of a new release is
  all new files and is read once. A deleted or unreadable record only means that every file is read.
- Two stamps in `work/toolchain`: `identity.json` (llvm/, deps/, Ninja) for the runtime's objects, `compiler.json`
  (llvm/ alone) for the 365 objects of the generated code, which include only runtime/cpu.h, simd.h, simd_fp.h and the
  compiler's own headers (`ninja -t deps`). New SDL, Vulkan, VMA or zstd files recompile the runtime, not the game.
  A copied compiler that had been damaged and is put back gives a new `compiler.json`: the game code is compiled again.
  The first setup that makes `compiler.json` on a game built by an earlier version gives it the time of `identity.json`
  when the compiler is the same, so Ninja does not compile the whole game for a new file.
- Measured on the developer's PC (20 threads): a forced regeneration, disk cache cold, took 110 s, 65 s of it reading
  unchanged files; a setup with nothing to do takes about 12 s, 2 s of it resolving the bundle's 8,900 paths, each once.
- Not done: a narrower generation key. `tools/hwaoi.py` is in it and changed in almost every release, but always together
  with the code patches, which change the generated C anyway; the key must keep covering what it writes beside the C
  (`hwaoi-input.json`, `expected.json`). The game code as its own library is in `TASKS.md` (REBUILD-LESS).
- `recomp/gen.py` keeps a `chunk-cache.json` per module: each chunk's key (`chunk_key_of`: the generator's sources, Python
  and numpy, the module's bytes, base and function starts, the chunk's functions, the patch sites and spin waits in its
  address range with every patch set, the page, the emitter's options) and the size and time of its file. A chunk with
  the same key and file is not lifted again. Code patches stay in the generated C (`if (rt_patch_on[set])`: a
  replacement must be compiled), but a patch change now lifts and compiles only its chunk. Checked on the real game:
  one site's word changed through the whole setup gave 3.6 s of generation instead of about 30 and one chunk compiled;
  removing a site by hand lifted 1 of 362 chunks in 3.3 s against 27.8 s for a full lift, byte for byte the same, and
  putting it back gave the first files again. A change of the generator itself lifts every chunk.
  `tests/hwaoi/test_gen_chunk_cache.py`.
- The runtime comes prebuilt: `tools/engine.py stage_runtime_lib` compiles runtime/ with the bundle's own compiler,
  libraries and flags into `runtime-lib/libtotkrt.a` and `libtotkrt.json` (the hashes of its sources, the portable
  flags, the compiler's version). A player's setup copies both to `work/toolchain/runtime-lib/` and passes
  `--runtime-lib` (backend.py, hwaoi.py); build_game.py then compiles only the install-side files and `modules.c` and
  links the library whole (`--whole-archive`: the runtime's weak defaults). `install_side()` finds them by their
  includes: a source that includes `layout.h`, `patches.h` or `romfs_config.h` (`GENERATED_HEADERS`), also through a
  runtime header, compiles per install, so the library holds no game-derived data. In 0.4.8 that is `romfs.c`,
  `patches.c`, `ov_zstd.c`, `frame_rate.c`, `loader.c`, `memory.c`, `romfs_probe.c` (the old fixed list had the first
  three). `library_mismatch()` refuses a library from other sources, flags or compiler: runtime/ then compiles here, as
  without one. Measured: an engine-only update in 7.4 s with no compile (0.6 s link); the game started and closed
  normally. Linux: the bundle's LLVM has no llvm-ar, so stage passes the developer's `toolchain/tools/llvm-ar` (`--ar`).
  `tests/hwaoi/test_prebuilt_runtime.py`, `test_compiler_cache.py` (the bundle's library is linked).

## Since the eleventh audit (0.4.9)

- **The sound's lead** (`audout.c out_watch`, GitHub #193): two of what the system takes at once plus a guest buffer. SDL's
  period says only what was asked for; under PipeWire several of SDL's buffers go together. What a tick later than 6 ms saw
  does not count, nor one or two large blocks in 5 s. The log says it: "the system takes N frames at once".
- **Films on wide pictures** (`film_fit.h`, `vk_exec_draw.c film_draw`, GitHub #194): the game's copy of a film over its
  scene (up to 6 vertices, one texture of the last film's size, no depth, a target as large as the pass) gets a viewport of
  its own shape and black sides.
- **A draw's descriptor inputs** (`rs_list`) must name every handle `bind_resources` reads, buffer textures too:
  `BIND_SKIP=check` stops at a skip that was wrong.
- **`aod_cheat_materials`, `aod_cheat_exp`** (`CHEAT_MATERIALS`, `CHEAT_EXP` = 0, 2, 5, 10; GitHub #189): the words at page
  +0x224 and +0x228 (`patches.c`). The addresses are with the sets in `patches-hwaoi196608-display.txt`.
- **Generated files after a power cut** (`cache.py drop_unverified`, state key `generated_checked`): before the generator
  runs, files that differ from the record are deleted, because its chunk cache trusts size and time. `gen.py`'s own text is
  part of every chunk's key: a change there makes every player's game translate again.
- **Large textures by their written rows** (`tex_rows.h`, `vk_texture.c upload_rows`): an uncompressed 2D texture of
  256 KiB or more, one level, one layer, whose storage was written since its last upload gets the rows of those pages only
  (`vk_mem_changed_spans`, after `vk_mem_changed_snap` made the snapshot). Everything else is uploaded whole.
- **A texture is known by its content, not by its slot** (`vk_texture.c TexName`, `vk_texture_slot_token`): the game (KTGL)
  registers every texture a draw binds in the next slot of a ring of 32,768, 1,400 to 3,000 times a frame in a battle, while
  the whole ring holds 130 to 1,000 different ones. Slots with the same texture and view share one name, its serial is in the
  token, and everything the replay keeps of a texture (`TokenEnt`: type and subresource, `TexDescEnt`: descriptor) is kept
  under the token, never under the handle. The token is one word, read without the texture lock
  (`tests/hwaoi/test_slot_token.py`: `slots_gen` is bumped after what changed, in `tex_gen_bump` and `descriptor_registered`).
  Since slots share tokens, the answer of a lookup is kept only when the slot, asked again under the lock, still has the token
  that was read before (`type_kept`): a registration can come between. These memories last from
  one submission to the next: `descriptor_state` looks at `vk_mem_pool_gen`, not at `vk_mem_gen`, which counts submissions.
  `SHADER_MEMO=check`, `TEX_MEMO=check` and `BIND_SKIP=check` compute every kept answer again and stop at a difference.
- **Uniform blocks as of the submit call** (`vk_usnap.c`): the game rewrites about 62 KiB of them in every frame of a battle
  (seen in Ambush in the Depths) before the GPU is done with them, from 1 ms after `nvnQueueSubmitCommands` returned. The replay on the submitting
  thread is safe, since the call returns after it, and lets the recorder make the copy (`rec_copy`,
  `tests/hwaoi/test_recorder_copy.py`); `REPLAY_ASYNC=1` takes the copy before it queues the submission (`vk_usnap_take`,
  GitHub #195, `tests/hwaoi/test_usnap_at_submit.py`), and the blocks the replay reads itself, the camera among them, come from
  that copy too (`vk_usnap_read`).
- **Where the replay's time goes**: `TOTK_PROFILE=<path>` with `TOTK_PROFILE_REPLAY=1` samples the thread that replays the
  game's submissions, `TOTK_BIND_STATS=1` counts what is looked up again, and the log's `perf: … gpu avg` line has the draws
  and dispatches of a frame.

## Since the twelfth audit (0.4.10)

- **The sound's output** (`AUDIO_DEVICE`, `audio_device.h`, `audout.c out_which`; Jay on Discord): an output by the name SDL
  gives it, empty for the system's. The launcher lists them through the same SDL (`gamepad.rs output_names`), so the two
  have one name for each; change both together. It is live, looked at twice a second, and the system's output plays while
  the chosen one is gone or does not open. No log has an output's name: a headset's can hold its owner's.
  `test_audout.py` (`chosen-device`), `test_menu_headless.py`, and with two outputs at hand the ignored cargo test
  `the_sound_outputs_of_this_pc` and `HWAOI_MENU_TEST_SET=<frame>:AUDIO_DEVICE=<name>` in the game (seen 2027-01-01 in
  Windows' own list of sessions: five changes, 13 ms without sound in all).
- **Achievements** (`achievements.c`, GitHub #196): the launcher hands over the events of `packaging/achievements.json`
  (`HWAOI_ACHIEVEMENTS`, only when `RL_SESSION` or `RL_ACH_TEST` is there), and once a second a thread reads the game's own
  counters. Nothing is patched. An event is `counter:how far`: `story:28`, `challenge:101`, `stories`, `challenges`, `quests`,
  `asides`, `allies`, `allies.50` (at level 50 or more), `level`, `hours`, and the Records page by the names in `stat_names`.
  Where they are (build 659cb288): everything a save holds is in one list of 57 kinds at [[main+284e590]]+0x2036320, each object
  starting with its class's address, which the reader checks. 1 the time played, 3 the player's data (rupees +8, materials
  +0xc94, a byte a mission at +0x1076: 1 not there, 2 open, 3 finished; 1 to 31 the story), 4 characters (experience +0, level
  +0x4c), 5 Aside Quests (+0x1e: 4 finished), 13 the map's quests, 50 the Records page from +0xc8 in its order. A save's past
  goes as `earlier`: the time played tells a load from play. `RL_ACH_TEST=1` writes the events to the log without
  RecompLauncher. `test_achievements.py` has RecompLauncher's end of the pipe. The game never sends a play report (nn::prepo).
- **The DualSense's haptics** (`DUALSENSE_HAPTICS`, off by default; `ds_haptics.h` the waves, `pad_haptics.c` the way in,
  `input.c pads_haptics`): its coils play the game's notes, by cable on its sound card, by Bluetooth in reports 0x32 through
  a second HID handle. While they do, `rumble_ask` leaves that gamepad alone: SDL's rumble is another mode of the same
  coils. The waves are RenHDrum's (`test_ds_haptics.py` compares them); the way in has only stand-in controllers
  (`test_input_pads.py`, `haptics-*`), so it stays off until a player with a DualSense has felt it. What the game sends:
  `HWAOI_VIBRATION_RECORD=<file>`, a line per value. In mission 4.2: 36 notes in 75 s, low ones of 42 to 63 Hz at 0.42 to
  0.70, high ones of 112 Hz at 0.14, and both hands always the same.
- **Photo mode** (`photo.c`, GitHub #192; F9 and a row in the menu). Two patch sets, off until it is on. `aod_photo`: every
  camera of the game's world builds its matrices in main+1e93c4c from the eye (+0x10) and the look-at point (+0x20) of a scene
  view, [[main+284e590]]+0x18b6480 + 0x20 + 0x4c0 a player; the site gives it both from page +0xe00. `aod_photo_hud`: each
  kind of layout pane leaves its draw function early, so the whole 2D layer is gone and no pane is touched. The game stands
  still because an update is 0.00001 ticks long (`frame_step_hold`), which the sets for 90 and 120 FPS take; one picture on is
  one update of a whole tick. So it needs them (`RATE_UNLOCK=0` has no photo mode). The controls come through
  `input_poll_player`, as the game would get them. The + menu's model has another camera (main+4f283c) and is not covered.
- **The sound's pace** (`audout.c out_tick`, GitHub #193): the game's output thread fills every buffer it gets back at once,
  from two mixed blocks of 10 ms (main+c82cc0, c7d8d8, c7ec90), and appends zeros when they are used up. Buffers go back one
  at a time, no faster than 5/4 of real time (twice that while less than one of the system's blocks is queued), and only when
  the game filled the one before; what has been played goes back without an answer. A longer lead alone changes nothing.
  Reproduce it with `SDL_AUDIO_DRIVER=dummy` and `AUDIO_LATENCY=high` where the game has music: SDL's dummy device takes
  1920 frames at once. `test_audout.py` (`ring`). Every minute and at the exit the log says how the sound did
  (`audout_summary`): the least that was ready, how often nothing was, and the holes in what the game itself appended.
- **Whose picture a texture entry is** (`vk_texture.c`): the newest texture object (`tex_t.serial`) with an entry's key has it
  (`take_over`), whatever becomes of an older one; a picture the processor loads where the GPU wrote one for an older object
  is uploaded (`gpu_keeps`, `reused`); a slot of a processor-written texture follows another one at its storage only when
  both have the same shape (`shows_the_same`), and a finalized texture that a slot names once more stays finalized.
  `test_slot_follow.py` (GitHub #200: a suspicion, its log lines say "texture at ...").
- **File reads and the write watch**: Windows reports a page as written when a read into it begins, not when the bytes are
  there, so `romfs.c`, `fs_host.c` and `aoc.c` tell the graphics side after each read (`nvn_guest_written`).
- **FSR's depth** is a colour image (R32_SFLOAT) and is declared as one (`vk_ffx.c`): as a depth target AMD's code made a D32
  view of it, which Vulkan does not allow.
- **What the setup looks at again**: the program against `hwaoi-build.json` before the link (`build_game.py link_program`:
  zeros after a power cut), objects dated in the future (`clock_went_back`), a DLC's files before they are used again
  (`hwaoi_aoc.py damage`), and a file Windows refuses for a moment (`cache.py patiently`, 10 s).
- **Lengths of one update** above 60 a second (GitHub #200): what the game makes from the whole ticks of one update is 0 in
  an update without one. Readers that add ticks up or compare with them are right; a length must take the fraction at
  main+2896724 (`recomp/patches-hwaoi196608-rate.txt`, `tools/tick_sites.py`, `tests/hwaoi/test_walk_length.py`).
- **The menu without a GPU**: `tests/menu_headless.cpp` links the real menu, rows, bindings page, `cfg.c` and ImGui with an
  empty back end; `tests/hwaoi/test_menu_headless.py` presses buttons in it.
- **Stopping a thread** (`kernel.c stop_begin`) never holds the kernel's lock G; what that allows is listed there. Every change of
  a priority, a core mask or a mutex's owner ends with `core_ask`, which asks a worse owner for its core. `KERNEL_CROWD=<threads>`
  and `KERNEL_PROCESSORS=<n>` make the crowd of `tests/hwaoi/test_kernel_threads.py` longer and tighter. The slow and worst
  frames in the log end with what the presenting and the main thread did: ran, waited for a core, for other threads, in the
  host, slept, and the longest stop ("ran" counts time the system took the processor away, too).
