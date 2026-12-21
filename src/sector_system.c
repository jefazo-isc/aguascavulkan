/* sector_system.c - Implementación del Gestor de Macro-Sectores Modulares (<99MB)
 * StreetVulkan Engine
 *
 * Lee macro-sectores glTF 2.0 (.glb) con KHR_mesh_quantization mediante cgltf.h
 * (única fuente de verdad para chunks, AABBs, vértices de 28B SOA en disco -> 32B GPU
 * e índices relativos uint16/uint32 por primitiva). No soporta formato legacy v1.
 */
#include "sector_system.h"
#include "vulkan_types.h"
#include "vulkan_swapchain.h"
#include "cgltf.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <limits.h>

/* Helper para parsing JSON mínimo y robusto sin dependencias */
static char* read_entire_file(const char *path, long *outSize) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long fsize = ftell(f);
    if (fsize < 0 || fseek(f, 0, SEEK_SET) != 0) { fclose(f); return NULL; }
    char *buf = (char*)malloc((size_t)fsize + 1);
    if (!buf) { fclose(f); return NULL; }
    size_t nread = fread(buf, 1, (size_t)fsize, f);
    fclose(f);
    if (nread != (size_t)fsize) {
        free(buf);
        return NULL;
    }
    buf[fsize] = '\0';
    if (outSize) *outSize = fsize;
    return buf;
}

static void parse_sector_filepath(MacroSector *sec, const char *secObj, const char *secEnd) {
    const char *fPtr = strstr(secObj, "\"file\"");
    if (!fPtr || fPtr >= secEnd) return;
    fPtr = strchr(fPtr, ':');
    if (!fPtr || fPtr >= secEnd) return;
    const char *startQ = strchr(fPtr, '\"');
    if (!startQ || startQ >= secEnd) return;
    const char *endQ = strchr(startQ + 1, '\"');
    if (!endQ || endQ >= secEnd) return;

    size_t flen = (size_t)(endQ - (startQ + 1));
    if (flen < sizeof(sec->filepath) - 1) {
        memcpy(sec->filepath, startQ + 1, flen);
        sec->filepath[flen] = '\0';
    }
}

static void parse_sector_entry(MacroSector *sec, const char *secObj, const char *secEnd) {
    memset(sec, 0, sizeof(MacroSector));

    sec->mx = chunk_parse_int_field(secObj, secEnd, "mx");
    sec->mz = chunk_parse_int_field(secObj, secEnd, "mz");
    sec->vertexCount = (uint32_t)chunk_parse_int_field(secObj, secEnd, "vert_count");
    sec->sizeMb = chunk_parse_float_field(secObj, secEnd, "size_mb");

    parse_sector_filepath(sec, secObj, secEnd);

    /* Sector AABB (chunks[] se lee directamente desde las primitivas del .glb) */
    const char *aabbPtr = strstr(secObj, "\"aabb\"");
    if (aabbPtr && aabbPtr < secEnd) {
        const char *aabbEnd = strchr(aabbPtr, '}');
        if (!aabbEnd || aabbEnd > secEnd) aabbEnd = secEnd;
        sec->aabb.min_x = chunk_parse_float_field(aabbPtr, aabbEnd, "min_x");
        sec->aabb.min_y = chunk_parse_float_field(aabbPtr, aabbEnd, "min_y");
        sec->aabb.min_z = chunk_parse_float_field(aabbPtr, aabbEnd, "min_z");
        sec->aabb.max_x = chunk_parse_float_field(aabbPtr, aabbEnd, "max_x");
        sec->aabb.max_y = chunk_parse_float_field(aabbPtr, aabbEnd, "max_y");
        sec->aabb.max_z = chunk_parse_float_field(aabbPtr, aabbEnd, "max_z");
    }
}

static int ensure_sync_init(SectorSystem *ss) {
    if (!ss) return 0;
    if (ss->syncInitialized) return 1;
    if (pthread_mutex_init(&ss->mutex, NULL) != 0) return 0;
    if (pthread_cond_init(&ss->cond, NULL) != 0) {
        pthread_mutex_destroy(&ss->mutex);
        return 0;
    }
    ss->syncInitialized = 1;
    return 1;
}

static float parse_manifest_float(const char *json, const char *key, float fallback) {
    const char *p = strstr(json, key);
    if (!p) return fallback;
    p = strchr(p, ':');
    return p ? (float)atof(p + 1) : fallback;
}

static int sector_file_exists(const char *filepath) {
    if (!filepath || filepath[0] == '\0') return 0;
    FILE *probe = fopen(filepath, "rb");
    if (!probe) return 0;
    fclose(probe);
    return 1;
}

int sector_system_init(SectorSystem *ss, const char *manifestPath) {
    if (!ss || !manifestPath) return 0;
    memset(ss, 0, sizeof(SectorSystem));

    long jsonLen = 0;
    char *json = read_entire_file(manifestPath, &jsonLen);
    if (!json) {
        printf("[SectorSystem] Manifiesto no encontrado: %s (utilizando fallback monolítico)\n", manifestPath);
        return 0;
    }

    ss->macroSize = parse_manifest_float(json, "\"macro_size\"", 1024.0f);
    if (ss->macroSize < 100.0f) ss->macroSize = 1024.0f;
    ss->chunkSize = parse_manifest_float(json, "\"chunk_size\"", 128.0f);
    if (ss->chunkSize < 10.0f) ss->chunkSize = 128.0f;

    const char *p = strstr(json, "\"sectors\"");
    p = p ? strchr(p, '[') : NULL;
    if (!p) { free(json); return 0; }

    const char *cursor = p + 1;
    int sCount = 0;
    int missing = 0;

    while (sCount < MAX_MACRO_SECTORS) {
        const char *secObj = strstr(cursor, "\"mx\"");
        if (!secObj) break;

        const char *nextSec = strstr(secObj + 4, "\"mx\"");
        const char *secEnd = nextSec ? nextSec : strchr(secObj, ']');
        if (!secEnd) secEnd = secObj + strlen(secObj);

        MacroSector *sec = &ss->sectors[sCount];
        parse_sector_entry(sec, secObj, secEnd);

        if (sec->vertexCount > 0 && sector_file_exists(sec->filepath)) {
            sCount++;
        } else if (sec->vertexCount > 0 && sec->filepath[0] != '\0') {
            missing++;
        }
        cursor = secEnd;
    }

    ss->sectorCount = sCount;
    free(json);

    if (!ensure_sync_init(ss)) {
        ss->sectorCount = 0;
        return 0;
    }

    printf("[SectorSystem] Manifiesto ligero cargado: %d macro-sectores (%.0fm, chunks %.0fm)\n",
           ss->sectorCount, ss->macroSize, ss->chunkSize);
    if (missing > 0) {
        printf("[SectorSystem] %d sectores del manifiesto no están en disco y se omiten\n", missing);
    }
    return 1;
}

/* -------------------------------------------------------------------------
 * Parser glTF 2.0 + KHR_mesh_quantization (sin compatibilidad legacy v1)
 * ---------------------------------------------------------------------- */

typedef struct {
    const cgltf_accessor *pos;
    const cgltf_accessor *norm;
    const cgltf_accessor *uv;
    const cgltf_accessor *col;
    const cgltf_accessor *em;
    const cgltf_accessor *mat;
    const cgltf_accessor *indices;
    int cx;
    int cz;
} SectorPrimDesc;

void sector_system_free_staged(SectorStagedData *staged) {
    if (!staged) return;
    free(staged->vertices);
    free(staged->indices);
    free(staged);
}

static int has_required_extension(const cgltf_data *data, const char *extName) {
    for (cgltf_size i = 0; i < data->extensions_required_count; i++) {
        if (data->extensions_required[i] &&
            strcmp(data->extensions_required[i], extName) == 0) {
            return 1;
        }
    }
    return 0;
}

