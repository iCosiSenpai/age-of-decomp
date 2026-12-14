"""Writes runtime/vk_known_list.h: the shaders the game is known to use, by the hash of what it registers (Age of Decomp).

  known_shaders.py --map <map> [<map> ...] --build <build folder> [<build folder> ...] [--fresh]

A developer's tool. The game records every shader variant and pipeline it meets in play beside its executable:
shader-answers.bin (stage, code hash, input id, the state the translation asked for) and pipeline-keys.bin (the input
ids of the shaders drawn together). A start with KNOWN_MAP=<file> writes every stage the game registers with its own hash
(vk_known.c vk_known_hash) and that code hash: most of them before the title, some when a battle loads, so one start into
each of several battles. This joins the three and adds the result to the
list that is there (--fresh: starts an empty one). The list holds hashes and state only: no code, text or picture of the
game, and nothing that could be turned back into one.
"""
import argparse
from pathlib import Path
import re
import struct
import sys

HERE = Path(__file__).resolve().parent.parent
LIST = HERE / "runtime/vk_known_list.h"
ANSWER, PACKED = 217, 148          # gfx_shader.c ANS_REC, ANS_PACKED
STATE, STATE_END = 72 + 16, 424    # vk_pipeline.c KeyRec: its VkPipeState after the two shader pointers
FEEDBACK = 72 + 59                 # VkPipeState.feedback: the pass samples its own attachment
NONE = 0xffff
VS, FS, CS = 0, 4, 5               # GFX_STAGE_*


def records(path, magic, version):
    data = path.read_bytes()
    if data[:8] != magic or struct.unpack_from("<I", data, 8)[0] != version:
        raise SystemExit(f"{path}: not a version {version} {magic.decode()} file")
    size = struct.unpack_from("<I", data, 12)[0]
    return [data[at:at + size] for at in range(16, len(data) - size + 1, size)]


def read_maps(paths):
    """(stage, code hash) -> the hashes of the registered stages that stand for it. The game registers some programs several
    times under control blocks that differ in nothing the lowered program shows: one that every start had is enough, else
    all of them, since each battle may bring its own."""
    starts = []
    for path in paths:
        starts.append({})
        for line in path.read_text().splitlines():
            known, stage, code = line.split()
            starts[-1].setdefault((int(stage), bytes.fromhex(code)), []).append(int(known, 16))
    out = {}
    for key in {k for s in starts for k in s}:
        common = set.intersection(*(set(s.get(key, ())) for s in starts))
        first = next(i for s in starts for i in s.get(key, ()) if not common or i in common)
        out[key] = [first] if common else sorted({i for s in starts for i in s.get(key, ())})
    return out


def read_build(folder, names):
    """The uses recorded in one build folder: {(((stage, id), answers), the same for the stage drawn with it or None, the
    pipeline's state or None)}. Only a pass that samples its own attachment needs the state: its stages cannot be
    prepared apart (vk_pipeline_known)."""
    answers = {}
    for r in records(folder / "shader-answers.bin", b"TOTKSANS", 2):
        answers[r[36:68]] = (struct.unpack_from("<I", r)[0], r[4:36], r[68:68 + PACKED])
    uses, lost = set(), 0

    def half(input_id):
        stage, code, packed = answers.get(input_id, (None, None, None))
        return [((stage, known), packed) for known in names.get((stage, code), ())]
    for r in records(folder / "pipeline-keys.bin", b"TOTKPKEY", 3):
        has_fs = struct.unpack_from("<I", r, 64)[0]
        vs, fs = half(r[:32]), half(r[32:64]) if has_fs else [None]
        uses.update((v, f, r[STATE:STATE_END] if r[FEEDBACK] else None) for v in vs for f in fs)
        lost += not (vs and fs)
    for input_id, (stage, _code, _packed) in answers.items():
        if stage == CS:
            uses.update((h, None, None) for h in half(input_id))
            lost += not half(input_id)
    return uses, lost


def numbers(text, name):
    body = re.search(r"\b" + name + r"\[[^=]*= \{(.*?)\};", text, re.S).group(1)
    return [int(x, 0) for x in re.findall(r"0x[0-9a-fA-F]+|\d+", body)]


