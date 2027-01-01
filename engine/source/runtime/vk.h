// Vulkan-internal header of the graphics layer. Host code only; the guest never sees it.
#pragma once
#include <vulkan/vulkan.h>
#include <stdint.h>
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wnullability-completeness"
#include "vk_mem_alloc.h"
#pragma clang diagnostic pop
#include "nvn_obj.h"   // pool_t, tex_t, view_t, samp_par, NVNcopyRegion (memory and textures block)
#include "gfx.h"       // GfxShader, GfxShaderRes, GfxShaderAnswers (pipelines block)

// Required (device choice fails without them): Vulkan 1.3; VK_KHR_swapchain, VK_KHR_push_descriptor,
// VK_EXT_depth_clip_control, VK_EXT_external_memory_host; features timelineSemaphore, dynamicRendering,
// synchronization2, shaderStorageImageWriteWithoutFormat, depthClipControl, shaderInt64, samplerAnisotropy,
// independentBlend, geometryShader, textureCompressionBC.
// Optional (flag set in VkCtx when enabled): the has_* members.
typedef struct VkCtx {
    VkInstance instance;
    VkPhysicalDevice phys;
    VkDevice device;
    VkPhysicalDeviceProperties props;
    VkPhysicalDeviceMemoryProperties mem_props;
    uint32_t gfx_family;                    // graphics + compute + presentation on win32
    uint32_t xfer_family;                   // a transfer-only family when the GPU has one, else gfx_family
    VkQueue gfx_queue;                      // graphics + present
    VkQueue xfer_queue;                     // equals gfx_queue when xfer_shared
    int xfer_shared;                        // 1: no separate queue; serialise with gfx_queue
    VmaAllocator vma;
    VkDeviceSize vma_block_size;          // keep the headroom worker aligned with VMA's configured block size
    VkSemaphore timeline;                   // one timeline semaphore; values are issued by vk_sync.c
    VkDebugUtilsMessengerEXT messenger;
    volatile int32_t validation_errors;        // errors seen by the messenger (TOTK_VK_VALIDATION=1)
    int validation;                         // layer active
    int has_custom_border_color, has_eds, has_eds2, has_eds3, has_vertex_input_dynamic_state,
        has_conditional_rendering, has_transform_feedback, has_provoking_vertex, has_device_fault, has_memory_budget,
        has_robustness2, has_buffer_device_address, has_fragment_shader_interlock, has_buffer_marker,
        has_astc_ldr,                       // textureCompressionASTC_LDR (enabled when reported)
        has_demote,                         // shaderDemoteToHelperInvocation (Vulkan 1.3; KIL is translated as a demote)
        has_maximal_reconvergence;          // VK_KHR_shader_maximal_reconvergence, on only for CS_TEST_MODE=reconverge
    int has_swapchain_colorspace,           // VK_EXT_swapchain_colorspace on the instance (TOTK_HDR=1 only)
        has_hdr_metadata,                   // VK_EXT_hdr_metadata (vk_hdr.c vk_hdr_metadata, TOTK_HDR=1 only)
        has_full_screen_exclusive;          // VK_EXT_full_screen_exclusive (TOTK_EXCLUSIVE_FULLSCREEN=off only)
    // Feedback loops (maxwell.md 1.9, vk_exec_draw.c feedback_prepare): a draw samples a target of its open pass that
    // an earlier draw of the pass wrote. TOTK_FEEDBACK=0: VK_FEEDBACK_OFF (sampled in GENERAL without a barrier, the
    // old behaviour); VK_FEEDBACK_LAYOUT with VK_EXT_attachment_feedback_loop_layout and dynamicRenderingLocalRead
    // (attachable images get feedback usage, a by-region barrier inside the pass); else (or TOTK_FEEDBACK=restart)
    // VK_FEEDBACK_RESTART (the pass ends and restarts behind the full barrier).
    int feedback;                           // VK_FEEDBACK_*
    uint32_t min_imported_host_alignment;   // VK_EXT_external_memory_host
    int device_index;                       // index in vkEnumeratePhysicalDevices (no name for a card: vk_card.h)
} VkCtx;
enum { VK_FEEDBACK_OFF, VK_FEEDBACK_RESTART, VK_FEEDBACK_LAYOUT };

// vk_caps.c: fallbacks for GPUs other than the RX 9070, decided at device creation.
typedef struct {
    int float64;                       // shaderFloat64 enabled; 0: shaders are translated with softfloat64
    uint32_t sbuf_align;               // nonzero: storage buffers bind at their address rounded down to this
    uint32_t sg_size;                  // requiredSubgroupSize on sg_pin_stages (32)
    VkShaderStageFlags sg_pin_stages;  // 0: no pin, stages run at the device's subgroupSize
    int gpl;                           // VK_EXT_graphics_pipeline_library enabled with fast linking (TOTK_GPL=0: off)
    int amd;                           // an AMD GPU (vendor 0x1002), any driver
    int amd_sc;                        // AMD's Windows driver branch for RDNA 1 and 2 ("AMD proprietary shader compiler")
    int amd_own;                       // an AMD GPU on AMD's own driver (Adrenalin on Windows), both branches: not RADV
    int llpc;                          // AMD's driver with LLPC as its compiler: RDNA 3 and 4 on Windows, AMDVLK
    int shared_uniform;                // compute modules go through spirv_shared_uniform.h (llpc; TOTK_VK_SHARED_UNIFORM)
    int intel_win;                     // Intel's Windows driver (igvk64): the pipeline cache copy waits for builds
    int ftz32;                         // the game's modules declare fp32 denormals flushed (spirv_denorm.h; TOTK_FTZ)
} VkCaps;
extern VkCaps vk_caps;
void vk_caps_driver(VkPhysicalDevice p);             // first, before vkCreateDevice: vk_caps.amd, amd_sc, amd_own, llpc
void vk_caps_features(VkPhysicalDeviceFeatures *f);   // before vkCreateDevice (TOTK_VK_NO_FLOAT64 clears shaderFloat64)
// Before vkCreateDevice, with the driver's graphics pipeline library feature and properties: sets vk_caps.gpl,
// 1 = enable the extensions (VK_KHR_pipeline_library, VK_EXT_graphics_pipeline_library) and the feature.
int vk_caps_gpl(const VkPhysicalDeviceGraphicsPipelineLibraryFeaturesEXT *f,
                const VkPhysicalDeviceGraphicsPipelineLibraryPropertiesEXT *p);
void vk_caps_init(VkCtx *c);                          // after it: pretend limits, fallbacks, the boot report

// The device-local memory (MiB) of the card vk_init would take, before the device exists; 0: no usable device.
int vk_probe_memory(uint64_t *mib, int *discrete);
// The graphics cards as vk_init listed them, for the in-game menu: the i-th one's name as GPU_NAME keeps it (vk_card.h)
// and whether it can run the game; 0 past the last. vk_card_used: the index of the card in use, -1 before vk_init.
int vk_card_name(int i, char *out, size_t size, int *usable);
int vk_card_used(void);
VkCtx *vk_ctx(void);                        // NULL until vk_init() succeeded
int vk_init(void);                          // idempotent; 1 on success, 0 on failure (reason logged with rt_log)
void vk_shutdown(void);
int vk_selftest(void);                      // 0 on success
// Call with the result of a failed queue submit, present or wait before stopping on it: VK_ERROR_DEVICE_LOST logs
// what VK_EXT_device_fault reports (description, faulting addresses with their precision, vendor codes) once per
// process, after the GPU breadcrumbs (vk_crumbs_report). Any other result returns at once.
void vk_device_fault_report(VkResult r);

// ---- GPU breadcrumbs (vk_crumbs.c): with VK_AMD_buffer_marker, each crumb has the GPU write its code into host memory
// twice, when the command processor reaches it and when all work before it has finished. After a lost device the two
// codes bracket the work that hung. Without the extension every call returns at once.
// VK_CRUMB_QUADS / _QUADS_END bracket a batch of GPU QUADS conversions (vk_quad.c, with draw crumbs only); their
// number is the draw or dispatch recorded before the batch. VK_CRUMB_DISPATCH marks the game's compute dispatches with
// draw crumbs on: they are numbered with the draws, in one sequence. VK_CRUMB_MIRROR / _MIRROR_END bracket the copies of
// guest memory into the pools' mirrors that go to the queue right before a part of a submission (vk_sync.c prologue),
// numbered with the submission's value (GitHub #94: a lost device after an upload batch and before the next part).
enum { VK_CRUMB_SUBMIT = 1, VK_CRUMB_SUBMIT_END, VK_CRUMB_UPLOAD, VK_CRUMB_UPLOAD_END, VK_CRUMB_ASTC, VK_CRUMB_PRESENT,
       VK_CRUMB_PRESENT_END, VK_CRUMB_DRAW, VK_CRUMB_QUADS, VK_CRUMB_QUADS_END, VK_CRUMB_DISPATCH, VK_CRUMB_MIRROR,
       VK_CRUMB_MIRROR_END };