static int accessor_range_valid(const cgltf_accessor *acc, size_t elemBytes) {
    if (!acc || acc->is_sparse || !acc->buffer_view || acc->count == 0) return 0;
    const uint8_t *bvData = cgltf_buffer_view_data(acc->buffer_view);
    if (!bvData) return 0;
    if (acc->offset > acc->buffer_view->size) return 0;
    size_t stride = acc->stride ? acc->stride : elemBytes;
    if (stride < elemBytes) return 0;
    if ((acc->count - 1) > (SIZE_MAX - elemBytes) / stride) return 0;
    size_t needed = (size_t)(acc->count - 1) * stride + elemBytes;
    return needed <= (acc->buffer_view->size - acc->offset);
}

static int parse_prim_extras_coords(const cgltf_primitive *prim, int *outCx, int *outCz) {
    *outCx = 0;
    *outCz = 0;
    if (!prim->extras.data || prim->extras.data[0] == '\0') return 0;
    const char *json = prim->extras.data;
    const char *end = json + strlen(json);
    if (!strstr(json, "\"cx\"") || !strstr(json, "\"cz\"")) return 0;
    *outCx = chunk_parse_int_field(json, end, "cx");
    *outCz = chunk_parse_int_field(json, end, "cz");
    return 1;
}

/* Especificación de formato y tamaño de un atributo glTF v2 cuantizado. */
typedef struct {
    const cgltf_accessor *acc;
    cgltf_type type;
    cgltf_component_type compType;
    int normalized;
    size_t elemBytes;
    const char *formatErr;
} SectorAttrSpec;

/* Asocia los accessors estándar y custom de una primitiva glTF v2. */
static void bind_sector_prim_attributes(const cgltf_primitive *prim, SectorPrimDesc *out) {
    memset(out, 0, sizeof(*out));
    for (cgltf_size a = 0; a < prim->attributes_count; a++) {
        const cgltf_attribute *attr = &prim->attributes[a];
        if (attr->type == cgltf_attribute_type_position) out->pos = attr->data;
        else if (attr->type == cgltf_attribute_type_normal) out->norm = attr->data;
        else if (attr->type == cgltf_attribute_type_texcoord && attr->index == 0) out->uv = attr->data;
        else if (attr->type == cgltf_attribute_type_color && attr->index == 0) out->col = attr->data;
        else if (attr->type == cgltf_attribute_type_custom && attr->name) {
            if (strcmp(attr->name, "_EMISSION") == 0) out->em = attr->data;
            else if (strcmp(attr->name, "_MAT_ID") == 0) out->mat = attr->data;
        }
    }
    out->indices = prim->indices;
}

/* Verifica presencia y conteo consistente de los atributos requeridos. */
static int validate_sector_prim_counts(const SectorPrimDesc *out, const char *filepath, size_t primIdx) {
    const cgltf_accessor *required[7] = {
        out->pos, out->norm, out->uv, out->col, out->em, out->mat, out->indices
    };
    for (size_t i = 0; i < 7; i++) {
        if (!required[i]) {
            fprintf(stderr,
                    "[SectorSystem] Error: formato GLB legacy/incompleto en %s (prim %zu). "
                    "Se requiere POSITION, NORMAL, TEXCOORD_0, COLOR_0, _EMISSION, _MAT_ID e indices.\n",
                    filepath, primIdx);
            return 0;
        }
    }

    cgltf_size vcount = out->pos->count;
    if (vcount == 0) {
        fprintf(stderr, "[SectorSystem] Error: conteos de atributos inconsistentes en %s (prim %zu)\n",
                filepath, primIdx);
        return 0;
    }
    for (size_t i = 1; i < 6; i++) {
        if (required[i]->count != vcount) {
            fprintf(stderr, "[SectorSystem] Error: conteos de atributos inconsistentes en %s (prim %zu)\n",
                    filepath, primIdx);
            return 0;
        }
    }
    return 1;
}

/* Valida tipos, normalización y límites de bufferView para atributos de vértice. */
static int validate_sector_vertex_specs(const SectorPrimDesc *out, const char *filepath, size_t primIdx) {
    const SectorAttrSpec specs[6] = {
        { out->pos,  cgltf_type_vec3,   cgltf_component_type_r_32f, 0, 12,
          "POSITION inválida, normalizada o sin min/max" },
        { out->norm, cgltf_type_vec3,   cgltf_component_type_r_8,   1,  3,
          "NORMAL debe ser VEC3 BYTE normalized (v2)" },
        { out->uv,   cgltf_type_vec2,   cgltf_component_type_r_16u, 1,  4,
          "TEXCOORD_0 debe ser VEC2 UNSIGNED_SHORT normalized (v2)" },
        { out->col,  cgltf_type_vec4,   cgltf_component_type_r_8u,  1,  4,
          "COLOR_0 debe ser VEC4 UNSIGNED_BYTE normalized (v2)" },
        { out->em,   cgltf_type_scalar, cgltf_component_type_r_32f, 0,  4,
          "_EMISSION debe ser SCALAR FLOAT sin normalizar" },
        { out->mat,  cgltf_type_scalar, cgltf_component_type_r_8u,  0,  1,
          "_MAT_ID debe ser SCALAR UNSIGNED_BYTE entero" }
    };

    for (size_t i = 0; i < 6; i++) {
        const SectorAttrSpec *s = &specs[i];
        int isNorm = s->acc->normalized ? 1 : 0;
        if (s->acc->type != s->type || s->acc->component_type != s->compType || isNorm != s->normalized) {
            fprintf(stderr, "[SectorSystem] Error: %s en %s (prim %zu)\n", s->formatErr, filepath, primIdx);
            return 0;
        }
        if (!accessor_range_valid(s->acc, s->elemBytes)) {
            fprintf(stderr, "[SectorSystem] Error: bufferView truncado o fuera de rango en %s (prim %zu)\n",
                    filepath, primIdx);
            return 0;
        }
    }

    if (!out->pos->has_min || !out->pos->has_max) {
        fprintf(stderr, "[SectorSystem] Error: POSITION inválida, normalizada o sin min/max en %s (prim %zu)\n",
                filepath, primIdx);
        return 0;
    }
    return 1;
}

/* Valida que el accessor de índices sea triangular uint16/uint32 y esté en rango. */
static int validate_sector_prim_indices(const cgltf_accessor *indices, const char *filepath, size_t primIdx) {
    int isU16 = (indices->component_type == cgltf_component_type_r_16u);
    int isU32 = (indices->component_type == cgltf_component_type_r_32u);
    if (indices->type != cgltf_type_scalar || indices->count == 0 || indices->normalized || (!isU16 && !isU32)) {
        fprintf(stderr, "[SectorSystem] Error: indices inválidos (se requiere uint16/uint32 sin normalizar) en %s (prim %zu)\n",
                filepath, primIdx);
        return 0;
    }
    if ((indices->count % 3) != 0) {
        fprintf(stderr, "[SectorSystem] Error: indices no múltiplo de 3 en %s (prim %zu)\n",
                filepath, primIdx);
        return 0;
    }
    size_t idxElemSize = isU16 ? 2 : 4;
    if (!accessor_range_valid(indices, idxElemSize)) {
        fprintf(stderr, "[SectorSystem] Error: bufferView truncado o fuera de rango en %s (prim %zu)\n",
                filepath, primIdx);
        return 0;
    }
    return 1;
}

/* Comprueba que el AABB declarado en POSITION sea finito y no invertido. */
static int validate_sector_prim_aabb(const cgltf_accessor *pos, const char *filepath, size_t primIdx) {
    for (int axis = 0; axis < 3; axis++) {
        if (!isfinite(pos->min[axis]) || !isfinite(pos->max[axis]) || pos->min[axis] > pos->max[axis]) {
            fprintf(stderr, "[SectorSystem] Error: AABB inválido en POSITION en %s (prim %zu)\n",
                    filepath, primIdx);
            return 0;
        }
    }
    return 1;
}

