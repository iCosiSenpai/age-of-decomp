// Shader service client: turns an NVN program (control section, code, c1 constants and the
// translator's answers) into SPIR-V plus reflection through `totk_xlate.exe --serve` children, started lazily with
// pipes and kept for the life of the process (a pool: TOTK_XLATE_PROCS at run time, more for the boot prewarm).
// Results are cached in memory and on disk (shader-cache/<key>.spv and <key>.res.json next to totk.exe), so a shader
// is translated once per machine and translator.
//
// Keys. The code hash is sha256 over stage (u32), the 0x880-byte control section, code_size (u64), the code, the c1
// length (u32) and bytes. GS additionally hashes its versioned input-topology suffix. Per code hash and translator
// the cache holds a use mask (<sha256("TKSU", xlate id, code
// hash)>.use): the texture/image slots the translator queried (.res.json tex_queried, img_queried), the vertex
// attributes a VS declares and the colour targets an FS declares (SPIR-V Locations). The input id is sha256 over "TKSI",
// IN_VERSION, the code hash and the answers with everything outside the mask zeroed (fixed little-endian layout), so
// stale bindings in slots the shader never reads do not make new ids; it does not depend on the translator. The cache
// key is sha256 over "TKSK", KEY_VERSION, the translator identity and the input id. A code hash without a known mask is
// translated under a provisional key ("TKSP", full answers); its files are renamed to the cache key and the mask stored.
//
// Translator identity: build/xlate/totk_xlate.id, sha256 hex that tools/build_xlate.py writes over the sources it
// builds from (Program.cs, the csproj, the patches, the vendor tree); without it the sha256 of the exe. TOTK_XLATE_ID
// (64 hex digits) overrides it. A translator change therefore changes every cache key without a hand-made KEY_VERSION
// bump; KEY_VERSION is for changes on this side (key layout, how the output is used).
//
// Pack: tools/pack_shader_cache.py folds the .spv, .res.json, .use and in/*.in files into <cache>/shader-cache.pack
// (one file instead of four per shader: ~117,000 files after an install) and deletes them; the installer runs it after
// preparing the shaders. The pack is read-only here. Every read looks in the pack first and then for the loose file,
// and new translations are written as loose files as before, until the tool runs again (section "cache pack").
//
// Stored inputs: every translation also writes <cache>/in/<input id>.in (magic "TKSI"; stage, the full answers, the
// control section, the code up to its length, c1), so a pipeline key record (vk_pipeline.c), which names its shaders by
// input id, can be translated again under a new translator without guest memory (gfx_shader_load_input,
// gfx_shader_prewarm).
//
// Reflection: every shader that enters the cache has its .res.json parsed into GfxShaderRes arrays and its SPIR-V
// scanned for interface Locations and the workgroup size (gfx.h accessors at the end of the file).
//
// Provenance: the c2 handle ranges of handle_slot are those of MacNativeGames' totk_xlate Service.cs (MIT).
// The code layout the translator sees (graphics: code[0x30..], compute: code[0..]; c1 = code[c1..length]
// with c1 and length at control+0x700) follows tools/shader_census.py, itself MacNativeGames' totk shader tooling (MIT).
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "gfx.h"
#include "host.h"
#include "nvn_geometry_control.h"
#include "platform/platform.h"

#define CONTROL_SIZE 0x880
// NVN 2 compute c0: a 16-byte driver head, eight root tables padded separately to 16 bytes (word counts +0xa9..0xb0),
// uniform/storage tables (+0xb1/+0xb2), then texture/image handles (+0xb3/+0xb6). nvn2_lower.cpp writes DKC1,
// the four resource counts, shared size and eight root counts. Both translator and replay use that same layout.
#define NVN2_C0_LAYOUT 0x860

// Shared memory bytes of a lowered NVN 2 compute stage (nvn2_lower.cpp, after the bank counts), 0 otherwise.
static uint32_t nvn2_shared(const uint8_t *control) {
    uint32_t n = 0;
    if (!memcmp(control + NVN2_C0_LAYOUT, "DKC1", 4)) memcpy(&n, control + NVN2_C0_LAYOUT + 8, 4);
    return n;
}
#define CODE_SKIP 0x30                                     // graphics code starts after the first 0x30 bytes of the program
#define BUCKETS 4096
#define LINE_MAX_LEN 4096
#define KEY_VERSION 5                                      // in every cache key; bump when the key layout or the use of the
                                                           // output changes here (5: guarded storage binding contract);
                                                           // translator changes are covered by its identity
#define IN_VERSION 1                                       // legacy input-ID schema and non-GS .in storage version
#define USE_MAGIC 0x4d554b54u                              // "TKUM", .use files
#define USE_VERSION 2                                      // 2: include every array location in VS-input / FS-output masks
#define IN_MAGIC 0x49534b54u                               // "TKSI", .in files
#define GS_IN_VERSION 2                                   // GS only: explicit packed answers plus input topology
#define ANSWERS_PACKED 147                                // legacy hash/record codec, independent of C struct padding
#define GS_ANS_PACKED (ANSWERS_PACKED + 1)
#define LEGACY_ANS_SIZE 152                               // version-1 .in ABI; do not replace with a new sizeof
#define MAX_SVC 32                                         // translator processes

typedef struct {                                           // which answers a shader's translation depends on
    uint32_t slots;                                        // tex_type, img_type, img_format of these c2 slots
    uint32_t attrs;                                        // attr_type (VS input Locations)
    uint32_t fouts;                                        // frag_out_type (FS output Locations)
} UseMask;

typedef struct UseEnt {                                    // code hash -> use mask; known 0 caches a disk miss
    struct UseEnt *next;
    uint8_t code_hash[32];
    int known;
    UseMask m;
} UseEnt;

struct GfxShader {
    struct GfxShader *next;
    uint8_t key[32];
    uint8_t iid[32];                                       // input id (see the keys at the top)
    uint32_t *spirv;                                       // NULL while trimmed (spirv_trim_main); atomic access
    uint64_t words;
    volatile uint64_t used_ms;                             // plat_now_ms of the last gfx_shader_spirv
    uint8_t spirv_from;                                    // where a trimmed module is read back: 1 pack, 2 loose file
    char *reflection;                                      // the service's .res.json text, parsed into the fields below
    uint64_t reflection_size;
    // Reflection (reflect(), once per shader before it enters the cache)
    int stage;                                             // GFX_STAGE_*
    GfxShaderRes *res[GFX_RES_KINDS];
    int nres[GFX_RES_KINDS];
    uint32_t in_mask, out_mask;                            // user Locations of Input / Output variables
    int queries;                                           // asks a texture or image for its size, levels or samples
    GfxShaderIo in[32], out[32];
    uint32_t local[3];
    GfxShaderGeometry geometry;
    uint32_t geometry_skip[8];                           // source mask, independent of queried draw answers
    int geometry_source_passthrough;
    unsigned geometry_position;                         // v2: Position input/output, malformed interface bit 4
    Nvn2C0Layout c0;                                       // NVN 2 compute parameter-block layout, when has_c0
    int has_c0;
};

static PlatMutex cache_lock = PLAT_MUTEX_INIT;                  // memory cache
static uint64_t cache_gen;                                 // under cache_lock: bumped when every entry is freed
static GfxShader *buckets[BUCKETS];
static UseEnt *use_buckets[BUCKETS];                       // under cache_lock
static volatile int64_t n_requests, n_hits, n_failures, n_keys, n_xlated;   // n_keys: memory cache entries

typedef struct {                                           // one translator child
    PlatChild *child;                                      // NULL: not started
    int busy;                                              // a request owns it (under S.lock)
    int raised;                                            // runs at normal priority (svc_raise, under S.lock)
    int spare;                                             // its child is kept for the threads the picture waits for
    int fresh;                                             // its child has not answered yet
    int barred;                                            // its child was not started: an outage began meanwhile
    int late;                                              // its child had its time and was ended (watch_main, under S.lock)
    uint32_t limit_ms, waited_ms, still_ms;                // under S.lock: how long its request may take (0: none is out),
                                                           // has taken, and for how long the child has done nothing
    uint64_t work;                                         // under S.lock: plat_child_work, at the last look
    size_t in_len;
    char inbuf[LINE_MAX_LEN * 2];
    int nsaid;
    char said[600];                                        // the first lines of its child that are no replies (its stderr)
    char why[700];                                         // why there was no answer
} Svc;

static struct {
    PlatMutex lock;
    PlatCond freed;
    int limit;                                             // children in use at most (0: svc_runtime_limit)
    int warming;                                           // busy with ready_main's programs: nobody waits for those
    Svc s[MAX_SVC];
    // "no answer" below
    PlatCond asked;                                        // watch_main: a request is out
    int watching;                                          // 1 it runs, -1 no thread could be created
    int outage;                                            // times in a row that no translator answered, 0: they do
    Svc *trier;                                            // in an outage: whose child may be started
    uint64_t again_ms, since_ms;                           // in an outage: not before then; when it began
    uint64_t ended_ms;                                     // in an outage: nor before then with a program that has ended a
    int ended;                                             // translator; trials that such programs ended again
    int row;                                               // programs in a row that translators ended on
    uint64_t started, lost, answers;                       // gfx_shader_translator
    char why[700];
} S = {PLAT_MUTEX_INIT, PLAT_COND_INIT};

static struct {                                            // translations in flight: cache key, or code hash while the
    PlatMutex lock;                                          // use mask is unknown; one translation per id at a time
    PlatCond done;
    uint8_t id[2 * MAX_SVC][32];
    uint8_t trial[2 * MAX_SVC];                            // a worker tries the translator with it, in an outage
    int n;
} F = {PLAT_MUTEX_INIT, PLAT_COND_INIT};

#define PATH_CAP 1024                                  // bytes of a UTF-8 path
static char cache_dir[PATH_CAP];
static char xlate_exe[PATH_CAP];
static uint8_t xlate_id[32];                               // translator identity (see the keys at the top)
static int host_f64 = 1, host_set;                         // gfx_shader_set_host
static uint32_t host_sbuf, host_sg[3] = {32, 32, 32}, host_gather;
static int host_demote;                                    // gfx_shader_set_demote_host
static uint32_t host_gs_sg;                               // must be supplied explicitly by the host
static PlatOnce paths_once = PLAT_ONCE_INIT;

// ---- small helpers

#define file_exists plat_file_exists
#define mkdir_p plat_file_mkdir_p
#define read_file plat_file_read
#define write_file plat_file_write

// ---- cache pack (<cache>/shader-cache.pack, written by tools/pack_shader_cache.py)
// Little-endian: "TKSPACK1", u32 count, u32 0, then count entries sorted by (kind, name), then the data. name is the
// 32 bytes the loose file's 64 hex digits spell. The index is read once (48 bytes a file: ~5.6 MB after an install);
// the data is read per lookup with positioned reads on one handle, safe from every thread. A pack that fails a check is
// ignored as a whole and the loose files are used.
enum { PACK_SPV = 1, PACK_RES = 2, PACK_USE = 3, PACK_IN = 4 };
typedef struct { uint8_t name[32]; uint32_t kind, size; uint64_t offset; } PackEnt;
_Static_assert(sizeof(PackEnt) == 48, "shader-cache.pack entry layout");
static PlatFile *pack_file;
static PackEnt *pack_ix;
static uint32_t pack_n;

static int pack_cmp(const PackEnt *a, uint32_t kind, const uint8_t name[32]) {
    if (a->kind != kind) return a->kind < kind ? -1 : 1;
    return memcmp(a->name, name, 32);
}

static int pack_read_at(uint64_t offset, void *out, uint32_t n) {
    return plat_file_pread(pack_file, out, n, offset) == (int64_t)n;
}

// Opens <cache>/shader-cache.pack and reads its index (init_paths). Nothing happens when there is none.
static void pack_open(void) {
    char p[PATH_CAP + 32];
    snprintf(p, sizeof p, "%s/shader-cache.pack", cache_dir);
    PlatFile *h = plat_file_open(p);
    if (!h) return;
    PlatFileId id;
    uint8_t head[16];
    uint32_t n = 0;
    const char *why = NULL;
    PackEnt *ix = NULL;
    pack_file = h;
    if (!plat_file_id(h, &id) || !pack_read_at(0, head, sizeof head) || memcmp(head, "TKSPACK1", 8)) why = "header";
    if (!why) {
        memcpy(&n, head + 8, 4);
        if (n > (1u << 24) || (uint64_t)n * sizeof *ix + sizeof head > id.size ||
            !(ix = malloc((size_t)n * sizeof *ix + 1)))
            why = "index size";
        else if (!pack_read_at(sizeof head, ix, n * (uint32_t)sizeof *ix)) why = "index read";
    }
    for (uint32_t i = 0; !why && i < n; i++) {
        if (ix[i].offset + ix[i].size > id.size) why = "entry out of bounds";
        else if (i && pack_cmp(&ix[i - 1], ix[i].kind, ix[i].name) >= 0) why = "index order";
    }
    if (why) {
        rt_log("gfx_shader: %s is not a usable cache pack (%s); reading the loose files", p, why);
        free(ix);
        plat_file_close(h);
        pack_file = NULL;
        return;
    }
    pack_ix = ix, pack_n = n;
    rt_log("gfx_shader: cache pack %s: %u files", p, n);
}

static const PackEnt *pack_find(uint32_t kind, const uint8_t name[32]) {
    size_t lo = 0, hi = pack_n;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        int c = pack_cmp(&pack_ix[mid], kind, name);
        if (!c) return &pack_ix[mid];
        if (c < 0) lo = mid + 1;
        else hi = mid;
    }
    return NULL;
}

// A packed file as plat_file_read returns a loose one: malloc'd, NUL after the last byte; NULL when absent or empty.
static uint8_t *pack_read(uint32_t kind, const uint8_t name[32], uint64_t *size) {
    const PackEnt *e = pack_find(kind, name);
    uint8_t *buf = e && e->size ? malloc((size_t)e->size + 1) : NULL;
    if (!buf) return NULL;
    if (!pack_read_at(e->offset, buf, e->size)) {
        free(buf);
        return NULL;
    }
    buf[e->size] = 0;
    *size = e->size;
    return buf;
}

// Appends a UTF-8 string as a JSON string body: ASCII as is, quotes and backslashes escaped, the rest as \uXXXX
// (UTF-16 units), so the service's stdin encoding does not matter.
static void json_esc(char **o, const char *s) {
    const unsigned char *p = (const unsigned char *)s;
    while (*p) {
        unsigned c = *p++;
        if (c >= 0x80) {
            int more = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : 1;
            c &= 0x3f >> more;
            while (more-- && (*p & 0xc0) == 0x80) c = c << 6 | (*p++ & 0x3f);
        }
        if (c == '"' || c == '\\') *(*o)++ = '\\', *(*o)++ = (char)c;
        else if (c >= 0x20 && c < 0x7f) *(*o)++ = (char)c;
        else if (c >= 0x10000) {
            c -= 0x10000;
            *o += sprintf(*o, "\\u%04x\\u%04x", 0xd800 + (c >> 10), 0xdc00 + (c & 0x3ff));
        } else *o += sprintf(*o, "\\u%04x", c);
    }
}

// ---- paths and the translator identity

static int hex32(const char *h, uint8_t out[32]) {        // 64 hex digits, then nothing but white space
    for (int i = 0; i < 64; i++) {
        char c = h[i] >= 'A' && h[i] <= 'F' ? (char)(h[i] | 32) : h[i];
        int v = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
        if (v < 0) return 0;
        out[i / 2] = (uint8_t)(i & 1 ? out[i / 2] | v : v << 4);
    }
    for (const char *p = h + 64; *p; p++)
        if (*p != '\n' && *p != '\r' && *p != ' ' && *p != '\t') return 0;
    return 1;
}

// TOTK_XLATE_ID (64 hex digits, or any other text, which is hashed), else <translator>.id next to the exe
// (tools/build_xlate.py), else the sha256 of the exe.
static void xlate_identity(void) {
    char text[256] = "";
    const char *how = "TOTK_XLATE_ID";
    const char *id_env = cfg_get("TOTK_XLATE_ID");
    if (id_env && *id_env && strlen(id_env) < sizeof text) {
        strcpy(text, id_env);
        if (!hex32(text, xlate_id)) rt_sha256(text, strlen(text), xlate_id);
    } else {
        char p[PATH_CAP + 8];
        strcpy(p, xlate_exe);
        char *dot = strrchr(p, '.'), *sep = plat_last_sep(p);
        if (dot && dot > sep) *dot = 0;
        strcat(p, ".id");
        uint64_t size = 0;
        char *f = (char *)read_file(p, &size);
        how = "totk_xlate.id";
        if (!f || !hex32(f, xlate_id)) {
            uint8_t *exe = read_file(xlate_exe, &size);
            how = exe ? "sha256 of the exe; tools/build_xlate.py writes totk_xlate.id" : "none: no translator";
            if (exe) rt_sha256(exe, (size_t)size, xlate_id);
            free(exe);
        }
        free(f);
    }
    rt_log("gfx_shader: translator identity %02x%02x%02x%02x%02x%02x%02x%02x (%s)", xlate_id[0], xlate_id[1], xlate_id[2],
           xlate_id[3], xlate_id[4], xlate_id[5], xlate_id[6], xlate_id[7], how);
}

// The repository root is the nearest parent of totk.exe that holds build/xlate/totk_xlate.exe. The shader cache lives
// next to totk.exe, so every build dir has its own (as the pipeline cache, vk_pipeline.c cache_path_init).
static void use_preload_start(void);

static void init_paths(void *param) {
    (void)param;
    char exe[PATH_CAP], root[PATH_CAP] = "", exe_dir[PATH_CAP] = "";
    if (plat_exe_path(exe, sizeof exe)) {
        char *last = plat_last_sep(exe);
        if (last) snprintf(exe_dir, sizeof exe_dir, "%.*s", (int)(last - exe), exe);
        for (char *cut = plat_last_sep(exe); cut; cut = plat_last_sep(exe)) {
            *cut = 0;
            char probe[PATH_CAP + 32];
            snprintf(probe, sizeof probe, "%s/build/xlate/totk_xlate" PLAT_EXE_SUFFIX, exe);
            if (file_exists(probe)) {
                strcpy(root, exe);
                break;
            }
        }
    }
    const char *xlate_cfg = cfg_get("TOTK_XLATE"), *cache_cfg = cfg_get("TOTK_SHADER_CACHE");
    char beside[PATH_CAP + 32];   // a packaged folder (tools/package_build.py) keeps the translator next to totk.exe
    if (exe_dir[0]) snprintf(beside, sizeof beside, "%s/totk_xlate" PLAT_EXE_SUFFIX, exe_dir);
    if (xlate_cfg && *xlate_cfg && strlen(xlate_cfg) < sizeof xlate_exe) strcpy(xlate_exe, xlate_cfg);
    else if (exe_dir[0] && file_exists(beside)) strcpy(xlate_exe, beside);
    else if (root[0]) snprintf(xlate_exe, sizeof xlate_exe, "%s/build/xlate/totk_xlate" PLAT_EXE_SUFFIX, root);
    if (cache_cfg && *cache_cfg && strlen(cache_cfg) < sizeof cache_dir) strcpy(cache_dir, cache_cfg);
    else if (exe_dir[0]) snprintf(cache_dir, sizeof cache_dir, "%s/shader-cache", exe_dir);
    xlate_identity();
    if (cache_dir[0]) pack_open();
    use_preload_start();
    return;
}

static void paths(void) { plat_once(&paths_once, init_paths, NULL); }

// Host answers (vk_caps.c, at device creation, before any translation). Answers other than the defaults (Float64,
// exact storage offsets, 32 lanes, no gather bias) are mixed into the translator identity, so they get their own cache
// keys.
void gfx_shader_set_host(int float64, uint32_t sbuf_align, const uint32_t subgroup[3], uint32_t gather_bits) {
    paths();
    if (host_set++) return;
    host_f64 = float64, host_sbuf = sbuf_align, host_gather = gather_bits;
    memcpy(host_sg, subgroup, sizeof host_sg);
    if (float64 && !sbuf_align && subgroup[0] == 32 && subgroup[1] == 32 && subgroup[2] == 32 && !gather_bits) return;
    uint8_t buf[32 + 96];
    int n = snprintf((char *)buf + 32, 96, "TKHO f64=%d sbuf=%u sg=%u,%u,%u", float64, sbuf_align, subgroup[0], subgroup[1],
                     subgroup[2]);
    if (gather_bits) n += snprintf((char *)buf + 32 + n, (size_t)(96 - n), " gather=%u", gather_bits);
    memcpy(buf, xlate_id, 32);
    rt_sha256(buf, 32 + (size_t)n, xlate_id);
    rt_log("gfx_shader: host options %s: own shader cache keys", (char *)buf + 37);
}

void gfx_shader_set_geometry_host(uint32_t subgroup) {
    if (!subgroup || (subgroup & (subgroup - 1))) rt_fatal("gfx_shader: invalid geometry subgroup size %u", subgroup);
    if (host_gs_sg == subgroup) return;
    if (host_gs_sg || n_requests || n_keys) rt_fatal("gfx_shader: geometry host answers changed after initialization");
    paths();
    host_gs_sg = subgroup;
    if (subgroup == 32) return;                           // the managed service's default; preserve legacy output keys
    // A separate capability tag preserves the existing three-stage host API. Like other host options this changes
    // output keys and use-mask namespaces, not code hashes or input IDs with the same learned dependencies.
    uint8_t buf[40];
    memcpy(buf, xlate_id, 32), memcpy(buf + 32, "TKHG", 4), memcpy(buf + 36, &subgroup, 4);
    rt_sha256(buf, sizeof buf, xlate_id);
}

// KIL as on the hardware: the thread is demoted to a helper invocation and runs on to its EXIT (translator patch 0005).
// As a terminating OpKill the code after a predicated KIL was unreachable for the killed pixels, and AMD's LLVM-based
// Windows compiler dropped the guard that code holds; with derivatives in a later loop its whole-quad mode brought the
// killed pixels back as helpers into a loop whose exit it had rewritten for live pixels only, and the GPU hung
// (GitHub #16, #49, #50, #55: the clustered light shaders a67d1ff3b1c48393 and 14983078dc896281). Hosts without the
// Vulkan 1.3 feature keep the discard and their own cache keys.
void gfx_shader_set_demote_host(int demote) {
    paths();
    if (host_demote == !!demote) return;
    if (n_requests || n_keys) rt_fatal("gfx_shader: demote host answer changed after initialization");
    host_demote = !!demote;
    uint8_t buf[36];
    memcpy(buf, xlate_id, 32), memcpy(buf + 32, "TKHD", 4);
    rt_sha256(buf, sizeof buf, xlate_id);
    rt_log("gfx_shader: KIL is translated as a demote to a helper invocation");
}

// ---- the translator children

static void child_stop(Svc *v) {                           // S.lock not held: another thread may raise v meanwhile
    plat_mutex_lock(&S.lock);
    PlatChild *c = v->child;
    v->child = NULL;
    plat_mutex_unlock(&S.lock);
    plat_child_stop(c);
    v->in_len = 0;
}

static int child_start(Svc *v) {
    paths();
    v->why[0] = v->said[0] = 0, v->nsaid = 0, v->in_len = 0;
    plat_mutex_lock(&S.lock);
    v->barred = S.outage && S.trier != v;
    if (!v->barred) S.started++;
    plat_mutex_unlock(&S.lock);
    if (v->barred) return 0;
    uint32_t err = 0;
    PlatChild *c = NULL;
    if (!xlate_exe[0] || !file_exists(xlate_exe))
        snprintf(v->why, sizeof v->why, "not found (%s); set TOTK_XLATE", xlate_exe[0] ? xlate_exe : "<none>");
    else if (!(c = plat_child_start(xlate_exe, "--serve", &err)))
        snprintf(v->why, sizeof v->why, "cannot start %s (error %lu)", xlate_exe, (unsigned long)err);
    plat_mutex_lock(&S.lock);
    v->child = c, v->fresh = 1;
    if (c) plat_child_priority(c, v->raised ? PLAT_PRIO_NORMAL : PLAT_PRIO_BELOW_NORMAL);
    else S.lost++;
    plat_mutex_unlock(&S.lock);
    return c != NULL;
}

// A line of the child that is no reply: its stderr, which says why when the child ends.
static void child_said(Svc *v, const char *line) {
    size_t n = strlen(v->said);
    if (!line[0] || v->nsaid == 3) return;
    v->nsaid++;
    snprintf(v->said + n, sizeof v->said - n, "%s%.190s", n ? " | " : "", line);
    for (char *p = v->said + n; *p; p++)
        if ((unsigned char)*p < ' ') *p = ' ';
}

// The child's reply to the request about the shader key into reply, without its newline. A reply that names another
// shader is none to this request: the child is out of step, and each later answer would be taken for the wrong shader.
// key NULL (the probe's own lines): whatever reply comes. 0: there is none, v->why says so when it is known.
static int child_reply(Svc *v, const char *key, char *reply, size_t reply_size) {
    for (;;) {
        char *nl = memchr(v->inbuf, '\n', v->in_len);
        if (nl) {
            size_t len = (size_t)(nl - v->inbuf), keep = len < reply_size - 1 ? len : reply_size - 1;
            memcpy(reply, v->inbuf, keep);
            while (keep && reply[keep - 1] == '\r') keep--;
            reply[keep] = 0;
            memmove(v->inbuf, nl + 1, v->in_len - len - 1);
            v->in_len -= len + 1;
            const char *name = !strncmp(reply, "ok ", 3) ? reply + 3 : !strncmp(reply, "fail ", 5) ? reply + 5 : NULL;
            size_t n = key ? strlen(key) : 0;
            if (!name) {
                child_said(v, reply);
                continue;
            }
            if (!key || !strncmp(name, "? ", 2) || (!strncmp(name, key, n) && (!name[n] || name[n] == ' ')))
                return v->said[0] = 0, v->nsaid = 0, 1;    // what it said before an answer is not why it ends later
            return snprintf(v->why, sizeof v->why, "it answered for another shader (%.80s)", reply), 0;
        }
        if (v->in_len == sizeof v->inbuf) v->in_len = 0;  // an overlong line: drop it, wait for its end
        long got = plat_child_read(v->child, v->inbuf + v->in_len, sizeof v->inbuf - v->in_len);
        if (got <= 0) {
            size_t n = v->in_len < reply_size - 1 ? v->in_len : reply_size - 1;
            memcpy(reply, v->inbuf, n), reply[n] = 0;      // its last words may lack the newline
            return child_said(v, reply), 0;
        }
        v->in_len += (size_t)got;
    }
}

static void child_asked(Svc *v, uint32_t ms);

// One line out, one line in within ms. 0 when the child gave no answer, or none could be started.
static int child_exchange_raw(Svc *v, const char *line, const char *key, uint32_t ms, char *reply, size_t reply_size) {
    if (!v->child && !child_start(v)) return 0;
    plat_inc64(&n_requests);
    child_asked(v, ms);
    int ok = plat_child_write(v->child, line, strlen(line)) && plat_child_write(v->child, "\n", 1);
    if (!ok) child_asked(v, 2000);                         // it has ended: only its last words are left to read
    ok = child_reply(v, key, reply, reply_size) && ok;
    child_asked(v, 0);
    return ok;
}

static int child_exchange(Svc *v, const char *line, const char *key, uint32_t ms, char *reply, size_t reply_size) {
    uint64_t p0 = perf_begin();   // TOTK_TRACE=perf: render-thread time spent translating
    int ok = child_exchange_raw(v, line, key, ms, reply, reply_size);
    perf_end(PERF_XLATE, p0);
    return ok;
}

// Children allowed at run time: TOTK_XLATE_PROCS, default a quarter of the logical processors, 2 to 6. A new scene
// registers about 140 compute shaders, the largest taking a second or two each; with 2 children the backlog was not
// through 45 s later, and the first dispatches translated their shaders again while the frame froze.
static int svc_runtime_limit(void) {
    static volatile int32_t n;
    if (!n) {
        const char *e = cfg_get("TOTK_XLATE_PROCS");
        int cpus = (int)plat_cpu_count() / 4, v = e && *e ? atoi(e) : cpus < 2 ? 2 : cpus > 6 ? 6 : cpus;
        plat_xchg32(&n, v < 1 ? 1 : v > MAX_SVC ? MAX_SVC : v);
    }
    return (int)n;
}

