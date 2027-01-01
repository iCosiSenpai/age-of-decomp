"""Where the engine's tests find their Windows compiler and libraries (Age of Decomp).

The tests came from upstream with their tools at fixed paths of its author's PC (F:/llvm-mingw, F:/TotKDependencies,
F:/Ninja, F:/GCC). Each path here takes, in order: its environment variable, upstream's place when it exists, and this
repository's own toolchain (`py tools/engine.py toolchain`; AOD_CACHE_DIR moves .cache as there). A path that exists
nowhere is still returned, so the tests that need it skip.

  CLANG     HWAOI_TEST_CLANG > HWAOI_TOOLS/llvm-mingw/bin/clang.exe (HWAOI_TOOLS: F:) > .cache/toolchain/windows/llvm
  DEPS      HWAOI_TEST_DEPS > F:/TotKDependencies/runtime/deps > .cache/toolchain/windows/deps (include/, lib/, bin/)
  NINJA     HWAOI_TEST_NINJA > F:/Ninja/ninja.exe, F:/HWAoI-Compiler/dev/bin > .cache/toolchain/windows/bin/ninja.exe
  ZLIB_DLL  HWAOI_TEST_ZLIB_DLL > F:/GCC/ucrt64/bin/zlib1.dll > .cache/toolchain/windows/bin/zlib1.dll
  layers    VK_LAYER_PATH > F:/VulkanValidationLayers/ucrt64/bin > the ones the Vulkan SDK installed (vulkan_env)

The GPU tests (*_gpu.py) build a small Vulkan program each (GPU_CC, GPU_DEPS, VULKAN_LIBS, EXE; gpu_fixtures says
whether they can be built here). On Windows that is the toolchain above; on Linux the system's clang with the
distribution's Vulkan loader, VMA and glslang (Ubuntu: clang libvulkan-dev libvulkan-memory-allocator-dev
glslang-tools), and any Vulkan device runs them, Mesa's lavapipe included (mesa-vulkan-drivers, plus
vulkan-validationlayers for the fixtures that count validation errors): CI's engine-tests job installs these.

A GPU test whose fixture cannot create its Vulkan instance (no driver, no device, or no validation layer) skips and says
so (skip_without_vulkan); any other failure stays a failure. tools/engine_tests.py runs every test with these.
"""
import glob
import os
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OWN = Path(os.environ.get("AOD_CACHE_DIR") or REPO / ".cache").expanduser() / "toolchain" / "windows"


def _first(named: str, *places: Path) -> Path:
    if os.environ.get(named):
        return Path(os.environ[named])
    for place in places:
        if place.exists():
            return place
    return places[0]


CLANG = _first("HWAOI_TEST_CLANG", Path(os.environ.get("HWAOI_TOOLS", "F:") + "/llvm-mingw/bin/clang.exe"),
               OWN / "llvm" / "bin" / "clang.exe")
DEPS = _first("HWAOI_TEST_DEPS", Path("F:/TotKDependencies/runtime/deps"), OWN / "deps")
NINJA = _first("HWAOI_TEST_NINJA", Path("F:/Ninja/ninja.exe"), Path("F:/HWAoI-Compiler/dev/bin/ninja.exe"),
               OWN / "bin" / "ninja.exe")
ZLIB_DLL = _first("HWAOI_TEST_ZLIB_DLL", Path("F:/GCC/ucrt64/bin/zlib1.dll"), OWN / "bin" / "zlib1.dll")
VK_LAYERS = Path("F:/VulkanValidationLayers/ucrt64/bin")

WINDOWS = os.name == "nt"


def _tool(named: str, windows: Path, linux: str) -> Path:
    if os.environ.get(named):
        return Path(os.environ[named])
    return windows if WINDOWS else Path(shutil.which(linux) or "/usr/bin/" + linux)


GPU_CC = CLANG if WINDOWS else _tool("HWAOI_TEST_CLANG", CLANG, "clang")
GPU_CXX = GPU_CC.with_name("clang++.exe" if WINDOWS else "clang++")
GPU_DEPS = DEPS if WINDOWS else Path(os.environ.get("HWAOI_TEST_DEPS") or "/usr")   # include/ (vulkan, vk_mem_alloc.h)
def _spirv_val():
    """spirv-val, or None: HWAOI_TEST_SPIRV_VAL, upstream's place, an installed Vulkan SDK's, the one on PATH (on Ubuntu
    the package spirv-tools, which CI's engine-tests job installs)."""
    places = [os.environ.get("HWAOI_TEST_SPIRV_VAL"), "F:/GCC/ucrt64/bin/spirv-val.exe",
              *sorted(glob.glob("C:/VulkanSDK/*/Bin/spirv-val.exe"), reverse=True), shutil.which("spirv-val")]
    return next((Path(p) for p in places if p and Path(p).is_file()), None)