/* Extrae y valida el descriptor completo de una primitiva triangular v2. */
static int extract_sector_prim_desc(const cgltf_primitive *prim, const char *filepath,
                                    size_t primIdx, SectorPrimDesc *out) {
    bind_sector_prim_attributes(prim, out);
    if (!validate_sector_prim_counts(out, filepath, primIdx)) return 0;
    if (!validate_sector_vertex_specs(out, filepath, primIdx)) return 0;
    if (!validate_sector_prim_indices(out->indices, filepath, primIdx)) return 0;
    if (!validate_sector_prim_aabb(out->pos, filepath, primIdx)) return 0;

    (void)parse_prim_extras_coords(prim, &out->cx, &out->cz);
    return 1;
}

static int decode_prim_vertices(const SectorPrimDesc *desc, Vertex *dst,
                                const char *filepath, size_t primIdx) {
    cgltf_size vcount = desc->pos->count;
    const uint8_t *posBase  = cgltf_buffer_view_data(desc->pos->buffer_view)  + desc->pos->offset;
    const uint8_t *normBase = cgltf_buffer_view_data(desc->norm->buffer_view) + desc->norm->offset;
    const uint8_t *uvBase   = cgltf_buffer_view_data(desc->uv->buffer_view)   + desc->uv->offset;
    const uint8_t *colBase  = cgltf_buffer_view_data(desc->col->buffer_view)  + desc->col->offset;
    const uint8_t *emBase   = cgltf_buffer_view_data(desc->em->buffer_view)   + desc->em->offset;
    const uint8_t *matBase  = cgltf_buffer_view_data(desc->mat->buffer_view)  + desc->mat->offset;

    size_t posStride  = desc->pos->stride  ? desc->pos->stride  : 12;
    size_t normStride = desc->norm->stride ? desc->norm->stride : 3;
    size_t uvStride   = desc->uv->stride   ? desc->uv->stride   : 4;
    size_t colStride  = desc->col->stride  ? desc->col->stride  : 4;
    size_t emStride   = desc->em->stride   ? desc->em->stride   : 4;
    size_t matStride  = desc->mat->stride  ? desc->mat->stride  : 1;

    for (cgltf_size i = 0; i < vcount; i++) {
        float pos[3];
        memcpy(pos, posBase + i * posStride, 12);
        if (!isfinite(pos[0]) || !isfinite(pos[1]) || !isfinite(pos[2])) {
            fprintf(stderr, "[SectorSystem] Error: POSITION no finita en %s (prim %zu, vert %zu)\n",
                    filepath, primIdx, (size_t)i);
            return 0;
        }
        int8_t nrm[3];
        memcpy(nrm, normBase + i * normStride, 3);
        uint16_t uv[2];
        memcpy(uv, uvBase + i * uvStride, 4);
        uint8_t col[4];
        memcpy(col, colBase + i * colStride, 4);
        float em;
        memcpy(&em, emBase + i * emStride, 4);
        if (!isfinite(em)) {
            fprintf(stderr, "[SectorSystem] Error: _EMISSION no finita en %s (prim %zu, vert %zu)\n",
                    filepath, primIdx, (size_t)i);
            return 0;
        }
        uint8_t matId = matBase[i * matStride];
        if (matId >= MAT_ID_COUNT) {
            fprintf(stderr, "[SectorSystem] Error: _MAT_ID=%u fuera de rango en %s (prim %zu)\n",
                    (unsigned)matId, filepath, primIdx);
            return 0;
        }

        Vertex *v = &dst[i];
        v->x = pos[0];
        v->y = pos[1];
        v->z = pos[2];
        v->nx = nrm[0];
        v->ny = nrm[1];
        v->nz = nrm[2];
        v->n_pad = 0;
        v->u = uv[0];
        v->v = uv[1];
        v->r = col[0];
        v->g = col[1];
        v->b = col[2];
        v->a = col[3];
        v->emission = em;
        v->matId = matId;
        v->pad[0] = 0;
        v->pad[1] = 0;
        v->pad[2] = 0;
    }
    return 1;
}

static int decode_prim_indices(const SectorPrimDesc *desc, uint8_t *dstBytes,
                               const char *filepath, size_t primIdx) {
    const uint8_t *srcBase = cgltf_buffer_view_data(desc->indices->buffer_view) + desc->indices->offset;
    cgltf_size icount = desc->indices->count;
    cgltf_size vcount = desc->pos->count;

    if (desc->indices->component_type == cgltf_component_type_r_16u) {
        size_t stride = desc->indices->stride ? desc->indices->stride : 2;
        uint16_t *dst = (uint16_t *)dstBytes;
        for (cgltf_size i = 0; i < icount; i++) {
            uint16_t idx = 0;
            memcpy(&idx, srcBase + i * stride, 2);
            if ((cgltf_size)idx >= vcount) {
                fprintf(stderr, "[SectorSystem] Error: índice uint16 %u >= %zu en %s (prim %zu)\n",
                        (unsigned)idx, (size_t)vcount, filepath, primIdx);
                return 0;
            }
            dst[i] = idx;
        }
    } else {
        size_t stride = desc->indices->stride ? desc->indices->stride : 4;
        uint32_t *dst = (uint32_t *)dstBytes;
        for (cgltf_size i = 0; i < icount; i++) {
            uint32_t idx = 0;
            memcpy(&idx, srcBase + i * stride, 4);
            if ((cgltf_size)idx >= vcount) {
                fprintf(stderr, "[SectorSystem] Error: índice uint32 %u >= %zu en %s (prim %zu)\n",
                        idx, (size_t)vcount, filepath, primIdx);
                return 0;
            }
            dst[i] = idx;
        }
    }
    return 1;
}

static int collect_sector_primitives(const cgltf_data *data, const char *filepath,
                                     SectorPrimDesc descs[MAX_CHUNKS_PER_SECTOR],
                                     int *outPrimCount,
                                     size_t *outTotalVerts,
                                     size_t *outTotalIndices,
                                     size_t *outU16Bytes,
                                     size_t *outU32Bytes) {
    int pCount = 0;
    size_t totalVerts = 0;
    size_t totalIndices = 0;
    size_t u16Bytes = 0;
    size_t u32Bytes = 0;

    for (cgltf_size m = 0; m < data->meshes_count; m++) {
        const cgltf_mesh *mesh = &data->meshes[m];
        for (cgltf_size p = 0; p < mesh->primitives_count; p++) {
            const cgltf_primitive *prim = &mesh->primitives[p];
            if (prim->type != cgltf_primitive_type_triangles) continue;
            if (pCount >= MAX_CHUNKS_PER_SECTOR) {
                fprintf(stderr, "[SectorSystem] Error: %s excede MAX_CHUNKS_PER_SECTOR (%d)\n",
                        filepath, MAX_CHUNKS_PER_SECTOR);
                return 0;
            }
            if (!extract_sector_prim_desc(prim, filepath, (size_t)pCount, &descs[pCount])) {
                return 0;
            }
            const SectorPrimDesc *d = &descs[pCount];
            if (d->pos->count > (size_t)INT32_MAX - totalVerts) {
                fprintf(stderr, "[SectorSystem] Error: overflow de vertexOffset en %s\n", filepath);
                return 0;
            }
            if (d->indices->count > (size_t)UINT32_MAX - totalIndices) {
                fprintf(stderr, "[SectorSystem] Error: overflow de índices en %s\n", filepath);
                return 0;
            }
            totalVerts += d->pos->count;
            totalIndices += d->indices->count;
            if (d->indices->component_type == cgltf_component_type_r_16u) {
                if (d->indices->count > (SIZE_MAX - u16Bytes) / 2) return 0;
                u16Bytes += d->indices->count * 2;
            } else {
                if (d->indices->count > (SIZE_MAX - u32Bytes) / 4) return 0;
                u32Bytes += d->indices->count * 4;
            }
            pCount++;
        }
    }

    if (pCount == 0 || totalVerts == 0 || totalIndices == 0) {
        fprintf(stderr, "[SectorSystem] Error: sin primitivas triangulares válidas en %s\n", filepath);
        return 0;
    }

    *outPrimCount = pCount;
    *outTotalVerts = totalVerts;
    *outTotalIndices = totalIndices;
    *outU16Bytes = u16Bytes;
    *outU32Bytes = u32Bytes;
    return 1;
}

