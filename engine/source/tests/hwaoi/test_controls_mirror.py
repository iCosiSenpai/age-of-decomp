"""The launcher's Controls page shows what the game will do: its src/lib/controls.ts and src-tauri/src/gamepad.rs
mirror runtime/input.c (who plays with what, whose buttons a gamepad has) and must agree with it, and so must the menu's
own copy in runtime/ui/binds_page.cpp. The real files answer the same questions here: input.c through
input_pads_fixture.c, controls.ts through Node, which reads TypeScript since 22.18."""
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_input_pads as pads  # noqa: E402

ROOT = pads.ROOT
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

LAUNCHER = ROOT.parents[1] / "apps" / "launcher"
NODE = shutil.which("node")
SCRIPT = """
import { registerHooks } from 'node:module';
import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
registerHooks({ resolve: (name, context, next) => name.endsWith('i18n.svelte')
  ? { url: 'data:text/javascript,export const tr = (text) => text;', shortCircuit: true } : next(name, context) });
const { owners, padMaker, padOfValue } = await import(pathToFileURL(process.argv[2]).href);
const { cases, types } = JSON.parse(readFileSync(0, 'utf8'));
const out = { owners: [], named: [], makers: {} };
for (const [one, two, ...guids] of cases) {
  const list = guids.map((guid, i) => ({ id: i + 1, guid, name: guid, type: 'standard', labels: [] }));
  const o = owners(list, { player1_device: one, player2_device: two });
  out.owners.push([o.keyboard, ...list.map((p) => o.pads.get(p.id))]);
  out.named.push([one, two].map((v) => list.indexOf(padOfValue(list, v))));
}
for (const type of types) out.makers[type] = padMaker({ type, gen2: false, labels: ['a', 'b', 'x', 'y'] });
console.log(JSON.stringify(out));
"""


def node_reads_typescript():
    if not NODE:
        return False
    text = subprocess.run([NODE, "--version"], capture_output=True, text=True).stdout
    version = tuple(int(n) for n in re.findall(r"\d+", text)[:2])
    return version >= (22, 18) and version[0] != 23


def guid(bus, vendor, product, name=0x1234):
    return b"".join(n.to_bytes(2, "little") for n in (bus, name, vendor, 0, product, 0, 1, 0x68)).hex()


@unittest.skipUnless(pads.READY and node_reads_typescript(), pads.WHY + ", and Node 22.18 or newer")
class ControlsMirror(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="aod-controls-mirror-")
        cls.addClassCleanup(temp.cleanup)
        folder = Path(temp.name)
        family = folder / "family.h"
        family.write_text(function((ROOT / "runtime/ui/binds_page.cpp").read_text(encoding="utf-8"),
                                   "static int pad_family_of_type("), encoding="utf-8")
        exe = pads.build(folder, f'-DBINDS_PAGE_FAMILY="{family.as_posix()}"')
        cable, wireless = guid(3, 0x57E, 0x2009), guid(5, 0x57E, 0x2009, 0x9999)
        models = [cable, wireless, guid(3, 0x54C, 0xCE6), guid(5, 0x54C, 0xCE6), guid(3, 0x45E, 0xB12),
                  b"\3\0\x34\x12Gamepad X\0\0\0".hex(), b"\3\0\x34\x12Gamepad Y\0\0\0".hex()]
        pick = random.Random(153)
        cls.cases = [[f"pad:{cable}:0", "auto", wireless], 
                     ["keyboard", f"pad:{wireless}:0", guid(3, 0x45E, 0xB12), cable],
                     [f"pad:{models[5]}:0", "none", models[6]]]
        for _ in range(3000):
            devices = [pick.choice(["auto", "auto", "keyboard", "none",
                                    f"pad:{pick.choice(models)}:{pick.randrange(3)}"])
                       for _ in range(2)]
            cls.cases.append(devices + [pick.choice(models) for _ in range(pick.randrange(5))])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TOTK_", "HWAOI_"))}
        run = subprocess.run([str(exe), "mirror"], cwd=folder, env=env, capture_output=True, text=True, timeout=60,
                             input="".join(" ".join(c) + "\n" for c in cls.cases))
        if run.returncode:
            raise AssertionError(run.stdout[-2000:] + run.stderr)
        cls.game = [[int(n) for n in line[2:].split()] for line in run.stdout.splitlines() if line.startswith("> ")]
        cls.families = {int(t): (int(a), int(b)) for t, a, b in
                        re.findall(r"^type (\d+) (-?\d+) (-?\d+)$", run.stdout, re.M)}
        kinds = (LAUNCHER / "src-tauri/src/gamepad.rs").read_text(encoding="utf-8")
        cls.kinds = {int(n): k for n, k in
                     re.findall(r'^\s+(\d+) => "(\w+)",', kinds[kinds.index("fn kind_of("):], re.M)}
        script = folder / "mirror.mjs"
        script.write_text(SCRIPT, encoding="utf-8")
        run = subprocess.run([NODE, "--no-warnings", str(script), str(LAUNCHER / "src/lib/controls.ts")], env=env,
                             capture_output=True, text=True, timeout=60, encoding="utf-8",
                             input=json.dumps({"cases": cls.cases, "types": [*cls.kinds.values(), "unknown"]}))
        if run.returncode:
            raise AssertionError(run.stdout + run.stderr)
        cls.launcher = json.loads(run.stdout)

    def test_the_same_player_for_every_device(self):
        self.assertEqual(len(self.game), len(self.cases))
        wrong = [(c, g, t) for c, g, t in zip(self.cases, self.game, self.launcher["owners"]) if g != t]
        self.assertFalse(wrong, f"{len(wrong)} of {len(self.cases)} differ, first: devices and pads, input.c, "
                                f"controls.ts {wrong[:1]}")

    def test_a_pad_chosen_on_its_cable_plays_over_bluetooth(self):
        self.assertEqual([self.game[0], self.game[1]], [[0, 0], [0, -1, 1]])
        self.assertEqual(self.launcher["named"][0], [0, -1])
        self.assertEqual(self.launcher["named"][1], [-1, 1])
        self.assertEqual(self.game[2], [0, -1],
                         "another pad whose GUID is made of its name was taken for the chosen one")

    def test_the_same_maker_for_every_kind_of_pad(self):
        names = ["generic", "xbox", "playstation", "nintendo"]   # PAD_FAMILY_*
        self.assertEqual(sorted(self.families), list(range(14)))
        for number, (game, menu) in self.families.items():
            kind = self.kinds.get(number, "unknown")
            self.assertEqual(game, menu, f"SDL's type {number}: input.c and binds_page.cpp")
            self.assertEqual(names[game], self.launcher["makers"][kind],
                             f"SDL's type {number}, {kind}: input.c and controls.ts")
        self.assertEqual(names[self.families[12][0]], "xbox")


if __name__ == "__main__":
    unittest.main()
