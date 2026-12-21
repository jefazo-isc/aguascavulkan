#include "vulkan_pipeline.h"
#include <stdio.h>
#include <stdlib.h>
static uint32_t* read_spv_file(const char* filename, size_t* outSize) {
    if (!filename || !outSize) return NULL;
    *outSize = 0;
    FILE* f = fopen(filename, "rb");
    if (!f) return NULL;

    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return NULL;
    }
    long tell = ftell(f);
    if (tell <= 0 || (tell % 4) != 0) {
        fprintf(stderr, "[Pipeline] Error: Archivo SPV inválido o tamaño no múltiplo de 4: %s (%ld bytes)\n",
                filename, tell);
        fclose(f);
        return NULL;
    }
    size_t size = (size_t)tell;
    rewind(f);

    uint32_t* code = (uint32_t*)malloc(size);
    if (!code) {
        fclose(f);
        return NULL;
    }
    size_t bytesRead = fread(code, 1, size, f);
    fclose(f);
    if (bytesRead != size) {
        fprintf(stderr, "[Pipeline] Error: Lectura incompleta de SPV %s (%zu / %zu bytes)\n",
                filename, bytesRead, size);
        free(code);
        return NULL;
    }
    *outSize = size;
    return code;
}
static VkShaderModule create_shader_module(VkDevice device, const char* filename){
    size_t codeSize=0; uint32_t* code=read_spv_file(filename,&codeSize);
    if(!code){ fprintf(stderr,"No SPV: %s\n",filename); return VK_NULL_HANDLE; }
    VkShaderModuleCreateInfo ci={0}; ci.sType=VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO; ci.codeSize=codeSize; ci.pCode=code;
    VkShaderModule mod=VK_NULL_HANDLE; VkResult res=vkCreateShaderModule(device,&ci,NULL,&mod); free(code);
    if(res!=VK_SUCCESS){ fprintf(stderr,"Error shader %s\n",filename); return VK_NULL_HANDLE; }
    return mod;
}
int create_render_pass(VulkanEngine *eng){
    VkAttachmentDescription atts[2]={0};
    atts[0].format=eng->swapchainImageFormat; atts[0].samples=VK_SAMPLE_COUNT_1_BIT; atts[0].loadOp=VK_ATTACHMENT_LOAD_OP_CLEAR; atts[0].storeOp=VK_ATTACHMENT_STORE_OP_STORE; atts[0].stencilLoadOp=VK_ATTACHMENT_LOAD_OP_DONT_CARE; atts[0].stencilStoreOp=VK_ATTACHMENT_STORE_OP_DONT_CARE; atts[0].initialLayout=VK_IMAGE_LAYOUT_UNDEFINED; atts[0].finalLayout=VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
    atts[1].format=eng->depthFormat; atts[1].samples=VK_SAMPLE_COUNT_1_BIT; atts[1].loadOp=VK_ATTACHMENT_LOAD_OP_CLEAR; atts[1].storeOp=VK_ATTACHMENT_STORE_OP_DONT_CARE; atts[1].stencilLoadOp=VK_ATTACHMENT_LOAD_OP_DONT_CARE; atts[1].stencilStoreOp=VK_ATTACHMENT_STORE_OP_DONT_CARE; atts[1].initialLayout=VK_IMAGE_LAYOUT_UNDEFINED; atts[1].finalLayout=VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL;
    VkAttachmentReference colRef={0,VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL}; VkAttachmentReference depthRef={1,VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL};
    VkSubpassDescription sub={0}; sub.pipelineBindPoint=VK_PIPELINE_BIND_POINT_GRAPHICS; sub.colorAttachmentCount=1; sub.pColorAttachments=&colRef; sub.pDepthStencilAttachment=&depthRef;
    VkSubpassDependency dep={0}; dep.srcSubpass=VK_SUBPASS_EXTERNAL; dep.dstSubpass=0; dep.srcStageMask=VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT|VK_PIPELINE_STAGE_EARLY_FRAGMENT_TESTS_BIT; dep.srcAccessMask=0; dep.dstStageMask=VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT|VK_PIPELINE_STAGE_EARLY_FRAGMENT_TESTS_BIT; dep.dstAccessMask=VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT|VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT;
    VkRenderPassCreateInfo rpi={0}; rpi.sType=VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO; rpi.attachmentCount=2; rpi.pAttachments=atts; rpi.subpassCount=1; rpi.pSubpasses=&sub; rpi.dependencyCount=1; rpi.pDependencies=&dep;
    return vkCreateRenderPass(eng->device,&rpi,NULL,&eng->renderPass)==VK_SUCCESS;
}
int create_framebuffers(VulkanEngine *eng){
    eng->framebuffers=malloc(sizeof(VkFramebuffer)*eng->imageCount); if(!eng->framebuffers) return 0;
    for(uint32_t i=0;i<eng->imageCount;i++){
        VkImageView atts[2]={eng->swapchainImageViews[i],eng->depthImageView};
        VkFramebufferCreateInfo fbi={0}; fbi.sType=VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO; fbi.renderPass=eng->renderPass; fbi.attachmentCount=2; fbi.pAttachments=atts; fbi.width=eng->swapchainExtent.width; fbi.height=eng->swapchainExtent.height; fbi.layers=1;
        if(vkCreateFramebuffer(eng->device,&fbi,NULL,&eng->framebuffers[i])!=VK_SUCCESS){ fprintf(stderr,"Fallo FB %u\n",i); return 0; }
    } return 1;
}
void destroy_framebuffers(VulkanEngine *eng){
    if(eng->framebuffers){ for(uint32_t i=0;i<eng->imageCount;i++) if(eng->framebuffers[i]!=VK_NULL_HANDLE) vkDestroyFramebuffer(eng->device,eng->framebuffers[i],NULL); free(eng->framebuffers); eng->framebuffers=NULL; }
}
/* Destruye un shader module válido de forma segura. */
static void destroy_shader_module_if_valid(VkDevice device, VkShaderModule mod) {
    if (mod != VK_NULL_HANDLE) {
        vkDestroyShaderModule(device, mod, NULL);
    }
}

