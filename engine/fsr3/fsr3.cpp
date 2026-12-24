// The five entry points of AMD's ffx-api on top of the FSR 3.1 upscaler and the Vulkan backend of AMD's SDK (sdk/), for
// Linux, where AMD ships no library: runtime/vk_ffx.c loads it as it loads AMD's own on Windows. Age of Decomp's own file.
//
// The SDK's front (ffx_api.cpp, ffx_provider.h) also asks the graphics driver for newer versions of an effect, through
// parts that AMD does not publish. There is one version here, so this file does without it: creating, dispatching and
// destroying a context are what ffx_provider_fsr3upscale.cpp of the SDK does (AMD, MIT: the notice is in every file of sdk/
// and in LICENSE).
#include "sdk/api/include/ffx_api.h"
#include "sdk/api/include/vk/ffx_api_vk.h"
#include "sdk/api/internal/ffx_interface.h"
#include "sdk/api/internal/ffx_message.h"
#include "sdk/backend/vk/ffx_vk.h"
#include "sdk/upscalers/fsr3/include/ffx_fsr3upscaler.h"
#include "sdk/upscalers/include/ffx_upscale.h"

#include <cstdlib>
#include <mutex>
#include <new>

#define VERSION_NAME "3.1.6"
static_assert(FFX_FSR3UPSCALER_VERSION_MAJOR == 3 && FFX_FSR3UPSCALER_VERSION_MINOR == 1 && FFX_FSR3UPSCALER_VERSION_PATCH == 6);
// The id AMD's library gives the same upscaler.
static const uint64_t VERSION_ID = 0xF5A5CA1Eull << 32 | (3u << 22 | 1u << 12 | 6u);

namespace {
struct Context {
    FfxInterface backend = {};
    void* scratch = nullptr;
    FfxFsr3UpscalerContext upscaler = {};
    bool created = false;
    FfxResourceInternal shared[3] = {};   // depth, motion vectors and last depth, dilated: a dispatch's to-and-fro
    int nshared = 0;
};

template <class T> const T* find(const ffxApiHeader* h, uint64_t type)
{
    for (; h; h = h->pNext)
        if (h->type == type) return reinterpret_cast<const T*>(h);
    return nullptr;
}

void destroy(Context* c)
{
    for (int i = 0; i < c->nshared; i++) c->backend.fpDestroyResource(&c->backend, c->shared[i], 0);
    if (c->created) ffxFsr3UpscalerContextDestroy(&c->upscaler);
    free(c->scratch);
    delete c;
}

std::mutex lock;   // the backend keeps the device in a global
ffxMessageCallback message;
}  // namespace

