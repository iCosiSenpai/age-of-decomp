"""Translator patch 0005 (KIL demotes to a helper invocation), on original hand-assembled Maxwell fragment shaders: no
game bytes.

On NVIDIA hardware KIL turns the thread into a helper and execution goes on with the next instruction. Translated as a
terminating OpKill, the code after a predicated KIL is unreachable for the killed invocations, and AMD's LLVM-based
Windows compiler removed the guard that code holds; with derivatives in a later loop its whole-quad mode then brought
killed pixels back into a loop whose exit it had rewritten for live pixels only (GitHub #55, the Radeon GPU hang).
With "demote": true the translator must emit OpDemoteToHelperInvocation, keep translating after KIL, and the code
after it must be reachable from the demote. Without the job field the old translation stays as it was."""
import glob
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from xlate_smoke import EXIT, PT, SCHED, fragment_code, mov32i  # noqa: E402

EXE = Path(os.environ.get("HWAOI_TEST_XLATE", str(ROOT / "work/build/hwaoi196608/xlate-managed-irbanks/" /
                                                     ("totk_xlate.exe" if os.name == "nt" else "totk_xlate"))))


def spirv_val():
    named = os.environ.get("HWAOI_TEST_SPIRV_VAL")
    places = [Path(named)] if named else []
    places += [Path("F:/GCC/ucrt64/bin/spirv-val.exe")]
    places += [Path(p) for p in sorted(glob.glob("C:/VulkanSDK/*/Bin/spirv-val.exe"), reverse=True)]
    found = shutil.which("spirv-val")
    places += [Path(found)] if found else []
    return next((p for p in places if p.is_file()), None)


VAL = spirv_val()

OP_LABEL, OP_BRANCH, OP_BRANCH_COND, OP_SWITCH, OP_RETURN, OP_KILL, OP_STORE = 248, 249, 250, 251, 253, 252, 62
OP_UNREACHABLE, OP_TERMINATE, OP_VARIABLE, OP_LOAD, OP_DECORATE, OP_ACCESS_CHAIN = 255, 4416, 59, 61, 71, 65
OP_DEMOTE, OP_IS_HELPER = 5380, 5381
CAP_DEMOTE = 5379
STORAGE_OUTPUT, STORAGE_INPUT, DECORATION_BUILTIN, BUILTIN_HELPER = 3, 1, 11, 23


def kil(predicate=7, negate=False):
    # Maxwell KIL with the flow test T: an EXIT encoding with opcode bits 111000110011.
    return 0xE33000000000000F | ((predicate | (8 if negate else 0)) << 16)


def s2r(dest, sr):
    return 0xF0C8000000000000 | PT | (sr << 20) | dest


def program(ops):
    words = []
    for i in range(0, len(ops), 3):
        batch = ops[i:i + 3]
        words += [SCHED] + batch + [EXIT] * (3 - len(batch))
    return fragment_code()[:80] + struct.pack(f"<{len(words)}Q", *words)


