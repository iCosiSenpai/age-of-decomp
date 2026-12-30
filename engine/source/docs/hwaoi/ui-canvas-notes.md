# 2D layer canvas above 1080p (patch set hwaoi_ui_canvas)

## How the game shows its 2D layer

The game (KT "kids" engine, screen layouts) lays the 2D layer out on a 1920x1080 canvas, in coordinates centred on
the screen (quads of -960..960 x -540..540). Three kinds of draws reach the window image:

1. **Perspective canvas** (frames, panels, menus, title/splash logos, movies' quads, HUD frames, minimap outline,
   map image): a screen camera with fov 45 deg, near 0.1, far 20000, standing at `size.h/2 / tan(22.5 deg)` from the
   canvas. In the UBO (vertex stage, binding 0) the combined matrix row `0 0 -1.00001 -1 | 0 0 d' d` shows `d`:
   1303.68 at 1080p, 1738.23 at 1440p, 869.1 at 720p. With `size` = output the canvas covers 1080/output_h of the
   screen: centred 0.75 at 1440p, cropped 1.5x at 720p (the Map screen at 720p is zoomed and loses its frame).
2. **Text** (glyph quads built on the CPU, vertices in output pixels): anchor * (output / layer size) + output/2.
   With layer size = output they sit 1:1 in a centred 1920x1080 box above 1080p.
3. **2D primitives** (map icons/diamonds/tower/green square, minimap marker and enemy dots): quads in canvas units
   from the top-left, drawn with the pixel ortho of the target. Above 1080p they shrink towards the upper left (the
   minimap ones fall outside the minimap and are clipped away); at 720p they spread to the lower right. The UBO rows
   `1.2 0 0 tx | 0 1 0 ty` seen next to these draws are stale contents of the constant ring; the vertex shader of these
   draws (sh 0e099825d5f3bbf0) only reads the ortho vec4: `pos = v.xy * c3[0].xy + c3[0].zw`.

The pixel ortho of every 2D draw is computed on the render thread from the bound target's size:
`(2*s/W, -2*t/H, -1, 1)` with s, t at ctx+0x28f4/0x28f8 (1.0 observed), in six copies at main+7194c8, 71cea4,
71de6c, 71ede0, 71f400, 726090. Forcing it to 2/1920 for the window target (host experiment) fixes the icons but
moves the text (output pixels) - the two use different spaces, so it is not a fix by itself.

## The patch

The layer setup at main+576f80 reads the layer's screen size from its config (`ldr x25, [x8]` at 576ff8, x8 =
config+0x88; 1920x1080 when absent), derives the perspective camera (inlined at 5770d0..57712c, tanf at 57711c),
stores the size at layer+0x690 and passes it to main+add610(camera, mode, size) for its cameras. hwaoi_ui_canvas
loads {1920,1080} from patch page +0xa8 there instead, and in add610's perspective path (add844/add874) for its
other callers. Result: the perspective canvas fills the output at every size and text scales with it.
HWAOI_UI_CANVAS=0 (TOTK_UI_CANVAS) restores the original code.

## The 2D primitive recorder (fixed)

Widgets draw sprites through main+15f2ca4(widget, const f32 corners[8], uv, color): it calls
`widget+0x28 -> vtable[1]` = main+af38c0, a method of the game's 2D primitive recorder (vtable at main+275fb28;
methods af3788..af42d8 record typed 0x60-byte items into batch = renderer+8: 0 quad, 3/5/7 state, ...). af38c0
converts the corners with main+af42dc and appends a type-0 item. af42dc copies the corners unchanged when the batch
has a target (batch+0x428, always set here: both batches seen, the Map and the battle HUD/minimap one); the other
branch maps them through batch+0xf0 (s16 screen size) and the anchor at +0x10c. Over a whole battle-slow2 replay at
1440p the only geometry method called was af38c0 (via 15f2ca4); the rest were state methods (af4074, af414c).

