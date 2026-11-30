"""The camera's follow at 90 and 120 updates a second: prints the `site hwaoi_ticks` lines of recomp/patches-hwaoi196608-rate.txt.

The game moves the camera a share of what is left to the target in every update: the look-at's share is f^2 or 0.8 sqrt(f) (f, a
distance over a length), 0.3 near the target, the eye's distance takes 1 / constant of the rest, and a limit 0.1 of it. A share per
update is a time only for updates of one length. The share p becomes 1 - (1 - p) ^ t, t being this update's length in 60 Hz ticks
(main+2896724, the fraction the tick latch leaves), which is p itself at t = 1. The sites may not branch, and the flags are live at
two of them, so the curve is a fit made of arithmetic:
    q = max(1 - p, 0);  r = sqrt(q) + (2 min(t, 1) - 1) (q - sqrt(q));  r *= 1 - (max(t, 1) - 1) (1 - q);  share = 1 - r
It is exact at t = 1/2, 1 and 2 and within 4 % between (t in 0.5..2, p >= 0.05).

The lengths the look-at's distance is compared with (two dead zones, the scale) are multiplied by s9, a field of the per-player
table (main+18b6480, stride 0x4c0, +0x388) that is the update's length in ticks (read in play at 120: within 0.3 % of main+2896724),
so a shorter update would have made the share bigger a second time: (22 / 75)^2 at 120 against (22 / 150)^2 at 60 for a distance of
22. The ticks are divided out of it (its other factors, a slow motion for one, stay).

The camera turned back behind the character (right stick click): a turn is the wanted angle, held to a limit of L * s9 degrees (s9 the ticks),
minus a dead band T (a table value, the same each update). At 60 a turn is L - T a tick; at 120 the limit 0.5 L hardly exceeded T, and the camera
crept. The limit becomes T + (L - T) * ticks = L * s9 + T (1 - ticks): the turn's speed in time is L - T, and the camera rests where it does at 60
(the dead band itself stays). Two places, the pitch (main+1ec986c) and the yaw (main+1ec9504); the second reads its dead band where the original code
does later (main+1ec95a8), through the same table walk.

No game data is needed: the addresses and the original words are the sites' own. Run it with --check to compare with the table."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "recomp"))
import patches  # noqa: E402

TABLE = ROOT / "recomp/patches-hwaoi196608-rate.txt"
BASE = 0x7000000000
TICKS = 0x2896724       # the ticks of this update as a float, main-relative

# registers: all volatile (v18 and up, v17 at two sites) and unused around the sites, x16
T, ONE, ZERO, Q, SQ, U, V, K, TMP = 19, 20, 18, 21, 22, 23, 24, 25, 26
FADD, FSUB, FMUL, FDIV, FMAXNM, FMINNM = 0x1E202800, 0x1E203800, 0x1E200800, 0x1E201800, 0x1E206800, 0x1E207800


def fp2(op, rd, rn, rm): return op | rm << 16 | rn << 5 | rd
def fp1(op, rd, rn): return op | rn << 5 | rd
def fmadd(rd, rn, rm, ra): return 0x1F000000 | rm << 16 | ra << 10 | rn << 5 | rd
def fmsub(rd, rn, rm, ra): return 0x1F008000 | rm << 16 | ra << 10 | rn << 5 | rd   # ra - rn * rm


def ticks(pc):
    return [patches.adrp(pc, BASE + TICKS, 16), 0xBD400000 | (TICKS & 0xFFF) // 4 << 10 | 16 << 5 | T]


def share(pc, src, dst):
    """dst = 1 - (1 - src) ^ ticks."""
    return ticks(pc) + [0x1E2E1000 | ONE, fp2(FSUB, Q, ONE, src), 0x1E270000 | 31 << 5 | ZERO, fp2(FMAXNM, Q, Q, ZERO),
                        fp1(0x1E21C000, SQ, Q), fp2(FMINNM, U, T, ONE), fp2(FMAXNM, V, T, ONE), fp2(FSUB, V, V, ONE),
                        fp2(FADD, K, U, U), fp2(FSUB, K, K, ONE), fp2(FSUB, TMP, Q, SQ), fmadd(SQ, K, TMP, SQ),
                        fp2(FSUB, TMP, ONE, Q), fmsub(TMP, V, TMP, ONE), fp2(FMUL, SQ, SQ, TMP), fp2(FSUB, dst, ONE, SQ)]


def length(pc, dt):
    """the original fmul s1, s<dt>, s1 with the ticks divided out of s<dt> (never by less than 1/4 of a tick)."""
    return ticks(pc) + [0x1E2A1000 | ONE, fp2(FMAXNM, T, T, ONE), fp2(FDIV, ONE, dt, T), fp2(FMUL, 1, ONE, 1)]


def fmul(rd, rn, rm): return fp2(FMUL, rd, rn, rm)


# The limit without flags (the generator takes one flag-using word a site): pitch, T = [x10] where w11 > 0x19 and w12, else [x14]; s0 = s0 * s2 + T (1 - t)
PITCH_LIMIT = (0xBD472613, 0x1E2E1014, 0x1E333A94, 0x52800331, 0x4B0B0231, 0x131F7E31, 0x4B0C03F0, 0x0A100231, 0x93407E31, 0xCA0E0150, 0x8A110210,
               0xCA1001D1, 0xBD400235, 0x1E350A94, 0x1E220800, 0x1E342800)
# yaw, T = the table walk of main+1ec9564..95a8 (x8, w10, x22), masks instead of cmp and csel; s0 = s9 * s0 + T (1 - t)
YAW_LIMIT = (0xBD472613, 0x1E2E1014, 0x1E333A94, 0x2A0A03F1, 0x529BAE0D, 0x8B0D010D, 0xA9403DAD, 0xCB0F0230, 0x937FFE10, 0x8A100231, 0xF87179AD,
             0xF9400DAF, 0xB94021AD, 0x52800351, 0x4B0D0231, 0x131F7E31, 0x93407E31, 0xCB0F03F0, 0xAA1001F0, 0x937FFE10, 0x8A100231, 0x910341EF,
             0xCA1601EF, 0x8A1101EF, 0xCA0F02CD, 0xBD4001B5, 0x1E350A94, 0x1E200920, 0x1E342800)


def limit(pc, words):
    """the words above behind the page of the ticks (x16)."""
    return [patches.adrp(pc, BASE + TICKS, 16)] + list(words)


SITES = [                                            # address, original word, replacement
    (0x1EB0C34, 0x1E210921, lambda pc: length(pc, 9)),                             # dead zone x
    (0x1EB0D34, 0x1E210921, lambda pc: length(pc, 9)),                             # dead zone y
    (0x1EB0DA8, 0x1E210921, lambda pc: length(pc, 9)),                             # distance scale
    (0x1EB0E44, 0x4F809020, lambda pc: share(pc, 0, 0) + [0x4F809020]),            # look-at share, then fmul v0.4s, v1.4s, v0.s[0]
    (0x1EB13BC, 0x1E240800, lambda pc: share(pc, 4, 4) + [0x1E240800]),            # 0.3, then fmul s0, s0, s4
    (0x1EB1B74, 0x1E240904, lambda pc: share(pc, 8, 17) + [fmul(4, 17, 4)]),       # eye distance, towards: fmul s4, s8, s4 (flags live)
    (0x1EB1D70, 0x1E230903, lambda pc: share(pc, 8, 17) + [fmul(3, 17, 3)]),       # and away: fmul s3, s8, s3 (flags live)
    (0x1EB197C, 0x1F020400, lambda pc: share(pc, 2, 2) + [0x1F020400]),            # 0.1, then fmadd s0, s0, s2, s1
    (0x1EC986C, 0x1E220800, lambda pc: limit(pc, PITCH_LIMIT)),                    # camera reset's pitch: the limit, fmul s0, s0, s2
    (0x1EC9504, 0x1E200920, lambda pc: limit(pc, YAW_LIMIT)),                      # and its yaw: fmul s0, s9, s0
]


def lines():
    return [f"site hwaoi_ticks main {a:08x} {o:08x} " + " ".join(f"{w:08x}" for w in r(BASE + a)) for a, o, r in SITES]


def main():
    if "--check" in sys.argv:
        have = [l.split("#")[0].strip() for l in TABLE.read_text(encoding="utf-8").splitlines()]
        bad = [l for l in lines() if l not in have]
        for l in bad: print("missing:", l[:80])
        sys.exit(bool(bad))
    print("\n".join(lines()))


if __name__ == "__main__":
    main()
