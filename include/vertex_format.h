#ifndef VERTEX_FORMAT_H
#define VERTEX_FORMAT_H

#include <vulkan/vulkan.h>
#include <stddef.h>
#include <stdint.h>
#include <math.h>
#include "material_ids.h"

// Vértice unificado compacto (32 B exactos en GPU) para StreetVulkan:
// - pos:      float32x3  (12 B, loc 0) — precisión total
// - norm:     snorm8x4   ( 4 B, loc 1) — XYZ normalizado en [-1, 1] + n_pad=0
// - uv:       unorm16x2  ( 4 B, loc 2) — UVs en [0, 1]
// - color:    unorm8x4   ( 4 B, loc 3) — RGBA real (COLOR_0 estándar glTF 2.0)
// - emission: float32    ( 4 B, loc 4) — brillo emisivo sin pérdida ni escala
// - matId:    uint8      ( 1 B, loc 5) — enum semántico MatId + 3 B pad explícito
typedef struct {
    float x, y, z;            // offset  0, loc 0: Posición en metros
    int8_t nx, ny, nz, n_pad; // offset 12, loc 1: Normal unitaria cuantizada (snorm8x4)
    uint16_t u, v;            // offset 16, loc 2: Coordenadas UV (unorm16x2)
    uint8_t r, g, b, a;       // offset 20, loc 3: Color RGBA real (unorm8x4)
    float emission;           // offset 24, loc 4: Brillo emisivo (0.0 = mate, >0.0 = emisivo)
    uint8_t matId;            // offset 28, loc 5: Enum semántico MatId
    uint8_t pad[3];           // offset 29: Padding explícito a 32 B
} Vertex;

_Static_assert(sizeof(Vertex) == 32, "Vertex must be exactly 32 bytes");
_Static_assert(offsetof(Vertex, x) == 0, "Vertex.x offset must be 0");
_Static_assert(offsetof(Vertex, nx) == 12, "Vertex.nx offset must be 12");
_Static_assert(offsetof(Vertex, u) == 16, "Vertex.u offset must be 16");
_Static_assert(offsetof(Vertex, r) == 20, "Vertex.r offset must be 20");
_Static_assert(offsetof(Vertex, emission) == 24, "Vertex.emission offset must be 24");
_Static_assert(offsetof(Vertex, matId) == 28, "Vertex.matId offset must be 28");

static inline int8_t vertex_pack_snorm8(float val) {
    if (!isfinite(val)) return 0;
    if (val > 1.0f) val = 1.0f;
    if (val < -1.0f) val = -1.0f;
    long q = lrintf(val * 127.0f);
    if (q > 127) q = 127;
    if (q < -127) q = -127;
    return (int8_t)q;
}

static inline uint16_t vertex_pack_unorm16(float val) {
    if (!isfinite(val)) return 0;
    if (val > 1.0f) val = 1.0f;
    if (val < 0.0f) val = 0.0f;
    long q = lrintf(val * 65535.0f);
    if (q > 65535) q = 65535;
    if (q < 0) q = 0;
    return (uint16_t)q;
}

static inline uint8_t vertex_pack_unorm8(float val) {
    if (!isfinite(val)) return 0;
    if (val > 1.0f) val = 1.0f;
    if (val < 0.0f) val = 0.0f;
    long q = lrintf(val * 255.0f);
    if (q > 255) q = 255;
    if (q < 0) q = 0;
    return (uint8_t)q;
}

static inline void vertex_set_normal(Vertex *vt, float nx, float ny, float nz) {
    float len = sqrtf(nx * nx + ny * ny + nz * nz);
    if (isfinite(len) && len > 1e-6f) {
        nx /= len;
        ny /= len;
        nz /= len;
    } else {
        nx = 0.0f;
        ny = 1.0f;
        nz = 0.0f;
    }
    vt->nx = vertex_pack_snorm8(nx);
    vt->ny = vertex_pack_snorm8(ny);
    vt->nz = vertex_pack_snorm8(nz);
    vt->n_pad = 0;
}

static inline void vertex_set_uv(Vertex *vt, float u, float v) {
    vt->u = vertex_pack_unorm16(u);
    vt->v = vertex_pack_unorm16(v);
}

static inline void vertex_set_color(Vertex *vt, float r, float g, float b, float a) {
    vt->r = vertex_pack_unorm8(r);
    vt->g = vertex_pack_unorm8(g);
    vt->b = vertex_pack_unorm8(b);
    vt->a = vertex_pack_unorm8(a);
}

static inline Vertex vertex_make(float x, float y, float z,
                                 float nx, float ny, float nz,
                                 float u, float v,
                                 float r, float g, float b, float a,
                                 float emission, uint8_t matId) {
    Vertex vt = {0};
    vt.x = x;
    vt.y = y;
    vt.z = z;
    vertex_set_normal(&vt, nx, ny, nz);
    vertex_set_uv(&vt, u, v);
    vertex_set_color(&vt, r, g, b, a);
    vt.emission = emission;
    vt.matId = matId;
    return vt;
}

static inline VkVertexInputBindingDescription vertex_get_binding_description(void) {
    VkVertexInputBindingDescription bindingDescription = {0};
    bindingDescription.binding = 0;
    bindingDescription.stride = sizeof(Vertex);
    bindingDescription.inputRate = VK_VERTEX_INPUT_RATE_VERTEX;
    return bindingDescription;
}

static inline void vertex_get_attribute_descriptions(VkVertexInputAttributeDescription attrs[6]) {
    // 0: inPosition (vec3)
    attrs[0].binding = 0;
    attrs[0].location = 0;
    attrs[0].format = VK_FORMAT_R32G32B32_SFLOAT;
    attrs[0].offset = offsetof(Vertex, x);

    // 1: inNormal (snorm8x4 -> vec3 in shader)
    attrs[1].binding = 0;
    attrs[1].location = 1;
    attrs[1].format = VK_FORMAT_R8G8B8A8_SNORM;
    attrs[1].offset = offsetof(Vertex, nx);

    // 2: inTexCoord (unorm16x2 -> vec2 in shader)
    attrs[2].binding = 0;
    attrs[2].location = 2;
    attrs[2].format = VK_FORMAT_R16G16_UNORM;
    attrs[2].offset = offsetof(Vertex, u);

    // 3: inColor (unorm8x4 -> vec4 in shader)
    attrs[3].binding = 0;
    attrs[3].location = 3;
    attrs[3].format = VK_FORMAT_R8G8B8A8_UNORM;
    attrs[3].offset = offsetof(Vertex, r);

    // 4: inEmission (float)
    attrs[4].binding = 0;
    attrs[4].location = 4;
    attrs[4].format = VK_FORMAT_R32_SFLOAT;
    attrs[4].offset = offsetof(Vertex, emission);

    // 5: inMatId (uint8 -> uint in shader)
    attrs[5].binding = 0;
    attrs[5].location = 5;
    attrs[5].format = VK_FORMAT_R8_UINT;
    attrs[5].offset = offsetof(Vertex, matId);
}

#endif // VERTEX_FORMAT_H