hwaoi_ui_canvas replaces the copy at af42e4..af42f0 by: `ldp q0,q1,[x2]; adrp x9,page; ldr s2,[x9,#0xb8];
fmul v0.4s/v1.4s by v2.s[0]; stp q0,q1,[x1]` (the original ldp/stp pairs become nops). Page +0xb8 = f32
output_h / 1080 (res_init; the same as output_w / 1920 at 16:9). The corners reach the vertex buffer in output
pixels, consistent with text.

### The recorder's other shapes (2026-11-23, Age of Decomp; not yet seen in a battle)

A report from 2560x1440: the enemies' dots are missing in the zoomed minimap and there in the whole-map view. The
recorder's geometry methods, read in the generated C (items of 0x60 bytes in batch = renderer+8):

| Method | Item | Positions | Above 1080p |
|---|---|---|---|
| main+af38c0, af3ea4 | 0: quad, four corners | through main+af42dc | scaled (the sites above) |
| main+af3788 (one colour), af3d7c (item 6) | quad from a rectangle x0 y0 x1 y1 | through main+af43d0 | was not scaled |
| main+af3b24 | 1: line, two points, colour, width (s0..s4) | stored as given for a batch with a target | was not scaled |
| main+af39f0 | 2: triangle, three points | stored as given, no branch on the target | not scaled, left alone |

main+af43d0, for a batch with a target, copies the rectangle's four numbers into four corners with eight `ldr s0` /
`str s0` pairs (af43d8..af4414). hwaoi_ui_canvas now follows each load with `fmul s0, s0, s2`, s2 = page +0xb8 loaded
before the first one (x9 and s2 are free there: both callers load them again after the call). main+af3b24 gets its
five kept arguments s12..s8 multiplied at af3b74, the first instruction of the path for a batch with a target (the
width too). The world map and the training field's HUD at 2560x1440 look the same with and without the nine sites.
If the zoomed minimap still lacks something, the triangles are next. resolution.c also writes the canvas (1920x1080)
and a scale of 1.0 to the page on the game's own 3D path (`RENDER_SCALE=game`), where the page was left at zero.

