/* Draws a costly wall and prints how long it took. Run under the layer with FGH_BOOST=2 to see if Boost works on this card.
 * Part of lab.c. */
static int boost(int rounds, bool scenery)
{
    const uint32_t w = 2560, h = 1440;
    setup();
    VkImageCreateInfo ii = { VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = { w, h, 1 },
        .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT };
    VkImage image;
    OK(vkCreateImage(dev, &ii, NULL, &image));
    VkMemoryRequirements need;
    vkGetImageMemoryRequirements(dev, image, &need);
    uint32_t t = 0;
    while (!((need.memoryTypeBits & (1u << t)) && (mem.memoryTypes[t].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
        t++;
    VkMemoryAllocateInfo mi = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = need.size, .memoryTypeIndex = t };
    VkDeviceMemory memory;
    OK(vkAllocateMemory(dev, &mi, NULL, &memory));
    OK(vkBindImageMemory(dev, image, memory, 0));
    VkImageViewCreateInfo vi = { VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = image, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = ii.format,
        .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
    VkImageView view;
    OK(vkCreateImageView(dev, &vi, NULL, &view));
    ii.format = VK_FORMAT_D32_SFLOAT, ii.usage = VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT;
    VkImage depth;
    OK(vkCreateImage(dev, &ii, NULL, &depth));
    vkGetImageMemoryRequirements(dev, depth, &need);
    mi.allocationSize = need.size;
    OK(vkAllocateMemory(dev, &mi, NULL, &memory));
    OK(vkBindImageMemory(dev, depth, memory, 0));
    vi.image = depth, vi.format = ii.format, vi.subresourceRange.aspectMask = VK_IMAGE_ASPECT_DEPTH_BIT;
    VkImageView depth_view;
    OK(vkCreateImageView(dev, &vi, NULL, &depth_view));
    VkPipelineLayoutCreateInfo li = { VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO };
    VkPipelineLayout layout;
    OK(vkCreatePipelineLayout(dev, &li, NULL, &layout));
    VkShaderModuleCreateInfo sv = { VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = sizeof wall_vert_spv, .pCode = wall_vert_spv };
    VkShaderModuleCreateInfo sf = { VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = sizeof wall_frag_spv, .pCode = wall_frag_spv };
    VkPipelineShaderStageCreateInfo st[2] = {
        { VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .pName = "main" },
        { VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .pName = "main" } };
    OK(vkCreateShaderModule(dev, &sv, NULL, &st[0].module));
    OK(vkCreateShaderModule(dev, &sf, NULL, &st[1].module));
    VkPipelineVertexInputStateCreateInfo pv = { VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
    VkPipelineInputAssemblyStateCreateInfo pa = { VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO, .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
    VkViewport vp = { 0, 0, (float)w, (float)h, 0, 1 };
    VkRect2D sc = { { 0, 0 }, { w, h } };
    VkPipelineViewportStateCreateInfo pp = { VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1, .pViewports = &vp, .scissorCount = 1, .pScissors = &sc };
    VkPipelineRasterizationStateCreateInfo pr = { VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .lineWidth = 1 };
    VkPipelineMultisampleStateCreateInfo pm = { VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO, .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT };
    VkPipelineColorBlendAttachmentState ba = { .colorWriteMask = 15 };
    VkPipelineColorBlendStateCreateInfo pb = { VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO, .attachmentCount = 1, .pAttachments = &ba };
    const VkFormat color_format = VK_FORMAT_R8G8B8A8_UNORM;
    VkPipelineRenderingCreateInfo pn = { VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO, .colorAttachmentCount = 1, .pColorAttachmentFormats = &color_format, .depthAttachmentFormat = scenery ? VK_FORMAT_D32_SFLOAT : VK_FORMAT_UNDEFINED };
    VkPipelineDepthStencilStateCreateInfo pd = { VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO, .depthTestEnable = 1, .depthWriteEnable = 1, .depthCompareOp = VK_COMPARE_OP_LESS_OR_EQUAL };
    VkGraphicsPipelineCreateInfo gi = { VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .stageCount = 2, .pStages = st, .pVertexInputState = &pv,
        .pInputAssemblyState = &pa, .pViewportState = &pp, .pRasterizationState = &pr, .pMultisampleState = &pm, .pColorBlendState = &pb, .layout = layout, .pNext = &pn, .pDepthStencilState = &pd };
    VkPipeline pipe;
    OK(vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &gi, NULL, &pipe));
    double sum = 0;
    for (int i = 0; i < rounds * 40; i++) {
        begin();
        vkCmdResetQueryPool(cmd, times, 0, 2);
        vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, times, 0);
        VkImageMemoryBarrier ib[2] = {
            { VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, .newLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
              .image = image, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } },
            { VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT, .newLayout = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL,
              .image = depth, .subresourceRange = { VK_IMAGE_ASPECT_DEPTH_BIT, 0, 1, 0, 1 } } };
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_ALL_GRAPHICS_BIT, 0, 0, NULL, 0, NULL, 2, ib);
        VkRenderingAttachmentInfo ca = { VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO, .imageView = view, .imageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
            .storeOp = VK_ATTACHMENT_STORE_OP_STORE, .loadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE };
        VkRenderingAttachmentInfo da = ca;
        da.imageView = depth_view, da.imageLayout = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL, da.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, da.clearValue.depthStencil.depth = 1;
        VkRenderingInfo bi = { VK_STRUCTURE_TYPE_RENDERING_INFO, .renderArea = sc, .layerCount = 1, .colorAttachmentCount = 1, .pColorAttachments = &ca, .pDepthAttachment = scenery ? &da : NULL };
        vkCmdBeginRendering(cmd, &bi);
        vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipe);
        vkCmdDraw(cmd, 3, 1, 0, 0);
        vkCmdEndRendering(cmd);
        vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, times, 1);
        finish();
        uint64_t q[2];
        vkGetQueryPoolResults(dev, times, 0, 2, sizeof q, q, 8, VK_QUERY_RESULT_64_BIT);
        if (i % 40 >= 20)
            sum += (double)(q[1] - q[0]) * tick * 1e-6;
        if (i % 40 == 39) {
            printf("{\"wall_ms\": %.3f}\n", sum / 20);
            fflush(stdout);
            sum = 0;
            if (rounds > 1)
                nanosleep(&(struct timespec){ 0, 300000000 }, NULL);
        }
    }
    return 0;
}