// The background workers (t_background) share S.limit children. Any other thread (the render thread translating a
// compute shader or a one-shot draw's stage) may also use one spare child, so it never waits for a background job to
// finish: during a new scene the queue can hold a thousand shaders and every wait froze the frame.
#define SVC_SPARE 1
static _Thread_local int t_background;
static _Thread_local int t_files_here;                     // the prewarm's and the preparation's: each writes its own files

// A translation a foreground thread (the render thread) waited 20 ms or more for: what freezes a new scene's first
// frames. why: "dispatch" (synchronous: compute), "one-shot draw" (gfx_shader_await).
static void wait_note(int stage, const char *why, uint64_t t0) {
    static volatile int32_t told;
    uint64_t ns = perf_begin() - t0;
    if (ns < 20000000 || plat_inc32(&told) > 300) return;
    rt_log("gfx_shader: the render thread waited %.1f ms for a %s shader (%s)", ns / 1e6,
           stage == GFX_STAGE_CS ? "compute" : stage == GFX_STAGE_VS ? "vertex" : stage == GFX_STAGE_FS ? "fragment" : "geometry",
           why);
}

// The children run below normal priority, so that a new scene's backlog never takes the processor from the game's
// threads. One the game waits for must not: on a PC whose processors are all busy (a recorder encoding on them) its
// translation got no time at all while the picture stood still. Caller holds S.lock.
static void svc_raise(Svc *v, int raised) {
    if (v->raised == raised) return;
    v->raised = raised;
    if (v->child) plat_child_priority(v->child, raised ? PLAT_PRIO_NORMAL : PLAT_PRIO_BELOW_NORMAL);
}

// A foreground thread starts to wait for a translation some worker already runs: every busy child is raised (which one
// it is, is not known here). Each goes back below normal at its next background request (svc_get).
static void svc_raise_busy(void) {
    plat_mutex_lock(&S.lock);
    for (int i = 0; i < MAX_SVC; i++)
        if (S.s[i].busy) svc_raise(&S.s[i], 1);
    plat_mutex_unlock(&S.lock);
}

static int svc_used(void) {                                // caller holds S.lock
    int used = 0;
    for (int i = 0; i < MAX_SVC; i++) used += S.s[i].busy || S.s[i].child;
    return used;
}

static int svc_spares(void) {                              // caller holds S.lock
    int n = 0;
    for (int i = 0; i < MAX_SVC; i++) n += S.s[i].spare && (S.s[i].busy || S.s[i].child);
    return n;
}

// Whether a request may reach a translator now: there is no outage, or the time to try one again has come. ended: for a
// program that has ended a translator.
static int svc_reachable(int ended) {
    return !__atomic_load_n(&S.outage, __ATOMIC_ACQUIRE) || (!__atomic_load_n(&S.trier, __ATOMIC_ACQUIRE) &&
           plat_now_ms() >= __atomic_load_n(ended ? &S.ended_ms : &S.again_ms, __ATOMIC_RELAXED));
}

// A child for one request: an idle running one, else a new slot while fewer than S.limit are in use, else waits. In an
// outage one background thread at a time gets a new slot, when the pause is over; the others wait for a child that is at
// work, and get NULL when there is none, as a thread the picture waits for does at once. ended: svc_reachable.
static Svc *svc_get(int ended) {
    plat_mutex_lock(&S.lock);
    if (!S.limit) S.limit = svc_runtime_limit();
    Svc *v;
    for (;;) {
        Svc *empty = NULL;
        int runs = 0;
        v = NULL;
        for (int i = 0; i < MAX_SVC && !v; i++) {
            Svc *c = &S.s[i];
            if (c->spare && !c->busy && !c->child) c->spare = 0;   // it died
            runs |= c->busy && c->child && !c->spare && c != S.trier;
            if (c->busy || (t_background && c->spare)) continue;   // ready_main's, kept for the others
            if (c->child) v = c;
            else if (!empty) empty = c;
        }
        if (!v && empty && svc_used() < S.limit + (t_background ? svc_spares() : SVC_SPARE + S.warming)) {
            if (!S.outage) v = empty;
            else if (t_background && svc_reachable(ended)) __atomic_store_n(&S.trier, v = empty, __ATOMIC_RELAXED);
        }
        if (v || (S.outage && !(runs && t_background))) break;
        plat_cond_wait(&S.freed, &S.lock);
    }
    if (v) v->busy = 1, svc_raise(v, !t_background);
    plat_mutex_unlock(&S.lock);
    return v;
}

// Returns a child; one over the limit (svc_set_limit lowered it) is stopped.
static void svc_put(Svc *v) {
    plat_mutex_lock(&S.lock);
    int stop = v->child && svc_used() > S.limit + SVC_SPARE + S.warming;
    if (!stop) v->busy = 0;
    plat_mutex_unlock(&S.lock);
    if (stop) {
        child_stop(v);
        plat_mutex_lock(&S.lock);
        v->busy = 0;
        plat_mutex_unlock(&S.lock);
    }
    plat_cond_broadcast(&S.freed);
}

// Sets the number of children; idle ones over it are stopped now, busy ones when they are returned.
static void svc_set_limit(int n) {
    Svc *stop[MAX_SVC];
    int k = 0;
    plat_mutex_lock(&S.lock);
    S.limit = n < 1 ? 1 : n > MAX_SVC ? MAX_SVC : n;
    for (int i = 0, used = svc_used(); i < MAX_SVC && used > S.limit + SVC_SPARE; i++)
        if (!S.s[i].busy && S.s[i].child) S.s[i].busy = 1, stop[k++] = &S.s[i], used--;
    plat_mutex_unlock(&S.lock);
    for (int i = 0; i < k; i++) child_stop(stop[i]);
    plat_mutex_lock(&S.lock);
    for (int i = 0; i < k; i++) stop[i]->busy = 0;
    plat_mutex_unlock(&S.lock);
    plat_cond_broadcast(&S.freed);
}

// ---- no answer
// A translator that cannot be reached is not a program that cannot be translated. One that does not start (a Windows
// without the updates .NET needs, an antivirus that took it away or holds it) fails every program alike, and mostly for a
// while; up to 0.4.5 each program asked for meanwhile stayed without its shader for the session, two processes each, and
// the game ran on with a black picture. After a request without an answer a new process is therefore asked first whether
// it can answer at all (svc_ask):
// - It cannot: an outage. No process is started for 5, 15, then 60 seconds, then a single one. What is asked for
//   meanwhile is missing (LOST_OUTAGE), and as good as never asked for when the outage is over.
// - It can: it is the program's own (LOST_ENDED), which is asked for again after the same pauses, and not a fourth time.
// The translator's own "fail <key>" is about the program, and final.
static uint32_t answer_ms = 60000;                         // what a request may take, three times that at work (watch_main)
static uint32_t hello_ms = 20000;                          // a new process's first word, when a request has just failed: a
                                                           // thread the picture waits for has waited for that already
static uint32_t pause_ms[3] = {5000, 15000, 60000};
enum { ROW = 4 };                                          // so many different programs in a row: it is not the programs

static uint32_t pause_after(int times) { return pause_ms[times < 3 ? times - 1 : 2]; }

// Ends a child that has had its time and has done nothing for a third of it (it is stuck, or something holds it), which
// ends the read or the write its thread waits in. One that is at work is slow, not stuck, and gets three times as long: a
// player's PC took 31 s for one shader, and needed seconds for each file a program opens (RecompLauncher report 163106).
// The thread counts its own steps, not the clock: a PC that slept takes nobody's time away. A background request that has
// had a sixth of its time goes on at normal priority: below it, on a PC with every processor busy, it may get none.
static void watch_main(void *arg) {
    (void)arg;
    uint64_t last = plat_now_ms();
    plat_mutex_lock(&S.lock);
    for (;;) {
        uint32_t step = answer_ms / 60 ? answer_ms / 60 : 1;
        uint64_t now = plat_now_ms(), gone = now - last < 2 * step ? now - last : 2 * step;
        int out = 0;
        last = now;
        for (int i = 0; i < MAX_SVC; i++) {
            Svc *v = &S.s[i];
            if (!v->limit_ms || !v->child) continue;
            out = 1;
            v->waited_ms += (uint32_t)gone;
            if (v->waited_ms < v->limit_ms / 6 || v->late) continue;
            uint64_t work = plat_child_work(v->child);
            v->still_ms = work == v->work ? v->still_ms + (uint32_t)gone : 0, v->work = work;
            svc_raise(v, 1);
            if ((v->waited_ms >= v->limit_ms && v->still_ms >= v->limit_ms / 3) || v->waited_ms / 3 >= v->limit_ms)
                v->late = 1, plat_child_kill(v->child);
        }
        if (out) {
            plat_mutex_unlock(&S.lock);
            plat_sleep_ms(step);
            plat_mutex_lock(&S.lock);
        } else {
            plat_cond_wait(&S.asked, &S.lock);
            last = plat_now_ms();
        }
    }
}

// v's child gets a request that may take ms; 0: the request is over.
static void child_asked(Svc *v, uint32_t ms) {
    plat_mutex_lock(&S.lock);
    if (!v->limit_ms) v->late = 0;                         // a new request
    v->limit_ms = ms;
    if (ms) {
        if (!v->late) v->waited_ms = v->still_ms = 0;
        if (!S.watching) S.watching = plat_thread_spawn(watch_main, NULL, "xlate watch", 256 << 10) ? 1 : -1;
        plat_cond_signal(&S.asked);
    }
    plat_mutex_unlock(&S.lock);
}

// v's child gave no answer: v->why says what is known about it, and the child is gone.
static void child_lost(Svc *v) {
    if (v->child) {
        uint32_t code;
        if (v->late) snprintf(v->why, sizeof v->why, "no answer in %.0f s, %s", v->waited_ms / 1000.0,
                              v->still_ms >= v->waited_ms / 9 ? "and it did nothing at the end" : "and still at work");
        else if (!v->why[0] && plat_child_ended(v->child, 2000, &code))
            snprintf(v->why, sizeof v->why, code > 255 ? "exit code %#x" : "exit code %u", (unsigned)code);
        else if (!v->why[0]) snprintf(v->why, sizeof v->why, "it closed its output");
        size_t n = strlen(v->why);
        if (v->said[0]) snprintf(v->why + n, sizeof v->why - n, "; it said: %s", v->said);
        plat_mutex_lock(&S.lock);
        S.lost++;
        plat_mutex_unlock(&S.lock);
    }
    child_stop(v);
}

// The end of a step that holds S.lock; over: the outage is, too.
static void svc_unlock(int over) {
    uint64_t since = S.since_ms;
    if (over) __atomic_store_n(&S.trier, NULL, __ATOMIC_RELAXED), __atomic_store_n(&S.outage, 0, __ATOMIC_RELEASE);
    plat_mutex_unlock(&S.lock);
    if (over) rt_log("gfx_shader: the shader translator answers again, after %.1f s", (plat_now_ms() - since) / 1000.0);
}

// v's child answered: a request, or (hello) only that it can. Its first answer ends an outage; one that began with
// programs nobody could translate (ROW) ends when one is.
static void svc_answered(Svc *v, int hello) {
    plat_mutex_lock(&S.lock);
    if (!hello) S.answers++, S.row = 0;
    int over = S.outage && v->fresh && S.row < ROW;
    if (over || !hello) v->fresh = 0;
    svc_unlock(over);
}

enum { ASK_NONE, ASK_GOT, ASK_ENDED };                     // svc_ask: no translator answers; the reply is there; the
                                                           // translator works, but not on this request

// No translator answers, as v has just seen. An outage another thread has found meanwhile is this one.
static int svc_down(Svc *v) {
    plat_mutex_lock(&S.lock);
    int n = !S.outage || S.trier == v ? S.outage + 1 : 0;
    if (n) {
        uint64_t now = plat_now_ms(), again = now + pause_after(n);
        if (n == 1) S.since_ms = now, S.ended = 0;
        __atomic_store_n(&S.again_ms, again, __ATOMIC_RELAXED);
        __atomic_store_n(&S.ended_ms, again + pause_ms[0] / 5, __ATOMIC_RELAXED);
        __atomic_store_n(&S.trier, NULL, __ATOMIC_RELAXED);
        __atomic_store_n(&S.outage, n, __ATOMIC_RELEASE);
        snprintf(S.why, sizeof S.why, "%s", v->why);
    }
    plat_mutex_unlock(&S.lock);
    plat_cond_broadcast(&S.freed);
    if (n && (n <= 3 || !(n & (n - 1))))
        rt_log("gfx_shader: the shader translator gives no answer (%d): %s. It is started again in %g s; until then no new "
               "shader is made, and what needs one is not drawn", n, v->why, pause_after(n) / 1000.0);
    return ASK_NONE;
}

// The program of v's trial has ended a translator before and has ended this one, which had answered: nothing new about the
// translator. The next trial is any other program's at once, and such a one's only after a pause that grows as an
// outage's does. As an outage's own (up to 2026-12-24) it kept every new shader waiting for up to a minute, again and
// again, in a scene that lacks only the shaders of such programs.
static void svc_trial_told_nothing(void) {                 // caller holds S.lock
    uint64_t now = plat_now_ms();
    __atomic_store_n(&S.again_ms, now, __ATOMIC_RELAXED);
    __atomic_store_n(&S.ended_ms, now + pause_after(S.outage + ++S.ended), __ATOMIC_RELAXED);
    __atomic_store_n(&S.trier, NULL, __ATOMIC_RELEASE);
}

// One request on v's child, or on a new one when that gives no answer. ASK_NONE, ASK_ENDED: v->why says why. again: the
// program has ended a translator before.
static int svc_ask(Svc *v, const char *line, const char *key, int again, char *reply, size_t reply_size) {
    int trial = __atomic_load_n(&S.trier, __ATOMIC_RELAXED) == v, late = 0;   // svc_get gave v for this very request
    char why[sizeof v->why], hello[64];
    if (!trial) {
        if (child_exchange(v, line, key, answer_ms, reply, reply_size)) return svc_answered(v, 0), ASK_GOT;
        int started = v->child != NULL;
        child_lost(v);
        if (v->barred) return ASK_NONE;
        if (!started) return svc_down(v);
        late = v->late, memcpy(why, v->why, sizeof why);
    }
    if (!child_exchange(v, "?", "?", trial ? answer_ms : hello_ms, hello, sizeof hello)) {   // does a new process answer?
        child_lost(v);
        return v->barred ? ASK_NONE : svc_down(v);
    }
    svc_answered(v, 1);
    if (!late) {
        if (child_exchange(v, line, key, answer_ms, reply, reply_size)) return svc_answered(v, 0), ASK_GOT;
        child_lost(v);
    } else memcpy(v->why, why, sizeof why);
    // A trial that comes here has not closed the outage: its new process answered, but the row stood. When a translator that
    // still ran has ended the row meanwhile, nothing is left of the outage; without this the trial would never end.
    plat_mutex_lock(&S.lock);
    int down = (S.row += !again) >= ROW, told = !again || S.trier != v;
    if (down && !told) svc_trial_told_nothing();
    svc_unlock(!down && S.trier == v);
    if (down && told) svc_down(v);
    return ASK_ENDED;
}

static void trial_begins(const uint8_t key[32], const uint8_t id[32]);

// One request about the shader key, whose flight is id, by svc_ask on a child of its own; without an answer reply holds
// why. The caller has given up its virtual core (kern_core_away): the wait for a child and the translation are host time.
static int svc_request(const char *line, const char *hex, const uint8_t key[32], const uint8_t id[32], int again, char *reply,
                       size_t reply_size) {
    Svc *v = svc_get(again);
    if (!v) return ASK_NONE;
    if (__atomic_load_n(&S.trier, __ATOMIC_RELAXED) == v) trial_begins(key, id);
    int got = svc_ask(v, line, hex, again, reply, reply_size);
    if (got != ASK_GOT) snprintf(reply, reply_size, "%s", v->why);
    svc_put(v);
    return got;
}

void gfx_shader_translator(GfxTranslator *t) {
    plat_mutex_lock_shared(&S.lock);
    *t = (GfxTranslator){.started = S.started, .lost = S.lost, .answers = S.answers, .down = S.outage};
    snprintf(t->why, sizeof t->why, "%s", S.why);
    plat_mutex_unlock_shared(&S.lock);
}

// One translation per id at a time (F); F.id full also waits. 0: this one is an outage's trial, which nothing waits for.
static int flight_enter(const uint8_t id[32]) {
    plat_mutex_lock(&F.lock);
    for (int raised = t_background;; raised = 1) {
        int busy = F.n == 2 * MAX_SVC, trial = 0;
        for (int i = 0; i < F.n && !trial; i++)
            if (!memcmp(F.id[i], id, 32)) busy = 1, trial = F.trial[i];
        if (trial) return plat_mutex_unlock(&F.lock), 0;
        if (!busy) break;
        if (!raised) {                                     // a background thread runs it: no longer in the background
            plat_mutex_unlock(&F.lock);
            svc_raise_busy();
            plat_mutex_lock(&F.lock);
            continue;
        }
        plat_cond_wait(&F.done, &F.lock);
    }
    F.trial[F.n] = 0;
    memcpy(F.id[F.n++], id, 32);
    plat_mutex_unlock(&F.lock);
    return 1;
}

static void flight_leave(const uint8_t id[32]) {
    plat_mutex_lock(&F.lock);
    for (int i = 0; i < F.n; i++)
        if (!memcmp(F.id[i], id, 32)) {
            F.trial[i] = F.trial[--F.n];
            memcpy(F.id[i], F.id[F.n], 32);
            break;
        }
    plat_mutex_unlock(&F.lock);
    plat_cond_broadcast(&F.done);
}

// ---- cache

static GfxShader *mem_find(const uint8_t key[32]) {
    plat_mutex_lock_shared(&cache_lock);
    GfxShader *s = buckets[(key[0] | key[1] << 8) % BUCKETS];
    while (s && memcmp(s->key, key, 32)) s = s->next;
    plat_mutex_unlock_shared(&cache_lock);
    return s;
}

static void shader_free(GfxShader *s) {
    for (int k = 0; k < GFX_RES_KINDS; k++) free(s->res[k]);
    free(s->spirv), free(s->reflection), free(s);
}

static int reflect(GfxShader *s, int require_c0);

// Inserts s, or frees it and returns the entry another thread inserted first.
static void spirv_trim_start(void);

static GfxShader *mem_insert(GfxShader *s) {
    spirv_trim_start();
    s->used_ms = plat_now_ms();
    plat_mutex_lock(&cache_lock);
    GfxShader **head = &buckets[(s->key[0] | s->key[1] << 8) % BUCKETS], *r = *head;
    while (r && memcmp(r->key, s->key, 32)) r = r->next;
    if (r) {
        shader_free(s);
        s = r;
    } else {
        s->next = *head;
        *head = s;
        n_keys++;
    }
    plat_mutex_unlock(&cache_lock);
    return s;
}

static void key_hex(const uint8_t key[32], char out[65]) {
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; i++) out[i * 2] = hex[key[i] >> 4], out[i * 2 + 1] = hex[key[i] & 15];
    out[64] = 0;
}

// A .res.json the translator wrote: one JSON object that names its stage, no NUL inside. A file an interrupted write
// left zero-filled (3647 of 21924 in one cache were) fails this; reflect() would take it for a vertex shader with
// no resources, and its pipeline layout would lack the shader's buffers and textures.
static int reflection_valid(const char *res, uint64_t size) {
    if (strlen(res) != size) return 0;
    const char *b = res, *e = res + size;
    while (b < e && isspace((unsigned char)*b)) b++;
    while (e > b && isspace((unsigned char)e[-1])) e--;
    if (e - b < 2 || *b != '{' || e[-1] != '}') return 0;
    const char *st = strstr(b, "\"stage\"");
    if (!st) return 0;
    st = strchr(st + 7, '"');
    return st && (!strncmp(st, "\"vs\"", 4) || !strncmp(st, "\"ps\"", 4) || !strncmp(st, "\"cs\"", 4) ||
                  !strncmp(st, "\"gs\"", 4));
}

// Every instruction after the header has a word count and the last one ends at the module's end: a module with
// zero-filled clusters fails.
static int spirv_complete(const uint32_t *w, uint64_t n) {
    uint64_t i = 5;
    while (i < n) {
        uint32_t len = w[i] >> 16;
        if (!len) return 0;
        i += len;
    }
    return i == n;
}

// Reads <key>.spv and <key>.res.json from the pack (packed 1) or the loose files; NULL if either is missing or
// malformed. iid: the input id, NULL when the caller sets it.
static GfxShader *disk_load_from(const uint8_t key[32], const uint8_t *iid, int packed, int require_c0) {
    static volatile int32_t n_bad;
    char hex[65], p[PATH_CAP + 80];
    key_hex(key, hex);
    uint64_t spv_size = 0, res_size = 0;
    snprintf(p, PATH_CAP + 80, "%s/%s.res.json", cache_dir, hex);
    uint8_t *res = packed ? pack_read(PACK_RES, key, &res_size) : read_file(p, &res_size);
    if (!res) return NULL;
    if (!reflection_valid((const char *)res, res_size)) {
        int32_t n = plat_inc32(&n_bad);
        if (n <= 3 || !(n & (n - 1))) rt_log("gfx_shader: %s.res.json is malformed, translating again (%d so far)", hex, n);
        free(res);
        return NULL;
    }
    snprintf(p, PATH_CAP + 80, "%s/%s.spv", cache_dir, hex);
    uint8_t *spv = packed ? pack_read(PACK_SPV, key, &spv_size) : read_file(p, &spv_size);
    uint32_t magic = 0;
    if (spv && spv_size >= 20) memcpy(&magic, spv, 4);
    if (!spv || spv_size % 4 || magic != 0x07230203 || !spirv_complete((const uint32_t *)spv, spv_size / 4)) {
        free(res), free(spv);
        return NULL;
    }
    GfxShader *s = calloc(1, sizeof *s);
    memcpy(s->key, key, 32);
    if (iid) memcpy(s->iid, iid, 32);
    s->spirv = (uint32_t *)spv;
    s->words = spv_size / 4;
    s->reflection = (char *)res;
    s->reflection_size = res_size;
    if (!reflect(s, require_c0)) { shader_free(s); return NULL; }
    return s;
}

// The pack, then the loose files (a newer translation of a key the pack holds a bad copy of); NULL when neither has a
// valid pair (the caller translates again and writes loose files).
static GfxShader *disk_load(const uint8_t key[32], const uint8_t *iid, int require_c0) {
    GfxShader *s = pack_n ? disk_load_from(key, iid, 1, require_c0) : NULL;
    return s ? s : disk_load_from(key, iid, 0, require_c0);
}

// ---- request building

static const char *const tex_names[] = {NULL, "1d", "1darray", "buffer", "2d", "2darray", "2dms", "2dmsarray", "3d",
                                        "cube", "cubearray", "buffer_uint", "buffer_sint"};   // GfxShaderAnswers tex_type /
                                                                                             // img_type codes (GFX_TEX_*)
static const char *const fmt_names[] = {   // img_format codes: Ryujinx TextureFormat enum order
    NULL, "R8Unorm", "R8Snorm", "R8Uint", "R8Sint", "R16Float", "R16Unorm", "R16Snorm", "R16Uint", "R16Sint", "R32Float",
    "R32Uint", "R32Sint", "R8G8Unorm", "R8G8Snorm", "R8G8Uint", "R8G8Sint", "R16G16Float", "R16G16Unorm", "R16G16Snorm",
    "R16G16Uint", "R16G16Sint", "R32G32Float", "R32G32Uint", "R32G32Sint", "R8G8B8A8Unorm", "R8G8B8A8Snorm",
    "R8G8B8A8Uint", "R8G8B8A8Sint", "R16G16B16A16Float", "R16G16B16A16Unorm", "R16G16B16A16Snorm", "R16G16B16A16Uint",
    "R16G16B16A16Sint", "R32G32B32A32Float", "R32G32B32A32Uint", "R32G32B32A32Sint", "R10G10B10A2Unorm",
    "R10G10B10A2Uint", "R11G11B10Float"};
#define COUNT(a) ((int)(sizeof a / sizeof *a))

static const char *attr_name(uint8_t t) { return t == 1 ? "sint" : t == 2 ? "uint" : "float"; }

// ---- reflection: the .res.json the translator writes (tools/xlate/Program.cs Translate) and the SPIR-V itself

// `"name":` inside [o, e): the first byte after the colon and its spaces, NULL when absent.
static const char *json_key(const char *o, const char *e, const char *name) {
    char pat[40];
    int n = snprintf(pat, sizeof pat, "\"%s\":", name);
    for (const char *p = o; p + n <= e; p++)
        if (*p == '"' && !memcmp(p, pat, (size_t)n)) {
            p += n;
            while (p < e && (*p == ' ' || *p == '\n' || *p == '\r' || *p == '\t')) p++;
            return p;
        }
    return NULL;
}

static long json_int(const char *o, const char *e, const char *name, long def) {
    const char *p = json_key(o, e, name);
    return p ? strtol(p, NULL, 10) : def;
}

// Copies a string value into buf (empty when absent or not a string).
static void json_str(const char *o, const char *e, const char *name, char *buf, size_t n) {
    const char *p = json_key(o, e, name);
    size_t k = 0;
    if (p && *p == '"')
        for (p++; p < e && *p != '"' && k + 1 < n; p++) buf[k++] = *p;
    buf[k] = 0;
}

static const char *json_space(const char *p, const char *end) {
    while (p < end && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) p++;
    return p;
}

// Bounded JSON token traversal for the versioned geometry contract. The older resource reader below is intentionally
// unchanged; strtol alone cannot distinguish integer fields from floats, strings or truncated values.
static const char *json_token_end(const char *p, const char *end, unsigned depth) {
    p = json_space(p, end);
    if (p == end || depth > 64) return NULL;
    if (*p == '"') {
        for (p++; p < end; p++) {
            if (*p == '"') return p + 1;
            if ((unsigned char)*p < 32) return NULL;
            if (*p != '\\') continue;
            if (++p == end) return NULL;
            if (*p == 'u') {
                for (int i = 0; i < 4; i++) if (++p == end || !isxdigit((unsigned char)*p)) return NULL;
            } else if (!strchr("\"\\/bfnrt", *p)) return NULL;
        }
        return NULL;
    }
    if (*p == '{' || *p == '[') {
        int object = *p == '{';
        char close = object ? '}' : ']';
        p = json_space(p + 1, end);
        if (p < end && *p == close) return p + 1;
        for (;;) {
            if (object) {
                if (p == end || *p != '"' || !(p = json_token_end(p, end, depth + 1))) return NULL;
                p = json_space(p, end);
                if (p == end || *p != ':') return NULL;
                p++;
            }
            if (!(p = json_token_end(p, end, depth + 1))) return NULL;
            p = json_space(p, end);
            if (p == end) return NULL;
            if (*p == close) return p + 1;
            if (*p != ',') return NULL;
            p = json_space(p + 1, end);
        }
    }
    for (int i = 0; i < 3; i++) {
        const char *literal = i == 0 ? "true" : i == 1 ? "false" : "null";
        size_t n = strlen(literal);
        if ((size_t)(end - p) >= n && !memcmp(p, literal, n)) return p + n;
    }
    if (*p == '-') p++;
    if (p == end || !isdigit((unsigned char)*p)) return NULL;
    if (*p == '0') p++;
    else while (p < end && isdigit((unsigned char)*p)) p++;
    if (p < end && *p == '.') {
        if (++p == end || !isdigit((unsigned char)*p)) return NULL;
        while (p < end && isdigit((unsigned char)*p)) p++;
    }
    if (p < end && (*p == 'e' || *p == 'E')) {
        p++;
        if (p < end && (*p == '+' || *p == '-')) p++;
        if (p == end || !isdigit((unsigned char)*p)) return NULL;
        while (p < end && isdigit((unsigned char)*p)) p++;
    }
    return p;
}

