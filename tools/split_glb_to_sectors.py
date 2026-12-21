#!/usr/bin/env python3
"""
tools/split_glb_to_sectors.py
Divide un GLB v2 cuantizado (KHR_mesh_quantization) y chunks.json en macro-cuadrantes
modulares de 1024m x 1024m reusando tools/gltf_writer.py, y genera models/sectors.json
ligero (sin chunks[] duplicados y con sector_count exacto).
"""

import os
import sys
import json
import struct
import numpy as np

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

from gltf_writer import (
    CHUNK_SIZE,
    GLB_CHUNK_BIN,
    GLB_CHUNK_JSON,
    GLB_MAGIC,
    KHR_QUANT_EXT,
    VERTEX_DISK_DTYPE,
    deduplicate_chunk,
    write_glb_primitives,
)

MACRO_SIZE = 1024.0
CHUNKS_PER_MACRO = int(MACRO_SIZE // CHUNK_SIZE)  # 8 chunks por lado
MAX_FILE_BYTES = 99 * 1024 * 1024


def _read_prim_to_disk_array(f, bin_offset, gltf_json, prim):
    attrs = prim.get("attributes", {})
    required = ("POSITION", "NORMAL", "TEXCOORD_0", "COLOR_0", "_EMISSION", "_MAT_ID")
    if any(k not in attrs for k in required):
        raise ValueError(
            "GLB de entrada legacy/incompleto: faltan atributos v2 "
            "(POSITION, NORMAL, TEXCOORD_0, COLOR_0, _EMISSION, _MAT_ID)."
        )
    accessors = gltf_json["accessors"]
    bvs = gltf_json["bufferViews"]

    def _load_attr(key, dtype, shape_tail, expected_ctype, expected_type, expected_norm):
        acc = accessors[attrs[key]]
        if (
            acc.get("componentType") != expected_ctype
            or acc.get("type") != expected_type
            or bool(acc.get("normalized", False)) != expected_norm
        ):
            raise ValueError(
                f"Atributo {key} no cumple el formato v2 cuantizado: "
                f"componentType={acc.get('componentType')}, type={acc.get('type')}, "
                f"normalized={acc.get('normalized', False)}"
            )
        bv = bvs[acc["bufferView"]]
        off = bin_offset + bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        count = acc["count"]
        elem_comps = int(np.prod(shape_tail or (1,)))
        item_dt = np.dtype(dtype)
        elem_bytes = elem_comps * item_dt.itemsize
        stride = bv.get("byteStride", 0) or elem_bytes
        if stride < elem_bytes:
            raise ValueError(f"byteStride inválido ({stride} < {elem_bytes}) para {key}")
        f.seek(off)
        if stride == elem_bytes:
            raw = np.fromfile(f, dtype=item_dt, count=count * elem_comps)
        else:
            total_span = (count - 1) * stride + elem_bytes if count > 0 else 0
            buf = f.read(total_span)
            if len(buf) < total_span:
                raise ValueError(f"bufferView truncado leyendo {key}")
            strided = np.lib.stride_tricks.as_strided(
                np.frombuffer(buf, dtype=np.uint8),
                shape=(count, elem_bytes),
                strides=(stride, 1),
            )
            raw = np.frombuffer(np.ascontiguousarray(strided).tobytes(), dtype=item_dt)
        return raw.reshape((count,) + shape_tail) if shape_tail else raw

    pos = _load_attr("POSITION", "<f4", (3,), 5126, "VEC3", False)
    nrm = _load_attr("NORMAL", "i1", (3,), 5120, "VEC3", True)
    uv = _load_attr("TEXCOORD_0", "<u2", (2,), 5123, "VEC2", True)
    col = _load_attr("COLOR_0", "u1", (4,), 5121, "VEC4", True)
    em = _load_attr("_EMISSION", "<f4", (), 5126, "SCALAR", False)
    mat = _load_attr("_MAT_ID", "u1", (), 5121, "SCALAR", False)

    if not (len(pos) == len(nrm) == len(uv) == len(col) == len(em) == len(mat)):
        raise ValueError("Conteos de atributos inconsistentes en primitiva GLB v2.")

    arr = np.empty(len(pos), dtype=VERTEX_DISK_DTYPE)
    arr["pos"] = pos
    arr["norm"] = nrm
    arr["uv"] = uv
    arr["col"] = col
    arr["em"] = em
    arr["mat_id"] = mat

    if "indices" in prim:
        i_acc = accessors[prim["indices"]]
        if i_acc.get("componentType") not in (5123, 5125) or i_acc.get("type") != "SCALAR":
            raise ValueError(
                f"Índices inválidos en GLB v2: componentType={i_acc.get('componentType')}, type={i_acc.get('type')}"
            )
        i_bv = bvs[i_acc["bufferView"]]
        i_off = bin_offset + i_bv.get("byteOffset", 0) + i_acc.get("byteOffset", 0)
        i_dtype = "<u2" if i_acc["componentType"] == 5123 else "<u4"
        i_item_bytes = np.dtype(i_dtype).itemsize
        i_stride = i_bv.get("byteStride", 0) or i_item_bytes
        if i_stride < i_item_bytes:
            raise ValueError(f"byteStride inválido ({i_stride} < {i_item_bytes}) para índices")
        f.seek(i_off)
        if i_stride == i_item_bytes:
            indices = np.fromfile(f, dtype=i_dtype, count=i_acc["count"])
        else:
            count = i_acc["count"]
            total_span = (count - 1) * i_stride + i_item_bytes if count > 0 else 0
            buf = f.read(total_span)
            if len(buf) < total_span:
                raise ValueError("bufferView truncado leyendo índices")
            strided = np.lib.stride_tricks.as_strided(
                np.frombuffer(buf, dtype=np.uint8),
                shape=(count, i_item_bytes),
                strides=(i_stride, 1),
            )
            indices = np.frombuffer(np.ascontiguousarray(strided).tobytes(), dtype=i_dtype)
        if len(indices) > 0 and int(indices.max()) >= len(pos):
            raise ValueError(f"Índice fuera de rango en GLB v2: {int(indices.max())} >= {len(pos)}")
    else:
        indices = np.arange(len(pos), dtype="<u4")

    extras = prim.get("extras", {})
    cx = int(extras.get("cx", 0))
    cz = int(extras.get("cz", 0))
    return cx, cz, arr, indices


def _iter_macro_primitives(f, bin_offset, gltf_json, prims, prim_indices, bounds_acc):
    """Lee, deduplica y cede primitivas de un solo macro-sector sin retener el GLB completo en RAM."""
    for pidx in prim_indices:
        cx, cz, verts, indices = _read_prim_to_disk_array(f, bin_offset, gltf_json, prims[pidx])
        expanded = verts[indices]
        del verts, indices
        u_verts, c_idx, idx_ctype, _ = deduplicate_chunk(expanded)
        del expanded
        bounds_acc["min"] = np.minimum(bounds_acc["min"], u_verts["pos"].min(axis=0))
        bounds_acc["max"] = np.maximum(bounds_acc["max"], u_verts["pos"].max(axis=0))
        yield (cx, cz, u_verts, c_idx, idx_ctype)


def split_glb_to_sectors(glb_in, sectors_dir="models/sectors", manifest_out="models/sectors.json"):
    """Divide un GLB v2 cuantizado en sectores 1024 m procesando un macro-sector a la vez."""
    os.makedirs(sectors_dir, exist_ok=True)
    sector_manifest_list = []
    total_verts = 0
    total_bytes_written = 0

    with open(glb_in, "rb") as f:
        magic, version, _ = struct.unpack("<III", f.read(12))
        if magic != GLB_MAGIC or version != 2:
            raise ValueError(f"{glb_in} no es un GLB v2 válido.")
        chunk0_len, chunk0_type = struct.unpack("<II", f.read(8))
        if chunk0_type != GLB_CHUNK_JSON:
            raise ValueError(f"chunk 0 de {glb_in} no es JSON.")
        gltf_json = json.loads(f.read(chunk0_len).decode("utf-8"))
        if KHR_QUANT_EXT not in gltf_json.get("extensionsRequired", []):
            raise ValueError(
                f"{glb_in} es un GLB legacy sin {KHR_QUANT_EXT}. "
                "Regenera primero con tools/generate_sector.py."
            )
        chunk1_hdr = f.read(8)
        if len(chunk1_hdr) != 8:
            raise ValueError(f"chunk BIN faltante en {glb_in}.")
        _, chunk1_type = struct.unpack("<II", chunk1_hdr)
        if chunk1_type != GLB_CHUNK_BIN:
            raise ValueError(f"chunk 1 de {glb_in} no es BIN.")
        bin_offset = f.tell()

        # Agrupar solo índices de primitiva (pocos KB) antes de leer geometría
        prims = gltf_json["meshes"][0]["primitives"]
        macro_groups = {}
        for pidx, prim in enumerate(prims):
            extras = prim.get("extras", {})
            mx = int(extras.get("cx", 0)) // CHUNKS_PER_MACRO
            mz = int(extras.get("cz", 0)) // CHUNKS_PER_MACRO
            macro_groups.setdefault((mx, mz), []).append(pidx)

        for mx, mz in sorted(macro_groups.keys()):
            bounds_acc = {
                "min": np.array([1e9, 1e9, 1e9], dtype=np.float32),
                "max": np.array([-1e9, -1e9, -1e9], dtype=np.float32),
            }
            sec_rel_path = os.path.join(sectors_dir, f"sector_{mx}_{mz}.glb")
            written_bytes, sec_verts, _ = write_glb_primitives(
                sec_rel_path,
                _iter_macro_primitives(f, bin_offset, gltf_json, prims, macro_groups[(mx, mz)], bounds_acc),
                generator="StreetVulkan Modular Sector v2 (<99MB)",
                max_bytes=MAX_FILE_BYTES,
            )
            total_bytes_written += written_bytes
            total_verts += sec_verts
            sec_min, sec_max = bounds_acc["min"], bounds_acc["max"]

            sector_manifest_list.append({
                "mx": mx,
                "mz": mz,
                "file": sec_rel_path,
                "vert_count": sec_verts,
                "size_mb": round(written_bytes / (1024 * 1024), 2),
                "aabb": {
                    "min_x": round(float(sec_min[0]), 2),
                    "min_y": round(float(sec_min[1]), 2),
                    "min_z": round(float(sec_min[2]), 2),
                    "max_x": round(float(sec_max[0]), 2),
                    "max_y": round(float(sec_max[1]), 2),
                    "max_z": round(float(sec_max[2]), 2),
                },
            })

    # Manifiesto maestro ligero escrito atómicamente (sin chunks[] duplicados)
    manifest_data = {
        "macro_size": MACRO_SIZE,
        "chunk_size": CHUNK_SIZE,
        "sector_count": len(sector_manifest_list),
        "total_verts": total_verts,
        "max_allowed_file_mb": 99.0,
        "sectors": sector_manifest_list,
    }
    tmp_manifest = f"{manifest_out}.{os.getpid()}.tmp"
    try:
        with open(tmp_manifest, "w", encoding="utf-8") as mf:
            json.dump(manifest_data, mf, indent=2)
        os.replace(tmp_manifest, manifest_out)
    finally:
        if os.path.exists(tmp_manifest):
            os.remove(tmp_manifest)

    max_actual_mb = max((s["size_mb"] for s in sector_manifest_list), default=0.0)
    print(f"[División] {len(sector_manifest_list)} sectores escritos | max={max_actual_mb:.2f} MB | total={total_bytes_written / (1024 * 1024):.2f} MB")
    return manifest_data


def main():
    glb_in = "models/aguascalientes_sector1.glb"
    if not os.path.exists(glb_in):
        print(f"Error: {glb_in} no existe.")
        sys.exit(1)
    try:
        split_glb_to_sectors(glb_in)
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
