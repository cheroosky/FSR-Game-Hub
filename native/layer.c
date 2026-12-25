/* The layer between a game and the screen: frame generation, Anti-Lag and the motion sense for Boost, for any Vulkan game
 * and any Windows game that Proton runs through Vulkan. Loaded only when FGH_LAYER=1.
 *
 *   FGH_FRAME_GEN=1   show an invented frame between every two real ones
 *   FGH_ANTI_LAG=1|2  keep the game from queueing frames: 1 = at most one waits, 2 = none (lowest delay, may cost frames)
 *   FGH_BOOST=1       work out 3D scenery at half detail while the picture moves fast (2 = always, for testing)
 *   FGH_LOG=1         say on stderr what happens
 *
 * With frame generation the game draws into pictures of ours, and a thread of ours owns the real ones. Everything of ours runs
 * on two compute queues of its own, so the game's queues are never touched and need no locks: one takes the game's frames and
 * waits for them to be drawn, the other shows finished pictures and must never get stuck behind the first. */
#include "fg.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vk_layer.h>

#define SHOW __attribute__((visibility("default")))
#define MAX_IMAGES 16
#define RING 6
#define LOG(...) do { if (conf.log) { fprintf(stderr, "fsr-game-hub: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static struct { bool frame_gen, ours /* the game draws into our pictures */, log; int anti_lag, boost; } conf;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;     /* guards the lists below */

typedef struct instance {
    VkInstance h;
    bool modern;                            /* the game speaks Vulkan 1.3, as everything from Proton does */
    PFN_vkGetInstanceProcAddr get;
    PFN_vkDestroyInstance DestroyInstance;
    PFN_vkEnumeratePhysicalDevices EnumeratePhysicalDevices;
    PFN_vkGetPhysicalDeviceQueueFamilyProperties GetQueues;
    PFN_vkGetPhysicalDeviceMemoryProperties GetMemory;
    PFN_vkGetPhysicalDeviceFormatProperties GetFormat;
    PFN_vkGetPhysicalDeviceSurfaceSupportKHR SurfaceSupport;
    PFN_vkGetPhysicalDeviceSurfaceCapabilitiesKHR SurfaceCaps;
    PFN_vkEnumerateDeviceExtensionProperties Extensions;
    PFN_vkGetPhysicalDeviceFeatures2 Features2;
    struct instance *next;
} instance;

#define DEVICE_FUNCTIONS(X) \
    X(DestroyDevice) X(DeviceWaitIdle) X(CreateSwapchainKHR) X(DestroySwapchainKHR) X(GetSwapchainImagesKHR) X(AcquireNextImageKHR) \
    X(QueuePresentKHR) X(QueueSubmit) X(CreateSemaphore) X(DestroySemaphore) X(CreateFence) X(DestroyFence) X(WaitForFences) \
    X(ResetFences) X(CreateCommandPool) X(DestroyCommandPool) X(AllocateCommandBuffers) X(BeginCommandBuffer) X(EndCommandBuffer) \
    X(CmdCopyImage) X(GetDeviceQueue) X(QueueWaitIdle) X(CreateGraphicsPipelines)

typedef struct device {
    VkDevice h;
    VkPhysicalDevice gpu;
    instance *in;
    PFN_vkGetDeviceProcAddr get;
#define X(n) PFN_vk##n n;
    DEVICE_FUNCTIONS(X)
#undef X
    PFN_vkAcquireNextImage2KHR AcquireNextImage2KHR;
    PFN_vkSetDeviceLoaderData set_loader_data;
    PFN_vkCmdBeginRendering CmdBeginRendering;
    PFN_vkCmdSetFragmentShadingRateKHR CmdSetFragmentShadingRateKHR;
    bool can_boost;
    int coarse;                             /* 1 while Boost is lowering the detail */
    fg_vk fg;
    VkPhysicalDeviceMemoryProperties mem;
    uint32_t families[8], family_count;     /* every queue family the game asked for, and ours */
    int family;                             /* ours; -1 = none, so no frame generation */
    uint32_t queue_index, queue_count;
    VkQueue queue, show_queue;              /* the same one if the card has only one to spare */
    pthread_mutex_t queue_lock;
    struct swapchain *chains;
    struct device *next;
} device;

typedef struct { VkCommandBuffer cmd; VkFence fence; VkSemaphore got; bool busy; } slot;

typedef struct swapchain {
    device *d;
    VkSwapchainKHR h;
    bool generate;
    /* Anti-Lag without frame generation: one semaphore per picture, one fence per frame */
    VkSemaphore done[MAX_IMAGES];
    slot frames[RING];
    uint32_t frame;
    /* frame generation */
    uint32_t w, height, count, real_count;
    VkImage real[MAX_IMAGES], mine[MAX_IMAGES];
    VkDeviceMemory memory[MAX_IMAGES];
    bool taken[MAX_IMAGES];
    uint64_t freed[MAX_IMAGES], clock;
    VkFence copied[MAX_IMAGES];             /* done when we have what we need from this picture */
    uint32_t copied_in[MAX_IMAGES];
    VkCommandPool pool, worker_pool;
    slot shows[RING];
    uint32_t show;
    fg g;
    uint32_t seen;
    pthread_t worker;
    pthread_mutex_t m;
    pthread_cond_t changed;
    bool pending, stop, started;
    struct { int now; bool invented; VkFence done; } job;
    double last, interval;                  /* when the card finished the last frame, and how far apart they come */
    double told;
    uint32_t told_shown, told_seen, shown;
    double gap_sum, gap_square, shown_at;
    VkResult result;
    struct swapchain *next;
} swapchain;

static instance *instances;
static device *devices;

static double seconds(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (double)t.tv_sec + (double)t.tv_nsec * 1e-9; }
static void sleep_until(double t)
{
    struct timespec ts = { (time_t)t, (long)((t - (double)(time_t)t) * 1e9) };
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == 4 /* EINTR */) { }
}

static void settings(void)
{
    const char *v;
    conf.frame_gen = (v = getenv("FGH_FRAME_GEN")) && *v == '1';
    conf.anti_lag = (v = getenv("FGH_ANTI_LAG")) ? atoi(v) : 0;
    conf.boost = (v = getenv("FGH_BOOST")) ? atoi(v) : 0;
    conf.ours = conf.frame_gen || conf.boost;
    conf.log = (v = getenv("FGH_LOG")) && *v == '1';
}