Since 2026-11-26 these nine sites are a set of their own, `hwaoi_ui_shapes` (`TOTK_UI_SHAPES`, on by default and only
together with `hwaoi_ui_canvas`, runtime/patches.c): GitHub #23 shows white bars behind each line of description text
(the Music menu, a character's unlock card) at 3440x1440 and none at 1920x1080, where every site of both sets is a
no-op. `ui_shapes = 0` turns off only the rectangles and lines, `ui_canvas = 0` the whole canvas.

A test on Windows the same day (RTX 5070 Ti, the Gallery): at 2560x1440 the character cards and the Music list are
clean; at 3840x2160 the Music list's lines are a mix of each other's titles (the first four rows show the start of their
title and then the end of the second row's, every row below the same mix), with `ui_shapes = 0` too, and clean with
`ui_canvas = 0`. So the four quad sites at af42e4 became a set of their own as well, `hwaoi_ui_quads`
(`TOTK_UI_QUADS`, `ui_quads = 0`), to tell the quads from the layer's camera size. With `ui_quads = 0` the list is as
mixed up as with every set on (row frames, icons and panels stay scaled; the character list's portraits move), so the
quads are not the cause: the layer size of 576ff8 / add844 / add874 is. Text is placed at anchor * (output / layer
size) + output/2, so above 1080p it is drawn larger than the layer believes; the idea to check next is that the list
draws its long titles (the scrolling text) into a target of its own sized in layer units, where text at twice the size
runs into the next row's slot. At 2560x1440 (x 1.33) it still fits, at 3440x1440 (x 1.79 across) and 3840x2160 (x 2)
it does not. That was it, with one shared texture rather than one per list: see *The shared text texture* below (set
`hwaoi_ui_text`).

How it was found: hardware write breakpoints (perf_event_open PERF_TYPE_BREAKPOINT, one event per thread, signal
handler logs host rip and the guest frame-pointer chain via kern_cpu()) on the corner values of one icon found in
memory (scan of rw mappings for the vertex buffer's first x,y), which pointed at main+15f2ca4; then a temporary hook in
rt_dispatch logging indirect calls by return address (c->x[30]) gave the target af38c0 and the batch fields.
(PROT_NONE + single-step watchpoints are too slow on the hot frame-allocator pages.)

### Earlier findings (kept for reference)

- The scale-policy sites of hwaoi_display (01432eb4...) are dynamic resolution, not UI. The 1920/1080 float pairs near
  1e9xxxx are DRS UV clamps. add610 mode 1 (ortho camera) forced to 1920x1080 changes nothing visible.
- Forcing the window draws' ortho to 2/1920 fixes the primitives but breaks text (output pixels): one producer has to
  change, which is what the af42dc patch does.

## The shared text texture (set hwaoi_ui_text, fixed 2026-11-26)

Some text panes are not drawn straight to the window but into one texture the whole UI shares, and copied from it to
the screen (the Gallery's Music list titles, which scroll when they are long; Options rows draw there too). The game's
settings object `[main+28a7e60]` turns it on (+0x37c) and gives its size (+0x380: 1800x1024, RGBA8): the layer setup
makes it at main+577cc4 (through main+700f00, kept at the layer's render object +0x38), and main+b2ce14 lays the panes
out in it before each frame. That layout reads the output's size (the render context's target +0x58) and the layer's
(the layer's screen object +0x150 / +0x154), computes k = output / layer size per axis (fdiv at main+b2cedc into s8, at
main+b2cee4 into s9), stores the texture's size at +0x248 as its capacity and keeps k in each pane (+0x13c / +0x140),
whose glyphs are then built k times their canvas size. On the console the layer is the output's size, so k = 1. With
the canvas patch the layer is 1920x1080, so k = 2 at 3840x2160 (1.33 at 2560x1440, 0.67 at 1280x720): the nine
titles of the Music list, 63 canvas pixels apart, need 1134 of the texture's 1024 lines and are all laid out at its
top, on top of each other, and each row's copy shows that mix. At 2560x1440 they still fit.

Frame dumps of the Music list (`TOTK_DUMP_TRIGGER`; 2026-11-26, RTX 5070 Ti): at 1920x1080 the frame clears the
1800x1024 texture, draws the nine titles into it at 1x, stacked from the top-left 63 px apart (one render pass, nine
DrawElementsBaseVertex, viewport and scissor 0 0 1800 1024), then copies each row's strip to the window in the row's own
pass. At 3840x2160 the same nine draws put every title at twice the size into the same top strip. A temporary probe in
SetRenderTargets (the guest chain of a target of a given size) and in TextureInitialize (who makes a texture of a given
size) found the binding on the render thread (main+719198, main+71a3dc) and the texture's maker (main+577cf8); a scan for
the settings object's +0x380 found the only other reader, the layout at main+b2ce94. The pane boxes with effects
(300x60 for a header, 1500x60 for the button guide, 480x270 for the glow) are other textures, drawn at 1x at every
output. A first attempt that scaled the layer's own targets at main+576fa0 (config +0xb0) changed nothing: that is not
the texture the titles go through.

hwaoi_ui_text replaces both divisions by `fmov s8, #1.0` / `fmov s9, #1.0`: the shared texture is laid out in canvas
units, as at 1920x1080, and the layer's camera scales the copies to the output with the rest of the canvas (the titles
are drawn at canvas resolution and scaled, like the header and the button guide). On only with hwaoi_ui_canvas
(runtime/patches.c), `ui_text = 0` (`TOTK_UI_TEXT`) turns it off alone. At 1920x1080 both divisions give 1 already.
Checked on 2026-11-26 (RTX 5070 Ti): the Music list clean at 3840x2160 and back to the mix with `ui_text = 0`; the
world map the same with and without it at 3840x2160; character cards clean at 3840x2160, 2560x1440 and 1920x1080;
2560x1440 compared with 0.3.5 (Music list, cards, world map, the training field's HUD) the same; 1920x1080 and
1280x720 clean. The 21:9 outputs came later (next section).

Not done: sharper titles would keep k and give the texture and its capacity k times the size instead (scale
`ldr x8, [x8, #0x380]` at main+577cc4 and `ldr x8, [x10, #0x380]` at main+b2ce94 by page +0x88 / page +0xa8 per axis;
x9 and v0..v2, resp. x9 and v2..v3 are free there). It depends on every reader of the copy's UVs taking the texture's
own size, which was not checked.

## 21:9 outputs (2026-11-26)

`OUTPUT_RES` takes 2560x1080, 3440x1440 and 3840x1600 besides the four 16:9 sizes (hwaoi_display.h). The scene is
the output's size, and the camera's aspect is the scene's (camera +0x1f20 is the renderer's +0x664 / +0x668), so the
3D view is wider at the same vertical angle (Hor+) with no patch of its own. The present takes the output's crop of
the game's 3840x2160 texture (log: `texture=3840x2160 crop=0,0,W,H`).

The 2D layer keeps 1080 canvas units of height and gets the output's shape: canvas = {round(1080 * W / H) rounded up
to an even number, 1080} at page +0xa8 (2560x1080 at 2560x1080, 2580x1080 at 3440x1440, 2592x1080 at 3840x1600) and
the scale at page +0xb8 = H / 1080 (`hwaoi_display_canvas`). At 16:9 both give what they gave before (1920x1080 and
W / 1920). The layer's perspective camera takes its aspect from the canvas, so frames and panels keep their
proportions.

The 2D recorder's quads (af42dc, the map's icons) are placed for a 1920-wide screen, not for the canvas: at 7229af3
the world map's icons (mission marker, training-field icon, symbols) were drawn (W - 16/9 * H) / 2 pixels left of their
terrain (320 at 2560x1080, 440 at 3440x1440), while the terrain, the cursor and the labels were right and the cursor
still selected the right place. Page +0xc0 = {dx, 0, dx, 0} with dx = (W - 1920 * scale) / 2
(`hwaoi_display_quad_offset`, logged as `2D quads +dx px`) is added to the corners after the scale.

Checked on 2026-11-26 (RTX 5070 Ti, a copy of a save each run, 23 runs, no fatal or crash):
- The battle is Hor+: the centre 1920 pixels of the 2560x1080 picture are the 1080p picture (the buildings differ by
  4-5 of 255 on average) and more of the world shows at both sides.
- The HUD (hearts, gauges, portraits, the combo list, the button hints) stays in the 16:9 middle, unstretched; it is not
  moved to the screen's corners. Markers stay on their units (the captain's name, bar and arrow, the lock-on ring).
- Movies are pillarboxed, not stretched (the title background is a 1920x1080 VP9 movie; the new game's opening).
  The story's films, which the game copies over its scene, were not until 0.4.9 (`film_fit.h`, GitHub #194).
- Menus (Plus, Options, Gallery cards, the Music list): the 16:9 middle is the 1080p picture (mean difference 0.3-2.4)
  and the text is clean; the side strips show what is behind (black, or the map). Cosmetic: Raul's card art and the
  description frame reach into the side strip, the battle pause is pillarboxed, the preparation screen's cream bands
  are 16:9 wide.
- With the quad offset the map's icons sit on their terrain at 2560x1080 and 3440x1440; 1080p is unchanged.
- 2560x1440 and 3840x2160 match the shots of 0263011 (mean difference 0.2-1.4).
- Seen once and not again: the world map zoomed in at 2560x1080, with terrain past its frame.

Rectangles and lines (`hwaoi_ui_shapes`, the enlarged minimap's dots) need the same dx, as the game places them for 1920
too: without it the player's and the enemies' dots fell left of the minimap and were clipped away (GitHub #136, seen at
3440x1440 in mission 2.1 with the left stick's click). Since 0.4.5 the four rectangle sites main+af43d8, af43e8, af43f8
and af4408 add page +0xc0 (s3, loaded at af43d8) after the scale, and the line site main+af3b74 adds it to both ends' x
(s17). Right at 3440x1440 and, with `HUD_POSITION=edges`, at 5120x1440; at 16:9 the value is 0.

## 32:9 output (2026-12-02)

`OUTPUT_RES=5120x1440` (hwaoi_display.h). Everything above holds for it: canvas 3840x1080, scale 1.333, quads +1280 px.
What a 21:9 size did not need: the game presents the output's crop of its window's textures, and it makes them
3840x2160 whatever the output, so a 5120-wide crop does not fit.

Where the size comes from. A temporary probe on the texture builder's sizes and on nvnWindowBuilderSetTextures, with
the guest's frame chain, at 1080p: two windows of three textures each. The first, the one presented (format 0x38,
32 MiB each), is made by main+714460 from 6ff294, in 6feed0, which the start-up calls at 1af337c; its textures are
3840x2160. The second is the window context's, already output-sized by the sites at 1af4170 /
1e62d68 / 1e62d8c. 6feed0 takes a copy of the window part of the graphics system's descriptor (1af3314 copies 0xa0
bytes from the system's +0x42b0; with no copy it reads the system's own part) and reads the size at 6ff118 (`ldp w9,
w8, [x8, #0x94]`: +0x94 the width, +0x98 the height). That part is the 0x1c8-byte descriptor's +0x118, so the size is
the descriptor's +0x1ac. A scan of main for MOVZ #0xf00 next to MOVK #0x870 finds exactly three writers, each a
packed {3840, 2160} stored at the part's +0x94: 6fd060's default descriptor (6fd25c), the system's own default
(6fd974, x26 = system +0x42b0) and this game's descriptor (19eb054, sp+0x70, the one 19eb1c4 passes to 6fd060, whose
+0x98 is the texture pool of site 19eb098).

The fix: each writer takes page +0x90 (`hwaoi_display_window`): {3840, 2160} while the output fits in it, the game's
own value at every 16:9 and 21:9 size, else as wide or as high as the output (5120x2160 at 5120x1440). The pool plan
adds the three textures' extra pixels (32 MiB at 5120x2160; which pool they come from was not looked for). The log
line names it: `window 5120x2160`.

Checked on 2026-12-02 (RTX 5070 Ti, a scratch profile with no save, a new game; build of the worktree uw-329 with the
probe still in):
- The log: `texture=5120x2160 crop=0,0,5120,1440` at every progress line; no fatal; the game closed by its window.
- The probe: the presented window's three textures 5120x2160, the window context's three 5120x1440.
- The first-start settings screen, the autosave notice and the pause are in the 16:9 middle with black sides; the
  new game's opening is pillarboxed.
- The first walk with Zelda, Raul and Sonia: the whole 5120x1440 is the 3D view, not stretched; the objective
  label and the subtitles stay in the 16:9 middle.

## Wider than 16:9: what is in view, parked panes, fades (2026-12-12, GitHub #103, #104, #85)

**Culling (set hwaoi_wide_cull).** Two views exist for a battle. The camera (aspect +0x1f20, the scene's) draws the
picture. The game's own scene view (two of 0x4c0 bytes, one per player, at `[[main+284e590]]+0x18b6480`; its projection
object at +0x20: near +0x140, far +0x144, angle +0x148, aspect +0x14c, view-projection +0x100, world to screen +0x1f0)
has a constant aspect, 16/9 (view +0x16c; 32/9 with two players: main+1547db8, main+1e94e64) and a 1920x1080 screen
(+0x308 / +0x30c). main+1e98f9c, the battle view's update, builds each player's culling frustum from it through
main+952c44 (matrix to six planes, inside = every plane below 0) at `[main+2970b38]+0x90 + 0x80 * player`, at
1e99550, 1e99bb4, 1e99f18, 1e9a124 and 1e9a3b8; main+1ea948c ends with a copy for the view itself (+0x430).
Readers: units (121aa60), the engine's callbacks for map objects (1af86c4, 1af86fc: a box test, main+953a50), crowds
(1dd1840), sphere tests through main+953c0c (dc0940, 1e002e0, 1e71ac0, ed18c0). The projection builder main+84acd0
serves everything, which is why following its callers led nowhere.

The proof in a running battle at 5120x1440: 32/9 written to view +0x16c brought back every enemy, tree and fence at the
sides, and moved the units' labels to half their distance from the middle, since the view places them too. So the view
stays and the six calls get a copy of its matrix with clip x scaled (patches-hwaoi196608-display.txt). Shots at the same
camera with the page's factor at 1 (the game's culling), at the set's value and at half of it: the first lacks what
stands past the middle, the other two show the same scenery. At 3440x1440 with a
field of view of 140 % (GitHub #85's settings), ten camera angles in the training field, the strips outside the 16:9
middle compared: with the game's culling a wooden tower with its banner is missing from the left strip and a stretch of
fence from the right one, with the set's both are there.

Not changed: the code that asks whether a point is on screen with the view's 1920x1080 (reads of +0x308 / +0x30c:
edd6b8, edd7d0, eef4e0, f02320, 1173e60, 1182fa0, 14c06c0, 183ac40, 185fd38, 1e71ac0). By reading them, what those
decide (markers, the choice of a lock-on target, ...) may still stop at the 16:9 middle; not looked at in the game.

