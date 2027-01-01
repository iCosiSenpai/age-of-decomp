# Age of Decomp: GPL-3.0-or-later. The register rules are spin_waits.py's (MIT, see there).
"""Find the readers of HWAoI's 60 Hz tick word and write them as the patch table recomp/patches-hwaoi196608-ticks.txt.

Usage: tick_sites.py --exefs work/game/exefs [--out recomp/patches-hwaoi196608-ticks.txt]

The game keeps how many 60 Hz ticks an update lasts in one word of main (WORD): 1, or 2 when two players share the
screen at 30 fps. Its one writer (LATCH) copies the requested interval there at the start of each update. Movement,
animation, effects, countdowns and the camera multiply by it, divide it by 60 or add it, so an update that lasts half a
tick (120 fps) has to show half a tick to those that compute in floats, and whole ticks, as many a second as before, to
the integer counters. The same word is in Age of Calamity, of the same maker's engine (MacNativeGames games/aoc, MIT,
README and patches.py: read for where to look; its port stops at the whole-tick readers).

Every reader falls in one of these kinds:
  fraction   `ldr s` then one `ucvtf` / `scvtf`: the load reads the fraction the latch leaves in the padding word
             beside (WORD + 4, no reader of its own), and the conversion becomes a copy (`reload` 4 and `isfloat`)
  whole      an integer counter (`ldr w` then add / subs ...): it keeps reading WORD, where the latch writes the whole
             ticks of an accumulator. Float readers cut to an integer in every update (TO_INTEGER) are whole too: the
             fraction would be lost each time. So are the tests for a battle's first update (its time, which those
             whole ticks add up, not above the word): with the requested interval they hold for up to three updates
             at 90, and the camera then locks on to a captain by itself when a battle starts
  requested  a comparison with 2, a division by the word, 60 / interval, a counter's first value (others test it for
             0): they read the requested interval (REQUESTED), which is never 0
  by hand    a few integer loads that only convert, and sequences the loads above cannot describe: `site` lines in
             recomp/patches-hwaoi196608-rate.txt; the loads among them are listed here (BITS) so that the list is whole.
             Three whole loads (1248590, 12bc9b8, 12bcdb4) only give a length, which their site lines take from the fraction

The tool follows the word's address through each function that forms it (ADRP + ADD, or the GOT slot that holds it, also
through switch tables) and stops when a float reader has not exactly one conversion, when anything else can reach that
conversion, when the address is stored or passed on, or when a second writer appears. Runs on the development machine
(capstone); the table is checked in, so the installer's generator needs no disassembler.
"""
import argparse
import bisect
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
from capstone.arm64 import ARM64_OP_IMM, ARM64_OP_MEM, ARM64_OP_REG

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'recomp'), str(ROOT / 'tools')]

import gen  # noqa: E402
from layout import layout  # noqa: E402
from spin_waits import Search, norm  # noqa: E402

WORD, REQUESTED, LATCH = 0x2896720, 0x28966a8, 0x1af5b1c
SET = 'hwaoi_ticks'

# Float readers whose result an update cuts to an integer (fcvtzs / fcvtzu) and adds to what the updates before it left. Not
# 1238788: it is cut too, but only to compare a distance with the way a unit goes in this update, so it takes the fraction
TO_INTEGER = (0x1176f00, 0x1179bc4, 0x1179c4c, 0x1420df8, 0x1420e0c, 0x165e824, 0x1e02be0, 0x1e32924)
# The scheduler's own inputs: its step (interval / 60) and rate (60 / interval), which hwaoi_rate and hwaoi_step handle
SCHEDULER = (0x1af60e8, 0x1af6264)
# Comparisons with 2 (the values of the 30 fps mode), divisions by the word, a counter's per-update bound, first values
# of counters
MODE = (0xe98da0, 0xe98df4, 0xe9fa30, 0xe9fa5c, 0xf04614, 0xf08864, 0xf08a6c, 0xf13d70, 0xf1bf5c, 0xf1bfa4, 0xf75918,
        0x11864fc, 0x11bed68, 0x125e36c, 0x125e444, 0x1e1ae84, 0x1215638, 0x1432b1c, 0x14cbbec, 0xeafa94, 0x1e5d23c,
        0x11b78cc, 0x125dc2c, 0x12a9260, 0x12b6804, 0x12b97c4, 0x12b99b8, 0x1e705b4, 0x1e78a14)