/* Loader handles start with a pointer that all objects of one instance or device share. */
#define KEY(h) (*(void **)(h))
static instance *find_instance(void *h)
{
    pthread_mutex_lock(&lock);
    instance *i = instances;
    while (i && KEY(i->h) != KEY(h)) i = i->next;
    pthread_mutex_unlock(&lock);
    return i;
}
static device *find_device(void *h)
{
    pthread_mutex_lock(&lock);
    device *d = devices;
    while (d && KEY(d->h) != KEY(h)) d = d->next;
    pthread_mutex_unlock(&lock);
    return d;
}
static swapchain *find_chain(device *d, VkSwapchainKHR h)
{
    pthread_mutex_lock(&lock);
    swapchain *s = d->chains;
    while (s && s->h != h) s = s->next;
    pthread_mutex_unlock(&lock);
    return s;
}

/* ---- instance ---- */

static VKAPI_ATTR VkResult VKAPI_CALL CreateInstance(const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *al, VkInstance *out)
{
    pthread_once(&once, settings);
    VkLayerInstanceCreateInfo *l = (VkLayerInstanceCreateInfo *)ci->pNext;
    while (l && !(l->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO && l->function == VK_LAYER_LINK_INFO))
        l = (VkLayerInstanceCreateInfo *)l->pNext;
    if (!l)
        return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr get = l->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    l->u.pLayerInfo = l->u.pLayerInfo->pNext;
    VkResult r = ((PFN_vkCreateInstance)get(NULL, "vkCreateInstance"))(ci, al, out);
    if (r)
        return r;
    instance *i = calloc(1, sizeof *i);
    if (!i)
        return VK_ERROR_OUT_OF_HOST_MEMORY;
    i->h = *out, i->get = get;
    i->modern = ci->pApplicationInfo && ci->pApplicationInfo->apiVersion >= VK_API_VERSION_1_3;
    i->DestroyInstance = (PFN_vkDestroyInstance)get(*out, "vkDestroyInstance");
    i->EnumeratePhysicalDevices = (PFN_vkEnumeratePhysicalDevices)get(*out, "vkEnumeratePhysicalDevices");
    i->GetQueues = (PFN_vkGetPhysicalDeviceQueueFamilyProperties)get(*out, "vkGetPhysicalDeviceQueueFamilyProperties");
    i->GetMemory = (PFN_vkGetPhysicalDeviceMemoryProperties)get(*out, "vkGetPhysicalDeviceMemoryProperties");
    i->GetFormat = (PFN_vkGetPhysicalDeviceFormatProperties)get(*out, "vkGetPhysicalDeviceFormatProperties");
    i->SurfaceSupport = (PFN_vkGetPhysicalDeviceSurfaceSupportKHR)get(*out, "vkGetPhysicalDeviceSurfaceSupportKHR");
    i->SurfaceCaps = (PFN_vkGetPhysicalDeviceSurfaceCapabilitiesKHR)get(*out, "vkGetPhysicalDeviceSurfaceCapabilitiesKHR");
    i->Extensions = (PFN_vkEnumerateDeviceExtensionProperties)get(*out, "vkEnumerateDeviceExtensionProperties");
    i->Features2 = (PFN_vkGetPhysicalDeviceFeatures2)get(*out, "vkGetPhysicalDeviceFeatures2");
    if (!i->Features2)
        i->Features2 = (PFN_vkGetPhysicalDeviceFeatures2)get(*out, "vkGetPhysicalDeviceFeatures2KHR");
    pthread_mutex_lock(&lock);
    i->next = instances, instances = i;
    pthread_mutex_unlock(&lock);
    return r;
}

static VKAPI_ATTR void VKAPI_CALL DestroyInstance(VkInstance h, const VkAllocationCallbacks *al)
{
    if (!h)
        return;
    pthread_mutex_lock(&lock);
    instance **p = &instances, *i;
    while (*p && KEY((*p)->h) != KEY(h)) p = &(*p)->next;
    i = *p;
    if (i) *p = i->next;
    pthread_mutex_unlock(&lock);
    if (i) {
        i->DestroyInstance(h, al);
        free(i);
    }
}

/* Games may wait for a picture of theirs to reach the screen, or time it. The pictures that reach the screen are ours,
 * so with frame generation those extensions are hidden and games fall back to doing without. */
static bool hidden(const char *name)
{
    static const char *const names[] = { "VK_KHR_present_wait", "VK_KHR_present_id", "VK_KHR_present_wait2", "VK_KHR_present_id2", "VK_EXT_present_timing",
        "VK_EXT_swapchain_maintenance1", "VK_KHR_swapchain_maintenance1", "VK_GOOGLE_display_timing", "VK_NV_low_latency2", "VK_KHR_shared_presentable_image" };
    for (size_t i = 0; conf.ours && i < sizeof names / sizeof *names; i++)
        if (!strcmp(name, names[i]))
            return true;
    return false;
}

static VKAPI_ATTR VkResult VKAPI_CALL Extensions(VkPhysicalDevice gpu, const char *layer, uint32_t *n, VkExtensionProperties *out)
{
    if (layer && !strcmp(layer, "VK_LAYER_FGH")) {
        *n = 0;
        return VK_SUCCESS;
    }
    instance *i = find_instance(gpu);
    if (layer || !conf.ours)
        return i->Extensions(gpu, layer, n, out);
    uint32_t all = 0, kept = 0;
    VkResult r = i->Extensions(gpu, NULL, &all, NULL);
    VkExtensionProperties *e = calloc(all + 1, sizeof *e);
    if (r || !e || (r = i->Extensions(gpu, NULL, &all, e)) < 0) {
        free(e);
        return r ? r : VK_ERROR_OUT_OF_HOST_MEMORY;
    }
    for (uint32_t k = 0; k < all; k++) {
        if (hidden(e[k].extensionName))
            continue;
        if (out && kept < *n)
            out[kept] = e[k];
        kept++;
    }
    free(e);
    r = out && *n < kept ? VK_INCOMPLETE : VK_SUCCESS;
    if (!out || *n > kept)
        *n = kept;
    return r;
}

static VKAPI_ATTR void VKAPI_CALL Features2(VkPhysicalDevice gpu, VkPhysicalDeviceFeatures2 *f)
{
    find_instance(gpu)->Features2(gpu, f);
    if (!conf.ours)
        return;
    for (VkBaseOutStructure *s = f->pNext; s; s = s->pNext)
        switch ((int)s->sType) {        /* each of these is one VkBool32 after the header */
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_WAIT_FEATURES_KHR:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_ID_FEATURES_KHR:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_WAIT_2_FEATURES_KHR:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_ID_2_FEATURES_KHR:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SWAPCHAIN_MAINTENANCE_1_FEATURES_EXT:
            ((VkPhysicalDevicePresentIdFeaturesKHR *)s)->presentId = VK_FALSE;
        }
}

/* ---- device ---- */