// NULL: absent; end: malformed object or duplicate/escaped keys. Object keys emitted by our service are plain ASCII.
static const char *json_member(const char *o, const char *end, const char *name) {
    const char *p = json_space(o, end), *found = NULL;
    size_t size = strlen(name);
    if (p == end || *p++ != '{') return end;
    for (;;) {
        p = json_space(p, end);
        if (p < end && *p == '}') return found;
        const char *key = p, *ke = json_token_end(p, end, 0);
        if (!ke || *p != '"' || memchr(p, '\\', (size_t)(ke - p))) return end;
        p = json_space(ke, end);
        if (p == end || *p++ != ':') return end;
        p = json_space(p, end);
        if ((size_t)(ke - key) == size + 2 && !memcmp(key + 1, name, size)) {
            if (found) return end;
            found = p;
        }
        if (!(p = json_token_end(p, end, 0))) return end;
        p = json_space(p, end);
        if (p < end && *p == '}') return found;
        if (p == end || *p++ != ',') return end;
    }
}

static int json_string_is(const char *p, const char *end, const char *value) {
    size_t n = strlen(value);
    return p && p < end && (size_t)(end - p) >= n + 2 && *p == '"' && !memcmp(p + 1, value, n) && p[n + 1] == '"';
}

static int json_uint(const char *o, const char *end, const char *name, uint32_t *out) {
    const char *p = json_member(o, end, name), *q;
    if (!p || p == end || !isdigit((unsigned char)*p) || !(q = json_token_end(p, end, 0))) return 0;
    uint32_t v = 0;
    for (; p < q; p++) {
        if (!isdigit((unsigned char)*p) || v > (UINT32_MAX - (uint32_t)(*p - '0')) / 10) return 0;
        v = v * 10 + (uint32_t)(*p - '0');
    }
    *out = v;
    return 1;
}

static const char *const geometry_names[] = {NULL, "points", "lines", "lines_adjacency", "triangles", "triangles_adjacency"};
static const uint32_t geometry_vertices[] = {0, 1, 2, 4, 3, 6};
static const char *const geometry_outputs[] = {NULL, "points", "line_strip", "triangle_strip"};

static int geometry_skip_json(const char *js, const char *end, uint32_t skip[8]) {
    const char *p = json_member(js, end, "gs_passthrough_skip");
    if (!p || p == end || *p++ != '[') return 0;
    for (unsigned i = 0; i < 8; i++) {
        p = json_space(p, end);
        const char *q = json_token_end(p, end, 0);
        if (!q || p == q || !isdigit((unsigned char)*p)) return 0;
        uint32_t v = 0;
        for (; p < q; p++) {
            if (!isdigit((unsigned char)*p) || v > (UINT32_MAX - (uint32_t)(*p - '0')) / 10) return 0;
            v = v * 10 + (uint32_t)(*p - '0');
        }
        skip[i] = v;
        p = json_space(p, end);
        if (p == end || *p++ != (i == 7 ? ']' : ',')) return 0;
    }
    return nvn_geometry_control_mask_valid(skip);
}

static int geometry_json(const char *js, const char *end, GfxShaderGeometry *g, uint32_t skip[8], int *source) {
    memset(g, 0, sizeof *g);
    memset(skip, 0, 32);
    *source = 0;
    if (!json_uint(js, end, "geometry_version", &g->version) ||
        (g->version != GFX_GEOMETRY_VERSION && g->version != GFX_GEOMETRY_PASSTHROUGH_VERSION)) return 0;
    const char *input = json_member(js, end, "gs_input"), *o = json_member(js, end, "geometry");
    for (unsigned i = 1; i < COUNT(geometry_names); i++)
        if (json_string_is(input, end, geometry_names[i])) g->input = i;
    if (!g->input || !o || o == end || *o != '{') return 0;
    const char *oe = json_token_end(o, end, 0);
    if (!oe) return 0;
    const char *pass = json_member(o, oe, "passthrough");
    if (!pass || pass == oe || oe - pass < 5 || memcmp(pass, "false", 5)) return 0;
    if (!json_uint(o, oe, "input_vertices", &g->input_vertices) || g->input_vertices != geometry_vertices[g->input] ||
        !json_uint(o, oe, "invocations", &g->invocations) || !g->invocations || g->invocations > 255 ||
        !json_uint(o, oe, "max_output_vertices", &g->max_output_vertices) || !g->max_output_vertices || g->max_output_vertices > 4095)
        return 0;
    const char *output = json_member(o, oe, "output_topology");
    for (unsigned i = 1; i < COUNT(geometry_outputs); i++)
        if (json_string_is(output, oe, geometry_outputs[i])) g->output = i;
    const char *src = json_member(o, oe, "source_passthrough");
    if (g->version == GFX_GEOMETRY_PASSTHROUGH_VERSION) {
        if (!src || src == oe || oe - src < 4 || memcmp(src, "true", 4) || !geometry_skip_json(js, end, skip) ||
            g->input != GFX_GEOMETRY_TRIANGLES || g->input_vertices != 3 || g->invocations != 1 ||
            g->max_output_vertices != 3 || g->output != GFX_GEOMETRY_OUTPUT_TRIANGLE_STRIP) return 0;
        *source = 1;
    } else if (src || json_member(js, end, "gs_passthrough_skip")) return 0;
    return g->output != 0;
}

// The objects of the flat array `"name": [ {...}, ... ]`: calls fn for each object's [start, end). Returns the count.
static int json_objects(const char *js, const char *name, void (*fn)(GfxShader *, int, const char *, const char *),
                        GfxShader *s, int kind) {
    const char *end = js + strlen(js), *p = json_key(js, end, name);
    if (!p || *p != '[') return 0;
    int n = 0;
    for (p++; p < end && *p != ']'; p++) {
        if (*p != '{') continue;
        const char *q = memchr(p, '}', (size_t)(end - p));
        if (!q) break;
        if (fn) fn(s, kind, p, q);
        n++;
        p = q;
    }
    return n;
}

// The numeric type a texture or image of this Ryujinx TextureFormat code is declared with: its name ends in Uint or Sint
// for the integer ones (the translator declares an integer buffer texture as R32Uint / R32Sint, patch 0007).
int gfx_shader_format_type(int format) {
    if (format <= 0 || format >= (int)COUNT(fmt_names) || !fmt_names[format]) return GFX_TYPE_FLOAT;
    size_t n = strlen(fmt_names[format]);
    if (n > 4 && !strcmp(fmt_names[format] + n - 4, "Uint")) return GFX_TYPE_UINT;
    if (n > 4 && !strcmp(fmt_names[format] + n - 4, "Sint")) return GFX_TYPE_SINT;
    return GFX_TYPE_FLOAT;
}

static int fmt_code(const char *name) {
    for (int i = 1; i < COUNT(fmt_names); i++)
        if (!strcmp(fmt_names[i], name)) return i;
    return 0;
}

// c2 slot of a texture or image handle (Service.cs of MNG's totk_xlate: combined handles at 0x20, 32 slots; images at
// 0x120; separate textures at 0x168), -1 outside those ranges or for a handle in another constant buffer.
static int handle_slot(int kind, int cbuf_slot, int handle, int separate) {
    if (cbuf_slot >= 0 && cbuf_slot != 2) return -1;
    int bytes = (handle & 0x3fff) * 4;
    if (kind == GFX_RES_IMG) return bytes >= 0x120 && bytes < 0x168 ? (bytes - 0x120) / 8 : -1;
    if (separate) return bytes >= 0x168 && bytes < 0x568 ? (bytes - 0x168) / 8 : -1;
    return bytes >= 0x20 && bytes < 0x120 ? (bytes - 0x20) / 8 : -1;
}

static void add_res(GfxShader *s, int kind, const char *o, const char *e) {
    GfxShaderRes *r = &s->res[kind][s->nres[kind]++];
    r->set = 0;
    r->binding = (uint16_t)json_int(o, e, "binding", 0);
    if (kind == GFX_RES_UBO || kind == GFX_RES_SSBO) {
        r->slot = (int16_t)json_int(o, e, "slot", -1);
        r->count = 1;
        if (kind == GFX_RES_SSBO) {
            r->cbuf_slot = (int8_t)json_int(o, e, "cb_slot", -1);
            r->handle = (uint16_t)json_int(o, e, "cb_offset", 0);
            r->flags = (uint8_t)json_int(o, e, "flags", 0);
            // NVN 2 compute: the address's place in the packed bank, as the NVN 1 compute offset of the same buffer
            // (uniform buffer u at 0x210 + 16u, storage buffer k at 0x310 + 16k), which is what vk_exec_draw.c's
            // ssbo_slot reads. vk_c0_fill puts the addresses at the packed offsets the shader reads.
            int off = r->handle * 4, ub = (int)nvn2_c0_part(&s->c0, 1), sb = (int)nvn2_c0_part(&s->c0, 2),
                end = (int)nvn2_c0_part(&s->c0, 3);
            if (!(r->flags & GFX_RES_SSBO_GUARDED) && s->has_c0 && r->cbuf_slot == 0 &&
                off >= ub && off < end && (off - ub) % 16 == 0)
                r->handle = (uint16_t)((off < sb ? 0x210 + (off - ub) : 0x310 + (off - sb)) / 4);
        }
        return;
    }
    char buf[32];
    json_str(o, e, "format", buf, sizeof buf);
    const char *sep = json_key(o, e, "separate");
    r->type = (uint16_t)json_int(o, e, "type", 0);
    r->format = (uint8_t)fmt_code(buf);
    r->flags = (uint8_t)json_int(o, e, "flags", 0);
    r->cbuf_slot = (int8_t)json_int(o, e, "cbuf_slot", -1);
    int handle = (int)json_int(o, e, "handle", 0);
    r->handle = (uint16_t)handle;
    r->count = (uint16_t)json_int(o, e, "array", 1);
    r->separate = sep && *sep == 't';
    r->slot = (int16_t)handle_slot(kind, r->cbuf_slot, handle, r->separate);
    if (s->has_c0 && (r->cbuf_slot <= 0 || r->cbuf_slot == 2)) {   // NVN 2 compute: packed-bank handles, 8 bytes each
        int bytes = (handle & 0x3fff) * 4, at = (int)nvn2_c0_part(&s->c0, kind == GFX_RES_IMG ? 4 : 3);
        int n = kind == GFX_RES_IMG ? s->c0.images : s->c0.textures;
        r->slot = (int16_t)(bytes >= at && bytes < at + 8 * n && (bytes - at) % 8 == 0 ? (bytes - at) / 8 : -1);
    }
}

// SPIR-V opcodes and enumerants used below (SPIR-V 1.6 specification, section 3).
enum { OP_ENTRY_POINT = 15, OP_EXECUTION_MODE = 16, OP_TYPE_INT = 21, OP_TYPE_FLOAT = 22, OP_TYPE_VECTOR = 23,
       OP_TYPE_ARRAY = 28, OP_TYPE_STRUCT = 30, OP_TYPE_POINTER = 32, OP_CONSTANT = 43, OP_VARIABLE = 59, OP_DECORATE = 71,
       OP_MEMBER_DECORATE = 72, OP_IMAGE_QUERY_SIZE_LOD = 103, OP_IMAGE_QUERY_SAMPLES = 107,
       DEC_BUILTIN = 11, DEC_LOCATION = 30, DEC_COMPONENT = 31, SC_INPUT = 1, SC_OUTPUT = 3, EM_LOCAL_SIZE = 17 };

// The service emits one ordinary GS main with four execution modes. Validate those against JSON on every disk
// load, including private/by-IID loads which have no original request. This is protocol validation, not spirv-val.
static int geometry_spirv(const GfxShader *s) {
    const uint32_t *w = s->spirv;
    uint32_t entry = 0, modes = 0, capability = 0;
    int gs = s->stage == GFX_STAGE_GS;
    if (s->words < 5) return !gs;
    for (uint64_t i = 5; i < s->words;) {
        uint32_t len = w[i] >> 16, op = w[i] & 0xffff;
        if (!len || len > s->words - i) return 0;
        const uint32_t *a = w + i + 1;
        if (op == 17 && len >= 2) {                      // OpCapability
            if (a[0] == 5251) return 0;                  // GeometryShaderPassthroughNV
            if (a[0] == 2) capability = 1;               // Geometry
        } else if (op == 10 && len >= 2) {               // OpExtension
            static const char pass[] = "SPV_NV_geometry_shader_passthrough";
            if ((len - 1) * 4 >= sizeof pass && !memcmp(a, pass, sizeof pass)) return 0;
        } else if ((op == 71 && len >= 3 && a[1] == 5250) ||
                   (op == 72 && len >= 4 && a[2] == 5250)) return 0;   // PassthroughNV decoration/member decoration
        else if (op == OP_ENTRY_POINT) {
            if (len < 4 || (!gs && a[0] == 3)) return 0;
            if (gs) {
                const char *name = (const char *)(a + 2);
                if (entry || a[0] != 3 || !a[1] || a[1] >= w[3] ||
                    (len - 3) * 4 < 5 || memcmp(name, "main", 5)) return 0;
                entry = a[1];
            }
        } else if (gs && op == OP_EXECUTION_MODE) {
            if (len < 3 || !entry || a[0] != entry) return 0;
            uint32_t bit = 0;
            if (a[1] >= 19 && a[1] <= 23) {
                bit = 1;
                if (len != 3 || a[1] != 18 + s->geometry.input) return 0;
            } else if (a[1] == 0) {                       // Invocations
                bit = 2;
                if (len != 4 || a[2] != s->geometry.invocations) return 0;
            } else if (a[1] == 26) {                      // OutputVertices
                bit = 4;
                if (len != 4 || a[2] != s->geometry.max_output_vertices) return 0;
            } else if (a[1] >= 27 && a[1] <= 29) {
                bit = 8;
                if (len != 3 || a[1] != 26 + s->geometry.output) return 0;
            } else return 0;
            if (modes & bit) return 0;
            modes |= bit;
        }
        i += len;
    }
    return !gs || (entry && capability && modes == 15);
}

// Interface Locations and the compute workgroup size from the module. Ids beyond 2^20 are ignored (Ryujinx modules stay
// far below).
static void reflect_spirv(GfxShader *s) {
    const uint32_t *w = s->spirv;
    uint64_t n = s->words;
    s->local[0] = s->local[1] = s->local[2] = 1;
    if (n < 5) return;
    uint32_t bound = w[3] < (1u << 20) ? w[3] : (1u << 20);
    // per id: location + 1 (0 = none), component flag, scalar/vector description of types, pointee of pointers
    int32_t *loc = calloc(bound, sizeof *loc);
    uint8_t *packed = calloc(bound, 1), *ttype = calloc(bound, 1), *tcomps = calloc(bound, 1);
    uint8_t *width = calloc(bound, 1), *span = calloc(bound, 1), *length = calloc(bound, 1);
    uint8_t *array_element_span = calloc(bound, 1);
    uint32_t *pointee = calloc(bound, sizeof *pointee);
    int portable = s->geometry_source_passthrough;
    uint8_t *posdesc = portable ? calloc(bound, 1) : NULL, *poshas = portable ? calloc(bound, 1) : NULL;
    uint8_t *posvar = portable ? calloc(bound, 1) : NULL;
    uint32_t *posmember = portable ? calloc(bound, sizeof *posmember) : NULL;
    s->geometry_position = 0;
    if (!loc || !packed || !ttype || !tcomps || !width || !span || !length || !array_element_span || !pointee) goto out;
    if (portable && (!posdesc || !poshas || !posvar || !posmember)) goto out;
    for (uint64_t i = 5; i < n;) {
        uint32_t op = w[i] & 0xffff, len = w[i] >> 16;
        if (!len || i + len > n) break;
        const uint32_t *a = w + i + 1;
        uint32_t id = len > 1 ? a[0] : 0;
        if (op >= OP_IMAGE_QUERY_SIZE_LOD && op <= OP_IMAGE_QUERY_SAMPLES) {
            s->queries = 1;
        } else if (op == OP_EXECUTION_MODE && len >= 6 && a[1] == EM_LOCAL_SIZE) {
            s->local[0] = a[2], s->local[1] = a[3], s->local[2] = a[4];
        } else if (op == OP_DECORATE && len >= 4 && id < bound) {
            if (a[1] == DEC_LOCATION) loc[id] = a[2] < 32 ? (int32_t)a[2] + 1 : 0;
            else if (a[1] == DEC_COMPONENT) packed[id] = 1;
            else if (portable && a[1] == DEC_BUILTIN && a[2] == 0) posvar[id] = 1;
            if (portable && a[1] == DEC_LOCATION && a[2] >= 32) s->geometry_position |= 4;
        } else if (portable && op == OP_MEMBER_DECORATE && len >= 5 && id < bound && a[2] == DEC_BUILTIN && a[3] == 0) {
            posmember[id] = !posmember[id] && a[1] < bound - 1 ? a[1] + 1 : UINT32_MAX;
        } else if (op == OP_TYPE_INT && len >= 4 && id < bound) {
            ttype[id] = a[2] ? GFX_TYPE_SINT : GFX_TYPE_UINT, tcomps[id] = 1;
            width[id] = a[1] <= UINT8_MAX ? (uint8_t)a[1] : 0, span[id] = 1;
        } else if (op == OP_TYPE_FLOAT && len >= 3 && id < bound) {
            ttype[id] = GFX_TYPE_FLOAT, tcomps[id] = 1;
            width[id] = a[1] <= UINT8_MAX ? (uint8_t)a[1] : 0, span[id] = 1;
        } else if (op == OP_TYPE_VECTOR && len >= 4 && id < bound && a[1] < bound) {
            ttype[id] = ttype[a[1]], tcomps[id] = (uint8_t)a[2];
            width[id] = width[a[1]], span[id] = span[a[1]] && a[2] >= 2 && a[2] <= 4;
            if (portable && ttype[id] == GFX_TYPE_FLOAT && width[id] == 32 && a[2] == 4) posdesc[id] = 1;
        } else if (portable && op == OP_TYPE_STRUCT && id < bound && posmember[id]) {
            poshas[id] = 1;
            uint32_t member = posmember[id];
            if (member < len - 1 && a[member] < bound && posdesc[a[member]] == 1) posdesc[id] = 2;
        } else if (op == OP_CONSTANT && len >= 4 && a[0] < bound && a[1] < bound) {
            uint32_t type = a[0], value = a[2];
            if (ttype[type] != GFX_TYPE_FLOAT && tcomps[type] == 1 &&
                ((width[type] == 32 && len == 4 && value &&
                  (ttype[type] == GFX_TYPE_UINT || !(value >> 31))) ||
                 (width[type] == 64 && len == 5 && (value || a[3]) &&
                  (ttype[type] == GFX_TYPE_UINT || !(a[3] >> 31)))))
                length[a[1]] = (width[type] == 64 && a[3]) || value > 32 ? 32 : (uint8_t)value;
        } else if (op == OP_TYPE_ARRAY && len >= 4 && id < bound && a[1] < bound) {
            ttype[id] = ttype[a[1]], tcomps[id] = tcomps[a[1]], width[id] = width[a[1]];
            // A scalar/vector array consumes one location per element, including nested arrays (Vulkan Shader
            // Interfaces, Location and Component Assignment). Cap each factor before multiplying: only 32 slots
            // fit our reflection. Unknown lengths and element widths GfxShaderIo cannot describe stay unsupported.
            if (width[id] == 32 && a[2] < bound) {
                array_element_span[id] = span[a[1]];
                uint32_t slots = (uint32_t)span[a[1]] * length[a[2]];
                span[id] = slots > 32 ? 32 : (uint8_t)slots;
            }
            if (portable) {
                poshas[id] = poshas[a[1]];
                if (a[2] < bound && length[a[2]] == 3 && (posdesc[a[1]] == 1 || posdesc[a[1]] == 2))
                    posdesc[id] = (uint8_t)(posdesc[a[1]] * 4);
            }
        } else if (op == OP_TYPE_POINTER && len >= 4 && id < bound) {
            pointee[id] = a[2];
        } else if (op == OP_VARIABLE && len >= 4) {
            uint32_t type = a[0], var = a[1], sc = a[2];
            if (portable && (sc == SC_INPUT || sc == SC_OUTPUT) && var < bound && type < bound) {
                uint32_t t = pointee[type] < bound ? pointee[type] : 0;
                if (posvar[var] || poshas[t]) {
                    unsigned bit = sc == SC_INPUT ? 1 : 2;
                    unsigned expected = posvar[var] ? (sc == SC_INPUT ? 4 : 1) : (sc == SC_INPUT ? 8 : 2);
                    if (posdesc[t] != expected || (s->geometry_position & bit)) s->geometry_position |= 4;
                    else s->geometry_position |= bit;
                }
            }
            if ((sc == SC_INPUT || sc == SC_OUTPUT) && var < bound && type < bound && loc[var] > 0 && loc[var] <= 32) {
                int l = loc[var] - 1;
                uint32_t t = pointee[type] < bound ? pointee[type] : 0;
                GfxShaderIo io = {ttype[t], tcomps[t] ? tcomps[t] : 4, packed[var], width[t]};
                uint32_t slots = span[t];
                if (portable && ((sc == SC_INPUT ? (slots != 3 || array_element_span[t] != 1) :
                                                  (slots != 1 || array_element_span[t] != 0)) ||
                    ((sc == SC_INPUT ? s->in_mask : s->out_mask) >> l & 1))) s->geometry_position |= 4;
                // A GS input's outer fixed array indexes vertices, not Locations. Keep its element span rather
                // than divide the saturated total: inner arrays still consume Locations. Unsupported arrays stay so.
                if (sc == SC_INPUT && s->stage == GFX_STAGE_GS && slots && array_element_span[t])
                    slots = array_element_span[t];
                for (uint32_t j = 0; j < slots && l + j < 32; j++) {
                    if (sc == SC_INPUT) s->in_mask |= 1u << (l + j), s->in[l + j] = io;
                    else s->out_mask |= 1u << (l + j), s->out[l + j] = io;
                }
            }
        }
        i += len;
    }
out:
    free(loc), free(packed), free(ttype), free(tcomps), free(width), free(span), free(length), free(array_element_span), free(pointee);
    free(posdesc), free(poshas), free(posvar), free(posmember);
}

// This ABI field is an exact JSON integer, not a numeric prefix such as 1.5 or 1e1. Missing means legacy version 0.
static int storage_contract_version(const char *js, const char *end) {
    const char *p = json_member(js, end, "storage_candidates_version");
    if (!p) return 0;
    uint32_t version;
    return json_uint(js, end, "storage_candidates_version", &version) && version <= 1 ? (int)version : -1;
}

static int reflect(GfxShader *s, int require_c0) {
    static const char *const kinds[GFX_RES_KINDS] = {"cbufs", "sbufs", "textures", "images"};
    const char *js = s->reflection;
    const char *end = js + strlen(js);
    const char *whole = json_token_end(js, end, 0), *stage = json_member(js, end, "stage");
    if (!whole || json_space(whole, end) != end) return 0;
    s->stage = json_string_is(stage, end, "vs") ? GFX_STAGE_VS : json_string_is(stage, end, "ps") ? GFX_STAGE_FS :
               json_string_is(stage, end, "cs") ? GFX_STAGE_CS : json_string_is(stage, end, "gs") ? GFX_STAGE_GS : -1;
    if (s->stage < 0) return 0;
    if (s->stage == GFX_STAGE_GS) {
        if (!host_gs_sg || !geometry_json(js, end, &s->geometry, s->geometry_skip, &s->geometry_source_passthrough)) return 0;
    } else if (json_member(js, end, "geometry_version") || json_member(js, end, "gs_input") ||
               json_member(js, end, "geometry") || json_member(js, end, "gs_passthrough_skip")) return 0;
    if (!geometry_spirv(s)) return 0;
    // Driver contracts are unique root fields. Extra nested properties are metadata, not alternate layouts.
    const char *c0 = json_member(js, end, "c0"), *roots = json_member(js, end, "c0_roots"),
               *c0_version = json_member(js, end, "c0_version");
    if (c0 == end || roots == end || c0_version == end) return 0;
    if (s->stage == GFX_STAGE_GS && (require_c0 || c0 || roots || c0_version)) return 0;
    if (!c0 && (roots || c0_version)) return 0;
    if (c0) {
        uint32_t version;
        if (*c0 != '[' || !json_uint(js, end, "c0_version", &version) || version != 2 || !roots || *roots != '[') {
            rt_log("gfx_shader: NVN 2 reflection lacks root layout version 2; rebuild the shader translator");
            return 0;   // an old translator must not silently use image counts as root-table sizes
        }
        for (int a = 0; a < 2; a++) {
            char *q = (char *)(a ? roots : c0) + 1;
            uint8_t *dst = a ? s->c0.roots : &s->c0.images;
            int n = a ? NVN2_ROOT_TABLES : 4;
            for (int i = 0; i < n; i++) {
                while (isspace((unsigned char)*q)) q++;
                if (!isdigit((unsigned char)*q)) return 0;
                unsigned long v = strtoul(q, &q, 10);
                if (v > 255) return 0;
                dst[i] = (uint8_t)v;
                while (isspace((unsigned char)*q)) q++;
                if (*q++ != (i + 1 == n ? ']' : ',')) return 0;
            }
        }
        if (!nvn2_c0_valid(&s->c0, NVN2_C0_BYTES)) return 0;
        s->has_c0 = 1;
    }
    if (require_c0 && !s->has_c0) {
        rt_log("gfx_shader: translator omitted the NVN 2 root layout; rebuild the shader translator");
        return 0;
    }
    int storage_version = storage_contract_version(js, end);
    if ((require_c0 && storage_version != GFX_STORAGE_CANDIDATES_VERSION) ||
        (storage_version && (storage_version != GFX_STORAGE_CANDIDATES_VERSION ||
                             !s->has_c0 || s->stage != GFX_STAGE_CS))) {
        rt_log("gfx_shader: incompatible guarded storage contract; rebuild the shader translator");
        return 0;
    }
    for (int k = 0; k < GFX_RES_KINDS; k++) {
        int count = json_objects(js, kinds[k], NULL, s, k);
        s->res[k] = calloc(count ? count : 1, sizeof *s->res[k]);
        json_objects(js, kinds[k], add_res, s, k);
    }
    for (int i = 0; i < s->nres[GFX_RES_SSBO]; i++)
        if ((s->res[GFX_RES_SSBO][i].flags & GFX_RES_SSBO_GUARDED) &&
            storage_version != GFX_STORAGE_CANDIDATES_VERSION) {
            rt_log("gfx_shader: guarded storage resource without its versioned binding contract");
            return 0;
        }
    reflect_spirv(s);
    if (s->geometry_source_passthrough) {
        if (s->geometry_position != 3) return 0;
        uint32_t locations = 0;
        for (unsigned i = 0; i < 32; i++)
            if (!(s->geometry_skip[1 + i / 8] >> ((i % 8) * 4) & 15)) locations |= 1u << i;
        if (s->in_mask != locations || s->out_mask != locations) return 0;
        for (unsigned i = 0; i < 32; i++) if (locations >> i & 1) {
            const GfxShaderIo *a = &s->in[i], *b = &s->out[i];
            if (a->scalar_bits != 32 || b->scalar_bits != 32 || a->comps != 4 || b->comps != 4 ||
                a->packed || b->packed || a->type > GFX_TYPE_UINT || a->type != b->type) return 0;
        }
    }
    return 1;
}

// ---- use masks (see the cache key at the top)

// The slots of the int array `"name": [...]` below 32 as a mask.
static uint32_t json_slot_mask(const char *js, const char *name) {
    const char *end = js + strlen(js), *p = json_key(js, end, name);
    uint32_t m = 0;
    if (!p || *p != '[') return 0;
    for (p++; p < end && *p != ']';) {
        char *q;
        long v = strtol(p, &q, 10);
        if (q == p) {
            p++;
            continue;
        }
        if (v >= 0 && v < 32) m |= 1u << v;
        p = q;
    }
    return m;
}

