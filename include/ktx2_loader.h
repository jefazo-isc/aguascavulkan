#ifndef KTX2_LOADER_H
#define KTX2_LOADER_H

#include <stddef.h>
#include <stdint.h>

#define KTX2_HEADER_SIZE 80u
#define KTX2_LEVEL_INDEX_ENTRY_SIZE 24u
#define KTX2_MAX_LEVELS 32u
#define KTX2_STAGING_ALIGNMENT 16u

/* Constantes VkFormat soportadas por el cargador KTX2 (coinciden con vulkan_core.h). */
#define KTX2_VK_FORMAT_R8G8B8A8_SRGB 43u
#define KTX2_VK_FORMAT_BC1_RGB_SRGB_BLOCK 132u
#define KTX2_VK_FORMAT_BC1_RGBA_SRGB_BLOCK 134u
#define KTX2_VK_FORMAT_BC3_SRGB_BLOCK 138u
#define KTX2_VK_FORMAT_BC7_SRGB_BLOCK 146u

typedef struct {
    uint32_t vkFormat;
    uint32_t blockWidth;
    uint32_t blockHeight;
    uint32_t blockBytes;
    int isBlockCompressed;
} Ktx2FormatInfo;

typedef struct {
    uint64_t byteOffset;
    uint64_t byteLength;
    uint64_t uncompressedByteLength;
    uint32_t width;
    uint32_t height;
} Ktx2Level;

typedef struct {
    uint32_t vkFormat;
    uint32_t typeSize;
    uint32_t pixelWidth;
    uint32_t pixelHeight;
    uint32_t levelCount;
    uint32_t blockWidth;
    uint32_t blockHeight;
    uint32_t blockBytes;
    int isBlockCompressed;
    Ktx2Level levels[KTX2_MAX_LEVELS];
} Ktx2Texture;

typedef struct {
    const uint8_t *data;
    size_t size;
    int isMapped;
} Ktx2MappedFile;

/* Retorna metadatos del formato si esta soportado, o 0 si no lo esta. */
int ktx2_get_format_info(uint32_t vkFormat, Ktx2FormatInfo *outInfo);

/* Calcula el numero maximo de niveles mip para unas dimensiones 2D positivas. */
uint32_t ktx2_calc_mip_levels(uint32_t width, uint32_t height);

/* Calcula el tamano en bytes esperado para un nivel mip (con deteccion de overflow). */
int ktx2_calc_level_size(const Ktx2FormatInfo *fmt, uint32_t width, uint32_t height, uint64_t *outBytes);

/* Parsea y valida estrictamente un contenedor KTX 2.0 2D sin supercompresion. */
int ktx2_parse_memory(const uint8_t *data, size_t size, Ktx2Texture *outTex);

/* Calcula offsets empaquetados alineados a KTX2_STAGING_ALIGNMENT para staging Vulkan. */
int ktx2_compute_packed_offsets(const Ktx2Texture *tex, size_t outOffsets[KTX2_MAX_LEVELS], size_t *outTotalSize);

/* Mapea un archivo KTX2 de solo lectura mediante mmap (POSIX). */
int ktx2_mmap_open(const char *path, Ktx2MappedFile *outFile);

/* Libera el mapeo creado por ktx2_mmap_open. */
void ktx2_mmap_close(Ktx2MappedFile *file);

#endif /* KTX2_LOADER_H */
