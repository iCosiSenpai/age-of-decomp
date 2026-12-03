"""Translator patch 0006 (every SPIR-V local starts at zero), on original hand-assembled Maxwell fragment shaders: no
game bytes.

Ryujinx keeps registers and predicates in SPIR-V Function variables, and its goto elimination builds tests such as
`!cond || gotoFlag` whose cond the native program does not write on the goto's path. Without an initializer such a
read is an undefined value, and in cs e697777647454fab it sits in the test that ends a goto's loop (the dispatch where
NVIDIA's 591 drivers lost the device: GitHub #64, #45). With patch 0006 every Function variable has an OpConstantNull
initializer, so no path reads one before a value is stored. The cases branch over the instruction that writes a
predicate; in the loop case goto elimination's exit test reads a condition variable that nothing wrote on the goto's
path. Without the patch both checks fail (no initializers; that load found by the must-store analysis), with it neither
can."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from xlate_smoke import EXIT, PT, SCHED, fragment_code, mov32i  # noqa: E402

EXE = Path(os.environ.get("HWAOI_TEST_XLATE", str(ROOT / "work/build/hwaoi196608/xlate-managed-irbanks/" /
                                                     ("totk_xlate.exe" if os.name == "nt" else "totk_xlate"))))

OP_LABEL, OP_BRANCH, OP_BRANCH_COND, OP_SWITCH, OP_RETURN, OP_KILL, OP_STORE = 248, 249, 250, 251, 253, 252, 62
OP_UNREACHABLE, OP_TERMINATE, OP_VARIABLE, OP_LOAD, OP_FUNCTION, OP_FUNCTION_END = 255, 4416, 59, 61, 54, 56
OP_RETURN_VALUE = 254
STORAGE_FUNCTION = 7


def isetp_ne(pred, a, bank, word):
    # ISETP.NE.U32.AND P<pred>, PT, R<a>, c[bank][word], PT (the fields of Ryujinx's InstIsetpC).
    return (0x4B60000000000000 | (5 << 49) | (7 << 39) | (bank << 34) | (word << 20) | PT | (a << 8) |
            (pred << 3) | 7)


def bra(label, pred=7, negate=False):
    """BRA to a label, under @P<pred> or @!P<pred>: resolved by assemble()."""
    return ("bra", label, pred | (8 if negate else 0))


def assemble(ops):
    """Labels (strings) and instructions, laid out three to a scheduling word; BRA's 24-bit offset counts from the
    instruction after it (Ryujinx InstBra: address + 8 + offset)."""
    slots, labels = [], {}
    for op in ops:
        if isinstance(op, str):
            labels[op] = len(slots)
        else:
            slots.append(op)
    def address(i):   # byte address of slot i: a scheduling word before every three instructions
        return (i // 3) * 32 + 8 + (i % 3) * 8
    words = []
    for i, op in enumerate(slots):
        if isinstance(op, tuple):
            target = address(labels[op[1]]) if labels[op[1]] < len(slots) else address(len(slots))
            offset = (target - (address(i) + 8)) & 0xFFFFFF
            op = 0xE24000000000000F | (op[2] << 16) | (offset << 20)
        if i % 3 == 0:
            words.append(SCHED)
        words.append(op)
    while len(words) % 4:
        words.append(EXIT)
    return fragment_code()[:80] + struct.pack(f"<{len(words)}Q", *words)


COLOUR = [mov32i(0, 1.0), mov32i(1, 0.5), mov32i(2, 0.25), mov32i(3, 1.0)]
CASES = {
    # @P0 jumps over the ISETP that writes P1, and P1 is tested after the jump's target.
    "skips_the_write": COLOUR + [isetp_ne(0, 255, 0, 10), bra("L1", 0), isetp_ne(1, 255, 0, 11),
                                 mov32i(0, 0.75), "L1", bra("L2", 1, negate=True), mov32i(1, 0.125), "L2", EXIT],
    # A jump into the middle of the branch that writes P1 and a second jump out of it: goto elimination's flags.
    "crossing_jumps": COLOUR + [isetp_ne(0, 255, 0, 10), bra("MID", 0), isetp_ne(1, 255, 0, 11), bra("END", 1),
                                mov32i(0, 0.75), "MID", bra("END", 1, negate=True), mov32i(1, 0.125), "END", EXIT],
    # A loop whose body jumps forward past the ISETP that writes P2, which the loop's back branch then tests. Goto
    # elimination ends the outer loop with `while (cond || gotoFlag)`, and on the goto's path cond was never written:
    # the shape of cs e697777647454fab's loops (without patch 0006 the analysis below finds that load).
    "loop_exit_after_a_goto": COLOUR + ["TOP", isetp_ne(0, 255, 0, 10), bra("F", 0), isetp_ne(1, 255, 0, 11),
                                        bra("G", 1, negate=True), mov32i(0, 0.75), bra("TOP"), "F",
                                        isetp_ne(2, 255, 0, 12), "G", bra("TOP", 2), mov32i(1, 0.5), EXIT],
}


def instructions(data):
    words = struct.unpack(f"<{len(data) // 4}I", data)
    assert words[0] == 0x07230203
    offset = 5
    while offset < len(words):
        count, opcode = words[offset] >> 16, words[offset] & 65535
        assert count and offset + count <= len(words)
        yield opcode, words[offset + 1:offset + count]
        offset += count


def function_variables(ops):
    """(result id, has an initializer) of every Function-storage OpVariable."""
    return [(o[1], len(o) > 3) for op, o in ops if op == OP_VARIABLE and o[2] == STORAGE_FUNCTION]


def unwritten_loads(ops):
    """Loads of a Function variable that some path from its function's entry reaches before any store to it."""
    found = []
    functions, current = [], None
    for op, o in ops:
        if op == OP_FUNCTION:
            current = []
        elif op == OP_FUNCTION_END:
            functions.append(current)
            current = None
        elif current is not None:
            current.append((op, o))
    for body in functions:
        declared = [o[1] for op, o in body if op == OP_VARIABLE and o[2] == STORAGE_FUNCTION]
        variables = {v: k for k, v in enumerate(declared)}
        initialised = {o[1] for op, o in body if op == OP_VARIABLE and o[2] == STORAGE_FUNCTION and len(o) > 3}
        blocks, order, label, code = {}, [], None, []
        for op, o in body:
            if op == OP_LABEL:
                label, code = o[0], []
                order.append(label)
                continue
            if label is None:
                continue
            code.append((op, o))
            succ = None
            if op == OP_BRANCH:
                succ = [o[0]]
            elif op == OP_BRANCH_COND:
                succ = [o[1], o[2]]
            elif op == OP_SWITCH:
                succ = [o[1]] + list(o[3::2])
            elif op in (OP_RETURN, OP_RETURN_VALUE, OP_KILL, OP_UNREACHABLE, OP_TERMINATE):
                succ = []
            if succ is not None:
                blocks[label] = (code, succ)
                label = None
        if not order:
            continue
        full = (1 << len(variables)) - 1
        start = sum(1 << variables[v] for v in initialised if v in variables)
        stores = {b: sum(1 << variables[o[0]] for op, o in code if op == OP_STORE and o[0] in variables)
                  for b, (code, _) in blocks.items()}
        preds = {b: [] for b in blocks}
        for b, (_, succ) in blocks.items():
            for s in succ:
                preds[s].append(b)
        into = {b: full for b in blocks}
        into[order[0]] = start
        changed = True
        while changed:
            changed = False
            for b in order[1:]:
                have = full if preds[b] else start
                for p in preds[b]:
                    have &= into[p] | stores[p]
                if have != into[b]:
                    into[b], changed = have, True
        for b in order:
            have = into[b]
            for op, o in blocks[b][0]:
                if op == OP_LOAD and o[2] in variables and not have >> variables[o[2]] & 1:
                    found.append(o[2])
                if op == OP_STORE and o[0] in variables:
                    have |= 1 << variables[o[0]]
    return found


