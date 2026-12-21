#!/usr/bin/env python3
"""
gltf_writer.py - Serializador glTF 2.0 unificado (KHR_mesh_quantization) para StreetVulkan.

- Vértice en disco (SOA, 28 B exactos):
    POSITION   : float32x3           (12 B, componentType=5126, VEC3, min/max exacto)
    NORMAL     : int8x3 normalized   ( 3 B, componentType=5120, VEC3, normalized=True)
    TEXCOORD_0 : uint16x2 normalized ( 4 B, componentType=5123, VEC2, normalized=True)
    COLOR_0    : uint8x4 normalized  ( 4 B, componentType=5121, VEC4, normalized=True)
    _EMISSION  : float32             ( 4 B, componentType=5126, SCALAR)
    _MAT_ID    : uint8 entero        ( 1 B, componentType=5121, SCALAR, normalized=False)
- Deduplicación exacta por chunk (128 m) usando np.unique sobre los 28 B ya cuantizados.
- 1 primitiva glTF por chunk con extras: {"cx": cx, "cz": cz}, AABB en POSITION min/max,
  e índices relativos uint16 (fallback automático a uint32 si unique_verts > 65,535).
- Sin compatibilidad legacy v1 ni mapeo oculto de alpha -> matId.
"""

import os
import json
import shutil
import struct
import numpy as np

try:
    from material_ids import MAT_ID_COUNT
except ImportError:
    from tools.material_ids import MAT_ID_COUNT

CHUNK_SIZE = 128.0
UINT16_MAX_UNIQUE_VERTS = 65535
GLB_MAGIC = 0x46546C67
GLB_CHUNK_JSON = 0x4E4F534A
GLB_CHUNK_BIN = 0x004E4942
KHR_QUANT_EXT = "KHR_mesh_quantization"

# Formato de entrada explícito de 6 campos: (pos, norm, uv, col, em, mat_id)
_VERTEX_INPUT_DTYPE = np.dtype([
    ("pos", "<f4", 3),
    ("norm", "<f4", 3),
    ("uv", "<f4", 2),
    ("col", "<f4", 4),
    ("em", "<f4"),
    ("mat_id", "<i4"),
])

# Formato SOA cuantizado exacto en disco: 12 + 3 + 4 + 4 + 4 + 1 = 28 B
VERTEX_DISK_DTYPE = np.dtype([
    ("pos", "<f4", 3),
    ("norm", "i1", 3),
    ("uv", "<u2", 2),
    ("col", "u1", 4),
    ("em", "<f4"),
    ("mat_id", "u1"),
])
assert VERTEX_DISK_DTYPE.itemsize == 28, f"Expected 28B disk vertex, got {VERTEX_DISK_DTYPE.itemsize}B"
VERTEX_DTYPE = VERTEX_DISK_DTYPE

_VOID_28 = np.dtype((np.void, VERTEX_DISK_DTYPE.itemsize))


def _pad4(n):
    return (4 - (n % 4)) % 4


