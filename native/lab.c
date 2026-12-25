/* fgh-lab: tests the frame generator against real frames it never saw, and stress-tests the card.
 *
 *   fgh-lab render SCENE W H COUNT FILE     draw a test film (raw RGBA)
 *   fgh-lab test FILE W H COUNT MODE [OUT]  leave out every second frame, invent it, compare
 *   fgh-lab train FIRST FILMS FRAMES W H FILE   films to teach the upscaler with
 *   fgh-lab stress SECONDS                  full load with a check on every result; prints one JSON line per second */
#include "fg.h"
#include "shaders.h"
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static VkInstance inst;
static VkPhysicalDevice gpu;
static VkDevice dev;
static VkQueue queue;
static VkCommandPool pool;
static VkCommandBuffer cmd;
static VkFence fence;
static VkQueryPool times;
static VkPhysicalDeviceMemoryProperties mem;
static float tick;
static volatile sig_atomic_t stop;

static void die(const char *why) { fprintf(stderr, "%s\n", why); exit(1); }
#define OK(x) do { VkResult r_ = (x); if (r_) { fprintf(stderr, "%s failed: %d\n", #x, r_); exit(1); } } while (0)
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (double)t.tv_sec + (double)t.tv_nsec * 1e-9; }
static void quit(int s) { (void)s; stop = 1; }

static void setup(void)
{
    VkApplicationInfo app = { VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "fgh-lab", .apiVersion = VK_API_VERSION_1_3 };
    VkInstanceCreateInfo ii = { VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    OK(vkCreateInstance(&ii, NULL, &inst));
    VkPhysicalDevice all[8];
    uint32_t n = 8;
    vkEnumeratePhysicalDevices(inst, &n, all);
    for (uint32_t i = 0; i < n; i++) {
        VkPhysicalDeviceProperties p;
        vkGetPhysicalDeviceProperties(all[i], &p);
        if (!gpu || p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU)
            gpu = all[i], tick = p.limits.timestampPeriod;
    }
    if (!gpu)
        die("No graphics card found");
    float one = 1;
    VkDeviceQueueCreateInfo qi = { VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = 0, .queueCount = 1, .pQueuePriorities = &one };
    VkPhysicalDeviceVulkan13Features f13 = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .dynamicRendering = VK_TRUE };
    VkDeviceCreateInfo di = { VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi, .pNext = &f13 };
    OK(vkCreateDevice(gpu, &di, NULL, &dev));
    vkGetDeviceQueue(dev, 0, 0, &queue);
    vkGetPhysicalDeviceMemoryProperties(gpu, &mem);
    VkCommandPoolCreateInfo pi = { VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT };
    OK(vkCreateCommandPool(dev, &pi, NULL, &pool));
    VkCommandBufferAllocateInfo ai = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1 };
    OK(vkAllocateCommandBuffers(dev, &ai, &cmd));
    VkFenceCreateInfo fi = { VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    OK(vkCreateFence(dev, &fi, NULL, &fence));
    VkQueryPoolCreateInfo ti = { VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_TIMESTAMP, .queryCount = 2 };
    OK(vkCreateQueryPool(dev, &ti, NULL, &times));
}

static void begin(void)
{
    VkCommandBufferBeginInfo bi = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    OK(vkBeginCommandBuffer(cmd, &bi));
}
static void finish(void)
{
    OK(vkEndCommandBuffer(cmd));
    VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cmd };
    OK(vkQueueSubmit(queue, 1, &si, fence));
    OK(vkWaitForFences(dev, 1, &fence, 1, 20000000000ull));
    OK(vkResetFences(dev, 1, &fence));
}