@unittest.skipUnless(EXE.is_file(), f"translator not built: {EXE} (py tools/engine.py translator)")
class ZeroInitialisedLocalsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="zero-locals-")
        folder = Path(cls.tmp.name)
        requests = []
        for name, ops in CASES.items():
            code = folder / f"{name}.bin"
            code.write_bytes(assemble(ops))
            job = dict(key=name, stage="ps", code=str(code), debug=False, fout={"0": "float"})
            requests.append(json.dumps(dict(job=job, out=str(folder))))
        cls.result = subprocess.run([str(EXE), "--serve"], input="\n".join(requests) + "\n", capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=60)
        cls.folder = folder

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def module(self, key):
        return list(instructions((self.folder / f"{key}.spv").read_bytes()))

    def test_every_case_translates(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        self.assertEqual(self.result.stdout.splitlines(), [f"ok {k}" for k in CASES])

    def test_every_function_variable_has_an_initializer(self):
        for name in CASES:
            with self.subTest(name=name):
                variables = function_variables(self.module(name))
                self.assertTrue(variables, "no Function variable: the case does not exercise the declaration")
                self.assertEqual([v for v, init in variables if not init], [])

    def test_no_path_reads_a_local_before_a_value_is_stored(self):
        for name in CASES:
            with self.subTest(name=name):
                self.assertEqual(unwritten_loads(self.module(name)), [])


if __name__ == "__main__":
    unittest.main()