/* Inicializa el estado común de viewport, scissor, MSAA y dynamic states (compartido 2D/3D). */
static void fill_common_dynamic_state(const VulkanEngine *eng,
                                      VkPipelineInputAssemblyStateCreateInfo *ia,
                                      VkViewport *vp,
                                      VkRect2D *sc,
                                      VkPipelineViewportStateCreateInfo *vps,
                                      VkDynamicState dyn[2],
                                      VkPipelineDynamicStateCreateInfo *ds,
                                      VkPipelineMultisampleStateCreateInfo *ms) {
    *ia = (VkPipelineInputAssemblyStateCreateInfo){
        .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST
    };
    *vp = (VkViewport){0.0f, 0.0f, (float)eng->swapchainExtent.width, (float)eng->swapchainExtent.height, 0.0f, 1.0f};
    *sc = (VkRect2D){{0, 0}, eng->swapchainExtent};
    *vps = (VkPipelineViewportStateCreateInfo){
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO,
        .viewportCount = 1,
        .pViewports = vp,
        .scissorCount = 1,
        .pScissors = sc
    };
    dyn[0] = VK_DYNAMIC_STATE_VIEWPORT;
    dyn[1] = VK_DYNAMIC_STATE_SCISSOR;
    *ds = (VkPipelineDynamicStateCreateInfo){
        .sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO,
        .dynamicStateCount = 2,
        .pDynamicStates = dyn
    };
    *ms = (VkPipelineMultisampleStateCreateInfo){
        .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
        .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT
    };
}

/* Crea el DescriptorSetLayout y PipelineLayout del pipeline 3D opaco. */
static int create_3d_pipeline_layout(VulkanEngine *eng) {
    VkDescriptorSetLayoutBinding bindings[4] = {0};
    bindings[0].binding = 0; bindings[0].descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    bindings[0].descriptorCount = 1; bindings[0].stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT;
    bindings[1].binding = 1; bindings[1].descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    bindings[1].descriptorCount = 1; bindings[1].stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT;
    bindings[2].binding = 2; bindings[2].descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;
    bindings[2].descriptorCount = 1; bindings[2].stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT;
    bindings[3].binding = 3; bindings[3].descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    bindings[3].descriptorCount = 1; bindings[3].stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT;

    VkDescriptorSetLayoutCreateInfo li = {0};
    li.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO;
    li.bindingCount = 4;
    li.pBindings = bindings;
    if (vkCreateDescriptorSetLayout(eng->device, &li, NULL, &eng->descriptorSetLayout) != VK_SUCCESS) {
        eng->descriptorSetLayout = VK_NULL_HANDLE;
        return 0;
    }

    VkPushConstantRange pcr = {0};
    pcr.stageFlags = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT;
    pcr.offset = 0;
    pcr.size = sizeof(PushConstants);

    VkPipelineLayoutCreateInfo pli = {0};
    pli.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO;
    pli.setLayoutCount = 1;
    pli.pSetLayouts = &eng->descriptorSetLayout;
    pli.pushConstantRangeCount = 1;
    pli.pPushConstantRanges = &pcr;
    if (vkCreatePipelineLayout(eng->device, &pli, NULL, &eng->pipelineLayout) != VK_SUCCESS) {
        eng->pipelineLayout = VK_NULL_HANDLE;
        vkDestroyDescriptorSetLayout(eng->device, eng->descriptorSetLayout, NULL);
        eng->descriptorSetLayout = VK_NULL_HANDLE;
        return 0;
    }
    return 1;
}

