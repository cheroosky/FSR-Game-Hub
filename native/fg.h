/* Our frame generator: takes two frames and draws the one halfway between them, on the GPU.
 * Used by the layer that runs inside games and by the test lab. */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <vulkan/vulkan.h>

#define FG_LEVELS 6

#define FG_FUNCTIONS(X) \
    X(AllocateDescriptorSets) X(AllocateMemory) X(BindBufferMemory) X(BindImageMemory) X(CmdBindDescriptorSets) X(CmdBindPipeline) \
    X(CmdDispatch) X(CmdFillBuffer) X(CmdPipelineBarrier) X(CmdPushConstants) X(CreateBuffer) X(CreateComputePipelines) \
    X(CreateDescriptorPool) X(CreateDescriptorSetLayout) X(CreateImage) X(CreateImageView) X(CreatePipelineLayout) X(CreateSampler) \
    X(CreateShaderModule) X(DestroyBuffer) X(DestroyDescriptorPool) X(DestroyDescriptorSetLayout) X(DestroyImage) X(DestroyImageView) \
    X(DestroyPipeline) X(DestroyPipelineLayout) X(DestroySampler) X(DestroyShaderModule) X(FreeMemory) X(GetBufferMemoryRequirements) \
    X(GetImageMemoryRequirements) X(UpdateDescriptorSets) X(CmdClearColorImage) X(CmdCopyBuffer) X(MapMemory)

typedef struct {
#define X(n) PFN_vk##n n;
    FG_FUNCTIONS(X)
#undef X
} fg_vk;

typedef struct { VkImage image; VkDeviceMemory memory; VkImageView view; uint32_t w, h; } fg_image;
typedef struct { VkDescriptorSetLayout set; VkPipelineLayout layout; VkPipeline pipe; const char *kinds; } fg_pass;
enum { FG_LUMA, FG_FLOW, FG_SMOOTH, FG_STILL, FG_CUT, FG_BETWEEN, FG_PASSES };

typedef struct {
    VkDevice dev;
    fg_vk vk;
    VkPhysicalDeviceMemoryProperties mem;
    uint32_t w, h;
    int levels;
    fg_pass pass[FG_PASSES];
    VkDescriptorPool pool;
    VkSampler smooth;
    fg_image color[2];              /* the last two frames, in the game's own format */
    fg_image luma[2][FG_LEVELS];
    fg_image raw[FG_LEVELS];        /* motion as found */
    fg_image flow[2][FG_LEVELS];    /* motion after smoothing */
    fg_image still[2];
    fg_image result;
    VkBuffer cut;
    VkDeviceMemory cut_memory;
    VkBuffer report;                /* a copy of cut that the CPU can read */
    VkDeviceMemory report_memory;
    volatile uint32_t *told;
    /* one set per pass and level, for each of the two orders the frame pair can be in */
    VkDescriptorSet s_luma[2][FG_LEVELS], s_flow[2][FG_LEVELS], s_smooth[2][FG_LEVELS], s_still[2], s_cut[2], s_between[2];
    bool ready;                     /* images are in their working layout */
} fg;

/* All of these return false or do nothing on failure, and the caller then shows only real frames. */
bool fg_load(fg_vk *vk, VkDevice dev, PFN_vkGetDeviceProcAddr get);
bool fg_create(fg *g, VkDevice dev, const fg_vk *vk, const VkPhysicalDeviceMemoryProperties *mem, uint32_t w, uint32_t h, VkFormat format);
void fg_destroy(fg *g);
/* Call once, before the first frame is copied into color[]. */
void fg_begin(fg *g, VkCommandBuffer cmd);
/* color[now] holds the newest frame and color[!now] the one before. seen: how many frames there were before this one.
 * Leaves the frame in between in g->result, readable by transfer and by shaders. Everything stays in layout GENERAL.
 * mode 1 is the good one, 0 the plain one for comparing, 2 only looks at the motion and draws nothing. */
void fg_record(fg *g, VkCommandBuffer cmd, int now, uint32_t seen, int mode);
/* How far the picture moved on average in the last finished frame, in pixels; 0 after a cut. */
float fg_motion(const fg *g);
