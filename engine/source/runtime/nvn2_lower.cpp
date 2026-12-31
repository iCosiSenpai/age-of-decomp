// NVN 2 program stage -> the NVN 1 shape the rest of the host takes (gfx_shader.c, vk_exec_draw.c): Eglantine's
// lowering (runtime/third_party/eglantine, GPL-3.0-or-later) rewrites the Ampere code as Maxwell, laid out as TotK's
// translator reads it, and a synthetic control block carries the fields the host reads.
#include <condition_variable>
#include <cstdint>
#include <atomic>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <unordered_map>
#include <utility>
#include <vector>

#include "shader_recompiler/frontend/ampere/program_capture.h"

extern "C" void rt_log(const char *fmt, ...);
extern "C" uint64_t gfx_shader_nvn2_hash(const uint8_t *control, const uint8_t *code);

namespace {
constexpr size_t kControl = 0x880;   // gfx_shader.c CONTROL_SIZE
constexpr size_t kC0Layout = 0x860;  // "DKC1" + compute parameter layout (gfx_shader.c NVN2_C0_LAYOUT)
constexpr size_t kIrBankLayout = 0x850; // "HIR1": explicit private-IR-bank translator contract
constexpr uint64_t kMaxwellNop = 0x50b0000000070f00ull;
constexpr uint64_t kMaxwellExit = 0xe30000000007000full;

struct Lowered { std::vector<uint8_t> control; std::vector<uint64_t> code; uint64_t origin; };
std::mutex lock;
// Keyed by content, not by address: a game frees program memory and loads other shaders at the same place (a scene
// change), and an address key handed those the old lowering. The key is gfx_shader_nvn2_hash (the dump name).
// ponytail: kept for the process (a few thousand small stages); free with the program if memory ever matters
struct Entry { Lowered *lowered = nullptr; bool ready = false; };   // ready: lowered is final (null: it does not lower)
std::map<uint64_t, Entry> cache;
std::condition_variable lowered_one;
// Lowered code buffer -> its key, for nvn2_origin: the draw path asks it on every draw (vk_exec_draw.c
// light_quad_fault_skip), and a scan of the cache there cost most of the render thread in heavy scenes.
std::unordered_map<const uint8_t *, uint64_t> origins;
// Distinct content-keyed stage rejections, plus calls whose invalid control
// block cannot yield a key. Cached failures do not inflate the count per draw.
std::atomic<uint64_t> lower_failures{};

void put32(std::vector<uint8_t> &c, size_t at, uint32_t v) { std::memcpy(c.data() + at, &v, 4); }

// Age of Decomp (AUDIT A-103): the c1 words a BRX's jump table occupies. The compiler loads the target with
// LDC.32 Rt, c[0x1][Ri + base], Ri = k * 4 (SHF.L.U32 by 2 or IMAD by 4) and k = IMNMX(x, N) with the min selected,
// so the table is words base / 4 .. base / 4 + N; Ryujinx's Decoder.FindBrxTargetRange reads the same pattern on
// Maxwell code. Each step looks back in straight-line code only; any other writer of the registers, a predicated step,
// another form, or a table word that is not an instruction offset of this program answers false, and the caller then
// keeps the old rule. In the game's 101,235 stages most BRX take their target from further away (another block) or
// from a uniform register: those keep the old rule.
bool writes_gpr(const Shader::Ampere::Instruction &insn, uint32_t reg) {
    const uint32_t op = insn.Bits(0, 12);
    if (insn.Bits(12, 4) == 15) return false;   // @!PT: never executes
    // No GPR destination in bits 16-23: branches, exits, calls, reconvergence, NOP, predicate compares and logic.
    if (op == 0x947 || op == 0x949 || op == 0x958 || op == 0x94d || op == 0x950 || op == 0x944 || op == 0x918 ||
        op == 0x941 || op == 0x942 || op == 0x945 || op == 0x948 || (op & 0x1ff) == 0x00c || (op & 0x1ff) == 0x00b ||
        (op & 0x1ff) == 0x01c)
        return false;
    return insn.Bits(16, 8) == reg;
}

bool control_flow(uint32_t op) {
    return op == 0x947 || op == 0x949 || op == 0x958 || op == 0x94d || op == 0x950 || op == 0x944 || op == 0x95b;
}

// The instruction before `from` that writes `reg` in the same straight-line run, within `window` instructions.
long last_writer(const std::vector<Shader::Ampere::Instruction> &code, size_t from, uint32_t reg, size_t window) {
    for (size_t i = from; i-- > 0 && from - i <= window;) {
        if (control_flow(code[i].Bits(0, 12))) return -1;
        if (writes_gpr(code[i], reg)) return static_cast<long>(i);
    }
    return -1;
}

bool brx_table(const std::vector<Shader::Ampere::Instruction> &code, size_t brx, const std::vector<uint32_t> &c1,
               uint32_t &first_word, uint32_t &words) {
    if (code[brx].Bits(0, 12) != 0x949) return false;   // BRXU takes its target from a uniform register
    const long ldc = last_writer(code, brx, code[brx].Bits(24, 8), 32);
    if (ldc < 0) return false;
    const auto &l = code[ldc];
    // LDC.32, indexed mode 0, bank 1, unpredicated, a byte offset that is a whole word
    if (l.Bits(0, 12) != 0xb82 || l.Bits(12, 4) != 7 || l.Bits(54, 5) != 1 || l.Bits(73, 3) != 4 || l.Bits(78, 2) ||
        l.Bits(91, 1) || l.Bits(38, 16) % 4)
        return false;
    const long shift = last_writer(code, static_cast<size_t>(ldc), l.Bits(24, 8), 32);
    if (shift < 0) return false;
    const auto &s = code[shift];
    // SHF.L.U32 Ri, Rk, 2, RZ or IMAD Ri, Rk, 4, RZ
    const bool shf = s.Bits(0, 12) == 0x819 && s.words[1] == 2 && s.Bits(73, 2) == 3 && !s.Bits(75, 2) &&
                     !s.Bits(80, 1);
    const bool imad = s.Bits(0, 12) == 0x824 && s.words[1] == 4 && (s.words[2] & ~0x2ffU) == 0x078e0000 &&
                      !s.Bits(75, 1);   // the IMAD.SHL form lower_to_maxwell.h takes
    if ((!shf && !imad) || s.Bits(12, 4) != 7 || s.Bits(64, 8) != 255) return false;
    const long bound = last_writer(code, static_cast<size_t>(shift), s.Bits(24, 8), 32);
    if (bound < 0) return false;
    const auto &m = code[bound];
    // IMNMX Rk, Rx, N with the PT selector (min); bit 90 negates it (max), which bounds nothing
    if (m.Bits(0, 12) != 0x817 || m.Bits(12, 4) != 7 || m.Bits(87, 3) != 7 || m.Bits(90, 1) || m.words[1] > 0xffff)
        return false;
    // Nothing between the steps may write the registers they hand on.
    for (long i = ldc + 1; i < static_cast<long>(brx); i++)
        if (writes_gpr(code[i], l.Bits(16, 8))) return false;
    for (long i = shift + 1; i < ldc; i++)
        if (writes_gpr(code[i], s.Bits(16, 8))) return false;
    for (long i = bound + 1; i < shift; i++)
        if (writes_gpr(code[i], m.Bits(16, 8))) return false;
    first_word = l.Bits(38, 16) / 4;
    words = m.words[1] + 1;
    if (first_word + words > c1.size()) return false;
    // Every entry must be an instruction of this program (the compiler's table holds index * 16).
    for (uint32_t w = first_word; w < first_word + words; w++)
        if (!c1[w] || c1[w] % 16 || c1[w] / 16 >= code.size()) return false;
    return true;
}

Lowered *lower(const uint8_t *control, const uint8_t *code) {
    uint32_t code_len, w0;
    std::memcpy(&code_len, control + 0x38, 4), std::memcpy(&w0, code, 4);
    const bool gfx = ((w0 & 31) == 1 || (w0 & 31) == 2) && ((w0 >> 5) & 31) == 4;   // SPH v4
    const uint32_t hdr = gfx ? 0x80 : 0;
    if (code_len <= hdr) {
        rt_log("nvn2: stage with %#x bytes of code (header %#x, word 0 %#x): nothing to lower", code_len, hdr, w0);
        return nullptr;
    }

    std::vector<Shader::Ampere::Instruction> native;
    Shader::Ampere::ProgramCaptureState capture;
    for (uint32_t at = hdr; at + 16 <= code_len; at += 16) {
        Shader::Ampere::Instruction insn;
        std::memcpy(insn.words.data(), code + at, 16);
        native.push_back(insn);
        const auto r = capture.Observe(insn, static_cast<uint32_t>(native.size() - 1));
        if (r != Shader::Ampere::ProgramCaptureState::Result::Continue) break;
    }
    // Backend capability is fixed at the first lowering for this process; a
    // process-local content cache must never mix translations from two modes.
    static const bool allow_ir_banks = [] {
        const char* mode = std::getenv("HWAOI_IR_BANKS");
        return mode && std::strcmp(mode, "1") == 0;
    }();
    const auto lowered = Shader::Ampere::LowerToMaxwell(native, "full", allow_ir_banks);
    if (!lowered) {
        rt_log("nvn2: Ampere lowering failed at +%#x: %.*s", lowered.error_offset, (int)lowered.error.size(),
               lowered.error.data());
        return nullptr;
    }

    auto *out = new Lowered;
    auto &m = out->code;
    // The lowering places instruction 0 at 0x10 modulo 32 with a scheduling word at every 32-byte boundary. Ryujinx
    // decodes from the code start (graphics: SPH+0x50, compute: 0) and takes every 32-byte boundary counted from there
    // as a scheduling word, so the code starts with a scheduling word and a NOP and instruction 0 lands 0x10 in. For
    // graphics, the 0x30 bytes the host skips and the first 0x50 bytes of the SPH come first. (Instruction 0 straight
    // at SPH+0x50 was decoded as a scheduling word and shifted every group: one real instruction in four was lost.)
    if (gfx) {
        m.assign(6, 0);
        m.resize(16);
        std::memcpy(m.data() + 6, code, 0x50);
    }
    m.push_back(0), m.push_back(kMaxwellNop);
    size_t pos = 0x10;   // from the code start
    // A full scheduling group of EXITs closes the program: Ryujinx's decoder runs on until a block ends, and a lowered
    // program whose last native instruction is a conditional exit or a self-branch would read past the buffer.
    // The compiler's end marker, an unconditional branch to itself after the last EXIT, becomes an EXIT too: Ryujinx's
    // structuring can join it to the exit path, and the empty endless loop it then emits hangs the GPU (device lost).
    for (size_t i = 0; i < lowered.instructions.size() + 4; i++) {
        if (pos % 32 == 0) m.push_back(0), pos += 8;
        uint64_t insn = i < lowered.instructions.size() ? lowered.instructions[i] : kMaxwellExit;
        if ((insn >> 52) == 0xe24 && ((insn >> 20) & 0xffffff) == 0xfffff8 && ((insn >> 16) & 15) == 7) insn = kMaxwellExit;
        m.push_back(insn), pos += 8;
    }

    // Inline constants (c[0x1]) follow the code in the NVN 2 buffer, from control +0x40 to +0x44; they go after the
    // Maxwell code, where control +0x700 points as in NVN 1. A BRX jump table in them holds native instruction offsets
    // (index * 16, as the lowering requires); the lowered BRX jumps to Maxwell addresses, so those are rewritten.
    uint32_t c1_at, c1_end;
    std::memcpy(&c1_at, control + 0x40, 4), std::memcpy(&c1_end, control + 0x44, 4);
    const uint32_t c1_off = static_cast<uint32_t>(m.size() * 8);
    if (c1_end > c1_at && c1_end - c1_at <= 0x10000) {
        std::vector<uint32_t> c1((c1_end - c1_at) / 4);
        std::memcpy(c1.data(), code + c1_at, c1.size() * 4);
        // The words of each BRX's table (brx_table). When a table is not found in the known pattern, every 16-aligned
        // word inside the program counts as an entry, as before: an integer constant that happens to look like one
        // is then rewritten too (zeros included).
        bool brx = false, every_table = true;
        std::vector<bool> entry(c1.size());
        for (size_t i = 0; i < native.size(); i++) {
            const uint32_t op = native[i].Bits(0, 12);
            if (op != 0x949 && op != 0x958) continue;
            brx = true;
            uint32_t first, words;
            if (!brx_table(native, i, c1, first, words)) {
                every_table = false;
                continue;
            }
            for (uint32_t w = first; w < first + words && w < c1.size(); w++) entry[w] = true;
        }
        if (brx)
            for (size_t k = 0; k < c1.size(); k++) {
                uint32_t &w = c1[k];
                if ((every_table && !entry[k]) || w % 16) continue;
                if (w / 16 < lowered.source_instruction_offsets.size()) {
                    const uint32_t i = lowered.source_instruction_offsets[w / 16];
                    // The lowering's address_of (0x50-based). Instruction i sits at address_of(i) - 0x40 from the code
                    // start, and the lowered BRX's base works out to -0x40, so the value lands on instruction i
                    // (Ryujinx FindBrxTargets: target = BRX base + table value).
                    w = 0x50 + i * 8 + ((i + 1) / 3) * 8;
                }
            }
        c1.resize((c1.size() + 1) & ~size_t{1});
        m.resize(m.size() + c1.size() / 2);
        std::memcpy(m.data() + c1_off / 8, c1.data(), c1.size() * 4);
    }

    out->control.assign(kControl, 0);
    if (lowered.uses_ir_banks) std::memcpy(out->control.data() + kIrBankLayout, "HIR1", 4);
    const uint32_t len = static_cast<uint32_t>(m.size() * 8);
    const uint32_t type = (w0 >> 10) & 15;   // SPH shader type -> NVN stage
    const uint32_t stage = !gfx ? 5 : type == 5 ? 1 : type == 4 ? 2 : type == 2 ? 3 : type == 3 ? 4 : 0;
    put32(out->control, 0x700, c1_off);
    put32(out->control, 0x704, len);
    put32(out->control, 0x714, stage);
    if (!gfx) {
        std::memcpy(out->control.data() + 0x748, control + 0x58, 12);   // local size (NVN 2 control +0x58)
        // The compute driver bank is packed per program from these counts (gfx_shader.c, "NVN 2 compute c0"):
        // images +0xb6, uniform buffers +0xb1, storage buffers +0xb2, textures +0xb3.
        // DKC1 adds the eight root-table word counts. The marker and counts enter the code/cache hash, so an older
        // DKC0 translation cannot be reused with the new parameter-block layout.
        const uint8_t lay[8] = {'D', 'K', 'C', '1', control[0xb6], control[0xb1], control[0xb2], control[0xb3]};
        std::memcpy(out->control.data() + kC0Layout, lay, sizeof lay);
        // Shared memory bytes (NVN 2 control +0x64; Bananza's upscaling network uses 0x2a88): the translator sizes the
        // workgroup's shared array from it, and with 0 every LDS read back nothing.
        std::memcpy(out->control.data() + kC0Layout + 8, control + 0x64, 4);
        std::memcpy(out->control.data() + kC0Layout + 12, control + 0xa9, 8);
    }
    return out;
}
}  // namespace