/* Parsea un GLB v2 y verifica que declare KHR_mesh_quantization. */
static cgltf_data* load_sector_glb_data(const char *filepath) {
    cgltf_options options = {0};
    cgltf_data *data = NULL;
    cgltf_result res = cgltf_parse_file(&options, filepath, &data);
    if (res != cgltf_result_success) {
        fprintf(stderr, "[SectorSystem] Error parseando GLB %s (cgltf=%d)\n", filepath, (int)res);
        return NULL;
    }

    if (!has_required_extension(data, "KHR_mesh_quantization")) {
        fprintf(stderr,
                "[SectorSystem] Error: GLB legacy/incompatible sin KHR_mesh_quantization: %s. "
                "Regenera los sectores con tools/generate_sector.py (formato unificado v2).\n",
                filepath);
        cgltf_free(data);
        return NULL;
    }

    res = cgltf_load_buffers(&options, data, filepath);
    if (res != cgltf_result_success) {
        fprintf(stderr, "[SectorSystem] Error cargando buffers GLB %s (cgltf=%d)\n", filepath, (int)res);
        cgltf_free(data);
        return NULL;
    }
    return data;
}

/* Reserva la estructura de staging CPU junto con arreglos de vértices e índices. */
static SectorStagedData* alloc_sector_staged(size_t totalVerts, size_t totalIndexBytes) {
    SectorStagedData *staged = (SectorStagedData *)calloc(1, sizeof(SectorStagedData));
    if (!staged) return NULL;
    staged->vertices = (Vertex *)malloc(totalVerts * sizeof(Vertex));
    staged->indices = (uint8_t *)calloc(1, totalIndexBytes > 0 ? totalIndexBytes : 1);
    if (!staged->vertices || !staged->indices) {
        sector_system_free_staged(staged);
        return NULL;
    }
    return staged;
}

/* Expande un AABB acumulado con los límites de un chunk recién decodificado. */
static void expand_sector_aabb(AABB *dst, const AABB *src, int isFirst) {
    if (isFirst) {
        *dst = *src;
        return;
    }
    if (src->min_x < dst->min_x) dst->min_x = src->min_x;
    if (src->min_y < dst->min_y) dst->min_y = src->min_y;
    if (src->min_z < dst->min_z) dst->min_z = src->min_z;
    if (src->max_x > dst->max_x) dst->max_x = src->max_x;
    if (src->max_y > dst->max_y) dst->max_y = src->max_y;
    if (src->max_z > dst->max_z) dst->max_z = src->max_z;
}

/* Decodifica vértices, índices (uint16 en offset 0 o uint32 alineado a 4B) y metadatos de un chunk. */
static int populate_staged_prim(SectorStagedData *staged, int idx, const SectorPrimDesc *d,
                                const char *filepath, size_t u32BaseByteOffset,
                                size_t *vertCursor, uint32_t *u16ElemCursor, uint32_t *u32ElemCursor) {
    if (!decode_prim_vertices(d, staged->vertices + *vertCursor, filepath, (size_t)idx)) {
        return 0;
    }

    Chunk *chk = &staged->chunks[idx];
    memset(chk, 0, sizeof(Chunk));
    chk->cx = d->cx;
    chk->cz = d->cz;
    chk->count = (uint32_t)d->indices->count;
    chk->vertexOffset = (int32_t)(*vertCursor);
    chk->aabb.min_x = (float)d->pos->min[0];
    chk->aabb.min_y = (float)d->pos->min[1];
    chk->aabb.min_z = (float)d->pos->min[2];
    chk->aabb.max_x = (float)d->pos->max[0];
    chk->aabb.max_y = (float)d->pos->max[1];
    chk->aabb.max_z = (float)d->pos->max[2];

    uint8_t *dstIdx = NULL;
    if (d->indices->component_type == cgltf_component_type_r_16u) {
        chk->indexIs32Bit = 0;
        chk->indexByteOffset = 0;
        chk->start = *u16ElemCursor;
        dstIdx = staged->indices + (size_t)(*u16ElemCursor) * 2;
        *u16ElemCursor += (uint32_t)d->indices->count;
    } else {
        chk->indexIs32Bit = 1;
        chk->indexByteOffset = (uint32_t)u32BaseByteOffset;
        chk->start = *u32ElemCursor;
        dstIdx = staged->indices + u32BaseByteOffset + (size_t)(*u32ElemCursor) * 4;
        *u32ElemCursor += (uint32_t)d->indices->count;
    }

    if (!decode_prim_indices(d, dstIdx, filepath, (size_t)idx)) {
        return 0;
    }
    expand_sector_aabb(&staged->aabb, &chk->aabb, idx == 0);
    *vertCursor += d->pos->count;
    return 1;
}

/* Lee un macro-sector GLB v2 completo a memoria staging de CPU. */
SectorStagedData* sector_system_read_glb(const char *filepath) {
    if (!filepath || filepath[0] == '\0') return NULL;

    cgltf_data *data = load_sector_glb_data(filepath);
    if (!data) return NULL;

    SectorPrimDesc descs[MAX_CHUNKS_PER_SECTOR];
    int pCount = 0;
    size_t totalVerts = 0, totalIndices = 0, u16Bytes = 0, u32Bytes = 0;
    if (!collect_sector_primitives(data, filepath, descs, &pCount,
                                   &totalVerts, &totalIndices, &u16Bytes, &u32Bytes)) {
        cgltf_free(data);
        return NULL;
    }

    /* Alineación a 4 bytes entre el bloque uint16 y el bloque uint32 para vkCmdBindIndexBuffer. */
    if (u16Bytes > SIZE_MAX - 3u) {
        cgltf_free(data);
        return NULL;
    }
    size_t u32BaseByteOffset = (u16Bytes + 3u) & ~(size_t)3u;
    if (u32Bytes > SIZE_MAX - u32BaseByteOffset || u32BaseByteOffset > (size_t)UINT32_MAX) {
        cgltf_free(data);
        return NULL;
    }

    SectorStagedData *staged = alloc_sector_staged(totalVerts, u32BaseByteOffset + u32Bytes);
    if (!staged) {
        cgltf_free(data);
        return NULL;
    }

    size_t vertCursor = 0;
    uint32_t u16ElemCursor = 0;
    uint32_t u32ElemCursor = 0;
    for (int i = 0; i < pCount; i++) {
        if (!populate_staged_prim(staged, i, &descs[i], filepath, u32BaseByteOffset,
                                  &vertCursor, &u16ElemCursor, &u32ElemCursor)) {
            sector_system_free_staged(staged);
            cgltf_free(data);
            return NULL;
        }
    }

    staged->vertexCount = (uint32_t)totalVerts;
    staged->indexBytes = u32BaseByteOffset + u32Bytes;
    staged->indexCount = (uint32_t)totalIndices;
    staged->chunkCount = pCount;
    cgltf_free(data);
    return staged;
}

/* -------------------------------------------------------------------------
 * Subida a GPU (Vertex + Index Buffers)
 * ---------------------------------------------------------------------- */

static void clear_sector_gpu_handles(MacroSector *sec) {
    sec->vertexBuffer = VK_NULL_HANDLE;
    sec->vertexMemory = VK_NULL_HANDLE;
    sec->mappedVertices = NULL;
    memset(&sec->vertexSub, 0, sizeof(sec->vertexSub));
    sec->vertexAllocSize = 0;
    sec->vertexInVramPool = 0;

    sec->indexBuffer = VK_NULL_HANDLE;
    sec->indexMemory = VK_NULL_HANDLE;
    sec->mappedIndices = NULL;
    memset(&sec->indexSub, 0, sizeof(sec->indexSub));
    sec->indexAllocSize = 0;
    sec->indexInVramPool = 0;
}