static UseMask use_of(const GfxShader *s) {
    UseMask m = {json_slot_mask(s->reflection, "tex_queried") | json_slot_mask(s->reflection, "img_queried"), 0, 0};
    if (s->stage == GFX_STAGE_VS) m.attrs = s->in_mask;
    else if (s->stage == GFX_STAGE_FS) m.fouts = s->out_mask & 0xff;
    return m;
}

// <sha256("TKSU", translator identity, code hash)>.use: masks are per translator.
static void use_name(const uint8_t h[32], uint8_t name[32]) {
    uint8_t buf[4 + 32 + 32];
    memcpy(buf, "TKSU", 4), memcpy(buf + 4, xlate_id, 32), memcpy(buf + 36, h, 32);
    rt_sha256(buf, sizeof buf, name);
}

static void use_path_of(const uint8_t name[32], char *p) {
    char hex[65];
    key_hex(name, hex);
    snprintf(p, PATH_CAP + 80, "%s/%s.use", cache_dir, hex);
}

static void use_path(const uint8_t h[32], char *p) {
    uint8_t name[32];
    use_name(h, name);
    use_path_of(name, p);
}

// Every .use file of the cache, read by a background thread when the paths are set (use_preload), by file name: a
// lookup on the render thread then opens no file. Opening one took 0.1 ms alone but 11-40 ms in play, behind the
// translator's and the pipeline cache's writes and flushes on the same volume, and each new shader of a draw opened one.
// The table is complete and read-only once use_files_ready is 1; masks found later are in use_buckets.
#define USE_FILE_BUCKETS 65536
typedef struct UseFile { struct UseFile *next; uint8_t name[32]; UseMask m; } UseFile;
static UseFile *use_files[USE_FILE_BUCKETS];
static volatile int32_t use_files_ready;

static UseFile **use_file_slot(const uint8_t name[32]) {
    UseFile **e = &use_files[(name[0] | name[1] << 8) % USE_FILE_BUCKETS];
    while (*e && memcmp((*e)->name, name, 32)) e = &(*e)->next;
    return e;
}

static int hex_byte(const char *c) {
    int v = 0;
    for (int i = 0; i < 2; i++) {
        int d = isdigit((unsigned char)c[i]) ? c[i] - '0' : c[i] >= 'a' && c[i] <= 'f' ? c[i] - 'a' + 10 : -1;
        if (d < 0) return -1;
        v = v << 4 | d;
    }
    return v;
}

typedef struct { int n, bad; } UsePreload;

// One <64 hex digits>.use file of the cache directory into the table.
static int use_preload_file(const char *name, void *ctx) {
    UsePreload *st = ctx;
    char p[PATH_CAP + 80];
    UseFile e = {0};
    int ok = strlen(name) == 68;
    for (int i = 0; ok && i < 32; i++) {
        int v = hex_byte(name + 2 * i);
        ok = v >= 0, e.name[i] = (uint8_t)v;
    }
    uint64_t len = 0;
    uint32_t *u = NULL;
    if (ok) {
        snprintf(p, sizeof p, "%s/%s", cache_dir, name);
        u = (uint32_t *)read_file(p, &len);
        ok = u && len == 20 && u[0] == USE_MAGIC && u[1] == USE_VERSION;
    }
    UseFile **slot = ok ? use_file_slot(e.name) : NULL, *x;
    if (slot && !*slot && (x = malloc(sizeof *x))) {
        e.m.slots = u[2], e.m.attrs = u[3], e.m.fouts = u[4];
        *x = e, *slot = x, st->n++;
    } else if (!ok) {
        st->bad++;
    }
    free(u);
    return 1;
}

static void use_preload(void *arg) {
    (void)arg;
    plat_thread_priority(PLAT_PRIO_BELOW_NORMAL);
    uint64_t t0 = plat_now_ns();
    int n = 0, bad = 0;
    for (uint32_t i = 0; i < pack_n; i++) {   // the packed masks; the loose files below add the masks found since
        uint32_t u[5];
        UseFile **slot, *x;
        if (pack_ix[i].kind != PACK_USE) continue;
        if (pack_ix[i].size != sizeof u || !pack_read_at(pack_ix[i].offset, u, sizeof u) || u[0] != USE_MAGIC ||
            u[1] != USE_VERSION) {
            bad++;
            continue;
        }
        if (!*(slot = use_file_slot(pack_ix[i].name)) && (x = malloc(sizeof *x))) {
            memcpy(x->name, pack_ix[i].name, 32);
            x->next = NULL, x->m.slots = u[2], x->m.attrs = u[3], x->m.fouts = u[4];
            *slot = x, n++;
        }
    }
    UsePreload st = {0};
    plat_file_list(cache_dir, ".use", use_preload_file, &st);
    n += st.n, bad += st.bad;
    plat_xchg32(&use_files_ready, 1);
    rt_log("gfx_shader: %d use masks read in %.0f ms on a background thread (%d unreadable)", n,
           (plat_now_ns() - t0) / 1e6, bad);
    return;
}

static void use_preload_start(void) {
    if (!cache_dir[0]) return;
    plat_thread_spawn(use_preload, NULL, "use preload", 0);
}

static UseEnt **use_slot(const uint8_t h[32]) {         // caller holds cache_lock
    UseEnt **e = &use_buckets[(h[0] | h[1] << 8) % BUCKETS];
    while (*e && memcmp((*e)->code_hash, h, 32)) e = &(*e)->next;
    return e;
}

// Sets or adds the entry for h. Caller holds cache_lock exclusively.
static void use_put(const uint8_t h[32], int known, const UseMask *m) {
    UseEnt **e = use_slot(h);
    if (!*e && !(*e = calloc(1, sizeof **e))) return;
    memcpy((*e)->code_hash, h, 32);
    if (known) (*e)->known = 1, (*e)->m = *m;
}

// 1 with *m when the use mask of h is known (memory, then <hash>.use; a disk miss is remembered).
static int use_find(const uint8_t h[32], UseMask *m) {
    plat_mutex_lock_shared(&cache_lock);
    UseEnt *e = *use_slot(h);
    int seen = e != NULL, known = e && e->known;
    if (known) *m = e->m;
    plat_mutex_unlock_shared(&cache_lock);
    if (seen) return known;
    uint8_t name[32];
    use_name(h, name);
    if (plat_cas32(&use_files_ready, 0, 0)) {   // complete: a name not in it has no file
        UseFile *u = *use_file_slot(name);
        if ((known = u != NULL)) *m = u->m;
    } else {
        char p[PATH_CAP + 80];
        use_path_of(name, p);
        uint64_t n = 0;
        uint32_t *f = (uint32_t *)pack_read(PACK_USE, name, &n);
        if (!f) f = (uint32_t *)read_file(p, &n);
        known = f && n == 20 && f[0] == USE_MAGIC && f[1] == USE_VERSION;
        if (known) m->slots = f[2], m->attrs = f[3], m->fouts = f[4];
        free(f);
    }
    plat_mutex_lock(&cache_lock);
    use_put(h, known, m);
    plat_mutex_unlock(&cache_lock);
    return known;
}

static void use_note(const uint8_t h[32], const UseMask *m) {   // in memory, for this run
    plat_mutex_lock(&cache_lock);
    use_put(h, 1, m);
    plat_mutex_unlock(&cache_lock);
}

static void use_store(const uint8_t h[32], const UseMask *m, int sync) {
    char p[PATH_CAP + 80];
    use_path(h, p);
    uint32_t f[5] = {USE_MAGIC, USE_VERSION, m->slots, m->attrs, m->fouts};
    if (sync) plat_file_write_atomic(p, f, sizeof f);
    else write_file(p, f, sizeof f);
}

static void put_u32(uint8_t **p, uint32_t v) { memcpy(*p, &v, 4), *p += 4; }

// Fixed-layout answers for hashing; returns the byte count (at most 256).
static size_t pack_answers(uint8_t *o, const GfxShaderAnswers *a) {
    uint8_t *p = o;
    GfxShaderAnswers zero = {0};
    if (!a) a = &zero;
    memcpy(p, a->tex_type, 32), p += 32;
    memcpy(p, a->img_type, 32), p += 32;
    memcpy(p, a->img_format, 32), p += 32;
    memcpy(p, a->attr_type, 32), p += 32;
    memcpy(p, a->frag_out_type, 8), p += 8;
    for (int i = 0; i < 3; i++) *p++ = (uint8_t)a->local[i], *p++ = (uint8_t)(a->local[i] >> 8);
    put_u32(&p, a->shared_bytes);
    *p++ = a->depth_minus_w;
    return (size_t)(p - o);
}

static void unpack_answers(const uint8_t *p, GfxShaderAnswers *a);

// Versioned GS storage/record codec. Hashing deliberately retains the exact legacy 147-byte sequence.
static size_t pack_geometry_answers(uint8_t *o, const GfxShaderAnswers *a) {
    size_t n = pack_answers(o, a);
    o[n++] = a ? a->geometry_input : 0;
    return n;
}

static void unpack_geometry_answers(const uint8_t *p, GfxShaderAnswers *a) {
    unpack_answers(p, a);
    a->geometry_input = p[ANSWERS_PACKED];
}

// The original .in format stores a 152-byte little-endian C ABI: two padding bytes before shared_bytes and three
// after depth_minus_w. Name neither padding as a new answer nor depend on the current struct's sizeof/offsets.
static void pack_legacy_input_answers(uint8_t out[LEGACY_ANS_SIZE], const GfxShaderAnswers *a) {
    uint8_t packed[ANSWERS_PACKED];
    pack_answers(packed, a);
    memset(out, 0, LEGACY_ANS_SIZE);
    memcpy(out, packed, 142), memcpy(out + 144, packed + 142, 4), out[148] = packed[146];
}

static void unpack_legacy_input_answers(const uint8_t in[LEGACY_ANS_SIZE], GfxShaderAnswers *a) {
    uint8_t packed[ANSWERS_PACKED];
    memcpy(packed, in, 142), memcpy(packed + 142, in + 144, 4), packed[146] = in[148];
    unpack_answers(packed, a);
}

static int build_code_hash(int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size,
                           const uint8_t *c1, uint32_t c1_len, uint8_t geometry_input, uint8_t hash[32]) {
    if ((stage == GFX_STAGE_GS && (!geometry_input || geometry_input >= COUNT(geometry_names))) ||
        (stage != GFX_STAGE_GS && geometry_input)) return 0;
    size_t total = 4 + CONTROL_SIZE + 8 + (size_t)code_size + 4 + c1_len + (stage == GFX_STAGE_GS ? 12 : 0);
    uint8_t *buf = malloc(total), *p = buf;
    if (!buf) return 0;
    put_u32(&p, (uint32_t)stage);
    memcpy(p, control, CONTROL_SIZE), p += CONTROL_SIZE;
    memcpy(p, &code_size, 8), p += 8;
    memcpy(p, code, (size_t)code_size), p += code_size;
    put_u32(&p, c1_len);
    if (c1_len) memcpy(p, c1, c1_len);
    p += c1_len;
    if (stage == GFX_STAGE_GS) {
        memcpy(p, "TKGS", 4), p += 4;
        int metadata = nvn_geometry_control_get(control, CONTROL_SIZE, code, code_size, NULL);
        if (metadata < 0) return free(buf), 0;
        put_u32(&p, metadata ? GFX_GEOMETRY_PASSTHROUGH_VERSION : GFX_GEOMETRY_VERSION), put_u32(&p, geometry_input);
    }
    rt_sha256(buf, total, hash);
    free(buf);
    return 1;
}

// The answers with everything outside the mask zeroed; the translator ignores depth_minus_w (Program.cs).
static void mask_answers(const GfxShaderAnswers *a, const UseMask *m, GfxShaderAnswers *o) {
    memset(o, 0, sizeof *o);
    if (!a) return;
    for (int i = 0; i < 32; i++) {
        if (m->slots >> i & 1) o->tex_type[i] = a->tex_type[i], o->img_type[i] = a->img_type[i], o->img_format[i] = a->img_format[i];
        if (m->attrs >> i & 1) o->attr_type[i] = a->attr_type[i];
    }
    for (int i = 0; i < 8; i++)
        if (m->fouts >> i & 1) o->frag_out_type[i] = a->frag_out_type[i];
    memcpy(o->local, a->local, sizeof o->local);
    o->shared_bytes = a->shared_bytes;
}

// The cache key of an input id under the current translator.
static void key_of_input(const uint8_t iid[32], uint8_t key[32]) {
    uint8_t buf[8 + 32 + 32], *p = buf;
    memcpy(p, "TKSK", 4), p += 4;
    put_u32(&p, KEY_VERSION);
    memcpy(p, xlate_id, 32), p += 32;
    memcpy(p, iid, 32), p += 32;
    rt_sha256(buf, (size_t)(p - buf), key);
}

// The input id and cache key (m given), or the provisional key (m NULL: full answers; iid untouched).
static void build_key(const uint8_t code_hash[32], const GfxShaderAnswers *a, const UseMask *m, uint8_t key[32],
                      uint8_t iid[32]) {
    GfxShaderAnswers masked;
    uint8_t buf[8 + 32 + 32 + 256], *p = buf;
    if (m) {
        memcpy(p, "TKSI", 4), p += 4;
        put_u32(&p, IN_VERSION);
        memcpy(p, code_hash, 32), p += 32;
        mask_answers(a, m, &masked);
        p += pack_answers(p, &masked);
        rt_sha256(buf, (size_t)(p - buf), iid);
        key_of_input(iid, key);
        return;
    }
    memcpy(p, "TKSP", 4), p += 4;
    put_u32(&p, KEY_VERSION);
    memcpy(p, xlate_id, 32), p += 32;
    memcpy(p, code_hash, 32), p += 32;
    p += pack_answers(p, a);
    rt_sha256(buf, (size_t)(p - buf), key);
}

static size_t build_request(char *o0, const char *hex, const char *stage, const char *code_path, const uint8_t *c1,
                            uint32_t c1_len, const GfxShaderAnswers *a, const uint8_t *control) {
    char *o = o0;
    o += sprintf(o, "{\"job\":{\"key\":\"");
    json_esc(&o, hex);
    o += sprintf(o, "\",\"stage\":\"%s\",\"debug\":false,\"code\":\"", stage);
    json_esc(&o, code_path);
    o += sprintf(o, "\",\"c1\":\"");
    for (uint32_t i = 0; i < c1_len; i++) o += sprintf(o, "%02x", c1[i]);
    o += sprintf(o, "\"");
    // Host-only lowering metadata, not an NVN opcode/SDK control field. The
    // full control block enters shader identity and survives async/cache copies.
    // Only actual private-bank code opts in; regular Maxwell jobs stay gated.
    if (!memcmp(control + 0x850, "HIR1", 4)) o += sprintf(o, ",\"hwaoi_ir_banks\":1");
    if (!strcmp(stage, "gs")) {
        uint32_t skip[8];
        // req_init already validated the envelope/code. Decode the canonical payload here without guest code.
        int pass = !memcmp(control + NVN_GEOMETRY_CONTROL_OFFSET, "TKGSMETA", 8);
        o += sprintf(o, ",\"geometry_version\":%u,\"gs_input\":\"%s\"",
                     pass ? GFX_GEOMETRY_PASSTHROUGH_VERSION : GFX_GEOMETRY_VERSION, geometry_names[a->geometry_input]);
        if (pass) {
            o += sprintf(o, ",\"gs_passthrough_skip\":[");
            for (unsigned i = 0; i < 8; i++) {
                skip[i] = nvn_geometry_control_u32(control + NVN_GEOMETRY_CONTROL_OFFSET + 24 + 4 * i);
                o += sprintf(o, "%s%u", i ? "," : "", skip[i]);
            }
            o += sprintf(o, "]");
        }
    }
    if (a) {
        const char *sep = "";
        o += sprintf(o, ",\"tex\":{");
        for (int i = 0; i < 32; i++)
            if (a->tex_type[i] && a->tex_type[i] < COUNT(tex_names)) o += sprintf(o, "%s\"%d\":\"%s\"", sep, i, tex_names[a->tex_type[i]]), sep = ",";
        sep = "";
        o += sprintf(o, "},\"img\":{");
        for (int i = 0; i < 32; i++)
            if (a->img_type[i] && a->img_type[i] < COUNT(tex_names)) {
                const char *f = a->img_format[i] && a->img_format[i] < COUNT(fmt_names) ? fmt_names[a->img_format[i]] : "R8G8B8A8Unorm";
                o += sprintf(o, "%s\"%d\":{\"type\":\"%s\",\"fmt\":\"%s\"}", sep, i, tex_names[a->img_type[i]], f), sep = ",";
            }
        sep = "";
        o += sprintf(o, "},\"attr\":{");
        for (int i = 0; i < 32; i++)
            if (a->attr_type[i]) o += sprintf(o, "%s\"%d\":\"%s\"", sep, i, attr_name(a->attr_type[i])), sep = ",";
        sep = "";
        o += sprintf(o, "},\"fout\":{");
        for (int i = 0; i < 8; i++)
            if (a->frag_out_type[i]) o += sprintf(o, "%s\"%d\":\"%s\"", sep, i, attr_name(a->frag_out_type[i])), sep = ",";
        o += sprintf(o, "},\"shared\":%u", a->shared_bytes > nvn2_shared(control) ? a->shared_bytes : nvn2_shared(control));
    }
    if (!a && nvn2_shared(control)) o += sprintf(o, ",\"shared\":%u", nvn2_shared(control));
    if (!strcmp(stage, "cs")) {
        uint32_t l[3] = {1, 1, 1};
        if (a && (a->local[0] | a->local[1] | a->local[2])) l[0] = a->local[0], l[1] = a->local[1], l[2] = a->local[2];
        else memcpy(l, control + 0x748, 12);
        o += sprintf(o, ",\"local\":[%u,%u,%u]", l[0], l[1], l[2]);
        const uint8_t *lay = control + NVN2_C0_LAYOUT;
        if (!memcmp(lay, "DKC1", 4)) {
            o += sprintf(o, ",\"storage_candidates_version\":%u,\"c0\":[%u,%u,%u,%u],\"c0_version\":2,\"c0_roots\":[",
                         GFX_STORAGE_CANDIDATES_VERSION, lay[4], lay[5], lay[6], lay[7]);
            for (int i = 0; i < NVN2_ROOT_TABLES; i++) o += sprintf(o, "%s%u", i ? "," : "", lay[12 + i]);
            o += sprintf(o, "]");
        }
    }
    /* Control byte +0x718 of a fragment shader: early fragment tests (the NVN driver's early-Z-force, MacNativeGames
       ae8f4f4). Without it a shader that stores to memory is depth-tested late, and the G-buffer draws' EQUAL test
       after the depth prepass fails along contour lines. Already part of the code hash (the whole control section). */
    if (!strcmp(stage, "ps") && (control[0x718] & 1)) o += sprintf(o, ",\"early_fragment_tests\":true");
    int si = !strcmp(stage, "vs") ? 0 : !strcmp(stage, "cs") ? 2 : 1;   // legacy gfx_shader_set_host answers
    uint32_t subgroup = !strcmp(stage, "gs") ? host_gs_sg : host_sg[si];
    if (!host_f64) o += sprintf(o, ",\"softfloat64\":true");
    if (host_sbuf) o += sprintf(o, ",\"sbuf_align\":%u", host_sbuf);
    if (subgroup != 32) o += sprintf(o, ",\"subgroup\":%u", subgroup);
    if (host_gather) o += sprintf(o, ",\"gather_bias\":%u", host_gather);
    if (host_demote) o += sprintf(o, ",\"demote\":true");
    o += sprintf(o, "},\"out\":\"");
    json_esc(&o, cache_dir);
    o += sprintf(o, "\"}");
    return (size_t)(o - o0);
}

// ---- public

// Raw line exchange for the probe: one line to the service, its reply in `reply`. Starts the service if needed.
int gfx_shader_raw_request(const char *line, char *reply, size_t reply_size) {
    int away = kern_core_away();
    Svc *v = svc_get(0);
    int ok = v && child_exchange(v, line, NULL, answer_ms, reply, reply_size);
    if (v && !ok) child_lost(v);
    if (v) svc_put(v);
    kern_core_back(&away);
    return ok;
}

uint64_t gfx_shader_failures(void) { return (uint64_t)n_failures; }
uint64_t gfx_shader_requests(void) { return (uint64_t)n_requests; }   // lines sent to the service
uint64_t gfx_shader_cache_hits(void) { return (uint64_t)n_hits; }     // gets answered from memory or disk

static void alt_drop(void);

// Drops the memory cache (the probe uses it to prove the disk cache). Pointers handed out before are invalid.
void gfx_shader_drop_memory(void) {
    gfx_shader_files_flush(60000);                         // what memory holds must be on the disk
    alt_drop();
    plat_mutex_lock(&cache_lock);
    cache_gen++;   // a SPIR-V trim pass holding entries from before this gives them up
    for (int i = 0; i < BUCKETS; i++) {
        for (GfxShader *s = buckets[i], *n; s; s = n) {
            n = s->next;
            shader_free(s);
        }
        buckets[i] = NULL;
        n_keys = 0;
        for (UseEnt *e = use_buckets[i], *n; e; e = n) n = e->next, free(e);
        use_buckets[i] = NULL;
    }
    // the preloaded .use table misses the masks this run wrote, which only use_buckets held: back to the disk
    plat_xchg32(&use_files_ready, 0);
    for (int i = 0; i < USE_FILE_BUCKETS; i++) {
        for (UseFile *e = use_files[i], *n; e; e = n) n = e->next, free(e);
        use_files[i] = NULL;
    }
    plat_mutex_unlock(&cache_lock);
}

static const GfxShader *fail(const char *why, const char *hex) {
    plat_inc64(&n_failures);
    rt_log("gfx_shader: translation failed (%s): %s", hex ? hex : "-", why);
    return NULL;
}

// A validated request: the program's code length, its c1 constants and the cache key. 0 (failure counted) when invalid.
typedef struct {
    const char *stage_name;
    int stage;
    uint8_t geometry_input;
    GfxShaderGeometry geometry;
    uint32_t geometry_skip[8];
    int geometry_source_passthrough;
    uint32_t length, c1_len;
    const uint8_t *c1;
    uint8_t code_hash[32];
    uint8_t key[32];                                       // cache key, or the provisional one with final 0
    uint8_t iid[32];                                       // input id with final 1
    int final, require_c0;                                 // DKC1 inputs must have versioned NVN 2 reflection
} Req;

// NVN 2 programs (Donkey Kong Bananza): control magic 0x98761234, version 0xC9 at +4, control size at +0x30, code
// size at +0x38 (docs/bananza-shaders.md).
int gfx_shader_is_nvn2(const uint8_t *control) {
    if (!control) return 0;
    uint32_t magic, version;
    memcpy(&magic, control, 4), memcpy(&version, control + 4, 4);
    return magic == 0x98761234u && version == 0xC9u;
}

// With DKB_SHADER_DUMP=<folder>, gfx_shader_nvn2_dump writes each distinct NVN 2 stage there as <fnv>.ctl (control,
// size at +0x30) and <fnv>.bin (code, size at +0x38), the hash taken over both; nvn_api_obj.c calls it for every
// program the game makes. The files are game data and stay out of the repository.
// An NVN 2 stage's control size and code size (the code with its inline constants, c[0x1]); 0 when implausible.
int gfx_shader_nvn2_sizes(const uint8_t *control, uint32_t *ctl_size, uint32_t *len) {
    if (!control || !ctl_size || !len) return 0;
    uint32_t c1_at, c1_end;
    memcpy(ctl_size, control + 0x30, 4), memcpy(len, control + 0x38, 4);
    memcpy(&c1_at, control + 0x40, 4), memcpy(&c1_end, control + 0x44, 4);
    // Some stages leave the control size at 0 (182 in Bananza's first 3D scene, its final composite among them);
    // 0xd8 is the size of all but two of the 4820 others.
    if (!*ctl_size) *ctl_size = 0xd8;
    if (*ctl_size < 0x48 || *ctl_size > 0x10000 || *len < 4 || *len > 0x400000) return 0;
    if (c1_end < c1_at || c1_end - c1_at > 0x10000) return 0;
    if (c1_end > *len) {
        if (c1_end - *len > 0x10000 || c1_end > 0x400000) return 0;
        *len = c1_end;
    }
    return 1;
}

// FNV-1a over an NVN 2 stage's control and code: the DKB_SHADER_DUMP file name. 0 when it is not one.
uint64_t gfx_shader_nvn2_hash(const uint8_t *control, const uint8_t *code) {
    uint32_t ctl_size, len;
    if (!control || !code || !gfx_shader_is_nvn2(control) || !gfx_shader_nvn2_sizes(control, &ctl_size, &len)) return 0;
    uint64_t h = 0xcbf29ce484222325ull;
    for (uint32_t i = 0; i < ctl_size; i++) h = (h ^ control[i]) * 0x100000001b3ull;
    for (uint32_t i = 0; i < len; i++) h = (h ^ code[i]) * 0x100000001b3ull;
    return h;
}

static int nvn2_dump_to(const char *dir, const uint8_t *control, const uint8_t *code) {
    uint32_t ctl_size, len;
    uint64_t h = dir && *dir ? gfx_shader_nvn2_hash(control, code) : 0;
    if (!h || !gfx_shader_nvn2_sizes(control, &ctl_size, &len)) return 0;
    static PlatMutex dump_lock = PLAT_MUTEX_INIT;
    char path[1024];
    plat_mutex_lock(&dump_lock);
    mkdir_p(dir);   // a missing folder would otherwise make every fopen below fail without a word
    int ok = 1;
    for (int part = 0; part < 2; part++) {
        int n = snprintf(path, sizeof path, "%s/%016llx.%s", dir, (unsigned long long)h, part ? "bin" : "ctl");
        if (n < 0 || (size_t)n >= sizeof path) { ok = 0; break; }
        FILE *f = fopen(path, "rb");
        if (f) { fclose(f); continue; }
        if (!plat_file_write_atomic(path, part ? code : control, part ? len : ctl_size)) ok = 0;
    }
    plat_mutex_unlock(&dump_lock);
    return ok;
}

void gfx_shader_nvn2_dump(const uint8_t *control, const uint8_t *code) {
    nvn2_dump_to(getenv("DKB_SHADER_DUMP"), control, code);
}

void gfx_shader_nvn2_dump_failure(const uint8_t *control, const uint8_t *code) {
    const char *root = getenv("DKB_SHADER_FAILURE_DUMP");
    if (!root || !*root) return;
    char dir[1024];
    int n = snprintf(dir, sizeof dir, "%s/nvn2-native", root);
    if (n < 0 || (size_t)n >= sizeof dir) return;
    if (nvn2_dump_to(dir, control, code))
        rt_log("nvn2: saved native lowering failure %016llx in %s (game data: keep local)",
               (unsigned long long)gfx_shader_nvn2_hash(control, code), dir);
    else rt_log("nvn2: could not save native lowering failure in %s", dir);
}