def quantize_vertices(vlist):
    """Cuantiza una secuencia de 6-tuplas (pos, norm, uv, col, em, mat_id) a 28 B SOA."""
    if isinstance(vlist, np.ndarray):
        if vlist.dtype == VERTEX_DISK_DTYPE:
            return np.ascontiguousarray(vlist)
        if vlist.dtype != _VERTEX_INPUT_DTYPE:
            raise ValueError(f"dtype de vértices no soportado: {vlist.dtype}")
        raw = vlist
    else:
        if not vlist:
            return np.zeros(0, dtype=VERTEX_DISK_DTYPE)
        try:
            raw = np.array(vlist, dtype=_VERTEX_INPUT_DTYPE)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Cada vértice debe ser una 6-tupla explícita (pos, norm, uv, col, em, mat_id); "
                "no se admite formato legacy v1 sin mat_id."
            ) from exc

    n = len(raw)
    if n == 0:
        return np.zeros(0, dtype=VERTEX_DISK_DTYPE)

    mat_ids = raw["mat_id"]
    if np.any(mat_ids < 0) or np.any(mat_ids >= MAT_ID_COUNT):
        bad = int(mat_ids[(mat_ids < 0) | (mat_ids >= MAT_ID_COUNT)][0])
        raise ValueError(f"mat_id fuera de rango [0, {MAT_ID_COUNT - 1}]: {bad}")

    out = np.empty(n, dtype=VERTEX_DISK_DTYPE)

    # POSITION: float32 exacto (normaliza -0.0 -> +0.0 para deduplicación limpia)
    pos = np.nan_to_num(raw["pos"], nan=0.0, posinf=0.0, neginf=0.0).astype("<f4", copy=False)
    pos = pos + np.float32(0.0)
    out["pos"] = pos

    # NORMAL: unitario -> int8x3 normalizado en [-127, 127]
    nrm = np.nan_to_num(raw["norm"], nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32, copy=False)
    lengths = np.linalg.norm(nrm, axis=1, keepdims=True)
    valid = (lengths[:, 0] > 1e-6)
    norm_unit = np.empty_like(nrm)
    norm_unit[valid] = nrm[valid] / lengths[valid]
    norm_unit[~valid] = (0.0, 1.0, 0.0)
    out["norm"] = np.rint(np.clip(norm_unit, -1.0, 1.0) * 127.0).astype(np.int8)

    # TEXCOORD_0: unorm16x2 en [0, 65535]
    uv = np.nan_to_num(raw["uv"], nan=0.0, posinf=1.0, neginf=0.0)
    out["uv"] = np.rint(np.clip(uv, 0.0, 1.0) * 65535.0).astype("<u2")

    # COLOR_0: unorm8x4 RGBA real en [0, 255]
    col = np.nan_to_num(raw["col"], nan=0.0, posinf=1.0, neginf=0.0)
    out["col"] = np.rint(np.clip(col, 0.0, 1.0) * 255.0).astype(np.uint8)

    # _EMISSION: float32 exacto sin escala
    em = np.nan_to_num(raw["em"], nan=0.0, posinf=0.0, neginf=0.0).astype("<f4", copy=False)
    out["em"] = em + np.float32(0.0)

    # _MAT_ID: uint8 entero semántico
    out["mat_id"] = mat_ids.astype(np.uint8)

    return out


def deduplicate_chunk(chunk_verts):
    """Deduplica vértices de un chunk usando np.unique exacto sobre sus 28 B cuantizados."""
    contiguous = np.ascontiguousarray(chunk_verts, dtype=VERTEX_DISK_DTYPE)
    raw_view = contiguous.view(_VOID_28).ravel()
    unique_raw, inverse = np.unique(raw_view, return_inverse=True)
    inverse = inverse.ravel()
    unique_verts = unique_raw.view(VERTEX_DISK_DTYPE)
    if len(unique_verts) <= UINT16_MAX_UNIQUE_VERTS:
        indices = inverse.astype("<u2")
        idx_component_type = 5123  # UNSIGNED_SHORT
    else:
        indices = inverse.astype("<u4")
        idx_component_type = 5125  # UNSIGNED_INT
    return unique_verts, indices, idx_component_type, inverse


class FastMeshBuilder:
    """Acumulador de geometría cuantizada (28 B/vértice) basado en bloques NumPy."""

    def __init__(self, initial_capacity=0):
        del initial_capacity
        self.vtype = VERTEX_DISK_DTYPE
        self._blocks = []
        self.count = 0
        self._flat_cache = None

    @property
    def vertex_count(self):
        return self.count

    @property
    def data(self):
        if self._flat_cache is None:
            if not self._blocks:
                self._flat_cache = np.zeros(0, dtype=self.vtype)
            elif len(self._blocks) == 1:
                self._flat_cache = self._blocks[0]
            else:
                self._flat_cache = np.concatenate(self._blocks)
                self._blocks = [self._flat_cache]
        return self._flat_cache

    def add_vertices(self, vlist):
        if vlist is None or len(vlist) == 0:
            return
        self._flat_cache = None
        arr = quantize_vertices(vlist)
        if len(arr) > 0:
            self._blocks.append(arr)
            self.count += len(arr)

    def clear(self):
        self._blocks.clear()
        self._flat_cache = None
        self.count = 0

    def get_trimmed_array(self):
        return self.data[:self.count]