void vk_crumbs_init(VkCtx *c);       // after the allocator exists
void vk_crumbs_release(void);
// Records crumb kind with number n (a timeline value, a batch number; the low 28 bits are kept) into cb. Only the
// thread that records cb may call it: never into a replay part while the recorder thread owns it (vk_rec.h).
void vk_crumb(VkCommandBuffer cb, int kind, uint64_t n);
void vk_crumbs_report(void);         // logs the two codes and what they name, and with draw crumbs the draws between
void vk_crumbs_exit_log(void);       // TOTK_DRAW_CRUMBS_WATCH's count (vk_crumbs.c), at the game's end
// A crumb per draw and per compute dispatch (TOTK_DRAW_CRUMBS=1): what one of them is, kept for that report.
typedef struct {
    uint32_t no;                     // the draw's number (vk_crumbs_draw sets it)
    uint32_t sub;                    // the submission it is recorded into (its VK_CRUMB_SUBMIT number)
    uint32_t vertices;
    uint32_t groups[3];              // a dispatch's work groups; all 0 for an indirect one (the GPU reads them)
    uint8_t dispatch;                // 0: a draw, 1: a dispatch, 2: an indirect dispatch (vs holds its compute stage)
    uint16_t w, h;                   // the pass's render area
    uint16_t fmt[9];                 // VkFormat of the colour targets 0-7 and of the depth target; 0: none
    uint16_t sampled;                // the pass's targets the fragment shader samples (bit 8: depth), feedback_scan
    uint8_t after;                   // VK_DRAW_AFTER_*: what was recorded between the previous draw and this one
    uint32_t pass;                   // the pass it is in (VkExec.pass_serial)
    uint64_t frame;                  // the frame being drawn
    uint64_t vs, fs;                 // the NVN 2 names of the vertex and the fragment stage (nvn2_origin); 0: not NVN 2
                                     // (a dispatch: its compute stage in vs)
} VkDrawNote;
enum { VK_DRAW_AFTER_FB_BARRIER = 1,   // the by-region feedback barrier (vk_exec_draw.c feedback_barrier)
       VK_DRAW_AFTER_FB_RESTART = 2,   // the pass ended and began again for a feedback loop (feedback_prepare)
       VK_DRAW_AFTER_QUADS = 4,        // a batch of GPU QUADS conversions, which ends the pass (vk_quad.c)
       VK_DRAW_AFTER_NEW_PASS = 8 };   // set by vk_crumbs_draw: the first draw of its pass or submission
int vk_crumbs_draws(void);                       // 1: draws are marked too
uint32_t vk_crumbs_draw(const VkDrawNote *n);    // keeps the note and returns the number for its VK_CRUMB_DRAW
                                                 // (VK_CRUMB_DISPATCH for a dispatch)
uint32_t vk_crumbs_last_draw(void);              // the number of the newest draw or dispatch note (0: none yet)

// ---- window and present (gfx_present.c). Host threads only.
// vk_present_image: blits the crop rectangle {x, y, w, h} of src (NULL, or w/h <= 0: the whole w x h image), scaled
// to the swapchain extent, into the acquired swapchain image and presents it. src is in layout, which is
// VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL (its writes made visible to the transfer stage by the caller's barrier) or
// VK_IMAGE_LAYOUT_GENERAL (vk_texture.c images: the present makes earlier writes visible and orders later writes after
// the blit). All its writes must be submitted to gfx_queue before the call (queue order does the rest). Starts the
// window on first use. A minimised window or a lost swapchain skips the frame. Calls serialise on an internal lock.
void vk_present_image(VkImage src, VkImageLayout layout, VkFormat fmt, int w, int h, const int crop[4]);
// vk_present_image split in two: vk_present_blit submits the blit and leaves the present waiting, vk_present_flip
// queues it. The next blit or a swapchain rebuild queues a waiting present first.
void vk_present_blit(VkImage src, VkImageLayout layout, VkFormat fmt, int w, int h, const int crop[4]);
// FSR 1 on the present (vk_fsr.c): records EASU (+ RCAS) of src's crop rectangle {x, y, w, h} into the rectangle out
// {x, y, w, h} of dst, a swapchain image in TRANSFER_DST; src is in GENERAL and fmt its format. 1 = FSR recorded,
// 2 = Lanczos recorded, 0 = nothing recorded (the setting says bilinear, no upscale is needed, or the passes are not
// available): the caller blits.
int vk_fsr_record(VkCommandBuffer cb, unsigned slot, VkImage src, VkFormat fmt, int sw, int sh, const int crop[4],
                  VkImage dst, const int out[4]);
void vk_fsr_release(void);   // before the device goes away
// SMAA on the present (vk_smaa.c): with TOTK_ANTIALIASING = smaa, records SMAA of src's crop rectangle {x, y, w, h}
// into an RGBA16F image of that size in GENERAL (*out, *out_fmt) and returns 1; 0 = nothing recorded. src is in GENERAL.
// hdr: src is linear light with values above 1: the edges are found on a perceptual copy.
int vk_smaa_record(VkCommandBuffer cb, VkImage src, VkFormat src_fmt, const int crop[4], int hdr, VkImage *out, VkFormat *out_fmt);
void vk_smaa_release(void);   // before the device goes away
// Colour adjustment on the present (vk_color.c): with TOTK_COLOR_* away from their defaults, records a pass that writes
// src's crop rectangle {x, y, w, h}, adjusted, into an RGBA16F image of that size in GENERAL and returns it (the caller
// scales that one instead, crop {0, 0, w, h}); VK_NULL_HANDLE = nothing recorded. src is in GENERAL, fmt its format.
VkImage vk_color_record(VkCommandBuffer cb, unsigned slot, VkImage src, VkFormat fmt, const int crop[4]);
void vk_color_release(void);   // before the device goes away
// HDR10 output on the present (vk_hdr.c). vk_hdr_wanted: TOTK_HDR, read once. vk_hdr_surface_format: the HDR10 surface
// format when wanted and offered (1). vk_hdr_set_active: gfx_present.c says whether the swapchain is HDR10. vk_hdr_encode:
// like vk_color_record, src's crop as PQ code values (RGBA16F, crop {0, 0, w, h}); srgb: src holds sRGB-encoded values.
// vk_hdr_ui_target / vk_hdr_ui_compose: the in-game menu's RGBA8 target, then blended onto the swapchain image.
// vk_hdr_to_srgb8: 10-bit PQ pixels to sRGB bytes.
int vk_hdr_wanted(void);
void vk_hdr_off(void);   // probes that read back 8-bit swapchain pixels: SDR whatever the setting
int vk_hdr_surface_format(const VkSurfaceFormatKHR *f, uint32_t n, VkSurfaceFormatKHR *out);
void vk_hdr_metadata(VkSwapchainKHR sc, int new_sc);
void vk_hdr_set_active(int on);
int vk_hdr_active(void);
int vk_hdr_offered(void);   // the window's surface offers HDR10 (whatever TOTK_HDR says): 1, 0, -1 before a swapchain
VkImage vk_hdr_encode(VkCommandBuffer cb, unsigned slot, VkImage src, VkFormat fmt, int srgb, const int crop[4]);
VkImageView vk_hdr_ui_target(VkCommandBuffer cb, uint32_t w, uint32_t h);
int vk_hdr_ui_prepare(uint32_t w, uint32_t h);   // the same target made ahead of the menu's opening
void vk_hdr_ui_compose(VkCommandBuffer cb, VkImageView dst_view, VkFormat fmt, uint32_t w, uint32_t h);
void vk_hdr_to_srgb8(const uint8_t *in, uint8_t *out, size_t px, int a2r);
void vk_hdr_release(void);   // before the device goes away
void vk_present_flip(void);
// Before vk_present_image or vk_present_blit: the game's frame that call shows, as aod_fg_frame_end numbered it
// (aod_dlss.h), so frame generation finds the scene that belongs to the picture. 0, or no call: none of the game's.
void vk_present_frame(uint32_t fg_frame);
// vkDeviceWaitIdle for the runtime (vk_device.c): through Streamline while frame generation runs, whose own thread
// presents on queues of its own (aod_dlss.h). The caller holds the queue lock, as for vkDeviceWaitIdle.
VkResult vk_device_idle(VkDevice device);
// A shutdown wait failed with the device still there: vk_shutdown destroys no Vulkan object (vk_device.c).
void vk_device_keep_objects(void);
// Every submission to ctx->gfx_queue (and xfer_queue when shared) takes this lock; vk_present_image and the swapchain
// rebuild do. Recursive.
void vk_queue_lock(void);
void vk_queue_unlock(void);
// Copy of the last presented swapchain image, for probes: on, the next presents read the image back into a host buffer
// and wait for the GPU. *px stays valid until the next present; the format is the swapchain's. Returns 0 with no frame.
// The rectangle {x, y, w, h} of a dw x dh swapchain image a cw x ch picture is presented in (gfx_present.c,
// TOTK_ASPECT); the rest is black.
void gfx_fit_rect(int cw, int ch, int dw, int dh, int out[4]);
void vk_present_capture(int on);
int vk_present_captured(const uint8_t **px, int *w, int *h, VkFormat *fmt);