SPIRV_VAL = _spirv_val()
GLSLANG = _tool("HWAOI_TEST_GLSLANG", Path("F:/GCC/ucrt64/bin/glslangValidator.exe"), "glslangValidator")
VULKAN_LIBS = ["-lvulkan-1"] if WINDOWS else ["-lvulkan", "-lm", "-lpthread"]
LIBM = [] if WINDOWS else ["-lm"]   # <math.h> functions are in libm on Linux, in the C runtime on Windows

# The runtime's platform layer for a test that links it, and what it links against.
PLATFORM_C = "win32.c" if WINDOWS else "linux.c"
PLATFORM_LIBS = (["-lbcrypt", "-lpdh", "-lpsapi", "-lrstrtmgr", "-lshell32", "-lwinmm"] if WINDOWS
                 else ["-ldl", "-pthread", "-lm"])


def platform_include(folder: Path) -> list:
    """Arguments to put first when compiling the platform layer. linux.c sets the clipboard through SDL, which these tests
    neither need nor have (CI's engine-tests): an inline stand-in in `folder` on Linux. On Windows the version the game is
    built for (tools/build_game.py): llvm-mingw's headers default to Windows 7, without what win32.c calls."""
    if WINDOWS:
        return ["-D_WIN32_WINNT=0x0A00"]
    (folder / "SDL3").mkdir(parents=True, exist_ok=True)
    (folder / "SDL3" / "SDL_clipboard.h").write_text(
        "#include <stdbool.h>\n"
        "static inline bool SDL_SetClipboardText(const char *text) { (void)text; return false; }\n")
    return ["-I", str(folder)]
EXE = ".exe" if WINDOWS else ""


# The shader translator `tools/engine.py translator` builds (HWAOI_TEST_XLATE names another one): its Windows folder,
# on Linux its linux-x64 folder or, from an older Linux build, the Windows folder's name.
_XLATE = REPO / "engine" / "source" / "work" / "build" / "hwaoi196608"
XLATE = (_first("HWAOI_TEST_XLATE", _XLATE / "xlate-managed-irbanks" / "totk_xlate.exe") if WINDOWS else
         _first("HWAOI_TEST_XLATE", _XLATE / "xlate-linux-x64" / "totk_xlate",
                _XLATE / "xlate-managed-irbanks" / "totk_xlate"))
# AOD_REQUIRE_XLATE=1 (CI, which builds it first): a translator test fails instead of skipping when it is not there, so
# the shader fixes it covers (KIL as demote, integer texel buffers, locals that start at zero) cannot go untested.
REQUIRE_XLATE = os.environ.get("AOD_REQUIRE_XLATE") == "1"


# AOD_REQUIRE_VULKAN=1 (CI's Linux job, which installs lavapipe): a GPU test that cannot be built or finds no Vulkan
# fails instead of skipping, so the job cannot go green without running them.
REQUIRE_VULKAN = os.environ.get("AOD_REQUIRE_VULKAN") == "1"


def gpu_fixtures(glsl: bool = False) -> bool:
    """Whether a GPU test's program can be built here; whether a device runs it is skip_without_vulkan's question."""
    if WINDOWS:
        ok = GPU_CC.is_file() and GPU_DEPS.is_dir()
    else:
        include = GPU_DEPS / "include"
        ok = GPU_CC.is_file() and (include / "vulkan/vulkan.h").is_file() and (include / "vk_mem_alloc.h").is_file()
    ok = ok and (not glsl or GLSLANG.is_file())
    if not ok and REQUIRE_VULKAN:
        raise RuntimeError(f"AOD_REQUIRE_VULKAN=1 but a GPU fixture cannot be built here ({GPU_CC}, {GPU_DEPS}"
                           + (f", {GLSLANG}" if glsl else "") + ")")
    return ok


def vulkan_env() -> dict:
    """The environment of a GPU fixture: upstream's validation layer folder when VK_LAYER_PATH is unset and the folder
    exists. Setting VK_LAYER_PATH to a missing folder would hide the layers the Vulkan SDK registered."""
    env = dict(os.environ)
    if not env.get("VK_LAYER_PATH") and VK_LAYERS.is_dir():
        env["VK_LAYER_PATH"] = str(VK_LAYERS)
    return env


def skip_without_vulkan(test, result) -> None:
    """Skips `test` when the fixture `result` (a finished subprocess.run) stopped at its vkCreateInstance check."""
    text = (result.stdout or "") + (result.stderr or "")
    if result.returncode and "vkCreateInstance" in text:
        line = text.strip().splitlines()[-1]
        if REQUIRE_VULKAN:
            test.fail(f"AOD_REQUIRE_VULKAN=1 but no Vulkan driver, device or validation layer here ({line[:160]})")
        test.skipTest(f"no Vulkan driver, device or validation layer here ({line[:160]})")