static int is_direct_uma(const struct VulkanEngine *eng) {
    if (!eng) return 0;
    if (eng->hostVisiblePool.propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) {
        return 1;
    }
    if (eng->physicalDevice != VK_NULL_HANDLE && eng->hostVisiblePool.device != VK_NULL_HANDLE) {
        VkPhysicalDeviceMemoryProperties memProps;
        vkGetPhysicalDeviceMemoryProperties(eng->physicalDevice, &memProps);
        uint32_t idx = eng->hostVisiblePool.memoryTypeIndex;
        if (idx < memProps.memoryTypeCount) {
            VkMemoryPropertyFlags flags = memProps.memoryTypes[idx].propertyFlags;
            if ((flags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) &&
                (flags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT)) {
                return 1;
            }
        }
    }
    return 0;
}

static int copy_buffer_one_time(struct VulkanEngine *eng, VkBuffer src, VkBuffer dst, VkDeviceSize size) {
    VkCommandBufferAllocateInfo cmdAlloc = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = eng->commandPool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1
    };
    VkCommandBuffer cmd = VK_NULL_HANDLE;
    if (vkAllocateCommandBuffers(eng->device, &cmdAlloc, &cmd) != VK_SUCCESS) {
        return 0;
    }

    VkCommandBufferBeginInfo beginInfo = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT
    };
    if (vkBeginCommandBuffer(cmd, &beginInfo) != VK_SUCCESS) {
        vkFreeCommandBuffers(eng->device, eng->commandPool, 1, &cmd);
        return 0;
    }

    VkBufferCopy region = { .srcOffset = 0, .dstOffset = 0, .size = size };
    vkCmdCopyBuffer(cmd, src, dst, 1, &region);

    if (vkEndCommandBuffer(cmd) != VK_SUCCESS) {
        vkFreeCommandBuffers(eng->device, eng->commandPool, 1, &cmd);
        return 0;
    }

    VkFence fence = VK_NULL_HANDLE;
    VkFenceCreateInfo fenceInfo = {
        .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO,
        .pNext = NULL,
        .flags = 0
    };
    if (vkCreateFence(eng->device, &fenceInfo, NULL, &fence) != VK_SUCCESS) {
        vkFreeCommandBuffers(eng->device, eng->commandPool, 1, &cmd);
        return 0;
    }

    VkSubmitInfo submitInfo = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1,
        .pCommandBuffers = &cmd
    };
    VkResult res = vkQueueSubmit(eng->graphicsQueue, 1, &submitInfo, fence);
    if (res == VK_SUCCESS) {
        vkWaitForFences(eng->device, 1, &fence, VK_TRUE, UINT64_MAX);
    }
    vkDestroyFence(eng->device, fence, NULL);
    vkFreeCommandBuffers(eng->device, eng->commandPool, 1, &cmd);
    return (res == VK_SUCCESS);
}

typedef struct {
    VkBuffer buffer;
    VkDeviceMemory dedicatedMem;
    VulkanSuballocation sub;
    VkDeviceSize allocSize;
    int inPool;
} SectorStagingBuffer;

static void destroy_sector_staging(struct VulkanEngine *eng, SectorStagingBuffer *stg) {
    if (stg->buffer != VK_NULL_HANDLE) {
        vkDestroyBuffer(eng->device, stg->buffer, NULL);
        stg->buffer = VK_NULL_HANDLE;
    }
    if (stg->inPool && stg->sub.memory != VK_NULL_HANDLE) {
        vulkan_memory_pool_free_suballocation(&eng->hostVisiblePool, stg->sub, stg->allocSize);
        memset(&stg->sub, 0, sizeof(stg->sub));
        stg->allocSize = 0;
        stg->inPool = 0;
    }
    if (stg->dedicatedMem != VK_NULL_HANDLE) {
        vkFreeMemory(eng->device, stg->dedicatedMem, NULL);
        stg->dedicatedMem = VK_NULL_HANDLE;
    }
}

static int create_sector_staging(struct VulkanEngine *eng, const void *srcData,
                                 VkDeviceSize byteSize, SectorStagingBuffer *outStg) {
    memset(outStg, 0, sizeof(*outStg));
    VkBufferCreateInfo stgInfo = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = byteSize,
        .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE
    };
    if (vkCreateBuffer(eng->device, &stgInfo, NULL, &outStg->buffer) != VK_SUCCESS) {
        return 0;
    }

    VkMemoryRequirements stgReq;
    vkGetBufferMemoryRequirements(eng->device, outStg->buffer, &stgReq);

    int tryPool = (eng->hostVisiblePool.device != VK_NULL_HANDLE &&
                   (eng->hostVisiblePool.defaultBlockSize == 0 ||
                    stgReq.size <= eng->hostVisiblePool.defaultBlockSize));
    if (tryPool && vulkan_memory_pool_bind_buffer(&eng->hostVisiblePool, outStg->buffer, &outStg->sub)) {
        outStg->allocSize = stgReq.size;
        outStg->inPool = 1;
        if (outStg->sub.mappedPtr != NULL) {
            memcpy(outStg->sub.mappedPtr, srcData, (size_t)byteSize);
            return 1;
        }
        void *tmpMapped = NULL;
        if (vkMapMemory(eng->device, outStg->sub.memory, outStg->sub.offset,
                        byteSize, 0, &tmpMapped) == VK_SUCCESS) {
            memcpy(tmpMapped, srcData, (size_t)byteSize);
            vkUnmapMemory(eng->device, outStg->sub.memory);
            return 1;
        }
        destroy_sector_staging(eng, outStg);
        return 0;
    }

    uint32_t hostMemType = find_memory_type(eng->physicalDevice, stgReq.memoryTypeBits,
                                            VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    if (hostMemType == UINT32_MAX) {
        destroy_sector_staging(eng, outStg);
        return 0;
    }

    VkMemoryAllocateInfo stgAlloc = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = stgReq.size,
        .memoryTypeIndex = hostMemType
    };
    if (vkAllocateMemory(eng->device, &stgAlloc, NULL, &outStg->dedicatedMem) != VK_SUCCESS) {
        destroy_sector_staging(eng, outStg);
        return 0;
    }

    void *mapped = NULL;
    if (vkBindBufferMemory(eng->device, outStg->buffer, outStg->dedicatedMem, 0) != VK_SUCCESS ||
        vkMapMemory(eng->device, outStg->dedicatedMem, 0, byteSize, 0, &mapped) != VK_SUCCESS) {
        destroy_sector_staging(eng, outStg);
        return 0;
    }

    memcpy(mapped, srcData, (size_t)byteSize);
    vkUnmapMemory(eng->device, outStg->dedicatedMem);
    return 1;
}

static void release_gpu_buffer_now(struct VulkanEngine *eng, VkBuffer *buf, VkDeviceMemory *mem,
                                   VulkanSuballocation *sub, VkDeviceSize *allocSize, int *inVramPool) {
    if (*buf != VK_NULL_HANDLE) {
        vkDestroyBuffer(eng->device, *buf, NULL);
        *buf = VK_NULL_HANDLE;
    }
    if (*mem != VK_NULL_HANDLE) {
        vkFreeMemory(eng->device, *mem, NULL);
        *mem = VK_NULL_HANDLE;
    }
    if (sub->memory != VK_NULL_HANDLE) {
        VulkanMemoryPool *pool = (*inVramPool) ? &eng->vramBufferPool : &eng->hostVisiblePool;
        vulkan_memory_pool_free_suballocation(pool, *sub, *allocSize);
        memset(sub, 0, sizeof(*sub));
        *allocSize = 0;
        *inVramPool = 0;
    }
}