typedef struct { VkBuffer b; VkDeviceMemory m; void *at; } buf;
static buf buffer(VkDeviceSize size, bool visible)
{
    buf o = { 0 };
    VkBufferCreateInfo bi = { VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT };
    OK(vkCreateBuffer(dev, &bi, NULL, &o.b));
    VkMemoryRequirements r;
    vkGetBufferMemoryRequirements(dev, o.b, &r);
    VkMemoryPropertyFlags want = visible ? VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT | VK_MEMORY_PROPERTY_HOST_CACHED_BIT : VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    for (uint32_t i = 0; i < mem.memoryTypeCount; i++)
        if ((r.memoryTypeBits & (1u << i)) && (mem.memoryTypes[i].propertyFlags & want) == want) {
            VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r.size, .memoryTypeIndex = i };
            OK(vkAllocateMemory(dev, &ai, NULL, &o.m));
            OK(vkBindBufferMemory(dev, o.b, o.m, 0));
            if (visible)
                OK(vkMapMemory(dev, o.m, 0, VK_WHOLE_SIZE, 0, &o.at));
            return o;
        }
    die("No suitable memory");
    return o;
}

typedef struct { VkPipeline p; VkPipelineLayout l; VkDescriptorSet s; } job;
static job compute(const uint32_t *code, size_t size, const buf *b, uint32_t n)
{
    job j;
    VkDescriptorSetLayoutBinding lb[4];
    for (uint32_t i = 0; i < n; i++)
        lb[i] = (VkDescriptorSetLayoutBinding){ i, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL };
    VkDescriptorSetLayoutCreateInfo si = { VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = n, .pBindings = lb };
    VkDescriptorSetLayout sl;
    OK(vkCreateDescriptorSetLayout(dev, &si, NULL, &sl));
    VkPushConstantRange pr = { VK_SHADER_STAGE_COMPUTE_BIT, 0, 64 };
    VkPipelineLayoutCreateInfo li = { VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &sl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pr };
    OK(vkCreatePipelineLayout(dev, &li, NULL, &j.l));
    VkShaderModuleCreateInfo mi = { VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code };
    VkShaderModule m;
    OK(vkCreateShaderModule(dev, &mi, NULL, &m));
    VkComputePipelineCreateInfo ci = { VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = { VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = m, .pName = "main" }, .layout = j.l };
    OK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &ci, NULL, &j.p));
    VkDescriptorPoolSize ps = { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, n };
    VkDescriptorPoolCreateInfo pi = { VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &ps };
    VkDescriptorPool dp;
    OK(vkCreateDescriptorPool(dev, &pi, NULL, &dp));
    VkDescriptorSetAllocateInfo ai = { VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = dp, .descriptorSetCount = 1, .pSetLayouts = &sl };
    OK(vkAllocateDescriptorSets(dev, &ai, &j.s));
    for (uint32_t i = 0; i < n; i++) {
        VkDescriptorBufferInfo bi = { b[i].b, 0, VK_WHOLE_SIZE };
        VkWriteDescriptorSet w = { VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = j.s, .dstBinding = i, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &bi };
        vkUpdateDescriptorSets(dev, 1, &w, 0, NULL);
    }
    return j;
}
static void go(const job *j, const void *args, uint32_t bytes, uint32_t x, uint32_t y)
{
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, j->p);
    vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, j->l, 0, 1, &j->s, 0, NULL);
    vkCmdPushConstants(cmd, j->l, VK_SHADER_STAGE_COMPUTE_BIT, 0, bytes, args);
    vkCmdDispatch(cmd, x, y, 1);
    VkMemoryBarrier b = { VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_HOST_READ_BIT };
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &b, 0, NULL, 0, NULL);
}

static int render(char **a)
{
    int scene = atoi(a[0]), w = atoi(a[1]), h = atoi(a[2]), n = atoi(a[3]);
    FILE *f = fopen(a[4], "wb");
    if (!f) die("Can't write the film");
    setup();
    buf b = buffer((VkDeviceSize)w * (VkDeviceSize)h * 4, true);
    job j = compute(scene_spv, sizeof scene_spv, &b, 1);
    for (int i = 0; i < n; i++) {
        struct { int w, h, s; float t; } p = { w, h, scene, (float)i / 120.0f };
        begin(), go(&j, &p, sizeof p, ((uint32_t)w + 7) / 8, ((uint32_t)h + 7) / 8), finish();
        fwrite(b.at, 4, (size_t)w * (size_t)h, f);
    }
    return fclose(f);
}