static int req_init(Req *r, int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size, const uint8_t *c1,
                    const GfxShaderAnswers *a) {
    memset(r, 0, sizeof *r);
    if (!control) return fail("missing control section", NULL), 0;
    // Reading an NVN 2 control block at the NVN 1 offsets (+0x700, +0x704) runs off its end and yields a bogus code
    // length, which once crashed the Vulkan path.
    if (control && gfx_shader_is_nvn2(control)) return fail("NVN 2 program (Ampere code): no translator yet", NULL), 0;
    if (control && stage == GFX_STAGE_CS && !memcmp(control + NVN2_C0_LAYOUT, "DKC0", 4))
        return fail("old NVN 2 compute control: regenerate shader inputs with root layout version 2", NULL), 0;
    r->require_c0 = stage == GFX_STAGE_CS && !memcmp(control + NVN2_C0_LAYOUT, "DKC1", 4);
    r->stage = stage;
    r->geometry_input = a ? a->geometry_input : 0;
    r->stage_name = stage == GFX_STAGE_VS ? "vs" : stage == GFX_STAGE_FS ? "ps" : stage == GFX_STAGE_CS ? "cs" :
                    stage == GFX_STAGE_GS ? "gs" : NULL;
    if (!r->stage_name) return fail("stage is not translated", NULL), 0;
    uint32_t c1_off;
    memcpy(&c1_off, control + 0x700, 4), memcpy(&r->length, control + 0x704, 4);
    uint64_t skip = stage == GFX_STAGE_CS ? 0 : CODE_SKIP;
    if (!code || r->length > code_size || c1_off > r->length || skip >= r->length) return fail("bad control section", NULL), 0;
    if (stage == GFX_STAGE_GS) {
        uint32_t sph[5];
        if (!host_gs_sg) return fail("geometry host answers are not initialized", NULL), 0;
        if (!r->geometry_input || r->geometry_input >= COUNT(geometry_names) ||
            c1_off < CODE_SKIP + 0x60 || (c1_off - CODE_SKIP) % 8 || (r->length - CODE_SKIP) % 8)
            return fail("incomplete geometry request", NULL), 0;
        memcpy(sph, code + CODE_SKIP, sizeof sph);
        uint32_t output = sph[3] >> 24 & 15;
        if ((sph[0] >> 10 & 15) != 4 || !(sph[2] >> 24) || !(sph[4] & 0xfff) ||
            (output != 1 && output != 6 && output != 7)) return fail("unsupported geometry SPH", NULL), 0;
        int metadata = nvn_geometry_control_get(control, CONTROL_SIZE, code, r->length, r->geometry_skip);
        int pass = (sph[0] & (1u << 24)) != 0;
        if (metadata < 0 || pass != metadata || (pass && r->geometry_input != GFX_GEOMETRY_TRIANGLES))
            return fail("unsupported geometry source metadata", NULL), 0;
        if (!memcmp(control + NVN2_C0_LAYOUT, "DKC1", 4) || !memcmp(control + NVN2_C0_LAYOUT, "DKC0", 4))
            return fail("compute root layout supplied for geometry", NULL), 0;
        r->geometry = (GfxShaderGeometry){.version = GFX_GEOMETRY_VERSION, .input = r->geometry_input,
            .input_vertices = geometry_vertices[r->geometry_input], .output = output == 1 ? 1 : output == 6 ? 2 : 3,
            .invocations = sph[2] >> 24, .max_output_vertices = sph[4] & 0xfff};
        if (pass) {
            r->geometry.version = GFX_GEOMETRY_PASSTHROUGH_VERSION;
            r->geometry.max_output_vertices = 3;
            r->geometry_source_passthrough = 1;
        }
    } else if (r->geometry_input || !memcmp(control + NVN_GEOMETRY_CONTROL_OFFSET, "TKGSMETA", 8))
        return fail("geometry input supplied for another stage", NULL), 0;
    r->c1_len = r->length - c1_off;
    r->c1 = c1 ? c1 : code + c1_off;
    if (!build_code_hash(stage, control, code, r->length, r->c1, r->c1_len, r->geometry_input, r->code_hash))
        return fail("out of memory", NULL), 0;
    paths();
    UseMask m;
    r->final = use_find(r->code_hash, &m);
    build_key(r->code_hash, a, r->final ? &m : NULL, r->key, r->iid);
    return 1;
}

static int shader_matches_request(const GfxShader *s, const Req *r) {
    return s->stage == r->stage && (r->stage != GFX_STAGE_GS ||
        (!memcmp(&s->geometry, &r->geometry, sizeof r->geometry) &&
         s->geometry_source_passthrough == r->geometry_source_passthrough &&
         !memcmp(s->geometry_skip, r->geometry_skip, sizeof r->geometry_skip)));
}

static GfxShader *request_disk_load(const Req *r, const uint8_t key[32], const uint8_t *iid) {
    for (int packed = pack_n ? 1 : 0; packed >= 0; packed--) {
        GfxShader *s = disk_load_from(key, iid, packed, r->require_c0);
        if (!s) continue;
        if (shader_matches_request(s, r)) return s;
        shader_free(s);
    }
    return NULL;
}

static const GfxShader *translate(const Req *r, int stage, const uint8_t *control, const uint8_t *code,
                                  const GfxShaderAnswers *a);

static void ans_note(const Req *r, int stage, const uint8_t *control, const uint8_t *code, const GfxShaderAnswers *a,
                     const GfxShader *s);
static const GfxShader *get_async_one(Req r, int stage, const uint8_t *control, const uint8_t *code,
                                      const GfxShaderAnswers *a, int *pending);

enum { SH_NEW, SH_MISSING, SH_DUE };
static int lost_state(const uint8_t key[32]);
static int failed_now(const uint8_t key[32], int *again);
static void note_lost(const uint8_t key[32]);
static void drop_prefetched(const uint8_t code_hash[32]);
static void alt_put(const uint8_t h[32], const GfxShaderAnswers *a, const GfxShader *sh);
static const GfxShader *alt_get(const Req *r, const GfxShaderAnswers *a);
static void alt_miss_note(const Req *r, const GfxShaderAnswers *a);
static _Thread_local int t_alt_hit;                        // this request was answered from a prepared alternate, made
static _Thread_local GfxShaderAnswers t_alt_have;          // with these answers

// Records a request a shader answered (ans_note).
static void get_note(const Req *r, int stage, const uint8_t *control, const uint8_t *code, const GfxShaderAnswers *a,
                     const GfxShader *s) {
    if (s) ans_note(r, stage, control, code, t_alt_hit ? &t_alt_have : a, s);
}

// The synchronous path (compute dispatches, awaited stages) remembers failures as the background one does
// (X.waits): a shader that does not translate is not sent to the translator again on every dispatch or draw. One that is
// worth another try gets it in the background: the picture has waited for it once.
static const GfxShader *get_one(const Req *r, int stage, const uint8_t *control, const uint8_t *code,
                                const GfxShaderAnswers *a) {
    GfxShader *s = mem_find(r->key);
    if (s) return shader_matches_request(s, r) ? (plat_inc64(&n_hits), s) : fail("cached stage contract differs from request", NULL);
    int lost = lost_state(r->key), pending;
    if (lost == SH_MISSING) return NULL;
    if (lost == SH_DUE && a && !t_background) return get_async_one(*r, stage, control, code, a, &pending);
    paths();
    if (!cache_dir[0]) return fail("no cache directory", NULL);
    if (r->final && (s = request_disk_load(r, r->key, r->iid))) return plat_inc64(&n_hits), mem_insert(s);
    const GfxShader *same = alt_get(r, a);
    if (same) return plat_inc64(&n_hits), same;
    if (stage == GFX_STAGE_CS && !t_background) alt_miss_note(r, a);
    drop_prefetched(r->code_hash);                         // this translation replaces it
    const GfxShader *t = translate(r, stage, control, code, a);
    if (t && a && !t_alt_hit) alt_put(r->code_hash, a, t);
    return t;
}

const GfxShader *gfx_shader_get(int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size,
                                const uint8_t *c1, const GfxShaderAnswers *a) {
    Req r;
    if (!req_init(&r, stage, control, code, code_size, c1, a)) return NULL;
    uint64_t t0 = t_background ? 0 : perf_begin();
    t_alt_hit = 0;
    const GfxShader *s = get_one(&r, stage, control, code, a);
    if (t0) wait_note(stage, stage == GFX_STAGE_CS ? "dispatch" : "synchronous", t0);
    get_note(&r, stage, control, code, a, s);
    return s;
}

// ---- stored inputs (<cache>/in/<input id>.in, see the top)

typedef struct {
    uint32_t magic, version, stage, length, c1_len, answers_size;
} InHeader;                                                // then GfxShaderAnswers, control, code[length], c1[c1_len]

typedef struct {
    uint8_t *buf;                                          // the file; the pointers below point into it
    int stage;
    uint32_t length, c1_len;
    const uint8_t *control, *code, *c1;
    GfxShaderAnswers a;
} Inputs;

static void in_path(const uint8_t iid[32], char *p) {
    char hex[65];
    key_hex(iid, hex);
    snprintf(p, PATH_CAP + 80, "%s/in/%s.in", cache_dir, hex);
}

// Stores the inputs of a translation unless they are stored already; the file appears whole (written, then renamed;
// sync 0: written in place, its header tells a torn one).
static void in_store(const uint8_t iid[32], int stage, const uint8_t *control, const uint8_t *code, const Req *r,
                     const GfxShaderAnswers *a, int sync) {
    if (nvn_geometry_control_get(control, CONTROL_SIZE, code, r->length, NULL) < 0) return;
    char p[PATH_CAP + 80], tmp[PATH_CAP + 120];
    in_path(iid, p);
    if (pack_find(PACK_IN, iid) || file_exists(p)) return;
    int gs = stage == GFX_STAGE_GS;
    InHeader h = {IN_MAGIC, gs ? GS_IN_VERSION : IN_VERSION, (uint32_t)stage, r->length, r->c1_len,
                  gs ? GS_ANS_PACKED : LEGACY_ANS_SIZE};
    size_t n = sizeof h + h.answers_size + CONTROL_SIZE + r->length + r->c1_len;
    uint8_t *buf = malloc(n), *o = buf;
    if (!buf) return;
    memcpy(o, &h, sizeof h), o += sizeof h;
    if (gs) pack_geometry_answers(o, a);
    else pack_legacy_input_answers(o, a);
    o += h.answers_size;
    memcpy(o, control, CONTROL_SIZE), o += CONTROL_SIZE;
    memcpy(o, code, r->length), o += r->length;
    if (r->c1_len) memcpy(o, r->c1, r->c1_len);
    snprintf(tmp, PATH_CAP + 120, "%s/in", cache_dir);
    mkdir_p(tmp);
    if (sync) plat_file_write_atomic(p, buf, n);
    else write_file(p, buf, n);
    free(buf);
}

// Reads stored inputs into *in (free in->buf); 0 when absent or malformed.
static int in_load_from(const uint8_t iid[32], Inputs *in, int packed) {
    char p[PATH_CAP + 80];
    in_path(iid, p);
    uint64_t n = 0;
    uint8_t *f = packed ? pack_read(PACK_IN, iid, &n) : read_file(p, &n);
    InHeader h;
    if (!f || n < sizeof h) return free(f), 0;
    memcpy(&h, f, sizeof h);
    int gs = h.stage == GFX_STAGE_GS;
    if (h.magic != IN_MAGIC || (gs ? h.version != GS_IN_VERSION || h.answers_size != GS_ANS_PACKED
                                 : h.version != IN_VERSION || h.answers_size != LEGACY_ANS_SIZE) ||
        (h.stage != GFX_STAGE_VS && h.stage != GFX_STAGE_FS && h.stage != GFX_STAGE_CS && !gs) ||
        h.c1_len > h.length || n != sizeof h + h.answers_size + CONTROL_SIZE + (uint64_t)h.length + h.c1_len)
        return free(f), 0;
    const uint8_t *o = f + sizeof h;
    if (gs) unpack_geometry_answers(o, &in->a);
    else unpack_legacy_input_answers(o, &in->a);
    if (gs && (!in->a.geometry_input || in->a.geometry_input >= COUNT(geometry_names))) return free(f), 0;
    o += h.answers_size;
    in->control = o, o += CONTROL_SIZE;
    uint32_t length, c1_at;
    memcpy(&length, in->control + 0x704, 4), memcpy(&c1_at, in->control + 0x700, 4);
    if (length != h.length || c1_at > length || length - c1_at != h.c1_len) return free(f), 0;
    in->code = o, o += h.length;
    in->c1 = o;
    in->buf = f, in->stage = (int)h.stage, in->length = h.length, in->c1_len = h.c1_len;
    return 1;
}

static int in_load(const uint8_t iid[32], Inputs *in) {
    return (pack_n && in_load_from(iid, in, 1)) || in_load_from(iid, in, 0);
}

// Portable v2 caches must retain their original inputs, even on the memory fast
// path. Reflection declares a result; it cannot establish the source's provenance.
static int input_matches_cached(const GfxShader *s, const uint8_t iid[32]) {
    int portable = s->stage == GFX_STAGE_GS && s->geometry.version == GFX_GEOMETRY_PASSTHROUGH_VERSION;
    int requires_provenance = portable;
    for (int packed = pack_n ? 1 : 0; packed >= 0; packed--) {
        Inputs in;
        if (!in_load_from(iid, &in, packed)) continue;
        // Classify the source as well as the output: a wrong-stage/v1 cached
        // result must not hide a portable or native passthrough input.
        int tagged = !memcmp(in.control + NVN_GEOMETRY_CONTROL_OFFSET, "TKGSMETA", 8) ||
                     (in.stage == GFX_STAGE_GS && in.length >= CODE_SKIP + 4 &&
                      (nvn_geometry_control_u32(in.code + CODE_SKIP) & (1u << 24)));
        requires_provenance |= tagged;
        if (!portable || !tagged) { free(in.buf); continue; }
        Req r;
        int ok = req_init(&r, in.stage, in.control, in.code, in.length, in.c1, &in.a) &&
                 shader_matches_request(s, &r);
        if (ok) {
            UseMask m = use_of(s);
            uint8_t key[32], rebuilt[32];
            build_key(r.code_hash, &in.a, &m, key, rebuilt);
            ok = !memcmp(iid, rebuilt, 32) && !memcmp(s->key, key, 32);
        }
        free(in.buf);
        if (ok) return 1;
    }
    return !requires_provenance;
}

static GfxShader *input_disk_load(const uint8_t key[32], const uint8_t iid[32]) {
    GfxShader *s = disk_load(key, iid, 0);
    if (!s || input_matches_cached(s, iid)) return s;
    shader_free(s);
    // A valid JSON/SPIR-V pair in the pack may still describe different inputs.
    // Preserve loose replacement fallback after the stronger v2 admission check.
    s = pack_n ? disk_load_from(key, iid, 0, 0) : NULL;
    if (s && !input_matches_cached(s, iid)) { shader_free(s); s = NULL; }
    return s;
}

// ---- a translation's cache files
// The translator leaves <key>.spv and <key>.res.json in the cache, and the runtime has both in memory at once. What is
// left is for the next start only: both files on the disk before they get their final names, the .use mask and the
// stored inputs. That is four flushes and four write-through renames, each a wait for the disk: 7 to 20 ms a shader on
// an idle NVMe disk, and seconds on a disk another program keeps busy (a recording, a download). They ran before the
// shader was handed over, so the picture waited for them with every shader an effect met for the first time. In play a
// thread of its own writes them (files_queue); the preparation and the boot prewarm write them where they translate.
typedef struct FilesJob {
    struct FilesJob *next;
    uint8_t from[32], key[32], iid[32], code_hash[32];     // from: the name the translator wrote
    int learned;                                           // the use mask is new: rename from to key, store the mask
    UseMask m;
    int stage;
    Req r;                                                 // r.c1: behind the code, in the same block
    uint8_t *control, *code;
    GfxShaderAnswers a;
} FilesJob;

static struct {
    PlatMutex lock;
    PlatCond more, idle;
    FilesJob *head, *tail;
    int busy, started;                                     // started: 1 running, -1 no thread could be created
} W = {PLAT_MUTEX_INIT, PLAT_COND_INIT, PLAT_COND_INIT};

// sync 0 (the process ends and the disk is slow): no flush and no write-through. Windows still writes the files; only a
// power cut could tear one, and the next start's checks (reflection_valid, spirv_complete, the headers) refuse that.
static void files_write(const FilesJob *j, int sync) {
    char hex[2][65], a[PATH_CAP + 80], b[PATH_CAP + 80];
    static const char *const ext[2] = {"spv", "res.json"};
    key_hex(j->from, hex[0]), key_hex(j->key, hex[1]);
    for (int i = 0; i < 2 && sync; i++) {
        snprintf(a, sizeof a, "%s/%s.%s", cache_dir, hex[0], ext[i]);
        plat_file_flush(a);                                // on the disk before its name says it is complete
    }
    if (j->learned) {                                      // name the files after the cache key, then store the mask
        int moved = 1;
        for (int i = 0; i < 2 && moved; i++) {
            snprintf(a, sizeof a, "%s/%s.%s", cache_dir, hex[0], ext[i]);
            snprintf(b, sizeof b, "%s/%s.%s", cache_dir, hex[1], ext[i]);
            if (!sync) plat_file_delete(b);
            moved = sync ? plat_file_replace(a, b) : plat_fs_rename(a, b, 0) == PLAT_FS_OK;
        }
        if (moved) {
            use_store(j->code_hash, &j->m, sync);
        } else {                                           // the mask stays known for this run only
            for (int i = 0; i < 2; i++) {
                snprintf(a, sizeof a, "%s/%s.%s", cache_dir, hex[0], ext[i]);
                plat_file_delete(a);
            }
            rt_log("gfx_shader: cannot rename %s", hex[0]);
        }
    }
    in_store(j->iid, j->stage, j->control, j->code, &j->r, &j->a, sync);
}

static void files_free(FilesJob *j) { free(j->control), free(j->code), free(j); }

static FilesJob *files_take(void) {                        // caller holds W.lock
    FilesJob *j = W.head;
    if (j && !(W.head = j->next)) W.tail = NULL;
    return j;
}

static void files_main(void *arg) {                         // normal priority: it waits for the disk, not the processor
    (void)arg;
    plat_mutex_lock(&W.lock);
    for (;;) {
        FilesJob *j = files_take();
        if (!j) {
            plat_cond_broadcast(&W.idle);
            plat_cond_wait(&W.more, &W.lock);
            continue;
        }
        W.busy = 1;
        plat_mutex_unlock(&W.lock);
        files_write(j, 1);
        files_free(j);
        plat_mutex_lock(&W.lock);
        W.busy = 0;
    }
}

// Hands a translation's files to the thread, with copies of what they are made from; written here when there is none.
static void files_queue(const FilesJob *f, const uint8_t *control, const uint8_t *code) {
    FilesJob *j = t_files_here ? NULL : malloc(sizeof *j);
    uint8_t *ctl = j ? malloc(CONTROL_SIZE) : NULL, *cd = j ? malloc((size_t)f->r.length + f->r.c1_len) : NULL;
    int queued = 0;
    if (ctl && cd) {
        *j = *f;
        memcpy(ctl, control, CONTROL_SIZE), memcpy(cd, code, f->r.length);
        j->control = ctl, j->code = cd, j->next = NULL;
        j->r.c1 = cd + f->r.length;                        // not always the code's own tail (a caller's c1)
        if (f->r.c1_len) memcpy(cd + f->r.length, f->r.c1, f->r.c1_len);
        plat_mutex_lock(&W.lock);
        if (!W.started) W.started = plat_thread_spawn(files_main, NULL, "shader files", 0) ? 1 : -1;
        if ((queued = W.started == 1)) {
            if (W.tail) W.tail->next = j;
            else W.head = j;
            W.tail = j;
            plat_cond_signal(&W.more);
        }
        plat_mutex_unlock(&W.lock);
    }
    if (queued) return;
    free(ctl), free(cd), free(j);
    FilesJob here = *f;
    here.control = (uint8_t *)control, here.code = (uint8_t *)code;
    files_write(&here, 1);
}

void gfx_shader_files_flush(uint32_t ms) {
    uint64_t end = plat_now_ms() + ms;
    plat_mutex_lock(&W.lock);
    while (W.head || W.busy) {
        uint64_t now = plat_now_ms();
        if (now < end) {
            plat_cond_wait_ms(&W.idle, &W.lock, (uint32_t)(end - now < 100 ? end - now : 100));
            continue;
        }
        FilesJob *j = files_take();
        if (!j) {                                          // the thread still writes the last one: as long again
            if (now >= end + ms) break;
            plat_cond_wait_ms(&W.idle, &W.lock, 10);
            continue;
        }
        plat_mutex_unlock(&W.lock);
        files_write(j, 0);
        files_free(j);
        plat_mutex_lock(&W.lock);
    }
    plat_mutex_unlock(&W.lock);
}

// ---- translation

// Opt-in local repro packets. The existing request serializer includes the exact draw and host answers and c1;
// retain the same lowered bytes the child read, not a reconstructed default shader variant. These are game data.
static void dump_failed_request(const char *hex, const char *request, const char *reply,
                                const uint8_t *code, size_t size) {
    const char *dir = getenv("DKB_SHADER_FAILURE_DUMP");
    if (!dir || !*dir) return;
    static volatile int64_t sequence;
    char packet[PATH_CAP + 128], json[PATH_CAP + 208], binary[PATH_CAP + 208], error[PATH_CAP + 208];
    int claimed = 0;
    mkdir_p(dir);
    // mkdir is an exclusive claim across runtimes and path aliases. Never replace another writer's packet;
    // a reused process id or an incomplete older capture gets a new sequence instead.
    for (int attempt = 0; attempt < 1024; attempt++) {
        int n = snprintf(packet, sizeof packet, "%s/capture-%u-%llu", dir, (unsigned)plat_process_id(),
                         (unsigned long long)plat_inc64(&sequence));
        if (n < 0 || (size_t)n >= sizeof packet) break;
        int status = plat_fs_mkdir(packet);
        if (status == PLAT_FS_OK) { claimed = 1; break; }
        if (status != PLAT_FS_EXISTS) break;
    }
    if (!claimed) {
        rt_log("gfx_shader: cannot claim a failed-request packet directory in %s", dir);
        return;
    }
    snprintf(json, sizeof json, "%s/%s.request.json", packet, hex);
    // This must differ from translate_one's temporary <key>.code even if dir aliases the shader cache.
    snprintf(binary, sizeof binary, "%s/%s.failed.code", packet, hex);
    snprintf(error, sizeof error, "%s/%s.error.txt", packet, hex);
    // Publish the JSON last: its presence means both the code and original error were written completely.
    if (!plat_file_write_atomic(binary, code, size) ||
        !plat_file_write_atomic(error, reply, strlen(reply)) ||
        !plat_file_write_atomic(json, request, strlen(request))) {
        rt_log("gfx_shader: cannot save failed translation %s in %s", hex, packet);
        return;
    }
    rt_log("gfx_shader: saved failed translation %s in %s (game data: keep local; tools/replay_shader_failure.py replays it)",
           hex, packet);
}

// ---- prepared alternates (gfx_shader_prefetch, gfx_shader_ahead)
// A translation ahead of the first use guesses its answers. The cache key keeps a slot's texture type, image type and
// image format together when the translation read either kind (UseMask), so a guess right about everything that matters
// can still name another key: in this game every compute dispatch has a 2D image at slot 0, whose texture type alone the
// large compute shaders read. A request takes a prepared shader of its code when the answers agree on the texture types
// of tex_queried (as far as they can matter: types_agree), the image types and formats of img_queried, the vertex input
// types of a VS's input Locations, the output types of an FS's outputs (UseMask) and every other field; the SPIR-V
// depends on nothing else.
// A code keeps ALT_WAYS shaders: vk_exec_program_registered guesses two answer sets for a compute program (GitHub #83,
// #85), a program dispatched with both needs both ready, and what a draw or dispatch had translated itself serves other
// names of its answers too. The entries live for the process.
#define ALT_BUCKETS 1024
#define ALT_WAYS 4
typedef struct Alt {
    struct Alt *next;
    uint8_t code_hash[32];
    GfxShaderAnswers a[ALT_WAYS];
    const GfxShader *s[ALT_WAYS];
} Alt;
static Alt *alt[ALT_BUCKETS];
static PlatMutex alt_lock = PLAT_MUTEX_INIT;

static Alt *alt_find(const uint8_t h[32]) {                // caller holds alt_lock
    Alt *e = alt[(h[0] | (uint32_t)h[1] << 8) % ALT_BUCKETS];
    while (e && memcmp(e->code_hash, h, 32)) e = e->next;
    return e;
}

// One shader more than ALT_WAYS of the same code replaces the oldest.
static void alt_put(const uint8_t h[32], const GfxShaderAnswers *a, const GfxShader *sh) {
    if (!sh) return;
    plat_mutex_lock(&alt_lock);
    Alt *e = alt_find(h);
    if (!e && (e = calloc(1, sizeof *e))) {
        Alt **head = &alt[(h[0] | (uint32_t)h[1] << 8) % ALT_BUCKETS];
        memcpy(e->code_hash, h, 32);
        e->next = *head, *head = e;
    }
    int w = 0;
    while (e && w < ALT_WAYS && e->s[w] && e->s[w] != sh) w++;
    if (e && w == ALT_WAYS) {
        memmove(&e->a[0], &e->a[1], (ALT_WAYS - 1) * sizeof e->a[0]);
        memmove(&e->s[0], &e->s[1], (ALT_WAYS - 1) * sizeof e->s[0]);
        w = ALT_WAYS - 1, e->s[w] = NULL;
    }
    if (e && !e->s[w]) e->a[w] = *a, e->s[w] = sh;         // the same shader keeps the answers it was put with
    plat_mutex_unlock(&alt_lock);
}

static void alt_drop(void) {                               // their shaders are about to be freed
    plat_mutex_lock(&alt_lock);
    for (int i = 0; i < ALT_BUCKETS; i++)
        for (Alt *e = alt[i], *n; (n = e ? e->next : NULL, e); e = n) alt[i] = n, free(e);
    plat_mutex_unlock(&alt_lock);
}

enum { SAMPLER_BUFFER = 2 };                               // GfxShaderRes.type
static int is_1d(uint8_t t) { return t == GFX_TEX_1D || t == GFX_TEX_1D_ARRAY; }
static int is_buffer(uint8_t t) { return t == GFX_TEX_BUFFER || t == GFX_TEX_BUFFER_UINT || t == GFX_TEX_BUFFER_SINT; }

// The type the translator takes for slot k (Program.cs QuerySamplerType, QuerySamplerFormat): where no texture is known,
// the image's, whose number type it does not look at, and without one 2D.
static uint8_t slot_type(const GfxShaderAnswers *a, int k) {
    if (a->tex_type[k]) return a->tex_type[k];
    return !a->img_type[k] ? GFX_TEX_2D : is_buffer(a->img_type[k]) ? GFX_TEX_BUFFER : a->img_type[k];
}

// Whether sh, translated with h's texture type at slot k, is also what w's gives. The translator takes the dimensions of
// a fetch or a sample from its instruction; the answer decides two other things (InstEmitTexture.cs,
// BindlessElimination.cs): whether a one-dimensional fetch reads a 1D texture or a buffer, and the type a size query
// works on. An integer buffer is declared with its own sampled type (patch 0007).
static int types_agree(const GfxShader *sh, int k, const GfxShaderAnswers *w, const GfxShaderAnswers *h) {
    uint8_t want = slot_type(w, k), have = slot_type(h, k);
    if (want == have) return 1;
    if (sh->queries || is_1d(want) || is_1d(have) || is_buffer(want)) return 0;
    if (!is_buffer(have)) return 1;
    if (have != GFX_TEX_BUFFER) return 0;
    // Answered "buffer", and it is none: the same shader unless that made a buffer of it.
    for (int i = 0; i < sh->nres[GFX_RES_TEX]; i++) {
        const GfxShaderRes *r = &sh->res[GFX_RES_TEX][i];
        if ((r->slot == k || r->slot < 0) && (r->type & 0xff) == SAMPLER_BUFFER) return 0;
    }
    return 1;
}

static const char *type_name(uint8_t t) { return t && t < COUNT(tex_names) ? tex_names[t] : "none"; }

// A dispatch is about to wait although its program was prepared: which answers the prepared shaders were made with that
// do not fit, for the log. Only these tell which guess vk_exec_program_registered lacks.
static void alt_miss_note(const Req *r, const GfxShaderAnswers *a) {
    static volatile int32_t told;
    char what[256];
    size_t n = 0;
    plat_mutex_lock(&alt_lock);
    const Alt *e = a ? alt_find(r->code_hash) : NULL;
    for (int w = 0; e && w < ALT_WAYS && e->s[w]; w++) {
        uint32_t tq = json_slot_mask(e->s[w]->reflection, "tex_queried"), iq = json_slot_mask(e->s[w]->reflection, "img_queried");
        n += (size_t)snprintf(what + n, sizeof what - n, "%sprepared %d:", w ? "; " : "", w + 1);
        for (int k = 0; k < 32 && n < sizeof what - 48; k++) {
            if ((tq >> k & 1) && !types_agree(e->s[w], k, a, &e->a[w]))
                n += (size_t)snprintf(what + n, sizeof what - n, " slot %d %s, is %s", k, type_name(e->a[w].tex_type[k]),
                                      type_name(a->tex_type[k]));
            if ((iq >> k & 1) && (a->img_type[k] != e->a[w].img_type[k] || a->img_format[k] != e->a[w].img_format[k]))
                n += (size_t)snprintf(what + n, sizeof what - n, " image %d differs", k);
        }
        if (n > sizeof what - 48) break;
    }
    plat_mutex_unlock(&alt_lock);
    if (n && plat_inc32(&told) <= 40)
        rt_log("gfx_shader: compute shader %02x%02x%02x%02x%02x%02x%02x%02x was prepared with other answers: %s", r->code_hash[0],
               r->code_hash[1], r->code_hash[2], r->code_hash[3], r->code_hash[4], r->code_hash[5], r->code_hash[6],
               r->code_hash[7], what);
}

