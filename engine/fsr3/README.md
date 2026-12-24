# FSR 3.1 for Linux

AMD's FidelityFX Super Resolution 3.1.6 as `libaod_fsr3.so`, for the setting *Upscaling and anti-aliasing: AMD FSR* on Linux. AMD ships its Vulkan
libraries for Windows alone (the game fetches and loads those there), but publishes the sources of this version's upscaler and
of its Vulkan backend under the MIT licence.

| Path | What it is |
|---|---|
| `sdk/` | AMD's files, from [FidelityFX SDK](https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK) v2.4.0, commit `7539ae8`, folder `Kits/FidelityFX/`: only what is compiled. Every file carries AMD's MIT notice and is in the SDK's own list of MIT files (`docs/license.md`). |
| `fsr3.cpp` | Ours: the five ffx-api entry points `engine/source/runtime/vk_ffx.c` calls. |
| `shaders.py` | Ours: compiles AMD's HLSL with Microsoft's DirectXShaderCompiler and writes the table of shaders, which AMD makes with a tool it does not publish. |
| `build.py`, `compat.h`, `exports.map` | Ours: the build, for clang on Linux and MinGW. |
| `LICENSE` | AMD's MIT licence, shipped with the library as `fidelityfx-LICENSE.txt`. |

## What was changed in `sdk/`

Each place says "Age of Decomp".

- `backend/vk/ffx_vk.cpp`: the choice of the memory type. AMD's takes the last one that has any of the wanted properties: with
  Mesa on an AMD card (a Steam Deck too) that is uncached memory, and on a device whose memory is all visible to the processor
  it finds none and no context is made.
- `upscalers/fsr3/include/gpu/fsr3upscaler/ffx_fsr3upscaler_callbacks_hlsl.h`: the format of the two images with atomic
  operations, which SPIR-V needs.
- `upscalers/fsr3/include/ffx_fsr3upscaler.h`: room for the context where `wchar_t` has four bytes.
- `upscalers/fsr3/internal/ffx_fsr3upscaler.cpp`, `api/internal/ffx_blob_decompress.h`: without the parts AMD does not publish.

## Build

`python3 tools/engine.py toolchain` (Linux) makes the library for the bundle with its own clang and the Steam Runtime's
files (glibc 2.31). `tools/engine.py fsr3` makes it for the tests alone, on Windows as a DLL: `HWAOI_FSR_LIB=<path>` then loads
it in the game in place of AMD's, to compare the two.

`engine/source/tests/hwaoi/test_fsr3_library.py` checks it. On 2026-12-24 its picture was AMD's own library's to the bit on an
RTX 5070 Ti.