// The window system's part of device creation (gfx_window_win.c with Win32, gfx_window_sdl.c with SDL): the instance
// extensions a surface needs (their count, at most max), and whether a queue family of pd can present to it.
int gfx_window_vk_extensions(const char **out, int max);
int gfx_window_vk_presentable(VkInstance inst, VkPhysicalDevice pd, uint32_t family);
void gfx_window_resize(int client_w, int client_h);   // programmatic resize; returns after the swapchain is rebuilt
void gfx_vsync_bind_counter(volatile int32_t *counter);  // host-side stand-in for a bound event: incremented per tick
unsigned gfx_window_focus_messages(void);          // OE_MSG_FOCUS_STATE_CHANGED pushes made by the window thread
void gfx_window_release_vk(void);                  // vk_shutdown calls it first: destroys swapchain, surface, present objects
long vk_validation_errors_total(void);             // validation errors since the first vk_init, across vk_shutdown

// ---- memory and textures (vk_memory.c, vk_texture.c)
// Guest or host threads; every call needs vk_init(). The first nine have the GfxBackend signatures of gfx.h; vk_backend.c builds
// gfx_vulkan_backend from them.
int  vk_pool_init(pool_t *p);              // CPU-visible: guest storage imported (VK_EXT_external_memory_host) as one
                                           // VkBuffer; physical: device-local memory; virtual: a 64 KiB page table
void vk_pool_fini(pool_t *p);              // drops images cut from the pool; waits for the GPU if it used the pool
int  vk_pool_map_virtual(pool_t *v, int n, const void *requests);   // nvn_mapping_t[n], checked by the front end
void vk_texture_register(const dpool_ref *pool, int id, const tex_t *t, const view_t *v);
void vk_sampler_register(const dpool_ref *pool, int id, const samp_par *s);
void vk_texture_release(const tex_t *t);   // TextureFinalize: the image stays for slots that still name its storage
void vk_read_texels(const tex_t *t, const view_t *v, const NVNcopyRegion *r, uint8_t *dst, uint64_t row, uint64_t img);
void vk_write_texels(const tex_t *t, const view_t *v, const NVNcopyRegion *r, const uint8_t *src, uint64_t row, uint64_t img);
void vk_guest_written(uint64_t addr, uint64_t size);   // a host write write-watch may miss: textures there re-upload

// GPU address -> backing (section 3.1). avail: bytes from offset that stay contiguous in buffer. alloc/alloc_offset:
// the device-local memory behind physical and (through the page table) virtual pool addresses, NULL for imported pools.
// cls: the pool class of the backing (VK_MCLS_*), for the traffic census.
typedef struct {
    VkBuffer buffer;
    VkDeviceSize offset, avail;
    VmaAllocation alloc;
    VkDeviceSize alloc_offset;
    int cls;
    void *pool;   // the imported pool record behind the span (NULL for device memory), for VK_MEM_BOUND
    VkDeviceSize want;   // VK_MEM_USE / VK_MEM_PICK: the bytes from offset the access covers (a partial mirror's pages)
} VkMemSpan;

// Passive snapshot only, called on the serialized replay thread (mirror state belongs to that thread). Lookup holds
// the shared pool lock but does not resolve/use/pick a span, create/sync mirrors, touch shadows or mark pools used.
// Selects the normal one-byte lookup candidate, then requires the whole request to fit that pool/contiguous backing.
// avail is capped by that original registered pool and contiguous backing. No handles/pointers or storage bytes escape.
// Success describes a currently present normal backing buffer, not later descriptor/content/write/visibility validity.
enum { VK_MEM_INSPECT_POOL_IMPORT = 1, VK_MEM_INSPECT_POOL_PHYSICAL, VK_MEM_INSPECT_POOL_VIRTUAL };
enum { VK_MEM_INSPECT_MIRROR_NONE, VK_MEM_INSPECT_MIRROR_ON, VK_MEM_INSPECT_MIRROR_REFUSED };
typedef struct {
    uint64_t offset, avail;
    uint64_t storage_serial;             // registered backing lifetime, independent of recycled driver handles
    uint32_t pool_kind, pool_flags;
    int32_t cls;                        // VK_MCLS_* before optional mirror picking
    uint8_t mirror_state, mirror_present, shadow_storage, buffer_present;
} VkMemInspect;
int vk_mem_inspect(uint64_t addr, uint64_t size, VkMemInspect *out);   // nonnull out: zeroed on any failure

// Canonical descriptor bytes: imported storage uses its host address (storage 0); device storage a unique physical
// lifetime and byte offset. A virtual alias resolves to the same key as its physical storage. No GPU-use side effects.
typedef struct { uint64_t storage, offset; } VkDescKey;
int vk_mem_descriptor_key(uint64_t addr, uint64_t size, VkDescKey *out);
void vk_texture_descriptors_retire(uint64_t addr, uint64_t size, uint64_t storage);
// Traffic census (vk_memory.c vk_mem_census): bytes the replay binds or copies, by pool class and use. Imported pools by
// their CPU access flag; DEVICE is physical memory (directly or through a virtual pool); SCRATCH the replay's transient
// copies. CPU_READ counts bytes host code reads from pool storage in place of the GPU (misaligned binds, byte indices,
// counter words); GPU_WRITE what copies, fills, counter reports and uniform updates write.
enum { VK_MCLS_NONE, VK_MCLS_HOST_NOACC, VK_MCLS_HOST_UNC, VK_MCLS_HOST_CACHED, VK_MCLS_DEVICE, VK_MCLS_SCRATCH, VK_MCLS_N };
enum { VK_MUSE_VB, VK_MUSE_IB, VK_MUSE_UBO, VK_MUSE_SSBO, VK_MUSE_IND, VK_MUSE_COPY_SRC, VK_MUSE_GPU_WRITE,
       VK_MUSE_CPU_READ, VK_MUSE_N };
void vk_mem_count(int cls, int use, uint64_t bytes);
// TOTK_TRACE=perf dirty census (vk_memory.c): the replay notes each imported pool it binds as a vertex, index, uniform,
// storage or indirect buffer; at the start of every submit the pages the CPU wrote in such pools since the previous
// submit are counted from the shared page generations and logged as `mem: dirty` every 60 frames. The bound range
// [offset, offset + bytes) of the span (bytes 0: a length only the GPU knows) also goes into the hot set of the large
// imported pools (`mem: hot`, vk_mem_census). Only with TOTK_TRACE=...,mem: with perf alone, which every player has,
// the census cost a Steam Deck in its Automatic memory mode 54 to 125 ms a frame (GitHub #92). VK_MEM_BOUND is one
// flag test at the call site.
void vk_mem_bound_note(void *pool, uint64_t offset, uint64_t bytes);
#define VK_MEM_BOUND(sp, n) \
    do { if ((rt_trace & RT_TRACE_MEM) && (sp).pool) vk_mem_bound_note((sp).pool, (sp).offset, (n)); } while (0)