// 1 when a request with the answers want may take sh, translated with the answers have: they agree on everything
// the translation read (see above).
static int answers_agree(const GfxShader *sh, const GfxShaderAnswers *want, const GfxShaderAnswers *have) {
    const GfxShaderAnswers *a = want;
    uint32_t tq = json_slot_mask(sh->reflection, "tex_queried"), iq = json_slot_mask(sh->reflection, "img_queried");
    for (int k = 0; k < 32; k++) {
        if ((tq >> k & 1) && !types_agree(sh, k, a, have)) return 0;
        if ((iq >> k & 1) && (a->img_type[k] != have->img_type[k] || a->img_format[k] != have->img_format[k])) return 0;
    }
    uint32_t attrs = sh->stage == GFX_STAGE_VS ? sh->in_mask : 0, fouts = sh->stage == GFX_STAGE_FS ? sh->out_mask & 0xff : 0;
    for (int k = 0; k < 32; k++)
        if ((attrs >> k & 1) && a->attr_type[k] != have->attr_type[k]) return 0;
    for (int k = 0; k < 8; k++)
        if ((fouts >> k & 1) && a->frag_out_type[k] != have->frag_out_type[k]) return 0;
    GfxShaderAnswers x = *a, y = *have;                    // everything but those agrees exactly
    memset(x.tex_type, 0, sizeof x.tex_type), memset(x.img_type, 0, sizeof x.img_type);
    memset(x.img_format, 0, sizeof x.img_format);
    memset(y.tex_type, 0, sizeof y.tex_type), memset(y.img_type, 0, sizeof y.img_type);
    memset(y.img_format, 0, sizeof y.img_format);
    if (sh->stage == GFX_STAGE_VS) memset(x.attr_type, 0, sizeof x.attr_type), memset(y.attr_type, 0, sizeof y.attr_type);
    if (sh->stage == GFX_STAGE_FS)
        memset(x.frag_out_type, 0, sizeof x.frag_out_type), memset(y.frag_out_type, 0, sizeof y.frag_out_type);
    return !memcmp(&x, &y, sizeof x);
}

// A prepared shader that serves the request, and (t_alt_have) the answers it was made with: those are what is recorded
// as met in play, so that the next preparation makes this very shader again (get_note).
static const GfxShader *alt_get(const Req *r, const GfxShaderAnswers *a) {
    GfxShaderAnswers have[ALT_WAYS];
    const GfxShader *sh[ALT_WAYS] = {0};
    if (!a) return NULL;
    plat_mutex_lock(&alt_lock);
    const Alt *e = alt_find(r->code_hash);
    for (int w = 0; e && w < ALT_WAYS; w++) sh[w] = e->s[w], have[w] = e->a[w];
    plat_mutex_unlock(&alt_lock);
    for (int w = 0; w < ALT_WAYS; w++)
        if (sh[w] && shader_matches_request(sh[w], r) && answers_agree(sh[w], a, &have[w]))
            return t_alt_hit = 1, t_alt_have = have[w], sh[w];
    return NULL;
}

// Why translate_one gave no shader, for note_lost. LOST: for good. LOST_FOR_NOW: a file or memory, which may be there the
// next time. LOST_ENDED: the translator ended on it. LOST_OUTAGE: no translator answers.
enum { LOST_NOTED, LOST, LOST_FOR_NOW, LOST_ENDED, LOST_OUTAGE };
static _Thread_local int t_lost;
static _Thread_local char t_why[sizeof(((Svc *)0)->why)];
static const GfxShader *lost(int how, const char *why) { return snprintf(t_why, sizeof t_why, "%s", why), t_lost = how, NULL; }

static const GfxShader *translate_one(const Req *r, int stage, const uint8_t *control, const uint8_t *code,
                                      const GfxShaderAnswers *a) {
    const uint8_t *key = r->key;
    GfxShader *s;
    UseMask m;
    uint8_t mk[32], miid[32];
    // Another thread may have translated it while this one waited in flight_enter.
    const uint8_t *look = r->final ? key : NULL, *look_iid = r->iid;
    if (!r->final && use_find(r->code_hash, &m)) build_key(r->code_hash, a, &m, mk, miid), look = mk, look_iid = miid;
    if (look && (s = mem_find(look)))
        return shader_matches_request(s, r) ? (plat_inc64(&n_hits), s) : fail("cached stage contract differs from request", NULL);
    if (look && (s = request_disk_load(r, look, look_iid))) return plat_inc64(&n_hits), mem_insert(s);
    const GfxShader *same = alt_get(r, a);
    if (same) return plat_inc64(&n_hits), same;
    int again;
    if (failed_now(key, &again)) return lost(LOST_NOTED, "");   // or have found that it cannot be translated

    uint64_t skip = stage == GFX_STAGE_CS ? 0 : CODE_SKIP;
    char hex[65], code_path[PATH_CAP + 80], spv_path[PATH_CAP + 80], res_path[PATH_CAP + 80];
    key_hex(key, hex);
    mkdir_p(cache_dir);
    snprintf(code_path, PATH_CAP + 80, "%s/%s.code", cache_dir, hex);
    snprintf(spv_path, PATH_CAP + 80, "%s/%s.spv", cache_dir, hex);
    snprintf(res_path, PATH_CAP + 80, "%s/%s.res.json", cache_dir, hex);
    if (!write_file(code_path, code + skip, (size_t)(r->length - skip))) return lost(LOST_FOR_NOW, "cannot write the code file");
    size_t cap = 2 * PATH_CAP * 6 + 2 * r->c1_len + 8192;
    char *req = malloc(cap), reply[LINE_MAX_LEN];
    if (!req) return plat_file_delete(code_path), lost(LOST_FOR_NOW, "out of memory");
    build_request(req, hex, r->stage_name, code_path, r->c1, r->c1_len, a, control);
    int got = svc_request(req, hex, key, r->final ? key : r->code_hash, again, reply, sizeof reply);
    if ((got == ASK_ENDED && !again) || (got == ASK_GOT && strncmp(reply, "ok ", 3)))
        dump_failed_request(hex, req, reply, code + skip, (size_t)(r->length - skip));
    free(req);
    plat_file_delete(code_path);
    if (got == ASK_NONE) return lost(LOST_OUTAGE, "");
    if (got == ASK_ENDED) return lost(LOST_ENDED, reply);
    if (strncmp(reply, "ok ", 3)) {
        plat_file_delete(spv_path), plat_file_delete(res_path);
        return fail(reply, hex);
    }
    if (!(s = request_disk_load(r, key, r->iid))) return lost(LOST_FOR_NOW, "translator output missing or malformed");
    FilesJob f = {.learned = !r->final, .stage = stage, .r = *r};
    if (a) f.a = *a;
    memcpy(f.from, key, 32), memcpy(f.code_hash, r->code_hash, 32);
    if (!r->final) {                                       // the cache key and the mask are known only now
        m = use_of(s);
        build_key(r->code_hash, a, &m, mk, miid);
        memcpy(s->key, mk, 32), memcpy(s->iid, miid, 32);
        use_note(r->code_hash, &m);
        f.m = m;
    }
    memcpy(f.key, s->key, 32), memcpy(f.iid, s->iid, 32);
    files_queue(&f, control, code);
    plat_inc64(&n_xlated);
    return mem_insert(s);
}

// The service round trip for a request that is in neither cache. One translation per cache key (per code hash while
// the use mask is unknown) runs at a time; different shaders run in parallel on the children.
static const GfxShader *translate(const Req *r, int stage, const uint8_t *control, const uint8_t *code,
                                  const GfxShaderAnswers *a) {
    int away = kern_core_away();
    const uint8_t *id = r->final ? r->key : r->code_hash;
    const GfxShader *s = NULL;
    if (flight_enter(id)) {
        t_lost = LOST;
        s = translate_one(r, stage, control, code, a);
        if (!s) note_lost(r->key);                         // before the next thread enters with the same program
        flight_leave(id);
    }
    kern_core_back(&away);
    return s;
}

// ---- background translation (gfx_shader_get_async)
// svc_runtime_limit() workers, one per translator child. A job owns copies of the control section and the code, so the
// guest may free or rewrite its program while the job waits. A key stays in X.waits while its job is queued or running,
// and when the translation failed, so a failing shader is not sent again on every draw. A failure that may pass has its
// time to be asked for again (wait_due), by the next draw or dispatch that needs it and in the background: until it is
// there, its requests are told that it is missing, not that it is on its way, and nothing waits for it.
// Four queues, the first one that holds a job is served: what a draw or a dispatch asked for, what a recorded command
// list will ask for when it is replayed (gfx_shader_ahead), what real play is known to use (gfx_shader_known), and the
// guesses made when the game registers a program (gfx_shader_prefetch). The guesses are made for known programs too: the
// list may know a program only from a dispatch with nothing bound.
enum { XQ_DEMAND, XQ_AHEAD, XQ_KNOWN, XQ_GUESS, XQ_COUNT };

// The stages of one recorded draw (gfx_shader_ahead), translated by as many workers at once: the one that finishes last
// hands them to the pipeline side (gfx_shader_ahead_ready).
typedef struct {
    volatile int32_t left, failed;
    const GfxShader *s[GFX_AHEAD_STAGES];
    int tag;                                               // gfx_shader_known's, else -1
} AheadDraw;

typedef struct XJob {
    struct XJob *next;
    int stage;
    Req r;                                                 // r.c1 points into code
    uint8_t *control, *code;
    GfxShaderAnswers a;
    int queue;                                             // XQ_*
    int has_also;                                          // a guess's second one, queued once this one is translated
    GfxShaderAnswers also;
    int raw;                                               // gfx_shader_ahead: the NVN 2 stage as the game gave it
    AheadDraw *draw;                                       // a raw job's draw, and which of its stages this is
    int draw_stage;
} XJob;

typedef struct XDraw { struct XDraw *next; AheadDraw *draw; int stage; } XDraw;

typedef struct XWait {
    struct XWait *next;
    uint8_t key[32];
    int failed;                                            // LOST, LOST_FOR_NOW or LOST_OUTAGE; 0 queued or running
    int again;                                             // nothing waits for it any more: it has failed before, or is
                                                           // an outage's trial (trial_begins)
    int counted;                                           // in n_failures
    int tries;                                             // how often it failed for reasons of its own
    int ended;                                             // it has ended a translator
    uint64_t again_ms;                                     // LOST_FOR_NOW: not before then
    XJob *job;                                             // while it is still queued
    XDraw *draws;                                          // recorded draws with this shader (ahead_stage when it is there)
} XWait;

static struct {
    PlatMutex lock;
    PlatCond work, done;                         // done: a job finished (gfx_shader_await)
    XJob *head[XQ_COUNT], *tail[XQ_COUNT];
    XWait *waits[256];
    int started;                                           // 1 running, -1 no thread could be created
} X = {PLAT_MUTEX_INIT, PLAT_COND_INIT, PLAT_COND_INIT};

static volatile int64_t n_async;

// Caller holds X.lock.
static XWait **wait_slot(const uint8_t key[32]) {
    XWait **w = &X.waits[key[0]];
    while (*w && memcmp((*w)->key, key, 32)) w = &(*w)->next;
    return w;
}

// Whether a shader that failed is to be asked for again now. In an outage one that has ended a translator itself leaves
// the others a second to be the one that is tried: it may come first in every picture, and its trial ends no outage that
// such programs began (ROW; svc_trial_told_nothing). Caller holds X.lock.
static int wait_due(const XWait *w) {
    if (w->failed == LOST || (w->failed == LOST_FOR_NOW && plat_now_ms() < w->again_ms)) return 0;
    return svc_reachable(w->ended);
}

// Whether it failed in an outage that is over: nothing is known against it, and its first draw or dispatch may wait for it
// as for any other. In an outage the one that is tried is made in the background. Caller holds X.lock.
static int wait_afresh(const XWait *w) { return w->failed == LOST_OUTAGE && !__atomic_load_n(&S.outage, __ATOMIC_ACQUIRE); }

// SH_NEW: it has not failed (its first job may be on its way). SH_MISSING: it has, and is not to be asked for now, or
// is being made again. SH_DUE: its time has come.
static int lost_state(const uint8_t key[32]) {
    plat_mutex_lock_shared(&X.lock);
    const XWait *w = *wait_slot(key);
    int st = !w || !(w->failed || w->again) || wait_afresh(w) ? SH_NEW : w->failed && wait_due(w) ? SH_DUE : SH_MISSING;
    plat_mutex_unlock_shared(&X.lock);
    return st;
}

// For the thread that is about to translate it. *again: it has ended a translator before.
static int failed_now(const uint8_t key[32], int *again) {
    plat_mutex_lock_shared(&X.lock);
    const XWait *w = *wait_slot(key);
    int f = w && w->failed && !wait_due(w);
    *again = w && w->ended;
    plat_mutex_unlock_shared(&X.lock);
    return f;
}

// In an outage a worker asks a new translator for the shader key, which may take as long as one may take that hangs. The
// program may be one nobody has asked for before; it is missing like all others, not on its way: who waits for it already
// (gfx_shader_await, flight_enter) stops, and nobody else begins to.
static void trial_begins(const uint8_t key[32], const uint8_t id[32]) {
    plat_mutex_lock(&X.lock);
    XWait *w = *wait_slot(key);
    if (w) w->again = 1;
    plat_mutex_unlock(&X.lock);
    plat_cond_broadcast(&X.done);
    plat_mutex_lock(&F.lock);
    for (int i = 0; i < F.n; i++)
        if (!memcmp(F.id[i], id, 32)) F.trial[i] = 1;
    plat_mutex_unlock(&F.lock);
    plat_cond_broadcast(&F.done);
}

// The translation of key gave no shader, for t_lost's reason. A program is counted and logged when it fails first, and
// logged again when it is given up; an outage has a line of its own (svc_down).
static void note_lost(const uint8_t key[32]) {
    int how = t_lost, first = 0, tries = 0;
    if (how == LOST_NOTED) return;
    plat_mutex_lock(&X.lock);
    XWait **w = wait_slot(key), *e = *w;
    if (!e && (e = calloc(1, sizeof *e))) memcpy(e->key, key, 32), *w = e;
    if (e) {
        first = !e->counted && how != LOST;                // LOST: fail() has counted and logged it
        e->counted = 1;
        if (how == LOST_FOR_NOW || how == LOST_ENDED) tries = ++e->tries;
        if (how == LOST_ENDED) e->ended = 1, how = tries <= 3 ? LOST_FOR_NOW : LOST;
        if (how == LOST_FOR_NOW) e->again_ms = plat_now_ms() + pause_after(tries);
        e->failed = how, e->again = 1;
    }
    plat_mutex_unlock(&X.lock);
    if (first) plat_inc64(&n_failures);
    char hex[65];
    key_hex(key, hex);
    if (first && tries) rt_log("gfx_shader: translation failed (%s): %s; asked for again in %g s", hex, t_why, pause_after(tries) / 1000.0);
    else if (tries && how == LOST) rt_log("gfx_shader: translation given up (%s): %s, %d times", hex, t_why, tries);
}

// A prefetch's second guess is worth a translation only when the first one's translation read a slot where the two
// differ: otherwise a request with either takes the same shader (answers_agree), and the second would only repeat it.
static int also_needed(const GfxShader *s, const GfxShaderAnswers *also, const GfxShaderAnswers *a) {
    return s && also && !answers_agree(s, also, a);
}

// A compute shader translated ahead of its first dispatch (gfx_shader_prefetch): vk_pipeline.c builds its pipeline in
// the background too, so a move's first effects do not wait seconds for the driver. The stages of a recorded draw
// (gfx_shader_ahead): it builds their libraries. Weak: builds without them do nothing.
__attribute__((weak)) void gfx_shader_prefetched(const GfxShader *s, int soon) { (void)s, (void)soon; }
__attribute__((weak)) void gfx_shader_ahead_ready(const GfxShader *vs, const GfxShader *fs) { (void)vs, (void)fs; }
__attribute__((weak)) void vk_known_made(const GfxShader *vs, const GfxShader *fs, int tag) { (void)vs, (void)fs, (void)tag; }

// Caller holds X.lock.
static void queue_put(XJob *j) {
    j->next = NULL;
    if (X.tail[j->queue]) X.tail[j->queue]->next = j;
    else X.head[j->queue] = j;
    X.tail[j->queue] = j;
}

// Takes the job after prev (NULL: the first) out of queue q. Caller holds X.lock.
static XJob *queue_cut(int q, XJob *prev) {
    XJob *j = prev ? prev->next : X.head[q];
    if (!j) return NULL;
    if (prev) prev->next = j->next;
    else X.head[q] = j->next;
    if (X.tail[q] == j) X.tail[q] = prev;
    j->next = NULL;
    return j;
}

// One stage of a recorded draw is translated (s) or never will be (NULL).
static void ahead_stage(AheadDraw *d, int i, const GfxShader *s) {
    if (!d) return;
    d->s[i] = s;
    if (!s) plat_xchg32(&d->failed, 1);
    if (plat_dec32(&d->left)) return;
    const GfxShader *vs = NULL, *fs = NULL;
    for (int k = 0; k < GFX_AHEAD_STAGES && !d->failed; k++) {
        const GfxShader *t = d->s[k];
        if (t && t->stage == GFX_STAGE_CS) gfx_shader_prefetched(t, 1);
        else if (t && t->stage == GFX_STAGE_VS) vs = t;
        else if (t && t->stage == GFX_STAGE_FS) fs = t;
    }
    int tag = d->tag;
    free(d);
    if ((vs || fs) && tag >= 0) vk_known_made(vs, fs, tag);
    else if (vs || fs) gfx_shader_ahead_ready(vs, fs);
}

static void draws_tell(XDraw *d, const GfxShader *s) {
    for (XDraw *n; d; d = n) {
        n = d->next;
        ahead_stage(d->draw, d->stage, s);
        free(d);
    }
}

// Takes key's entry out; one whose translation failed stays (note_lost), also when another thread's trial had the program
// (translate). Returns the draws that wait for it. Caller holds X.lock.
static XDraw *wait_done(const uint8_t key[32], int failed) {
    XWait **w = wait_slot(key), *e = *w;
    if (!e) return NULL;
    XDraw *d = e->draws;
    e->draws = NULL;
    if (!failed) *w = e->next, free(e);
    else if (!e->failed) e->failed = LOST_OUTAGE, e->again = 1;
    return d;
}

static void job_free(XJob *j) {
    ahead_stage(j->draw, j->draw_stage, NULL);             // not run, or failed
    free(j->control), free(j->code), free(j);
}

// Translates a job taken off the queue, then clears its key from X.waits (or marks it failed) and frees it. A guess
// with a second one queues that one next (also_needed).
static void job_run(XJob *j) {
    const GfxShader *s = translate(&j->r, j->stage, j->control, j->code, &j->a);
    alt_put(j->r.code_hash, &j->a, s);
    if (j->queue >= XQ_KNOWN && s && j->stage == GFX_STAGE_CS) gfx_shader_prefetched(s, 0);
    plat_mutex_lock(&X.lock);
    XDraw *draws = wait_done(j->r.key, !s);
    plat_mutex_unlock(&X.lock);
    plat_cond_broadcast(&X.done);
    if (s) plat_inc64(&n_async);
    draws_tell(draws, s);
    if (j->has_also && also_needed(s, &j->also, &j->a))
        gfx_shader_prefetch(j->stage, j->control, j->code, j->r.length, &j->also, NULL);
    job_free(j);
}

// Queued jobs of this code that no draw or dispatch asked for are dropped with their wait entries: a request with the
// real answers is about to translate it, and the queued copy would repeat seconds of work on the backlog.
static _Thread_local int t_queue;                          // XQ_* of the job get_async_one queues
static _Thread_local const GfxShaderAnswers *t_also;      // gfx_shader_prefetch's second guess, until a job has it
static _Thread_local AheadDraw **t_draw;                  // raw_run's draw: the entry of its shader takes it
static _Thread_local int t_draw_stage;
static void drop_prefetched(const uint8_t code_hash[32]) {
    XJob *gone = NULL;
    XDraw *draws = NULL;
    plat_mutex_lock(&X.lock);
    for (int q = XQ_AHEAD; q < XQ_COUNT; q++)
        for (XJob *prev = NULL, *j = X.head[q], *next; j; j = next) {
            next = j->next;
            if (j->raw || memcmp(j->r.code_hash, code_hash, 32)) {   // raw: its code hash is not known yet
                prev = j;
                continue;
            }
            queue_cut(q, prev);
            XDraw *d = wait_done(j->r.key, 0);
            for (XDraw *n; d; d = n) n = d->next, d->next = draws, draws = d;
            j->next = gone, gone = j;
        }
    plat_mutex_unlock(&X.lock);
    if (gone) plat_cond_broadcast(&X.done);
    draws_tell(draws, NULL);
    while (gone) {
        XJob *j = gone;
        gone = j->next;
        job_free(j);
    }
}

static void raw_run(XJob *j);

static void xlate_worker(void *arg) {
    (void)arg;
    t_background = 1;
    for (;;) {
        XJob *j = NULL;
        plat_mutex_lock(&X.lock);
        for (;;) {
            for (int q = 0; q < XQ_COUNT && !j; q++) j = queue_cut(q, NULL);
            if (j) break;
            plat_cond_wait(&X.work, &X.lock);
        }
        XWait *w = j->raw ? NULL : *wait_slot(j->r.key);
        if (w) w->job = NULL;
        plat_mutex_unlock(&X.lock);
        if (j->raw) raw_run(j);
        else job_run(j);
    }
    return;
}

// This thread's request finds its key on the way: a job still queued moves to the request's queue when that one is served
// earlier, and raw_run's draw waits for it too. Caller holds X.lock.
static void wait_join(XWait *w) {
    if (w->failed) return;
    if (w->job && w->job->queue > t_queue) {
        XJob *prev = NULL, *j = X.head[w->job->queue];
        while (j && j != w->job) prev = j, j = j->next;
        if (j) queue_cut(j->queue, prev), j->queue = t_queue, queue_put(j);
    }
    XDraw *d = t_draw && *t_draw ? malloc(sizeof *d) : NULL;
    if (d) *d = (XDraw){w->draws, *t_draw, t_draw_stage}, w->draws = d, *t_draw = NULL;
}

// 1 when background workers run; the first call starts them. Caller holds X.lock.
static int workers_run(void) {
    if (!X.started) {
        int n = 0;
        for (int i = 0; i < svc_runtime_limit(); i++) {
            if (plat_thread_spawn(xlate_worker, NULL, "xlate", 0)) n++;
        }
        X.started = n ? 1 : -1;
        if (n) rt_log("gfx_shader: graphics shaders are translated by %d background workers (TOTK_XLATE_PROCS)", n);
        else rt_log("gfx_shader: cannot start the translation workers; translating synchronously");
    }
    return X.started == 1;
}

const GfxShader *gfx_shader_get_async(int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size,
                                      const GfxShaderAnswers *a, int *pending) {
    *pending = 0;
    Req r;
    if (!req_init(&r, stage, control, code, code_size, NULL, a)) return NULL;
    t_alt_hit = 0;
    const GfxShader *s = get_async_one(r, stage, control, code, a, pending);
    get_note(&r, stage, control, code, a, s);
    return s;
}

static const GfxShader *get_async_one(Req r, int stage, const uint8_t *control, const uint8_t *code,
                                      const GfxShaderAnswers *a, int *pending) {
    GfxShader *s = mem_find(r.key);
    if (s) return shader_matches_request(s, &r) ? (plat_inc64(&n_hits), s) : fail("cached stage contract differs from request", NULL);
    plat_mutex_lock_shared(&X.lock);
    XWait *w = *wait_slot(r.key);
    int due = w && w->failed && wait_due(w), missing = w && (w->failed || w->again);
    int join = w && !w->failed && (t_draw || t_also || (w->job && w->job->queue > t_queue));
    plat_mutex_unlock_shared(&X.lock);
    if (join) {
        plat_mutex_lock(&X.lock);
        if ((w = *wait_slot(r.key))) {
            wait_join(w), missing = w->failed || w->again;
            if (t_also && w->job && !w->job->has_also) w->job->also = *t_also, w->job->has_also = 1, t_also = NULL;
        }
        plat_mutex_unlock(&X.lock);
        if (!w && (s = mem_find(r.key))) return plat_inc64(&n_hits), s;   // it came in between
    }
    if (w && !due) return *pending = !missing, NULL;
    paths();
    if (!cache_dir[0]) return fail("no cache directory", NULL);
    if (r.final && (s = request_disk_load(&r, r.key, r.iid))) return plat_inc64(&n_hits), mem_insert(s);
    const GfxShader *same = alt_get(&r, a);                // prepared ahead, under answers that name another key
    if (same) return plat_inc64(&n_hits), same;

    if (t_queue == XQ_DEMAND) drop_prefetched(r.code_hash);
    XJob *j = calloc(1, sizeof *j);
    XWait *e = calloc(1, sizeof *e);
    uint8_t *ctl = malloc(CONTROL_SIZE), *cd = malloc(r.length);
    plat_mutex_lock(&X.lock);
    int run = workers_run();
    XWait **slot = wait_slot(r.key), *old = *slot;
    due = old && old->failed && wait_due(old);
    int raced = old && !due;                               // another thread queued it between the checks
    int queued = !raced && run && j && (e || old) && ctl && cd;
    if (queued) {
        memcpy(ctl, control, CONTROL_SIZE), memcpy(cd, code, r.length);
        *j = (XJob){.stage = stage, .r = r, .control = ctl, .code = cd, .a = *a, .queue = t_queue,
                    .has_also = t_also != NULL};
        if (j->has_also) j->also = *t_also, t_also = NULL;
        j->r.c1 = cd + (r.length - r.c1_len);
        if (!old) memcpy(e->key, r.key, 32), *slot = old = e, e = NULL;
        else if (wait_afresh(old)) old->again = 0;
        old->job = j, old->failed = 0;
        queue_put(j);
        plat_cond_signal(&X.work);
    }
    if (queued || raced) wait_join(old), *pending = !(old->failed || old->again);
    plat_mutex_unlock(&X.lock);
    free(e);
    if (queued) return NULL;
    free(j), free(ctl), free(cd);
    if (raced) return NULL;
    if (t_queue != XQ_DEMAND) return NULL;                 // a guess never translates on the calling thread
    return translate(&r, stage, control, code, a);         // no worker or out of memory
}

const GfxShader *gfx_shader_await(int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size,
                                  const GfxShaderAnswers *a) {
    uint64_t t0 = 0;
    for (;;) {
        // Asked again after each wait: a translation of the same code under other answers may have taught the use mask
        // meanwhile, and the shader then has another key than the one waited for, or is there already.
        int pending;
        const GfxShader *s = gfx_shader_get_async(stage, control, code, code_size, a, &pending);
        Req r;
        if (!pending || !req_init(&r, stage, control, code, code_size, NULL, a)) {
            if (t0) wait_note(stage, "one-shot draw", t0);
            return s;                                      // NULL: failed, logged by whoever translated it
        }
        uint64_t p0 = perf_begin();                        // the wait counts as the render thread's translation time
        if (!t0) t0 = p0;
        plat_mutex_lock(&X.lock);
        XWait *w = *wait_slot(r.key);
        XJob *mine = w && !w->failed && !w->again ? w->job : NULL, *prev = NULL;
        if (mine) {                                        // still queued: this thread translates it, not a worker
            for (XJob *j = X.head[mine->queue]; j && j != mine; j = j->next) prev = j;
            queue_cut(mine->queue, prev), w->job = NULL;
            plat_mutex_unlock(&X.lock);
            job_run(mine);                                 // its exchange counted itself (child_exchange)
            continue;
        }
        if (w && !w->failed) {                             // a worker translates it: no longer in the background
            plat_mutex_unlock(&X.lock);
            svc_raise_busy();
            plat_mutex_lock(&X.lock);
            while ((w = *wait_slot(r.key)) && !w->failed && !w->again) plat_cond_wait(&X.done, &X.lock);
        }
        plat_mutex_unlock(&X.lock);
        perf_end(PERF_XLATE, p0);
    }
}