def _write_array_raw(f, arr):
    """Escribe un ndarray C-contiguo al stream binario sin copiar a bytes de Python."""
    f.write(memoryview(arr.ravel()).cast("B"))


def _remove_quietly(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _write_prim_to_bin(bf, accessors, buffer_views, gltf_prims, bin_cursor,
                       cx, cz, u_verts, indices, idx_ctype):
    """Serializa una primitiva cuantizada directo al archivo .bin temporal y devuelve el nuevo cursor."""
    vcount = len(u_verts)
    icount = len(indices)
    if vcount == 0 or icount == 0:
        return bin_cursor, 0, 0

    pos_arr = np.ascontiguousarray(u_verts["pos"], dtype="<f4")
    nrm_arr = np.ascontiguousarray(u_verts["norm"], dtype="i1")
    uv_arr = np.ascontiguousarray(u_verts["uv"], dtype="<u2")
    col_arr = np.ascontiguousarray(u_verts["col"], dtype="u1")
    em_arr = np.ascontiguousarray(u_verts["em"], dtype="<f4")
    mat_arr = np.ascontiguousarray(u_verts["mat_id"], dtype="u1")
    idx_dtype = "<u2" if idx_ctype == 5123 else "<u4"
    idx_arr = np.ascontiguousarray(indices, dtype=idx_dtype)

    min_pos = [float(pos_arr[:, 0].min()), float(pos_arr[:, 1].min()), float(pos_arr[:, 2].min())]
    max_pos = [float(pos_arr[:, 0].max()), float(pos_arr[:, 1].max()), float(pos_arr[:, 2].max())]

    attr_specs = [
        ("POSITION", pos_arr, 5126, "VEC3", False, min_pos, max_pos, 34962),
        ("NORMAL", nrm_arr, 5120, "VEC3", True, None, None, 34962),
        ("TEXCOORD_0", uv_arr, 5123, "VEC2", True, None, None, 34962),
        ("COLOR_0", col_arr, 5121, "VEC4", True, None, None, 34962),
        ("_EMISSION", em_arr, 5126, "SCALAR", False, None, None, 34962),
        ("_MAT_ID", mat_arr, 5121, "SCALAR", False, None, None, 34962),
    ]

    attrs_dict = {}
    for attr_name, arr, ctype, atype, norm_flag, amin, amax, target in attr_specs:
        b_len = int(arr.nbytes)
        pad = _pad4(b_len)
        bv_idx = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": bin_cursor,
            "byteLength": b_len,
            "target": target,
        })
        acc = {
            "bufferView": bv_idx,
            "byteOffset": 0,
            "componentType": ctype,
            "count": vcount,
            "type": atype,
        }
        if norm_flag:
            acc["normalized"] = True
        if amin is not None and amax is not None:
            acc["min"] = amin
            acc["max"] = amax
        attrs_dict[attr_name] = len(accessors)
        accessors.append(acc)
        _write_array_raw(bf, arr)
        if pad:
            bf.write(b"\x00" * pad)
        bin_cursor += b_len + pad

    idx_blen = int(idx_arr.nbytes)
    idx_pad = _pad4(idx_blen)
    idx_bv = len(buffer_views)
    buffer_views.append({
        "buffer": 0,
        "byteOffset": bin_cursor,
        "byteLength": idx_blen,
        "target": 34963,
    })
    idx_acc = len(accessors)
    accessors.append({
        "bufferView": idx_bv,
        "byteOffset": 0,
        "componentType": idx_ctype,
        "count": icount,
        "type": "SCALAR",
    })
    _write_array_raw(bf, idx_arr)
    if idx_pad:
        bf.write(b"\x00" * idx_pad)
    bin_cursor += idx_blen + idx_pad

    gltf_prims.append({
        "attributes": attrs_dict,
        "indices": idx_acc,
        "mode": 4,
        "extras": {"cx": int(cx), "cz": int(cz)},
    })
    return bin_cursor, vcount, icount