void vk_mem_dirty_submit(void);                   // vk_sync_submit, under its lock, before the replay
// VRAM mirror of buffer-bound pools (vk_memory.c). vk_mirror_on: TOTK_MEMORY=mirror|verify, or the
// device class is discrete and TOTK_MEMORY is unset or auto; set at device selection, or at a submission's start once an
// integrated GPU's driver has not taken a pool (vk_mem_mirror_begin). The replay (submitting thread
// under vk_sync_submit's lock) calls:
// - VK_MEM_USE at a vertex, index, uniform, storage or indirect binding of a span vk_mem_resolve returned: the pool's
//   mirror is created on first use and sp.buffer becomes it (same offsets); a pool that stays imported keeps its buffer.
// - VK_MEM_PICK where a copy, fill or update reads or writes a span: the mirror if the pool has one, never a new one.
// - vk_mem_gpu_wrote after recording a GPU write of [sp.offset, sp.offset + size) into sp.buffer: a mirror's bytes go
//   back to guest memory at the end of the submission. No-op for imported buffers. It returns 1 when the write-back is
//   a mirror's that keeps the bytes: the caller reports them at the fence with vk_gpu_wrote_back, else vk_gpu_written.
// - vk_mem_mirror_begin at the start of a submission's recording, vk_mem_mirror_end (records the write-backs; returns
//   the commands recorded) after its last barrier.
// vk_sync.c records the copies the mirrors' first accesses queued (vk_mem_mirror_pending) into a prologue command
// buffer with vk_mem_mirror_prologue and submits it right before each part.
extern int vk_mirror_on;
void vk_mem_use(VkMemSpan *sp);
void vk_mem_pick(VkMemSpan *sp);
// A pool without a host buffer of its own (vk_memory.c "staged mirror") has none in the span vk_mem_resolve returns:
// VK_MEM_USE and VK_MEM_PICK put its mirror or its shadow storage there, and leave it NULL only when there was memory for
// neither (logged), or for any pool when its command runs again once the pool has gone over to another buffer
// (partial_refused): the access is then left out like one to an unbacked address. vk_mem_backed tells such a span from an
// unbacked one before that.
static inline int vk_mem_backed(const VkMemSpan *sp) { return sp->buffer != VK_NULL_HANDLE || sp->pool; }
// n: the bytes from the span's offset that the binding, copy or fill covers; a partial mirror (GitHub #74) makes them
// resident; when it cannot, the whole pool is read from its own buffer for a while.
#define VK_MEM_USE(sp, n) do { if (vk_mirror_on && (sp).pool) (sp).want = (n), vk_mem_use(&(sp)); } while (0)
#define VK_MEM_PICK(sp, n) do { if (vk_mirror_on && (sp).pool) (sp).want = (n), vk_mem_pick(&(sp)); } while (0)
// A read whose length only the GPU knows (an indexed indirect draw's indices); guess: the bytes it likely covers. A
// partial mirror keeps it on the imported buffer unless the GPU wrote into the mirror there in this submission.
void vk_mem_use_unsized(VkMemSpan *sp, uint64_t guess);
#define VK_MEM_USE_UNSIZED(sp, guess) do { if (vk_mirror_on && (sp).pool) vk_mem_use_unsized(&(sp), (guess)); } while (0)
int vk_mem_gpu_wrote(const VkMemSpan *sp, uint64_t size);
// The offset in its pool of a span that has one (sp->pool), whichever of the pool's buffers it is on: the parts of an import
// (GitHub #94) overlap, so the same bytes have two buffers there.
uint64_t vk_mem_pool_offset(const VkMemSpan *sp);
// TOTK_WRITE_CENSUS=1 (write_census.h): the storage binding the next vk_mem_gpu_wrote is for; cbuf -1: none.
typedef struct { uint64_t origin; int32_t cbuf, handle; } VkMemWriter;
extern VkMemWriter vk_mem_writer;
int vk_mem_write_census(void);
void vk_vertex_cache_written(void);       // potential GPU buffer writes invalidate read-only vertex snapshots
// Uniform blocks as of the submit call (vk_usnap.c): vk_exec_record copies the uniform ranges a submission binds before
// it records, ubo bindings take the copy (0: not copied, bind memory), GPU writes of the replay drop the copies they touch.
void vk_usnap_begin(const uint64_t *handles, int n, uint64_t fence);
typedef struct VkUsnap VkUsnap;                   // the asynchronous replay: the copy is taken at the submit call
VkUsnap *vk_usnap_take(const uint64_t *handles, int n);
void vk_usnap_given(VkUsnap *s);                  // for the submission recorded next
void vk_usnap_end(uint64_t fence);
int vk_usnap_find(uint64_t addr, uint64_t n, uint64_t align, VkDescriptorBufferInfo *out);
int vk_usnap_read(uint64_t addr, void *out, uint64_t n);   // the replay itself reads a block: 1 from the copy taken at the submit call
void vk_usnap_drop(uint64_t addr, uint64_t n);   // the replay makes the GPU write [addr, addr+n) of guest memory
uint64_t vk_usnap_gen(void);                      // changes whenever a binding may resolve differently
void vk_usnap_shutdown(void);                     // vk_exec_draw_shutdown: frees the arenas
void vk_mem_mirror_begin(void);
int vk_mem_mirror_end(VkCommandBuffer cb, uint64_t fence);
int vk_mem_mirror_pending(void);
// vk_sync.c, queue lock held, right before a part's vkQueueSubmit2: sends the partial mirrors' page binds and unbinds
// (vkQueueBindSparse on the graphics queue) and returns the value of *sem the part must wait for (0: none).
uint64_t vk_mem_sparse_flush(VkSemaphore *sem);
void vk_mem_mirror_prologue(VkCommandBuffer cb);
// Shadow storage (vk_memory.c): vk_sync.c calls vk_mem_shadow_sync right before each submit; the replay notes every GPU
// write into CPU-visible memory at record time (vk_mem_gpu_pending) and reports it at the fence with vk_gpu_written,
// which copies the bytes back into guest memory before telling the texture cache (vk_guest_written).
void vk_mem_shadow_sync(void);
void vk_mem_part_sent(void);   // vk_sync.c, once the copies that go before a part are recorded (shadow and mirror)
void vk_mem_gpu_pending(uint64_t addr, uint64_t size);
void vk_gpu_written(uint64_t addr, uint64_t size);
// The same for bytes a mirror wrote back (vk_mem_gpu_wrote returned 1): the texture cache hears of them, the mirror's
// next sync does not copy them into the mirror again (GitHub #167).
void vk_gpu_wrote_back(uint64_t addr, uint64_t size);
int vk_mem_mirror_probe(uint64_t addr);   // --probe-vkexec: the pool at addr gets its mirror as on a first buffer use;
                                          // 1 when it has one
void vk_mem_class_log(const VkPhysicalDeviceProperties *p, const VkPhysicalDeviceMemoryProperties *m);   // once
int vk_mem_class_of(uint64_t addr);               // VK_MCLS_* of the pool at addr (NONE when unbacked)
void vk_mem_census(uint64_t frame);               // at each present: pool census and traffic, logged at frame 1800 and,
                                                  // with TOTK_TRACE=perf, every 1800 frames