/* Crea el pipeline 3D opaco (backface culling CCW, depth test/write ON, blending OFF). */
static int create_3d_pipeline(VulkanEngine *eng) {
    VkShaderModule vertModule = create_shader_module(eng->device, "shaders/vertex.spv");
    VkShaderModule fragModule = create_shader_module(eng->device, "shaders/fragment.spv");
    if (vertModule == VK_NULL_HANDLE || fragModule == VK_NULL_HANDLE) {
        destroy_shader_module_if_valid(eng->device, fragModule);
        destroy_shader_module_if_valid(eng->device, vertModule);
        return 0;
    }

    VkPipelineShaderStageCreateInfo stages[2] = {
        {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = vertModule, .pName = "main"},
        {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = fragModule, .pName = "main"}
    };

    VkVertexInputBindingDescription bindingDescs[2];
    bindingDescs[0] = vertex_get_binding_description(); // Binding 0: Per-vertex (32 B)
    bindingDescs[1].binding = 1;                         // Binding 1: Per-instance (coches, 96 B)
    bindingDescs[1].stride = 96;
    bindingDescs[1].inputRate = VK_VERTEX_INPUT_RATE_INSTANCE;

    VkVertexInputAttributeDescription attrDescs[12];
    vertex_get_attribute_descriptions(attrDescs); // Locations 0..5
    for (uint32_t i = 0; i < 4; i++) {
        // Locations 6..9: inInstanceModel (mat4)
        attrDescs[6 + i] = (VkVertexInputAttributeDescription){6 + i, 1, VK_FORMAT_R32G32B32A32_SFLOAT, i * 16};
    }
    attrDescs[10] = (VkVertexInputAttributeDescription){10, 1, VK_FORMAT_R32G32B32A32_SFLOAT, 64}; // inInstanceTint
    attrDescs[11] = (VkVertexInputAttributeDescription){11, 1, VK_FORMAT_R32_SFLOAT, 80};          // inInstanceBrake

    VkPipelineVertexInputStateCreateInfo vi = {0};
    vi.sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO;
    vi.vertexBindingDescriptionCount = 2;
    vi.pVertexBindingDescriptions = bindingDescs;
    vi.vertexAttributeDescriptionCount = 12;
    vi.pVertexAttributeDescriptions = attrDescs;

    VkPipelineInputAssemblyStateCreateInfo ia;
    VkViewport vp; VkRect2D sc; VkPipelineViewportStateCreateInfo vps;
    VkDynamicState dyn[2]; VkPipelineDynamicStateCreateInfo ds;
    VkPipelineMultisampleStateCreateInfo ms;
    fill_common_dynamic_state(eng, &ia, &vp, &sc, &vps, dyn, &ds, &ms);

    /* Culling de caras traseras: geometría 3D en winding CCW visto desde afuera. */
    VkPipelineRasterizationStateCreateInfo rast = {0};
    rast.sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO;
    rast.polygonMode = VK_POLYGON_MODE_FILL;
    rast.lineWidth = 1.0f;
    rast.cullMode = VK_CULL_MODE_BACK_BIT;
    rast.frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE;

    VkPipelineDepthStencilStateCreateInfo dss = {0};
    dss.sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO;
    dss.depthTestEnable = VK_TRUE;
    dss.depthWriteEnable = VK_TRUE;
    dss.depthCompareOp = VK_COMPARE_OP_LESS_OR_EQUAL;

    /* Todos los fragmentos 3D emiten alpha = 1.0 (MAT_ATLAS usa discard). */
    VkPipelineColorBlendAttachmentState cbAtt = {0};
    cbAtt.colorWriteMask = VK_COLOR_COMPONENT_R_BIT | VK_COLOR_COMPONENT_G_BIT | VK_COLOR_COMPONENT_B_BIT | VK_COLOR_COMPONENT_A_BIT;
    cbAtt.blendEnable = VK_FALSE;
    VkPipelineColorBlendStateCreateInfo cb = {0};
    cb.sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO;
    cb.attachmentCount = 1;
    cb.pAttachments = &cbAtt;

    if (!create_3d_pipeline_layout(eng)) {
        destroy_shader_module_if_valid(eng->device, fragModule);
        destroy_shader_module_if_valid(eng->device, vertModule);
        return 0;
    }

    VkGraphicsPipelineCreateInfo pi = {0};
    pi.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;
    pi.stageCount = 2;
    pi.pStages = stages;
    pi.pVertexInputState = &vi;
    pi.pInputAssemblyState = &ia;
    pi.pViewportState = &vps;
    pi.pDynamicState = &ds;
    pi.pRasterizationState = &rast;
    pi.pMultisampleState = &ms;
    pi.pDepthStencilState = &dss;
    pi.pColorBlendState = &cb;
    pi.layout = eng->pipelineLayout;
    pi.renderPass = eng->renderPass;
    pi.subpass = 0;

    VkResult pr = vkCreateGraphicsPipelines(eng->device, VK_NULL_HANDLE, 1, &pi, NULL, &eng->graphicsPipeline);
    destroy_shader_module_if_valid(eng->device, fragModule);
    destroy_shader_module_if_valid(eng->device, vertModule);
    if (pr != VK_SUCCESS) {
        eng->graphicsPipeline = VK_NULL_HANDLE;
        vkDestroyPipelineLayout(eng->device, eng->pipelineLayout, NULL);
        eng->pipelineLayout = VK_NULL_HANDLE;
        vkDestroyDescriptorSetLayout(eng->device, eng->descriptorSetLayout, NULL);
        eng->descriptorSetLayout = VK_NULL_HANDLE;
        return 0;
    }
    return 1;
}

