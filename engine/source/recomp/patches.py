"""Code patch table for the generator: guest instructions replaced in the lifted C, switchable at run time.

Lifted code cannot be byte-patched when the game runs, so a patch is applied when the C is generated. A patch file
(gen.py --patches) has two kinds of lines; `#` starts a comment, fields are separated by whitespace:

  set  <name> <env> <default>               a patch set: a run-time switch <env>=0/1, <default> when it is unset
  site <set> <module> <address> <original> <replacement> [<replacement> ...]

  spin <module> <head> <back-edge> [<back-edge> ...]

  reload <set> <module> <bytes> <address> [<address> ...]
  isfloat <set> <module> <address> [<address> ...]

<address> is a module offset (hex), <original> the instruction word the module has there (checked; a mismatch stops
the generator), each <replacement> an instruction word (hex) or `@page:x<n>`, which is `adrp x<n>, <patch page>`
encoded for the site's address. The patch page is the first 4 KiB page after main's image (layout.py leaves the rest
of the 2 MiB-aligned module slot free); the runtime commits it and owns its contents. Words in use, by byte offset:
+0..15 the frame-rate step (runtime/frame_rate.c), +16..55 the output, swapchain and scene sizes
(runtime/resolution.c res_init), +56..59 the camera's aspect ratio (runtime/resolution.c res_init, set aspect), +60..63
the field-of-view factor (runtime/resolution.c res_fov_live, set fov), +0x200..0x21f the battle buttons
(runtime/ov_input.c battle_table, set hwaoi_battle), +0x220..0x223 the camera's turn rate factor (runtime/ov_input.c
camera_rate, set hwaoi_camera_speed), +0x400..0x6ff the button guides' label kinds and icon code tables
(runtime/ov_input.c guide_icons, set hwaoi_guide), +0x700..0x71f the battle HUD's shift to the screen's edges
(runtime/resolution.c res_hud_live, set hwaoi_hud_edges), +0x740..0x74f the culling's factor on a wider picture
(runtime/resolution.c wide_cull_page, set hwaoi_wide_cull), +0x750..0x77f the parked panes and the fade
(wide_panes_page, sets hwaoi_wide_parked and hwaoi_wide_fade), +0x780..0x7ef the world map's frame and the pictures that
cover the map (wide_panes_page and res_frame, sets hwaoi_wide_frame, hwaoi_wide_cover and hwaoi_wide_onscreen),
+0x800..0x8bf a block that stays zero (set hwaoi_display, main+1c98b68), +0x8c0..0x8ff the preparations' wide parts
(wide_panes_page, set hwaoi_wide_frame), +0x900..0x96f the menus' background and bars (wide_panes_page, set
hwaoi_wide_menu). A new set takes words outside these.

The replacement words are lifted at the site's address in place of the original instruction, and the generated C reads
`if (rt_patch_on[<set>]) { replacement } else { original }`: one byte load and a branch per executed site. Replacement
words must not branch except a final `bl` (lifted with the site's return address); the original must not be a branch
other than `bl`. So the function's control flow, labels and jump tables are the original's. The generator writes
patches.h (set names, switches, the page address) next to layout.h for the runtime.

A `reload` or `isfloat` line names instructions whose replacement follows from the module's own word, so it lists
addresses only (tools/tick_sites.py writes such a table): at `reload` a 32-bit load with an immediate offset (`ldr w` or
`ldr s`) reads <bytes> (decimal, may be negative) further on; at `isfloat` a conversion of an integer to a single
(`ucvtf` / `scvtf` from a single or a w register) copies the bits, which are a float already. Another instruction there
stops the generator. They become sites of the table when check() sees the module.

A `spin` line names a spin wait found by tools/spin_waits.py: a loop with head <head> that only another thread can end,
and the direct branches back to it (module offsets). Each back-edge (checked: a b, b.cond, cbz / cbnz or tbz / tbnz to
<head>) is lifted as `rt_spin_gate(c, <head>); goto <head>`, which keeps every register and only adds time
(runtime/kernel.c kern_spin_gate).
"""
from pathlib import Path