// VRAM in use and its budget, summed over the DEVICE_LOCAL heaps. exact 1: VK_EXT_memory_budget (the whole process),
// 0: this allocator's own allocations against the heap sizes. 0 when unknown.
int vk_mem_vram(uint64_t *used, uint64_t *budget, int *exact);
uint64_t vk_mem_test_limit(const char *name);     // a test switch "<MiB>@<frame>" in bytes, UINT64_MAX while it does not hold
// Memory runs short (vk_memory.c "whole mirrors given back"). Every allocation that can be made while the game plays hands
// its result to vk_mem_refused, which returns it: a refused one asks for the whole mirrors' memory.
VkResult vk_mem_refused(VkResult r);
int vk_mem_refused_here(void);           // 1 when an allocation of this thread was refused since the last call
int vk_mem_refused_yet(void);            // the same without forgetting it
int vk_mem_back_wanted(void);            // one was refused and there is a whole mirror to give back
int vk_mem_crowded(void);                // the VRAM budget or Windows' commit is nearly used up right now (it asks the driver)
void vk_mem_give_back(const char *why);  // no recorded command may name a mirror, and the GPU must be done with all that did
int vk_mem_make_room(void);              // not for the thread that records: 1 when the allocation may be tried again
void vk_exec_draw_buffer_gone(VkBuffer buf);   // vk_exec_draw.c: the buffer is about to be destroyed
int vk_sync_hold(uint32_t ms);           // vk_sync.c: no submission is recorded until vk_sync_release; 0 after ms of waiting
void vk_sync_release(void);
// VRAM headroom (vk_headroom.c): the VMA callbacks that see new device memory, and the thread that allocates the next
// block of each memory type in use ahead of the render thread.
const VmaDeviceMemoryCallbacks *vk_headroom_callbacks(void);
void vk_headroom_start(void);
void vk_headroom_stop(void);   // before vmaDestroyAllocator
int vk_mem_resolve(uint64_t addr, uint64_t size, VkMemSpan *out);   // 1 when all of [addr, addr+size) is backed
// Changes whenever vk_mem_resolve plus VK_MEM_USE may give another span for an address: a pool added, finalized or
// mapped, a mirror created, refused or forgotten, a submission started.
uint64_t vk_mem_gen(void);
uint64_t vk_mem_pool_gen(void);   // grows when a pool is made or goes: a VkBuffer handle seen before may be another buffer
// Page write generations over guest memory (mem_written_pages plus vk_guest_written). Returns 1 when a page of the
// range was written after generation `since`, 0 when not, -1 when the range is not write-watched (treat as written);
// *now is the generation to pass next time.
int vk_mem_changed(uint64_t addr, uint64_t size, uint32_t since, uint32_t *now);
// The same answer from per-epoch write-watch snapshots of 2 MiB regions: no system call once the regions were queried in
// this epoch (a guest submission). For checks that may see writes made during the epoch one epoch late.
int vk_mem_changed_snap(uint64_t addr, uint64_t size, uint32_t since, uint32_t epoch, uint32_t *now);
// The pages of that range written after since, as spans of bytes from addr (tex_rows.h); call it after the one above.
typedef struct { uint64_t lo, hi; } TexSpan;   // in ascending order
int vk_mem_changed_spans(uint64_t addr, uint64_t size, uint32_t since, TexSpan *out, int max);
void vk_mem_snap_stats(uint64_t *checks, uint64_t *calls, uint64_t *untracked);   // since the last call

// Upload batch: one command buffer on gfx_queue that texture uploads and texel copies record into. begin/end bracket
// the recording (recursive lock); vk_staging (between them) returns a mapped host buffer that lives until the batch
// completes, or, with alloc non-NULL, until the caller's vmaDestroyBuffer after vk_upload_flush(1). The replay calls
// vk_upload_flush(0) before each submission that may read uploaded images; queue order and the batch's closing
// barrier make the uploads visible to it. Returns the batch sequence number; wait=1 blocks until it completed.
// TOTK_FIX_ZERO (default 1): physical pools are zeroed once at creation and GPU-only images with memory of their own
// are cleared when created; 0 leaves both as the driver hands them out.
int vk_fix_zero(void);
VkCommandBuffer vk_upload_begin(void);
void vk_upload_end(void);
void *vk_staging(VkDeviceSize size, VkBuffer *buf, VmaAllocation *alloc);
void *vk_staging_try(VkDeviceSize size, VkBuffer *buf, VmaAllocation *alloc);   // NULL where vk_staging ends the game
uint64_t vk_upload_flush(int wait);
// Upload batch figures since the previous call (the perf line): GPU time of the timed ones, batches submitted, time
// threads waited in vk_upload_flush(1), bytes of staging allocated.
void vk_upload_perf(uint64_t *gpu_ns, uint64_t *timed, uint64_t *batches, uint64_t *wait_ns, uint64_t *bytes);
// A timestamp query pool of `pairs` pairs on the graphics queue, or VK_NULL_HANDLE without 64-bit timestamps.
VkQueryPool vk_ts_pool(uint32_t pairs, float *period);
// Deferred destruction: freed once the upload batches recorded so far and the timeline value last noted have completed.
void vk_defer_image(VkImage img, VmaAllocation alloc);   // alloc NULL: vkDestroyImage only
void vk_defer_view(VkImageView view);
void vk_defer_buffer_view(VkBufferView view);   // destroyed once the GPU work recorded so far has completed
void vk_exec_image_gone(VkImage image);   // destroy_tex, texture lock held: the replay's views of image go with it
void vk_defer_buffer(VkBuffer buf, VmaAllocation alloc);
// ---- ASTC (vk_astc.c). TOTK_ASTC = auto | gpu | native | cpu | check; see vk_astc.c.
enum { VK_ASTC_CPU, VK_ASTC_GPU, VK_ASTC_NATIVE, VK_ASTC_CHECK };
int vk_astc_mode(void);                 // decided once per device (logged); VK_ASTC_CPU before vk_init
int vk_astc_native(VkFormat astc_fmt);  // 1: images of this ASTC format are created as such and get the raw blocks
int vk_astc_gpu(void);                  // 1: ASTC images decoded to RGBA8 by the compute decoder (vk_astc_record)
int vk_astc_bc(void);                   // 1: those images are BC3 instead, encoded after the decode (TOTK_ASTC_BC=1)
// One image region decoded from raw blocks: tight rows of 16-byte blocks at byte src of the source buffer (slices one
// after the other), w x h texels and slices deep, written at offset of level / layer.
typedef struct { VkDeviceSize src; uint32_t w, h, slices, level, layer; VkOffset3D offset; } VkAstcRegion;
// Records into cb, the open upload batch (between vk_upload_begin and vk_upload_end): src (TRANSFER_SRC, src_size
// bytes of blocks) goes to a device-local scratch buffer, a dispatch per region decodes it, and the texels are copied
// into img (VK_IMAGE_LAYOUT_GENERAL). The caller records its usual barriers around an image copy before and after the
// call. readback (optional, host-visible, TRANSFER_DST): also gets the decoded texels, the regions one after the other.
// bc: img is BC3 (TexVkFormat.astc_bc); the texels are encoded to BC3 blocks before the copy, and readback is ignored.
// 0 when the decoder is unavailable or the scratch buffer cannot be allocated (nothing recorded).
int vk_astc_record(VkCommandBuffer cb, VkBuffer src, VkDeviceSize src_size, const VkAstcRegion *rg, int n, uint32_t bw,
                   uint32_t bh, int srgb, int bc, VkImage img, VkImageAspectFlags aspect, VkBuffer readback);
void vk_astc_stats(uint64_t *dispatches, uint64_t *texels);   // since start
// TOTK_ASTC_TIME=1: GPU timestamps around each vk_astc_record's dispatches (logged per footprint and the largest one)
void vk_astc_time_enable(int on);
int vk_astc_time_get(uint32_t bw, uint32_t bh, uint64_t *texels, uint64_t *calls, double *us);   // totals so far
void vk_astc_time_summary(void);        // logs the totals
void vk_astc_release(void);             // vk_device.c, before the device goes: frees the decoder's objects
// Protect objects retired from here on until this timeline value completes. Announce before recording their users;
// this is a destruction frontier, not a report that the value was submitted or issued.
void vk_mem_protect_until(uint64_t timeline_value);
void vk_mem_collect(void);                         // frees what has completed
int vk_mem_collect_try(void);                      // the same without waiting for the upload lock: 0 when it is taken
typedef struct { uint64_t imported_pools, physical_pools, virtual_pools, import_failures, upload_batches; } VkMemStats;
void vk_mem_stats(VkMemStats *s);
void vk_mem_shutdown(void);                        // before vk_shutdown: waits idle, frees every memory and texture object

