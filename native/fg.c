#include "fg.h"
#include "shaders.h"
#include <string.h>

bool fg_load(fg_vk *vk, VkDevice dev, PFN_vkGetDeviceProcAddr get)
{
#define X(n) if (!(vk->n = (PFN_vk##n)get(dev, "vk" #n))) return false;
    FG_FUNCTIONS(X)
#undef X
    return true;
}

static bool buffer(fg *g, VkBuffer *b, VkDeviceMemory *m, VkMemoryPropertyFlags want)
{
    VkBufferCreateInfo bi = { VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = 16,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT };
    if (g->vk.CreateBuffer(g->dev, &bi, NULL, b))
        return false;
    VkMemoryRequirements need;
    g->vk.GetBufferMemoryRequirements(g->dev, *b, &need);
    uint32_t t = 0;
    while (t < g->mem.memoryTypeCount && !((need.memoryTypeBits & (1u << t)) && (g->mem.memoryTypes[t].propertyFlags & want) == want))
        t++;
    VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = need.size, .memoryTypeIndex = t };
    return t < g->mem.memoryTypeCount && !g->vk.AllocateMemory(g->dev, &ai, NULL, m) && !g->vk.BindBufferMemory(g->dev, *b, *m, 0);
}

static int memory_type(const VkPhysicalDeviceMemoryProperties *mem, uint32_t bits)
{
    for (uint32_t i = 0; i < mem->memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mem->memoryTypes[i].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT))
            return (int)i;
    return -1;
}

static bool image(fg *g, fg_image *o, uint32_t w, uint32_t h, VkFormat format, VkImageUsageFlags usage)
{
    o->w = w, o->h = h;
    VkImageCreateInfo ci = { VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = format, .extent = { w, h, 1 }, .mipLevels = 1,
                             .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .usage = usage | VK_IMAGE_USAGE_SAMPLED_BIT };
    if (g->vk.CreateImage(g->dev, &ci, NULL, &o->image))
        return false;
    VkMemoryRequirements need;
    g->vk.GetImageMemoryRequirements(g->dev, o->image, &need);
    int type = memory_type(&g->mem, need.memoryTypeBits);
    VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = need.size, .memoryTypeIndex = (uint32_t)type };
    if (type < 0 || g->vk.AllocateMemory(g->dev, &ai, NULL, &o->memory) || g->vk.BindImageMemory(g->dev, o->image, o->memory, 0))
        return false;
    VkImageViewCreateInfo vi = { VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = o->image, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = format,
                                 .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
    return !g->vk.CreateImageView(g->dev, &vi, NULL, &o->view);
}

static void drop(fg *g, fg_image *o)
{
    g->vk.DestroyImageView(g->dev, o->view, NULL);
    g->vk.DestroyImage(g->dev, o->image, NULL);
    g->vk.FreeMemory(g->dev, o->memory, NULL);
}

/* kinds: s = sampled picture, w = picture to write, b = buffer; one letter per binding */
static bool pass(fg *g, fg_pass *p, const char *kinds, const uint32_t *code, size_t size)
{
    p->kinds = kinds;
    VkDescriptorSetLayoutBinding b[8];
    uint32_t n = (uint32_t)strlen(kinds);
    for (uint32_t i = 0; i < n; i++)
        b[i] = (VkDescriptorSetLayoutBinding){ i, kinds[i] == 's' ? VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER : kinds[i] == 'w' ? VK_DESCRIPTOR_TYPE_STORAGE_IMAGE
                                               : VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL };
    VkDescriptorSetLayoutCreateInfo si = { VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = n, .pBindings = b };
    if (g->vk.CreateDescriptorSetLayout(g->dev, &si, NULL, &p->set))
        return false;
    VkPushConstantRange push = { VK_SHADER_STAGE_COMPUTE_BIT, 0, 32 };
    VkPipelineLayoutCreateInfo li = { VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &p->set,
                                      .pushConstantRangeCount = 1, .pPushConstantRanges = &push };
    if (g->vk.CreatePipelineLayout(g->dev, &li, NULL, &p->layout))
        return false;
    VkShaderModuleCreateInfo mi = { VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code };
    VkShaderModule module;
    if (g->vk.CreateShaderModule(g->dev, &mi, NULL, &module))
        return false;
    VkComputePipelineCreateInfo ci = { VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = { VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = module, .pName = "main" }, .layout = p->layout };
    VkResult r = g->vk.CreateComputePipelines(g->dev, VK_NULL_HANDLE, 1, &ci, NULL, &p->pipe);
    g->vk.DestroyShaderModule(g->dev, module, NULL);
    return !r;
}