# What a GPU fixture needs of the operating system, for Windows and for Linux. GPU_SHIM_HEAD stands where a fixture
# would include <windows.h> (fixture_exit ends the process without running another thread's code). GPU_SHIM_THREADS,
# after the fixture's CHECK, gives the recorder's thread, event and clock calls; the first thread waits at a gate until
# the fixture calls open_consumer_gate(), so a test can hold the consumer while it changes what the producer queued.
GPU_SHIM_HEAD = r'''
#ifdef _WIN32
#include <windows.h>
__attribute__((noreturn, unused)) static void fixture_exit(int code){TerminateProcess(GetCurrentProcess(),(UINT)code);_Exit(code);}
#else
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <time.h>
__attribute__((noreturn, unused)) static void fixture_exit(int code){_Exit(code);}
#endif
'''
GPU_SHIM_THREADS = r'''
#ifdef _WIN32
struct PlatThread {HANDLE handle;PlatThreadFn fn;void *argument;};
static HANDLE consumer_gate;
__attribute__((unused)) static void open_consumer_gate(void){CHECK(SetEvent(consumer_gate));}
void plat_yield(void){SwitchToThread();}
uint64_t plat_now_ns(void){return GetTickCount64()*1000000ull;}
void plat_event_init(PlatEvent *e,int manual,int initial){memset(e,0,sizeof *e);e->m.p=CreateEvent(NULL,manual,initial,NULL);CHECK(e->m.p);}
void plat_event_set(PlatEvent *e){CHECK(SetEvent((HANDLE)e->m.p));}
int plat_event_wait_ns(PlatEvent *e,uint64_t ns){DWORD r=WaitForSingleObject((HANDLE)e->m.p,(DWORD)((ns+999999)/1000000));
 CHECK(r==WAIT_OBJECT_0 || r==WAIT_TIMEOUT);return r==WAIT_OBJECT_0;}
static DWORD WINAPI start_consumer(void *raw){PlatThread *t=raw;CHECK(WaitForSingleObject(consumer_gate,10000)==WAIT_OBJECT_0);
 t->fn(t->argument);return 0;}
PlatThread *plat_thread_new(PlatThreadFn fn,void *arg,const char *name){(void)name;CHECK(!consumer_gate);
 consumer_gate=CreateEvent(NULL,TRUE,FALSE,NULL);CHECK(consumer_gate);PlatThread *t=calloc(1,sizeof *t);CHECK(t);
 t->fn=fn;t->argument=arg;t->handle=CreateThread(NULL,0,start_consumer,t,0,NULL);CHECK(t->handle);return t;}
#else
typedef struct {pthread_mutex_t m;pthread_cond_t c;int set,manual;} ShimEvent;
struct PlatThread {pthread_t handle;PlatThreadFn fn;void *argument;};
static ShimEvent *consumer_gate;
static ShimEvent *shim_event(int manual,int initial){ShimEvent *s=calloc(1,sizeof *s);CHECK(s);
 CHECK(!pthread_mutex_init(&s->m,NULL) && !pthread_cond_init(&s->c,NULL));s->set=initial;s->manual=manual;return s;}
static void shim_set(ShimEvent *s){pthread_mutex_lock(&s->m);s->set=1;pthread_cond_broadcast(&s->c);pthread_mutex_unlock(&s->m);}
static int shim_wait(ShimEvent *s,uint64_t ns){struct timespec t;CHECK(!clock_gettime(CLOCK_REALTIME,&t));
 uint64_t end=(uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec+ns;t.tv_sec=(time_t)(end/1000000000ull);t.tv_nsec=(long)(end%1000000000ull);
 pthread_mutex_lock(&s->m);int r=0;while(!s->set && !r)r=pthread_cond_timedwait(&s->c,&s->m,&t);CHECK(!r || r==ETIMEDOUT);
 int got=s->set;if(got && !s->manual)s->set=0;pthread_mutex_unlock(&s->m);return got;}
__attribute__((unused)) static void open_consumer_gate(void){shim_set(consumer_gate);}
void plat_yield(void){sched_yield();}
uint64_t plat_now_ns(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;}
void plat_event_init(PlatEvent *e,int manual,int initial){memset(e,0,sizeof *e);e->m.p=shim_event(manual,initial);}
void plat_event_set(PlatEvent *e){shim_set(e->m.p);}
int plat_event_wait_ns(PlatEvent *e,uint64_t ns){return shim_wait(e->m.p,ns);}
static void *start_consumer(void *raw){PlatThread *t=raw;CHECK(shim_wait(consumer_gate,10000000000ull));t->fn(t->argument);return NULL;}
PlatThread *plat_thread_new(PlatThreadFn fn,void *arg,const char *name){(void)name;CHECK(!consumer_gate);
 consumer_gate=shim_event(1,0);PlatThread *t=calloc(1,sizeof *t);CHECK(t);
 t->fn=fn;t->argument=arg;CHECK(!pthread_create(&t->handle,NULL,start_consumer,t));return t;}
#endif
'''