PAGE = 0x1000


class PatchError(ValueError):
    pass


def adrp(pc, target, rd):
    imm = (target >> 12) - (pc >> 12)
    if not -(1 << 20) <= imm < (1 << 20):
        raise PatchError(f'{pc:#x}: patch page {target:#x} out of ADRP range')
    imm &= 0x1FFFFF
    return 0x90000000 | (imm & 3) << 29 | (imm >> 2) << 5 | rd


def reloaded(w, bytes_):
    """The `ldr w|s<t>, [x<n>, #imm]` w with its offset moved by bytes_, or None (another instruction, out of range)."""
    base, unscaled = {0xB9400000: (0xB9400000, 0xB8400000),
                      0xBD400000: (0xBD400000, 0xBC400000)}.get(w & 0xFFC00000, (0, 0))
    imm = (w >> 10 & 0xFFF) * 4 + bytes_
    if base and 0 <= imm <= 0x3FFC and imm % 4 == 0:
        return base | imm // 4 << 10 | w & 0x3FF
    if base and -256 <= imm < 256:
        return unscaled | (imm & 0x1FF) << 12 | w & 0x3FF
    return None


def unconverted(w):
    """`fmov s<d>, s<n>|w<n>` for a `ucvtf` or `scvtf` of the same registers, or None."""
    move = {0x7E21D800: 0x1E204000, 0x5E21D800: 0x1E204000, 0x1E230000: 0x1E270000, 0x1E220000: 0x1E270000}
    return move[w & 0xFFFFFC00] | w & 0x3FF if w & 0xFFFFFC00 in move else None


class Table:
    """sets: [(name, env, default)]; sites: {module: {offset: (set index, [word | ('page', reg)], original)}}; page;
    derived: {module: {offset: (set index, 'reload' | 'isfloat', bytes)}}, made sites by check()."""

    def __init__(self, sets=(), sites=None, page=0, spins=None, derived=None):
        self.sets = list(sets)
        self.sites = sites or {}
        self.page = page
        self.spins = spins or {}   # {module: {back-edge offset: head offset}}
        self.derived = derived or {}

    def spins_for(self, name, base):
        """{absolute back-edge address: absolute head address}."""
        return {base + b: base + h for b, h in self.spins.get(name, {}).items()}

    def for_module(self, name, base):
        """{absolute address: (set index, [words])} with @page resolved."""
        out = {}
        for off, (k, repl, _) in self.sites.get(name, {}).items():
            a = base + off
            out[a] = (k, [adrp(a, self.page, w[1]) if isinstance(w, tuple) else w for w in repl])
        return out