// Textures. Images are keyed by storage GPU address plus descriptor and stay in VK_IMAGE_LAYOUT_GENERAL. A mirrored
// texture (CPU-written pool storage, MNG tex_mirrored) is uploaded on first use and again when its storage pages were
// written; once the GPU wrote it (vk_texture_gpu_written) the image is its content. A returned pointer stays valid
// until the next call that may drop textures (release, pool fini); copy what outlives that.
typedef struct {
    VkImage image;
    VkFormat format;               // after the fallbacks of tex_vk_format (ASTC -> RGBA8, RGB -> RGBA)
    VkImageType type;
    VkImageViewType view_type;     // view of the whole image
    VkImageAspectFlags aspect;
    VkImageUsageFlags usage;
    VkImageCreateFlags create_flags;   // exact creation flags, including mutable-format view permission
    uint32_t width, height, depth, levels, layers, samples;
    uint64_t addr;                 // storage GPU address
    uint8_t alpha_one;             // X format: sample alpha as 1 through the view swizzle
    uint8_t chan[4];               // TexVkFormat.chan: component order of a stand-in format, applied by the view swizzle
    uint8_t mirrored, gpu_owned;
    uint8_t bound;                 // aliases physical-pool memory (physical and virtual pools)
    uint8_t block_views;           // BC image that renders through uncompressed views of its blocks (BLOCK_TEXEL_VIEW_
                                   // COMPATIBLE + EXTENDED_USAGE: only those views may use COLOR_ATTACHMENT)
    uint8_t swz[4];               // NVN texture swizzle selectors (nvnTextureBuilderSetSwizzle); a view swizzle replaces them
    uint8_t fb_usage;              // created with ATTACHMENT_FEEDBACK_LOOP usage (VK_FEEDBACK_LAYOUT, attachable images)
    uint8_t fb_learned;            // a draw sampled it while it was a written attachment of the open pass: its passes
                                   // attach it in ATTACHMENT_FEEDBACK_LOOP_OPTIMAL_EXT (vk_exec.c vk_exec_pass_begin)
    uint64_t drawn;                // the presented frame (gfx_counters.frames + 1) a pass first drew into it; 0: none yet
} VkTexImage;
// A sampled view of an image of format `from` may read it as `to`: the pairs the game was seen to ask for (HWAoI scene-23
// pass 0475/0476 samples sRGB storage as linear; material draws ask the reverse for RGBA8, BC1 RGBA, BC3 and BC7). Each
// pair is in one Vulkan format compatibility class: the bytes and addressing stay fixed, only the sample-time
// interpretation changes. No BC2 or other same-size reinterpretation is inferred from these observations.
// https://docs.vulkan.org/spec/latest/chapters/formats.html#formats-compatibility
static inline int vk_sampled_format_compatible(VkFormat from, VkFormat to) {
    return (from == VK_FORMAT_R8G8B8A8_SRGB && to == VK_FORMAT_R8G8B8A8_UNORM) ||
           (from == VK_FORMAT_R8G8B8A8_UNORM && to == VK_FORMAT_R8G8B8A8_SRGB) ||
           (from == VK_FORMAT_BC1_RGBA_UNORM_BLOCK && to == VK_FORMAT_BC1_RGBA_SRGB_BLOCK) ||
           (from == VK_FORMAT_BC3_UNORM_BLOCK && to == VK_FORMAT_BC3_SRGB_BLOCK) ||
           (from == VK_FORMAT_BC7_UNORM_BLOCK && to == VK_FORMAT_BC7_SRGB_BLOCK);
}
const VkTexImage *vk_texture_get(const tex_t *t);   // created and made current; NULL for BUFFER or unmapped formats
// A texture slot; a slot whose texture was finalized follows the live texture at the same storage (hle_nvn.c).
const VkTexImage *vk_texture_by_id(const dpool_ref *pool, int id, view_t *view, int *has_view);
// The replay looks up many slots per draw: it takes the texture lock once around them (vk_texture_lock) and uses the
// _locked lookups; vk_texture_slots_gen changes whenever a slot may resolve to another image or view.
void vk_texture_lock(void);
void vk_texture_unlock(void);
const VkTexImage *vk_texture_by_id_locked(const dpool_ref *pool, int id, view_t *view, int *has_view);
// Texture lock held; img must come from a lookup. Up to 8x8, one-mip, one/six-layer native RGBA8 only.
// Reads real storage through the original layout only while CPU-authoritative and never recorded for GPU writes.
// capacity counts destination texels; a rejection leaves the entire caller buffer untouched.
int vk_texture_compare_rgba8_pixels_locked(const VkTexImage *img, uint8_t rgba[][4], size_t capacity);
VkSampler vk_sampler_by_id_locked(const dpool_ref *pool, int id);
// The slot's sampler with nearest filtering and no anisotropy: a depth texture read without a compare lands on one texel
// on the Switch although the game binds a linear sampler, and MacNativeGames samples it the same way. VK_NULL_HANDLE
// for an empty slot.
VkSampler vk_sampler_point_by_id_locked(const dpool_ref *pool, int id);
// The slot's sampler with bias added to the game's own LOD bias, for a scene drawn smaller than an upscaler shows it
// (vk_temporal_lod_bias); one without mips or with a compare (vk_sampler_takes_bias) as it is.
VkSampler vk_sampler_biased_by_id_locked(const dpool_ref *pool, int id, float bias);
int vk_sampler_takes_bias(const samp_par *p);
uint32_t vk_texture_slots_gen(void);
// What vk_texture_by_id(id) returns can change only when this does: the slot is registered again, or a texture entry at
// its storage address is created, dropped, released or taken back into use. Unlocked; read it before the lookup it
// guards (a lookup may create an entry). 0 when the slot was never registered: nothing is kept under 0.
uint64_t vk_texture_slot_token(const dpool_ref *pool, int id);
uint32_t vk_sampler_gen(void);                      // changes whenever a sampler slot is registered
void vk_texture_gpu_written(const tex_t *t);        // rendered or copied into by the GPU: no re-upload from storage
void vk_texture_storage_bound_locked(const VkTexImage *img);   // bound as a storage image in the recording submission
uint64_t vk_texture_last_write(const tex_t *t);    // timeline value of the newest submission recorded to write it; 0: none
size_t vk_texture_texel_span(const tex_t *t, const view_t *v, const NVNcopyRegion *r, uint64_t row, uint64_t img);   // bytes ReadTexels spans; 0 for a bad region
int vk_texture_small_dirty(void);                   // a small mirrored target holds GPU texels its storage lacks
void vk_texture_write_back_small(uint64_t fence);   // writes those rendered by work up to fence back to storage
void vk_texture_debug(const VkTexImage *img, uint32_t *uploads, int *last_change, int *pages_written);   // vk_dump
int vk_texture_slot_swz(const dpool_ref *pool, int id, uint8_t swz[4]);
void vk_texture_slot_why(const dpool_ref *pool, int id, char *out, size_t cap);   // vk_dump: why a slot resolves to nothing
// A buffer texture (NVN_TEXTURE_TARGET_BUFFER) registered in slot id, texture lock held: its storage address, NVN
// format and element count. 0 when the slot holds no buffer texture.
int vk_texture_slot_buffer_locked(const dpool_ref *pool, int id, uint64_t *addr, int *format, uint32_t *elements);
// The target (NVN_TEXTURE_TARGET_*) the slot's descriptor or its view names, -1 for an empty slot. Reads the descriptor and
// nothing else, so any thread may ask at any time: vk_texture_by_id_locked makes and uploads the slot's image, which only
// the replay may do, in its order.
int vk_texture_slot_target_locked(const dpool_ref *pool, int id);
int vk_texture_read_image(const tex_t *t, const view_t *v, const NVNcopyRegion *r, uint8_t *dst, uint64_t row,
                          uint64_t img);            // always from the image (GPU copy, waited for); 0 on failure
int vk_texture_cpu_stale(uint64_t addr, uint64_t size);    // a GPU-written mirrored texture there has stale storage
uint64_t vk_texture_dirty_fence(uint64_t addr, uint64_t size);   // newest recorded writer of such a texture; 0: none
void vk_texture_write_back(uint64_t addr, uint64_t size);   // writes those images back into their storage (waits)
void vk_texture_range_gone(uint64_t lo, uint64_t size, VmaAllocation alloc);   // vk_pool_fini: drop the images there
void vk_texture_stats(uint64_t *images, uint64_t *uploads, uint64_t *reuploads);
// Entries now, live and released (TextureFinalize, kept until sweep_released), with the bytes of their own memory
// (images not bound into pool memory).
typedef struct { uint64_t live, released, own_live, own_released, bytes_live, bytes_released; } VkTexCensus;
void vk_texture_census(VkTexCensus *s);
void vk_texture_shutdown(void);                     // vk_mem_shutdown calls it
void vk_texture_new_submit(void);                   // a queue submit starts: draw bindings check storage again
uint32_t vk_texture_epoch(void);                    // the write-watch snapshot epoch vk_texture_new_submit started
VkSampler vk_sampler_by_id(const dpool_ref *pool, int id);
VkSampler vk_sampler_for(const samp_par *s);        // cached by content
int vk_sampler_params(const dpool_ref *pool, int id, samp_par *out);
int vk_sampler_params_locked(const dpool_ref *pool, int id, samp_par *out); // caller holds texture lock

// 8-bit RGBA PNG with stored deflate blocks (boot.c); stops with rt_fatal when the file cannot be written.
void rt_write_png(const char *path, const uint8_t *rgba, uint32_t w, uint32_t h);

