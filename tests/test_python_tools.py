#!/usr/bin/env python3
"""Pruebas unitarias XP para herramientas Python de StreetVulkan."""

import contextlib
import io
import json
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools", "metrics"))

import classify_buildings
import gltf_writer
import material_ids
import photo_plane_importer
import procedural_props
import sector_terrain
import topography_math
import street_wiring
import generate_satellite_ktx2
import estimate_cocomo_fp
import measure_maintainability
import evaluate_iso25040
import audit_iso27001_27034
import audit_iso29119
import audit_iso9001_31000


class TestTopographyMath(unittest.TestCase):
    def test_is_convex(self):
        self.assertTrue(topography_math.is_convex((0, 0), (1, 0), (1, 1)))
        self.assertFalse(topography_math.is_convex((0, 0), (1, 0), (1, -1)))

    def test_point_in_triangle(self):
        a, b, c = (0, 0), (4, 0), (0, 4)
        self.assertTrue(topography_math.point_in_triangle((1, 1), a, b, c))
        self.assertFalse(topography_math.point_in_triangle((3, 3), a, b, c))

    def test_triangulate_square(self):
        square = [(0, 0), (2, 0), (2, 2), (0, 2)]
        tris = topography_math.triangulate_2d(square)
        self.assertEqual(len(tris), 2)

    def test_triangulate_degenerate(self):
        self.assertEqual(topography_math.triangulate_2d([(0, 0), (1, 1)]), [])


class TestMetricsCalculators(unittest.TestCase):
    def test_ifpug_ufp(self):
        ufp = estimate_cocomo_fp.compute_ifpug_ufp({"EI": 2, "EO": 1, "ILF": 1})
        # 2*4 + 1*5 + 1*10 = 23
        self.assertEqual(ufp, 23)

    def test_ifpug_catalog_traceable(self):
        catalog = estimate_cocomo_fp.IFPUG_CATALOG
        self.assertGreater(len(catalog), 0)
        seen_ids = set()
        for entry in catalog:
            self.assertIn(entry["type"], estimate_cocomo_fp.IFPUG_WEIGHTS)
            self.assertTrue(entry["id"])
            self.assertNotIn(entry["id"], seen_ids)
            seen_ids.add(entry["id"])
            self.assertTrue(entry["description"].strip())
            sources = [s.strip() for s in entry["source"].split(",") if s.strip()]
            self.assertGreater(len(sources), 0)
            for rel in sources:
                self.assertTrue(
                    os.path.isfile(os.path.join(ROOT, rel)),
                    f"Archivo fuente inexistente en IFPUG_CATALOG ({entry['id']}): {rel}",
                )
        counts = estimate_cocomo_fp.summarize_ifpug_catalog(catalog)
        self.assertEqual(estimate_cocomo_fp.compute_ifpug_ufp(counts), 153)

    def test_cosmic_processes_traceable(self):
        procs = estimate_cocomo_fp.COSMIC_PROCESSES
        self.assertGreater(len(procs), 0)
        for proc in procs:
            self.assertTrue(proc["id"])
            self.assertTrue(proc["name"])
            self.assertTrue(proc["trigger"])
            self.assertGreater(len(proc["modules"]), 0)
            for rel in proc["modules"]:
                self.assertTrue(
                    os.path.isfile(os.path.join(ROOT, rel)),
                    f"Modulo inexistente en COSMIC_PROCESSES ({proc['id']}): {rel}",
                )
            for movement in ("E", "X", "R", "W"):
                self.assertGreaterEqual(proc[movement], 0)
        self.assertEqual(estimate_cocomo_fp.compute_cosmic_cfp(procs), 39)

    def test_cocomo_ii_nominal(self):
        res = estimate_cocomo_fp.compute_cocomo_ii(10.0)
        self.assertAlmostEqual(res["E"], 1.0997, places=4)
        self.assertGreater(res["PM"], 0.0)
        self.assertGreater(res["TDEV_months"], 0.0)

    def test_cosmic_cfp(self):
        cfp = estimate_cocomo_fp.compute_cosmic_cfp([{"E": 2, "X": 1, "R": 3, "W": 1}])
        self.assertEqual(cfp, 7)

    def test_maintainability_analyzer(self):
        rep = measure_maintainability.analyze_c_file(os.path.join(ROOT, "src", "ped_system.c"))
        self.assertGreater(len(rep["functions"]), 0)
        self.assertGreater(rep["total_lines"], 0)

    def test_maintainability_headers_and_debt_detection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_dir = os.path.join(tmpdir, "src")
            inc_dir = os.path.join(tmpdir, "include")
            os.makedirs(src_dir)
            os.makedirs(inc_dir)

            # Cabecera de terceros que debe excluirse del analisis
            with open(os.path.join(inc_dir, "cgltf.h"), "w", encoding="utf-8") as f:
                f.write("void third_party_huge(int x) {\n" + "    if (x) { x++; }\n" * 30 + "}\n")

            # Cabecera propia con struct, comentario en string, firma multilinea y CC > 20
            hdr_path = os.path.join(inc_dir, "sample_menu.h")
            branches = "\n".join("    if (code == %d) return %d;" % (i, i) for i in range(22))
            with open(hdr_path, "w", encoding="utf-8") as f:
                f.write(
                    "typedef struct {\n"
                    "    int a;\n"
                    "} SampleStruct;\n\n"
                    "static inline int simple_helper(int v) {\n"
                    "    const char *s = \"/* no es comentario */\";\n"
                    "    return s[0] ? v : 0;\n"
                    "}\n\n"
                    "static inline int complex_menu_dispatch(\n"
                    "    int code,\n"
                    "    int mode)\n"
                    "{\n"
                    "    (void)mode;\n"
                    f"{branches}\n"
                    "    return 0;\n"
                    "}\n"
                )

            with open(os.path.join(src_dir, "sample.c"), "w", encoding="utf-8") as f:
                f.write("int ok_fn(void) { return 1; }\n")

            files = measure_maintainability.collect_source_files(tmpdir)
            basenames = {os.path.basename(p) for p in files}
            self.assertEqual(basenames, {"sample.c", "sample_menu.h"})

            rep = measure_maintainability.analyze_c_file(hdr_path)
            func_map = {fn["name"]: fn["cc"] for fn in rep["functions"]}
            self.assertIn("simple_helper", func_map)
            self.assertIn("complex_menu_dispatch", func_map)
            self.assertEqual(len(func_map), 2)
            self.assertGreater(func_map["complex_menu_dispatch"], 20)

            summary = measure_maintainability.evaluate_maintainability(root=tmpdir)
            self.assertTrue(summary["has_debt"])
            self.assertEqual(len(summary["high_cc"]), 1)
            self.assertEqual(summary["high_cc"][0]["name"], "complex_menu_dispatch")

            with contextlib.redirect_stdout(io.StringIO()):
                with mock.patch.object(measure_maintainability, "evaluate_maintainability", return_value=summary):
                    self.assertEqual(measure_maintainability.main([]), 2)
                    self.assertEqual(measure_maintainability.main(["--strict"]), 1)

                clean_summary = dict(summary, has_debt=False, high_cc=[], reasons=[])
                with mock.patch.object(measure_maintainability, "evaluate_maintainability", return_value=clean_summary):
                    self.assertEqual(measure_maintainability.main([]), 0)

    def test_iso25040_exit_code_classification(self):
        self.assertEqual(evaluate_iso25040.classify_exit_code(0), "PASS")
        self.assertEqual(evaluate_iso25040.classify_exit_code(2), "WARN")
        self.assertEqual(evaluate_iso25040.classify_exit_code(1), "FAIL")

    def test_iso27001_27034_security_audit(self):
        res = audit_iso27001_27034.check_security(ROOT)
        self.assertGreater(res["c_files_scanned"], 0)
        self.assertTrue(res["has_wall_wextra"])
        self.assertEqual(res["critical_findings"], [])
        self.assertEqual(res["secret_findings"], [])
        self.assertTrue(res["passed"])

    def test_iso29119_testing_audit(self):
        res = audit_iso29119.evaluate_testing(ROOT)
        self.assertTrue(res["c_test_exists"])
        self.assertTrue(res["py_test_exists"])
        self.assertGreaterEqual(res["c_test_count"], 10)
        self.assertGreaterEqual(res["py_test_count"], 8)
        self.assertTrue(res["passed"])

    def test_iso9001_31000_qms_risk_audit(self):
        res = audit_iso9001_31000.evaluate_qms_and_risk(ROOT)
        self.assertTrue(res["has_metrics_gate"])
        self.assertTrue(res["has_quality_gate"])
        self.assertTrue(res["passed"])


