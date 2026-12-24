"""The compute shaders of AMD's FSR 3.1 upscaler as SPIR-V, in a C++ file that fsr3UpscalerGetPermutationBlobByIndex lives in.

AMD's SDK makes that file with a tool it does not publish (FidelityFX_SC), for every combination of eight options and both
wave sizes. This one compiles what the game's runtime can ask for (OPTIONS) with Microsoft's DirectXShaderCompiler, reads
the names and bindings of the resources from the SPIR-V itself and writes each different shader once."""
from __future__ import annotations

import concurrent.futures
import hashlib
import os
import struct
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSCALER = HERE / "sdk/upscalers/fsr3"
# FfxFsr3UpscalerPass (sdk/upscalers/fsr3/include/ffx_fsr3upscaler.h) -> the shader
PASSES = {
    "PREPARE_INPUTS": "prepare_inputs", "LUMA_PYRAMID": "luma_pyramid", "SHADING_CHANGE_PYRAMID": "shading_change_pyramid",
    "SHADING_CHANGE": "shading_change", "PREPARE_REACTIVITY": "prepare_reactivity", "LUMA_INSTABILITY": "luma_instability",
    "ACCUMULATE": "accumulate", "ACCUMULATE_SHARPEN": "accumulate", "RCAS": "rcas", "DEBUG_VIEW": "debug_view",
    "GENERATE_REACTIVE": "autogen_reactive"}
# Fs3UpscalerShaderPermutationOptions: bit, define. The depth is always inverted and the motion vectors have the render size
# and no jitter (runtime/vk_ffx.c): fsr3.cpp refuses a context that asks for anything else.
OPTIONS = {"USE_LANCZOS_TYPE": (0, "FFX_FSR3UPSCALER_OPTION_REPROJECT_USE_LANCZOS_TYPE"),
           "HDR_COLOR_INPUT": (1, "FFX_FSR3UPSCALER_OPTION_HDR_COLOR_INPUT"),
           "ENABLE_SHARPENING": (5, "FFX_FSR3UPSCALER_OPTION_APPLY_SHARPENING")}
ALWAYS = {"FFX_FSR3UPSCALER_OPTION_LOW_RESOLUTION_MOTION_VECTORS": (2, 1),
          "FFX_FSR3UPSCALER_OPTION_JITTERED_MOTION_VECTORS": (3, 0), "FFX_FSR3UPSCALER_OPTION_INVERTED_DEPTH": (4, 1)}
# What every shader is built with. The FSR3UPSCALER ones are AMD's own (SDK 1.1.4, CMakeCompileFSR3UpscalerShaders.txt; 2.4.0
# does not publish its build). FFX_HALF: no 16-bit shaders, although AMD offers them. With 32 bits the picture is that of
# AMD's library to the bit (RTX 5070 Ti and Intel graphics, 2026-12-24, tests/hwaoi/test_fsr3_library.py); with 16 bits moving
# things flickered two to four times as much. FFX_SPD_NO_WAVE_OPERATIONS: the brightness pyramids without quad operations,
# which need a Vulkan extension the game does not turn on; the same picture.
DEFINES = {"FFX_FSR3UPSCALER_OPTION_REPROJECT_SAMPLERS_USE_DATA_HALF": 1, "FFX_FSR3UPSCALER_OPTION_UPSAMPLE_SAMPLERS_USE_DATA_HALF": 0,
           "FFX_FSR3UPSCALER_OPTION_ACCUMULATE_SAMPLERS_USE_DATA_HALF": 0, "FFX_FSR3UPSCALER_OPTION_UPSAMPLE_USE_LANCZOS_TYPE": 2,
           "FFX_HALF": 0, "FFX_SPD_NO_WAVE_OPERATIONS": 1}
FIXED = sum(on << bit for bit, on in ALWAYS.values())
# Where each kind of register lands in the one descriptor set; the samplers' is the backend's (SAMPLER_BINDING_SHIFT).
SHIFT = {"t": 0, "u": 100, "b": 200, "s": 320}


def compile_one(dxc: Path, name: str, bits: int, out: Path) -> bytes:
    cmd = [str(dxc), "-spirv", "-T", "cs_6_2", "-E", "CS", "-O3", "-HV", "2018", "-fspv-target-env=vulkan1.2", "-Wno-ambig-lit-shift",
           *(x for k, v in SHIFT.items() for x in (f"-fvk-{k}-shift", str(v), "0")),
           "-fspv-use-unknown-image-format", "-DFFX_GPU=1", "-DFFX_HLSL=1", "-DFFX_HLSL_SM=62",
           *(f"-D{d}={v}" for d, v in DEFINES.items()),
           *(f"-D{d}={on}" for d, (_, on) in ALWAYS.items()), *(f"-D{d}={bits >> bit & 1}" for bit, d in OPTIONS.values()),
           "-I", str(UPSCALER / "include/gpu"),
           "-Fo", str(out), str(UPSCALER / f"internal/shaders/ffx_fsr3upscaler_{name}_pass.hlsl")]
    env = dict(os.environ, LD_LIBRARY_PATH=str(dxc.parent.parent / "lib"))
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", env=env)
    if r.returncode:
        raise SystemExit(f"dxc: {name} {bits:#x}:\n{(r.stdout + r.stderr)[-3000:]}")
    return out.read_bytes()


