# HWAoI-only translator patches

These patches are applied to the managed builder's private source copy after the
unchanged upstream patch selection. `tools/vendor/ryujinx` is never edited.
`tools/build_xlate_hwaoi.py` includes each extra patch's name/content digest in
the translator identity and refuses a skipped application.

## 0001: private register banks, protocol version 1

The Ampere lowerer may emit the explicit private MOV format used by Eglantine's
`NativeRegisterCopy` (reference commit
`30604547544e6f2c766262850b88a31a2404c538`). It carries source/destination bank
numbers 0..2 in otherwise reserved bits and a strict marker. This is an internal
lowerer-to-translator format, not an invented NVIDIA GPU opcode. The adapter and
mask/SSA changes here are original; underlying source licenses remain intact.

Only a translation job containing integer `"hwaoi_ir_banks": 1` enables it.
Absent metadata, a different version, malformed marker/predicate/quad fields or
bank 3 are rejected. Ordinary Maxwell MOV behavior remains unchanged.

Architectural RZ stays index **255**. IR GPR capacity is **768**, so bank 1's
register 255 is real IR register **511**, and bank 2's is **767**. Predicate/flag
keys move after all 768 IR GPRs; register-use dataflow uses twelve 64-bit GPR masks
plus separate predicate and flag masks. The mask storage is a value type, not a
shared mutable array.

The library's original synthetic probe checks mapping, feature refusal, RZ,
live-mask boundaries and three independent GPR/predicate/flag SSA phis. The
builder additionally sends a hand-assembled private-bank shader through the
actual translation pipeline. In the initial validated build its SPIR-V is
byte-identical to the original constant-color shader after optimization.
This is not a real-GPU semantic test or proof that all native shaders are correct.

The older `xlate-managed` deployment is preserved. Protocol-capable deployment:
`work/build/hwaoi196608/xlate-managed-irbanks` (see its build-report.json and .id).

## 0003: proven typed storage-buffer address bases

For the explicit guarded NVN 2 compute contract, a complete low/high address
certificate can select a declared storage-buffer table entry. Each low-word
addition must have its matching unsigned carry in the high word; shifted or
signed upper words must also match. Unresolved phis, unrelated carries and
unknown arithmetic retain the original guarded candidates. This prevents scalar
dimensions and floating-point parameters from becoming broad writable aliases
when their pointer provenance can be ruled out. NVN descriptor bounds remain
enforced by the generated guards.

The managed builder includes the original CPU-only address probe in its source
identity and requires `--probe-hwaoi-typed-storage-address` before deployment.
It checks carry/refusal cases, predicate phis with copies, and independent
64-bit arithmetic oracles. This source addition still requires compilation and
real combat validation; it is not evidence of a measured FPS improvement.

## 0004: buffer textures read by 2D LZ texel fetches