class TestStreetWiring(unittest.TestCase):
    def test_make_utility_pole_3d(self):
        verts = street_wiring.make_utility_pole_3d(10.0, 5.0, 20.0, angle=0.5, has_transformer=False)
        verts_tx = street_wiring.make_utility_pole_3d(10.0, 5.0, 20.0, angle=0.5, has_transformer=True)
        self.assertGreater(len(verts), 0)
        self.assertEqual(len(verts) % 3, 0)
        self.assertGreater(len(verts_tx), len(verts))
        ys = []
        for pos, norm, uv, col, em, mat_id in verts_tx:
            self.assertEqual(len(pos), 3)
            self.assertEqual(len(norm), 3)
            self.assertEqual(len(uv), 2)
            self.assertEqual(len(col), 4)
            self.assertAlmostEqual(col[3], 1.0, places=4)
            self.assertEqual(mat_id, int(material_ids.MatId.STUCCO))
            self.assertTrue(all(math.isfinite(v) for v in (*pos, *norm, *uv, *col, em)))
            ys.append(pos[1])
        self.assertAlmostEqual(max(ys), 5.0 + street_wiring.POLE_HEIGHT, places=2)

    def test_make_catenary_cable_3d(self):
        p0 = (0.0, 10.0, 0.0)
        p1 = (30.0, 10.0, 0.0)
        sag = 0.45
        verts = street_wiring.make_catenary_cable_3d(p0, p1, sag=sag, radius=0.025, segments=8)
        self.assertGreater(len(verts), 0)
        self.assertEqual(len(verts) % 3, 0)
        mid_ys = []
        for pos, norm, uv, col, em, mat_id in verts:
            self.assertAlmostEqual(col[3], 1.0, places=4)
            self.assertEqual(mat_id, int(material_ids.MatId.STUCCO))
            self.assertTrue(all(math.isfinite(v) for v in (*pos, *norm, *uv, *col, em)))
            if abs(pos[0] - 15.0) < 0.1:
                mid_ys.append(pos[1])
        self.assertGreater(len(mid_ys), 0)
        mid_center_y = sum(mid_ys) / len(mid_ys)
        self.assertGreater(10.0 - mid_center_y, 0.35)
        self.assertEqual(street_wiring.make_catenary_cable_3d(p0, p0), [])

    def test_utility_poles_rolcar_json_schema(self):
        json_path = os.path.join(ROOT, "models", "utility_poles_rolcar.json")
        self.assertTrue(os.path.isfile(json_path))
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("poles", data)
        self.assertIn("spans", data)
        poles = data["poles"]
        spans = data["spans"]
        self.assertGreater(len(poles), 0)
        self.assertGreater(len(spans), 0)
        req_pole_keys = {"id", "lat", "lon", "x", "z", "mx", "mz", "angle", "source", "has_transformer"}
        pole_ids = set()
        paseo_poles = 0
        for p in poles:
            self.assertTrue(req_pole_keys.issubset(p.keys()))
            pole_ids.add(p["id"])
            self.assertIn(p["source"], ("osm_real", "osm_street_curb"))
            for k in ("lat", "lon", "x", "z", "angle"):
                self.assertTrue(math.isfinite(float(p[k])))
            if p["mx"] == 0 and p["mz"] == 0 and math.hypot(p["x"] - 971.23, p["z"] - 776.97) <= 180.0:
                paseo_poles += 1
        self.assertGreater(paseo_poles, 0)
        req_span_keys = {"a", "b", "mx", "mz", "cables"}
        for s in spans:
            self.assertTrue(req_span_keys.issubset(s.keys()))
            self.assertIn(s["a"], pole_ids)
            self.assertIn(s["b"], pole_ids)
            self.assertGreaterEqual(int(s["cables"]), 1)