static float halton(int i, int base)
{
    float f = 1, r = 0;
    for (; i; i /= base) f /= (float)base, r += f * (float)(i % base);
    return r - 0.5f;
}

/* Writes films for the upscaler: per frame the small picture, its motion and depth, then the perfect picture at twice the size.
 * With a small W and H each film is a random cut-out of a 1280x720 picture. */
static int train(char **a)
{
    int first = atoi(a[0]), films = atoi(a[1]), frames = atoi(a[2]), w = atoi(a[3]), h = atoi(a[4]);
    FILE *f = fopen(a[5], "wb");
    if (!f) die("Can't write the films");
    setup();
    buf b = buffer((VkDeviceSize)w * (VkDeviceSize)h * 16, true);
    job j = compute(train_spv, sizeof train_spv, &b, 1);
    for (int n = first; n < first + films; n++) {
        srand((unsigned)n * 7919u + 1u);
        int x = w < 1280 ? rand() % (1280 - w) : 0, y = h < 720 ? rand() % (720 - h) : 0;
        for (int i = 0; i < frames; i++) {
            struct { int w, h, x, y, vw, vh; float jx, jy, t, before, seed; int samples; } p =
                { w, h, x, y, 1280, 720, halton(i % 16 + 1, 2), halton(i % 16 + 1, 3), (float)i / 60.0f, (float)(i ? i - 1 : 0) / 60.0f, (float)n * 0.6180f + 0.1f, 1 };
            begin(), go(&j, &p, sizeof p, ((uint32_t)w + 7) / 8, ((uint32_t)h + 7) / 8), finish();
            fwrite(b.at, 4, (size_t)w * (size_t)h * 3, f);
            p.w *= 2, p.h *= 2, p.x *= 2, p.y *= 2, p.vw *= 2, p.vh *= 2, p.samples = 4;
            begin(), go(&j, &p, sizeof p, ((uint32_t)w + 3) / 4, ((uint32_t)h + 3) / 4), finish();
            fwrite(b.at, 4, (size_t)w * (size_t)h * 4, f);
        }
    }
    return fclose(f);
}