/* Crea el pipeline 2D dedicado al HUD/menú (sin depth test, sin culling, sin descriptores). */
static int create_2d_hud_pipeline(VulkanEngine *eng) {
    VkShaderModule vertModule = create_shader_module(eng->device, "shaders/hud_vertex.spv");
    VkShaderModule fragModule = create_shader_module(eng->device, "shaders/hud_fragment.spv");
    if (vertModule == VK_NULL_HANDLE || fragModule == VK_NULL_HANDLE) {
        destroy_shader_module_if_valid(eng->device, fragModule);
        destroy_shader_module_if_valid(eng->device, vertModule);
        return 0;
    }

    VkPipelineShaderStageCreateInfo stages[2] = {
        {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = vertModule, .pName = "main"},
        {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = fragModule, .pName = "main"}
    };

    /* Solo binding 0 (Vertex de 32 B) y los 2 atributos usados por hud_vertex.vert. */
    VkVertexInputBindingDescription bindingDesc = vertex_get_binding_description();
    VkVertexInputAttributeDescription attrDescs[2] = {
        {0, 0, VK_FORMAT_R32G32_SFLOAT, (uint32_t)offsetof(Vertex, x)},
        {1, 0, VK_FORMAT_R8G8B8A8_UNORM, (uint32_t)offsetof(Vertex, r)}
    };

    VkPipelineVertexInputStateCreateInfo vi = {0};
    vi.sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO;
    vi.vertexBindingDescriptionCount = 1;
    vi.pVertexBindingDescriptions = &bindingDesc;
    vi.vertexAttributeDescriptionCount = 2;
    vi.pVertexAttributeDescriptions = attrDescs;

    VkPipelineInputAssemblyStateCreateInfo ia;
    VkViewport vp; VkRect2D sc; VkPipelineViewportStateCreateInfo vps;
    VkDynamicState dyn[2]; VkPipelineDynamicStateCreateInfo ds;
    VkPipelineMultisampleStateCreateInfo ms;
    fill_common_dynamic_state(eng, &ia, &vp, &sc, &vps, dyn, &ds, &ms);

    /* Sin culling: los quads 2D en NDC pueden ser CW o CCW y se ordenan por envío. */
    VkPipelineRasterizationStateCreateInfo rast = {0};
    rast.sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO;
    rast.polygonMode = VK_POLYGON_MODE_FILL;
    rast.lineWidth = 1.0f;
    rast.cullMode = VK_CULL_MODE_NONE;
    rast.frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE;

    /* Sin depth test/write: el HUD nunca es recortado por geometría cercana al near plane. */
    VkPipelineDepthStencilStateCreateInfo dss = {0};
    dss.sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO;
    dss.depthTestEnable = VK_FALSE;
    dss.depthWriteEnable = VK_FALSE;
    dss.depthCompareOp = VK_COMPARE_OP_ALWAYS;

    VkPipelineColorBlendAttachmentState cbAtt = {0};
    cbAtt.colorWriteMask = VK_COLOR_COMPONENT_R_BIT | VK_COLOR_COMPONENT_G_BIT | VK_COLOR_COMPONENT_B_BIT | VK_COLOR_COMPONENT_A_BIT;
    cbAtt.blendEnable = VK_TRUE;
    cbAtt.srcColorBlendFactor = VK_BLEND_FACTOR_SRC_ALPHA;
    cbAtt.dstColorBlendFactor = VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA;
    cbAtt.colorBlendOp = VK_BLEND_OP_ADD;
    cbAtt.srcAlphaBlendFactor = VK_BLEND_FACTOR_ONE;
    cbAtt.dstAlphaBlendFactor = VK_BLEND_FACTOR_ZERO;
    cbAtt.alphaBlendOp = VK_BLEND_OP_ADD;
    VkPipelineColorBlendStateCreateInfo cb = {0};
    cb.sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO;
    cb.attachmentCount = 1;
    cb.pAttachments = &cbAtt;

    VkPipelineLayoutCreateInfo pli = {0};
    pli.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO;
    if (vkCreatePipelineLayout(eng->device, &pli, NULL, &eng->hudPipelineLayout) != VK_SUCCESS) {
        eng->hudPipelineLayout = VK_NULL_HANDLE;
        destroy_shader_module_if_valid(eng->device, fragModule);
        destroy_shader_module_if_valid(eng->device, vertModule);
        return 0;
    }

    VkGraphicsPipelineCreateInfo pi = {0};
    pi.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;
    pi.stageCount = 2;
    pi.pStages = stages;
    pi.pVertexInputState = &vi;
    pi.pInputAssemblyState = &ia;
    pi.pViewportState = &vps;
    pi.pDynamicState = &ds;
    pi.pRasterizationState = &rast;
    pi.pMultisampleState = &ms;
    pi.pDepthStencilState = &dss;
    pi.pColorBlendState = &cb;
    pi.layout = eng->hudPipelineLayout;
    pi.renderPass = eng->renderPass;
    pi.subpass = 0;

    VkResult pr = vkCreateGraphicsPipelines(eng->device, VK_NULL_HANDLE, 1, &pi, NULL, &eng->hudPipeline);
    destroy_shader_module_if_valid(eng->device, fragModule);
    destroy_shader_module_if_valid(eng->device, vertModule);
    if (pr != VK_SUCCESS) {
        eng->hudPipeline = VK_NULL_HANDLE;
        vkDestroyPipelineLayout(eng->device, eng->hudPipelineLayout, NULL);
        eng->hudPipelineLayout = VK_NULL_HANDLE;
        return 0;
    }
    return 1;
}