static bool set(fg *g, VkDescriptorSet *out, const fg_pass *p, const fg_image *const *pictures)
{
    VkDescriptorSetAllocateInfo ai = { VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = g->pool, .descriptorSetCount = 1, .pSetLayouts = &p->set };
    if (g->vk.AllocateDescriptorSets(g->dev, &ai, out))
        return false;
    uint32_t n = (uint32_t)strlen(p->kinds);
    VkWriteDescriptorSet w[8];
    VkDescriptorImageInfo ii[8];
    VkDescriptorBufferInfo bi = { g->cut, 0, VK_WHOLE_SIZE };
    for (uint32_t i = 0; i < n; i++) {
        w[i] = (VkWriteDescriptorSet){ VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = *out, .dstBinding = i, .descriptorCount = 1 };
        if (p->kinds[i] == 'b') {
            w[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
            w[i].pBufferInfo = &bi;
        } else {
            ii[i] = (VkDescriptorImageInfo){ g->smooth, (*pictures++)->view, VK_IMAGE_LAYOUT_GENERAL };
            w[i].descriptorType = p->kinds[i] == 's' ? VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER : VK_DESCRIPTOR_TYPE_STORAGE_IMAGE;
            w[i].pImageInfo = &ii[i];
        }
    }
    g->vk.UpdateDescriptorSets(g->dev, n, w, 0, NULL);
    return true;
}

static uint32_t blocks(uint32_t pixels) { return (pixels + 7) / 8; }

bool fg_create(fg *g, VkDevice dev, const fg_vk *vk, const VkPhysicalDeviceMemoryProperties *mem, uint32_t w, uint32_t h, VkFormat format)
{
    memset(g, 0, sizeof *g);
    g->dev = dev, g->vk = *vk, g->mem = *mem, g->w = w, g->h = h;
    if (w < 128 || h < 128)
        return false;
    const VkImageUsageFlags store = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    bool ok = image(g, &g->result, w, h, format, store | VK_IMAGE_USAGE_TRANSFER_SRC_BIT);
    for (int i = 0; i < 2 && ok; i++)
        ok = image(g, &g->color[i], w, h, format, VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT) && image(g, &g->still[i], w, h, VK_FORMAT_R32_SFLOAT, store);
    uint32_t lw = (w + 1) / 2, lh = (h + 1) / 2;
    for (g->levels = 0; ok && g->levels < FG_LEVELS && lw >= 24 && lh >= 24; g->levels++, lw = (lw + 1) / 2, lh = (lh + 1) / 2) {
        int l = g->levels;
        ok = image(g, &g->raw[l], blocks(lw), blocks(lh), VK_FORMAT_R16G16B16A16_SFLOAT, store);
        for (int i = 0; i < 2 && ok; i++)
            ok = image(g, &g->luma[i][l], lw, lh, VK_FORMAT_R32_SFLOAT, store) &&
                 image(g, &g->flow[i][l], blocks(lw), blocks(lh), VK_FORMAT_R16G16B16A16_SFLOAT, store);
    }
    if (!ok)
        return false;

    void *seen;
    if (!buffer(g, &g->cut, &g->cut_memory, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) ||
        !buffer(g, &g->report, &g->report_memory, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) ||
        vk->MapMemory(dev, g->report_memory, 0, VK_WHOLE_SIZE, 0, &seen))
        return false;
    memset(seen, 0, 16);
    g->told = seen;
    VkSamplerCreateInfo sc = { VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .magFilter = VK_FILTER_LINEAR, .minFilter = VK_FILTER_LINEAR,
        .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE, .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE, .addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE };
    if (vk->CreateSampler(dev, &sc, NULL, &g->smooth))
        return false;
    VkDescriptorPoolSize sizes[] = { { VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 160 }, { VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 60 }, { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 8 } };
    VkDescriptorPoolCreateInfo pi = { VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 48, .poolSizeCount = 3, .pPoolSizes = sizes };
    if (vk->CreateDescriptorPool(dev, &pi, NULL, &g->pool))
        return false;
#define PASS(id, kinds, code) if (!pass(g, &g->pass[id], kinds, code, sizeof code)) return false;
    PASS(FG_LUMA, "sw", luma_spv)
    PASS(FG_FLOW, "ssssw", flow_spv)
    PASS(FG_SMOOTH, "sw", smooth_spv)
    PASS(FG_STILL, "sssw", still_spv)
    PASS(FG_CUT, "sb", cut_spv)
    PASS(FG_BETWEEN, "sssssswb", between_spv)
#undef PASS
#define SET(out, id, ...) if (!set(g, out, &g->pass[id], (const fg_image *const[]){ __VA_ARGS__ })) return false;
    for (int n = 0; n < 2; n++) {
        for (int l = 0; l < g->levels; l++) {
            SET(&g->s_luma[n][l], FG_LUMA, l ? &g->luma[n][l - 1] : &g->color[n], &g->luma[n][l])
            SET(&g->s_flow[n][l], FG_FLOW, &g->luma[!n][l], &g->luma[n][l], &g->flow[n][l + 1 < g->levels ? l + 1 : l], &g->flow[!n][l], &g->raw[l])
            SET(&g->s_smooth[n][l], FG_SMOOTH, &g->raw[l], &g->flow[n][l])
        }
        SET(&g->s_still[n], FG_STILL, &g->color[!n], &g->color[n], &g->still[!n], &g->still[n])
        SET(&g->s_cut[n], FG_CUT, &g->raw[0])
        SET(&g->s_between[n], FG_BETWEEN, &g->color[!n], &g->color[n], &g->flow[n][0], &g->still[n], &g->luma[!n][0], &g->luma[n][0], &g->result)
    }
#undef SET
    return true;
}

void fg_destroy(fg *g)
{
    if (!g->dev)
        return;
    for (int i = 0; i < 2; i++) {
        drop(g, &g->color[i]), drop(g, &g->still[i]);
        for (int l = 0; l < FG_LEVELS; l++)
            drop(g, &g->luma[i][l]), drop(g, &g->flow[i][l]);
    }
    for (int l = 0; l < FG_LEVELS; l++)
        drop(g, &g->raw[l]);
    drop(g, &g->result);
    g->vk.DestroyBuffer(g->dev, g->cut, NULL);
    g->vk.FreeMemory(g->dev, g->cut_memory, NULL);
    g->vk.DestroyBuffer(g->dev, g->report, NULL);
    g->vk.FreeMemory(g->dev, g->report_memory, NULL);
    for (int i = 0; i < FG_PASSES; i++) {
        g->vk.DestroyPipeline(g->dev, g->pass[i].pipe, NULL);
        g->vk.DestroyPipelineLayout(g->dev, g->pass[i].layout, NULL);
        g->vk.DestroyDescriptorSetLayout(g->dev, g->pass[i].set, NULL);
    }
    g->vk.DestroyDescriptorPool(g->dev, g->pool, NULL);
    g->vk.DestroySampler(g->dev, g->smooth, NULL);
    memset(g, 0, sizeof *g);
}

void fg_begin(fg *g, VkCommandBuffer cmd)
{
    fg_image *all[8 + FG_LEVELS * 5];
    uint32_t n = 0;
    all[n++] = &g->result;
    for (int i = 0; i < 2; i++) {
        all[n++] = &g->color[i], all[n++] = &g->still[i];
        for (int l = 0; l < g->levels; l++)
            all[n++] = &g->luma[i][l], all[n++] = &g->flow[i][l];
    }
    for (int l = 0; l < g->levels; l++)
        all[n++] = &g->raw[l];
    VkImageMemoryBarrier b[8 + FG_LEVELS * 5];
    for (uint32_t i = 0; i < n; i++)
        b[i] = (VkImageMemoryBarrier){ VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT | VK_ACCESS_SHADER_WRITE_BIT,
            .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = VK_IMAGE_LAYOUT_GENERAL, .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .image = all[i]->image, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
    g->vk.CmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 0, NULL, 0, NULL, n, b);
    g->ready = true;
}

static void wait_for(fg *g, VkCommandBuffer cmd)
{
    VkMemoryBarrier b = { VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_TRANSFER_WRITE_BIT,
                          .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_TRANSFER_READ_BIT };
    const VkPipelineStageFlags at = VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_TRANSFER_BIT;
    g->vk.CmdPipelineBarrier(cmd, at, at, 0, 1, &b, 0, NULL, 0, NULL);
}

static void run(fg *g, VkCommandBuffer cmd, int id, VkDescriptorSet s, const int32_t *args, uint32_t count, uint32_t w, uint32_t h)
{
    const fg_pass *p = &g->pass[id];
    g->vk.CmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p->pipe);
    g->vk.CmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p->layout, 0, 1, &s, 0, NULL);
    g->vk.CmdPushConstants(cmd, p->layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, count * 4, args);
    g->vk.CmdDispatch(cmd, blocks(w), blocks(h), 1);
}