static void ready_offer(int stage, const uint8_t *control, const uint8_t *code, const Req *r);

int gfx_shader_prefetch(int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size,
                        const GfxShaderAnswers *a, const GfxShaderAnswers *also) {
    Req r;
    int pending = 0;
    if (!req_init(&r, stage, control, code, code_size, NULL, a)) return 0;
    ready_offer(stage, control, code, &r);
    int was = t_queue;
    const GfxShaderAnswers *was_also = t_also;
    t_queue = XQ_GUESS, t_also = also;
    const GfxShader *s = get_async_one(r, stage, control, code, a, &pending);
    int left = pending && t_also;                          // a worker has the first one in hand already (vk_known.c's job)
    t_queue = was, t_also = was_also;
    alt_put(r.code_hash, a, s);
    if (s && stage == GFX_STAGE_CS) gfx_shader_prefetched(s, 0);   // already translated: its pipeline can be built now
    if (left || also_needed(s, also, a)) pending |= gfx_shader_prefetch(stage, control, code, code_size, also, NULL);
    return pending;
}

// A raw job on a worker: the lowering, then the translation, unless the shader is there already or on its way.
static void raw_run(XJob *j) {
    const uint8_t *ctl, *code;
    uint32_t length;
    Req r;
    int pending = 0;
    if (nvn2_lower(j->control, j->code, &ctl, &code)) {
        memcpy(&length, ctl + 0x704, 4);
        if (j->stage == GFX_STAGE_CS)
            for (int k = 0; k < 3; k++) {                  // as vk_exec_draw.c answers_for
                uint32_t l;
                memcpy(&l, ctl + 0x748 + 4 * k, 4);
                j->a.local[k] = (uint16_t)(l ? l : 1);
            }
        if (req_init(&r, j->stage, ctl, code, length, NULL, &j->a)) {
            t_queue = j->queue, t_draw = &j->draw, t_draw_stage = j->draw_stage;
            const GfxShader *s = get_async_one(r, j->stage, ctl, code, &j->a, &pending);
            t_queue = XQ_DEMAND, t_draw = NULL;
            if (s) alt_put(r.code_hash, &j->a, s), ahead_stage(j->draw, j->draw_stage, s), j->draw = NULL;
        }
    }
    job_free(j);
}

static void raw_queue(GfxAheadStage *st, int n, int queue, int tag) {
    AheadDraw *d = n > 0 && n <= GFX_AHEAD_STAGES ? calloc(1, sizeof *d) : NULL;
    if (d) d->left = n, d->tag = tag;
    for (int i = 0; i < n; i++) {
        XJob *j = d ? calloc(1, sizeof *j) : NULL;
        if (!j) {
            free(st[i].control), free(st[i].code);
            ahead_stage(d, i, NULL);
            continue;
        }
        *j = (XJob){.stage = st[i].stage, .control = st[i].control, .code = st[i].code, .a = st[i].a,
                    .queue = queue, .raw = 1, .draw = d, .draw_stage = i};
        plat_mutex_lock(&X.lock);
        int run = workers_run();
        if (run) queue_put(j), plat_cond_signal(&X.work);
        plat_mutex_unlock(&X.lock);
        if (!run) job_free(j);
    }
}

void gfx_shader_ahead(GfxAheadStage *st, int n) { raw_queue(st, n, XQ_AHEAD, -1); }
void gfx_shader_known(GfxAheadStage *st, int n, int tag) { raw_queue(st, n, XQ_KNOWN, tag); }

_Static_assert(GFX_ANSWERS_PACKED == GS_ANS_PACKED, "the recorded answers' size");
void gfx_shader_answers_unpack(const uint8_t packed[GFX_ANSWERS_PACKED], GfxShaderAnswers *a) { unpack_geometry_answers(packed, a); }

int gfx_shader_code_hash(int stage, const uint8_t *control, const uint8_t *code, uint64_t code_size, uint8_t out[32]) {
    Req r;
    if (!req_init(&r, stage, control, code, code_size, NULL, NULL)) return 0;
    memcpy(out, r.code_hash, 32);
    return 1;
}

uint64_t gfx_shader_async_done(void) { return (uint64_t)n_async; }

void gfx_shader_counts(uint64_t *keys, uint64_t *translated) { *keys = (uint64_t)n_keys, *translated = (uint64_t)n_xlated; }

const uint8_t *gfx_shader_key(const GfxShader *s) { return s->key; }

const uint8_t *gfx_shader_input_id(const GfxShader *s) { return s->iid; }

// By input id: memory, then the disk cache under the current translator, then (xlate 1) a translation from the stored
// inputs. NULL when none has it; a failed translation is counted as a failure.
const GfxShader *gfx_shader_load_input(const uint8_t iid[32], int xlate) {
    paths();
    if (!cache_dir[0]) return NULL;
    uint8_t key[32];
    key_of_input(iid, key);
    GfxShader *s = mem_find(key);
    if (s) return input_matches_cached(s, iid) ? s : NULL;
    if ((s = input_disk_load(key, iid))) return mem_insert(s);
    Inputs in;
    if (!xlate || !in_load(iid, &in)) return NULL;
    const GfxShader *t = gfx_shader_get(in.stage, in.control, in.code, in.length, in.c1, &in.a);
    free(in.buf);
    // A changed stored input may resolve successfully under a different name.
    // This lookup promises the requested input, not another cached translation.
    return t && !memcmp(t->iid, iid, 32) ? t : NULL;
}

// From the disk cache only, as a shader the caller owns and releases with gfx_shader_release_private (the boot library
// prebuild warms the driver's pipeline cache with it without keeping 40 KB per shader in memory). When the memory
// cache has it, that entry is returned with *owned 0 and must not be released. NULL when not cached.
const GfxShader *gfx_shader_load_private(const uint8_t iid[32], int *owned) {
    *owned = 0;
    paths();
    if (!cache_dir[0]) return NULL;
    uint8_t key[32];
    key_of_input(iid, key);
    GfxShader *s = mem_find(key);
    if (s) return input_matches_cached(s, iid) ? s : NULL;
    if ((s = input_disk_load(key, iid))) *owned = 1;
    return s;
}

void gfx_shader_release_private(const GfxShader *s) {
    if (s) shader_free((GfxShader *)s);
}

// ---- boot prewarm (gfx_shader_prewarm)

typedef struct {
    const uint8_t (*named)[32];                            // loaded into memory, results in out
    size_t n_named;
    const GfxShader **out;
    uint8_t (*other)[32];                                  // other stored inputs: translated when not cached, not loaded
    size_t n_other;
    volatile int64_t next, done;
    volatile int32_t missing, other_cached;
} Warm;

static void warm_worker(void *arg) {
    Warm *w = arg;
    t_background = t_files_here = 1;
    for (;;) {
        size_t i = (size_t)plat_inc64(&w->next) - 1;
        if (i >= w->n_named + w->n_other) return;
        if (i < w->n_named) {
            if (!(w->out[i] = gfx_shader_load_input(w->named[i], 1))) plat_inc32(&w->missing);
        } else {
            const uint8_t *iid = w->other[i - w->n_named];
            uint8_t key[32];
            char hex[65], p[PATH_CAP + 80];
            key_of_input(iid, key);
            key_hex(key, hex);
            snprintf(p, PATH_CAP + 80, "%s/%s.spv", cache_dir, hex);
            if (pack_find(PACK_SPV, key) || file_exists(p)) plat_inc32(&w->other_cached);
            else gfx_shader_load_input(iid, 1);
        }
        plat_inc64(&w->done);
    }
}

static int iid_cmp(const void *x, const void *y) { return memcmp(x, y, 32); }

typedef struct {
    const uint8_t (*named)[32];
    size_t n_named, n, cap;
    uint8_t (*v)[32];
} InList;

static int in_collect(const char *file, void *ctx) {
    InList *l = ctx;
    char name[80];
    uint8_t iid[32];
    if (strlen(file) != 67) return 1;                      // 64 hex digits + ".in"
    memcpy(name, file, 64);
    name[64] = 0;
    if (!hex32(name, iid) || (l->n_named && bsearch(iid, l->named, l->n_named, 32, iid_cmp))) return 1;
    if (l->n == l->cap) {
        size_t c = l->cap ? l->cap * 2 : 1024;
        uint8_t (*t)[32] = realloc(l->v, c * 32);
        if (!t) return 0;
        l->v = t, l->cap = c;
    }
    memcpy(l->v[l->n++], iid, 32);
    return 1;
}

// The stored inputs not in named (sorted): ids parsed from the in/ file names.
static size_t other_inputs(const uint8_t (*named)[32], size_t n_named, uint8_t (**out)[32]) {
    char dir[PATH_CAP + 80];
    snprintf(dir, sizeof dir, "%s/in", cache_dir);
    InList l = {.named = named, .n_named = n_named};
    char name[68];
    for (uint32_t i = 0; i < pack_n; i++) {   // the packed inputs, under the name their loose file would have
        if (pack_ix[i].kind != PACK_IN) continue;
        key_hex(pack_ix[i].name, name);
        memcpy(name + 64, ".in", 4);
        if (!in_collect(name, &l)) break;
    }
    plat_file_list(dir, ".in", in_collect, &l);   // in_store writes no loose file for a packed input: no duplicates
    return *out = l.v, l.n;
}

void gfx_shader_prewarm(const uint8_t (*iids)[32], size_t n, const GfxShader **out, int threads, int procs) {
    paths();
    double t0 = (double)plat_now_ms();
    memset(out, 0, n * sizeof *out);
    if (!cache_dir[0]) return;
    uint64_t xl0 = (uint64_t)n_xlated, fail0 = (uint64_t)n_failures;
    uint8_t (*sorted)[32] = n ? malloc(n * 32) : NULL;
    if (sorted) memcpy(sorted, iids, n * 32), qsort(sorted, n, 32, iid_cmp);
    Warm w = {.named = iids, .n_named = n, .out = out};
    w.n_other = other_inputs(sorted, sorted ? n : 0, &w.other);
    free(sorted);
    size_t total = w.n_named + w.n_other;
    threads = threads < 1 ? 1 : threads > 64 ? 64 : threads;
    if ((size_t)threads > total) threads = (int)(total ? total : 1);
    svc_set_limit(procs);
    PlatThread *t[64];
    int k = 0;
    for (int i = 0; i < threads; i++)
        if ((t[k] = plat_thread_new(warm_worker, &w, "shader prewarm"))) k++;
    if (!k) warm_worker(&w);
    for (int m = 0; m < k; m++)
        while (!plat_thread_join_ns(t[m], 2000000000u))
            rt_log("gfx_shader: prewarm: %lld of %zu shaders, %llu translated, %.0f ms", (long long)w.done, total,
                   (unsigned long long)((uint64_t)n_xlated - xl0), (double)plat_now_ms() - t0);
    svc_set_limit(svc_runtime_limit());
    rt_log("gfx_shader: prewarm: %zu shaders named by pipeline keys (%ld not available), %zu other stored inputs (%ld "
           "cached); %llu translated, %llu failed, with up to %d translators and %d threads, in %.0f ms", w.n_named,
           (long)w.missing, w.n_other, (long)w.other_cached, (unsigned long long)((uint64_t)n_xlated - xl0),
           (unsigned long long)((uint64_t)n_failures - fail0), procs, k, (double)plat_now_ms() - t0);
    free(w.other);
}
// ---- SPIR-V trimming. A shader's SPIR-V is read only while pipelines are built from it (vk_pipeline.c, the shader
// probes), and once a scene's pipelines exist most modules sit unread: hundreds of MiB of host memory. A low-priority
// thread drops the module of a shader unread for SPIRV_IDLE_MS, after reading the same bytes back from the pack or its
// loose file (so a later read gets exactly them), and gfx_shader_spirv reads it back when it is asked for again. A
// caller keeps the returned pointer only while it builds one pipeline, so the dropped buffer is freed SPIRV_GRACE_MS
// later, not at once. The reflection, layout and every other field stay. TOTK_SPIRV_TRIM=0 turns it off.
#define SPIRV_IDLE_MS 60000u
#define SPIRV_GRACE_MS 30000u
#define SPIRV_SCAN_MS 10000u
#define SPIRV_MIN_BYTES 4096u                              // smaller modules are not worth a file read

typedef struct Retired { struct Retired *next; uint32_t *spirv; uint64_t at_ms, bytes; } Retired;
static struct {
    PlatMutex lock;                                        // read-backs, and the retired list
    Retired *retired;
    volatile int64_t trimmed, trimmed_bytes, read_back, resident_bytes, calls;
    int started, off;
    void *volatile caller[8];                              // the first callers of gfx_shader_spirv, and their calls
    volatile int64_t caller_calls[8];
} T = {PLAT_MUTEX_INIT};

static uint8_t *spirv_read(const uint8_t key[32], int from, uint64_t *size) {
    char hex[65], p[PATH_CAP + 80];
    key_hex(key, hex);
    snprintf(p, PATH_CAP + 80, "%s/%s.spv", cache_dir, hex);
    uint8_t *spv = from == 1 ? (pack_n ? pack_read(PACK_SPV, key, size) : NULL) : read_file(p, size);
    uint32_t magic = 0;
    if (spv && *size >= 20) memcpy(&magic, spv, 4);
    if (spv && (*size % 4 || magic != 0x07230203)) free(spv), spv = NULL;
    return spv;
}

