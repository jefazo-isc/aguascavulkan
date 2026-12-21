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

    def _load_attr(key, dtype, shape_tail):
        acc = accessors[attrs[key]]
        bv = bvs[acc["bufferView"]]
        off = bin_offset + bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        count = acc["count"]
        f.seek(off)
        raw = np.fromfile(f, dtype=dtype, count=count * int(np.prod(shape_tail or (1,))))
        return raw.reshape((count,) + shape_tail) if shape_tail else raw

    pos = _load_attr("POSITION", "<f4", (3,))
    nrm = _load_attr("NORMAL", "i1", (3,))
    uv = _load_attr("TEXCOORD_0", "<u2", (2,))
    col = _load_attr("COLOR_0", "u1", (4,))
    em = _load_attr("_EMISSION", "<f4", ())
    mat = _load_attr("_MAT_ID", "u1", ())

    arr = np.empty(len(pos), dtype=VERTEX_DISK_DTYPE)
    arr["pos"] = pos
    arr["norm"] = nrm
    arr["uv"] = uv
    arr["col"] = col
    arr["em"] = em
    arr["mat_id"] = mat

    if "indices" in prim:
        i_acc = accessors[prim["indices"]]
        i_bv = bvs[i_acc["bufferView"]]
        i_off = bin_offset + i_bv.get("byteOffset", 0) + i_acc.get("byteOffset", 0)
        i_dtype = "<u2" if i_acc["componentType"] == 5123 else "<u4"
        f.seek(i_off)
        indices = np.fromfile(f, dtype=i_dtype, count=i_acc["count"])
    else:
        indices = np.arange(len(pos), dtype="<u4")

    extras = prim.get("extras", {})
    cx = int(extras.get("cx", 0))
    cz = int(extras.get("cz", 0))
    return cx, cz, arr, indices


def main():
    glb_in = "models/aguascalientes_sector1.glb"
    sectors_dir = "models/sectors"
    manifest_out = "models/sectors.json"

    if not os.path.exists(glb_in):
        print(f"Error: {glb_in} no existe.")
        sys.exit(1)

    os.makedirs(sectors_dir, exist_ok=True)

    with open(glb_in, "rb") as f:
        magic, version, _ = struct.unpack("<III", f.read(12))
        if magic != GLB_MAGIC or version != 2:
            print(f"Error: {glb_in} no es un GLB v2 válido.")
            sys.exit(1)
        chunk0_len, _ = struct.unpack("<II", f.read(8))
        gltf_json = json.loads(f.read(chunk0_len).decode("utf-8"))
        if KHR_QUANT_EXT not in gltf_json.get("extensionsRequired", []):
            print(
                f"Error: {glb_in} es un GLB legacy sin {KHR_QUANT_EXT}. "
                "Regenera primero con tools/generate_sector.py."
            )
            sys.exit(1)
        f.read(8)  # chunk1 header
        bin_offset = f.tell()

        prims = gltf_json["meshes"][0]["primitives"]
        macro_groups = {}
        for prim in prims:
            cx, cz, u_verts, indices = _read_prim_to_disk_array(f, bin_offset, gltf_json, prim)
            mx = cx // CHUNKS_PER_MACRO
            mz = cz // CHUNKS_PER_MACRO
            macro_groups.setdefault((mx, mz), []).append((cx, cz, u_verts, indices))

    sector_manifest_list = []
    total_verts = 0
    total_bytes_written = 0

    for mx, mz in sorted(macro_groups.keys()):
        raw_prims = macro_groups[(mx, mz)]
        out_prims = []
        sec_min = np.array([1e9, 1e9, 1e9], dtype=np.float32)
        sec_max = np.array([-1e9, -1e9, -1e9], dtype=np.float32)
        for cx, cz, verts, indices in raw_prims:
            expanded = verts[indices]
            u_verts, c_idx, idx_ctype, _ = deduplicate_chunk(expanded)
            p_min = u_verts["pos"].min(axis=0)
            p_max = u_verts["pos"].max(axis=0)
            sec_min = np.minimum(sec_min, p_min)
            sec_max = np.maximum(sec_max, p_max)
            out_prims.append((cx, cz, u_verts, c_idx, idx_ctype))

        sec_rel_path = f"models/sectors/sector_{mx}_{mz}.glb"
        written_bytes, sec_verts, _ = write_glb_primitives(
            sec_rel_path,
            out_prims,
            generator="StreetVulkan Modular Sector v2 (<99MB)",
            max_bytes=MAX_FILE_BYTES,
        )
        total_bytes_written += written_bytes
        total_verts += sec_verts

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

    # Manifiesto maestro ligero (sin chunks[] duplicados; GLB es fuente única de verdad)
    manifest_data = {
        "macro_size": MACRO_SIZE,
        "chunk_size": CHUNK_SIZE,
        "sector_count": len(sector_manifest_list),
        "total_verts": total_verts,
        "max_allowed_file_mb": 99.0,
        "sectors": sector_manifest_list,
    }
    with open(manifest_out, "w", encoding="utf-8") as f:
        json.dump(manifest_data, f, indent=2)

    max_actual_mb = max((s["size_mb"] for s in sector_manifest_list), default=0.0)
    print(f"[División] {len(sector_manifest_list)} sectores escritos | max={max_actual_mb:.2f} MB | total={total_bytes_written / (1024 * 1024):.2f} MB")


if __name__ == "__main__":
    main()