# Integer loads whose value is only converted: they read the fraction's bits; {load: its conversions}. 0x1714bd8's
# conversion is a site line
BITS = {0xe3d8a8: (0xe3d8ac,), 0xf2442c: (0xf2444c,), 0x1e363b0: (0x1e363b8, 0x1e363f4), 0x1e363ec: (0x1e363f4,),
        0x1714bd8: ()}
# (function, argument register) that keeps the address over a stretch without calls; the calls after it only look as if
# they took it. Anything else with the address in x0..x7 at a call stops the tool
KEPT = {(0x11d0560, 2)}

CALLS = ('bl', 'blr', 'blraa', 'blrab', 'blraaz', 'blrabz')
ENDS = ('ret', 'retaa', 'retab', 'braa', 'brab', 'braaz', 'brabz', 'udf')
CONVERT = ('ucvtf', 'scvtf')


class Error(SystemExit):
    pass


class Main:
    def __init__(self, exefs):
        mods = {n: b for n, b, _ in layout(exefs)}
        self.mod = gen.Module('main', exefs / 'main', mods['main'], 'c')
        self.img = self.mod.image
        self.text = self.mod.hi - self.mod.base
        starts, _ = gen.discover(self.mod)
        self.starts = [(self.mod.lo - self.mod.base) + int(s) * 4 for s in starts]
        self.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        self.md.detail = self.md.skipdata = True
        self.code, self.calls = {}, set()

    def word(self, a):
        return struct.unpack_from('<I', self.img, a)[0]

    def function(self, a):
        return self.starts[bisect.bisect_right(self.starts, a) - 1]

    def instructions(self, f):
        """(instructions of the function at f, {address: index}, indices a switch table may reach)."""
        if f not in self.code:
            i = bisect.bisect_right(self.starts, f)
            end = self.starts[i] if i < len(self.starts) else self.text
            code = list(self.md.disasm(self.img[f:end], f))
            direct = set()
            for x in code:
                if x.id and (x.mnemonic in ('b', 'cbz', 'cbnz', 'tbz', 'tbnz') or x.mnemonic.startswith('b.')):
                    direct.add(x.operands[-1].imm)
            table = [k for k in range(1, len(code)) if code[k - 1].mnemonic in ENDS + ('b', 'br') and
                     code[k].address not in direct and code[k].id and code[k].mnemonic not in ('udf', 'nop')]
            self.code[f] = code, {x.address: k for k, x in enumerate(code)}, table
        return self.code[f]

    def slots(self, target):
        """Data words that hold the target's offset: GOT slots (this build relocates them with RELR, in place)."""
        out, i = [], self.img.find(struct.pack('<Q', target))
        while i >= 0:
            if i % 8 == 0 and i >= self.text:
                out.append(i)
            i = self.img.find(struct.pack('<Q', target), i + 1)
        return out

    def next(self, k, x, code, idx, table):
        m, out = x.mnemonic, [k + 1] if k + 1 < len(code) else []
        if not x.id:
            return out
        if m == 'b':
            return [idx[x.operands[0].imm]] if x.operands[0].imm in idx else []
        if m.startswith('b.') or m in ('cbz', 'cbnz', 'tbz', 'tbnz'):
            if x.operands[-1].imm in idx:
                out.append(idx[x.operands[-1].imm])
            return out
        if m == 'br':
            return list(table)
        return [] if m in ENDS else out


def rw(x):
    """Registers read and written; a constant move reads none (capstone lists the destination of `fmov s8, #1.0`)."""
    if not x.id:
        return set(), set()
    read, written = Search.rw(x)
    if x.mnemonic in ('fmov', 'movi', 'mvni', 'mov') and x.operands[1].type != ARM64_OP_REG:
        read = set()
    return read, written


def adrp_target(w, pc):
    imm = (w >> 5 & 0x7FFFF) << 2 | w >> 29 & 3
    return (pc & ~0xFFF) + ((imm - (1 << 21) if imm & 1 << 20 else imm) << 12)


def readers(main, target):
    """{address: (function, 'load' | 'store')} of every access to the u32 at target."""
    slots = set(main.slots(target))
    pages = {target & ~0xFFF} | {s & ~0xFFF for s in slots}
    funcs = sorted({main.function(a) for a in range(0, main.text, 4)
                    if main.word(a) & 0x9F000000 == 0x90000000 and adrp_target(main.word(a), a) in pages})
    out = {}
    for f in funcs:
        out.update(accesses(main, f, target, slots, pages))
    return out, slots