static int test(int c, char **a)
{
    uint32_t w = (uint32_t)atoi(a[1]), h = (uint32_t)atoi(a[2]);
    int n = atoi(a[3]), mode = atoi(a[4]);
    size_t size = (size_t)w * h * 4;
    FILE *f = fopen(a[0], "rb"), *o = c > 5 ? fopen(a[5], "wb") : NULL;
    if (!f) die("Can't read the film");
    setup();
    fg g;
    fg_vk vk;
    if (!fg_load(&vk, dev, vkGetDeviceProcAddr) || !fg_create(&g, dev, &vk, &mem, w, h, VK_FORMAT_R8G8B8A8_UNORM)) die("The frame generator did not start");
    buf up = buffer(size, true), down = buffer(size, true);
    unsigned char *truth = malloc(size), *out = malloc(size), *prev = malloc(size);
    double total = 0, worst = 0, spent = 0, fastest = 1e9;
    int counted = 0;
    float *errors = malloc(sizeof(float) * (w / 16) * (h / 16));
    begin(), fg_begin(&g, cmd), finish();
    uint32_t seen = 0;
    for (int i = 0; i + 1 < n; i += 2) {
        if (i && fread(truth, 1, size, f) != size) break;
        if (fread(up.at, 1, size, f) != size) break;
        int at = (int)(seen & 1);
        begin();
        VkBufferImageCopy r = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { w, h, 1 } };
        vkCmdCopyBufferToImage(cmd, up.b, g.color[at].image, VK_IMAGE_LAYOUT_GENERAL, 1, &r);
        vkCmdResetQueryPool(cmd, times, 0, 2);
        vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, times, 0);
        if (mode >= 0) fg_record(&g, cmd, at, seen, mode);
        vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, times, 1);
        vkCmdCopyImageToBuffer(cmd, g.result.image, VK_IMAGE_LAYOUT_GENERAL, down.b, 1, &r);
        finish();
        uint64_t t[2];
        vkGetQueryPoolResults(dev, times, 0, 2, sizeof t, t, 8, VK_QUERY_RESULT_64_BIT);
        if (seen++) {
            const unsigned char *made = down.at;
            const unsigned char *next = up.at;
            for (size_t k = 0; k < size; k++) {
                double v;
                if (mode == -1) v = prev[k];                            /* no frame generation: the old frame stays */
                else if (mode == -2) v = (prev[k] + next[k]) / 2.0;     /* a plain fade */
                else {
                    v = made[k];
                }
                out[k] = (unsigned char)(v < 0 ? 0 : v > 255 ? 255 : v + 0.5);
            }
            if (o) fwrite(out, 1, size, o);
            if (seen > 3) {        /* give it a moment to warm up */
                double sum = 0;
                uint32_t bw = w / 16, bh = h / 16;
                for (uint32_t by = 0; by < bh; by++)
                    for (uint32_t bx = 0; bx < bw; bx++) {
                        double e = 0;
                        for (uint32_t y = by * 16; y < by * 16 + 16; y++)
                            for (uint32_t x = bx * 16; x < bx * 16 + 16; x++)
                                for (int k = 0; k < 3; k++) {
                                    double d = (double)out[(y * w + x) * 4 + (uint32_t)k] - truth[(y * w + x) * 4 + (uint32_t)k];
                                    e += d * d;
                                }
                        errors[by * bw + bx] = (float)(e / 768);
                        sum += e / 768;
                    }
                /* the worst twentieth of the picture is what the eye notices */
                uint32_t all = bw * bh, some = all / 20;
                double bad = 0;
                for (uint32_t k = 0; k < some; k++) {
                    uint32_t top = k;
                    for (uint32_t q = k + 1; q < all; q++) if (errors[q] > errors[top]) top = q;
                    float s = errors[k]; errors[k] = errors[top], errors[top] = s;
                    bad += errors[k];
                }
                total += 10 * log10(65025 / (sum / all + 1e-9)), worst += 10 * log10(65025 / (bad / some + 1e-9));
                double ms = (double)(t[1] - t[0]) * tick * 1e-6;
                spent += ms;
                if (ms < fastest) fastest = ms;
                counted++;
            }
        }
        memcpy(prev, up.at, size);
    }
    if (!counted) die("The film is too short");
    printf("{\"mode\": %d, \"frames\": %d, \"psnr\": %.2f, \"worst\": %.2f, \"ms\": %.3f, \"ms_best\": %.3f}\n", mode, counted, total / counted, worst / counted, spent / counted, fastest);
    if (o) fclose(o);
    return 0;
}

