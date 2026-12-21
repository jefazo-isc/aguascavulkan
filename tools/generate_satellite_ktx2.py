#!/usr/bin/env python3
"""
generate_satellite_ktx2.py
==========================
Genera una textura KTX 2.0 (BC1_RGB_SRGB_BLOCK por defecto o R8G8B8A8_SRGB)
con cadena completa de mipmaps en espacio lineal a partir de los 4 cuadrantes
satelitales (assets/satellite_{0,1}_{0,1}.png) o de una imagen monolitica.

Uso:
  python3 tools/generate_satellite_ktx2.py
  python3 tools/generate_satellite_ktx2.py --format rgba8 --output assets/satellite.ktx2
  python3 tools/generate_satellite_ktx2.py --input assets/satellite.png --output assets/satellite.ktx2
"""

import argparse
import math
import os
import struct
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

KTX2_MAGIC = b"\xabKTX 20\xbb\r\n\x1a\n"
KTX2_HEADER_SIZE = 80
KTX2_LEVEL_INDEX_ENTRY_SIZE = 24
KTX2_ALIGNMENT = 16

VK_FORMAT_R8G8B8A8_SRGB = 43
VK_FORMAT_BC1_RGB_SRGB_BLOCK = 132

_KHR_DF_MODEL_RGBSDA = 1
_KHR_DF_MODEL_BC1A = 128
_KHR_DF_PRIMARIES_BT709 = 1
_KHR_DF_TRANSFER_SRGB = 2
_KHR_DF_CHANNEL_BC1A_COLOR = 0


def _build_srgb_luts() -> Tuple[np.ndarray, np.ndarray]:
    x = np.arange(256, dtype=np.float32) / 255.0
    srgb_to_lin = np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4).astype(np.float32)

    lin_idx = np.linspace(0.0, 1.0, 4096, dtype=np.float32)
    lin_to_srgb_f = np.where(
        lin_idx <= 0.0031308,
        lin_idx * 12.92,
        1.055 * (np.maximum(lin_idx, 0.0) ** (1.0 / 2.4)) - 0.055,
    )
    lin_to_srgb = np.clip(np.rint(lin_to_srgb_f * 255.0), 0, 255).astype(np.uint8)
    return srgb_to_lin, lin_to_srgb


_SRGB_TO_LIN, _LIN_TO_SRGB = _build_srgb_luts()


def align_up(value: int, alignment: int = KTX2_ALIGNMENT) -> int:
    return (value + (alignment - 1)) & ~(alignment - 1)