**Parked panes (set hwaoi_wide_parked).** Class vtable main+2762370 is a render-target pane: its enter and leave methods
(b056c0, b057e0) queue "draw my children into my texture", with an orthographic camera centred on the pane's own
matrix, and "draw my texture as a quad" at that same matrix. Menus keep those of their soft-cut lists left of the
screen and show the texture elsewhere. A frame dump of the tutorials' list at 5120x1440: 560x60, 560x760 and 560x60
targets, each drawn at x = -1244 and again at the list's place. Positions read in the game (centre x, width): -1244
560; -1789 1614 (records); -1500 1000 / 700 (gallery); -1420 900 (spoils, rewards); -1417 700; -1408 786; -1400 868 /
736; -1350 674; -1200 430. Those at y beyond +-540 never show. With the set off (`WIDE_PARKED=0`) the Plus menu's materials
show their grid again at the far left, where the spoils of GitHub #104 did; with it on they and every tab of a story
battle's pause menu, the spoils too, are clean at 5120x1440. The materials of a victory were not opened.

**Fades (set hwaoi_wide_fade).** Two layouts hold one 1920x1080 picture pane PIC_fade each. Seen on the way from the
map into a mission at 5120x1440: before, the middle went black between two lit strips of the map; after, all of it.

**The world map's frame (set hwaoi_wide_frame, 2026-12-13, GitHub #104).** The map itself fills a wider picture; its frame
is a layout of its own, `02_00_worldmap_parts_frame`, the same one under nine screens, made for 1920 units: `NULL_frame_side`
with ten parts at x -960 and 960 (the stones, their edges, glow and flare), `NULL_frame_updown` and `NULL_appline` with the
bars above and below (1920 and 1904 wide), four `PIC_appline_*`, a scanning line and the blue glow (`WIN_glow_blue`, 1880). Beside it
stand the corners of falling letters (`02_00_worldmap_parts_frame_eff`: `NULL_lt`, `NULL_rt`, `NULL_lb`, `NULL_rb`, and a light as large
as the screen) and the strip with the map's layers (`02_00_worldmap_parts_map_tab_area`, x -960). Writing the parts' matrices
in the running game first showed how it would look. The set does it where a pane's matrix is built: what stands at a
side moves to the canvas's edge, what is as wide as the screen is drawn as wide as the canvas. Those bars are pictures of
one strip each (2048 texels, clamped), so they are stretched: 2 times at 32:9, 1.34 at 21:9. The labels, the key
guide and the cards stay in the 16:9 middle.