def accesses(main, f, target, slots, pages):
    """Forward may-analysis: which registers hold the page, the slot's address or the word's (with an offset)."""
    code, idx, table = main.instructions(f)
    seen, work, out = [None] * len(code), [0], {}
    if code:
        seen[0] = {}
    while work:
        k = work.pop()
        x, st = code[k], {r: set(v) for r, v in seen[k].items()}
        m, ops = x.mnemonic, x.operands if x.id else []
        reg = [norm(x.reg_name(o.reg)) for o in ops if o.type == ARM64_OP_REG]
        mem = next((o.mem for o in ops if o.type == ARM64_OP_MEM), None)
        base = norm(x.reg_name(mem.base)) if mem and mem.base else None
        dst = None   # {register: new value} of this instruction, the written registers otherwise lose theirs
        if m == 'adrp':
            dst = {reg[0]: {('page', ops[1].imm)} if ops[1].imm in pages else set()}
        elif m in CALLS:
            main.calls.update({(x.address, n) for n in range(8) if ('addr', 0) in st.get(f'x{n}', ())})
            dst = {r: set() for r in st if r[0] == 'x' and int(r[1:]) < 19 or r == 'x30'}
        elif m == 'add' and len(ops) >= 3 and ops[2].type == ARM64_OP_IMM and reg[1] in st:
            add = ops[2].imm << (ops[2].shift.value if ops[2].shift.type else 0)
            new = set()
            for kind, v in st[reg[1]]:
                if kind == 'page' and v + add in slots:
                    new.add(('slot', 0))
                elif kind == 'page' and abs(v + add - target) < 0x100:
                    new.add(('addr', v + add - target))
                elif kind == 'addr':
                    new.add(('addr', v + add))
            dst = {reg[0]: new}
        elif m == 'mov' and len(reg) == 2:
            dst = {reg[0]: set(st.get(reg[1], ()))}
        elif mem and base == 'sp' and m in ('str', 'stp', 'stur', 'ldr', 'ldp', 'ldur') and not mem.index:
            dst = {}
            for n, r in enumerate(reg):
                key = f's{mem.disp + 8 * n}'
                if m[0] == 's':
                    dst[key] = {v for v in st.get(r, ()) if v[0] == 'addr'}
                else:
                    dst[r] = set(st.get(key, ()))
            if x.writeback:
                dst.update({r: set() for r in st if r[0] == 's'})
        elif mem and base in st and not mem.index:
            load = m.startswith('ld')
            new = set()
            for kind, v in st[base]:
                at = v + mem.disp
                if (kind, at) == ('addr', 0) or kind == 'page' and at == target:
                    out[x.address] = f, 'load' if load else 'store'
                elif load and (kind == 'page' and at in slots or kind == 'slot' and mem.disp == 0):
                    new.add(('addr', 0))
            if load:
                dst = {r: set() for r in rw(x)[1]}
                dst[reg[0]] = new
        if mem and m.startswith('st') and base != 'sp' and any(('addr', 0) in st.get(r, ()) for r in reg):
            raise Error(f'{x.address:#x}: the address is stored')
        if dst is None:
            dst = {r: set() for r in rw(x)[1]}
        for r, v in dst.items():
            if v:
                st[r] = v
            else:
                st.pop(r, None)
        for n in main.next(k, x, code, idx, table):
            if seen[n] is None:
                seen[n] = {r: set(v) for r, v in st.items()}
                work.append(n)
                continue
            grew = False
            for r, v in st.items():
                have = seen[n].setdefault(r, set())
                if not v <= have:
                    have |= v
                    grew = True
            if grew:
                work.append(n)
    return out


def conversions(main, f, a):
    """Addresses of the instructions that read the register loaded at a, followed until it is written again."""
    code, idx, table = main.instructions(f)
    x = code[idx[a]]
    r = norm(x.reg_name(x.operands[0].reg))
    seen, work, out = set(), [k for k in main.next(idx[a], x, code, idx, table)], set()
    while work:
        k = work.pop()
        if k in seen:
            continue
        seen.add(k)
        x = code[k]
        read, written = rw(x)
        if r in read:
            out.add(x.address)
        if r in written or x.mnemonic in CALLS and not (r[0] == 'v' and 8 <= int(r[1:]) <= 15):
            continue
        work += main.next(k, x, code, idx, table)
    return out