int create_pipeline_and_descriptors(VulkanEngine *eng) {
    if (!create_3d_pipeline(eng)) {
        return 0;
    }
    if (!create_2d_hud_pipeline(eng)) {
        vkDestroyPipeline(eng->device, eng->graphicsPipeline, NULL);
        eng->graphicsPipeline = VK_NULL_HANDLE;
        vkDestroyPipelineLayout(eng->device, eng->pipelineLayout, NULL);
        eng->pipelineLayout = VK_NULL_HANDLE;
        vkDestroyDescriptorSetLayout(eng->device, eng->descriptorSetLayout, NULL);
        eng->descriptorSetLayout = VK_NULL_HANDLE;
        return 0;
    }
    return 1;
}
int create_sync_objects(VulkanEngine *eng){
    VkSemaphoreCreateInfo si={VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO,NULL,0};
    VkFenceCreateInfo fi={VK_STRUCTURE_TYPE_FENCE_CREATE_INFO,NULL,VK_FENCE_CREATE_SIGNALED_BIT};

    for (int i = 0; i < MAX_FRAMES_IN_FLIGHT; i++) {
        if (vkCreateSemaphore(eng->device, &si, NULL, &eng->imageAvailableSemaphores[i]) != VK_SUCCESS ||
            vkCreateFence(eng->device, &fi, NULL, &eng->inFlightFences[i]) != VK_SUCCESS) {
            return 0;
        }
    }

    eng->renderFinishedSemaphoreCount = eng->imageCount;
    if (eng->renderFinishedSemaphoreCount > 0) {
        eng->renderFinishedSemaphores = calloc(eng->renderFinishedSemaphoreCount, sizeof(VkSemaphore));
        if (!eng->renderFinishedSemaphores) {
            eng->renderFinishedSemaphoreCount = 0;
            return 0;
        }
        for (uint32_t i = 0; i < eng->renderFinishedSemaphoreCount; i++) {
            if (vkCreateSemaphore(eng->device, &si, NULL, &eng->renderFinishedSemaphores[i]) != VK_SUCCESS) {
                return 0;
            }
        }
    }

    VkCommandPoolCreateInfo cpi={0}; cpi.sType=VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO; cpi.flags=VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT; cpi.queueFamilyIndex=eng->graphicsQueueFamily;
    if(vkCreateCommandPool(eng->device,&cpi,NULL,&eng->commandPool)!=VK_SUCCESS) return 0;
    VkCommandBufferAllocateInfo cai={0}; cai.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO; cai.commandPool=eng->commandPool; cai.level=VK_COMMAND_BUFFER_LEVEL_PRIMARY; cai.commandBufferCount=MAX_FRAMES_IN_FLIGHT;
    if (vkAllocateCommandBuffers(eng->device,&cai,eng->commandBuffers)!=VK_SUCCESS) return 0;

    eng->currentFrame = 0;
    return 1;
}
void cleanup_pipeline_and_sync(VulkanEngine *eng){
    for (int i = 0; i < MAX_FRAMES_IN_FLIGHT; i++) {
        if(eng->inFlightFences[i]!=VK_NULL_HANDLE) { vkDestroyFence(eng->device,eng->inFlightFences[i],NULL); eng->inFlightFences[i] = VK_NULL_HANDLE; }
        if(eng->imageAvailableSemaphores[i]!=VK_NULL_HANDLE) { vkDestroySemaphore(eng->device,eng->imageAvailableSemaphores[i],NULL); eng->imageAvailableSemaphores[i] = VK_NULL_HANDLE; }
    }
    if (eng->renderFinishedSemaphores) {
        for (uint32_t i = 0; i < eng->renderFinishedSemaphoreCount; i++) {
            if (eng->renderFinishedSemaphores[i] != VK_NULL_HANDLE) {
                vkDestroySemaphore(eng->device, eng->renderFinishedSemaphores[i], NULL);
                eng->renderFinishedSemaphores[i] = VK_NULL_HANDLE;
            }
        }
        free(eng->renderFinishedSemaphores);
        eng->renderFinishedSemaphores = NULL;
    }
    eng->renderFinishedSemaphoreCount = 0;
    if(eng->commandPool!=VK_NULL_HANDLE) { vkDestroyCommandPool(eng->device,eng->commandPool,NULL); eng->commandPool = VK_NULL_HANDLE; }
    if(eng->hudPipeline!=VK_NULL_HANDLE) { vkDestroyPipeline(eng->device,eng->hudPipeline,NULL); eng->hudPipeline = VK_NULL_HANDLE; }
    if(eng->hudPipelineLayout!=VK_NULL_HANDLE) { vkDestroyPipelineLayout(eng->device,eng->hudPipelineLayout,NULL); eng->hudPipelineLayout = VK_NULL_HANDLE; }
    if(eng->graphicsPipeline!=VK_NULL_HANDLE) { vkDestroyPipeline(eng->device,eng->graphicsPipeline,NULL); eng->graphicsPipeline = VK_NULL_HANDLE; }
    if(eng->pipelineLayout!=VK_NULL_HANDLE) { vkDestroyPipelineLayout(eng->device,eng->pipelineLayout,NULL); eng->pipelineLayout = VK_NULL_HANDLE; }
    if(eng->descriptorSetLayout!=VK_NULL_HANDLE) { vkDestroyDescriptorSetLayout(eng->device,eng->descriptorSetLayout,NULL); eng->descriptorSetLayout = VK_NULL_HANDLE; }
    destroy_framebuffers(eng);
    if(eng->renderPass!=VK_NULL_HANDLE) { vkDestroyRenderPass(eng->device,eng->renderPass,NULL); eng->renderPass = VK_NULL_HANDLE; }
}