static VKAPI_ATTR VkResult VKAPI_CALL CreateDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *ci, const VkAllocationCallbacks *al, VkDevice *out)
{
    instance *in = find_instance(gpu);
    VkLayerDeviceCreateInfo *l = (VkLayerDeviceCreateInfo *)ci->pNext, *data = l;
    while (l && !(l->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && l->function == VK_LAYER_LINK_INFO))
        l = (VkLayerDeviceCreateInfo *)l->pNext;
    while (data && !(data->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && data->function == VK_LOADER_DATA_CALLBACK))
        data = (VkLayerDeviceCreateInfo *)data->pNext;
    if (!l || !in)
        return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr get_i = l->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    PFN_vkGetDeviceProcAddr get = l->u.pLayerInfo->pfnNextGetDeviceProcAddr;
    l->u.pLayerInfo = l->u.pLayerInfo->pNext;
    PFN_vkCreateDevice create = (PFN_vkCreateDevice)get_i(in->h, "vkCreateDevice");

    device *d = calloc(1, sizeof *d);
    if (!d)
        return VK_ERROR_OUT_OF_HOST_MEMORY;
    d->family = -1;
    bool draws = false;
    for (uint32_t i = 0; i < ci->enabledExtensionCount; i++)
        draws |= !strcmp(ci->ppEnabledExtensionNames[i], "VK_KHR_swapchain");

    /* one more compute queue, next to whatever the game asked for */
    VkDeviceCreateInfo mine = *ci;
    VkDeviceQueueCreateInfo q[16];
    static const float ones[16] = { 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1 };
    float priorities[16];
    if (conf.ours && draws && ci->queueCreateInfoCount < 8) {
        VkQueueFamilyProperties f[16];
        uint32_t n = 16;
        in->GetQueues(gpu, &n, f);
        memcpy(q, ci->pQueueCreateInfos, ci->queueCreateInfoCount * sizeof *q);
        for (uint32_t i = 0; i < n && d->family < 0; i++) {
            if (!(f[i].queueFlags & VK_QUEUE_COMPUTE_BIT) || (f[i].queueFlags & VK_QUEUE_GRAPHICS_BIT))
                continue;
            uint32_t k = 0;
            while (k < ci->queueCreateInfoCount && q[k].queueFamilyIndex != i) k++;
            if (k == ci->queueCreateInfoCount) {
                q[k] = (VkDeviceQueueCreateInfo){ VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = i, .queueCount = f[i].queueCount > 1 ? 2 : 1, .pQueuePriorities = ones };
                mine.queueCreateInfoCount++;
                d->family = (int)i, d->queue_index = 0, d->queue_count = q[k].queueCount;
            } else if (q[k].queueCount < f[i].queueCount && q[k].queueCount < 14 && !q[k].flags) {
                memcpy(priorities, q[k].pQueuePriorities, q[k].queueCount * sizeof(float));
                priorities[q[k].queueCount] = priorities[q[k].queueCount + 1] = 1;
                d->family = (int)i, d->queue_index = q[k].queueCount;
                d->queue_count = f[i].queueCount - q[k].queueCount > 1 ? 2 : 1;
                q[k].queueCount += d->queue_count;
                q[k].pQueuePriorities = priorities;
            }
        }
        if (d->family >= 0)
            mine.pQueueCreateInfos = q;
    }
    /* Our shaders write pictures without naming their format; the game may not have switched that on. */
    VkPhysicalDeviceFeatures features = { 0 };
    VkPhysicalDeviceFeatures2 *more = (VkPhysicalDeviceFeatures2 *)ci->pNext;
    while (more && more->sType != VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2) more = more->pNext;
    VkBool32 *writes = more ? &more->features.shaderStorageImageWriteWithoutFormat : NULL, before = writes ? *writes : VK_FALSE;
    if (d->family >= 0 && writes)
        *writes = VK_TRUE;
    else if (d->family >= 0) {
        if (ci->pEnabledFeatures)
            features = *ci->pEnabledFeatures;
        features.shaderStorageImageWriteWithoutFormat = VK_TRUE;
        mine.pEnabledFeatures = &features;
    }
    /* Boost needs the card's switch for coarser shading, which few games turn on themselves. */
    VkPhysicalDeviceFragmentShadingRateFeaturesKHR rate = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FRAGMENT_SHADING_RATE_FEATURES_KHR }, *theirs = NULL;
    VkBool32 rate_before = VK_FALSE;
    const char **names = NULL;
    if (conf.boost && in->Features2 && in->modern) {
        VkPhysicalDeviceFeatures2 ask = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, &rate, { 0 } };
        in->Features2(gpu, &ask);
        bool has = false;
        for (uint32_t i = 0; i < ci->enabledExtensionCount; i++)
            has |= !strcmp(ci->ppEnabledExtensionNames[i], "VK_KHR_fragment_shading_rate");
        d->can_boost = rate.pipelineFragmentShadingRate && (has || (names = malloc((ci->enabledExtensionCount + 1) * sizeof *names)));
        rate.primitiveFragmentShadingRate = rate.attachmentFragmentShadingRate = VK_FALSE;
        for (VkBaseOutStructure *n = (VkBaseOutStructure *)ci->pNext; n; n = n->pNext)
            if (n->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FRAGMENT_SHADING_RATE_FEATURES_KHR)
                theirs = (VkPhysicalDeviceFragmentShadingRateFeaturesKHR *)n;
        if (d->can_boost && names) {
            memcpy(names, ci->ppEnabledExtensionNames, ci->enabledExtensionCount * sizeof *names);
            names[mine.enabledExtensionCount++] = "VK_KHR_fragment_shading_rate";
            mine.ppEnabledExtensionNames = names;
        }
        if (d->can_boost && theirs) {
            rate_before = theirs->pipelineFragmentShadingRate;
            theirs->pipelineFragmentShadingRate = VK_TRUE;
        } else if (d->can_boost) {
            rate.pNext = (void *)mine.pNext;
            mine.pNext = &rate;
        }
    }
    VkResult r = create(gpu, &mine, al, out);
    if (theirs)
        theirs->pipelineFragmentShadingRate = rate_before;
    free(names);
    if (writes)
        *writes = before;
    if (r) {
        free(d);
        return r;
    }
    d->h = *out, d->gpu = gpu, d->in = in, d->get = get;
    d->set_loader_data = data ? data->u.pfnSetDeviceLoaderData : NULL;
#define X(n) d->n = (PFN_vk##n)get(*out, "vk" #n);
    DEVICE_FUNCTIONS(X)