// ---- submission, synchronisation, completion (vk_sync.c, vk_backend.c)
// Fence values are ctx->timeline values: each submission signals the next one, in submit order. A value counts as done
// once the GPU reached it and the completion thread ran its side effects. Guest or host threads.
void vk_sync_start(void);                  // vk_init (fatal without a device) and the completion thread; idempotent
uint64_t vk_sync_submit(const uint64_t *handles, int n, uint64_t submitted_ticks); // immutable front-end entry tick
uint64_t vk_sync_reserve(void);            // asynchronous replay: the value the next queued submission signals
int vk_sync_fence_wait(uint64_t value, uint64_t timeout_ns);   // 1 when done; 0 on timeout or a value never submitted
uint64_t vk_sync_fence_done(void);         // highest done value
uint64_t vk_sync_issued(void);             // newest submitted value (the one being recorded is this + 1)
void vk_sync_finish(void);                 // every submitted value done
void vk_sync_shutdown(void);               // finish, stop the completion thread, free the command buffers
// The op-stream replay (vk_exec.c): records the command handles of one submission into cb, which the caller has
// begun and ends. fence is the value this submission will signal. Returns the number of commands recorded into the
// command buffer it holds at the end (0: that one stays empty and is not submitted). A weak vk_sync.c version accepts
// empty streams only.
int vk_exec_record(VkCommandBuffer cb, const uint64_t *handles, int n, uint64_t fence, uint64_t submitted_ticks);
// Record internal GPU work through the same submission and completion lifetime as NVN command handles. CPU
// recording is synchronous. Only the queue owner or an exclusively drained/idle backend may call it, without
// simultaneous producers. Preserve queued-fence order; never nest submission or replay inside the callback.
typedef int (*VkSyncRecordFn)(VkCommandBuffer cb, uint64_t fence, uint64_t submitted_ticks, void *context);
uint64_t vk_sync_submit_record(VkSyncRecordFn record, void *context, uint64_t submitted_ticks);
// Inside vk_exec_record, outside a render pass: ends the command buffer recorded so far, submits it (after the upload
// batch) without a signal, and returns a new begun one for the rest of the submission. The submission's timeline value
// is signalled by its last part, whose signal covers every earlier part in submission order.
VkCommandBuffer vk_sync_split(void);
// Submit the recorded prefix and wait for its dedicated fence, without advancing the full submission's timeline.
// Replay thread, outside a render pass. Returns a fresh recording command buffer; old resources keep their lifetime.
VkCommandBuffer vk_sync_split_wait(void);
// TOTK_TRACE=perf: the replay notes each draw or dispatch of the part being timed (kind 0 draw, 1 indirect draw, 2
// dispatch, 3 indirect dispatch; a, b: the NVN 2 names of its vertex and fragment stages, or its compute stage and 0;
// work: vertices x instances or groups, 0 when indirect), so a slow part can name its work. vk_sync_noting: 1 while
// the part is timed. vk_sync_note_args: the indirect draw just noted takes its VkDrawIndexedIndirectCommand from this
// host address (an imported pool); a slow part reads them back once the GPU is done with it. vk_sync_note_write: a
// stage named `stage` stores into [addr, addr+size) of guest memory, so a slow part can tell which shader of the part
// wrote its largest indirect draw's arguments.
int vk_sync_noting(void);
void vk_sync_note(int kind, uint64_t a, uint64_t b, uint64_t work);
void vk_sync_note_args(uint64_t addr);
void vk_sync_note_write(uint64_t addr, uint64_t size, uint64_t stage);
// Runs fn(arg) on the completion thread once fence is done on the GPU (event writes, counter reports, sync state).
// Callbacks run in the order they were added, after those of earlier values; a value already done runs at once there.
void vk_completion_add(uint64_t fence, void (*fn)(void *), void *arg);
// gfx_vulkan_backend (vk_backend.c): presents go to a present thread and run after the submissions made before them.
void rdoc_init(void);                     // runtime/rdoc.c: TOTK_RDOC debug capture; before vkCreateInstance
int rdoc_active(void);
void rdoc_after_present(uint64_t frame);
void vk_present_drain(void);               // returns once every queued present was submitted to gfx_queue
int vk_replay_async(void);                 // TOTK_REPLAY_ASYNC (default 0): submissions replay on the replay thread
void vk_program_release(const prog_t *p);  // GfxBackend.program_release: vk_pipeline.c; weak no-op in vk_backend.c
void vk_backend_shutdown(void);            // presents, vk_sync_shutdown, vk_mem_shutdown, vk_shutdown in that order

// ---- pipelines (vk_pipeline.c)
// Binding model (comment block at the top of vk_pipeline.c): one descriptor set, set 0, per pipeline. Binding 0 is
// Ryujinx's support buffer (a uniform buffer every stage shares); the vertex stage keeps its own bindings, the fragment
// stage's follow them (its SPIR-V is renumbered). Set 0 is a push-descriptor set unless the pipeline needs more than
// maxPushDescriptors (32 here) descriptors; VkPipeInfo.bindings says what goes where. No push constants.
// Everything a graphics pipeline depends on, as the op stream carries it. Fields covered by dynamic state are read by
// vk_pipeline_set_dynamic only and left out of the pipeline key.
typedef struct VkPipeState {
    const GfxShader *vs, *fs;              // gfx_shader_get results; fs NULL: no fragment stage (depth only)
    int32_t color_fmt[8];                  // NVNformat of colour target i (OP_SET_RT), 0 none
    int32_t depth_fmt;                     // NVNformat of the depth/stencil target, 0 none
    uint8_t samples;                       // sample count of the targets; 0 or 1 single-sampled
    uint8_t prim;                          // NVN_DRAW_PRIMITIVE_* of the draw
    uint8_t depth_minus_w;                 // nvn_depth_minus_w(): clip-space depth is -w..w
    uint8_t depth_clamp, raster_discard;   // OP_DEPTH_CLAMP, OP_RASTER_DISCARD
    uint8_t y_flip;                        // the replay's viewports have negative heights (upper-left origin): the
                                           // front face is not mirrored
    uint8_t prim_restart;                  // the draw's indices restart its strip or fan at the all-ones value
                                           // (OP_PRIM_RESTART, set by op_draw_idx); dynamic state only
    uint8_t feedback;                      // the fragment shader samples an attachment of the pass in the feedback
                                           // layout: 1 colour, 2 depth/stencil (VK_PIPELINE_CREATE_*_FEEDBACK_LOOP_BIT_EXT)
    blend_st blend[8];                    // OP_BIND_STATE kind 0, indexed by blend_st.target
    color_st color;                        // kinds 1-5
    chmask_st chmask;
    ms_st ms;
    poly_st poly;
    ds_st ds;
    uint32_t vattr[16];                    // OP_BIND_VATTR: va_st words; attribute i feeds vertex shader Location i
    vs_st vstream[16];                     // OP_BIND_VSTREAM
    // Keep the legacy fields above byte-for-byte stable for pipeline-key records (and vk_known_list.h).
    const GfxShader *gs;                   // experimental ordinary GS; NULL keeps the existing VS/FS paths
} VkPipeState;
void vk_pipe_state_defaults(VkPipeState *s);   // NVN defaults of every state object (shaders and formats left 0)
enum { VK_PIPE_SUPPORT = GFX_RES_KINDS };      // VkPipeBinding.kind of the support buffer
#define VK_PIPE_ZERO_BINDING 16                // vertex binding of shader inputs without an attribute: bind a zeroed
                                               // buffer of at least 16 bytes there (stride 0)