extern "C" {
void ffxSetPrintMessageCallback(ffxMessageCallback callback, uint32_t) { message = callback; }
void ffxPrintMessage(uint32_t type, const wchar_t* text) { if (message) message(type, text); }
bool ffxAssertReport(const char*, int32_t, const char*, const char*) { return true; }

FFX_API_ENTRY ffxReturnCode_t ffxCreateContext(ffxContext* context, ffxCreateContextDescHeader* desc, const ffxAllocationCallbacks*)
{
    if (!context || !desc) return FFX_API_RETURN_ERROR_PARAMETER;
    *context = nullptr;
    if (desc->type != FFX_API_CREATE_CONTEXT_DESC_TYPE_UPSCALE) return FFX_API_RETURN_NO_PROVIDER;
    const auto* up = reinterpret_cast<const ffxCreateContextDescUpscale*>(desc);
    const auto* vk = find<ffxCreateBackendVKDesc>(desc->pNext, FFX_API_CREATE_CONTEXT_DESC_TYPE_BACKEND_VK);
    if (!vk || !vk->deviceContext.vkDevice) return FFX_API_RETURN_ERROR_PARAMETER;
    // The shaders are built for the game's inputs alone (shaders.py): depth 1 near, motion of the render size without jitter.
    if (!(up->flags & FFX_UPSCALE_ENABLE_DEPTH_INVERTED) ||
        up->flags & (FFX_UPSCALE_ENABLE_DISPLAY_RESOLUTION_MOTION_VECTORS | FFX_UPSCALE_ENABLE_MOTION_VECTORS_JITTER_CANCELLATION))
        return FFX_API_RETURN_PROVIDER_NO_SUPPORT_NEW_DESCTYPE;
    std::lock_guard<std::mutex> hold(lock);
    ffxSetPrintMessageCallback(reinterpret_cast<ffxMessageCallback>(up->fpMessage), 0);
    Context* c = new (std::nothrow) Context;
    if (!c) return FFX_API_RETURN_ERROR_MEMORY;
    VkDeviceContext device = vk->deviceContext;
    size_t size = ffxGetScratchMemorySizeVK(device.vkPhysicalDevice, 1);
    c->scratch = calloc(1, size);
    FfxFsr3UpscalerContextDescription d = {};
    if (!c->scratch || ffxGetInterfaceVK(&c->backend, ffxGetDeviceVK(&device), c->scratch, size, 1) != FFX_OK) {
        destroy(c);
        return FFX_API_RETURN_ERROR_MEMORY;
    }
    d.backendInterface = c->backend;
    d.maxRenderSize = {up->maxRenderSize.width, up->maxRenderSize.height};
    d.maxUpscaleSize = {up->maxUpscaleSize.width, up->maxUpscaleSize.height};
    static const uint32_t flags[][2] = {{FFX_UPSCALE_ENABLE_HIGH_DYNAMIC_RANGE, FFX_FSR3UPSCALER_ENABLE_HIGH_DYNAMIC_RANGE},
        {FFX_UPSCALE_ENABLE_DEPTH_INVERTED, FFX_FSR3UPSCALER_ENABLE_DEPTH_INVERTED},
        {FFX_UPSCALE_ENABLE_DEPTH_INFINITE, FFX_FSR3UPSCALER_ENABLE_DEPTH_INFINITE},
        {FFX_UPSCALE_ENABLE_AUTO_EXPOSURE, FFX_FSR3UPSCALER_ENABLE_AUTO_EXPOSURE},
        {FFX_UPSCALE_ENABLE_DYNAMIC_RESOLUTION, FFX_FSR3UPSCALER_ENABLE_DYNAMIC_RESOLUTION},
        {FFX_UPSCALE_ENABLE_DEBUG_CHECKING, FFX_FSR3UPSCALER_ENABLE_DEBUG_CHECKING}};
    for (const auto& f : flags)
        if (up->flags & f[0]) d.flags |= f[1];
    d.fpMessage = reinterpret_cast<FfxFsr3UpscalerMessage>(up->fpMessage);
    FfxFsr3UpscalerSharedResourceDescriptions r = {};
    FfxErrorCode e = ffxFsr3UpscalerContextCreate(&c->upscaler, &d);
    c->created = e == FFX_OK;
    if (c->created) e = ffxFsr3UpscalerGetSharedResourceDescriptions(&c->upscaler, &r);
    const FfxCreateResourceDescription* each[3] = {&r.dilatedDepth, &r.dilatedMotionVectors, &r.reconstructedPrevNearestDepth};
    while (e == FFX_OK && c->nshared < 3) {
        e = c->backend.fpCreateResource(&c->backend, each[c->nshared], 0, &c->shared[c->nshared]);
        if (e == FFX_OK) c->nshared++;
    }
    if (e != FFX_OK) {
        destroy(c);
        return FFX_API_RETURN_ERROR_RUNTIME_ERROR;
    }
    *context = c;
    return FFX_API_RETURN_OK;
}

FFX_API_ENTRY ffxReturnCode_t ffxDestroyContext(ffxContext* context, const ffxAllocationCallbacks*)
{
    if (!context) return FFX_API_RETURN_ERROR_PARAMETER;
    std::lock_guard<std::mutex> hold(lock);
    if (*context) destroy(static_cast<Context*>(*context));
    *context = nullptr;
    return FFX_API_RETURN_OK;
}

FFX_API_ENTRY ffxReturnCode_t ffxConfigure(ffxContext*, const ffxConfigureDescHeader*) { return FFX_API_RETURN_ERROR_UNKNOWN_DESCTYPE; }

FFX_API_ENTRY ffxReturnCode_t ffxQuery(ffxContext*, ffxQueryDescHeader* desc)
{
    if (!desc) return FFX_API_RETURN_ERROR_PARAMETER;
    if (desc->type == FFX_API_QUERY_DESC_TYPE_GET_VERSIONS) {
        auto* q = reinterpret_cast<ffxQueryDescGetVersions*>(desc);
        if (!q->outputCount) return FFX_API_RETURN_ERROR_PARAMETER;
        bool ours = (q->createDescType & FFX_API_EFFECT_MASK) == FFX_API_EFFECT_ID_UPSCALE;
        if (ours && *q->outputCount) {
            if (q->versionIds) q->versionIds[0] = VERSION_ID;
            if (q->versionNames) q->versionNames[0] = VERSION_NAME;
        }
        *q->outputCount = ours;
        return FFX_API_RETURN_OK;
    }
    if (desc->type == FFX_API_QUERY_DESC_TYPE_GET_PROVIDER_VERSION) {
        auto* q = reinterpret_cast<ffxQueryGetProviderVersion*>(desc);
        q->versionId = VERSION_ID;
        q->versionName = VERSION_NAME;
        return FFX_API_RETURN_OK;
    }
    return FFX_API_RETURN_ERROR_UNKNOWN_DESCTYPE;
}

FFX_API_ENTRY ffxReturnCode_t ffxDispatch(ffxContext* context, const ffxDispatchDescHeader* desc)
{
    if (!context || !*context || !desc) return FFX_API_RETURN_ERROR_PARAMETER;
    if (desc->type != FFX_API_DISPATCH_DESC_TYPE_UPSCALE) return FFX_API_RETURN_ERROR_UNKNOWN_DESCTYPE;
    std::lock_guard<std::mutex> hold(lock);
    auto* c = static_cast<Context*>(*context);
    const auto* u = reinterpret_cast<const ffxDispatchDescUpscale*>(desc);
    FfxFsr3UpscalerDispatchDescription d = {};
    d.commandList = u->commandList;
    d.color = u->color;
    d.depth = u->depth;
    d.motionVectors = u->motionVectors;
    d.exposure = u->exposure;
    d.reactive = u->reactive;
    d.transparencyAndComposition = u->transparencyAndComposition;
    d.output = u->output;
    d.jitterOffset = {u->jitterOffset.x, u->jitterOffset.y};
    d.motionVectorScale = {u->motionVectorScale.x, u->motionVectorScale.y};
    d.renderSize = {u->renderSize.width, u->renderSize.height};
    d.upscaleSize = {u->upscaleSize.width, u->upscaleSize.height};
    d.reset = u->reset;
    d.enableSharpening = u->enableSharpening;
    d.sharpness = u->sharpness;
    d.frameTimeDelta = u->frameTimeDelta;
    d.preExposure = u->preExposure;
    d.cameraNear = u->cameraNear;
    d.cameraFar = u->cameraFar;
    d.cameraFovAngleVertical = u->cameraFovAngleVertical;
    d.viewSpaceToMetersFactor = u->viewSpaceToMetersFactor;
    d.flags = u->flags & FFX_UPSCALE_FLAG_DRAW_DEBUG_VIEW ? FFX_FSR3UPSCALER_DISPATCH_DRAW_DEBUG_VIEW : 0;
    d.dilatedDepth = c->backend.fpGetResource(&c->backend, c->shared[0]);
    d.dilatedMotionVectors = c->backend.fpGetResource(&c->backend, c->shared[1]);
    d.reconstructedPrevNearestDepth = c->backend.fpGetResource(&c->backend, c->shared[2]);
    return ffxFsr3UpscalerContextDispatch(&c->upscaler, &d) == FFX_OK ? FFX_API_RETURN_OK : FFX_API_RETURN_ERROR_RUNTIME_ERROR;
}
}