#undef X
    d->AcquireNextImage2KHR = (PFN_vkAcquireNextImage2KHR)get(*out, "vkAcquireNextImage2KHR");
    d->CmdBeginRendering = (PFN_vkCmdBeginRendering)get(*out, "vkCmdBeginRendering");
    if (!d->CmdBeginRendering)
        d->CmdBeginRendering = (PFN_vkCmdBeginRendering)get(*out, "vkCmdBeginRenderingKHR");
    d->CmdSetFragmentShadingRateKHR = (PFN_vkCmdSetFragmentShadingRateKHR)get(*out, "vkCmdSetFragmentShadingRateKHR");
    d->can_boost &= d->CmdBeginRendering && d->CmdSetFragmentShadingRateKHR;
    d->coarse = conf.boost > 1;
    if (conf.boost)
        LOG("Boost %s", d->can_boost ? "ready" : "not possible in this game");
    pthread_mutex_init(&d->queue_lock, NULL);
    if (d->family >= 0 && (!d->set_loader_data || !fg_load(&d->fg, *out, get)))
        d->family = -1;
    if (d->family >= 0) {
        in->GetMemory(gpu, &d->mem);
        d->GetDeviceQueue(*out, (uint32_t)d->family, d->queue_index, &d->queue);
        d->set_loader_data(*out, d->queue);
        d->show_queue = d->queue;
        if (d->queue_count > 1) {
            d->GetDeviceQueue(*out, (uint32_t)d->family, d->queue_index + 1, &d->show_queue);
            d->set_loader_data(*out, d->show_queue);
        }
        for (uint32_t i = 0; i < mine.queueCreateInfoCount; i++) {
            uint32_t k = 0;
            while (k < d->family_count && d->families[k] != q[i].queueFamilyIndex) k++;
            if (k == d->family_count && k < 8)
                d->families[d->family_count++] = q[i].queueFamilyIndex;
        }
    }
    pthread_mutex_lock(&lock);
    d->next = devices, devices = d;
    pthread_mutex_unlock(&lock);
    return r;
}

static VKAPI_ATTR void VKAPI_CALL DestroyDevice(VkDevice h, const VkAllocationCallbacks *al)
{
    if (!h)
        return;
    pthread_mutex_lock(&lock);
    device **p = &devices, *d;
    while (*p && KEY((*p)->h) != KEY(h)) p = &(*p)->next;
    d = *p;
    if (d) *p = d->next;
    pthread_mutex_unlock(&lock);
    if (d) {
        d->DestroyDevice(h, al);
        pthread_mutex_destroy(&d->queue_lock);
        free(d);
    }
}

/* ---- showing pictures ---- */

static bool make_slots(device *d, slot *s, VkCommandPool pool, bool semaphores)
{
    for (int i = 0; i < RING; i++) {
        VkCommandBufferAllocateInfo ai = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1 };
        VkFenceCreateInfo fi = { VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
        VkSemaphoreCreateInfo si = { VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO };
        if (d->CreateFence(d->h, &fi, NULL, &s[i].fence) || (semaphores && d->CreateSemaphore(d->h, &si, NULL, &s[i].got)))
            return false;
        if (pool && (d->AllocateCommandBuffers(d->h, &ai, &s[i].cmd) || d->set_loader_data(d->h, s[i].cmd)))
            return false;
    }
    return true;
}

static void wait_slot(device *d, slot *s)
{
    if (s->busy) {
        d->WaitForFences(d->h, 1, &s->fence, VK_TRUE, 1000000000);
        d->ResetFences(d->h, 1, &s->fence);
        s->busy = false;
    }
}

