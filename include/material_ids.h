/* material_ids.h - Identificadores semánticos de material (MatId)
 *
 * Fuente espejo de tools/material_ids.py y constantes en shaders/vertex.vert y fragment.frag.
 * Almacenados en Vertex::matId (uint8_t, location 5) en lugar del canal alpha.
 */
#ifndef MATERIAL_IDS_H
#define MATERIAL_IDS_H

typedef enum {
    MAT_TERRAIN       = 0,
    MAT_ROOF          = 1,
    MAT_SHADOW        = 2,
    MAT_TREE_TRUNK    = 3,
    MAT_TREE_FOLIAGE  = 4,
    MAT_STREET        = 5,
    MAT_ATLAS         = 6,
    MAT_STUCCO        = 7,
    MAT_METAL_CURTAIN = 8,
    MAT_PHOTO         = 9,
    MAT_CAR           = 10,
    MAT_HUD           = 11,
    MAT_SOLID         = 12,
    MAT_ID_COUNT      = 13
} MatId;

#endif /* MATERIAL_IDS_H */
