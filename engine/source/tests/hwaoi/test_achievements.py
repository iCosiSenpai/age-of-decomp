"""Achievements (runtime/achievements.c): what the list's events mean in the game's memory, which of them count as done now and
which came with a save, and the channel to RecompLauncher, with this test at its other end."""
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "tests/hwaoi"
LIST = ("story:1,story:28,challenge:101,stories:2,challenges:2,quests:2,asides:1,allies:2,allies.50:1,level:60,hours:2,"
        "kos:100,sync_strikes:1,rockets:5")


class Launcher:
    """RecompLauncher's end of the channel: the lines that come, connection by connection."""
    def __init__(self, tmp):
        self.lines, self.gone = queue.Queue(), threading.Event()
        if os.name == "nt":
            import _winapi
            self.w, self.name = _winapi, rf"\\.\pipe\aod-test-{os.getpid()}-{id(self)}"
            self.make()
        else:
            self.name = str(Path(tmp) / f"{id(self)}.sock")
            self.s = socket.socket(socket.AF_UNIX)
            self.s.bind(self.name)
            self.s.listen(2)
        threading.Thread(target=self.serve, daemon=True).start()

    def make(self):
        self.h = self.w.CreateNamedPipe(self.name, self.w.PIPE_ACCESS_DUPLEX, 0, 4, 4096, 4096, 0, 0)

    def serve(self):
        while True:
            if os.name == "nt":
                try:
                    self.w.ConnectNamedPipe(self.h, False)
                except OSError as e:
                    if e.winerror != 535:   # the game was there first
                        return
                read = self.peek
                self.w.WriteFile(self.h, b'{"t":"quiet"}\n')
            else:
                c, _ = self.s.accept()
                read = lambda: c.recv(4096)
                c.sendall(b'{"t":"quiet"}\n')
            self.conn = self.h if os.name == "nt" else c
            left = b""
            try:
                while data := read():
                    *whole, left = (left + data).split(b"\n")
                    for x in whole:
                        self.lines.put(json.loads(x))
            except OSError:
                pass
            if os.name == "nt":
                self.w.CloseHandle(self.h)
                self.make()

    def peek(self):
        """Never waits inside Windows: a handle another thread reads from cannot be closed."""
        while not self.gone.wait(0.01):
            if self.w.PeekNamedPipe(self.h)[0]:
                return self.w.ReadFile(self.h, 4096)[0]
        self.gone.clear()
        return b""

    def drop(self):
        if os.name == "nt":
            self.gone.set()
        else:
            self.conn.shutdown(socket.SHUT_RDWR)

    def next(self):
        return self.lines.get(timeout=10)


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file(), "a C compiler is required")
class Achievements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-ach-", ignore_cleanup_errors=True)
        cls.exe = Path(cls.tmp.name) / ("ach" + aod_toolchain.EXE)
        p = subprocess.run([str(aod_toolchain.GPU_CC), *aod_toolchain.platform_include(Path(cls.tmp.name)), "-std=gnu11", "-O1", "-Wall",
                            "-Wextra", "-D_GNU_SOURCE", "-march=x86-64-v3", "-ffunction-sections", "-Wl,--gc-sections",
                            "-I", str(ROOT / "runtime"), str(HERE / "achievements_fixture.c"),
                            str(ROOT / "runtime/platform" / aod_toolchain.PLATFORM_C), str(ROOT / "runtime/platform/common.c"),
                            "-o", str(cls.exe), *aod_toolchain.PLATFORM_LIBS], capture_output=True, text=True, timeout=180)
        assert p.returncode == 0, p.stderr
        assert "achievements" not in p.stderr, p.stderr   # its warnings; the platform layer has some

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, events=LIST, **env):
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("RL_", "HWAOI_", "TOTK_"))}
        p = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             env={**keep, "HWAOI_ACHIEVEMENTS": events, **env})
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdin.close(), p.stdout.close()))
        return p

    def do(self, p, *commands):
        """What the log says for these commands."""
        said = []
        for c in commands:
            p.stdin.write(c + "\n")
            p.stdin.flush()
            while (line := p.stdout.readline().rstrip("\n")) != ". " + c:
                self.assertTrue(line, "the fixture ended")
                said.append(line.removeprefix("achievements: "))
        return [x for x in said if x != "read"]

    def test_each_event_waits_for_its_counter(self):
        for event, before, done in (
                ("story:28", "mission 28 2", "mission 28 3"), ("challenge:101", "mission 101 2", "mission 101 3"),
                ("stories:2", "mission 1 3", "mission 31 3"), ("challenges:2", "mission 101 3", "mission 622 3"),
                ("quests:2", "quest 0 3", "quest 600 3"), ("asides:1", "aside 350 3", "aside 350 4"),
                ("allies:2", "level 1 5", "level 40 1"), ("allies.50:1", "level 3 49", "level 3 50"),
                ("level:60", "level 2 59", "level 2 61"), ("kos:100", "stat 0 99", "stat 0 100"),
                ("sync_strikes:1", "stat 11 9", "stat 12 1"), ("rockets:5", "stat 44 4", "stat 44 5")):
            with self.subTest(event=event):
                p = self.start(event, RL_ACH_TEST="1")
                self.assertEqual(self.do(p, "look 1000", before, "look 1000", "look 1000"), ["1 events watched, for the log only"])
                self.assertEqual(self.do(p, done, "look 1000"), [], "the game may still be loading")
                self.assertEqual(self.do(p, "look 1000"), [event])
                self.assertEqual(self.do(p, "look 1000", "look 1000"), [], "once")

    def test_a_save_brings_its_past(self):
        p = self.start(RL_ACH_TEST="1")
        # A save of two hours: its parts arrive one after another, and the time played first.
        self.do(p, "look 1000", "time 440000")
        self.assertEqual(self.do(p, "look 1000"), ["a save was loaded, 1 of the list's 14 done in it"])
        self.assertEqual(self.do(p, "stat 0 5000", "mission 1 3", "look 1000", "look 1000"), [])
        # played on: what is done now is said
        self.assertEqual(self.do(p, "time 440060", "level 1 60", "look 1000", "time 440120", "look 1000"), ["allies.50:1", "level:60"])
        # the counters arrive before the time: still the save's
        self.assertEqual(self.do(p, "stat 12 7", "look 1000", "time 900000", "look 1000"), ["a save was loaded, 6 of the list's 14 done in it"])
        # an older one
        self.assertEqual(self.do(p, *["look 1000"] * 3, "stat 12 0", "time 100", "look 1000"), ["a save was loaded, 4 of the list's 14 done in it"])
        # the game stood still for ten minutes, or the PC slept: no load
        self.assertEqual(self.do(p, *["look 1000"] * 3, "look 600000", "time 400", "look 1000"), [])

    def test_recomplauncher_gets_them(self):
        r = Launcher(self.tmp.name)
        p = self.start(RL_SESSION=r.name, TOTK_CHEAT_EXP="5")
        self.do(p, "pump")
        self.assertEqual(r.next(), {"t": "hello", "sdk": 1, "console": "", "memory": False, "game": "age-of-decomp"})
        self.assertEqual(r.next(), {"t": "casual", "reason": "cheats"})
        self.do(p, "time 500", "stat 0 200", "look 1000", "pump")
        self.assertEqual(r.next(), {"t": "save_loaded", "frame": 500})
        self.assertEqual(r.next(), {"t": "event", "name": "kos:100", "frame": 500, "earlier": True})
        self.do(p, *["look 1000"] * 3, "mission 28 3", "look 1000", "look 1000", "pump")
        self.assertEqual(r.next(), {"t": "event", "name": "story:28", "frame": 500})

    def test_what_is_done_while_recomplauncher_is_away_waits(self):
        r = Launcher(self.tmp.name)
        p = self.start(RL_SESSION=r.name)
        self.do(p, "pump")
        self.assertEqual(r.next()["t"], "hello")
        r.drop()
        self.do(p, "look 1000", "mission 1 3", "look 1000", "look 1000", *["pump"] * 5)
        for _ in range(50):
            self.do(p, "pump")
            if not r.lines.empty():
                break
            threading.Event().wait(0.1)
        self.assertEqual(r.next()["t"], "hello")
        self.assertEqual(r.next(), {"t": "event", "name": "story:1", "frame": 0})

    def test_nothing_without_recomplauncher_or_a_list(self):
        for env in ({}, {"RL_SESSION": ""}, {"RL_ACH_TEST": ""}):
            self.assertEqual(self.do(self.start(**env), "mission 1 3", "look 1000", "look 1000"), [])
        self.assertEqual(self.do(self.start("", RL_ACH_TEST="1"), "look 1000"), [])

    def test_another_game_is_left_alone(self):
        p = self.start(RL_ACH_TEST="1")
        self.assertEqual(self.do(p, "class 50", "look 1000")[1:], ["not read"])

    def test_the_list_players_get(self):
        """Every event of packaging/achievements.json means something here, and no save of a new game has one."""
        listed = json.loads((aod_toolchain.REPO / "packaging/achievements.json").read_text(encoding="utf-8"))
        p = self.start(",".join(a["event"] for a in listed), RL_ACH_TEST="1")
        self.assertEqual(self.do(p, "look 1000", "look 1000", "look 1000"), [f"{len(listed)} events watched, for the log only"])

    def test_events_this_game_does_not_know(self):
        for bad in ("story:32", "story:0", "story", "challenge:100", "challenge:701", "kos:", "kos:1x", "level.5:1", "allies.0:1", "nonsense:1", "x" * 60 + ":1", ""):
            said = self.do(self.start(bad + ",kos:1", RL_ACH_TEST="1"), "look 1000")
            self.assertEqual(said, [f"{bad} is not an event this game knows", "1 events watched, for the log only"], bad)


if __name__ == "__main__":
    unittest.main()