static int upload_buffer_vram_staged(struct VulkanEngine *eng, const void *srcData,
                                     VkDeviceSize byteSize, VkBufferUsageFlags usage,
                                     VkBuffer *outBuf, VulkanSuballocation *outSub,
                                     VkDeviceSize *outAllocSize, int *outInVramPool) {
    VkBufferCreateInfo info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = byteSize,
        .usage = usage | VK_BUFFER_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE
    };
    if (vkCreateBuffer(eng->device, &info, NULL, outBuf) != VK_SUCCESS) {
        *outBuf = VK_NULL_HANDLE;
        return 0;
    }

    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(eng->device, *outBuf, &req);
    if (!vulkan_memory_pool_bind_buffer(&eng->vramBufferPool, *outBuf, outSub)) {
        vkDestroyBuffer(eng->device, *outBuf, NULL);
        *outBuf = VK_NULL_HANDLE;
        return 0;
    }
    *outAllocSize = req.size;
    *outInVramPool = 1;

    SectorStagingBuffer stg;
    int ok = create_sector_staging(eng, srcData, byteSize, &stg);
    if (ok) {
        ok = copy_buffer_one_time(eng, stg.buffer, *outBuf, byteSize);
    }
    destroy_sector_staging(eng, &stg);

    if (!ok) {
        vkDestroyBuffer(eng->device, *outBuf, NULL);
        *outBuf = VK_NULL_HANDLE;
        vulkan_memory_pool_free_suballocation(&eng->vramBufferPool, *outSub, *outAllocSize);
        memset(outSub, 0, sizeof(*outSub));
        *outAllocSize = 0;
        *outInVramPool = 0;
        return 0;
    }
    return 1;
}

static int upload_buffer_host_fallback(struct VulkanEngine *eng, const void *srcData,
                                       VkDeviceSize byteSize, VkBufferUsageFlags usage,
                                       VkBuffer *outBuf, VkDeviceMemory *outMem,
                                       VulkanSuballocation *outSub, VkDeviceSize *outAllocSize,
                                       int *outInVramPool) {
    VkBufferCreateInfo info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = byteSize,
        .usage = usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE
    };
    if (vkCreateBuffer(eng->device, &info, NULL, outBuf) != VK_SUCCESS) {
        *outBuf = VK_NULL_HANDLE;
        return 0;
    }

    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(eng->device, *outBuf, &req);

    if (eng->hostVisiblePool.device != VK_NULL_HANDLE &&
        vulkan_memory_pool_bind_buffer(&eng->hostVisiblePool, *outBuf, outSub)) {
        *outAllocSize = req.size;
        *outInVramPool = 0;
        if (outSub->mappedPtr != NULL) {
            memcpy(outSub->mappedPtr, srcData, (size_t)byteSize);
            return 1;
        }
        void *tmpMapped = NULL;
        if (vkMapMemory(eng->device, outSub->memory, outSub->offset,
                        byteSize, 0, &tmpMapped) == VK_SUCCESS) {
            memcpy(tmpMapped, srcData, (size_t)byteSize);
            vkUnmapMemory(eng->device, outSub->memory);
            return 1;
        }
        vkDestroyBuffer(eng->device, *outBuf, NULL);
        *outBuf = VK_NULL_HANDLE;
        vulkan_memory_pool_free_suballocation(&eng->hostVisiblePool, *outSub, *outAllocSize);
        memset(outSub, 0, sizeof(*outSub));
        *outAllocSize = 0;
        return 0;
    }

    uint32_t hostMemType = find_memory_type(eng->physicalDevice, req.memoryTypeBits,
                                            VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    if (hostMemType == UINT32_MAX) {
        vkDestroyBuffer(eng->device, *outBuf, NULL);
        *outBuf = VK_NULL_HANDLE;
        return 0;
    }

    VkMemoryAllocateInfo allocInfo = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = req.size,
        .memoryTypeIndex = hostMemType
    };
    if (vkAllocateMemory(eng->device, &allocInfo, NULL, outMem) != VK_SUCCESS) {
        vkDestroyBuffer(eng->device, *outBuf, NULL);
        *outBuf = VK_NULL_HANDLE;
        *outMem = VK_NULL_HANDLE;
        return 0;
    }

    void *mapped = NULL;
    if (vkBindBufferMemory(eng->device, *outBuf, *outMem, 0) != VK_SUCCESS ||
        vkMapMemory(eng->device, *outMem, 0, byteSize, 0, &mapped) != VK_SUCCESS) {
        vkFreeMemory(eng->device, *outMem, NULL);
        vkDestroyBuffer(eng->device, *outBuf, NULL);
        *outMem = VK_NULL_HANDLE;
        *outBuf = VK_NULL_HANDLE;
        return 0;
    }

    memcpy(mapped, srcData, (size_t)byteSize);
    vkUnmapMemory(eng->device, *outMem);
    return 1;
}

static int upload_sector_buffer(struct VulkanEngine *eng, const void *srcData,
                                VkDeviceSize byteSize, VkBufferUsageFlags usage,
                                VkBuffer *outBuf, VkDeviceMemory *outMem,
                                VulkanSuballocation *outSub, VkDeviceSize *outAllocSize,
                                int *outInVramPool) {
    if (!is_direct_uma(eng) &&
        eng->vramBufferPool.device != VK_NULL_HANDLE &&
        eng->commandPool != VK_NULL_HANDLE &&
        eng->graphicsQueue != VK_NULL_HANDLE) {
        if (upload_buffer_vram_staged(eng, srcData, byteSize, usage,
                                      outBuf, outSub, outAllocSize, outInVramPool)) {
            return 1;
        }
    }
    return upload_buffer_host_fallback(eng, srcData, byteSize, usage,
                                       outBuf, outMem, outSub, outAllocSize, outInVramPool);
}

static int upload_sector_to_gpu(SectorSystem *ss, struct VulkanEngine *eng,
                                MacroSector *sec, const SectorStagedData *staged) {
    if (!ss || !eng || !sec || !staged || eng->device == VK_NULL_HANDLE) return 0;
    if (!staged->vertices || staged->vertexCount == 0 ||
        !staged->indices || staged->indexBytes == 0 || staged->chunkCount <= 0) {
        return 0;
    }
    if (sec->isLoaded) return 1;

    clear_sector_gpu_handles(sec);
    VkDeviceSize vBytes = (VkDeviceSize)staged->vertexCount * sizeof(Vertex);
    VkDeviceSize iBytes = (VkDeviceSize)staged->indexBytes;

    if (!upload_sector_buffer(eng, staged->vertices, vBytes, VK_BUFFER_USAGE_VERTEX_BUFFER_BIT,
                              &sec->vertexBuffer, &sec->vertexMemory,
                              &sec->vertexSub, &sec->vertexAllocSize, &sec->vertexInVramPool)) {
        return 0;
    }

    if (!upload_sector_buffer(eng, staged->indices, iBytes, VK_BUFFER_USAGE_INDEX_BUFFER_BIT,
                              &sec->indexBuffer, &sec->indexMemory,
                              &sec->indexSub, &sec->indexAllocSize, &sec->indexInVramPool)) {
        release_gpu_buffer_now(eng, &sec->vertexBuffer, &sec->vertexMemory,
                               &sec->vertexSub, &sec->vertexAllocSize, &sec->vertexInVramPool);
        clear_sector_gpu_handles(sec);
        return 0;
    }

    if (ss->syncInitialized) pthread_mutex_lock(&ss->mutex);
    sec->vertexCount = staged->vertexCount;
    sec->indexCount = staged->indexCount;
    sec->indexBufferBytes = staged->indexBytes;
    sec->chunkCount = staged->chunkCount;
    memcpy(sec->chunks, staged->chunks, (size_t)staged->chunkCount * sizeof(Chunk));
    sec->aabb = staged->aabb;
    sec->isLoaded = 1;
    ss->activeLoadedSectors++;
    ss->activeLoadedVerts += staged->vertexCount;
    if (ss->syncInitialized) pthread_mutex_unlock(&ss->mutex);
    return 1;
}