COLOUR = [mov32i(0, 1.0), mov32i(1, 0.5), mov32i(2, 0.25), mov32i(3, 1.0)]
CASES = {
    # @!P0 KIL, then the colour: the code a killed pixel runs on to (HWAoI's light shaders write their outputs and
    # EXIT after their KIL, and only then reach the loop).
    "predicated": [kil(0, negate=True)] + COLOUR + [EXIT],
    # An unconditional KIL with code after it: the decoder has to go on past it.
    "unconditional": [kil()] + COLOUR + [EXIT],
    # SR_THREAD_KILL (19) after a KIL must read the current helper state, not the built-in loaded once.
    "thread_kill": [kil(0, negate=True)] + COLOUR[:3] + [s2r(3, 19), EXIT],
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


def blocks(ops):
    """Basic blocks of the module's functions: label -> (instructions, successor labels)."""
    out, label, body = {}, None, []
    for op, operands in ops:
        if op == OP_LABEL:
            label, body = operands[0], []
            continue
        if label is None:
            continue
        body.append((op, operands))
        succ = None
        if op == OP_BRANCH:
            succ = [operands[0]]
        elif op == OP_BRANCH_COND:
            succ = [operands[1], operands[2]]
        elif op == OP_SWITCH:
            succ = [operands[1]] + list(operands[3::2])
        elif op in (OP_RETURN, OP_KILL, OP_UNREACHABLE, OP_TERMINATE, 254):
            succ = []
        if succ is not None:
            out[label] = (body, succ)
            label = None
    return out


def reachable(graph, start):
    seen, todo = set(), [start]
    while todo:
        b = todo.pop()
        if b not in seen:
            seen.add(b)
            todo += graph[b][1]
    return seen


def output_store_after_kill(ops):
    """True when an output store is reachable from the block that kills or demotes, after that instruction."""
    outputs = {o[1] for op, o in ops if op == OP_VARIABLE and o[2] == STORAGE_OUTPUT}
    outputs |= {o[1] for op, o in ops if op == OP_ACCESS_CHAIN and o[2] in outputs}
    graph = blocks(ops)
    for label, (body, _) in graph.items():
        for i, (op, _) in enumerate(body):
            if op not in (OP_KILL, OP_DEMOTE):
                continue
            after = [b for b in reachable(graph, label) if b != label]
            stores = [x for x in body[i + 1:] if x[0] == OP_STORE]
            for b in after:
                stores += [x for x in graph[b][0] if x[0] == OP_STORE]
            return any(s[1][0] in outputs for s in stores)
    return False


@unittest.skipUnless(EXE.is_file(), f"translator not built: {EXE} (py tools/engine.py translator)")
class KilDemoteTranslatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="kil-demote-")
        folder = Path(cls.tmp.name)
        requests, cls.keys = [], []
        for name, ops in CASES.items():
            code = folder / f"{name}.bin"
            code.write_bytes(program(ops))
            for demote in (False, True):
                key = f"{name}_{'demote' if demote else 'kill'}"
                job = dict(key=key, stage="ps", code=str(code), debug=False, fout={"0": "float"})
                if demote:
                    job["demote"] = True
                requests.append(json.dumps(dict(job=job, out=str(folder))))
                cls.keys.append(key)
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
        self.assertEqual(self.result.stdout.splitlines(), [f"ok {k}" for k in self.keys])

    def test_without_the_host_answer_kil_stays_a_terminating_discard(self):
        for name in CASES:
            with self.subTest(name=name):
                ops = self.module(f"{name}_kill")
                self.assertTrue(any(op == OP_KILL for op, _ in ops))
                self.assertFalse(any(op in (OP_DEMOTE, OP_IS_HELPER) for op, _ in ops))
                self.assertNotIn((CAP_DEMOTE,), [o for op, o in ops if op == 17])

    def test_demote_keeps_the_code_after_kil_reachable(self):
        for name in CASES:
            with self.subTest(name=name):
                ops = self.module(f"{name}_demote")
                self.assertFalse(any(op == OP_KILL for op, _ in ops), "a terminating OpKill is left")
                self.assertEqual(sum(op == OP_DEMOTE for op, _ in ops), 1)
                self.assertIn((CAP_DEMOTE,), [o for op, o in ops if op == 17])
                self.assertTrue(any(op == 10 and bytes(struct.pack(f"<{len(o)}I", *o)).rstrip(b"\0") ==
                                    b"SPV_EXT_demote_to_helper_invocation" for op, o in ops))
                self.assertTrue(output_store_after_kill(ops), "the colour written after KIL is unreachable")

    def test_the_old_translation_loses_that_code(self):
        # The failing control: with OpKill nothing after the KIL is reachable from the kill (the reason LLVM could
        # drop the guards in that code).
        for name in ("predicated", "unconditional"):
            with self.subTest(name=name):
                self.assertFalse(output_store_after_kill(self.module(f"{name}_kill")))

    def test_thread_kill_reads_the_current_helper_state(self):
        ops = self.module("thread_kill_demote")
        self.assertTrue(any(op == OP_IS_HELPER for op, _ in ops))
        ops = self.module("thread_kill_kill")
        helper = {o[0] for op, o in ops if op == OP_DECORATE and o[1:] == (DECORATION_BUILTIN, BUILTIN_HELPER)}
        self.assertTrue(helper, "S2R SR_THREAD_KILL reads HelperInvocation without demote")
        self.assertFalse(any(op == OP_IS_HELPER for op, _ in ops))

    @unittest.skipUnless(VAL, "spirv-val not found (HWAOI_TEST_SPIRV_VAL)")
    def test_spirv_validates_for_vulkan_1_3(self):
        for key in self.keys:
            with self.subTest(key=key):
                path = self.folder / f"{key}.spv"
                checked = subprocess.run([str(VAL), "--target-env", "vulkan1.3", path.name], cwd=path.parent,
                                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                                         timeout=30)
                self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)


if __name__ == "__main__":
    unittest.main()