**The preparations before a battle (set hwaoi_wide_frame, 2026-12-14, GitHub #104).** Its 3D scene fills a wider picture;
the bars (`PIC_base_header`, `PIC_base` under `NUL_keyguide`), the shade on the left (`PIC_bg_btl_preparation`, 1584x1080
around x -168) and the band of a tutorial (`WIN_base_bk`, `PIC_base_green`, `PIC_base_zonau`, `PIC_eff_wave_00`, `_01`,
at y -240) were made for 1920 units and ended in the picture. They share one factor, the one that brings the shade's left
edge to the canvas's, and only a pane over 1500 wide gets it: other layouts have small panes of the same names. The same
bars stand above and below the shops, whose sides stay black. The band itself was not seen here (the finished save has no
tutorials left); its names and sizes were read in memory. The shade behind the map's lists (`PIC_cmn_bg_gra_l`, 600 wide
from x -960) drew a line down the map where it began: it now begins at the canvas's edge and ends where it did.

**What counts as on the screen (set hwaoi_wide_onscreen, 2026-12-13, GitHub #104).** The first try lost the map's orange pointer to
the mission on another layer, which stands beside the strip. It is a marker of its own layout, placed every frame by
main+160f200; a hardware watch on its root pane's x led there. Before a marker is shown two functions compare its place with a
1920x1080 screen and the marker's margins: main+160fd1c (places in a battle) and main+161056c (a place given from the
screen's middle: the pointer's). Their bounds of x move out by half the canvas's extra width. Markers with an arrow,
kept at the screen's edge by main+161072c, stay at the 16:9 edges.