def definitions(main, f, a):
    """Addresses whose instruction defines the register the conversion at a reads ('entry': the function's caller)."""
    code, idx, table = main.instructions(f)
    r = norm(code[idx[a]].reg_name(code[idx[a]].operands[1].reg))
    seen, work = [None] * len(code), [0]
    seen[0] = {'entry'}
    while work:
        k = work.pop()
        x = code[k]
        d = seen[k]
        if r in rw(x)[1] or x.mnemonic in CALLS and not (r[0] == 'v' and 8 <= int(r[1:]) <= 15):
            d = {x.address}
        for n in main.next(k, x, code, idx, table):
            if seen[n] is None:
                seen[n] = set(d)
                work.append(n)
            elif not d <= seen[n]:
                seen[n] |= d
                work.append(n)
    return seen[idx[a]]


def lines(kind, addresses):
    out, row = [], ''
    for a in sorted(addresses):
        if row and len(row) + 9 > 118:
            out.append(row)
            row = ''
        row = (row or f'{kind}') + f' {a:08x}'
    return out + [row] if row else out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--exefs', type=Path, required=True)
    ap.add_argument('--out', type=Path, default=ROOT / 'recomp/patches-hwaoi196608-ticks.txt')
    args = ap.parse_args()
    m = Main(args.exefs)
    found, slots = readers(m, WORD)
    if [a for a, (_, k) in found.items() if k == 'store'] != [LATCH]:
        raise Error('the tick word has other writers than the latch')
    passed = {(m.function(a), n) for a, n in m.calls} - KEPT
    if passed:
        raise Error('the address goes into a call in ' + ' '.join(f'{f:#x} (x{n})' for f, n in sorted(passed)))
    if readers(m, WORD + 4)[0]:
        raise Error('the padding word beside the tick word is in use')
    loads = {a: f for a, (f, k) in found.items() if k == 'load'}
    kinds = {a: next(m.md.disasm(m.img[a:a + 4], a)) for a in loads}
    listed = [*TO_INTEGER, *SCHEDULER, *MODE, *BITS]
    if len(set(listed)) != len(listed) or set(listed) - set(loads):
        raise Error('a listed reader is not a reader: ' + ' '.join(f'{a:#x}' for a in set(listed) - set(loads)))
    fraction, floats = [], {}
    for a, f in sorted(loads.items()):
        x = kinds[a]
        if x.reg_name(x.operands[0].reg)[0] != 's' or a in TO_INTEGER or a in SCHEDULER:
            continue
        code, idx, _ = m.instructions(f)
        use = conversions(m, f, a)
        if len(use) != 1 or code[idx[min(use)]].mnemonic not in CONVERT:
            raise Error(f'{a:#x}: a float reader with the uses {sorted(map(hex, use))}')
        fraction.append(a)
        floats.setdefault(min(use), (f, set()))[1].add(a)
    for c, (f, sources) in floats.items():
        other = definitions(m, f, c) - sources
        if other:
            raise Error(f'{c:#x}: also reached by {sorted(hex(o) if isinstance(o, int) else o for o in other)}')
    bits = sorted({c for cs in BITS.values() for c in cs})
    whole = sum(1 for a, x in kinds.items()
                if x.reg_name(x.operands[0].reg)[0] == 'w' and a not in MODE and a not in BITS)
    text = ['# Generated by tools/tick_sites.py from the exact main of the game profile: do not edit. Loaded after',
            '# patches-hwaoi196608-rate.txt, which has the set, the latch and what these lines cannot say.',
            f'# The 60 Hz tick word main+{WORD:x}: {len(loads)} loads in {len(set(loads.values()))} functions, one '
            f'writer (main+{LATCH:x}).',
            f'# {len(fraction)} float readers ({len(floats)} conversions) and {len(BITS)} loads of its bits take the '
            f'fraction at main+{WORD + 4:x};',
            f'# {len(MODE) + len(SCHEDULER)} readers take the requested interval main+{REQUESTED:x}; the other '
            f'{whole} integer loads and {len(TO_INTEGER)} float ones',
            '# keep the word: whole ticks.']
    text += lines(f'reload {SET} main 4', fraction + list(BITS))
    text += lines(f'isfloat {SET} main', list(floats) + bits)
    text += lines(f'reload {SET} main {REQUESTED - WORD}', MODE + SCHEDULER)
    args.out.write_text('\n'.join(text) + '\n', encoding='utf-8', newline='\n')
    print(f'{args.out}: {len(fraction)} + {len(BITS)} fraction loads, {len(floats)} + {len(bits)} conversions, '
          f'{len(MODE) + len(SCHEDULER)} requested, {whole} + {len(TO_INTEGER)} whole; slots {[hex(s) for s in slots]}')


if __name__ == '__main__':
    main()