def write_glb_primitives(output_glb, primitives, generator="StreetVulkan v2 Quantized", max_bytes=None):
    """
    Serializador único GLB 2.0 (KHR_mesh_quantization) en streaming (<= 1 chunk en RAM).

    primitives: iterable o generador de (cx, cz, unique_verts_28b, indices_u16_or_u32, idx_component_type)
    Retorna: (total_file_bytes, total_unique_verts, total_indices)
    """
    parent = os.path.dirname(os.path.abspath(output_glb))
    if parent:
        os.makedirs(parent, exist_ok=True)

    pid = os.getpid()
    bin_tmp = f"{output_glb}.{pid}.bin.tmp"
    glb_tmp = f"{output_glb}.{pid}.tmp"
    accessors = []
    buffer_views = []
    gltf_prims = []
    bin_cursor = 0
    total_unique_verts = 0
    total_indices = 0

    try:
        with open(bin_tmp, "wb") as bf:
            for cx, cz, u_verts, indices, idx_ctype in primitives:
                bin_cursor, vc, ic = _write_prim_to_bin(
                    bf, accessors, buffer_views, gltf_prims, bin_cursor,
                    cx, cz, u_verts, indices, idx_ctype,
                )
                total_unique_verts += vc
                total_indices += ic

        if not gltf_prims:
            return 0, 0, 0

        total_bin_len = bin_cursor
        gltf_json = {
            "asset": {"version": "2.0", "generator": generator},
            "extensionsUsed": [KHR_QUANT_EXT],
            "extensionsRequired": [KHR_QUANT_EXT],
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0}],
            "meshes": [{"primitives": gltf_prims}],
            "accessors": accessors,
            "bufferViews": buffer_views,
            "buffers": [{"byteLength": total_bin_len}],
        }

        json_bytes = json.dumps(gltf_json, separators=(",", ":")).encode("utf-8")
        json_pad = _pad4(len(json_bytes))
        if json_pad:
            json_bytes += b" " * json_pad

        total_length = 12 + 8 + len(json_bytes) + 8 + total_bin_len
        if max_bytes is not None and total_length > max_bytes:
            raise ValueError(
                f"CRÍTICO: Archivo {output_glb} supera el límite de {max_bytes / (1024 * 1024):.1f} MB "
                f"({total_length / (1024 * 1024):.2f} MB)"
            )

        with open(glb_tmp, "wb") as gf, open(bin_tmp, "rb") as bf:
            gf.write(struct.pack("<III", GLB_MAGIC, 2, total_length))
            gf.write(struct.pack("<II", len(json_bytes), GLB_CHUNK_JSON))
            gf.write(json_bytes)
            gf.write(struct.pack("<II", total_bin_len, GLB_CHUNK_BIN))
            shutil.copyfileobj(bf, gf, length=1024 * 1024)

        os.replace(glb_tmp, output_glb)
        return total_length, total_unique_verts, total_indices
    finally:
        _remove_quietly(bin_tmp)
        _remove_quietly(glb_tmp)