def read_list(text):
    ids, kinds, flat = numbers(text, "known_id"), numbers(text, "known_kind"), numbers(text, "known_use")

    def sparse(name, size, wide):
        blob, out = numbers(text, name), []
        for start in numbers(text, name + "_at"):
            a = bytearray(size)
            for k in range(blob[start]):
                at = start + 1 + (2 + wide) * k
                a[blob[at] | (blob[at + 1] << 8 if wide else 0)] = blob[at + 1 + wide]
            out.append(bytes(a))
        return out
    packed, states = sparse("known_answers", PACKED, 0), sparse("known_states", STATE_END - STATE, 1)

    def half(i, a):
        return ((kinds[i], ids[i]), packed[a]) if i != NONE else None
    return {(half(a, x), half(b, y), states[s] if s != NONE else None) for a, x, b, y, s in zip(*(flat[k::5] for k in range(5)))}


def render(uses):
    stages = sorted({h[0] for u in uses for h in u[:2] if h}, key=lambda s: s[1])
    packed, states = sorted({h[1] for u in uses for h in u[:2] if h}), sorted({u[2] for u in uses if u[2]}) or [bytes(STATE_END - STATE)]
    if len(stages) >= NONE or len(packed) >= NONE:
        raise SystemExit("more stages or answers than the list's 16-bit numbers hold")
    if len({s[1] for s in stages}) != len(stages):
        raise SystemExit("two stages of different kinds share a hash")
    place, where = {s: i for i, s in enumerate(stages)}, {a: i for i, a in enumerate(packed)}

    def sparse(rows, wide):
        blob, at = bytearray(), []
        for a in rows:
            at.append(len(blob))
            set_ = [(i, b) for i, b in enumerate(a) if b]
            blob.append(len(set_))                         # more than 255 of them stop here
            for i, b in set_:
                blob += bytes((i & 255, i >> 8, b) if wide else (i, b))
        return blob, at
    (blob, at), (state, state_at) = sparse(packed, 0), sparse(states, 1)
    rows = sorted((place[u[0][0]], where[u[0][1]], place[u[1][0]] if u[1] else NONE, where[u[1][1]] if u[1] else 0,
                   states.index(u[2]) if u[2] else NONE) for u in uses)

    def lines(values, per):
        values = [str(v) for v in values]
        return "".join("    " + ", ".join(values[i:i + per]) + ",\n" for i in range(0, len(values), per))
    return (
        "// Written by tools/known_shaders.py from what the game recorded in play: do not edit. Hashes of the shader stages the\n"
        "// game registers and the state they were drawn with (vk_known.c); no code or data of the game.\n"
        "#pragma once\n#include <stdint.h>\n\n"
        f"static const uint64_t known_id[{len(stages)}] = {{\n{lines((f'0x{s[1]:016x}' for s in stages), 6)}}};\n"
        f"static const uint8_t known_kind[{len(stages)}] = {{\n{lines((s[0] for s in stages), 40)}}};\n"
        "// stage, its answers, the stage drawn with it (0xffff: none), that one's answers, the pipeline's state (0xffff: none)\n"
        f"static const uint16_t known_use[{len(rows)}][5] = {{\n{lines(('{%d, %d, %d, %d, %d}' % r for r in rows), 5)}}};\n"
        "// answers: how many bytes of the packed form are not zero, then each one's place and value\n"
        f"static const uint8_t known_answers[{len(blob)}] = {{\n{lines(blob, 32)}}};\n"
        f"static const uint32_t known_answers_at[{len(at)}] = {{\n{lines(at, 20)}}};\n"
        "// states: the same for a VkPipeState without its shaders, a place in two bytes\n"
        f"#define KNOWN_STATE_SIZE {STATE_END - STATE}\n"
        f"static const uint8_t known_states[{len(state)}] = {{\n{lines(state, 32)}}};\n"
        f"static const uint32_t known_states_at[{len(state_at)}] = {{\n{lines(state_at, 20)}}};\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--map", type=Path, nargs="+", required=True)
    parser.add_argument("--build", type=Path, nargs="+", required=True)
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--out", type=Path, default=LIST)
    args = parser.parse_args()
    names = read_maps(args.map)
    uses = set() if args.fresh or not args.out.is_file() else read_list(args.out.read_text(encoding="utf-8"))
    before = len(uses)
    for folder in args.build:
        new, lost = read_build(folder, names)
        print(f"{folder}: {len(new)} uses, {len(new - uses)} of them new; {lost} recorded ones name a program the map does not have")
        uses |= new
    if not uses:
        raise SystemExit("nothing to write")
    text = render(uses)
    if read_list(text) != uses:
        raise SystemExit("the list does not read back as it was written")
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{args.out}: {len(uses)} uses ({before} before), {len({h[0] for u in uses for h in u[:2] if h})} stages, {len(text)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