// 1 and the replacement control and code for an NVN 2 stage, 0 when it does not lower.
extern "C" int nvn2_lower(const uint8_t *control, const uint8_t *code, const uint8_t **out_control,
                          const uint8_t **out_code) {
    const uint64_t key = gfx_shader_nvn2_hash(control, code);
    if (!key) {
        lower_failures.fetch_add(1, std::memory_order_relaxed);
        uint32_t w[6];
        std::memcpy(w, control + 0x30, sizeof w);
        rt_log("nvn2: stage with a control block of unexpected sizes (+0x30 %#x +0x38 %#x +0x44 %#x, code %p): not "
               "lowered", w[0], w[2], w[5], (const void *)code);
        return 0;
    }
    // One thread lowers a stage, with the lock released: the background workers lower the stages of recorded draws
    // (gfx_shader.c raw_run) while the replay looks up others. Another thread that needs the same stage waits for it.
    std::unique_lock<std::mutex> g(lock);
    auto [it, fresh] = cache.try_emplace(key);
    Entry &e = it->second;                                 // stays where it is when the table grows
    if (fresh) {
        g.unlock();
        Lowered *made = lower(control, code);
        g.lock();
        if (made) {
            made->origin = key;
            origins.emplace(reinterpret_cast<const uint8_t *>(made->code.data()), key);
        } else {
            lower_failures.fetch_add(1, std::memory_order_relaxed);
        }
        e.lowered = made, e.ready = true;
        lowered_one.notify_all();
    } else {
        lowered_one.wait(g, [&] { return e.ready; });
    }
    if (!e.lowered) return 0;
    *out_control = e.lowered->control.data();
    *out_code = reinterpret_cast<const uint8_t *>(e.lowered->code.data());
    return 1;
}