def _bucket_builder_by_chunk(mesh_builder, sector_bounds=None):
    """Drena mesh_builder bloque por bloque agrupando triángulos en chunks de 128 m sin duplicar toda la malla."""
    buckets = {}
    rem = None
    cx_min = cx_max = cz_min = cz_max = 0
    if sector_bounds is not None:
        sx, sz = sector_bounds
        cx_min, cx_max = sx * 8, (sx + 1) * 8 - 1
        cz_min, cz_max = sz * 8, (sz + 1) * 8 - 1

    # Si _flat_cache existe y no hay bloques, no hay nada que drenar
    while mesh_builder._blocks:
        blk = mesh_builder._blocks.pop(0)
        if len(blk) == 0:
            continue
        cur = blk if rem is None else np.concatenate((rem, blk))
        rem = None
        n_tri = len(cur) // 3
        leftover = len(cur) - n_tri * 3
        if leftover:
            rem = cur[n_tri * 3:].copy()
        if n_tri == 0:
            continue

        tri_view = cur[:n_tri * 3].reshape(n_tri, 3)
        pos3d = tri_view["pos"]
        cent_x = pos3d[:, :, 0].mean(axis=1)
        cent_z = pos3d[:, :, 2].mean(axis=1)
        chunk_x = np.floor(cent_x / CHUNK_SIZE).astype(np.int32)
        chunk_z = np.floor(cent_z / CHUNK_SIZE).astype(np.int32)

        if sector_bounds is not None:
            mask = (chunk_x >= cx_min) & (chunk_x <= cx_max) & (chunk_z >= cz_min) & (chunk_z <= cz_max)
            if not np.any(mask):
                continue
            if not np.all(mask):
                tri_view = tri_view[mask]
                chunk_x = chunk_x[mask]
                chunk_z = chunk_z[mask]

        chunk_keys = (chunk_x.astype(np.int64) << 32) | chunk_z.view(np.uint32).astype(np.int64)
        order = np.argsort(chunk_keys, kind="stable")
        sorted_keys = chunk_keys[order]
        unique_keys, starts, counts = np.unique(sorted_keys, return_index=True, return_counts=True)
        for ukey, st, cnt in zip(unique_keys, starts, counts):
            tri_idx = order[st:st + cnt]
            chunk_slice = np.ascontiguousarray(tri_view[tri_idx].reshape(cnt * 3))
            buckets.setdefault(int(ukey), []).append(chunk_slice)

    mesh_builder.clear()
    return buckets


def _write_json_atomic(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp_path, path)
    finally:
        _remove_quietly(tmp_path)


