// Original hand-assembled Ampere compute stages (no game bytes) through runtime/nvn2_lower.cpp: which inline-constant
// (c1) words the lowering rewrites as BRX jump-table entries (AUDIT A-103). Prints one line per case and exits 1 on a
// failed expectation.
#include <array>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

#include "../../runtime/nvn2_lower.cpp"

extern "C" void rt_log(const char *, ...) {}
// Not the runtime's hash: any nonzero content key will do for the lowering's cache.
extern "C" uint64_t gfx_shader_nvn2_hash(const uint8_t *control, const uint8_t *code) {
    uint64_t h = 1469598103934665603ull;
    uint32_t len;
    std::memcpy(&len, control + 0x44, 4);
    for (uint32_t i = 0; i < len; i++) h = (h ^ code[i]) * 1099511628211ull;
    return h | 1;
}

using Shader::Ampere::Instruction;

static Instruction alu(uint32_t opcode, uint32_t dst, uint32_t a, uint32_t w1, uint32_t w2) {
    return {{opcode | (7u << 12) | (dst << 16) | (a << 24), w1, w2, 0}};
}
static Instruction imnmx_min(uint32_t dst, uint32_t a, uint32_t bound) {   // IMNMX.U32 dst, a, bound, PT (min)
    return alu(0x817, dst, a, bound, 7u << 23);
}
static Instruction shl2(uint32_t dst, uint32_t a) {   // SHF.L.U32 dst, a, 2, RZ
    return alu(0x819, dst, a, 2, 0xff | (3u << 9));
}
static Instruction imad4(uint32_t dst, uint32_t a) {   // IMAD.SHL.U32 dst, a, 4, RZ
    return alu(0x824, dst, a, 4, 0x078e00ff);
}
static Instruction ldc_c1(uint32_t dst, uint32_t index, uint32_t offset) {   // LDC.32 dst, c[0x1][index + offset]
    return alu(0xb82, dst, index, (1u << 22) | (offset << 6), 4u << 9);
}
static Instruction ldc_bank(uint32_t dst, uint32_t index, uint32_t offset, uint32_t bank) {
    return alu(0xb82, dst, index, (bank << 22) | (offset << 6), 4u << 9);
}
static Instruction relative(uint32_t opcode, uint32_t a, size_t index, int64_t target, uint32_t mode) {
    const uint64_t raw = static_cast<uint64_t>(target - static_cast<int64_t>(index) * 16 - 16) & ((1ull << 50) - 1);
    return {{opcode | (7u << 12) | (a << 24), static_cast<uint32_t>(raw), static_cast<uint32_t>(raw >> 32) | mode, 0}};
}
static Instruction brx(uint32_t a, size_t index) { return relative(0x949, a, index, 0, 0x03800000); }
static Instruction bra(size_t index, size_t target) { return relative(0x947, 0, index, static_cast<int64_t>(target) * 16, 0x03800000); }
static const Instruction exit_op = alu(0x94d, 0, 0, 0, 7u << 23);

// One compute stage: the program, then c1. Returns the lowered c1 words (empty when it did not lower).
static std::vector<uint32_t> lower_stage(const std::vector<Instruction> &program, const std::vector<uint32_t> &c1) {
    std::vector<uint8_t> code(program.size() * 16 + c1.size() * 4);
    std::memcpy(code.data(), program.data(), program.size() * 16);
    std::memcpy(code.data() + program.size() * 16, c1.data(), c1.size() * 4);
    std::array<uint8_t, 0x100> control{};
    const uint32_t len = static_cast<uint32_t>(program.size() * 16), c1_at = len,
                   c1_end = static_cast<uint32_t>(code.size()), local[3] = {1, 1, 1};
    std::memcpy(control.data() + 0x30, "\xd8\0\0\0", 4);
    std::memcpy(control.data() + 0x38, &len, 4);
    std::memcpy(control.data() + 0x40, &c1_at, 4);
    std::memcpy(control.data() + 0x44, &c1_end, 4);
    std::memcpy(control.data() + 0x58, local, sizeof local);
    const uint8_t *out_control, *out_code;
    if (!nvn2_lower(control.data(), code.data(), &out_control, &out_code)) return {};
    uint32_t at, total;
    std::memcpy(&at, out_control + 0x700, 4), std::memcpy(&total, out_control + 0x704, 4);
    std::vector<uint32_t> words((total - at) / 4);
    std::memcpy(words.data(), out_code + at, words.size() * 4);
    return words;
}