**The map behind a full-screen picture (set hwaoi_wide_cover, 2026-12-13, GitHub #104).** A shop (`PIC_ext_still_facilities_shop`) and
the device dispenser (`02_80_znaidispenser_parts_animation`: `PIC_bg_minus` in the Depths, `PIC_bg_sky`, drawn 1.1 times their
1920) are pictures over the map. A frame dump of the armoury at 5120x1440: both images are cleared, then one pass draws
black, the map, its noise and shade, and the picture over them. So the map at the sides was no leftover of an earlier
frame: the game draws it every frame and its 16:9 screen never shows it. While one of those three pictures is drawn at
full opacity the map's `NULL_worldmap_size` gets no children to draw; the sides are black, as beside a movie.

**What a menu shows behind itself (set hwaoi_wide_menu, 2026-12-23, GitHub #139).** A menu that opens over the game (Plus, the
abilities, a battle's results) draws the last picture blurred: `NULL_top` with a copy of the picture, its blur and a
shade, 1920x1080 each. The copy holds the whole wide picture, so on a wider canvas it stood squeezed in the middle with
black beside it. Those panes, the bars above and below and the effect that turns a page get the canvas's width; so do the
stars behind the system menus, a facility's blurred picture and a shop's still, which grows in height too (it is not
blurred: 1.34 times in one direction showed). With that the map no longer stands beside a shop, and nothing black does.
- **The strip behind the abilities' list** (`WIN_list_base_two`) is drawn by a render-target pane as wide as the 16:9
  screen, `RT_rendertarget_base` (1920x220; its twin `PIC_rendertarget_base` stays hidden). Its layout keeps it one screen
  to the left, so hwaoi_wide_parked took it for a parked pane and added -dx to its place for good; the game then moved it
  into view by 1920, and it stood dx too far to the left: the strip was cut off at x = 960 - dx, two icons early. A
  render target's texture and size are made in the layout's factory (main+ae3c24, the case at ae64a4: width in w24, height
  kept at [x29, #-0x60]); there this one gets the canvas's width, and once more where its matrix is built, as the layout
  sets the pane back to 1920. It is then no longer wholly left of the screen, and nothing moves it.
- **Shades that end at the 16:9 screen's edge**: the aside quests' panel (`WIN_base` under `NULL_base`, 944x1080, right) and
  the gallery's strip (`PIC_cmn_parts_black` / `_green` under `NULL_inout`, 288x1080, left). Their outer end goes to the
  canvas's edge, the inner one stays. In a battle's pause menu the same panel is 928x1120.
- Found by writing panes' matrices into the running game (play/poke139.py, pokexy.py) before any patch word was written.
- Kept at 16:9 with black beside it: the paper a battle is announced on while it loads (`PIC_paper` and what is drawn on it),
  as beside a movie.

Cosmetic and left as it is: art that is drawn wider than 16:9 shows its extra width (the gallery's description frame,
the light border right of the narration pages, 320 units), and the map stays visible beside the menus opened over it.

## Method

Temporary probe in nvn_api_cmd.c: on draws into the window image (SetRenderTargets' color 0 one of the window's textures)
log the guest frame-pointer chain, the first 256 bytes of each bound UBO and vertex buffer 0; a host-side rewrite of
the UBO's distance/ortho confirmed each hypothesis before patching. A scan of rw mappings for the camera distance
found the camera objects (near 0.1, far 20000, fov 0.785398), whose constants led to the 577xxx setup.

## Host experiment: origin-scaling instanced window draws (reverted)

With the canvas patch on, draws into the window image with more than one instance were given a viewport and scissor
scaled about the TOP-LEFT by pass_w / 1920 (record_fixed), to test the idea that the icons are instanced sprites in
canvas units. Window captures of the Map screen and the minimap at 3840x2160 against 1920x1080:
- The tower glyph on the Map screen landed exactly where it is at 1080p.
- The orange diamond markers and the green square still land at about 0.5-0.8 of their 1080p positions (up-left), so they
  are not drawn through the same instanced path (or are scaled by a second factor).
- The minimap objective marker and the orange enemy dots were not visible inside the minimap at 3840x2160 with or without
  the experiment; at 1080p they are. So at least two icon classes exist and the host cannot tell them apart by instance
  count. The fix has to be at the game-thread 2D batcher that writes the icon rows (see the notes above), not in the
  window pass. Capture method used: a temporary swapchain capture in present_image (menu_shot path), every 150th frame,
  with battle-slow2.txt (the Map screen appears when the replay loses sync at 4K).

## The battle HUD at the screen's edges (2026-12-03, GitHub #44)

`HUD_POSITION=edges` (set `hwaoi_hud_edges`, recomp/patches-hwaoi196608-display.txt). A layout pane (0x210 bytes for a
NULL pane: vtable +0, name +0xb0, name hash +0xc0, parent +0xd0, its own SRT at [+0xe8], int16 size +0xf0, anchor
bytes +0x10c (own) and +0x10d (in the parent; high nibble x: 0 left edge, 1 centre, 2 right edge), child count +0x40,
children +0x48) gets its matrix once, when its layout is built, from its vtable's +0x1a0 (main+affbc0): its translation
plus its anchor's offset in the parent (from the parent's size), in s3 at main+affe80. The battle screen's parts (59
children of one 1920x1080 NULL_root) are all anchored at that root's centre with offsets up to 960, so widening the
root does not move them (tried: every root's width written to 2580 in a running battle). The set adds dx (page +0x700,
(canvas width - 1920) / 2) for a part whose visual centre (its x plus half its width toward its own anchor) is more
than 300 to the right, -dx for more than 300 to the left. Checked at 2560x1080, 3440x1440 and 5120x1440 in the
training field: hearts, gauges, portraits, the combo list and its hints at the left edge; the centre banner, the unit
markers and the Options menu where they were. The minimap is a layout of its own: its frames NULL_minimap_l and _s (x
750) are children of the only NULL_all_inout with 11 children (hash 7585dfb3), the set's second parent; the pause
screen's minimap there is centred and stays. Its icons, enemy dots, gates and objective (2D recorder quads) are placed
from the frame's matrix, so they follow it with no change to hwaoi_display_quad_offset; the world map's quads are not
moved (story battle "Un momento di riflessione" at 3440x1440).