extern "C" uint64_t nvn2_lower_failures(void) {
    return lower_failures.load(std::memory_order_relaxed);
}

extern "C" int nvn2_ir_bank_version(const uint8_t* control) {
    return control && std::memcmp(control + kIrBankLayout, "HIR1", 4) == 0 ? 1 : 0;
}

// The dump name (gfx_shader_nvn2_hash) of the NVN 2 stage a lowered code buffer came from, or 0. Lowered buffers live
// for the process, so their addresses never name another stage.
extern "C" uint64_t nvn2_origin(const uint8_t *code) {
    // The replay names both stages of every draw: a name found once is found again without the lock. An entry of origins
    // is never removed or changed and its node never moves, so a pointer to it holds for the process.
    static std::atomic<const std::pair<const uint8_t *const, uint64_t> *> found[4096];
    auto &near_one = found[static_cast<uint64_t>(reinterpret_cast<uintptr_t>(code)) * 0x9E3779B97F4A7C15ull >> 52];
    const auto *n = near_one.load(std::memory_order_acquire);
    if (n && n->first == code) return n->second;
    std::lock_guard<std::mutex> g(lock);
    auto it = origins.find(code);
    if (it == origins.end()) return 0;
    near_one.store(&*it, std::memory_order_release);
    return it->second;
}