HWAoI's deferred-light shaders read their buffer textures (light lists, light
parameters, cluster index tables) with an Ampere `TLD.2D.LZ` whose Y register
is RZ; on hardware a buffer descriptor fetches element X. The lowerer emits it
as Maxwell `TLDS` target `Texture2DLodZero`, which upstream always treats as a
2D texture, so every local light read zero and caves lit only by torches and
crystals rendered almost black. With this patch that form asks the host for the
sampler type when Y is RZ and becomes a texel-buffer fetch of X when the bound
descriptor is a buffer texture. `tools/xlate/Program.cs` (not a patch: it is
this fork's file) also maps combined texture handles (c[2]+0x20..0x120) to slots
as the host's `handle_slot` does; before, graphics shaders never received a type
answer at all.

## 0005: KIL demotes to a helper invocation

On NVIDIA hardware `KIL` turns the thread into a helper invocation and execution
goes on with the next instruction; the shader compiler places an `EXIT` after
it where the thread is to stop (HWAoI's deferred-light shaders: `@!P0 KIL`, then
`@!P0` zero outputs and `@!P0 EXIT`, then the light loop). Eden's Maxwell
frontend translates it the same way. Upstream emits a terminating `OpKill` and
ends the block, so the code after a predicated `KIL` is unreachable for the
killed invocations. AMD's LLVM-based compiler (Windows driver, LLPC) then
removed the guard that code holds; because the light loop takes derivatives,
its whole-quad mode brought the killed pixels back as helper lanes into a loop
whose exit test it had rewritten to `counter == count`, and a count of 0 spun
for 2^32 iterations: the Radeon GPU hang of GitHub #16/#49/#50/#55. Shown with
AMD's own `amdllpc` (Radeon GPU Analyzer 2.15) on fs a67d1ff3b1c48393 for
gfx1100, gfx1150 and gfx1201 (`plan&activity/research/radeon-hang-2026-12-03.md`).

When the job says `"demote": true` (the host has Vulkan 1.3
`shaderDemoteToHelperInvocation`), a fragment-stage `KIL` no longer ends its
block, the decoder follows it to the next instruction, and it is emitted as
`OpDemoteToHelperInvocationEXT` (SPV_EXT_demote_to_helper_invocation).
`S2R SR_THREAD_KILL` then reads `OpIsHelperInvocationEXT`, since the
`HelperInvocation` built-in need not change after a demote. Without the job
field nothing changes. Original code; the behaviour follows Eden's
`structured_control_flow.cpp` / `control_flow.cpp` (read only, not copied).

## 0006: every SPIR-V local starts at zero

Ryujinx keeps the program's registers and predicates in SPIR-V `Function`
variables and declared them without an initializer. Its goto elimination builds
tests such as `!cond || gotoFlag` and `!cond && !gotoFlag`, and when the block is
reached through the goto, `cond` holds nothing the native program wrote: the
SPIR-V read an uninitialized variable, an undefined value. In HWAoI's
cs e697777647454fab (a particle compute stage, 74 loops) the loop that a module of
type 15 or 17 and above takes through a goto ends only through two such tests
(`!_7417 || gotoFlag`, then `!_7421 && !gotoFlag`, whose else branch clears the
flag), so whether the loop ended was left to the driver. That is the dispatch in
which the device was lost when the first battle started, on RTX 5060 Ti and
RTX 5060 Laptop GPUs with NVIDIA's 591 drivers (GitHub #64, #45); RecompLauncher
reports from the same cards with 617 and 621 drivers say the game runs.

Every local now gets an `OpConstantNull` initializer (deduplicated constants):
each such test has one answer on every driver, and a local the program writes
before reading is unchanged. All of cs e697777647454fab's 6,229 locals had none;
a must-store dataflow over its old SPIR-V found 83 of them loaded on a path with
no store. `tests/hwaoi/test_zero_initialised_locals.py` translates original
hand-assembled shaders, among them a loop whose goto ends it through such a test,
and fails without this patch. Original code. Not run on a 591 driver here.

## 0007: integer buffer textures keep their numeric type

Ampere's `TLD` on a buffer texture of an integer format writes its texels to the
registers as integers; the shader then uses those bits. Upstream declares every
sampled texture with a float sampled type, and the host binds the buffer
texture's own view, `R32_UINT` for HWAoI's light lists, cluster indices and
particle data: Vulkan leaves a fetch through a float sampled type from an
integer view undefined (VUID-vkCmdDraw-format-07753; the validation layer
reported it in the training field for `cp_t_tcb_10`, `vp_t_tcb_8` and
`fp_t_tcb_28/2E/32/3A`). The Radeon light shader fs a67d1ff3b1c48393 reads its
light counts this way.

The host now answers a buffer texture of an unsigned or signed integer format
as `"buffer_uint"` / `"buffer_sint"` (`runtime/vk_exec_draw.c` `type_of_handle`,
the same format `texel_view` makes the view in). `IGpuAccessor.QuerySamplerFormat`
(new, default `Unknown`) gives the translator `R32Uint` / `R32Sint` for those;
`ResourceManager` keeps that format on the sampled texture's definition, the
SPIR-V declares the image with a 32-bit unsigned / signed integer sampled type,
and `GenerateTextureSample` fetches an integer vector and bitcasts it to the
float vector the IR expects, so the registers hold the bits the hardware writes.
Float buffer textures and every other texture are declared as before; the zero
texel buffer bound where a view is missing has a view of each numeric type.
Eden does the same for sampled images (`TextureDescriptor::is_integer` from
`IsTexturePixelFormatInteger`, an integer sampled type and a bitcast in
`spirv_emit_context.cpp`; read only, not copied). Original code.
`tests/hwaoi/test_integer_buffer_textures.py` fails without this patch.