class TestToolFixes(unittest.TestCase):
    def test_export_glb_mesh_roundtrip(self):
        mid = int(material_ids.MatId.STREET)
        # 2 triángulos compartiendo diagonal -> 6 vértices de entrada, 4 únicos tras dedup
        verts = [
            ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0, 1.0), 0.0, mid),
            ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 0.0), (0.0, 1.0, 0.0, 1.0), 0.0, mid),
            ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (0.0, 1.0), (0.0, 0.0, 1.0, 1.0), 0.5, mid),
            ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (0.0, 1.0), (0.0, 0.0, 1.0, 1.0), 0.5, mid),
            ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 0.0), (0.0, 1.0, 0.0, 1.0), 0.0, mid),
            ((1.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 1.0), (1.0, 1.0, 1.0, 1.0), 0.0, mid),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            out_glb = os.path.join(tmpdir, "nested", "tri.glb")
            with contextlib.redirect_stdout(io.StringIO()):
                exported = gltf_writer.export_glb_mesh(out_glb, verts, chunk_coords=(3, -2))
                empty_res = gltf_writer.export_glb_mesh(os.path.join(tmpdir, "empty.glb"), [])
            self.assertEqual(exported, 4)
            self.assertEqual(empty_res, 0)
            with open(out_glb, "rb") as f:
                raw = f.read()
            magic, version, total_len = struct.unpack("<III", raw[:12])
            self.assertEqual(magic, 0x46546C67)
            self.assertEqual(version, 2)
            self.assertEqual(total_len, len(raw))
            json_len, json_type = struct.unpack("<II", raw[12:20])
            self.assertEqual(json_type, 0x4E4F534A)
            meta = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
            self.assertIn("KHR_mesh_quantization", meta["extensionsUsed"])
            self.assertIn("KHR_mesh_quantization", meta["extensionsRequired"])
            prim = meta["meshes"][0]["primitives"][0]
            self.assertEqual(prim["extras"], {"cx": 3, "cz": -2})
            attrs = prim["attributes"]
            for key in ("POSITION", "NORMAL", "TEXCOORD_0", "COLOR_0", "_EMISSION", "_MAT_ID"):
                self.assertIn(key, attrs)
            accs = meta["accessors"]
            self.assertEqual(accs[attrs["POSITION"]]["componentType"], 5126)
            self.assertIn("min", accs[attrs["POSITION"]])
            self.assertIn("max", accs[attrs["POSITION"]])
            self.assertEqual(accs[attrs["NORMAL"]]["componentType"], 5120)
            self.assertTrue(accs[attrs["NORMAL"]]["normalized"])
            self.assertEqual(accs[attrs["TEXCOORD_0"]]["componentType"], 5123)
            self.assertTrue(accs[attrs["TEXCOORD_0"]]["normalized"])
            self.assertEqual(accs[attrs["COLOR_0"]]["componentType"], 5121)
            self.assertTrue(accs[attrs["COLOR_0"]]["normalized"])
            self.assertEqual(accs[attrs["_EMISSION"]]["componentType"], 5126)
            self.assertEqual(accs[attrs["_MAT_ID"]]["componentType"], 5121)
            self.assertFalse(accs[attrs["_MAT_ID"]].get("normalized", False))
            self.assertEqual(accs[prim["indices"]]["componentType"], 5123)
            self.assertEqual(accs[prim["indices"]]["count"], 6)
            for bv in meta["bufferViews"]:
                self.assertEqual(bv["byteOffset"] % 4, 0)
            bin_off = 20 + json_len
            _, bin_type = struct.unpack("<II", raw[bin_off : bin_off + 8])
            self.assertEqual(bin_type, 0x004E4942)
            # Rechazar tuplas legacy de 5 elementos sin mapeo oculto
            legacy_5 = [((0, 0, 0), (0, 1, 0), (0, 0), (1, 1, 1, 0.95), 0.0)] * 3
            with self.assertRaises(ValueError):
                gltf_writer.export_glb_mesh(os.path.join(tmpdir, "legacy.glb"), legacy_5)

    def test_export_glb_uint32_fallback(self):
        import numpy as np
        n_tris = 21846  # 65,538 vértices únicos (> 65,535)
        n_verts = n_tris * 3
        arr = np.zeros(n_verts, dtype=gltf_writer.VERTEX_DISK_DTYPE)
        arr["pos"][:, 0] = np.arange(n_verts, dtype=np.float32) * 0.01
        arr["norm"][:, 1] = 127
        arr["col"][:, 3] = 255
        arr["mat_id"] = int(material_ids.MatId.TERRAIN)
        with tempfile.TemporaryDirectory() as tmpdir:
            out_glb = os.path.join(tmpdir, "large.glb")
            with contextlib.redirect_stdout(io.StringIO()):
                exported = gltf_writer.export_glb_mesh(out_glb, arr)
            self.assertEqual(exported, n_verts)
            with open(out_glb, "rb") as f:
                raw = f.read()
            json_len, _ = struct.unpack("<II", raw[12:20])
            meta = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
            idx_acc = meta["accessors"][meta["meshes"][0]["primitives"][0]["indices"]]
            self.assertEqual(idx_acc["componentType"], 5125)
            self.assertEqual(idx_acc["count"], n_verts)

    def test_export_glb_and_chunks_multi_primitive(self):
        mb = gltf_writer.FastMeshBuilder()
        t = int(material_ids.MatId.TERRAIN)
        # Chunk (0, 0) con triángulo duplicado + Chunk (1, -1)
        mb.add_vertices([
            ((1.0, 0.0, 1.0), (0, 1, 0), (0, 0), (1, 1, 1, 1), 0.0, t),
            ((2.0, 0.0, 1.0), (0, 1, 0), (1, 0), (1, 1, 1, 1), 0.0, t),
            ((1.0, 0.0, 2.0), (0, 1, 0), (0, 1), (1, 1, 1, 1), 0.0, t),
            ((1.0, 0.0, 1.0), (0, 1, 0), (0, 0), (1, 1, 1, 1), 0.0, t),
            ((2.0, 0.0, 1.0), (0, 1, 0), (1, 0), (1, 1, 1, 1), 0.0, t),
            ((1.0, 0.0, 2.0), (0, 1, 0), (0, 1), (1, 1, 1, 1), 0.0, t),
            ((130.0, 0.0, -5.0), (0, 1, 0), (0, 0), (1, 1, 1, 1), 0.0, t),
            ((131.0, 0.0, -5.0), (0, 1, 0), (1, 0), (1, 1, 1, 1), 0.0, t),
            ((130.0, 0.0, -4.0), (0, 1, 0), (0, 1), (1, 1, 1, 1), 0.0, t),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            glb = os.path.join(tmpdir, "sec.glb")
            chk = os.path.join(tmpdir, "chunks.json")
            with contextlib.redirect_stdout(io.StringIO()):
                uniq = gltf_writer.export_glb_and_chunks(glb, chk, mb)
            self.assertEqual(uniq, 6)
            with open(glb, "rb") as f:
                raw = f.read()
            json_len, _ = struct.unpack("<II", raw[12:20])
            meta = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
            prims = meta["meshes"][0]["primitives"]
            self.assertEqual(len(prims), 2)
            coords = {tuple((p["extras"]["cx"], p["extras"]["cz"])) for p in prims}
            self.assertEqual(coords, {(0, 0), (1, -1)})

    def test_export_glb_resets_traffic_lens_indices_after_dedup(self):
        mb = gltf_writer.FastMeshBuilder()
        s = int(material_ids.MatId.STREET)
        mb.add_vertices([
            ((0.0, 0.0, 0.0), (0, 1, 0), (0, 0), (1, 0, 0, 1), 0.0, s),
            ((1.0, 0.0, 0.0), (0, 1, 0), (1, 0), (1, 0, 0, 1), 0.0, s),
            ((0.0, 1.0, 0.0), (0, 1, 0), (0, 1), (1, 0, 0, 1), 0.0, s),
            ((0.0, 0.0, 0.0), (0, 1, 0), (0, 0), (1, 0, 0, 1), 0.0, s),
            ((0.0, 1.0, 0.0), (0, 1, 0), (0, 1), (1, 0, 0, 1), 0.0, s),
            ((1.0, 1.0, 0.0), (0, 1, 0), (1, 1), (1, 0, 0, 1), 0.0, s),
        ])
        meta = [{"id": 1, "lenses": {"red": {"start": 0, "count": 6}}}]
        with tempfile.TemporaryDirectory() as tmpdir:
            with contextlib.redirect_stdout(io.StringIO()):
                gltf_writer.export_glb_and_chunks(
                    os.path.join(tmpdir, "t.glb"),
                    None,
                    mb,
                    traffic_metadata=meta,
                )
        self.assertEqual(meta[0]["lenses"]["red"], {"start": 0, "count": 0})

    def test_split_glb_reader_handles_bytestride_and_validates(self):
        import split_glb_to_sectors
        import numpy as np
        # 3 vértices intercalados con stride = 32 B (28 B útiles + 4 B pad)
        interleaved = np.zeros(3, dtype=[
            ("pos", "<f4", 3), ("norm", "i1", 3), ("pad0", "u1"),
            ("uv", "<u2", 2), ("col", "u1", 4), ("em", "<f4"), ("mat", "u1"), ("pad1", "u1", 3),
        ])
        interleaved["pos"] = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        interleaved["norm"] = [(0, 127, 0)] * 3
        interleaved["col"] = [(255, 128, 0, 255)] * 3
        interleaved["mat"] = int(material_ids.MatId.STREET)
        idx = np.array([0, 1, 2], dtype="<u2")
        buf = interleaved.tobytes() + idx.tobytes()
        gltf_json = {
            "accessors": [
                {"bufferView": 0, "byteOffset": 0, "componentType": 5126, "type": "VEC3", "count": 3},
                {"bufferView": 0, "byteOffset": 12, "componentType": 5120, "type": "VEC3", "normalized": True, "count": 3},
                {"bufferView": 0, "byteOffset": 16, "componentType": 5123, "type": "VEC2", "normalized": True, "count": 3},
                {"bufferView": 0, "byteOffset": 20, "componentType": 5121, "type": "VEC4", "normalized": True, "count": 3},
                {"bufferView": 0, "byteOffset": 24, "componentType": 5126, "type": "SCALAR", "count": 3},
                {"bufferView": 0, "byteOffset": 28, "componentType": 5121, "type": "SCALAR", "count": 3},
                {"bufferView": 1, "byteOffset": 0, "componentType": 5123, "type": "SCALAR", "count": 3},
            ],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": 96, "byteStride": 32},
                {"buffer": 0, "byteOffset": 96, "byteLength": 6},
            ],
        }
        prim = {
            "attributes": {
                "POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2,
                "COLOR_0": 3, "_EMISSION": 4, "_MAT_ID": 5,
            },
            "indices": 6,
            "extras": {"cx": -2, "cz": 4},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            glb_tmp = os.path.join(tmpdir, "interleaved.bin")
            with open(glb_tmp, "wb") as wf:
                wf.write(buf)
            with open(glb_tmp, "rb") as rf:
                cx, cz, arr, out_idx = split_glb_to_sectors._read_prim_to_disk_array(rf, 0, gltf_json, prim)
                self.assertEqual((cx, cz), (-2, 4))
                self.assertEqual(arr["pos"][1].tolist(), [1.0, 0.0, 0.0])
                self.assertEqual(arr["mat_id"].tolist(), [int(material_ids.MatId.STREET)] * 3)
                self.assertEqual(out_idx.tolist(), [0, 1, 2])
                # Rechazar índice uint8 inválido
                gltf_json["accessors"][6]["componentType"] = 5121
                with self.assertRaises(ValueError):
                    split_glb_to_sectors._read_prim_to_disk_array(rf, 0, gltf_json, prim)

    def test_material_ids_mirror_c_header(self):
        import re
        hdr_path = os.path.join(ROOT, "include", "material_ids.h")
        with open(hdr_path, "r", encoding="utf-8") as f:
            hdr = f.read()
        matches = dict(re.findall(r"\b(MAT_[A-Z_]+)\s*=\s*(\d+)", hdr))
        self.assertEqual(int(matches["MAT_ID_COUNT"]), len(material_ids.MatId))
        for member in material_ids.MatId:
            key = f"MAT_{member.name}"
            self.assertIn(key, matches)
            self.assertEqual(int(matches[key]), int(member))

    def test_photo_plane_mtl_explicit_mat_id(self):
        mtl = photo_plane_importer.make_mtl("sample.jpg")
        self.assertIn("d 1.0", mtl)
        self.assertIn(f"# mat_id {int(material_ids.MatId.PHOTO)}", mtl)
        self.assertNotIn("d 1.3", mtl)

    def test_classify_all_buildings_processes_every_polygon(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            models_dir = tmp_path / "models"
            models_dir.mkdir()
            features = []
            for idx in range(3):
                off = idx * 0.001
                features.append({
                    "type": "Feature",
                    "properties": {"building:levels": 2 + idx},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[
                            [-102.296 + off, 21.880],
                            [-102.2959 + off, 21.880],
                            [-102.2959 + off, 21.8801],
                            [-102.296 + off, 21.8801],
                            [-102.296 + off, 21.880],
                        ]],
                    },
                })
            with open(models_dir / "overture_primer_anillo.geojson", "w", encoding="utf-8") as f:
                json.dump({"type": "FeatureCollection", "features": features}, f)

            with contextlib.redirect_stdout(io.StringIO()):
                with mock.patch.object(classify_buildings, "BASE_DIR", tmp_path), \
                     mock.patch.object(classify_buildings, "load_osm_data", return_value=([], [])), \
                     mock.patch.object(classify_buildings, "load_denue_data", return_value=[]):
                    classify_buildings.classify_all_buildings()

            out_path = models_dir / "classified_buildings.json"
            self.assertTrue(out_path.is_file())
            with open(out_path, "r", encoding="utf-8") as f:
                rows = json.load(f)
            self.assertEqual(len(rows), 3)
            self.assertEqual([r["id"] for r in rows], [0, 1, 2])

    def test_make_traffic_signal_3d_planar_lenses(self):
        angle = 0.7
        verts, meta = procedural_props.make_traffic_signal_3d(1, 10, 0, 5.0, 1.0, -3.0, dir_angle=angle)
        nx, ny, nz = math.cos(angle), 0.0, math.sin(angle)
        for pos, norm, uv, col, em, mat_id in verts:
            self.assertAlmostEqual(col[3], 1.0, places=5)
            self.assertEqual(mat_id, int(material_ids.MatId.STREET))
        for lens_name in ("red", "amber", "green"):
            start = meta["lenses"][lens_name]["start"]
            self.assertEqual(meta["lenses"][lens_name]["count"], 6)
            q0 = verts[start + 0][0]
            q1 = verts[start + 1][0]
            q2 = verts[start + 2][0]
            q3 = verts[start + 5][0]
            for axis in range(3):
                self.assertAlmostEqual(q3[axis] - q0[axis], q2[axis] - q1[axis], places=5)
            for q in (q1, q2, q3):
                dot_n = (q[0] - q0[0]) * nx + (q[1] - q0[1]) * ny + (q[2] - q0[2]) * nz
                self.assertAlmostEqual(dot_n, 0.0, places=5)

    def test_generate_terrain_mesh_upward_normals_and_ccw_winding(self):
        # Grid 2x1: celda (0,0) sin trinchera, celda (0,1) con trinchera cercana fuera del subquad
        elev = lambda x, z: 0.01 * x + 0.02 * z
        mg = sector_terrain.create_mesh_grid(0.0, 0.0, 64.0, 32.0, elev, cols=2, rows=1)
        trench_poly = [(33.0, 1.0), (35.0, 1.0), (35.0, 3.0), (33.0, 3.0)]
        trench_spatial = {(0, 0): [(0, 33.0, 1.0, 35.0, 3.0, trench_poly)]}
        with contextlib.redirect_stdout(io.StringIO()):
            verts = sector_terrain.generate_terrain_mesh(
                0.0, 0.0, 64.0, 32.0, mg, trench_spatial, elev,
                cols=2, rows=1, uv_bounds=(0.0, 0.0, 64.0, 32.0),
            )
        self.assertEqual(len(verts) % 3, 0)
        top_tris = 0
        for i in range(0, len(verts), 3):
            p0, n0 = verts[i][0], verts[i][1]
            p1, p2 = verts[i + 1][0], verts[i + 2][0]
            e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
            e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
            cx = e1[1] * e2[2] - e1[2] * e2[1]
            cy = e1[2] * e2[0] - e1[0] * e2[2]
            cz = e1[0] * e2[1] - e1[1] * e2[0]
            dot = cx * n0[0] + cy * n0[1] + cz * n0[2]
            self.assertGreater(dot, 0.0, f"Winding no coincide con normal en tri {i // 3}")
            if abs(n0[1]) > 0.5:
                top_tris += 1
                self.assertGreater(n0[1], 0.9, f"Normal de terreno invertida: {n0}")
        # Al menos 2 tris en celda normal + >1000 sub-tris en celda con trinchera
        self.assertGreater(top_tris, 1000)

    def test_generator_ccw_winding_matches_normals(self):
        import numpy as np
        import bridge_generator
        import procedural_props
        import street_wiring

        def assert_ccw(label, verts):
            if isinstance(verts, tuple):
                verts = verts[0]
            self.assertEqual(len(verts) % 3, 0, label)
            opposed = 0
            checked = 0
            for i in range(0, len(verts), 3):
                p0, n0 = verts[i][0], verts[i][1]
                p1, n1 = verts[i + 1][0], verts[i + 1][1]
                p2, n2 = verts[i + 2][0], verts[i + 2][1]
                e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
                e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
                gx = e1[1] * e2[2] - e1[2] * e2[1]
                gy = e1[2] * e2[0] - e1[0] * e2[2]
                gz = e1[0] * e2[1] - e1[1] * e2[0]
                if gx * gx + gy * gy + gz * gz < 1e-18:
                    continue
                nx = n0[0] + n1[0] + n2[0]
                ny = n0[1] + n1[1] + n2[1]
                nz = n0[2] + n1[2] + n2[2]
                n2 = nx * nx + ny * ny + nz * nz
                if n2 < 1e-12:
                    continue
                g2 = gx * gx + gy * gy + gz * gz
                checked += 1
                if gx * nx + gy * ny + gz * nz < -1e-6 * math.sqrt(g2 * n2):
                    opposed += 1
            self.assertGreater(checked, 0, label)
            self.assertEqual(opposed, 0, f"{label}: {opposed}/{checked} triángulos invertidos")

        class _FlatGrid:
            def get_mesh_height(self, _x, _z):
                return 0.0

        class _SlopedGrid:
            def get_mesh_height(self, x, z):
                return 0.1 * x + 0.05 * z

        poly_pos = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
        poly_neg = list(reversed(poly_pos))
        flat = _FlatGrid()
        slope = _SlopedGrid()

        cases = [
            ("cylinder", procedural_props.make_cylinder(0, 0, 0, 1.0, 3.0, segments=8)),
            ("box", procedural_props.make_box(0, 0, 0, 2, 2, 2)),
            ("icosahedron", procedural_props.make_icosahedron(0, 0, 0, 2.0)),
            ("shadow_disc", procedural_props.make_shadow_disc(0, 0, 0, 2.0)),
            ("grass_patch", procedural_props.make_grass_patch(0, 0, 0, 2.0)),
            ("tree_3d", procedural_props.make_tree_3d(0, 0, 0)),
            ("traffic_signal_3d", procedural_props.make_traffic_signal_3d(1, 1, 0, 0, 0, 0)),
            ("oriented_box_pos", procedural_props.make_oriented_box(0, 0, 0, 4, 2, 1, (1, 0), (0, 1))),
            ("oriented_box_neg", procedural_props.make_oriented_box(0, 0, 0, 4, 2, 1, (1, 0), (0, -1))),
            ("street_plate_pos", procedural_props.make_facade_street_plate_3d(0, 2, 0, 1.2, (1, 0), (0, 1), "AV. LOPEZ")),
            ("street_plate_neg", procedural_props.make_facade_street_plate_3d(0, 2, 0, 1.2, (1, 0), (0, -1), "AV. LOPEZ")),
            ("zebra_crossing", procedural_props.make_zebra_crossing_3d(0, 0, 0, 0, 6)),
            ("stop_sign", procedural_props.make_stop_sign_3d(0, 0, 0, 0)),
            ("fire_hydrant", procedural_props.make_fire_hydrant_3d(0, 0, 0)),
            ("chainlink_fence", procedural_props.make_chainlink_fence_3d((0, 0), (10, 0), 0, 0)),
            ("railing", procedural_props.make_railing_3d((0, 0), (10, 0), 0, 0)),
            ("rolcar_sign", procedural_props.make_rolcar_elevated_sign_3d(0, 0, 0, 0)),
            ("building_res_pos", procedural_props.make_building_3d(poly_pos, 6.0, flat.get_mesh_height, category="residencial")),
            ("building_res_neg", procedural_props.make_building_3d(poly_neg, 6.0, flat.get_mesh_height, category="residencial")),
            ("building_rolcar_pos", procedural_props.make_building_3d(poly_pos, 6.0, flat.get_mesh_height, category="rolcar")),
            ("utility_pole", street_wiring.make_utility_pole_3d(0, 0, 0, 0, has_transformer=True)),
            ("catenary_cable", street_wiring.make_catenary_cable_3d((0, 5, 0), (10, 5, 0))),
            ("ped_bridge", bridge_generator.make_pedestrian_bridge_3d([(0, 0), (20, 0)], mesh_grid=flat)),
            ("civil_bridge", bridge_generator.make_civil_bridge_3d([(0, 0), (20, 0), (40, 0)], mesh_grid=flat)),
            ("civil_bridge_diag_slope", bridge_generator.make_civil_bridge_3d([(0, 0), (20, 5), (40, 20), (60, 25)], mesh_grid=slope)),
            ("ug_pass_straight", bridge_generator.make_underground_pass_3d([(0, 0), (40, 0), (80, 0)], mesh_grid=flat)),
            ("ug_pass_curved_slope", bridge_generator.make_underground_pass_3d([(0, 0), (30, 0), (60, 15), (90, 15)], mesh_grid=slope)),
        ]
        for label, verts in cases:
            assert_ccw(label, verts)

        # civil_bridge en terreno plano no debe emitir costados degenerados de altura nula
        cb_flat = bridge_generator.make_civil_bridge_3d([(0, 0), (20, 0), (40, 0)], mesh_grid=flat)
        degen_cb = 0
        for i in range(0, len(cb_flat), 3):
            p0, p1, p2 = cb_flat[i][0], cb_flat[i + 1][0], cb_flat[i + 2][0]
            e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
            e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
            gx = e1[1] * e2[2] - e1[2] * e2[1]
            gy = e1[2] * e2[0] - e1[0] * e2[2]
            gz = e1[0] * e2[1] - e1[1] * e2[0]
            if gx * gx + gy * gy + gz * gz < 1e-18:
                degen_cb += 1
        self.assertEqual(degen_cb, 0, f"civil_bridge emitió {degen_cb} triángulos degenerados")

        # Verificar sector_0_0.glb (versionado) sin triángulos opuestos a sus normales
        sector_path = os.path.join(ROOT, "models", "sectors", "sector_0_0.glb")
        if os.path.exists(sector_path):
            with open(sector_path, "rb") as f:
                magic, ver, _ = struct.unpack("<III", f.read(12))
                self.assertEqual((magic, ver), (0x46546C67, 2))
                jlen, _ = struct.unpack("<II", f.read(8))
                gltf = json.loads(f.read(jlen).decode("utf-8"))
                f.read(8)
                bin_base = f.tell()
                accessors, bvs = gltf["accessors"], gltf["bufferViews"]
                opposed = 0
                for prim in gltf["meshes"][0]["primitives"]:
                    attrs = prim["attributes"]
                    p_acc, n_acc, i_acc = accessors[attrs["POSITION"]], accessors[attrs["NORMAL"]], accessors[prim["indices"]]
                    p_bv, n_bv, i_bv = bvs[p_acc["bufferView"]], bvs[n_acc["bufferView"]], bvs[i_acc["bufferView"]]
                    f.seek(bin_base + p_bv.get("byteOffset", 0) + p_acc.get("byteOffset", 0))
                    pos = np.fromfile(f, dtype="<f4", count=p_acc["count"] * 3).reshape(-1, 3)
                    f.seek(bin_base + n_bv.get("byteOffset", 0) + n_acc.get("byteOffset", 0))
                    nrm = np.fromfile(f, dtype="i1", count=n_acc["count"] * 3).reshape(-1, 3).astype(np.float32)
                    f.seek(bin_base + i_bv.get("byteOffset", 0) + i_acc.get("byteOffset", 0))
                    i_dt = "<u2" if i_acc["componentType"] == 5123 else "<u4"
                    idx = np.fromfile(f, dtype=i_dt, count=i_acc["count"])
                    tris = idx[: (len(idx) // 3) * 3].reshape(-1, 3)
                    g = np.cross(pos[tris[:, 1]] - pos[tris[:, 0]], pos[tris[:, 2]] - pos[tris[:, 0]])
                    n_sum = nrm[tris[:, 0]] + nrm[tris[:, 1]] + nrm[tris[:, 2]]
                    opposed += int((np.einsum("ij,ij->i", g, n_sum) < 0.0).sum())
                self.assertEqual(opposed, 0, f"sector_0_0.glb tiene {opposed} triángulos invertidos")

    def test_2d_3d_shaders_separated(self):
        frag_3d = Path(ROOT, "shaders", "fragment.frag").read_text(encoding="utf-8")
        self.assertNotIn("if (fragMatId == MAT_HUD)", frag_3d)
        self.assertTrue(Path(ROOT, "shaders", "hud_vertex.vert").is_file())
        self.assertTrue(Path(ROOT, "shaders", "hud_fragment.frag").is_file())
        for name in ("vertex.spv", "fragment.spv", "hud_vertex.spv", "hud_fragment.spv"):
            spv_path = Path(ROOT, "shaders", name)
            self.assertTrue(spv_path.is_file(), f"Falta shader compilado: {name}")
            data = spv_path.read_bytes()
            self.assertGreater(len(data), 16)
            self.assertEqual(len(data) % 4, 0)
            self.assertEqual(struct.unpack_from("<I", data, 0)[0], 0x07230203)

    def test_photo_scene_extractor_ccw_winding(self):
        import numpy as np
        import photo_scene_extractor as pse

        def check_outward(label, lines, center, horiz_only=False):
            verts, faces = [], []
            for ln in lines:
                if ln.startswith("v "):
                    parts = ln.split()
                    verts.append(np.array([float(parts[1]), float(parts[2]), float(parts[3])]))
                elif ln.startswith("f "):
                    parts = ln.split()
                    faces.append((int(parts[1]) - 1, int(parts[2]) - 1, int(parts[3]) - 1))
            c = np.array(center)
            vol = 0.0
            inward = 0
            checked = 0
            for a, b, d in faces:
                p0, p1, p2 = verts[a], verts[b], verts[d]
                g = np.cross(p1 - p0, p2 - p0)
                vol += float(np.dot(p0, np.cross(p1, p2))) / 6.0
                if np.linalg.norm(g) < 1e-12:
                    continue
                m = (p0 + p1 + p2) / 3.0 - c
                if horiz_only:
                    m[1] = 0.0
                checked += 1
                if np.dot(g, m) <= 0.0:
                    inward += 1
            self.assertGreater(checked, 0, label)
            self.assertEqual(inward, 0, f"{label}: {inward}/{checked} caras hacia adentro")
            self.assertGreater(vol, 0.0, f"{label}: volumen firmado negativo ({vol})")

        check_outward("cylinder", pse.make_cylinder(0, 0, 0, 1.0, 2.0, 8, 0.5, 0.5, 0.5)[0], (0, 1, 0), horiz_only=True)
        check_outward("shrub", pse.make_shrub_obj(0, 0, 0, 2.0, 2.0, 0.2, 0.8, 0.2)[0], (0, 1, 0))
        check_outward("bench", pse.make_bench_obj(0, 0, 0, 0.0, 1.5, 0.5, 0.5, 0.5)[0], (0, 0.485, 0))
        check_outward("curb", pse.make_curb_obj(0, 0, 0, 0.0, 2.0, 0.5, 0.5, 0.5)[0], (0, 0.075, 0.075))
        check_outward("box", pse.make_box_obj(0, 0, 0, 0.0, 2.0, 2.0, 0.5, 0.5, 0.5)[0], (0, 1.0, 0))


class TestGenerateSatelliteKtx2(unittest.TestCase):
    def test_bc1_roundtrip_and_solid_color_invariant(self):
        import numpy as np

        rng = np.random.default_rng(42)
        # Gradiente 1D + bloque plano para probar rama c0 == c1
        y, x = np.mgrid[0:16, 0:16]
        rgb = np.stack([
            (x * 16).astype(np.uint8),
            (x * 10).astype(np.uint8),
            (x * 5).astype(np.uint8),
        ], axis=-1)
        rgb[0:4, 0:4] = (120, 130, 140)
        encoded = generate_satellite_ktx2.encode_bc1_image(rgb, strip_rows=8)
        self.assertEqual(len(encoded), 16 * 8)

        # Ningun bloque debe caer en el indice 3 del modo c0 <= c1
        arr = np.frombuffer(encoded, dtype=[("c0", "<u2"), ("c1", "<u2"), ("idx", "<u4")])
        for c0, c1, bits in arr:
            self.assertGreaterEqual(int(c0), int(c1))
            if c0 == c1:
                self.assertEqual(int(bits), 0)

        decoded = generate_satellite_ktx2.decode_bc1_image(encoded, 16, 16)
        mse = float(np.mean((rgb.astype(np.float32) - decoded.astype(np.float32)) ** 2))
        psnr = 10.0 * math.log10((255.0 ** 2) / max(mse, 1e-9))
        self.assertGreater(psnr, 38.0)
        self.assertLessEqual(int(np.abs(rgb[0:4, 0:4].astype(int) - decoded[0:4, 0:4].astype(int)).max()), 4)

        # Ruido con dimensiones impares (padding por borde)
        odd = rng.integers(0, 256, size=(7, 5, 3), dtype=np.uint8)
        odd_enc = generate_satellite_ktx2.encode_bc1_image(odd)
        self.assertEqual(len(odd_enc), 2 * 2 * 8)
        odd_dec = generate_satellite_ktx2.decode_bc1_image(odd_enc, 5, 7)
        self.assertEqual(odd_dec.shape, (7, 5, 3))

    def test_ktx2_header_dfd_and_mip_chain_bc1_and_rgba8(self):
        import numpy as np

        pixels = np.full((12, 8, 4), (100, 150, 200, 255), dtype=np.uint8)
        for fmt_name, expected_fmt, expected_dfd_size, expected_plane in (
            ("bc1", generate_satellite_ktx2.VK_FORMAT_BC1_RGB_SRGB_BLOCK, 44, 8),
            ("rgba8", generate_satellite_ktx2.VK_FORMAT_R8G8B8A8_SRGB, 92, 4),
        ):
            blob = generate_satellite_ktx2.generate_ktx2_from_array(pixels, fmt_name=fmt_name, mipmaps=True)
            self.assertEqual(blob[:12], generate_satellite_ktx2.KTX2_MAGIC)
            fields = struct.unpack_from("<13IQQ", blob, 12)
            vk_fmt, type_size, w, h, depth, layers, faces, levels, supercomp, dfd_off, dfd_len = fields[:11]
            self.assertEqual(vk_fmt, expected_fmt)
            self.assertEqual(type_size, 1)
            self.assertEqual((w, h, depth, layers, faces, supercomp), (8, 12, 0, 0, 1, 0))
            self.assertEqual(levels, 4)  # 8x12 -> 4x6 -> 2x3 -> 1x1
            self.assertEqual(dfd_len, expected_dfd_size)

            dfd_total, word0, ver, blk_size = struct.unpack_from("<IIHH", blob, dfd_off)
            self.assertEqual(dfd_total, expected_dfd_size)
            self.assertEqual(word0, 0)
            self.assertEqual(ver, 2)
            self.assertEqual(blk_size, expected_dfd_size - 4)
            bytes_plane0 = blob[dfd_off + 20]
            self.assertEqual(bytes_plane0, expected_plane)

            prev_off = len(blob)
            for i in range(levels):
                off, length, uncomp = struct.unpack_from("<QQQ", blob, 80 + i * 24)
                self.assertEqual(length, uncomp)
                self.assertEqual(off % 16, 0)
                self.assertLessEqual(off + length, len(blob))
                # Almacenados fisicamente de menor (i=3) a mayor (i=0)
                self.assertLess(off, prev_off)
                prev_off = off

    def test_downsample_mip_linear_strip_equivalence(self):
        import numpy as np

        rng = np.random.default_rng(7)
        rgb = rng.integers(0, 256, size=(10, 14, 3), dtype=np.uint8)
        full = generate_satellite_ktx2.downsample_mip_linear(rgb, strip_rows=256)
        stripped = generate_satellite_ktx2.downsample_mip_linear(rgb, strip_rows=2)
        self.assertEqual(full.shape, (5, 7, 3))
        self.assertTrue(np.array_equal(full, stripped))
        # Casos 1D: H=1 o W=1
        self.assertEqual(generate_satellite_ktx2.downsample_mip_linear(rgb[:1, :, :]).shape, (1, 7, 3))
        self.assertEqual(generate_satellite_ktx2.downsample_mip_linear(rgb[:, :1, :]).shape, (5, 1, 3))


class TestLowRamStreamingPipeline(unittest.TestCase):
    def test_streaming_export_handles_split_blocks_and_sector_bounds(self):
        import tempfile
        import gltf_writer

        def _v(x, y, z):
            return ((x, y, z), (0.0, 1.0, 0.0), (0.0, 0.0), (1.0, 1.0, 1.0, 1.0), 0.0, 0)

        mb = gltf_writer.FastMeshBuilder()
        # Triangulo partido entre bloques (2 + 1) en sector (0, 0) y otro fuera en (2, 0)
        mb.add_vertices([_v(10.0, 0.0, 10.0), _v(20.0, 0.0, 10.0)])
        mb.add_vertices([_v(15.0, 0.0, 20.0), _v(2500.0, 0.0, 10.0), _v(2510.0, 0.0, 10.0), _v(2505.0, 0.0, 20.0)])

        with tempfile.TemporaryDirectory() as tmpdir:
            glb = os.path.join(tmpdir, "sec.glb")
            chk = os.path.join(tmpdir, "chk.json")
            uniq = gltf_writer.export_glb_and_chunks(glb, chk, mb, sector_bounds=(0, 0))
            self.assertEqual(uniq, 3)
            self.assertEqual(mb.vertex_count, 0)
            self.assertTrue(os.path.isfile(glb))
            self.assertTrue(os.path.isfile(chk))
            leftovers = [n for n in os.listdir(tmpdir) if n.endswith(".tmp")]
            self.assertEqual(leftovers, [])
            with open(chk, "r", encoding="utf-8") as cf:
                cdata = json.load(cf)
            self.assertEqual(len(cdata["chunks"]), 1)
            self.assertEqual((cdata["chunks"][0]["cx"], cdata["chunks"][0]["cz"]), (0, 0))

    def test_write_glb_primitives_generator_and_max_bytes_cleanup(self):
        import tempfile
        import numpy as np
        import gltf_writer

        verts = np.zeros(3, dtype=gltf_writer.VERTEX_DISK_DTYPE)
        verts["pos"] = [(0, 0, 0), (1, 0, 0), (0, 0, 1)]
        verts["norm"] = (0, 127, 0)
        idx = np.array([0, 1, 2], dtype="<u2")

        with tempfile.TemporaryDirectory() as tmpdir:
            out_ok = os.path.join(tmpdir, "gen.glb")
            n_bytes, u_v, n_i = gltf_writer.write_glb_primitives(
                out_ok, ((cx, 0, verts, idx, 5123) for cx in (0, 1))
            )
            self.assertGreater(n_bytes, 0)
            self.assertEqual((u_v, n_i), (6, 6))
            self.assertEqual([n for n in os.listdir(tmpdir) if n.endswith(".tmp")], [])

            out_big = os.path.join(tmpdir, "big.glb")
            with self.assertRaises(ValueError):
                gltf_writer.write_glb_primitives(out_big, iter([(0, 0, verts, idx, 5123)]), max_bytes=32)
            self.assertFalse(os.path.exists(out_big))
            self.assertEqual([n for n in os.listdir(tmpdir) if n.endswith(".tmp")], [])

    def test_split_glb_to_sectors_streaming(self):
        import tempfile
        import gltf_writer
        import split_glb_to_sectors

        def _v(x, z):
            return ((x, 0.0, z), (0.0, 1.0, 0.0), (0.0, 0.0), (1.0, 1.0, 1.0, 1.0), 0.0, 0)

        mb = gltf_writer.FastMeshBuilder()
        mb.add_vertices([
            _v(10.0, 10.0), _v(20.0, 10.0), _v(15.0, 20.0),       # sector (0, 0)
            _v(1100.0, 10.0), _v(1110.0, 10.0), _v(1105.0, 20.0), # sector (1, 0)
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            glb_in = os.path.join(tmpdir, "city.glb")
            sec_dir = os.path.join(tmpdir, "sectors")
            manifest_out = os.path.join(tmpdir, "sectors.json")
            gltf_writer.export_glb_and_chunks(glb_in, None, mb)
            manifest = split_glb_to_sectors.split_glb_to_sectors(glb_in, sectors_dir=sec_dir, manifest_out=manifest_out)
            self.assertEqual(manifest["sector_count"], 2)
            self.assertEqual(manifest["total_verts"], 6)
            self.assertTrue(os.path.isfile(os.path.join(sec_dir, "sector_0_0.glb")))
            self.assertTrue(os.path.isfile(os.path.join(sec_dir, "sector_1_0.glb")))
            self.assertEqual([n for n in os.listdir(sec_dir) if n.endswith(".tmp")], [])
            self.assertEqual([n for n in os.listdir(tmpdir) if n.endswith(".tmp")], [])

    def test_parse_osm_file_bbox_and_no_nodes(self):
        import tempfile
        import osm_extractor

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
  <node id="1" lat="21.880" lon="-102.296"><tag k="highway" v="traffic_signals"/></node>
  <node id="2" lat="21.881" lon="-102.296"/>
  <node id="3" lat="21.990" lon="-102.100"><tag k="highway" v="traffic_signals"/></node>
  <node id="4" lat="21.991" lon="-102.100"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/></way>
  <way id="20"><nd ref="3"/><nd ref="4"/><tag k="highway" v="residential"/></way>
</osm>"""
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-8") as tf:
            tf.write(xml)
            xml_path = tf.name
        try:
            res = osm_extractor.parse_osm_file(xml_path, bbox=(-102.30, 21.87, -102.29, 21.89), include_nodes=False)
            nodes, _, highways, signals = res[0], res[1], res[2], res[3]
            self.assertEqual(nodes, {})
            self.assertEqual(len(highways), 1)
            self.assertEqual(len(signals), 1)
        finally:
            os.remove(xml_path)

    def test_sector_v2_validator_and_resume_skip(self):
        import tempfile
        from unittest import mock
        import generate_sector
        import gltf_writer

        with tempfile.TemporaryDirectory() as tmpdir:
            v2_glb = os.path.join(tmpdir, "sector_0_0.glb")
            mb = gltf_writer.FastMeshBuilder()
            mb.add_vertices([
                ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0), (1, 1, 1, 1), 0.0, 0),
                ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0), (1, 1, 1, 1), 0.0, 0),
                ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (0.0, 0.0), (1, 1, 1, 1), 0.0, 0),
            ])
            gltf_writer.export_glb_and_chunks(v2_glb, None, mb)
            self.assertTrue(generate_sector._is_valid_v2_sector_glb(v2_glb))

            bad_glb = os.path.join(tmpdir, "legacy.glb")
            with open(bad_glb, "wb") as bf:
                bf.write(b"not a glb")
            self.assertFalse(generate_sector._is_valid_v2_sector_glb(bad_glb))

            with mock.patch.object(generate_sector, "_load_valid_manifest_sectors", return_value={(0, 0)}):
                with mock.patch("subprocess.run") as run_mock:
                    run_mock.return_value = mock.Mock(returncode=0)
                    rc = generate_sector._run_sectors_isolated(
                        [(0, 0), (-1, -5)], "Test", resume=True, min_avail_mb=1,
                    )
                    self.assertEqual(rc, 0)
                    self.assertEqual(run_mock.call_count, 1)
                    called_cmd = run_mock.call_args[0][0]
                    self.assertIn("-1", called_cmd)
                    self.assertIn("-5", called_cmd)

    def test_download_satellite_zoom_parent_fallback(self):
        import tempfile
        from PIL import Image
        import download_satellite

        with tempfile.TemporaryDirectory() as tmpdir:
            parent_path = os.path.join(tmpdir, "tile_16_10_20.png")
            # Cuatro cuadrantes distintos en el padre para comprobar el recorte exacto
            pimg = Image.new("RGB", (256, 256), (10, 20, 30))
            pimg.paste(Image.new("RGB", (128, 128), (200, 100, 50)), (128, 128))
            pimg.save(parent_path)

            img, used_z = download_satellite._load_tile_with_fallback(tmpdir, 17, 21, 41)
            self.assertEqual(used_z, 16)
            self.assertIsNotNone(img)
            self.assertEqual(img.size, (256, 256))
            r, g, b, a = img.getpixel((128, 128))
            self.assertEqual((r, g, b, a), (200, 100, 50, 255))


if __name__ == "__main__":
    unittest.main()