// The jump-table program: k = min(x, 2), the target from c1[table + 4k], three targets, the closing self-branch.
static std::vector<Instruction> table_program(bool known_pattern, uint32_t table, bool imad = false) {
    std::vector<Instruction> p;
    p.push_back(imnmx_min(0, 1, 2));
    p.push_back(imad ? imad4(2, 0) : shl2(2, 0));
    // The unknown case loads its target from bank 3: not the c[0x1] table pattern.
    p.push_back(known_pattern ? ldc_c1(0, 2, table) : ldc_bank(0, 2, table, 3));
    p.push_back(brx(0, p.size()));
    for (int i = 0; i < 3; i++) p.push_back(exit_op);   // targets: instructions 4, 5 and 6
    p.push_back(bra(p.size(), p.size()));
    return p;
}

static int failures;
static void expect(bool ok, const char *what) {
    std::printf("%s %s\n", ok ? "PASS" : "FAIL", what);
    failures += !ok;
}

int main() {
    // c1: the table at words 0..2 (instructions 4, 5, 6), then zeros and a constant 32 that looks like instruction 2.
    const std::vector<uint32_t> c1 = {4 * 16, 5 * 16, 6 * 16, 0, 0, 32, 0, 0};
    const auto lowered = lower_stage(table_program(true, 0), c1);
    expect(lowered.size() >= c1.size(), "the jump-table stage lowers");
    if (lowered.size() >= c1.size()) {
        bool table = true, rest = true;
        for (int k = 0; k < 3; k++) table &= lowered[k] != c1[k] && lowered[k] % 8 == 0 && lowered[k] >= 0x50;
        for (size_t k = 3; k < c1.size(); k++) rest &= lowered[k] == c1[k];
        expect(table, "the three table entries are rewritten to lowered addresses");
        expect(rest, "the zeros and the constant after the table are kept");
        expect(lowered[0] < lowered[1] && lowered[1] < lowered[2], "the entries keep their order");
    }
    // The same table one quarter into c1 (LDC offset 16): words 4..6.
    const std::vector<uint32_t> c1b = {0, 32, 0, 48, 4 * 16, 5 * 16, 6 * 16, 0};
    const auto lowered_b = lower_stage(table_program(true, 16), c1b);
    expect(lowered_b.size() >= c1b.size(), "a table at an LDC offset lowers");
    if (lowered_b.size() >= c1b.size()) {
        bool ok = true;
        for (size_t k = 0; k < c1b.size(); k++) ok &= (k >= 4 && k <= 6) ? lowered_b[k] != c1b[k] : lowered_b[k] == c1b[k];
        expect(ok, "only the words from the LDC offset on, for the IMNMX bound, are rewritten");
    }
    // The index scaled by IMAD.SHL by 4 instead of SHF.L by 2.
    const auto by_imad = lower_stage(table_program(true, 0, true), c1);
    expect(by_imad.size() >= c1.size() && by_imad[2] != c1[2] && by_imad[3] == c1[3] && by_imad[5] == c1[5],
           "IMAD.SHL by 4 is taken as the index scale too");
    // A BRX whose target does not come from the known pattern: the old rule (every 16-aligned word below the program
    // size), so the jump still works.
    const auto fallback = lower_stage(table_program(false, 0), c1);
    expect(fallback.size() >= c1.size(), "an unknown pattern still lowers");
    if (fallback.size() >= c1.size()) {
        bool all = true;
        for (size_t k = 0; k < c1.size(); k++) all &= fallback[k] != c1[k];
        expect(all, "an unknown pattern rewrites every word that looks like an offset, as before");
    }
    // The pattern, but a table word that is no instruction offset (7): not a table; the old rule.
    const std::vector<uint32_t> c1c = {4 * 16, 7, 6 * 16, 0, 0, 32, 0, 0};
    const auto suspicious = lower_stage(table_program(true, 0), c1c);
    expect(suspicious.size() >= c1c.size() && suspicious[1] == 7 && suspicious[3] != 0 && suspicious[5] != 32,
           "a table with a word that is no instruction offset falls back to the old rule");
    return failures ? 1 : 0;
}