def export_glb_and_chunks(output_glb, output_chunks, mesh_builder, traffic_metadata=None, sector_bounds=None):
    """
    Agrupa triángulos por chunks de 128 m drenando FastMeshBuilder bloque a bloque,
    deduplica y serializa en streaming 1 primitiva glTF 2.0 por chunk (<= 1 chunk extra en RAM).
    """
    total_verts = mesh_builder.vertex_count
    if total_verts == 0:
        print("[glTF] No hay geometría para exportar.")
        return 0

    n_tri = total_verts // 3
    if n_tri == 0:
        print("[glTF] Advertencia: menos de 3 vértices válidos.")
        return 0

    print(f"[Chunks] Agrupando {n_tri * 3:,} vértices ({n_tri:,} triángulos) en chunks de {CHUNK_SIZE:.0f}m (modo streaming)...")
    buckets = _bucket_builder_by_chunk(mesh_builder, sector_bounds=sector_bounds)
    if not buckets:
        if sector_bounds is not None:
            print(f"[Chunks] Sector {sector_bounds} sin triángulos tras recorte.")
        return 0

    stats = {
        "raw_verts": 0,
        "v_offset": 0,
        "idx_offset": 0,
        "u16_chunks": 0,
        "u32_chunks": 0,
    }
    chunk_meta = []

    def _iter_chunk_primitives():
        for ckey in sorted(buckets.keys()):
            blk_list = buckets.pop(ckey)
            chunk_arr = blk_list[0] if len(blk_list) == 1 else np.concatenate(blk_list)
            del blk_list
            stats["raw_verts"] += len(chunk_arr)

            cx = int(ckey >> 32)
            cz = int(np.uint32(ckey & 0xFFFFFFFF).view(np.int32))
            u_verts, c_indices, idx_ctype, _ = deduplicate_chunk(chunk_arr)
            del chunk_arr

            if idx_ctype == 5123:
                stats["u16_chunks"] += 1
            else:
                stats["u32_chunks"] += 1

            sub_pos = u_verts["pos"]
            chunk_meta.append({
                "cx": cx,
                "cz": cz,
                "start": stats["idx_offset"],
                "count": int(len(c_indices)),
                "vertex_offset": stats["v_offset"],
                "unique_verts": int(len(u_verts)),
                "index_type": "uint16" if idx_ctype == 5123 else "uint32",
                "min_x": round(float(sub_pos[:, 0].min()), 2),
                "min_y": round(float(sub_pos[:, 1].min()), 2),
                "min_z": round(float(sub_pos[:, 2].min()), 2),
                "max_x": round(float(sub_pos[:, 0].max()), 2),
                "max_y": round(float(sub_pos[:, 1].max()), 2),
                "max_z": round(float(sub_pos[:, 2].max()), 2),
            })
            stats["v_offset"] += len(u_verts)
            stats["idx_offset"] += len(c_indices)
            yield (cx, cz, u_verts, c_indices, idx_ctype)

    file_bytes, total_unique, total_indices = write_glb_primitives(output_glb, _iter_chunk_primitives())

    if traffic_metadata:
        # Tras np.unique por chunk, las 6 entradas de cada lente ya no son contiguas en el VBO.
        # Resetear start/count a 0 para que traffic_system.c construya quads procedurales exactos.
        reset_count = 0
        for meta in traffic_metadata:
            for _, lens in meta.get("lenses", {}).items():
                lens["start"] = 0
                lens["count"] = 0
                reset_count += 1
        print(f"[Chunks] {reset_count} lentes de semáforos marcados para quads procedurales (geometría deduplicada).")

    if output_chunks:
        _write_json_atomic(output_chunks, {"chunk_size": CHUNK_SIZE, "chunks": chunk_meta})
        print(f"[Chunks] Exportados {len(chunk_meta)} chunks ({CHUNK_SIZE:.0f}m) → {output_chunks}")

    dedup_pct = (1.0 - (total_unique / float(max(1, stats["raw_verts"])))) * 100.0
    print(
        f"[glTF] Guardado {output_glb}: {file_bytes / (1024 * 1024):.2f} MB | "
        f"{total_unique:,}/{stats['raw_verts']:,} vértices únicos (-{dedup_pct:.1f}%) | "
        f"{total_indices:,} índices ({stats['u16_chunks']} u16, {stats['u32_chunks']} u32)"
    )
    return total_unique


def export_glb_mesh(output_glb, vertices, chunk_coords=(0, 0)):
    """
    Exporta una malla directa (FastMeshBuilder, ndarray estructurado o lista de 6-tuplas)
    en formato glTF 2.0 (KHR_mesh_quantization) deduplicado e indexado.
    """
    if isinstance(vertices, FastMeshBuilder):
        arr = vertices.get_trimmed_array()
    else:
        arr = quantize_vertices(vertices)

    valid_verts = (len(arr) // 3) * 3
    if valid_verts == 0:
        print("[glTF] Advertencia: menos de 3 vértices válidos, omitiendo exportación GLB.")
        return 0

    u_verts, indices, idx_ctype, _ = deduplicate_chunk(arr[:valid_verts])
    cx, cz = chunk_coords
    file_bytes, total_unique, total_indices = write_glb_primitives(
        output_glb,
        [(cx, cz, u_verts, indices, idx_ctype)],
    )
    print(
        f"[glTF] Guardado {output_glb}: {file_bytes / 1024.0:.1f} KB | "
        f"{total_unique:,}/{valid_verts:,} vértices únicos | {total_indices:,} índices "
        f"({'u16' if idx_ctype == 5123 else 'u32'})"
    )
    return total_unique


def export_traffic_signals_json(output_path, signal_metadata_list):
    """Exporta metadatos de semáforos con lenses y fases sincronizadas."""
    with open(output_path, "w", encoding="utf-8") as f:
        for sig in signal_metadata_list:
            if "lenses" not in sig:
                sig["lenses"] = {}
            f.write(json.dumps(sig) + "\n")
    print(f"[Tráfico] Exportados {len(signal_metadata_list)} semáforos a {output_path}")