typedef struct {
    uint16_t binding;                      // in its set
    uint8_t stage;                         // GFX_STAGE_* that declared it (support buffer: the first stage)
    uint8_t kind;                          // GFX_RES_* or VK_PIPE_SUPPORT
    VkDescriptorType type;
    uint16_t count;
    VkShaderStageFlags stages;
    const GfxShaderRes *res;               // the stage's reflection entry; NULL for the support buffer
    uint8_t set;                           // descriptor set: 0, or 1 for the fragment stage with independent layouts
} VkPipeBinding;
typedef struct {
    VkPipeline pipeline;                   // VK_NULL_HANDLE when creation failed
    VkPipelineLayout layout;
    VkDescriptorSetLayout set_layout;      // set 0
    int push;                              // 1: write set 0 with vkCmdPushDescriptorSetKHR; 0: allocate and bind a set
    VkPipelineBindPoint bind_point;
    uint32_t n_bindings;
    const VkPipeBinding *bindings;
    uint32_t vs_inputs;                    // Locations the vertex shader reads
    // Independent layouts (vk_caps.gpl): set 0 holds the vertex stage's bindings, set 1 the fragment stage's; bindings
    // are ordered by set. One of the two sets at most is a push set. n_sets 1: everything in set 0 (TOTK_GPL=0, compute).
    VkDescriptorSetLayout set_layout1;
    int push1;
    uint32_t n_sets;
    // Descriptor update template per set (vk_pipeline.c make_tpl): reads one VkDescSlot per descriptor, in binding order,
    // from the start of the set's descriptors. VK_NULL_HANDLE: the set is written with VkWriteDescriptorSet structs.
    VkDescriptorUpdateTemplate tpl[2];
} VkPipeInfo;
// One descriptor of the packed array a descriptor update template reads (VkPipeInfo.tpl), 24 bytes for every type; the
// bytes a type leaves unused are zero, so equal descriptors compare equal byte for byte.
typedef union { VkDescriptorImageInfo image; VkDescriptorBufferInfo buffer; VkBufferView view; uint64_t w[3]; } VkDescSlot;
// Both return the cached pipeline (created on first use; failures are cached and logged once). info: may be NULL.
// Valid until vk_pipeline_shutdown; thread-safe.
VkPipeline vk_pipeline_graphics(const VkPipeState *s, const VkPipeInfo **info);
// The replay's variant: after vk_pipeline_async_enable a missing pipeline is built by background workers and this
// returns VK_NULL_HANDLE with *pending 1 until it is ready (the draw is skipped); otherwise as vk_pipeline_graphics.
// wait_ms > 0 waits up to that long for a pending pipeline first. Pipelines built in a run are recorded to
// pipeline-keys.bin next to the pipeline cache and prebuilt at the next boot (TOTK_PIPE_PREBUILD=0: not).
VkPipeline vk_pipeline_graphics_async(const VkPipeState *s, const VkPipeInfo **info, int *pending, uint32_t wait_ms);
// rt_boot calls it unless --shot is given; TOTK_PIPE_SYNC=1 makes it a no-op. Probes never call it.
void vk_pipeline_async_enable(void);
void vk_pipeline_known(const VkPipeState *s);   // builds s in the background, for a draw that will come (vk_known.c)
int vk_pipeline_async_on(void);   // 1 after vk_pipeline_async_enable: graphics shaders are translated in the background too
// Boot prewarm, before the guest runs (rt_boot): loads the shaders pipeline-keys.bin names, translating the ones not
// cached under the current translator from their stored inputs, and builds every recorded pipeline, on all cores.
// No-op without vk_pipeline_async_enable, with TOTK_PIPE_PREBUILD=0 or with TOTK_GPU=null.
void vk_pipeline_prewarm(void);
VkPipeline vk_pipeline_compute(const GfxShader *cs, const VkPipeInfo **info);
// GitHub #64's test switches (vk_pipeline.c, chosen in vk_exec_draw.c compute_ready from CS_TEST / CS_TEST_MODE).
enum { VK_CS_TEST_NOOPT = 1, VK_CS_TEST_RECONVERGE = 2, VK_CS_TEST_SKIP = 4 };
VkPipeline vk_pipeline_compute_test(const GfxShader *cs, unsigned test, const VkPipeInfo **info);
// info: what a lookup returned without a pipeline. 1: the driver said it had no memory for it and it is made again later
// (vk_pipeline.c pipe_built); when a whole mirror's memory is on its way for it, the command being replayed runs again.
int vk_pipeline_no_memory(const VkPipeInfo *info);
// Records every dynamic state that VkPipeState determines, after binding a graphics pipeline: cull mode, front face,
// topology, depth and stencil tests and ops, depth bias enable, rasterizer discard, vertex input, and, where the GPU
// has them dynamic, depth clamp, polygon mode, blend enables, equations, write masks and alpha to coverage. The replay
// sets the rest: vkCmdSetViewportWithCount, vkCmdSetScissorWithCount, depth bias, blend constants, stencil compare and
// write masks and references; vertex buffers with vkCmdBindVertexBuffers2 (strides NULL when
// vk_pipeline_vertex_input_dynamic(), else from VkPipeState.vstream).
void vk_pipeline_set_dynamic(VkCommandBuffer cb, const VkPipeState *s);
int vk_pipeline_vertex_input_dynamic(void);    // 1: vertex input is VK_EXT_vertex_input_dynamic_state
// Translator answers from the bound state: attr_type from the vertex attribute formats (vs), frag_out_type from the
// colour target formats (fs). Other fields are left as they are; either pointer may be NULL.
void vk_pipeline_answers(const VkPipeState *s, GfxShaderAnswers *vs, GfxShaderAnswers *fs);
int vk_pipeline_tex_type(int nvn_target);      // NVN_TEXTURE_TARGET_* -> GFX_TEX_* (GfxShaderAnswers.tex_type)
#define NVN_STAGE_VS 0
#define NVN_STAGE_FS 1
#define NVN_STAGE_GS 2
#define NVN_STAGE_CS 5
// For vk_ahead.c (vk_exec_draw.c): the stage of p as the game gave it, 0 when it has none (NVN_STAGE_*); and the
// GfxShaderAnswers.tex_type of 32 texture or image handles in a pool, from their descriptors alone (no image is made or
// uploaded), 0 where nothing is known of one.
int vk_exec_program_stage(const prog_t *p, int stage, const uint8_t **control, const uint8_t **code);
void vk_exec_handle_types(const dpool_ref *pool, const uint64_t h[32], uint8_t type[32]);
int vk_pipeline_format_type(VkFormat f);       // GFX_TYPE_* a shader reads a colour format as (UINT, SINT or FLOAT)
uint32_t vk_pipeline_target_wmask(const VkPipeState *s, int i);   // colour write mask of target i the pipeline uses
VkPrimitiveTopology vk_pipeline_topology(int nvn_prim);   // quads -> triangle list, line loop -> strip: the replay
                                                          // rewrites those draws; polygon -> fan
uint8_t vk_geometry_input(uint32_t nvn_primitive);    // GFX_GEOMETRY_*; 0 for unsupported/emulated input primitives
VkFormat vk_vertex_format(int nvn_format, int *type);     // attribute format (supported fallback), GFX_TYPE_* in *type
PFN_vkCmdPushDescriptorSetKHR vk_pipeline_push_fn(void);  // after the first vk_pipeline_* call
// Descriptor update templates (after the first vk_pipeline_* call): NULL when templates are off (TOTK_DESC_TEMPLATE=0,
// a device below Vulkan 1.1) or, for the push variant, vkCmdPushDescriptorSetWithTemplateKHR is missing.
PFN_vkCmdPushDescriptorSetWithTemplateKHR vk_pipeline_push_tpl_fn(void);
PFN_vkUpdateDescriptorSetWithTemplate vk_pipeline_update_tpl_fn(void);
// Probe only: 1 selects stage-independent layouts for pipelines looked up from now on, 0 the shared set 0; returns
// the previous mode. 1 needs vk_caps.gpl (the independent-sets flag comes with the extension).
int vk_pipeline_set_indep(int on);
typedef struct { uint64_t graphics, compute, failures, hits, layouts, push_layouts, async_built, pending_skips; } VkPipeStats;
void vk_pipeline_stats(VkPipeStats *s);
void vk_pipeline_save(void);               // writes the VkPipelineCache to pipeline-cache.bin next to totk.exe
void vk_pipeline_autosave(void);           // vk_pipeline_save at most every 20 s, when pipelines were built since
void vk_pipeline_shutdown(void);           // waits for background builds, saves, destroys pipelines, layouts and the
                                           // cache; before vk_shutdown
int vk_pipeline_selftest(void);            // one graphics and one compute pipeline from census shaders; 0 on success

// Original fixed-function clear helper. Caller supplies a one-layer view and orders it with surrounding work.
void vk_clear_stencil_masked(VkCommandBuffer cb, VkFormat format, uint32_t samples, VkImageAspectFlags aspect,
                             VkImageView view, uint32_t width, uint32_t height, VkRect2D scissor,
                             uint32_t mask, uint32_t value);
void vk_clear_shutdown(VkDevice device);   // after device idle, before destroying the device

#include "vk_rec.h"   // last: its macros route the vkCmd* calls of every file that includes vk.h