int sector_system_load_gpu(SectorSystem *ss, struct VulkanEngine *eng, int sectorIdx) {
    if (!ss || !eng || sectorIdx < 0 || sectorIdx >= ss->sectorCount) return 0;
    MacroSector *sec = &ss->sectors[sectorIdx];
    if (sec->isLoaded) return 1;

    SectorStagedData *staged = NULL;
    if (ss->syncInitialized) {
        pthread_mutex_lock(&ss->mutex);
        if (sec->loadState == SECTOR_STATE_READY_CPU && sec->staged != NULL) {
            staged = sec->staged;
            sec->staged = NULL;
            sec->loadState = SECTOR_STATE_UNLOADED;
        } else if (sec->loadState == SECTOR_STATE_QUEUED_ASYNC) {
            sec->asyncGen++;
            sec->loadState = SECTOR_STATE_UNLOADED;
        }
        pthread_mutex_unlock(&ss->mutex);
    }

    if (eng->device == VK_NULL_HANDLE) {
        sector_system_free_staged(staged);
        return 0;
    }

    if (!staged) {
        staged = sector_system_read_glb(sec->filepath);
        if (!staged) return 0;
    }

    int ok = upload_sector_to_gpu(ss, eng, sec, staged);
    sector_system_free_staged(staged);

    if (ok) {
        if (ss->syncInitialized) pthread_mutex_lock(&ss->mutex);
        sec->loadState = SECTOR_STATE_LOADED_GPU;
        if (ss->syncInitialized) pthread_mutex_unlock(&ss->mutex);
    }
    return ok;
}

static void free_deferred_sector_entry(struct VulkanEngine *eng, DeferredSectorFree *entry) {
    release_gpu_buffer_now(eng, &entry->vertexBuffer, &entry->dedicatedVertexMemory,
                           &entry->vertexSub, &entry->vertexAllocSize, &entry->vertexInVramPool);
    release_gpu_buffer_now(eng, &entry->indexBuffer, &entry->dedicatedIndexMemory,
                           &entry->indexSub, &entry->indexAllocSize, &entry->indexInVramPool);
}

void sector_system_process_deferred_frees(SectorSystem *ss, struct VulkanEngine *eng, int forceAll) {
    if (!ss || !eng) return;
    if (eng->device == VK_NULL_HANDLE) {
        if (forceAll) {
            memset(ss->deferredFrees, 0, sizeof(ss->deferredFrees));
            ss->deferredFreeCount = 0;
        }
        return;
    }

    int oldCount = ss->deferredFreeCount;
    if (oldCount < 0) oldCount = 0;
    if (oldCount > MAX_DEFERRED_SECTOR_FREES) oldCount = MAX_DEFERRED_SECTOR_FREES;

    int writeIdx = 0;
    for (int i = 0; i < oldCount; i++) {
        DeferredSectorFree entry = ss->deferredFrees[i];
        if (!forceAll) {
            entry.framesRemaining--;
        }
        if (forceAll || entry.framesRemaining <= 0) {
            free_deferred_sector_entry(eng, &entry);
        } else {
            ss->deferredFrees[writeIdx++] = entry;
        }
    }
    for (int i = writeIdx; i < oldCount; i++) {
        memset(&ss->deferredFrees[i], 0, sizeof(ss->deferredFrees[i]));
    }
    ss->deferredFreeCount = writeIdx;
}

static void cancel_sector_async_state(SectorSystem *ss, MacroSector *sec) {
    SectorStagedData *pendingStaged = NULL;
    if (ss->syncInitialized) pthread_mutex_lock(&ss->mutex);
    if (sec->loadState == SECTOR_STATE_QUEUED_ASYNC) {
        sec->asyncGen++;
        sec->loadState = SECTOR_STATE_UNLOADED;
    } else if (sec->loadState == SECTOR_STATE_READY_CPU || sec->staged != NULL) {
        pendingStaged = sec->staged;
        sec->staged = NULL;
        sec->loadState = SECTOR_STATE_UNLOADED;
    }
    if (ss->syncInitialized) pthread_mutex_unlock(&ss->mutex);
    sector_system_free_staged(pendingStaged);
}

static int sector_has_gpu_handles(const MacroSector *sec) {
    if (sec->vertexBuffer != VK_NULL_HANDLE) return 1;
    if (sec->vertexMemory != VK_NULL_HANDLE) return 1;
    if (sec->vertexSub.memory != VK_NULL_HANDLE) return 1;
    if (sec->indexBuffer != VK_NULL_HANDLE) return 1;
    if (sec->indexMemory != VK_NULL_HANDLE) return 1;
    if (sec->indexSub.memory != VK_NULL_HANDLE) return 1;
    return 0;
}

static void enqueue_sector_deferred_free(SectorSystem *ss, struct VulkanEngine *eng,
                                         const MacroSector *sec) {
    if (ss->deferredFreeCount >= MAX_DEFERRED_SECTOR_FREES) {
        if (eng->device != VK_NULL_HANDLE) {
            vkDeviceWaitIdle(eng->device);
        }
        sector_system_process_deferred_frees(ss, eng, 1);
    }

    if (ss->deferredFreeCount < MAX_DEFERRED_SECTOR_FREES && sector_has_gpu_handles(sec)) {
        DeferredSectorFree *entry = &ss->deferredFrees[ss->deferredFreeCount++];
        memset(entry, 0, sizeof(*entry));
        entry->vertexBuffer = sec->vertexBuffer;
        entry->dedicatedVertexMemory = sec->vertexMemory;
        entry->vertexSub = sec->vertexSub;
        entry->vertexAllocSize = sec->vertexAllocSize;
        entry->vertexInVramPool = sec->vertexInVramPool;
        entry->indexBuffer = sec->indexBuffer;
        entry->dedicatedIndexMemory = sec->indexMemory;
        entry->indexSub = sec->indexSub;
        entry->indexAllocSize = sec->indexAllocSize;
        entry->indexInVramPool = sec->indexInVramPool;
        entry->framesRemaining = MAX_FRAMES_IN_FLIGHT + 1;
    }
}

void sector_system_unload_gpu(SectorSystem *ss, struct VulkanEngine *eng, int sectorIdx) {
    if (!ss || sectorIdx < 0 || sectorIdx >= ss->sectorCount) return;
    MacroSector *sec = &ss->sectors[sectorIdx];

    cancel_sector_async_state(ss, sec);

    if (!sec->isLoaded || !eng) return;

    enqueue_sector_deferred_free(ss, eng, sec);
    clear_sector_gpu_handles(sec);

    if (ss->syncInitialized) pthread_mutex_lock(&ss->mutex);
    sec->isLoaded = 0;
    sec->loadState = SECTOR_STATE_UNLOADED;
    if (ss->activeLoadedSectors > 0) ss->activeLoadedSectors--;
    if (ss->activeLoadedVerts >= sec->vertexCount) {
        ss->activeLoadedVerts -= sec->vertexCount;
    } else {
        ss->activeLoadedVerts = 0;
    }
    if (ss->syncInitialized) pthread_mutex_unlock(&ss->mutex);
}

static float point_dist_to_aabb_xz(float px, float pz, const AABB *aabb) {
    float dx = 0.0f;
    if (px < aabb->min_x) dx = aabb->min_x - px;
    else if (px > aabb->max_x) dx = px - aabb->max_x;

    float dz = 0.0f;
    if (pz < aabb->min_z) dz = aabb->min_z - pz;
    else if (pz > aabb->max_z) dz = pz - aabb->max_z;

    return sqrtf(dx * dx + dz * dz);
}

static int find_next_queued_sector_locked(const SectorSystem *ss) {
    int bestIdx = -1;
    float bestDist = 0.0f;
    for (int i = 0; i < ss->sectorCount; i++) {
        if (ss->sectors[i].loadState == SECTOR_STATE_QUEUED_ASYNC) {
            float d = point_dist_to_aabb_xz(ss->lastCamX, ss->lastCamZ, &ss->sectors[i].aabb);
            if (bestIdx < 0 || d < bestDist) {
                bestDist = d;
                bestIdx = i;
            }
        }
    }
    return bestIdx;
}