def words(b: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(b) // 4}I", b))


def reflect(spirv: bytes) -> tuple[bytes, dict[str, list[tuple[int, int, str]]]]:
    """The module without its debug names, and what it binds: kind -> [(binding, count, name)]."""
    w = words(spirv)
    if w[0] != 0x07230203:
        raise SystemExit("not SPIR-V")
    names, bind, types, consts, variables, keep, at = {}, {}, {}, {}, {}, w[:5], 5
    while at < len(w):
        n, op = w[at] >> 16, w[at] & 0xffff
        a = w[at + 1:at + n]
        if op == 5:       # OpName
            names[a[0]] = struct.pack(f"<{n - 2}I", *a[1:]).split(b"\0")[0].decode()
        elif op == 71 and a[1] == 33:      # OpDecorate Binding
            bind[a[0]] = a[2]
        elif op in (25, 26, 27, 28, 29, 30, 32):   # image, sampler, sampled image, array, runtime array, struct, pointer
            types[a[0]] = (op, a[1:])
        elif op == 43:    # OpConstant
            consts[a[1]] = a[2]
        elif op == 59:    # OpVariable
            variables[a[1]] = a[0]
        if op not in (3, 4, 5, 6, 7, 330):   # OpSource, OpSourceExtension, OpName, OpMemberName, OpString, OpModuleProcessed
            keep += w[at:at + n]
        at += n
    found: dict[str, list[tuple[int, int, str]]] = {"cbv": [], "srv": [], "uav": [], "sampler": []}
    for var, binding in bind.items():
        op, a = types[types[variables[var]][1][1]]
        count = 1
        if op == 28:
            count, (op, a) = consts[a[1]], types[a[0]]
        kind = {25: lambda: "srv" if a[5] == 1 else "uav", 26: lambda: "sampler", 30: lambda: "cbv"}[op]()
        found[kind].append((binding, count, names[var]))
    return struct.pack(f"<{len(keep)}I", *keep), {k: sorted(v) for k, v in found.items()}


def make(dxc: Path, out: Path, work: Path) -> int:
    """Writes the C++ file; how many different shaders it holds."""
    work.mkdir(parents=True, exist_ok=True)
    variants = []
    for name in sorted(set(PASSES.values())):
        for n in range(1 << len(OPTIONS)):
            bits = FIXED | sum((n >> i & 1) << bit for i, (bit, _) in enumerate(OPTIONS.values()))
            if name == "accumulate" or not bits >> OPTIONS["ENABLE_SHARPENING"][0] & 1:   # the only pass that asks for it
                variants.append((name, bits))
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count()) as pool:
        made = list(pool.map(lambda v: compile_one(dxc, v[0], v[1], work / f"{v[0]}-{v[1]:02x}.spv"), variants))
    text, blobs, table = ["// Made by engine/fsr3/shaders.py from AMD's shaders: see there.",
                          '#include "sdk/upscalers/fsr3/internal/ffx_fsr3upscaler_shaderblobs.h"',
                          '#include "sdk/upscalers/fsr3/internal/ffx_fsr3upscaler_private.h"', "", "namespace {"], {}, []
    for (name, bits), spirv in zip(variants, made):
        code, res = reflect(spirv)
        key = hashlib.sha256(code + repr(res).encode()).hexdigest()[:16]
        if key not in blobs:
            blobs[key] = i = len(blobs)
            text.append(f"// {name}, options {bits:#04x}")
            text.append(f"alignas(4) const uint32_t code{i}[] = {{{','.join(map(hex, words(code)))}}};")
            fields = [f"(const uint8_t*)code{i}, sizeof code{i}, \"CS\", {len(res['cbv'])}, {len(res['srv'])}, {len(res['uav'])}, 0, 0, "
                      f"{len(res['sampler'])}, 0"]
            for kind in ("cbv", "srv", "uav", "srvb", "uavb", "sampler", "rt"):
                r = res.get(kind, [])
                if r:
                    text.append(f"const char* {kind}Name{i}[] = {{{', '.join(chr(34) + x[2] + chr(34) for x in r)}}};")
                    text.append(f"const uint32_t {kind}At{i}[] = {{{', '.join(str(x[0]) for x in r)}}}, "
                                f"{kind}Count{i}[] = {{{', '.join(str(x[1]) for x in r)}}}, {kind}Space{i}[{len(r)}] = {{}};")
                    fields.append(f"{kind}Name{i}, {kind}At{i}, {kind}Count{i}, {kind}Space{i}")
                else:
                    fields.append("nullptr, nullptr, nullptr, nullptr")
            text.append(f"const FfxShaderBlob blob{i} = {{{', '.join(fields)}}};")
        table.append((name, bits, blobs[key]))
    text += ["", "struct Entry { FfxFsr3UpscalerPass pass; uint32_t options; const FfxShaderBlob* blob; };", "const Entry entries[] = {"]
    text += [f"    {{FFX_FSR3UPSCALER_PASS_{p}, {bits:#04x}, &blob{i}}}," for p, shader in PASSES.items() for name, bits, i in table if name == shader]
    text += ["};", "}  // namespace", "", f"""extern "C" FfxErrorCode fsr3UpscalerGetPermutationBlobByIndex(FfxFsr3UpscalerPass passId, uint32_t options, FfxShaderBlob* outBlob)
{{
    options &= ~(uint32_t)FSR3UPSCALER_SHADER_PERMUTATION_ALLOW_FP16;   // offered by the device, not used: shaders.py
    if (passId != FFX_FSR3UPSCALER_PASS_ACCUMULATE && passId != FFX_FSR3UPSCALER_PASS_ACCUMULATE_SHARPEN)
        options &= ~(uint32_t)FSR3UPSCALER_SHADER_PERMUTATION_ENABLE_SHARPENING;   // no other shader reads it
    for (const Entry& e : entries)
        if (e.pass == passId && e.options == options)
            return *outBlob = *e.blob, FFX_OK;
    *outBlob = {{}};
    return FFX_ERROR_INVALID_ENUM;
}}"""]
    out.write_text("\n".join(text) + "\n", encoding="utf-8", newline="\n")
    return len(blobs)