def load(path, mods):
    """Table from a patch file; mods is layout() output [(name, base, size)]."""
    sets, index, sites, spins, derived = [], {}, {}, {}, {}
    bases = {n: (b, s) for n, b, s in mods}
    for no, raw in enumerate(Path(path).read_text().splitlines(), 1):
        f = raw.split('#', 1)[0].split()
        if not f:
            continue
        where = f'{path}:{no}'
        if f[0] == 'set' and len(f) == 4:
            if f[1] in index:
                raise PatchError(f'{where}: set {f[1]} defined twice')
            index[f[1]] = len(sets)
            sets.append((f[1], f[2], int(f[3])))
        elif f[0] == 'site' and len(f) >= 6:
            if f[1] not in index:
                raise PatchError(f'{where}: unknown set {f[1]}')
            if f[2] not in bases:
                raise PatchError(f'{where}: module {f[2]} not in the layout')
            off, orig = int(f[3], 16), int(f[4], 16)
            repl = []
            for w in f[5:]:
                if w.startswith('@page:x'):
                    repl.append(('page', int(w[7:])))
                else:
                    repl.append(int(w, 16))
            mod = sites.setdefault(f[2], {})
            if off in mod or off in derived.get(f[2], {}):
                raise PatchError(f'{where}: {f[2]}+{off:#x} patched twice')
            mod[off] = (index[f[1]], repl, orig)
        elif f[0] == 'reload' and len(f) >= 5 or f[0] == 'isfloat' and len(f) >= 4:
            if f[1] not in index:
                raise PatchError(f'{where}: unknown set {f[1]}')
            if f[2] not in bases:
                raise PatchError(f'{where}: module {f[2]} not in the layout')
            bytes_, first = (int(f[3]), 4) if f[0] == 'reload' else (0, 3)
            mod = derived.setdefault(f[2], {})
            for off in (int(a, 16) for a in f[first:]):
                if off in mod or off in sites.get(f[2], {}):
                    raise PatchError(f'{where}: {f[2]}+{off:#x} patched twice')
                mod[off] = (index[f[1]], f[0], bytes_)
        elif f[0] == 'spin' and len(f) >= 4:
            if f[1] not in bases:
                raise PatchError(f'{where}: module {f[1]} not in the layout')
            mod, head = spins.setdefault(f[1], {}), int(f[2], 16)
            for b in f[3:]:
                b = int(b, 16)
                if b in mod:
                    raise PatchError(f'{where}: {f[1]}+{b:#x} is a back-edge twice')
                mod[b] = head
        else:
            raise PatchError(f'{where}: cannot parse {raw!r}')
    base, size = bases['main'][0], bases['main'][1]
    page = (base + size + PAGE - 1) & ~(PAGE - 1)
    nxt = min((b for _, b, _ in mods if b > base), default=None)
    if nxt is not None and page + PAGE > nxt:
        raise PatchError(f'no room for the patch page after main ({page:#x})')
    return Table(sets, sites, page, spins, derived)


def check(table, mod, name):
    """Stops on a site whose original word differs from the module's; makes the derived lines sites."""
    for off, (k, kind, bytes_) in table.derived.get(name, {}).items():
        a = mod.base + off
        if not mod.in_text(a):
            raise PatchError(f'{name}+{off:#x}: patch site outside .text')
        have = mod.word(a)
        new = reloaded(have, bytes_) if kind == 'reload' else unconverted(have)
        if new is None:
            raise PatchError(f'{name}+{off:#x}: {have:08x} is not an instruction for {kind}')
        table.sites.setdefault(name, {})[off] = (k, [new], have)
    for off, (_, _, want) in table.sites.get(name, {}).items():
        a = mod.base + off
        if not mod.in_text(a):
            raise PatchError(f'{name}+{off:#x}: patch site outside .text')
        have = mod.word(a)
        if have != want:
            raise PatchError(f'{name}+{off:#x}: module has {have:08x}, the patch expects {want:08x}')
    for b, head in table.spins.get(name, {}).items():
        a = mod.base + b
        if not mod.in_text(a) or branch_target(mod.word(a), a) != mod.base + head:
            raise PatchError(f'{name}+{b:#x}: not a direct branch to the spin wait head {name}+{head:#x}')


def branch_target(w, a):
    """Target of the direct branch w at a (b, b.cond, cbz / cbnz, tbz / tbnz), or None."""
    if w >> 26 == 0x05:
        return a + ((((w & 0x3FFFFFF) ^ 0x2000000) - 0x2000000) << 2)
    if w & 0xFF000010 == 0x54000000 or w & 0x7E000000 == 0x34000000:
        return a + ((((w >> 5) & 0x7FFFF) ^ 0x40000) - 0x40000 << 2)
    if w & 0x7E000000 == 0x36000000:
        return a + ((((w >> 5) & 0x3FFF) ^ 0x2000) - 0x2000 << 2)
    return None


def header_text(table, marker):
    lines = [f'// {marker}: code patch sets, generated by recomp/gen.py --patches. Do not edit or commit.',
             '#pragma once', '', f'#define RT_PATCH_COUNT {len(table.sets)}',
             f'#define RT_PATCH_PAGE {table.page:#x}ull',
             '// X(index, name, env switch, default)',
             '#define RT_PATCH_SETS(X) ' + ' '.join(f'X({i}, {n}, "{e}", {d})' for i, (n, e, d) in
                                                    enumerate(table.sets)), '']
    return '\n'.join(lines)