static void spirv_trim_pass(void) {
    uint64_t now = plat_now_ms();
    plat_mutex_lock(&T.lock);
    for (Retired **r = &T.retired; *r;) {
        if (now - (*r)->at_ms < SPIRV_GRACE_MS) { r = &(*r)->next; continue; }
        Retired *dead = *r;
        *r = dead->next;
        free(dead->spirv), free(dead);
    }
    plat_mutex_unlock(&T.lock);
    enum { BATCH = 256 };
    GfxShader *pick[BATCH];
    int n = 0;
    int64_t resident = 0;
    plat_mutex_lock_shared(&cache_lock);
    uint64_t gen = cache_gen;
    for (int i = 0; i < BUCKETS; i++)
        for (GfxShader *s = buckets[i]; s; s = s->next) {
            if (!__atomic_load_n(&s->spirv, __ATOMIC_ACQUIRE)) continue;
            resident += (int64_t)s->words * 4;
            if (n < BATCH && s->words * 4 >= SPIRV_MIN_BYTES &&
                now - __atomic_load_n(&s->used_ms, __ATOMIC_RELAXED) >= SPIRV_IDLE_MS)
                pick[n++] = s;
        }
    plat_mutex_unlock_shared(&cache_lock);
    __atomic_store_n(&T.resident_bytes, resident, __ATOMIC_RELAXED);
    for (int i = 0; i < n; i++) {
        GfxShader *s = pick[i];
        plat_mutex_lock_shared(&cache_lock);   // held for one entry at a time: inserts wait at most one file read
        if (cache_gen != gen) {
            plat_mutex_unlock_shared(&cache_lock);
            break;
        }
        uint32_t *cur = __atomic_load_n(&s->spirv, __ATOMIC_ACQUIRE);
        for (int from = 1; cur && from <= 2; from++) {
            uint64_t size = 0;
            uint8_t *disk = spirv_read(s->key, from, &size);
            int same = disk && size == s->words * 4 && !memcmp(disk, cur, size);
            free(disk);
            if (!same) continue;
            Retired *r = malloc(sizeof *r);
            if (!r) break;
            s->spirv_from = (uint8_t)from;
            // A read since the pick keeps the module: it may be building a pipeline right now.
            if (plat_now_ms() - __atomic_load_n(&s->used_ms, __ATOMIC_RELAXED) < SPIRV_IDLE_MS ||
                !__atomic_compare_exchange_n(&s->spirv, &cur, NULL, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                free(r);
                break;
            }
            *r = (Retired){.spirv = cur, .at_ms = plat_now_ms(), .bytes = s->words * 4};
            plat_mutex_lock(&T.lock);
            r->next = T.retired, T.retired = r;
            plat_mutex_unlock(&T.lock);
            plat_inc64(&T.trimmed);
            __atomic_add_fetch(&T.trimmed_bytes, (int64_t)r->bytes, __ATOMIC_RELAXED);
            break;
        }
        plat_mutex_unlock_shared(&cache_lock);
    }
    static uint64_t last_log;
    if (now - last_log >= 60000) {
        last_log = now;
        char who[256] = "";
        for (int i = 0, at = 0; i < 8 && T.caller[i] && at < (int)sizeof who - 40; i++)
            at += snprintf(who + at, sizeof who - (size_t)at, " %p:%lld", T.caller[i], (long long)T.caller_calls[i]);
        rt_log("gfx_shader: SPIR-V in memory %.1f MiB, %d idle %u s this pass; %lld modules dropped (%.1f MiB), %lld read "
               "back; %lld reads so far, by%s (TOTK_SPIRV_TRIM=0 keeps them)", resident / 1048576.0, n,
               SPIRV_IDLE_MS / 1000, (long long)T.trimmed, T.trimmed_bytes / 1048576.0, (long long)T.read_back,
               (long long)T.calls, who);
    }
}

static void spirv_trim_main(void *arg) {
    (void)arg;
    plat_thread_priority(PLAT_PRIO_LOWEST);
    for (;;) {
        plat_sleep_ms(SPIRV_SCAN_MS);
        spirv_trim_pass();
    }
}

static void spirv_trim_start(void) {
    if (__atomic_load_n(&T.started, __ATOMIC_ACQUIRE)) return;
    plat_mutex_lock(&T.lock);
    if (!T.started) {
        const char *e = cfg_get("TOTK_SPIRV_TRIM");
        T.off = e && !strcmp(e, "0");
        if (!T.off && !plat_thread_spawn(spirv_trim_main, NULL, "spirv trim", 0)) T.off = 1;
        __atomic_store_n(&T.started, 1, __ATOMIC_RELEASE);
    }
    plat_mutex_unlock(&T.lock);
}

const uint32_t *gfx_shader_spirv(const GfxShader *cs, uint64_t *words) {
    GfxShader *s = (GfxShader *)cs;   // used_ms and a read-back are bookkeeping; the module's bytes do not change
    if (words) *words = s->words;
    __atomic_store_n(&s->used_ms, plat_now_ms(), __ATOMIC_RELAXED);
    plat_inc64(&T.calls);
    void *from = __builtin_return_address(0);
    for (int i = 0; i < 8; i++) {   // diagnostic: who keeps modules from going idle
        void *seen = __atomic_load_n(&T.caller[i], __ATOMIC_RELAXED);
        if (!seen && __atomic_compare_exchange_n(&T.caller[i], &seen, from, 0, __ATOMIC_RELAXED, __ATOMIC_RELAXED))
            seen = from;
        if (seen == from) {
            plat_inc64(&T.caller_calls[i]);
            break;
        }
    }
    uint32_t *w = __atomic_load_n(&s->spirv, __ATOMIC_ACQUIRE);
    if (w) return w;
    plat_mutex_lock(&T.lock);
    w = __atomic_load_n(&s->spirv, __ATOMIC_ACQUIRE);
    if (!w) {
        uint64_t size = 0;
        uint8_t *disk = spirv_read(s->key, s->spirv_from, &size);
        // The bytes were compared when the module was dropped; a cache file gone or changed since is a broken cache.
        if (!disk || size != s->words * 4)
            rt_fatal("gfx_shader: the SPIR-V of a dropped shader module cannot be read back from the shader cache (%s); "
                     "TOTK_SPIRV_TRIM=0 keeps modules in memory", s->spirv_from == 1 ? "pack" : "loose file");
        w = (uint32_t *)disk;
        __atomic_store_n(&s->spirv, w, __ATOMIC_RELEASE);
        plat_inc64(&T.read_back);
    }
    plat_mutex_unlock(&T.lock);
    return w;
}

uint64_t gfx_shader_words(const GfxShader *s) { return s->words; }
int gfx_shader_stage(const GfxShader *s) { return s->stage; }
const GfxShaderGeometry *gfx_shader_geometry(const GfxShader *s) { return s->stage == GFX_STAGE_GS ? &s->geometry : NULL; }

int gfx_shader_resources(const GfxShader *s, int kind, const GfxShaderRes **res) {
    if (kind < 0 || kind >= GFX_RES_KINDS) return 0;
    if (res) *res = s->res[kind];
    return s->nres[kind];
}

const Nvn2C0Layout *gfx_shader_c0_layout(const GfxShader *s) { return s && s->has_c0 ? &s->c0 : NULL; }

// The slots of the use mask: answers outside it select the same translation (mask_answers), so a caller may leave
// their texture and image types zero. Parses the reflection: callers keep the result.
uint32_t gfx_shader_slot_mask(const GfxShader *s) { return use_of(s).slots; }

uint32_t gfx_shader_inputs(const GfxShader *s, GfxShaderIo io[32]) {
    if (io) memcpy(io, s->in, sizeof s->in);
    return s->in_mask;
}

uint32_t gfx_shader_outputs(const GfxShader *s, GfxShaderIo io[32]) {
    if (io) memcpy(io, s->out, sizeof s->out);
    return s->out_mask;
}

void gfx_shader_local_size(const GfxShader *s, uint32_t local[3]) { memcpy(local, s->local, sizeof s->local); }

// ---- answers met in play
// The translated-shader key includes the answers a draw's state implies, so a translation made without play (the
// census) does not match the keys play asks for. Every (program, answers) that a gfx_shader_get* call resolves is
// recorded next to pipeline-keys.bin, so the first-start preparation (Task 2.6, here the TOTK_TEST_PREPARE_SHADERS hook)
// translates exactly the variants play needs, from these files alone:
//   shader-answers.bin  "TOTKSANS", version, record size; records: stage (u32), code hash, input id, packed full answers,
//                       GS input selector (v2), priority. One record per input id: answers outside the shader's use
//                       mask do not change its SPIR-V, are out of its input id and cache key (mask_answers) and so do
//                       not make records of their own (a fight run meets 4126 full pairs, 1238 input ids). The full
//                       answers are kept so a translator with a wider mask still gets them. Under a new translator
//                       the masks, hence the input ids, are new, and play appends records for them.
//   shader-programs.bin "TOTKSPRG", version, 0; records: stage, length, c1 length (u32 each), code hash, control section,
//                       code[length], c1. One per code hash; written before the answers that name it. Game content:
//                       it stays in the ignored pipeline cache directory.
// A file with another header is rewritten; a torn tail (killed process) is cut off at open.
#define ANS_VERSION 2                                     // independent GS input selector; readers retain version 1
#define ANS_PACKED GS_ANS_PACKED
#define ANS_REC (4 + 32 + 32 + ANS_PACKED + 1)
#define ANS_REC_V1 (4 + 32 + 32 + ANSWERS_PACKED + 1)
#define PRG_VERSION 1
#define PRG_HEAD (12 + 32 + CONTROL_SIZE)
typedef struct { char magic[8]; uint32_t version, rec_size; } RecHeader;
typedef struct { uint64_t *v; uint32_t cap, n; } Set64;    // open addressing, 0 empty
typedef struct { uint8_t *p; size_t n, cap; } Bytes;

static struct {
    PlatMutex lock;
    volatile int32_t on;
    char ans_path[PATH_CAP], prg_path[PATH_CAP];
    Set64 pairs, progs;                                    // input ids, code hashes seen (in the files or this run)
    Bytes ans, prg;                                        // pending
    uint64_t pairs_new;                                    // added this run
} RC = {PLAT_MUTEX_INIT};

static int set_add(Set64 *s, uint64_t h) {                 // 1 if new
    h = h ? h : 1;
    if ((s->n + 1) * 2 > s->cap) {
        uint32_t cap = s->cap ? s->cap * 2 : 4096;
        uint64_t *t = calloc(cap, sizeof *t);
        if (!t) return 0;
        for (uint32_t i = 0; i < s->cap; i++)
            if (s->v[i]) {
                uint32_t j = (uint32_t)s->v[i] & (cap - 1);
                while (t[j]) j = (j + 1) & (cap - 1);
                t[j] = s->v[i];
            }
        free(s->v), s->v = t, s->cap = cap;
    }
    uint32_t j = (uint32_t)h & (s->cap - 1);
    for (; s->v[j]; j = (j + 1) & (s->cap - 1))
        if (s->v[j] == h) return 0;
    s->v[j] = h, s->n++;
    return 1;
}

static int bytes_put(Bytes *b, const void *p, size_t n) {
    if (!n) return 1;
    if (b->n + n > b->cap) {
        size_t cap = b->cap ? b->cap * 2 : 65536;
        while (cap < b->n + n) cap *= 2;
        uint8_t *t = realloc(b->p, cap);
        if (!t) return 0;
        b->p = t, b->cap = cap;
    }
    memcpy(b->p + b->n, p, n), b->n += n;
    return 1;
}

static uint64_t hash8(const uint8_t *sha) {
    uint64_t v;
    memcpy(&v, sha, 8);
    return v;
}

static void unpack_answers(const uint8_t *p, GfxShaderAnswers *a) {
    memset(a, 0, sizeof *a);
    memcpy(a->tex_type, p, 32), p += 32;
    memcpy(a->img_type, p, 32), p += 32;
    memcpy(a->img_format, p, 32), p += 32;
    memcpy(a->attr_type, p, 32), p += 32;
    memcpy(a->frag_out_type, p, 8), p += 8;
    for (int i = 0; i < 3; i++) a->local[i] = (uint16_t)(p[0] | p[1] << 8), p += 2;
    memcpy(&a->shared_bytes, p, 4), p += 4;
    a->depth_minus_w = *p;
}

// Normalize both answer record versions to v2 in memory. The final byte is seed priority, never spare padding.
// Whole legacy records retain every byte and gain a zero selector. A torn final record is the only discarded data.
static int answers_decode(const uint8_t *file, size_t size, uint8_t **body, size_t *n, int *rewrite) {
    *body = NULL, *n = 0, *rewrite = 0;
    if (!size) { *rewrite = 1; return 1; }
    RecHeader h;
    if (size < sizeof h) return 0;
    memcpy(&h, file, sizeof h);
    int legacy = h.version == 1 && h.rec_size == ANS_REC_V1;
    if (memcmp(h.magic, "TOTKSANS", 8) || (!legacy && (h.version != ANS_VERSION || h.rec_size != ANS_REC))) return 0;
    size_t bytes = size - sizeof h, count = bytes / h.rec_size;
    if (count > SIZE_MAX / ANS_REC) return 0;
    uint8_t *out = calloc(count ? count : 1, ANS_REC);
    if (!out) return 0;
    for (size_t i = 0; i < count; i++) {
        const uint8_t *from = file + sizeof h + i * h.rec_size;
        uint8_t *to = out + i * ANS_REC;
        if (legacy) {
            memcpy(to, from, ANS_REC_V1 - 1);
            to[ANS_REC - 1] = from[ANS_REC_V1 - 1];
        } else memcpy(to, from, ANS_REC);
        uint32_t stage;
        memcpy(&stage, to, 4);
        uint8_t input = to[68 + ANSWERS_PACKED];
        if (stage == GFX_STAGE_GS ? (!input || input >= COUNT(geometry_names)) :
            (input || (stage != GFX_STAGE_VS && stage != GFX_STAGE_FS && stage != GFX_STAGE_CS))) {
            free(out);
            return 0;
        }
    }
    *body = out, *n = count * ANS_REC;
    *rewrite = legacy || bytes % h.rec_size;
    return 1;
}

// Read-only users normalize without modifying disk. Recording upgrades atomically before it can append a v2 record;
// an allocation/write/format failure leaves the old file intact and prevents recording into a mixed-version file.
static int answers_read(const char *path, uint8_t **body, size_t *n, int migrate) {
    *body = NULL, *n = 0;
    uint64_t size = 0;
    uint8_t *file = read_file(path, &size);
    if (!file) return 0;
    int rewrite = 0, ok = size <= SIZE_MAX && answers_decode(file, (size_t)size, body, n, &rewrite);
    free(file);
    if (ok && migrate && rewrite) {
        RecHeader h = {{'T','O','T','K','S','A','N','S'}, ANS_VERSION, ANS_REC};
        if (*n > SIZE_MAX - sizeof h) ok = 0;
        uint8_t *out = ok ? malloc(sizeof h + *n) : NULL;
        if (out) {
            memcpy(out, &h, sizeof h);
            if (*n) memcpy(out + sizeof h, *body, *n);
            ok = plat_file_write_atomic(path, out, sizeof h + *n);
            free(out);
        } else ok = 0;
    }
    if (!ok) {
        free(*body), *body = NULL, *n = 0;
        rt_log("gfx_shader: cannot read or upgrade %s; existing answers were retained", path);
    }
    return ok;
}

// Reads a record file's body (after its header) into *body; 0 when absent, and a file with another header is removed.
static int rec_read(const char *path, const char *magic, uint32_t version, uint32_t rec_size, uint8_t **body, size_t *n) {
    *body = NULL, *n = 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    RecHeader h;
    fseek(f, 0, SEEK_END);
    long len = ftell(f);
    fseek(f, 0, SEEK_SET);
    int ok = len >= (long)sizeof h && fread(&h, sizeof h, 1, f) == 1 && !memcmp(h.magic, magic, 8) &&
             h.version == version && h.rec_size == rec_size;
    if (ok && len > (long)sizeof h) {
        *n = (size_t)len - sizeof h;
        ok = (*body = malloc(*n)) && fread(*body, 1, *n, f) == *n;
    }
    fclose(f);
    if (!ok) {
        free(*body), *body = NULL, *n = 0;
        if (len > 0) rt_log("gfx_shader: %s has another format or version; it is rewritten", path), remove(path);
    }
    return ok;
}

// Walks shader-programs.bin records; returns the byte length of the whole records. fn may be NULL.
static size_t prg_walk(const uint8_t *b, size_t n, void (*fn)(const uint8_t *rec, void *ctx), void *ctx) {
    size_t o = 0;
    while (n - o >= PRG_HEAD) {
        uint32_t len, c1;
        memcpy(&len, b + o + 4, 4), memcpy(&c1, b + o + 8, 4);
        size_t size = PRG_HEAD + (size_t)len + c1;
        if (len > (64u << 20) || c1 > len || size > n - o) break;
        if (fn) fn(b + o, ctx);
        o += size;
    }
    return o;
}

static void prg_seen(const uint8_t *rec, void *ctx) { set_add(ctx, hash8(rec + 12)); }

static void truncate_to(const char *path, size_t size) {
    if (!plat_file_truncate(path, size)) return;
    rt_log("gfx_shader: %s had a torn tail; cut to %zu bytes", path, size);
}

void gfx_shader_record_at(const char *keys_path) {
    if (!keys_path || !keys_path[0] || RC.on) return;
    plat_mutex_lock(&RC.lock);
    const char *slash = strrchr(keys_path, '\\'), *fs = strrchr(keys_path, '/');
    if (fs > slash) slash = fs;
    int dir = slash ? (int)(slash + 1 - keys_path) : 0;
    snprintf(RC.ans_path, sizeof RC.ans_path, "%.*sshader-answers.bin", dir, keys_path);
    snprintf(RC.prg_path, sizeof RC.prg_path, "%.*sshader-programs.bin", dir, keys_path);
    uint8_t *b;
    size_t n;
    if (answers_read(RC.ans_path, &b, &n, 1)) {
        for (size_t o = 0; o + ANS_REC <= n; o += ANS_REC) set_add(&RC.pairs, hash8(b + o + 36));
    } else if (file_exists(RC.ans_path)) {
        plat_mutex_unlock(&RC.lock);
        return;                                          // do not append a different format after a failed migration
    }
    free(b);
    if (rec_read(RC.prg_path, "TOTKSPRG", PRG_VERSION, 0, &b, &n)) {
        size_t whole = prg_walk(b, n, prg_seen, &RC.progs);
        if (whole != n) truncate_to(RC.prg_path, sizeof(RecHeader) + whole);
    }
    free(b);
    rt_log("gfx_shader: recording answers met in play to %s (%u records, %u programs recorded before)", RC.ans_path,
           RC.pairs.n, RC.progs.n);
    plat_xchg32(&RC.on, 1);
    plat_mutex_unlock(&RC.lock);
}

// A get resolved (r, a) to s: queue the record when its input id is new, and its program when new. Cost: a set
// lookup under a lock per call; gets happen per (program, answers) change in vk_exec_draw's shader table, not per draw.
static void ans_note(const Req *r, int stage, const uint8_t *control, const uint8_t *code, const GfxShaderAnswers *a,
                     const GfxShader *s) {
    if (!RC.on) return;
    if (nvn_geometry_control_get(control, CONTROL_SIZE, code, r->length, NULL) < 0) return;
    uint32_t st = (uint32_t)stage;
    plat_mutex_lock(&RC.lock);
    if (set_add(&RC.pairs, hash8(s->iid))) {
        uint8_t rec[ANS_REC] = {0};
        memcpy(rec, &st, 4), memcpy(rec + 4, r->code_hash, 32), memcpy(rec + 36, s->iid, 32);
        pack_geometry_answers(rec + 68, a);
        if (set_add(&RC.progs, hash8(r->code_hash))) {
            uint32_t head[3] = {st, r->length, r->c1_len};
            bytes_put(&RC.prg, head, 12), bytes_put(&RC.prg, r->code_hash, 32);
            bytes_put(&RC.prg, control, CONTROL_SIZE), bytes_put(&RC.prg, code, r->length);
            bytes_put(&RC.prg, r->c1, r->c1_len);
        }
        bytes_put(&RC.ans, rec, sizeof rec);
        RC.pairs_new++;
    }
    plat_mutex_unlock(&RC.lock);
}

static int rec_append(const char *path, const char *magic, uint32_t version, uint32_t rec_size, const Bytes *b) {
    FILE *f = fopen(path, "ab");
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    int ok = 1;
    if (ftell(f) == 0) {
        RecHeader h = {{0}, version, rec_size};
        memcpy(h.magic, magic, 8);
        ok = fwrite(&h, sizeof h, 1, f) == 1;
    }
    ok = ok && fwrite(b->p, 1, b->n, f) == b->n;
    return !fclose(f) && ok;
}

static PlatMutex rec_io = PLAT_MUTEX_INIT;   // the record files: appends in order, no read during an append

void gfx_shader_record_flush(int force) {
    static volatile int64_t last;
    int64_t now = (int64_t)plat_now_ms();
    if (!RC.on || (!force && now - last < 2000)) return;
    last = now;
    // The files are written outside RC.lock, which the render thread takes to record a new answer.
    plat_mutex_lock(&rec_io);
    plat_mutex_lock(&RC.lock);
    Bytes ans = RC.ans, prg = RC.prg;
    RC.ans = (Bytes){0}, RC.prg = (Bytes){0};
    uint64_t total = RC.pairs.n, added = RC.pairs_new;
    plat_mutex_unlock(&RC.lock);
    if (prg.n && !rec_append(RC.prg_path, "TOTKSPRG", PRG_VERSION, 0, &prg)) rt_log("gfx_shader: cannot write %s", RC.prg_path);
    if (ans.n && !rec_append(RC.ans_path, "TOTKSANS", ANS_VERSION, ANS_REC, &ans)) rt_log("gfx_shader: cannot write %s", RC.ans_path);
    plat_mutex_unlock(&rec_io);
    if (ans.n) rt_log("gfx_shader: answers: %zu new records appended (%llu new this run, %llu recorded)", ans.n / ANS_REC,
                      (unsigned long long)added, (unsigned long long)total);
    free(ans.p), free(prg.p);
}

// ---- translators kept ready
// A translator that just started takes 200 ms for its first shader on a fast PC, and more on others: a .NET process
// starts and compiles its own code as it goes. One that has translated a few takes 1 to 20 ms. In a game whose shaders
// are all prepared none runs, so the first new effect waited for that start (250 to 430 ms in players' logs, whatever the
// graphics card; GitHub #129). A background thread starts READY_CHILDREN of them when the game registers its first
// program, and has each translate a few of the programs met in earlier sessions, whose results are thrown away. One of
// them is kept for the threads the picture waits for: the workers' jobs never take it. The first session has no earlier
// programs: the first few the game registers (ready_offer) take their place.
#define READY_CHILDREN 3                                   // at most; two workers' and the waiting thread's own
#define READY_SHADERS 3                                    // of each stage
typedef struct { int stage; uint32_t length, c1_len, off; } ReadyPrg;   // off: the record's control section
static struct {
    PlatMutex lock;
    PlatCond more;
    volatile int32_t want;                                 // ready_main has no records and collects programs
    Bytes rec;                                             // as in shader-programs.bin, without the header
    int n;
} RO = {PLAT_MUTEX_INIT, PLAT_COND_INIT};

// A lowered program the game registers, kept when the first session still collects some.
static void ready_offer(int stage, const uint8_t *control, const uint8_t *code, const Req *r) {
    if (!__atomic_load_n(&RO.want, __ATOMIC_ACQUIRE) || r->length < 2048 || r->length > 24576) return;
    plat_mutex_lock(&RO.lock);
    if (RO.want && RO.n < READY_SHADERS) {
        uint32_t h[3] = {(uint32_t)stage, r->length, r->c1_len};
        bytes_put(&RO.rec, h, 12), bytes_put(&RO.rec, r->code_hash, 32), bytes_put(&RO.rec, control, CONTROL_SIZE);
        bytes_put(&RO.rec, code, r->length), bytes_put(&RO.rec, r->c1, r->c1_len);
        RO.n++;
        plat_cond_signal(&RO.more);
    }
    plat_mutex_unlock(&RO.lock);
}

// Waits for READY_SHADERS programs, at most a minute. Takes the records.
static uint8_t *ready_collect(size_t *n) {
    uint64_t end = plat_now_ms() + 60000;
    plat_mutex_lock(&RO.lock);
    __atomic_store_n(&RO.want, 1, __ATOMIC_RELEASE);
    while (RO.n < READY_SHADERS && plat_now_ms() < end) plat_cond_wait_ms(&RO.more, &RO.lock, 1000);
    __atomic_store_n(&RO.want, 0, __ATOMIC_RELEASE);
    uint8_t *rec = RO.rec.p;
    *n = RO.rec.n;
    RO.rec = (Bytes){0};
    plat_mutex_unlock(&RO.lock);
    return rec;
}

// READY_SHADERS programs of each stage, of a middling size: large enough to use much of the translator's code, small
// enough to take it milliseconds. rec: the file's bytes after its header.
static int ready_pick(const uint8_t *rec, size_t n, ReadyPrg out[3 * READY_SHADERS]) {
    static const int stages[3] = {GFX_STAGE_VS, GFX_STAGE_FS, GFX_STAGE_CS};
    int k = 0;
    for (int st = 0; st < 3; st++) {
        int had = k;
        for (int pass = 0; pass < 2 && k - had < READY_SHADERS; pass++)   // first those of 4 to 24 KiB, then any
            for (size_t at = 0; at + PRG_HEAD <= n && k - had < READY_SHADERS;) {
                uint32_t h[3];
                memcpy(h, rec + at, 12);
                if (h[1] > n || h[2] > n || at + PRG_HEAD + h[1] + h[2] > n) break;
                int middling = h[1] >= 4096 && h[1] <= 24576;
                if ((int)h[0] == stages[st] && middling != pass && h[1] <= 65536)
                    out[k++] = (ReadyPrg){(int)h[0], h[1], h[2], (uint32_t)(at + 12 + 32)};
                at += PRG_HEAD + (size_t)h[1] + h[2];
            }
    }
    return k;
}

// One translation on child v, its files deleted. 0 when there was no answer; whether it succeeded does not matter.
static int ready_one(Svc *v, int slot, const uint8_t *rec, const ReadyPrg *p) {
    const uint8_t *control = rec + p->off, *code = control + CONTROL_SIZE, *c1 = code + p->length;
    GfxShaderAnswers a;
    Req r;
    memset(&a, 0, sizeof a);
    memset(a.tex_type, GFX_TEX_BUFFER, sizeof a.tex_type);
    if (p->stage == GFX_STAGE_CS)
        for (int k = 0; k < 3; k++) {
            uint32_t l;
            memcpy(&l, control + 0x748 + 4 * k, 4);
            a.local[k] = (uint16_t)(l ? l : 1);
        }
    if (!req_init(&r, p->stage, control, code, p->length, c1, &a)) return 1;
    int got = ASK_GOT;
    char name[32], path[PATH_CAP + 80], reply[LINE_MAX_LEN];
    uint64_t skip = p->stage == GFX_STAGE_CS ? 0 : CODE_SKIP;
    snprintf(name, sizeof name, "ready-%d", slot);
    snprintf(path, sizeof path, "%s/%s.code", cache_dir, name);
    char *req = malloc(2 * PATH_CAP * 6 + 2 * (size_t)r.c1_len + 8192);
    if (req && write_file(path, code + skip, (size_t)(r.length - skip))) {
        build_request(req, name, r.stage_name, path, r.c1, r.c1_len, &a, control);
        got = svc_ask(v, req, name, 0, reply, sizeof reply);
    }
    free(req);
    static const char *const ext[3] = {"code", "spv", "res.json"};
    for (int i = 0; i < 3; i++) {
        snprintf(path, sizeof path, "%s/%s.%s", cache_dir, name, ext[i]);
        plat_file_delete(path);
    }
    return got == ASK_GOT;
}

// A free slot without a child, taken as svc_get takes one; NULL when READY_CHILDREN run already, and in an outage. spare:
// the waiting thread's own, however many the workers run (in the first session they started theirs at the first guesses).
static Svc *ready_slot(int *slot, int spare) {
    Svc *v = NULL;
    plat_mutex_lock(&S.lock);
    if (!S.limit) S.limit = svc_runtime_limit();
    int all = S.limit + SVC_SPARE, most = spare || all < READY_CHILDREN ? all : READY_CHILDREN;
    for (int i = 0; i < MAX_SVC && !v && !S.outage && svc_used() < most; i++)
        if (!S.s[i].busy && !S.s[i].child) v = &S.s[i], *slot = i;
    if (v) v->busy = 1, v->spare = !svc_spares(), S.warming++, svc_raise(v, 0);
    plat_mutex_unlock(&S.lock);
    return v;
}

static void ready_main(void *arg) {                        // at normal priority: on Linux its children would inherit less
    (void)arg;
    t_background = 1;
    paths();
    uint64_t n = 0;
    RecHeader h;
    ReadyPrg pick[3 * READY_SHADERS];
    uint8_t *f = RC.on && cache_dir[0] ? read_file(RC.prg_path, &n) : NULL;
    const uint8_t *rec = f + sizeof h;
    if (f && n > sizeof h) memcpy(&h, f, sizeof h);
    int shaders = f && n > sizeof h && !memcmp(h.magic, "TOTKSPRG", 8) && h.version == PRG_VERSION
                      ? ready_pick(rec, (size_t)n - sizeof h, pick) : 0, earlier = shaders, started = 0, slot = 0;
    if (!shaders && cache_dir[0]) {
        size_t got = 0;
        free(f);
        rec = f = ready_collect(&got);
        shaders = f ? ready_pick(rec, got, pick) : 0;
    }
    uint64_t t0 = plat_now_ms();
    if (shaders) mkdir_p(cache_dir);
    for (Svc *v; shaders && (v = ready_slot(&slot, !earlier));) {
        int dead = 0;
        for (int i = 0; i < shaders && !dead; i++) dead = !ready_one(v, slot, rec, &pick[i]);
        started += !dead;
        plat_mutex_lock(&S.lock);
        S.warming--;
        plat_mutex_unlock(&S.lock);
        svc_put(v);
        if (dead || !earlier) break;                       // svc_ask has said why
    }
    free(f);
    if (started)
        rt_log("gfx_shader: %d translators ready after %llu ms, warmed with %d programs of %s", started,
               (unsigned long long)(plat_now_ms() - t0), shaders, earlier ? "earlier sessions" : "this session");
}

void gfx_shader_ready_start(void) {
    static volatile int32_t once;
    if (!plat_xchg32(&once, 1)) plat_thread_spawn(ready_main, NULL, "xlate ready", 0);
}

// ---- preparation from record files: the answers met in play (TOTK_TEST_PREPARE_SHADERS=1) or the seed that
// tools/prepare_shaders.py writes from the MacNativeGames shader list (totk.exe --prepare-shaders). Both use the record
// layouts above; a seed record has a zero input id (the use mask, hence the id, is the translator's to find) and its
// pad byte holds the list priority (0 title, 1 warm-up, 2 rest).
typedef struct { const uint8_t *rec; } PrgIdx;
typedef struct { PrgIdx *idx; size_t n; } PrgList;
typedef struct {
    PrgList progs;
    const uint8_t *ans;
    size_t n_ans;
    uint8_t (*iid)[32];                                    // per answers record: the resolved input id, zero on failure
    volatile int64_t next, done, missing, failed;
} Prep;

static int prg_cmp(const void *x, const void *y) { return memcmp(((const PrgIdx *)x)->rec + 12, ((const PrgIdx *)y)->rec + 12, 32); }

static void prg_collect(const uint8_t *rec, void *ctx) {
    PrgList *l = ctx;
    l->idx[l->n++].rec = rec;
}

static void prep_worker(void *arg) {
    Prep *p = arg;
    t_background = t_files_here = 1;
    for (;;) {
        size_t i = (size_t)plat_inc64(&p->next) - 1;
        if (i >= p->n_ans) return;
        const uint8_t *r = p->ans + i * ANS_REC;
        uint8_t key_rec[12 + 32];
        memcpy(key_rec + 12, r + 4, 32);
        PrgIdx k = {key_rec}, *e = bsearch(&k, p->progs.idx, p->progs.n, sizeof k, prg_cmp);
        if (!e) {
            plat_inc64(&p->missing), plat_inc64(&p->done);
            continue;
        }
        uint32_t st, len;
        memcpy(&st, e->rec, 4), memcpy(&len, e->rec + 4, 4);
        const uint8_t *control = e->rec + 44, *code = control + CONTROL_SIZE, *c1 = code + len;
        GfxShaderAnswers a;
        unpack_geometry_answers(r + 68, &a);
        uint32_t answer_stage;
        memcpy(&answer_stage, r, 4);
        if (answer_stage != st) {
            plat_inc64(&p->failed), plat_inc64(&p->done);
            continue;
        }
        if (!memcmp(control + NVN_GEOMETRY_CONTROL_OFFSET, "TKGSMETA", 8)) {
            Req rebuilt;
            if (!req_init(&rebuilt, (int)st, control, code, len, c1, &a) ||
                memcmp(rebuilt.code_hash, e->rec + 12, 32)) {
                plat_inc64(&p->failed), plat_inc64(&p->done);
                continue;
            }
        }
        const GfxShader *s = gfx_shader_get((int)st, control, code, len, c1, &a);
        if (!s) plat_inc64(&p->failed);
        else if (p->iid) memcpy(p->iid[i], s->iid, 32);
        plat_inc64(&p->done);
    }
}

// Translates every record of ans_path whose program is in prg_path on `threads` threads with up to `procs` translators.
// *ans_out, *iid_out (optional; free them): the answers records and the input id each resolved to (zero: failed).
// Returns the record count, -1 without the files.
static long long prepare_files(const char *ans_path, const char *prg_path, int threads, int procs, const char *what,
                               uint8_t **ans_out, uint8_t (**iid_out)[32]) {
    paths();
    double t0 = (double)plat_now_ms();
    uint8_t *ab = NULL, *pb = NULL;
    size_t an = 0, pn = 0;
    if (!answers_read(ans_path, &ab, &an, 0) ||
        !rec_read(prg_path, "TOTKSPRG", PRG_VERSION, 0, &pb, &pn)) {
        rt_log("gfx_shader: prepare: no %s (%s)", what, ans_path);
        free(ab), free(pb);
        return -1;
    }
    Prep p = {.progs = {calloc(pn / PRG_HEAD + 1, sizeof(PrgIdx)), 0}, .ans = ab, .n_ans = an / ANS_REC};
    if (iid_out) p.iid = calloc(p.n_ans + 1, 32);
    if (!p.progs.idx || (iid_out && !p.iid)) return free(p.progs.idx), free(p.iid), free(ab), free(pb), -1;
    prg_walk(pb, pn, prg_collect, &p.progs);
    qsort(p.progs.idx, p.progs.n, sizeof *p.progs.idx, prg_cmp);
    uint64_t xl0 = (uint64_t)n_xlated;
    threads = threads < 1 ? 1 : threads > 64 ? 64 : threads;
    svc_set_limit(procs);
    PlatThread *t[64];
    int k = 0;
    for (int i = 0; i < threads; i++)
        if ((t[k] = plat_thread_new(prep_worker, &p, "shader prepare"))) k++;
    if (!k) prep_worker(&p);
    for (int m = 0; m < k; m++)
        while (!plat_thread_join_ns(t[m], 5000000000u))
            rt_log("gfx_shader: prepare: %lld of %zu pairs, %llu translated, %.0f ms", (long long)p.done, p.n_ans,
                   (unsigned long long)((uint64_t)n_xlated - xl0), (double)plat_now_ms() - t0);
    svc_set_limit(svc_runtime_limit());
    rt_log("gfx_shader: prepare: %zu %s of %zu programs: %llu translated, %lld failed, %lld without a program, the rest "
           "cached; %.0f ms", p.n_ans, what, p.progs.n, (unsigned long long)((uint64_t)n_xlated - xl0), (long long)p.failed,
           (long long)p.missing, (double)plat_now_ms() - t0);
    free(p.progs.idx), free(pb);
    if (ans_out) *ans_out = ab;
    else free(ab);
    if (iid_out) *iid_out = p.iid;
    return (long long)p.n_ans;
}

void gfx_shader_prepare_recorded(int threads, int procs) {
    if (!RC.on) {
        rt_log("gfx_shader: prepare: no recorded answers (not recording)");
        return;
    }
    prepare_files(RC.ans_path, RC.prg_path, threads, procs, "recorded pairs", NULL, NULL);
}

// ---- prepared variants (shader-prepared.bin next to pipeline-keys.bin)
// "TOTKSPRP", version, record size; records: stage, priority, 2 zero bytes, input id. gfx_shader_prepare_seed writes
// them in priority order, one per input id; gfx_shader_warm_list reads them at boot.
#define PRP_VERSION 1
#define PRP_REC 36

int gfx_shader_prepare_seed(const char *dir, int threads, int procs) {
    char ans[PATH_CAP + 32], prg[PATH_CAP + 32], out[PATH_CAP + 32];
    snprintf(ans, sizeof ans, "%s/seed-answers.bin", dir);
    snprintf(prg, sizeof prg, "%s/seed-programs.bin", dir);
    snprintf(out, sizeof out, "%s/shader-prepared.bin", dir);
    double t0 = (double)plat_now_ms();
    uint64_t fail0 = (uint64_t)n_failures, made0 = (uint64_t)n_xlated;
    uint8_t *ab = NULL, (*iid)[32] = NULL;
    long long n = prepare_files(ans, prg, threads, procs, "seed variants", &ab, &iid);
    if (n < 0) return 1;
    uint8_t *recs = calloc((size_t)n + 1, PRP_REC);
    static const uint8_t zero[32];
    size_t u = 0, by[3] = {0}, stages[6] = {0};
    Set64 seen = {0};
    for (long long i = 0; recs && i < n; i++) {           // seed records come in priority order: the first id wins
        if (!memcmp(iid[i], zero, 32) || !set_add(&seen, hash8(iid[i]))) continue;
        uint8_t *r = recs + u * PRP_REC;
        const uint8_t *a = ab + (size_t)i * ANS_REC;
        r[0] = a[0] < 6 ? a[0] : 0, r[1] = a[ANS_REC - 1] > 2 ? 2 : a[ANS_REC - 1];
        memcpy(r + 4, iid[i], 32);
        by[r[1]]++, stages[r[0]]++, u++;
    }
    free(seen.v);
    RecHeader h = {{'T', 'O', 'T', 'K', 'S', 'P', 'R', 'P'}, PRP_VERSION, PRP_REC};
    uint8_t *file = recs ? malloc(sizeof h + u * PRP_REC + 1) : NULL;
    int ok = file != NULL;
    if (ok) {
        memcpy(file, &h, sizeof h), memcpy(file + sizeof h, recs, u * PRP_REC);
        ok = plat_file_write_atomic(out, file, sizeof h + u * PRP_REC);
    }
    char msg[640];
    snprintf(msg, sizeof msg, "gfx_shader: prepared %zu shader variants (vertex %zu, fragment %zu, compute %zu; title %zu, "
             "warm-up %zu, other %zu) from %lld seed records, %llu translations failed, in %.0f ms; %s %s", u,
             stages[GFX_STAGE_VS], stages[GFX_STAGE_FS], stages[GFX_STAGE_CS], by[0], by[1], by[2], n,
             (unsigned long long)((uint64_t)n_failures - fail0), (double)plat_now_ms() - t0,
             ok ? "wrote" : "cannot write", out);
    rt_log("%s", msg);
    printf("%s\n", msg);
    // Every translation there was to make failed, and not because the translator refuses the odd program of a full cache:
    // what the caller says of it must not be that the shaders are prepared.
    GfxTranslator t;
    gfx_shader_translator(&t);
    if ((uint64_t)n_failures > fail0 && (uint64_t)n_xlated == made0 && (!u || t.down)) {
        printf("prepare-shaders: no shader could be translated%s%s\n", t.down ? ": the shader translator gives no answer: " : "",
               t.down ? t.why : "");
        ok = 0;
    }
    free(file), free(recs), free(iid), free(ab);
    return ok ? 0 : 1;
}

// The variants the boot prebuild warms, most likely first: every input id play recorded (shader-answers.bin, priority
// 0), then the prepared ones (shader-prepared.bin, priority 1 + their list priority). One entry per input id.
size_t gfx_shader_warm_list(GfxWarmEnt **out) {
    *out = NULL;
    if (!RC.on) return 0;
    char prp[PATH_CAP + 32];
    snprintf(prp, sizeof prp, "%.*sshader-prepared.bin", (int)(strlen(RC.ans_path) - strlen("shader-answers.bin")),
             RC.ans_path);
    uint8_t *ab = NULL, *pb = NULL;
    size_t an = 0, pn = 0;
    plat_mutex_lock(&rec_io);                      // no append meanwhile
    answers_read(RC.ans_path, &ab, &an, 0);
    plat_mutex_unlock(&rec_io);
    rec_read(prp, "TOTKSPRP", PRP_VERSION, PRP_REC, &pb, &pn);
    size_t na = an / ANS_REC, np = pn / PRP_REC, n = 0;
    GfxWarmEnt *e = calloc(na + np + 1, sizeof *e);
    Set64 seen = {0};
    for (size_t i = 0; e && i < na; i++) {
        const uint8_t *r = ab + i * ANS_REC;
        if (!set_add(&seen, hash8(r + 36))) continue;
        memcpy(e[n].iid, r + 36, 32), e[n].stage = r[0], e[n].prio = 0, n++;
    }
    for (size_t i = 0; e && i < np; i++) {
        const uint8_t *r = pb + i * PRP_REC;
        if (!set_add(&seen, hash8(r + 4))) continue;
        memcpy(e[n].iid, r + 4, 32), e[n].stage = r[0], e[n].prio = (uint8_t)(1 + r[1]), n++;
    }
    free(seen.v), free(ab), free(pb);
    rt_log("gfx_shader: warm list: %zu variants (%zu met in play, %zu prepared)", n, na, np);
    *out = e;
    return n;
}
