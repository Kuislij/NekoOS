/* Standalone QA fixture for NekoOS #69. Uses the public Vulkan 1.2 API.
 * The clipped triangle and odd-column fragment test work without a surface.
 * Synchronize over standard input so setup does not count towards draws.
 */
#include <vulkan/vulkan_core.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#define CHECK(expr) do { VkResult r = (expr); if (r != VK_SUCCESS) { \
    fprintf(stderr, "Vulkan failure %d at %d\n", (int)r, __LINE__); return 1; } } while (0)

static const uint32_t vert[] =
#include "cover.vert.inc"
;
static const uint32_t frag[] =
#include "cover.frag.inc"
;

int main(int argc, char **argv)
{
    if (argc != 2 || strlen(argv[1]) != 32 || strspn(argv[1], "0123456789abcdef") != 32) return 9;
    const char *tag = argv[1];
    const VkApplicationInfo app = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "Neko graphics QA",
        .apiVersion = VK_API_VERSION_1_2
    };
    const VkInstanceCreateInfo ci = {
        .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app
    };
    VkInstance instance;
    CHECK(vkCreateInstance(&ci, NULL, &instance));
    VkPhysicalDevice gpu;
    uint32_t count = 1;
    CHECK(vkEnumeratePhysicalDevices(instance, &count, &gpu));
    if (count != 1) return 1;
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu, &props);
    if (props.apiVersion < VK_API_VERSION_1_2) return 1;
    VkPhysicalDeviceDriverProperties driver = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES };
    VkPhysicalDeviceProperties2 details = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &driver
    };
    vkGetPhysicalDeviceProperties2(gpu, &details);
    VkPhysicalDeviceMemoryProperties mem;
    vkGetPhysicalDeviceMemoryProperties(gpu, &mem);
    VkQueueFamilyProperties queues[32];
    count = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &count, queues);
    uint32_t q = 0;
    while (q < count && !(queues[q].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ++q;
    if (q == count) return 1;
    float priority = 1.0f;
    const VkDeviceQueueCreateInfo queue = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = q,
        .queueCount = 1, .pQueuePriorities = &priority
    };
    VkPhysicalDeviceFeatures supported;
    vkGetPhysicalDeviceFeatures(gpu, &supported);
    if (!supported.occlusionQueryPrecise) {
        fprintf(stderr, "precise query unavailable\n");
        return 2;
    }
    const VkPhysicalDeviceFeatures features = { .occlusionQueryPrecise = VK_TRUE };
    const VkDeviceCreateInfo device_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue, .pEnabledFeatures = &features
    };
    VkDevice dev;
    CHECK(vkCreateDevice(gpu, &device_info, NULL, &dev));
    VkQueue graphics;
    vkGetDeviceQueue(dev, q, 0, &graphics);
    const VkImageCreateInfo image_info = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = {64, 64, 1}, .mipLevels = 1, .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED
    };
    VkImage image;
    CHECK(vkCreateImage(dev, &image_info, NULL, &image));
    VkMemoryRequirements req;
    vkGetImageMemoryRequirements(dev, image, &req);
    uint32_t index = 0;
    while (index < mem.memoryTypeCount &&
           (!(req.memoryTypeBits & (1u << index)) ||
            !(mem.memoryTypes[index].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT))) ++index;
    if (index >= mem.memoryTypeCount) return 3;
    const VkMemoryAllocateInfo allocation = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = req.size,
        .memoryTypeIndex = index
    };
    VkDeviceMemory storage;
    CHECK(vkAllocateMemory(dev, &allocation, NULL, &storage));
    CHECK(vkBindImageMemory(dev, image, storage, 0));
    const VkImageViewCreateInfo view_info = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = image, .viewType = VK_IMAGE_VIEW_TYPE_2D,
        .format = image_info.format, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 }
    };
    VkImageView view;
    CHECK(vkCreateImageView(dev, &view_info, NULL, &view));
    const VkAttachmentDescription attachment = {
        .format = image_info.format, .samples = VK_SAMPLE_COUNT_1_BIT,
        .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE,
        .stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE, .stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED, .finalLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL
    };
    const VkAttachmentReference ref = { .attachment = 0, .layout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL };
    const VkSubpassDescription sub = { .pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS,
                                         .colorAttachmentCount = 1, .pColorAttachments = &ref };
    const VkRenderPassCreateInfo render_info = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = 1, .pAttachments = &attachment,
        .subpassCount = 1, .pSubpasses = &sub
    };
    VkRenderPass pass;
    CHECK(vkCreateRenderPass(dev, &render_info, NULL, &pass));
    const VkFramebufferCreateInfo fb_info = {
        .sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO, .renderPass = pass, .attachmentCount = 1,
        .pAttachments = &view, .width = 64, .height = 64, .layers = 1
    };
    VkFramebuffer fb;
    CHECK(vkCreateFramebuffer(dev, &fb_info, NULL, &fb));
    const VkPipelineLayoutCreateInfo layout_info = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO };
    VkPipelineLayout layout;
    CHECK(vkCreatePipelineLayout(dev, &layout_info, NULL, &layout));
    VkPipelineShaderStageCreateInfo stages[2] = {0};
    for (unsigned i = 0; i < 2; i++) {
        const VkShaderModuleCreateInfo shader = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
            .codeSize = i ? sizeof(frag) : sizeof(vert), .pCode = i ? frag : vert };
        stages[i].sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
        stages[i].stage = i ? VK_SHADER_STAGE_FRAGMENT_BIT : VK_SHADER_STAGE_VERTEX_BIT;
        stages[i].pName = "main";
        CHECK(vkCreateShaderModule(dev, &shader, NULL, &stages[i].module));
    }
    const VkPipelineVertexInputStateCreateInfo inputs = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO
    };
    const VkPipelineInputAssemblyStateCreateInfo assembly = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST
    };
    const VkViewport viewport = { 0, 0, 64, 64, 0, 1 };
    const VkPipelineViewportStateCreateInfo vp = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1,
        .pViewports = &viewport, .scissorCount = 1
    };
    const VkPipelineRasterizationStateCreateInfo rast = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO,
        .polygonMode = VK_POLYGON_MODE_FILL, .cullMode = VK_CULL_MODE_NONE,
        .frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE, .lineWidth = 1.0f
    };
    const VkPipelineMultisampleStateCreateInfo ms = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
        .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT
    };
    const VkPipelineColorBlendAttachmentState color = { .colorWriteMask = 15 };
    const VkPipelineColorBlendStateCreateInfo blend = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO,
        .attachmentCount = 1, .pAttachments = &color
    };
    const VkDynamicState dynamic = VK_DYNAMIC_STATE_SCISSOR;
    const VkPipelineDynamicStateCreateInfo ds = { .sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO,
        .dynamicStateCount = 1, .pDynamicStates = &dynamic };
    const VkGraphicsPipelineCreateInfo pipeline_info = {
        .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
        .stageCount = 2, .pStages = stages, .pVertexInputState = &inputs, .pInputAssemblyState = &assembly,
        .pViewportState = &vp, .pRasterizationState = &rast, .pMultisampleState = &ms,
        .pColorBlendState = &blend, .pDynamicState = &ds, .layout = layout, .renderPass = pass
    };
    VkPipeline pipeline;
    CHECK(vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &pipeline_info, NULL, &pipeline));
    const VkCommandPoolCreateInfo pool_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = q
    };
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(dev, &pool_info, NULL, &pool));
    const VkCommandBufferAllocateInfo cmd_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1
    };
    VkCommandBuffer cmd;
    CHECK(vkAllocateCommandBuffers(dev, &cmd_info, &cmd));
    const VkQueryPoolCreateInfo query_info = {
        .sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_OCCLUSION, .queryCount = 3
    };
    VkQueryPool queries;
    CHECK(vkCreateQueryPool(dev, &query_info, NULL, &queries));
    const VkCommandBufferBeginInfo begin = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
    CHECK(vkBeginCommandBuffer(cmd, &begin));
    vkCmdResetQueryPool(cmd, queries, 0, 3);
    const VkClearValue black = { .color = { .float32 = {0, 0, 0, 1} } };
    const VkRenderPassBeginInfo render = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO, .renderPass = pass,
        .framebuffer = fb, .renderArea = {{0, 0}, {64, 64}}, .clearValueCount = 1, .pClearValues = &black
    };
    vkCmdBeginRenderPass(cmd, &render, VK_SUBPASS_CONTENTS_INLINE);
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
    const VkRect2D rects[3] = { {{0, 0}, {64, 64}}, {{1, 3}, {17, 31}}, {{2, 2}, {1, 59}} };
    for (uint32_t i = 0; i < 3; i++) {
        vkCmdSetScissor(cmd, 0, 1, rects + i);
        vkCmdBeginQuery(cmd, queries, i, VK_QUERY_CONTROL_PRECISE_BIT);
        vkCmdDraw(cmd, 3, 1, 0, 0);
        vkCmdEndQuery(cmd, queries, i);
    }
    vkCmdEndRenderPass(cmd);
    CHECK(vkEndCommandBuffer(cmd));
    const VkSubmitInfo submit = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cmd
    };
    printf("\n%s adapter\t%zu\t%x:%04x\t%u\t%u\t%u\t%u\t%u\t%s\t%s\n", tag,
           sizeof(void*) * 8, props.vendorID, props.deviceID, props.deviceType, props.apiVersion,
           props.driverVersion, mem.memoryTypes[index].propertyFlags, driver.driverID,
           driver.driverName, props.deviceName);
    for (unsigned step = 0; step < 4; step++) {
        printf("%s-ready-%u\n", tag, step);
        if (fflush(stdout) != 0) return 4;
        char line[4];
        if (!fgets(line, sizeof(line), stdin) || line[0] < '0' || line[0] > '9' || line[1] != '\n')
            return 5;
        unsigned rounds = (unsigned)(line[0] - '0');
        uint64_t results[3] = {0, 0, 0};
        for (unsigned r = 0; r < rounds; ++r) {
            CHECK(vkQueueSubmit(graphics, 1, &submit, VK_NULL_HANDLE));
            CHECK(vkQueueWaitIdle(graphics));
            uint64_t readout[3];
            CHECK(vkGetQueryPoolResults(dev, queries, 0, 3, sizeof(readout), readout, sizeof(uint64_t),
                                        VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT));
            for (size_t j = 0; j < 3; j++) results[j] += readout[j];
        }
        printf("\n%s samples\t%u\t%u\t%" PRIu64 "\t%" PRIu64 "\t%" PRIu64 "\n",
               tag, step, rounds, results[0], results[1], results[2]);
    }
    printf("%s-ready-4\n", tag);
    if (fflush(stdout) != 0 || getchar() != '\n') return 6;
    vkDestroyCommandPool(dev, pool, NULL);
    vkDestroyQueryPool(dev, queries, NULL);
    vkDestroyPipeline(dev, pipeline, NULL);
    for (unsigned i = 0; i < 2; ++i) vkDestroyShaderModule(dev, stages[i].module, NULL);
    vkDestroyPipelineLayout(dev, layout, NULL);
    vkDestroyFramebuffer(dev, fb, NULL);
    vkDestroyRenderPass(dev, pass, NULL);
    vkDestroyImageView(dev, view, NULL);
    vkDestroyImage(dev, image, NULL);
    vkFreeMemory(dev, storage, NULL);
    vkDestroyDevice(dev, NULL);
    vkDestroyInstance(instance, NULL);
    return 0;
}