static void barrier(device *d, VkCommandBuffer cmd, VkImage image, VkImageLayout from, VkImageLayout to, VkAccessFlags before, VkAccessFlags after)
{
    VkImageMemoryBarrier b = { VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, NULL, before, after, from, to, VK_QUEUE_FAMILY_IGNORED, VK_QUEUE_FAMILY_IGNORED,
                               image, { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
    d->fg.CmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                             VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 0, NULL, 0, NULL, 1, &b);
}

static void copy(swapchain *s, VkCommandBuffer cmd, VkImage from, VkImageLayout fl, VkImage to, VkImageLayout tl)
{
    VkImageCopy r = { { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, { 0, 0, 0 }, { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, { 0, 0, 0 }, { s->w, s->height, 1 } };
    s->d->CmdCopyImage(cmd, from, fl, to, tl, 1, &r);
}

static VkResult submit(device *d, VkQueue queue, slot *s, uint32_t waits, const VkSemaphore *wait, VkSemaphore signal)
{
    VkPipelineStageFlags at[8];
    for (uint32_t i = 0; i < waits && i < 8; i++) at[i] = VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT;
    VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO, NULL, waits, wait, at, 1, &s->cmd, signal ? 1 : 0, &signal };
    pthread_mutex_lock(&d->queue_lock);
    VkResult r = d->QueueSubmit(queue, 1, &si, s->fence);
    pthread_mutex_unlock(&d->queue_lock);
    s->busy = !r;
    return r;
}

static VkResult begin(device *d, slot *s)
{
    VkCommandBufferBeginInfo bi = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    return d->BeginCommandBuffer(s->cmd, &bi);
}

/* Puts one of our pictures on the screen. Only the worker thread comes here. */
static VkResult put(swapchain *s, VkImage from)
{
    device *d = s->d;
    slot *k = &s->shows[s->show++ % RING];
    uint32_t i;
    wait_slot(d, k);
    VkResult r = d->AcquireNextImageKHR(d->h, s->h, 2000000000ull, k->got, VK_NULL_HANDLE, &i);
    if (r == VK_TIMEOUT || r == VK_NOT_READY)
        return VK_SUCCESS;          /* hidden window: skip this one */
    if (r < 0)
        return r;
    if ((r = begin(d, k)))
        return r;
    barrier(d, k->cmd, s->real[i], VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 0, VK_ACCESS_TRANSFER_WRITE_BIT);
    copy(s, k->cmd, from, VK_IMAGE_LAYOUT_GENERAL, s->real[i], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
    barrier(d, k->cmd, s->real[i], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_ACCESS_TRANSFER_WRITE_BIT, 0);
    if ((r = d->EndCommandBuffer(k->cmd)) || (r = submit(d, d->show_queue, k, 1, &k->got, s->done[i])))
        return r;
    VkPresentInfoKHR pi = { VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, NULL, 1, &s->done[i], 1, &s->h, &i, NULL };
    pthread_mutex_lock(&d->queue_lock);
    r = d->QueuePresentKHR(d->show_queue, &pi);
    pthread_mutex_unlock(&d->queue_lock);
    if (conf.log) {
        d->WaitForFences(d->h, 1, &k->fence, VK_TRUE, 100000000);       /* measure when it is ready, not when it was asked for */
        double t = seconds(), gap = t - s->shown_at;
        s->shown_at = t;
        s->shown++;
        s->gap_sum += gap, s->gap_square += gap * gap;
        if (t - s->told >= 1) {
            uint32_t n = s->shown - s->told_shown, seen = __atomic_load_n(&s->seen, __ATOMIC_RELAXED);
            double mean = s->gap_sum / n, spread = s->gap_square / n - mean * mean;
            if (s->told > 0)
                LOG("game %.0f fps, screen %.0f fps, %.2f ms between pictures, squared unevenness %.3f ms2",
                    (seen - s->told_seen) / (t - s->told), n / (t - s->told), mean * 1e3, spread * 1e6);
            s->told = t, s->told_shown = s->shown, s->told_seen = seen, s->gap_sum = s->gap_square = 0;
        }
    }
    return r;
}

static void *work(void *arg)
{
    swapchain *s = arg;
    for (;;) {
        pthread_mutex_lock(&s->m);
        while (!s->pending && !s->stop)
            pthread_cond_wait(&s->changed, &s->m);
        if (s->stop) {
            pthread_mutex_unlock(&s->m);
            return NULL;
        }
        __typeof__(s->job) j = s->job;
        pthread_mutex_unlock(&s->m);
        /* Games hand frames over long before the card has drawn them. Time things by when they are really done. */
        s->d->WaitForFences(s->d->h, 1, &j.done, VK_TRUE, 1000000000);
        double at = seconds(), step = at - s->last;
        s->last = at;
        /* follow the game's pace, but not a single hiccup */
        double pace = s->interval <= 0 || step > 0.25 ? (step < 0.25 ? step : 0) : s->interval + (step - s->interval) * 0.15;
        __atomic_store(&s->interval, &pace, __ATOMIC_RELAXED);
        j.invented = j.invented && pace > 0 && pace < 0.08;
        VkResult r = j.invented ? put(s, s->g.result.image) : VK_SUCCESS;
        /* the invented picture is on its way, so the next one may be started */
        pthread_mutex_lock(&s->m);
        s->pending = false;
        pthread_cond_broadcast(&s->changed);
        pthread_mutex_unlock(&s->m);
        if (r >= 0) {
            if (j.invented)
                sleep_until(at + pace * 0.5);
            r = put(s, s->g.color[j.now].image);
        }
        if (r) {
            pthread_mutex_lock(&s->m);
            s->result = r;
            pthread_mutex_unlock(&s->m);
        }
    }
}

static void stop_worker(swapchain *s)
{
    if (!s->started)
        return;
    pthread_mutex_lock(&s->m);
    s->stop = true;
    pthread_cond_broadcast(&s->changed);
    pthread_mutex_unlock(&s->m);
    pthread_join(s->worker, NULL);
    s->started = false;
    pthread_mutex_lock(&s->d->queue_lock);
    s->d->QueueWaitIdle(s->d->queue);
    s->d->QueueWaitIdle(s->d->show_queue);
    pthread_mutex_unlock(&s->d->queue_lock);
}

/* Frees everything of ours; the real swapchain is not ours to free here. */
static void clear(swapchain *s)
{
    device *d = s->d;
    stop_worker(s);
    if (s->generate)
        fg_destroy(&s->g);
    for (int i = 0; i < MAX_IMAGES; i++) {
        d->DestroySemaphore(d->h, s->done[i], NULL);
        if (s->generate) {
            d->fg.DestroyImage(d->h, s->mine[i], NULL);
            d->fg.FreeMemory(d->h, s->memory[i], NULL);
        }
    }
    for (int i = 0; i < RING; i++) {
        wait_slot(d, &s->frames[i]);
        d->DestroyFence(d->h, s->frames[i].fence, NULL), d->DestroyFence(d->h, s->shows[i].fence, NULL);
        d->DestroySemaphore(d->h, s->shows[i].got, NULL);
    }
    if (s->generate)
        d->DestroyCommandPool(d->h, s->pool, NULL), d->DestroyCommandPool(d->h, s->worker_pool, NULL);
    pthread_mutex_destroy(&s->m), pthread_cond_destroy(&s->changed);
    free(s);
}

/* The same bits without the sRGB label, in a format shaders can write. */
static VkFormat plain(VkFormat f)
{
    switch (f) {
    case VK_FORMAT_B8G8R8A8_SRGB: case VK_FORMAT_B8G8R8A8_UNORM: return VK_FORMAT_B8G8R8A8_UNORM;
    case VK_FORMAT_R8G8B8A8_SRGB: case VK_FORMAT_R8G8B8A8_UNORM: return VK_FORMAT_R8G8B8A8_UNORM;
    case VK_FORMAT_A2B10G10R10_UNORM_PACK32: case VK_FORMAT_A2R10G10B10_UNORM_PACK32: case VK_FORMAT_R16G16B16A16_SFLOAT: return f;
    default: return VK_FORMAT_UNDEFINED;
    }
}

static bool can_generate(device *d, const VkSwapchainCreateInfoKHR *ci)
{
    if (!conf.ours || d->family < 0 || ci->imageArrayLayers != 1 || ci->imageExtent.width < 320 || ci->imageExtent.height < 240)
        return false;
    VkFormat f = plain(ci->imageFormat);
    VkFormatProperties p = { 0 };
    if (f)
        d->in->GetFormat(d->gpu, f, &p);
    VkBool32 shows = VK_FALSE;
    VkSurfaceCapabilitiesKHR caps = { 0 };
    d->in->SurfaceSupport(d->gpu, (uint32_t)d->family, ci->surface, &shows);
    d->in->SurfaceCaps(d->gpu, ci->surface, &caps);
    return (p.optimalTilingFeatures & VK_FORMAT_FEATURE_STORAGE_IMAGE_BIT) && shows && (caps.supportedUsageFlags & VK_IMAGE_USAGE_TRANSFER_DST_BIT);
}

static bool prepare(swapchain *s, const VkSwapchainCreateInfoKHR *ci)
{
    device *d = s->d;
    s->real_count = MAX_IMAGES;
    if (d->GetSwapchainImagesKHR(d->h, s->h, &s->real_count, s->real))
        return false;
    s->count = ci->minImageCount < 3 ? 3 : ci->minImageCount > 8 ? 8 : ci->minImageCount;
    const VkImageFormatListCreateInfo *list = ci->pNext;
    while (list && list->sType != VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO) list = list->pNext;
    VkImageFormatListCreateInfo formats = list ? *list : (VkImageFormatListCreateInfo){ 0 };
    formats.pNext = NULL;
    bool flexible = ci->flags & VK_SWAPCHAIN_CREATE_MUTABLE_FORMAT_BIT_KHR;
    VkImageCreateInfo ii = { VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .pNext = flexible && list ? &formats : NULL,
        .flags = flexible ? VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT | VK_IMAGE_CREATE_EXTENDED_USAGE_BIT : 0, .imageType = VK_IMAGE_TYPE_2D,
        .format = ci->imageFormat, .extent = { s->w, s->height, 1 }, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
        .usage = ci->imageUsage | VK_IMAGE_USAGE_TRANSFER_SRC_BIT, .sharingMode = d->family_count > 1 ? VK_SHARING_MODE_CONCURRENT : VK_SHARING_MODE_EXCLUSIVE,
        .queueFamilyIndexCount = d->family_count, .pQueueFamilyIndices = d->families };
    for (uint32_t i = 0; i < s->count; i++) {
        VkMemoryRequirements need;
        if (d->fg.CreateImage(d->h, &ii, NULL, &s->mine[i]))
            return false;
        d->fg.GetImageMemoryRequirements(d->h, s->mine[i], &need);
        uint32_t t = 0;
        while (t < d->mem.memoryTypeCount && !((need.memoryTypeBits & (1u << t)) && (d->mem.memoryTypes[t].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT))) t++;
        VkMemoryDedicatedAllocateInfo own = { VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = s->mine[i] };
        VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, &own, need.size, t };
        if (t == d->mem.memoryTypeCount || d->fg.AllocateMemory(d->h, &ai, NULL, &s->memory[i]) || d->fg.BindImageMemory(d->h, s->mine[i], s->memory[i], 0))
            return false;
    }
    VkCommandPoolCreateInfo pi = { VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = (uint32_t)d->family };
    if (d->CreateCommandPool(d->h, &pi, NULL, &s->pool) || d->CreateCommandPool(d->h, &pi, NULL, &s->worker_pool) ||
        !make_slots(d, s->frames, s->pool, false) || !make_slots(d, s->shows, s->worker_pool, true) ||
        !fg_create(&s->g, d->h, &d->fg, &d->mem, s->w, s->height, plain(ci->imageFormat)))
        return false;
    s->started = !pthread_create(&s->worker, NULL, work, s);
    return s->started;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateSwapchain(VkDevice dev, const VkSwapchainCreateInfoKHR *ci, const VkAllocationCallbacks *al, VkSwapchainKHR *out)
{
    device *d = find_device(dev);
    if (!conf.ours && !conf.anti_lag)
        return d->CreateSwapchainKHR(dev, ci, al, out);
    swapchain *old = ci->oldSwapchain ? find_chain(d, ci->oldSwapchain) : NULL;
    if (old)
        stop_worker(old);
    VkSwapchainCreateInfoKHR mine = *ci;
    bool generate = can_generate(d, ci);
    if (generate) {
        VkSurfaceCapabilitiesKHR caps;
        d->in->SurfaceCaps(d->gpu, ci->surface, &caps);
        mine.imageUsage |= VK_IMAGE_USAGE_TRANSFER_DST_BIT;
        mine.imageSharingMode = VK_SHARING_MODE_EXCLUSIVE;
        mine.minImageCount = ci->minImageCount + 1 > 4 ? ci->minImageCount + 1 : 4;
        if (caps.maxImageCount && mine.minImageCount > caps.maxImageCount)
            mine.minImageCount = caps.maxImageCount;
    }
    VkResult r = d->CreateSwapchainKHR(dev, &mine, al, out);
    if (r)
        return r;
    swapchain *s = calloc(1, sizeof *s);
    if (!s)
        return r;
    s->d = d, s->h = *out, s->generate = generate, s->w = ci->imageExtent.width, s->height = ci->imageExtent.height;
    pthread_mutex_init(&s->m, NULL), pthread_cond_init(&s->changed, NULL);
    bool ok = true;
    for (int i = 0; i < MAX_IMAGES; i++) {
        VkSemaphoreCreateInfo si = { VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO };
        ok &= !d->CreateSemaphore(dev, &si, NULL, &s->done[i]);
    }
    if (ok)
        ok = generate ? prepare(s, ci) : make_slots(d, s->frames, VK_NULL_HANDLE, false);
    LOG("%ux%u, format %d: frame generation %s, Anti-Lag %d", s->w, s->height, ci->imageFormat, ok && generate && conf.frame_gen ? "on" : "off", conf.anti_lag);
    if (!ok) {
        /* Could not set up: the game gets a normal swapchain, as if we were not here. */
        clear(s);
        if (generate) {
            VkSwapchainCreateInfoKHR again = *ci;
            again.oldSwapchain = *out;
            VkSwapchainKHR first = *out;
            r = d->CreateSwapchainKHR(dev, &again, al, out);
            d->DestroySwapchainKHR(dev, first, al);
        }
        return r;
    }
    pthread_mutex_lock(&lock);
    s->next = d->chains, d->chains = s;
    pthread_mutex_unlock(&lock);
    return r;
}

static VKAPI_ATTR void VKAPI_CALL DestroySwapchain(VkDevice dev, VkSwapchainKHR h, const VkAllocationCallbacks *al)
{
    device *d = find_device(dev);
    pthread_mutex_lock(&lock);
    swapchain **p = &d->chains, *s;
    while (*p && (*p)->h != h) p = &(*p)->next;
    s = h ? *p : NULL;
    if (s) *p = s->next;
    pthread_mutex_unlock(&lock);
    if (s)
        clear(s);
    d->DestroySwapchainKHR(dev, h, al);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSwapchainImages(VkDevice dev, VkSwapchainKHR h, uint32_t *n, VkImage *out)
{
    device *d = find_device(dev);
    swapchain *s = find_chain(d, h);
    if (!s || !s->generate)
        return d->GetSwapchainImagesKHR(dev, h, n, out);
    if (!out) {
        *n = s->count;
        return VK_SUCCESS;
    }
    VkResult r = *n < s->count ? VK_INCOMPLETE : VK_SUCCESS;
    if (*n > s->count)
        *n = s->count;
    memcpy(out, s->mine, *n * sizeof *out);
    return r;
}

static VkResult acquire(swapchain *s, uint64_t timeout, VkSemaphore sem, VkFence fence, uint32_t *index)
{
    device *d = s->d;
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    uint64_t t = timeout > 10000000000ull ? 10000000000ull : timeout;      /* never hang a game for good */
    until.tv_sec += (time_t)(t / 1000000000), until.tv_nsec += (long)(t % 1000000000);
    if (until.tv_nsec >= 1000000000) until.tv_sec++, until.tv_nsec -= 1000000000;
    pthread_mutex_lock(&s->m);
    int pick = -1;
    while (pick < 0) {
        if (s->result < 0) {
            VkResult r = s->result;
            pthread_mutex_unlock(&s->m);
            return r;
        }
        for (uint32_t i = 0; i < s->count; i++)
            if (!s->taken[i] && (pick < 0 || s->freed[i] < s->freed[pick])) pick = (int)i;
        if (pick < 0 && (!timeout || pthread_cond_timedwait(&s->changed, &s->m, &until))) {
            pthread_mutex_unlock(&s->m);
            return timeout ? VK_TIMEOUT : VK_NOT_READY;
        }
    }
    s->taken[pick] = true;
    VkFence copied = s->frame - s->copied_in[pick] < RING ? s->copied[pick] : VK_NULL_HANDLE;
    pthread_mutex_unlock(&s->m);
    *index = (uint32_t)pick;
    /* If our copy out of this picture is done, the game can have it at once. Otherwise tell it after everything already on our
     * first queue, which includes that copy. */
    VkQueue queue = !copied || d->WaitForFences(d->h, 1, &copied, VK_TRUE, 0) == VK_SUCCESS ? d->show_queue : d->queue;
    VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO, .signalSemaphoreCount = sem ? 1 : 0, .pSignalSemaphores = &sem };
    pthread_mutex_lock(&d->queue_lock);
    VkResult r = d->QueueSubmit(queue, 1, &si, fence);
    pthread_mutex_unlock(&d->queue_lock);
    return r;
}

static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImage(VkDevice dev, VkSwapchainKHR h, uint64_t timeout, VkSemaphore sem, VkFence fence, uint32_t *index)
{
    device *d = find_device(dev);
    swapchain *s = find_chain(d, h);
    return s && s->generate ? acquire(s, timeout, sem, fence, index) : d->AcquireNextImageKHR(dev, h, timeout, sem, fence, index);
}
static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImage2(VkDevice dev, const VkAcquireNextImageInfoKHR *ai, uint32_t *index)
{
    device *d = find_device(dev);
    swapchain *s = find_chain(d, ai->swapchain);
    return s && s->generate ? acquire(s, ai->timeout, ai->semaphore, ai->fence, index) : d->AcquireNextImage2KHR(dev, ai, index);
}

/* Anti-Lag: a game that runs ahead of the card shows old mouse movement. Hold it here until the card has caught up. */
static void hold(swapchain *s)
{
    if (conf.anti_lag <= 0 || s->frame < 2)
        return;
    slot *k = &s->frames[(s->frame - (conf.anti_lag > 1 ? 1 : 2)) % RING];
    if (k->busy)
        s->d->WaitForFences(s->d->h, 1, &k->fence, VK_TRUE, 100000000);
}

static VkResult hand_over(swapchain *s, uint32_t index, uint32_t waits, const VkSemaphore *wait)
{
    device *d = s->d;
    pthread_mutex_lock(&s->m);
    while (s->pending && s->result >= 0)
        pthread_cond_wait(&s->changed, &s->m);
    VkResult past = s->result;
    if (past > 0)
        s->result = VK_SUCCESS;
    pthread_mutex_unlock(&s->m);

    slot *k = &s->frames[s->frame++ % RING];
    wait_slot(d, k);
    int now = (int)(s->seen & 1);
    VkResult r = begin(d, k);
    if (r)
        return r;
    if (!s->g.ready)
        fg_begin(&s->g, k->cmd);
    barrier(d, k->cmd, s->mine[index], VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, 0, VK_ACCESS_TRANSFER_READ_BIT);
    copy(s, k->cmd, s->mine[index], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, s->g.color[now].image, VK_IMAGE_LAYOUT_GENERAL);
    barrier(d, k->cmd, s->mine[index], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_ACCESS_TRANSFER_READ_BIT, 0);
    fg_record(&s->g, k->cmd, now, s->seen, conf.frame_gen ? 1 : 2);
    if ((r = d->EndCommandBuffer(k->cmd)) || (r = submit(d, d->queue, k, waits, wait, VK_NULL_HANDLE)))
        return r;
    double pace;
    __atomic_load(&s->interval, &pace, __ATOMIC_RELAXED);
    if (conf.boost == 1 && d->can_boost && pace > 0) {
        /* Screen heights per second. Above a third the eye can't follow detail; two limits, so that it doesn't flicker. */
        double moved = fg_motion(&s->g) - 0.5, speed = moved > 0 ? moved / s->height / pace : 0;
        int coarse = speed > (d->coarse ? 0.2 : 0.35);
        if (coarse != d->coarse) {
            __atomic_store_n(&d->coarse, coarse, __ATOMIC_RELAXED);
            LOG("Boost %s at %.2f screens a second", coarse ? "on" : "off", speed);
        }
    }
    pthread_mutex_lock(&s->m);
    s->taken[index] = false;
    s->freed[index] = ++s->clock;
    s->copied[index] = k->fence, s->copied_in[index] = s->frame - 1;
    s->job.now = now, s->job.done = k->fence;
    s->job.invented = conf.frame_gen && s->seen > 0;
    s->pending = true;
    pthread_cond_broadcast(&s->changed);
    pthread_mutex_unlock(&s->m);
    s->seen++;
    hold(s);
    return past;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueuePresent(VkQueue queue, const VkPresentInfoKHR *pi)
{
    device *d = find_device(queue);
    swapchain *s = NULL;
    if (pi->swapchainCount == 1)
        s = find_chain(d, pi->pSwapchains[0]);
    else
        for (uint32_t i = 0; i < pi->swapchainCount; i++) {
            swapchain *t = find_chain(d, pi->pSwapchains[i]);
            if (t && t->generate) {         /* several windows in one go: hand each over, the first takes the waiting */
                VkResult r = hand_over(t, pi->pImageIndices[i], i ? 0 : pi->waitSemaphoreCount, pi->pWaitSemaphores);
                if (pi->pResults) pi->pResults[i] = r;
                if (r < 0) return r;
                s = t;
            }
        }
    if (pi->swapchainCount != 1)
        return s ? VK_SUCCESS : d->QueuePresentKHR(queue, pi);
    if (!s || pi->waitSemaphoreCount > 8)
        return d->QueuePresentKHR(queue, pi);
    if (s->generate) {
        VkResult r = hand_over(s, pi->pImageIndices[0], pi->waitSemaphoreCount, pi->pWaitSemaphores);
        if (pi->pResults)
            pi->pResults[0] = r;
        return r;
    }
    /* Anti-Lag alone: a submission of nothing, whose fence tells when the card is done with this frame. */
    slot *k = &s->frames[s->frame++ % RING];
    wait_slot(d, k);
    VkPipelineStageFlags at[8];
    for (int i = 0; i < 8; i++) at[i] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
    VkSemaphore done = s->done[pi->pImageIndices[0] % MAX_IMAGES];
    VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO, NULL, pi->waitSemaphoreCount, pi->pWaitSemaphores, at, 0, NULL, 1, &done };
    VkResult r = d->QueueSubmit(queue, 1, &si, k->fence);
    if (r)
        return r;
    k->busy = true;
    VkPresentInfoKHR mine = *pi;
    mine.waitSemaphoreCount = 1, mine.pWaitSemaphores = &done;
    r = d->QueuePresentKHR(queue, &mine);
    hold(s);
    return r;
}

/* ---- Boost ---- */

/* Every pipeline leaves the shading detail open, so that it can be set while the game runs. */
static VKAPI_ATTR VkResult VKAPI_CALL CreateGraphicsPipelines(VkDevice dev, VkPipelineCache cache, uint32_t n, const VkGraphicsPipelineCreateInfo *ci,
                                                              const VkAllocationCallbacks *al, VkPipeline *out)
{
    device *d = find_device(dev);
    if (!d->can_boost)
        return d->CreateGraphicsPipelines(dev, cache, n, ci, al, out);
    VkGraphicsPipelineCreateInfo *mine = malloc(n * sizeof *mine);
    VkPipelineDynamicStateCreateInfo *states = calloc(n, sizeof *states);
    VkDynamicState *lists = malloc(n * 96 * sizeof *lists);
    if (!mine || !states || !lists) {
        free(mine), free(states), free(lists);
        return VK_ERROR_OUT_OF_HOST_MEMORY;
    }
    for (uint32_t i = 0; i < n; i++) {
        mine[i] = ci[i];
        VkDynamicState *l = lists + i * 96;
        uint32_t k = 0;
        bool has = false;
        if (ci[i].pDynamicState) {
            states[i] = *ci[i].pDynamicState;
            if (states[i].dynamicStateCount > 95)
                continue;
            for (; k < states[i].dynamicStateCount; k++) {
                l[k] = states[i].pDynamicStates[k];
                has |= l[k] == VK_DYNAMIC_STATE_FRAGMENT_SHADING_RATE_KHR;
            }
        } else
            states[i].sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO;
        if (!has)
            l[k++] = VK_DYNAMIC_STATE_FRAGMENT_SHADING_RATE_KHR;
        states[i].dynamicStateCount = k, states[i].pDynamicStates = l;
        mine[i].pDynamicState = &states[i];
    }
    VkResult r = d->CreateGraphicsPipelines(dev, cache, n, mine, al, out);
    free(mine), free(states), free(lists);
    return r;
}

/* Scenery is what is drawn with a depth buffer. Menus, text and picture effects have none and keep full detail. */
static VKAPI_ATTR void VKAPI_CALL BeginRendering(VkCommandBuffer cmd, const VkRenderingInfo *ri)
{
    device *d = find_device(cmd);
    if (d->can_boost) {
        bool scenery = ri->pDepthAttachment && ri->pDepthAttachment->imageView && ri->colorAttachmentCount;
        uint32_t side = scenery && __atomic_load_n(&d->coarse, __ATOMIC_RELAXED) ? 2 : 1;
        const VkFragmentShadingRateCombinerOpKHR keep[2] = { VK_FRAGMENT_SHADING_RATE_COMBINER_OP_KEEP_KHR, VK_FRAGMENT_SHADING_RATE_COMBINER_OP_KEEP_KHR };
        d->CmdSetFragmentShadingRateKHR(cmd, &(VkExtent2D){ side, side }, keep);
    }
    d->CmdBeginRendering(cmd, ri);
}

/* While Boost decides, a game's own setting would only get in the way. */
static VKAPI_ATTR void VKAPI_CALL SetFragmentShadingRate(VkCommandBuffer cmd, const VkExtent2D *size, const VkFragmentShadingRateCombinerOpKHR ops[2])
{
    device *d = find_device(cmd);
    if (!d->can_boost)
        d->CmdSetFragmentShadingRateKHR(cmd, size, ops);
}

/* ---- finding our functions ---- */

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL fgh_GetDeviceProcAddr(VkDevice h, const char *name);
static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL fgh_GetInstanceProcAddr(VkInstance h, const char *name);

static PFN_vkVoidFunction ours(const char *name, bool device_only)
{
#define F(n, f) if (!strcmp(name, "vk" #n)) return (PFN_vkVoidFunction)f;
    F(GetDeviceProcAddr, fgh_GetDeviceProcAddr) F(DestroyDevice, DestroyDevice)
    F(CreateSwapchainKHR, CreateSwapchain) F(DestroySwapchainKHR, DestroySwapchain) F(GetSwapchainImagesKHR, GetSwapchainImages)
    F(AcquireNextImageKHR, AcquireNextImage) F(AcquireNextImage2KHR, AcquireNextImage2) F(QueuePresentKHR, QueuePresent)
    if (conf.boost) {
        F(CreateGraphicsPipelines, CreateGraphicsPipelines) F(CmdBeginRendering, BeginRendering) F(CmdBeginRenderingKHR, BeginRendering)
        F(CmdSetFragmentShadingRateKHR, SetFragmentShadingRate)
    }
    if (device_only)
        return NULL;
    F(GetInstanceProcAddr, fgh_GetInstanceProcAddr) F(CreateInstance, CreateInstance) F(DestroyInstance, DestroyInstance) F(CreateDevice, CreateDevice)
    F(EnumerateDeviceExtensionProperties, Extensions) F(GetPhysicalDeviceFeatures2, Features2) F(GetPhysicalDeviceFeatures2KHR, Features2)
#undef F
    return NULL;
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL fgh_GetDeviceProcAddr(VkDevice h, const char *name)
{
    device *d = find_device(h);
    PFN_vkVoidFunction next = d ? d->get(h, name) : NULL, f = next ? ours(name, true) : NULL;
    return f ? f : next;
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL fgh_GetInstanceProcAddr(VkInstance h, const char *name)
{
    PFN_vkVoidFunction f = ours(name, false);
    /* The loader asks for some of these while the instance is still being made. */
    if (!h || !strcmp(name, "vkCreateInstance") || !strcmp(name, "vkGetInstanceProcAddr"))
        return f;
    instance *i = find_instance(h);
    PFN_vkVoidFunction next = i ? i->get(h, name) : NULL;
    return f && next ? f : next;
}

SHOW VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *v)
{
    if (v->loaderLayerInterfaceVersion < 2)
        return VK_ERROR_INITIALIZATION_FAILED;
    v->loaderLayerInterfaceVersion = 2;
    v->pfnGetInstanceProcAddr = fgh_GetInstanceProcAddr;
    v->pfnGetDeviceProcAddr = fgh_GetDeviceProcAddr;
    v->pfnGetPhysicalDeviceProcAddr = NULL;
    return VK_SUCCESS;
}