void fg_record(fg *g, VkCommandBuffer cmd, int now, uint32_t seen, int mode)
{
#define RUN(id, s, w, h, ...) do { const int32_t a[] = { __VA_ARGS__ }; run(g, cmd, id, s, a, sizeof a / 4, w, h); } while (0)
    wait_for(g, cmd);
    for (int l = 0; l < g->levels; l++) {
        const fg_image *o = &g->luma[now][l];
        RUN(FG_LUMA, g->s_luma[now][l], o->w, o->h, (int)o->w, (int)o->h, l == 0);
        if (l == 0)
            RUN(FG_STILL, g->s_still[now], g->w, g->h, (int)g->w, (int)g->h, seen < 2);
        wait_for(g, cmd);
    }
    g->vk.CmdFillBuffer(cmd, g->cut, 0, VK_WHOLE_SIZE, 0);
    if (seen < 1)
        return;
    for (int l = g->levels - 1; l >= 0; l--) {
        const fg_image *o = &g->raw[l];
        bool top = l == g->levels - 1;
        RUN(FG_FLOW, g->s_flow[now][l], o->w, o->h, (int)o->w, (int)o->h, top, top ? 6 : l > 1 ? 3 : 2, seen >= 2, l == 0);
        wait_for(g, cmd);
        RUN(FG_SMOOTH, g->s_smooth[now][l], o->w, o->h, (int)o->w, (int)o->h);
        if (l == 0)
            RUN(FG_CUT, g->s_cut[now], o->w, o->h, (int)o->w, (int)o->h);
        wait_for(g, cmd);
    }
    g->vk.CmdCopyBuffer(cmd, g->cut, g->report, 1, &(VkBufferCopy){ 0, 0, 16 });
    if (mode == 2)
        return;
    RUN(FG_BETWEEN, g->s_between[now], g->w, g->h, (int)g->w, (int)g->h, mode);
    wait_for(g, cmd);
#undef RUN
}

float fg_motion(const fg *g)
{
    uint32_t changed = g->told[0], total = g->told[1], moved = g->told[2];
    if (!total || changed * 2 > total)
        return 0;
    return (float)moved / 32.0f / (float)(total - changed) * 2.0f;      /* motion is counted in half-size pixels */
}