def _pad_to_multiple_of_4(rgb: np.ndarray) -> np.ndarray:
    h, w, _ = rgb.shape
    pad_h = (4 - (h % 4)) % 4
    pad_w = (4 - (w % 4)) % 4
    if pad_h == 0 and pad_w == 0:
        return rgb
    return np.pad(rgb, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")


def _to_rgb565(c: np.ndarray) -> np.ndarray:
    r = np.clip(np.rint(c[:, 0] * (31.0 / 255.0)), 0, 31).astype(np.uint16)
    g = np.clip(np.rint(c[:, 1] * (63.0 / 255.0)), 0, 63).astype(np.uint16)
    b = np.clip(np.rint(c[:, 2] * (31.0 / 255.0)), 0, 31).astype(np.uint16)
    return (r << 11) | (g << 5) | b


def _from_rgb565(v: np.ndarray) -> np.ndarray:
    r = (v >> 11) & 31
    g = (v >> 5) & 63
    b = v & 31
    # Replicacion de bits exacta de hardware BC1
    r8 = ((r << 3) | (r >> 2)).astype(np.float32)
    g8 = ((g << 2) | (g >> 4)).astype(np.float32)
    b8 = ((b << 3) | (b >> 2)).astype(np.float32)
    return np.stack([r8, g8, b8], axis=-1)


def _encode_bc1_chunk(rgb_chunk: np.ndarray) -> bytes:
    padded = _pad_to_multiple_of_4(rgb_chunk)
    h, w, _ = padded.shape
    blocks = (
        padded.reshape(h // 4, 4, w // 4, 4, 3)
        .transpose(0, 2, 1, 3, 4)
        .reshape(-1, 16, 3)
        .astype(np.float32)
    )

    lo = blocks.min(axis=1)
    hi = blocks.max(axis=1)
    mean = blocks.mean(axis=1, keepdims=True)
    centered = blocks - mean
    axis = hi - lo

    # Dos iteraciones de potencia sobre la covarianza para ajustar eje principal
    fallback = np.array([1.0, 1.0, 1.0], dtype=np.float32) / math.sqrt(3.0)
    for _ in range(2):
        proj = np.einsum("nkc,nc->nk", centered, axis)
        axis = np.einsum("nk,nkc->nc", proj, centered)
        norm = np.linalg.norm(axis, axis=1, keepdims=True)
        axis = np.where(norm > 1e-6, axis / np.maximum(norm, 1e-6), fallback)

    proj = np.einsum("nkc,nc->nk", centered, axis)
    pmin = proj.min(axis=1, keepdims=True)
    pmax = proj.max(axis=1, keepdims=True)
    c0f = np.clip(mean[:, 0, :] + axis * pmax, 0.0, 255.0)
    c1f = np.clip(mean[:, 0, :] + axis * pmin, 0.0, 255.0)

    inset = (c0f - c1f) / 16.0
    c0f = np.clip(c0f - inset, 0.0, 255.0)
    c1f = np.clip(c1f + inset, 0.0, 255.0)

    c0 = _to_rgb565(c0f)
    c1 = _to_rgb565(c1f)
    swap = c0 < c1
    if np.any(swap):
        tmp = c0[swap].copy()
        c0[swap] = c1[swap]
        c1[swap] = tmp

    p0 = _from_rgb565(c0)
    p1 = _from_rgb565(c1)
    p2 = (2.0 * p0 + p1) / 3.0
    p3 = (p0 + 2.0 * p1) / 3.0
    palette = np.stack([p0, p1, p2, p3], axis=1)

    diff = blocks[:, :, None, :] - palette[:, None, :, :]
    dist2 = np.sum(diff * diff, axis=-1)
    indices = np.argmin(dist2, axis=-1).astype(np.uint32)
    # Si c0 == c1, modo 3-color + transparente: usar indice 0 (opaco exacto)
    indices[c0 == c1] = 0

    shifts = (np.arange(16, dtype=np.uint32) * 2)[None, :]
    bits = np.bitwise_or.reduce(indices << shifts, axis=1)

    out = np.empty(blocks.shape[0], dtype=[("c0", "<u2"), ("c1", "<u2"), ("idx", "<u4")])
    out["c0"] = c0
    out["c1"] = c1
    out["idx"] = bits
    return out.tobytes()


def encode_bc1_image(rgb: np.ndarray, strip_rows: int = 256) -> bytes:
    """Codifica una imagen RGB uint8 (H, W, 3) a bloques BC1 por franjas."""
    if rgb.ndim != 3 or rgb.shape[2] < 3:
        raise ValueError("Se esperaba arreglo HxWx3 (o HxWx4)")
    rgb3 = np.ascontiguousarray(rgb[:, :, :3], dtype=np.uint8)
    h = rgb3.shape[0]
    strip = max(4, strip_rows - (strip_rows % 4))
    chunks = [_encode_bc1_chunk(rgb3[y : min(y + strip, h)]) for y in range(0, h, strip)]
    return b"".join(chunks)


def decode_bc1_image(data: bytes, width: int, height: int) -> np.ndarray:
    """Decodifica bloques BC1 a RGB uint8 (H, W, 3) para verificacion."""
    bw = (width + 3) // 4
    bh = (height + 3) // 4
    expected = bw * bh * 8
    if len(data) != expected:
        raise ValueError(f"Tamano BC1 invalido: {len(data)} != {expected}")
    arr = np.frombuffer(data, dtype=[("c0", "<u2"), ("c1", "<u2"), ("idx", "<u4")])
    c0 = arr["c0"]
    c1 = arr["c1"]
    bits = arr["idx"]

    p0 = _from_rgb565(c0)
    p1 = _from_rgb565(c1)
    is_four_color = c0 > c1
    p2 = np.where(is_four_color[:, None], (2.0 * p0 + p1) / 3.0, 0.5 * (p0 + p1))
    p3 = np.where(is_four_color[:, None], (p0 + 2.0 * p1) / 3.0, 0.0)
    palette = np.stack([p0, p1, p2, p3], axis=1)

    shifts = (np.arange(16, dtype=np.uint32) * 2)[None, :]
    idx = (bits[:, None] >> shifts) & 3
    pixels = np.take_along_axis(palette, np.broadcast_to(idx[:, :, None], (arr.shape[0], 16, 3)), axis=1)
    img = pixels.reshape(bh, bw, 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 3)
    return np.clip(np.rint(img[:height, :width]), 0, 255).astype(np.uint8)


def downsample_mip_linear(rgb: np.ndarray, strip_rows: int = 256) -> np.ndarray:
    """Genera el siguiente nivel mip promediando en espacio lineal sRGB por franjas (baja RAM)."""
    h, w, _ = rgb.shape
    nh = max(1, h // 2)
    nw = max(1, w // 2)
    out = np.empty((nh, nw, 3), dtype=np.uint8)
    if h >= 2 and w >= 2:
        step = max(2, strip_rows - (strip_rows % 2))
        for y0 in range(0, nh * 2, step):
            y1 = min(nh * 2, y0 + step)
            oy0 = y0 // 2
            oy1 = y1 // 2
            lin = _SRGB_TO_LIN[rgb[y0:y1, : nw * 2, :3]]
            avg = lin.reshape(oy1 - oy0, 2, nw, 2, 3).mean(axis=(1, 3))
            idx = np.clip(np.rint(avg * 4095.0), 0, 4095).astype(np.int32)
            out[oy0:oy1] = _LIN_TO_SRGB[idx]
        return out
    if h >= 2:
        lin = _SRGB_TO_LIN[rgb[: nh * 2, :1, :3]]
        avg = lin.reshape(nh, 2, 1, 3).mean(axis=1)
    else:
        lin = _SRGB_TO_LIN[rgb[:1, : nw * 2, :3]]
        avg = lin.reshape(1, nw, 2, 3).mean(axis=2)
    idx = np.clip(np.rint(avg * 4095.0), 0, 4095).astype(np.int32)
    out[:] = _LIN_TO_SRGB[idx]
    return out


def _build_dfd_basic(
    color_model: int,
    texel_block_dim: Tuple[int, int, int, int],
    bytes_plane0: int,
    samples: List[Tuple[int, int, int, int]],
) -> bytes:
    """Construye un Khronos DFD v2 basic descriptor block (24 bytes + 16 bytes/muestra)."""
    block_size = 24 + 16 * len(samples)
    # Word 0: vendorId (bits 0..16) | descriptorType (bits 17..31) = 0
    header = struct.pack(
        "<IHHBBBB4B8B",
        0,  # vendorId + descriptorType
        2,  # versionNumber
        block_size,
        color_model,
        _KHR_DF_PRIMARIES_BT709,
        _KHR_DF_TRANSFER_SRGB,
        0,  # flags
        texel_block_dim[0],
        texel_block_dim[1],
        texel_block_dim[2],
        texel_block_dim[3],
        bytes_plane0, 0, 0, 0, 0, 0, 0, 0,
    )
    sample_bytes = b"".join(
        struct.pack("<HBBBBBBII", bit_off, bit_len, ch_type, 0, 0, 0, 0, 0, upper)
        for bit_off, bit_len, ch_type, upper in samples
    )
    block = header + sample_bytes
    return struct.pack("<I", 4 + len(block)) + block


def build_dfd_bc1_srgb() -> bytes:
    return _build_dfd_basic(
        _KHR_DF_MODEL_BC1A,
        (3, 3, 0, 0),  # 4x4x1 texel block
        8,
        [(0, 63, _KHR_DF_CHANNEL_BC1A_COLOR, 0xFFFFFFFF)],
    )


def build_dfd_rgba8_srgb() -> bytes:
    return _build_dfd_basic(
        _KHR_DF_MODEL_RGBSDA,
        (0, 0, 0, 0),  # 1x1x1 texel
        4,
        [
            (0, 7, 0, 255),   # R
            (8, 7, 1, 255),   # G
            (16, 7, 2, 255),  # B
            (24, 7, 15, 255), # A (KHR_DF_CHANNEL_RGBSDA_ALPHA)
        ],
    )


def build_ktx2_bytes(
    width: int,
    height: int,
    vk_format: int,
    levels_largest_first: List[bytes],
) -> bytes:
    """Empaqueta niveles mip en un contenedor KTX 2.0 conforme a la especificacion."""
    if width <= 0 or height <= 0 or not levels_largest_first:
        raise ValueError("Dimensiones o niveles mip invalidos")
    level_count = len(levels_largest_first)
    if vk_format == VK_FORMAT_BC1_RGB_SRGB_BLOCK:
        dfd = build_dfd_bc1_srgb()
    elif vk_format == VK_FORMAT_R8G8B8A8_SRGB:
        dfd = build_dfd_rgba8_srgb()
    else:
        raise ValueError(f"Formato no soportado: {vk_format}")

    dfd_offset = KTX2_HEADER_SIZE + level_count * KTX2_LEVEL_INDEX_ENTRY_SIZE
    data_start = align_up(dfd_offset + len(dfd), KTX2_ALIGNMENT)

    # KTX 2.0 almacena los niveles fisicamente de menor a mayor (streaming)
    offsets: List[int] = [0] * level_count
    cursor = data_start
    level_blobs = bytearray()
    for level_idx in range(level_count - 1, -1, -1):
        padded_cursor = align_up(cursor, KTX2_ALIGNMENT)
        if padded_cursor > cursor:
            level_blobs.extend(b"\x00" * (padded_cursor - cursor))
            cursor = padded_cursor
        blob = levels_largest_first[level_idx]
        offsets[level_idx] = cursor
        level_blobs.extend(blob)
        cursor += len(blob)

    header = KTX2_MAGIC + struct.pack(
        "<13IQQ",
        vk_format,
        1,  # typeSize
        width,
        height,
        0,  # pixelDepth
        0,  # layerCount (non-array 2D)
        1,  # faceCount
        level_count,
        0,  # supercompressionScheme (none)
        dfd_offset,
        len(dfd),
        0,  # kvdByteOffset
        0,  # kvdByteLength
        0,  # sgdByteOffset
        0,  # sgdByteLength
    )
    level_index = b"".join(
        struct.pack("<QQQ", offsets[i], len(levels_largest_first[i]), len(levels_largest_first[i]))
        for i in range(level_count)
    )
    pad_before_levels = b"\x00" * (data_start - (dfd_offset + len(dfd)))
    return header + level_index + dfd + pad_before_levels + bytes(level_blobs)


def load_source_mosaic(assets_dir: Path, input_path: Optional[Path]) -> np.ndarray:
    if input_path is not None:
        with Image.open(input_path) as im:
            return np.asarray(im.convert("RGBA"), dtype=np.uint8)

    quads = [
        ("satellite_0_0.png", 0, 0),
        ("satellite_1_0.png", 1, 0),
        ("satellite_0_1.png", 0, 1),
        ("satellite_1_1.png", 1, 1),
    ]
    paths = [assets_dir / name for name, _, _ in quads]
    if all(p.is_file() for p in paths):
        with Image.open(paths[0]) as q0:
            q0_arr = np.asarray(q0.convert("RGB"), dtype=np.uint8)
        qh, qw, _ = q0_arr.shape
        mosaic = np.zeros((qh * 2, qw * 2, 3), dtype=np.uint8)
        mosaic[0:qh, 0:qw] = q0_arr
        for name, cx, ry in quads[1:]:
            with Image.open(assets_dir / name) as qim:
                q_arr = np.asarray(qim.convert("RGB"), dtype=np.uint8)
            if q_arr.shape[0] != qh or q_arr.shape[1] != qw:
                raise ValueError(f"Cuadrante {name} ({q_arr.shape[1]}x{q_arr.shape[0]}) difiere de {qw}x{qh}")
            mosaic[ry * qh : (ry + 1) * qh, cx * qw : (cx + 1) * qw] = q_arr
        return mosaic

    mono = assets_dir / "satellite.png"
    if mono.is_file():
        with Image.open(mono) as im:
            return np.asarray(im.convert("RGBA"), dtype=np.uint8)

    raise FileNotFoundError(f"No se encontraron cuadrantes satelitales ni satellite.png en {assets_dir}")


def generate_ktx2_from_array(
    pixels: np.ndarray,
    fmt_name: str = "bc1",
    mipmaps: bool = True,
) -> bytes:
    """Codifica un arreglo RGB/RGBA uint8 en bytes KTX 2.0 con o sin mipmaps."""
    if fmt_name == "bc1":
        vk_format = VK_FORMAT_BC1_RGB_SRGB_BLOCK
        # Evitar copia completa si la entrada ya es RGB uint8 contigua (ahorra ~192 MB en 8K)
        if pixels.dtype == np.uint8 and pixels.shape[2] == 3 and pixels.flags["C_CONTIGUOUS"]:
            cur = pixels
        else:
            cur = np.ascontiguousarray(pixels[:, :, :3], dtype=np.uint8)
    elif fmt_name == "rgba8":
        vk_format = VK_FORMAT_R8G8B8A8_SRGB
        if pixels.shape[2] == 3:
            alpha = np.full((pixels.shape[0], pixels.shape[1], 1), 255, dtype=np.uint8)
            cur = np.concatenate([pixels, alpha], axis=2)
        else:
            cur = np.ascontiguousarray(pixels[:, :, :4], dtype=np.uint8)
    else:
        raise ValueError(f"Formato desconocido: {fmt_name}")

    height, width = cur.shape[0], cur.shape[1]
    levels: List[bytes] = []

    while True:
        if vk_format == VK_FORMAT_BC1_RGB_SRGB_BLOCK:
            levels.append(encode_bc1_image(cur[:, :, :3]))
        else:
            levels.append(cur.tobytes())
        if not mipmaps or (cur.shape[0] == 1 and cur.shape[1] == 1):
            break
        rgb_next = downsample_mip_linear(cur[:, :, :3])
        if vk_format == VK_FORMAT_R8G8B8A8_SRGB:
            alpha = np.full((rgb_next.shape[0], rgb_next.shape[1], 1), 255, dtype=np.uint8)
            cur = np.concatenate([rgb_next, alpha], axis=2)
        else:
            cur = rgb_next

    return build_ktx2_bytes(width, height, vk_format, levels)


def write_bytes_atomic(output_path: Path, data: bytes) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(output_path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, output_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Genera assets/satellite.ktx2 (BC1 o RGBA8).")
    parser.add_argument("--assets-dir", type=Path, default=Path("assets"))
    parser.add_argument("--input", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=Path("assets/satellite.ktx2"))
    parser.add_argument("--format", choices=("bc1", "rgba8"), default="bc1")
    parser.add_argument("--no-mipmaps", action="store_true")
    args = parser.parse_args()

    pixels = load_source_mosaic(args.assets_dir, args.input)
    h, w = pixels.shape[0], pixels.shape[1]
    print(f"[KTX2] Codificando {w}x{h} -> {args.format.upper()} (mipmaps={not args.no_mipmaps})...")
    blob = generate_ktx2_from_array(pixels, fmt_name=args.format, mipmaps=not args.no_mipmaps)
    write_bytes_atomic(args.output, blob)
    print(f"[KTX2] Generado {args.output} ({len(blob) / (1024.0 * 1024.0):.2f} MB)")


if __name__ == "__main__":
    main()
