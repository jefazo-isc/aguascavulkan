#!/usr/bin/env python3
"""Identificadores semánticos de material (MatId) para StreetVulkan.

Fuente espejo de include/material_ids.h y constantes en shaders/*.{vert,frag}.
"""

from enum import IntEnum


class MatId(IntEnum):
    TERRAIN = 0
    ROOF = 1
    SHADOW = 2
    TREE_TRUNK = 3
    TREE_FOLIAGE = 4
    STREET = 5
    ATLAS = 6
    STUCCO = 7
    METAL_CURTAIN = 8
    PHOTO = 9
    CAR = 10
    HUD = 11
    SOLID = 12


MAT_TERRAIN = int(MatId.TERRAIN)
MAT_ROOF = int(MatId.ROOF)
MAT_SHADOW = int(MatId.SHADOW)
MAT_TREE_TRUNK = int(MatId.TREE_TRUNK)
MAT_TREE_FOLIAGE = int(MatId.TREE_FOLIAGE)
MAT_STREET = int(MatId.STREET)
MAT_ATLAS = int(MatId.ATLAS)
MAT_STUCCO = int(MatId.STUCCO)
MAT_METAL_CURTAIN = int(MatId.METAL_CURTAIN)
MAT_PHOTO = int(MatId.PHOTO)
MAT_CAR = int(MatId.CAR)
MAT_HUD = int(MatId.HUD)
MAT_SOLID = int(MatId.SOLID)
MAT_ID_COUNT = len(MatId)
