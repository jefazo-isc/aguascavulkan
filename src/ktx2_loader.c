#include "ktx2_loader.h"
#include <fcntl.h>
#include <limits.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

static const uint8_t KTX2_MAGIC[12] = {
    0xAB, 0x4B, 0x54, 0x58, 0x20, 0x32, 0x30, 0xBB, 0x0D, 0x0A, 0x1A, 0x0A
};

/* Extrae un entero little-endian de 32 bits sin asumir alineamiento. */
static uint32_t read_le32(const uint8_t *p) {
    return (uint32_t)p[0] |
           ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

/* Extrae un entero little-endian de 64 bits combinando dos palabras de 32 bits. */
static uint64_t read_le64(const uint8_t *p) {
    return (uint64_t)read_le32(p) | ((uint64_t)read_le32(p + 4) << 32);
}

/* Comprueba que [offset, offset + length) quepa dentro de totalSize sin overflow. */
static int range_in_bounds(uint64_t offset, uint64_t length, uint64_t totalSize) {
    return offset <= totalSize && length <= totalSize - offset;
}

/* Resuelve dimensiones de bloque y bytes por bloque para formatos KTX2 soportados. */
int ktx2_get_format_info(uint32_t vkFormat, Ktx2FormatInfo *outInfo) {
    if (!outInfo) return 0;

    Ktx2FormatInfo info = {0};
    info.vkFormat = vkFormat;
    switch (vkFormat) {
        case KTX2_VK_FORMAT_R8G8B8A8_SRGB:
            info.blockWidth = 1;
            info.blockHeight = 1;
            info.blockBytes = 4;
            info.isBlockCompressed = 0;
            break;
        case KTX2_VK_FORMAT_BC1_RGB_SRGB_BLOCK:
        case KTX2_VK_FORMAT_BC1_RGBA_SRGB_BLOCK:
            info.blockWidth = 4;
            info.blockHeight = 4;
            info.blockBytes = 8;
            info.isBlockCompressed = 1;
            break;
        case KTX2_VK_FORMAT_BC3_SRGB_BLOCK:
        case KTX2_VK_FORMAT_BC7_SRGB_BLOCK:
            info.blockWidth = 4;
            info.blockHeight = 4;
            info.blockBytes = 16;
            info.isBlockCompressed = 1;
            break;
        default:
            return 0;
    }

    *outInfo = info;
    return 1;
}

/* Calcula el máximo de niveles mip posibles para una textura 2D (width x height). */
uint32_t ktx2_calc_mip_levels(uint32_t width, uint32_t height) {
    if (width == 0 || height == 0) return 0;
    uint32_t maxDim = (width > height) ? width : height;
    uint32_t levels = 1;
    while (maxDim > 1) {
        maxDim >>= 1;
        levels++;
    }
    return levels;
}

/* Calcula el tamaño en bytes de un nivel mip redondeando a bloques completos. */
int ktx2_calc_level_size(const Ktx2FormatInfo *fmt, uint32_t width, uint32_t height, uint64_t *outBytes) {
    if (!fmt || !outBytes || width == 0 || height == 0 ||
        fmt->blockWidth == 0 || fmt->blockHeight == 0 || fmt->blockBytes == 0) {
        return 0;
    }

    uint64_t blocksX = ((uint64_t)width + (uint64_t)(fmt->blockWidth - 1u)) / (uint64_t)fmt->blockWidth;
    uint64_t blocksY = ((uint64_t)height + (uint64_t)(fmt->blockHeight - 1u)) / (uint64_t)fmt->blockHeight;
    if (blocksX == 0 || blocksY == 0 || blocksX > UINT64_MAX / blocksY) {
        return 0;
    }
    uint64_t blockCount = blocksX * blocksY;
    if (blockCount > UINT64_MAX / (uint64_t)fmt->blockBytes) {
        return 0;
    }

    *outBytes = blockCount * (uint64_t)fmt->blockBytes;
    return 1;
}

/* Valida que una sección opcional (DFD/KVD/SGD) no solape la tabla ni exceda el archivo. */
static int validate_optional_section(uint64_t offset, uint64_t length, uint64_t tableEnd, uint64_t fileSize) {
    if (length == 0) return 1;
    return offset >= tableEnd && range_in_bounds(offset, length, fileSize);
}

/* Recorre la tabla de niveles mip validando tamaños esperados y rangos en archivo. */
static int parse_and_validate_levels(const uint8_t *data, uint64_t fileSize, uint64_t tableEnd,
                                     const Ktx2FormatInfo *fmt, Ktx2Texture *outTex) {
    uint32_t mipW = outTex->pixelWidth;
    uint32_t mipH = outTex->pixelHeight;

    for (uint32_t i = 0; i < outTex->levelCount; ++i) {
        const uint8_t *entry = data + KTX2_HEADER_SIZE + (size_t)i * KTX2_LEVEL_INDEX_ENTRY_SIZE;
        uint64_t byteOffset = read_le64(entry + 0);
        uint64_t byteLength = read_le64(entry + 8);
        uint64_t uncompressedLength = read_le64(entry + 16);
        uint64_t expectedBytes = 0;

        if (!ktx2_calc_level_size(fmt, mipW, mipH, &expectedBytes)) return 0;
        if (byteLength != expectedBytes || uncompressedLength != expectedBytes) return 0;
        if (byteOffset < tableEnd || !range_in_bounds(byteOffset, byteLength, fileSize)) return 0;

        outTex->levels[i].byteOffset = byteOffset;
        outTex->levels[i].byteLength = byteLength;
        outTex->levels[i].uncompressedByteLength = uncompressedLength;
        outTex->levels[i].width = mipW;
        outTex->levels[i].height = mipH;

        if (mipW > 1) mipW >>= 1;
        if (mipH > 1) mipH >>= 1;
    }
    return 1;
}

/* Valida los campos basicos del encabezado KTX2 2D sin supercompresion. */
static int validate_header_fields(const uint8_t *data, size_t size,
                                  Ktx2FormatInfo *outFmt, Ktx2Texture *outTex,
                                  uint64_t *outTableEnd) {
    uint32_t vkFormat = read_le32(data + 12);
    uint32_t typeSize = read_le32(data + 16);
    uint32_t pixelWidth = read_le32(data + 20);
    uint32_t pixelHeight = read_le32(data + 24);
    uint32_t pixelDepth = read_le32(data + 28);
    uint32_t layerCount = read_le32(data + 32);
    uint32_t faceCount = read_le32(data + 36);
    uint32_t levelCount = read_le32(data + 40);
    uint32_t supercompression = read_le32(data + 44);

    if (!ktx2_get_format_info(vkFormat, outFmt)) return 0;
    if (typeSize != 1u || pixelWidth == 0 || pixelHeight == 0 || pixelDepth != 0) return 0;
    if (layerCount != 0 || faceCount != 1u || supercompression != 0) return 0;

    uint32_t maxLevels = ktx2_calc_mip_levels(pixelWidth, pixelHeight);
    if (levelCount == 0 || levelCount > maxLevels || levelCount > KTX2_MAX_LEVELS) return 0;

    uint64_t tableEnd = (uint64_t)KTX2_HEADER_SIZE + (uint64_t)levelCount * KTX2_LEVEL_INDEX_ENTRY_SIZE;
    if (tableEnd > (uint64_t)size) return 0;

    outTex->vkFormat = vkFormat;
    outTex->typeSize = typeSize;
    outTex->pixelWidth = pixelWidth;
    outTex->pixelHeight = pixelHeight;
    outTex->levelCount = levelCount;
    outTex->blockWidth = outFmt->blockWidth;
    outTex->blockHeight = outFmt->blockHeight;
    outTex->blockBytes = outFmt->blockBytes;
    outTex->isBlockCompressed = outFmt->isBlockCompressed;
    *outTableEnd = tableEnd;
    return 1;
}

/* Valida que las secciones opcionales (DFD, KVD, SGD) no solapen la tabla ni salgan del archivo. */
static int validate_metadata_sections(const uint8_t *data, uint64_t tableEnd, uint64_t fileSize) {
    uint32_t dfdOffset = read_le32(data + 48);
    uint32_t dfdLength = read_le32(data + 52);
    uint32_t kvdOffset = read_le32(data + 56);
    uint32_t kvdLength = read_le32(data + 60);
    uint64_t sgdOffset = read_le64(data + 64);
    uint64_t sgdLength = read_le64(data + 72);

    return validate_optional_section(dfdOffset, dfdLength, tableEnd, fileSize) &&
           validate_optional_section(kvdOffset, kvdLength, tableEnd, fileSize) &&
           validate_optional_section(sgdOffset, sgdLength, tableEnd, fileSize);
}

/* Parsea y valida un contenedor KTX 2.0 2D en memoria sin realizar asignaciones. */
int ktx2_parse_memory(const uint8_t *data, size_t size, Ktx2Texture *outTex) {
    if (!data || !outTex || size < KTX2_HEADER_SIZE) return 0;
    if (memcmp(data, KTX2_MAGIC, sizeof(KTX2_MAGIC)) != 0) return 0;

    Ktx2FormatInfo fmt = {0};
    Ktx2Texture parsed = {0};
    uint64_t tableEnd = 0;
    if (!validate_header_fields(data, size, &fmt, &parsed, &tableEnd)) return 0;
    if (!validate_metadata_sections(data, tableEnd, (uint64_t)size)) return 0;
    if (!parse_and_validate_levels(data, (uint64_t)size, tableEnd, &fmt, &parsed)) return 0;

    *outTex = parsed;
    return 1;
}

/* Calcula offsets alineados a KTX2_STAGING_ALIGNMENT para subir todos los mips juntos. */
int ktx2_compute_packed_offsets(const Ktx2Texture *tex, size_t outOffsets[KTX2_MAX_LEVELS], size_t *outTotalSize) {
    if (!tex || !outOffsets || !outTotalSize) return 0;
    if (tex->levelCount == 0 || tex->levelCount > KTX2_MAX_LEVELS) return 0;

    const size_t alignMask = (size_t)KTX2_STAGING_ALIGNMENT - 1u;
    size_t cursor = 0;

    for (uint32_t i = 0; i < tex->levelCount; ++i) {
        if (cursor > SIZE_MAX - alignMask) return 0;
        size_t aligned = (cursor + alignMask) & ~alignMask;
        uint64_t len64 = tex->levels[i].byteLength;
        if (len64 == 0 || len64 > (uint64_t)(SIZE_MAX - aligned)) return 0;

        outOffsets[i] = aligned;
        cursor = aligned + (size_t)len64;
    }

    *outTotalSize = cursor;
    return 1;
}

/* Abre un archivo regular KTX2 con mmap de solo lectura y hint secuencial. */
int ktx2_mmap_open(const char *path, Ktx2MappedFile *outFile) {
    if (!path || !outFile) return 0;
    memset(outFile, 0, sizeof(*outFile));

    int fd = open(path, O_RDONLY);
    if (fd < 0) return 0;

    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0) {
        close(fd);
        return 0;
    }
    if ((uint64_t)st.st_size > (uint64_t)SIZE_MAX) {
        close(fd);
        return 0;
    }

    size_t fileSize = (size_t)st.st_size;
    void *ptr = mmap(NULL, fileSize, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (ptr == MAP_FAILED) return 0;

    (void)madvise(ptr, fileSize, MADV_SEQUENTIAL);
    outFile->data = (const uint8_t *)ptr;
    outFile->size = fileSize;
    outFile->isMapped = 1;
    return 1;
}

/* Libera el mapeo mmap de un archivo KTX2 y limpia su descriptor. */
void ktx2_mmap_close(Ktx2MappedFile *file) {
    if (!file) return;
    if (file->isMapped && file->data && file->size > 0) {
        munmap((void *)file->data, file->size);
    }
    memset(file, 0, sizeof(*file));
}