/* Shows the generator the same picture four times in each screen format; what comes out must be the same bits. */
static int formats(void)
{
    const uint32_t w = 320, h = 240;
    const struct { VkFormat f; int size; const char *name; } all[] = { { VK_FORMAT_R8G8B8A8_UNORM, 4, "RGBA8" }, { VK_FORMAT_B8G8R8A8_UNORM, 4, "BGRA8" },
        { VK_FORMAT_A2R10G10B10_UNORM_PACK32, 4, "A2RGB10" }, { VK_FORMAT_A2B10G10R10_UNORM_PACK32, 4, "A2BGR10" }, { VK_FORMAT_R16G16B16A16_SFLOAT, 8, "RGBA16F" } };
    int bad = 0;
    setup();
    fg_vk vk;
    if (!fg_load(&vk, dev, vkGetDeviceProcAddr)) die("The frame generator did not start");
    for (size_t n = 0; n < sizeof all / sizeof *all; n++) {
        fg g;
        size_t size = (size_t)w * h * (size_t)all[n].size;
        if (!fg_create(&g, dev, &vk, &mem, w, h, all[n].f)) die("The frame generator did not start");
        buf up = buffer(size, true), down = buffer(size, true);
        srand(7);
        for (size_t i = 0; i < size / 2; i++)       /* half floats between 0.5 and 2, otherwise any bits */
            ((uint16_t *)up.at)[i] = (uint16_t)(all[n].size == 8 ? 0x3800 + rand() % 0x800 : rand());
        for (int i = 0; i < 4; i++) {
            VkBufferImageCopy r = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { w, h, 1 } };
            begin();
            if (!i) fg_begin(&g, cmd);
            vkCmdCopyBufferToImage(cmd, up.b, g.color[i & 1].image, VK_IMAGE_LAYOUT_GENERAL, 1, &r);
            fg_record(&g, cmd, i & 1, (uint32_t)i, 1);
            vkCmdCopyImageToBuffer(cmd, g.result.image, VK_IMAGE_LAYOUT_GENERAL, down.b, 1, &r);
            finish();
        }
        bool same = !memcmp(up.at, down.at, size);
        printf("%s %s\n", all[n].name, same ? "same" : "DIFFERENT");
        bad += !same;
        fg_destroy(&g);
    }
    return bad;
}

#include "wall.h"

static int stress(int seconds)
{
    setup();
    const uint32_t count = 1u << 22;
    buf b[2] = { buffer((VkDeviceSize)count * 4, false), buffer(8, true) };
    job j = compute(stress_spv, sizeof stress_spv, b, 2);
    uint32_t *seen = b[1].at, rounds = 256, seed = 1;
    seen[0] = seen[1] = 0;
    double start = now(), told = start;
    signal(SIGTERM, quit), signal(SIGINT, quit);
    while (!stop && now() - start < seconds) {
        double t = now();
        struct { uint32_t n, r, c, s; } work = { count, rounds, 0, seed++ }, check = { count, 0, 1, 0 };
        begin(), go(&j, &work, sizeof work, count / 64, 1), go(&j, &check, sizeof check, count / 64, 1), finish();
        t = now() - t;
        /* short bursts, so that the desktop stays usable */
        if (t < 0.006 && rounds < 1u << 16) rounds += rounds / 4;
        if (t > 0.010 && rounds > 64) rounds -= rounds / 4;
        if (now() - told >= 1) {
            told = now();
            printf("{\"seconds\": %.0f, \"checked\": %u, \"wrong\": %u}\n", told - start, seen[1], seen[0]);
            fflush(stdout);
        }
    }
    printf("{\"seconds\": %.0f, \"checked\": %u, \"wrong\": %u, \"finished\": true}\n", now() - start, seen[1], seen[0]);
    return seen[0] ? 2 : 0;
}

int main(int c, char **v)
{
    if (c == 7 && !strcmp(v[1], "render")) return render(v + 2);
    if (c == 8 && !strcmp(v[1], "train")) return train(v + 2);
    if (c >= 7 && !strcmp(v[1], "test")) return test(c - 2, v + 2);
    if (c >= 2 && !strcmp(v[1], "boost")) return boost(1, c == 2);
    if (c == 2 && !strcmp(v[1], "formats")) return formats();
    if (c == 3 && !strcmp(v[1], "stress")) return stress(atoi(v[2]));
    fprintf(stderr, "usage: fgh-lab render SCENE W H COUNT FILE | test FILE W H COUNT MODE [OUT] | stress SECONDS\n");
    return 1;
}