static void* sector_worker_thread(void *arg) {
    SectorSystem *ss = (SectorSystem *)arg;
    for (;;) {
        pthread_mutex_lock(&ss->mutex);
        int idx = -1;
        while (!ss->shutdownWorker && (idx = find_next_queued_sector_locked(ss)) < 0) {
            pthread_cond_wait(&ss->cond, &ss->mutex);
        }
        if (ss->shutdownWorker) {
            pthread_mutex_unlock(&ss->mutex);
            break;
        }

        MacroSector *sec = &ss->sectors[idx];
        char filepath[128];
        memcpy(filepath, sec->filepath, sizeof(filepath));
        filepath[sizeof(filepath) - 1] = '\0';
        uint32_t token = sec->asyncGen;
        pthread_mutex_unlock(&ss->mutex);

        SectorStagedData *staged = sector_system_read_glb(filepath);

        pthread_mutex_lock(&ss->mutex);
        int stillValid = (!ss->shutdownWorker &&
                          sec->loadState == SECTOR_STATE_QUEUED_ASYNC &&
                          sec->asyncGen == token);
        if (stillValid && staged) {
            sector_system_free_staged(sec->staged);
            sec->staged = staged;
            sec->loadState = SECTOR_STATE_READY_CPU;
            staged = NULL;
        } else if (stillValid) {
            sec->loadState = SECTOR_STATE_UNLOADED;
        }
        pthread_mutex_unlock(&ss->mutex);

        sector_system_free_staged(staged);
    }
    return NULL;
}

static int start_sector_worker(SectorSystem *ss) {
    if (ss->workerRunning) return 1;
    if (!ensure_sync_init(ss)) return 0;
    ss->shutdownWorker = 0;
    if (pthread_create(&ss->workerThread, NULL, sector_worker_thread, ss) != 0) {
        return 0;
    }
    ss->workerRunning = 1;
    return 1;
}

static void stop_sector_worker(SectorSystem *ss) {
    if (!ss || !ss->workerRunning) return;
    if (ss->syncInitialized) {
        pthread_mutex_lock(&ss->mutex);
        ss->shutdownWorker = 1;
        pthread_cond_broadcast(&ss->cond);
        pthread_mutex_unlock(&ss->mutex);
    } else {
        ss->shutdownWorker = 1;
    }
    pthread_join(ss->workerThread, NULL);
    ss->workerRunning = 0;
}

static void process_ready_cpu_sectors(SectorSystem *ss, struct VulkanEngine *eng,
                                      float camX, float camZ, float unloadRadius) {
    int uploadedThisFrame = 0;

    for (int i = 0; i < ss->sectorCount; i++) {
        MacroSector *sec = &ss->sectors[i];

        pthread_mutex_lock(&ss->mutex);
        int isReady = (sec->loadState == SECTOR_STATE_READY_CPU);
        pthread_mutex_unlock(&ss->mutex);
        if (!isReady) continue;

        float dist = point_dist_to_aabb_xz(camX, camZ, &sec->aabb);
        int inRange = (dist <= unloadRadius);
        if (inRange && uploadedThisFrame >= 2) {
            continue;
        }

        pthread_mutex_lock(&ss->mutex);
        if (sec->loadState != SECTOR_STATE_READY_CPU) {
            pthread_mutex_unlock(&ss->mutex);
            continue;
        }
        SectorStagedData *staged = sec->staged;
        sec->staged = NULL;
        sec->loadState = SECTOR_STATE_UNLOADED;
        pthread_mutex_unlock(&ss->mutex);

        if (inRange && staged) {
            if (upload_sector_to_gpu(ss, eng, sec, staged)) {
                pthread_mutex_lock(&ss->mutex);
                sec->loadState = SECTOR_STATE_LOADED_GPU;
                pthread_mutex_unlock(&ss->mutex);
                uploadedThisFrame++;
            }
        }
        sector_system_free_staged(staged);
    }
}

static void update_sectors_sync(SectorSystem *ss, struct VulkanEngine *eng,
                                float camX, float camZ, float loadRadius, float unloadRadius) {
    for (int i = 0; i < ss->sectorCount; i++) {
        MacroSector *sec = &ss->sectors[i];
        float dist = point_dist_to_aabb_xz(camX, camZ, &sec->aabb);
        if (dist <= loadRadius) {
            if (!sec->isLoaded) {
                sector_system_load_gpu(ss, eng, i);
            }
        } else if (dist > unloadRadius) {
            pthread_mutex_lock(&ss->mutex);
            int state = sec->loadState;
            pthread_mutex_unlock(&ss->mutex);
            if (sec->isLoaded || state != SECTOR_STATE_UNLOADED) {
                sector_system_unload_gpu(ss, eng, i);
            }
        }
    }
}

static void update_sectors_streaming(SectorSystem *ss, struct VulkanEngine *eng,
                                     float camX, float camZ, float loadRadius, float unloadRadius) {
    int queuedAny = 0;

    for (int i = 0; i < ss->sectorCount; i++) {
        MacroSector *sec = &ss->sectors[i];
        float dist = point_dist_to_aabb_xz(camX, camZ, &sec->aabb);

        if (dist <= loadRadius) {
            if (!sec->isLoaded) {
                pthread_mutex_lock(&ss->mutex);
                if (sec->loadState == SECTOR_STATE_UNLOADED) {
                    sec->loadState = SECTOR_STATE_QUEUED_ASYNC;
                    queuedAny = 1;
                }
                pthread_mutex_unlock(&ss->mutex);
            }
        } else if (dist > unloadRadius) {
            if (sec->isLoaded) {
                sector_system_unload_gpu(ss, eng, i);
            } else {
                pthread_mutex_lock(&ss->mutex);
                int needCancel = (sec->loadState == SECTOR_STATE_QUEUED_ASYNC ||
                                  sec->loadState == SECTOR_STATE_READY_CPU);
                pthread_mutex_unlock(&ss->mutex);
                if (needCancel) {
                    sector_system_unload_gpu(ss, eng, i);
                }
            }
        }
    }

    if (queuedAny) {
        pthread_mutex_lock(&ss->mutex);
        pthread_cond_signal(&ss->cond);
        pthread_mutex_unlock(&ss->mutex);
    }
}

void sector_system_update(SectorSystem *ss, struct VulkanEngine *eng, float camX, float camZ, float loadRadius) {
    if (!ss || !eng) return;

    ss->updateTick++;
    sector_system_process_deferred_frees(ss, eng, 0);
    if (ss->sectorCount == 0) return;
    if (!ensure_sync_init(ss)) return;

    pthread_mutex_lock(&ss->mutex);
    ss->lastCamX = camX;
    ss->lastCamZ = camZ;
    pthread_mutex_unlock(&ss->mutex);

    float unloadRadius = loadRadius + 400.0f;

    if (ss->workerRunning || ss->activeLoadedSectors > 0) {
        process_ready_cpu_sectors(ss, eng, camX, camZ, unloadRadius);
    }

    if (ss->activeLoadedSectors == 0) {
        update_sectors_sync(ss, eng, camX, camZ, loadRadius, unloadRadius);
    } else if (start_sector_worker(ss)) {
        update_sectors_streaming(ss, eng, camX, camZ, loadRadius, unloadRadius);
    } else {
        update_sectors_sync(ss, eng, camX, camZ, loadRadius, unloadRadius);
    }
}

void sector_system_destroy(SectorSystem *ss, struct VulkanEngine *eng) {
    if (!ss) return;

    stop_sector_worker(ss);

    if (eng && eng->device != VK_NULL_HANDLE) {
        vkDeviceWaitIdle(eng->device);
    }

    int count = (ss->sectorCount > MAX_MACRO_SECTORS) ? MAX_MACRO_SECTORS : ss->sectorCount;
    for (int i = 0; i < count; i++) {
        MacroSector *sec = &ss->sectors[i];
        sector_system_free_staged(sec->staged);
        sec->staged = NULL;
        if (sec->isLoaded && eng) {
            sector_system_unload_gpu(ss, eng, i);
        } else {
            sec->loadState = SECTOR_STATE_UNLOADED;
        }
    }

    if (eng) {
        sector_system_process_deferred_frees(ss, eng, 1);
    }

    if (ss->syncInitialized) {
        pthread_cond_destroy(&ss->cond);
        pthread_mutex_destroy(&ss->mutex);
        ss->syncInitialized = 0;
    }
    ss->shutdownWorker = 0;
    ss->sectorCount = 0;
}
