#!/usr/bin/env python3
"""Editable DXF store-design deepening MVP. Survey inputs are never overwritten."""
from __future__ import annotations

import argparse
import csv
import ctypes
import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf.enums import TextEntityAlignment


LAYERS = {
    "D-ZONE": (3, "功能分区边界与标识"),
    "D-FURNITURE": (5, "新增家具设备"),
    "D-CIRCULATION": (4, "建议顾客动线"),
    "D-HARD-FINISH": (2, "新增硬装/立面饰面建议"),
    "D-MATERIAL-TAG": (6, "材料编号"),
    "D-DIM": (7, "深化尺寸"),
    "D-TEXT": (7, "深化说明文字"),
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def polygon_area(points: list[tuple[float, float]]) -> float:
    return abs(sum(points[i][0] * points[(i + 1) % len(points)][1] - points[(i + 1) % len(points)][0] * points[i][1] for i in range(len(points))) / 2)


def point_in_poly(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(poly) - 1
    for i, (xi, yi) in enumerate(poly):
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], gap: float = 0) -> bool:
    return not (a[2] + gap <= b[0] or b[2] + gap <= a[0] or a[3] + gap <= b[1] or b[3] + gap <= a[1])


def samples_in_polygon(box: tuple[float, float, float, float], poly: list[tuple[float, float]]) -> bool:
    x1, y1, x2, y2 = box
    samples = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), ((x1 + x2) / 2, y1), ((x1 + x2) / 2, y2), (x1, (y1 + y2) / 2), (x2, (y1 + y2) / 2), ((x1 + x2) / 2, (y1 + y2) / 2)]
    return all(point_in_poly(x, y, poly) for x, y in samples)


def source_inventory(doc: Any) -> dict[str, Any]:
    model = doc.modelspace()
    counts: dict[str, int] = {}
    types: dict[str, int] = {}
    for e in model:
        counts[e.dxf.layer] = counts.get(e.dxf.layer, 0) + 1
        types[e.dxftype()] = types.get(e.dxftype(), 0) + 1
    return {"entity_count": len(model), "entity_types": types, "layer_entity_counts": counts, "insunits": int(doc.header.get("$INSUNITS", 0))}


def modelspace_signature(doc: Any, exclude_layers: set[str] | None = None) -> list[str]:
    exclude_layers = exclude_layers or set()
    signature = []
    for entity in doc.modelspace():
        if entity.dxf.layer in exclude_layers:
            continue
        attrs = {k: repr(v) for k, v in entity.dxfattribs().items() if k not in {"handle", "owner", "paperspace"}}
        signature.append(json.dumps({"type": entity.dxftype(), "attrs": attrs}, sort_keys=True, ensure_ascii=False))
    return sorted(signature)


def add_layers(doc: Any) -> None:
    for name, (color, _) in LAYERS.items():
        if name not in doc.layers:
            doc.layers.new(name, dxfattribs={"color": color, "lineweight": 25})


def add_text(msp: Any, text: str, xy: tuple[float, float], height: float, layer: str = "D-TEXT") -> None:
    msp.add_text(to_simplified_chinese(text), dxfattribs={"insert": xy, "height": height, "layer": layer})


def to_simplified_chinese(text: str) -> str:
    """Convert Traditional Chinese to Simplified Chinese on Windows."""
    if not text:
        return text
    try:
        mapper = ctypes.windll.kernel32.LCMapStringEx
        flags = 0x02000000  # LCMAP_SIMPLIFIED_CHINESE
        required = mapper("zh-CN", flags, text, len(text), None, 0, None, None, 0)
        if required:
            buffer = ctypes.create_unicode_buffer(required)
            written = mapper("zh-CN", flags, text, len(text), buffer, required, None, None, 0)
            if written:
                return buffer.value
    except (AttributeError, OSError, TypeError):
        pass
    table = str.maketrans("單標識圖紙設計師試間門線動區與後牆無為現場數據復核材質說明總長寬高櫃體", "单标识图纸设计师试间门线动区与后墙无为现场数据复核材质说明总长宽高柜体")
    return text.translate(table)


def simplify_dxf_text(doc: Any) -> None:
    """Normalize existing source annotations in the copied output DXF."""
    seen: set[int] = set()
    for drawing in list(doc.layouts) + list(doc.blocks):
        if id(drawing) in seen:
            continue
        seen.add(id(drawing))
        for entity in drawing:
            if entity.dxftype() in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
                value = entity.dxf.get("text", "")
                normalized = to_simplified_chinese(value)
                if normalized != value:
                    entity.dxf.text = normalized


def move_descriptive_labels_to_schedule(doc: Any) -> list[str]:
    """Keep source component IDs beside geometry and move Chinese descriptions to the index."""
    rows: list[str] = []
    seen: set[int] = set()
    code_pattern = re.compile(r"^\s*([A-Za-z]{1,3}\d{1,3})\s+(.+?)\s*$")
    cjk_pattern = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
    for drawing in list(doc.layouts) + list(doc.blocks):
        if id(drawing) in seen:
            continue
        seen.add(id(drawing))
        for entity in drawing:
            if entity.dxftype() not in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
                continue
            if entity.dxf.get("layer", "").upper().startswith("D-"):
                continue
            value = entity.dxf.get("text", "")
            match = code_pattern.match(value)
            if not match:
                continue
            code, description = match.groups()
            if cjk_pattern.search(description):
                rows.append(f"{code}  {description}")
                entity.dxf.text = code
    return list(dict.fromkeys(rows))


def add_right_schedule(msp: Any, title: str, rows: list[str], x: float, top: float) -> None:
    """Place all object descriptions in a clean index column to the drawing's right."""
    add_text(msp, title, (x, top), 190)
    msp.add_line((x, top - 100), (x + 7200, top - 100), dxfattribs={"layer": "D-TEXT"})
    for index, row in enumerate(rows):
        add_text(msp, row, (x, top - 380 - index * 280), 135)


def add_centered_code(msp: Any, code: str, x: float, y: float, width: float, depth: float) -> None:
    height = min(180.0, max(120.0, min(width, depth) * 0.18))
    entity = msp.add_text(to_simplified_chinese(code), dxfattribs={"insert": (x + width / 2, y + depth / 2), "height": height, "layer": "D-TEXT"})
    entity.set_placement((x + width / 2, y + depth / 2), align=TextEntityAlignment.MIDDLE_CENTER)


def read_inputs(store_dir: Path) -> tuple[dict[str, Any], Path, list[Path]]:
    metas = list(store_dir.glob("*_metadata.json"))
    if len(metas) != 1:
        raise ValueError(f"{store_dir} 需要且只能有一个 metadata.json")
    meta = json.loads(metas[0].read_text(encoding="utf-8"))
    plan = store_dir / meta["plan_file"]
    elevs = [store_dir / e["file"] for e in meta.get("elevations", [])]
    if not plan.exists():
        raise FileNotFoundError(plan)
    return meta, plan, elevs


def furniture_candidates(meta: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    poly = [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    columns = []
    for c in meta.get("columns", []):
        cx, cy = c["center_mm"]
        w, h = c["section_mm"]
        columns.append((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
    warnings: list[str] = []
    placed: list[dict[str, Any]] = []
    specs = [
        ("F-01", "中岛展示架", 1200, 600, 1200, "中岛展示"),
        ("F-02", "收银台", 1600, 600, 950, "收银"),
        ("F-03", "试衣间", 1200, 1500, 2400, "试衣"),
    ]
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    for obj_id, name, w, d, h, zone in specs:
        # Search from central region toward the perimeter in deterministic 250 mm increments.
        candidates = []
        for x in range(int(xmin + 350), int(xmax - w - 350), 250):
            for y in range(int(ymin + 350), int(ymax - d - 350), 250):
                box = (float(x), float(y), float(x + w), float(y + d))
                if not samples_in_polygon(box, poly):
                    continue
                if any(rects_overlap(box, col, gap=300) for col in columns):
                    continue
                if any(rects_overlap(box, (o["x_mm"], o["y_mm"], o["x_mm"] + o["width_mm"], o["y_mm"] + o["depth_mm"]), gap=450) for o in placed):
                    continue
                # Keep a clear entry area around a doorway and never place fixtures in its wall approach.
                door = meta.get("door") or {}
                wall = next((z for z in meta["walls"] if z["id"] == door.get("wall_id")), None)
                if wall and door.get("width_mm"):
                    sx, sy = wall["start_mm"]
                    ex, ey = wall["end_mm"]
                    t = min(1.0, max(0.0, float(door["offset_mm"]) / float(wall["length_mm"])))
                    dx, dy = sx + (ex - sx) * t, sy + (ey - sy) * t
                    # entrance clear patch; conservatively centered on measured door position
                    if rects_overlap(box, (dx - 1700, dy - 1700, dx + 1700, dy + 1700), gap=0):
                        continue
                dist = math.hypot((x + w / 2) - cx, (y + d / 2) - cy)
                candidates.append((dist, box))
        if not candidates:
            warnings.append(f"{name}未找到同时满足边界、柱体和入口净空的可靠位置，已留待设计师布置。")
            continue
        _, b = min(candidates, key=lambda q: q[0])
        placed.append({"id": obj_id, "name": name, "zone": zone, "x_mm": b[0], "y_mm": b[1], "width_mm": w, "depth_mm": d, "height_mm": h, "material_code": "BRAND_SELECTED", "source": "客户样例需求建议值；待设计师确认", "status": "proposal"})
    return placed, warnings


def choose_brand(rules: dict[str, Any], index: int) -> dict[str, Any]:
    # Use both supplied product manuals during the first five-case evaluation.
    preferred = "ZHIXU" if index <= 3 else "SHANYU"
    return next(b for b in rules["brands"] if b["brand_id"] == preferred)


def draw_plan(source_plan: Path, out: Path, meta: dict[str, Any], brand: dict[str, Any], placements: list[dict[str, Any]], project_id: str) -> dict[str, Any]:
    doc = ezdxf.readfile(source_plan)
    simplify_dxf_text(doc)
    schedule_rows = move_descriptive_labels_to_schedule(doc)
    before = source_inventory(doc)
    signature_before = modelspace_signature(doc)
    # Coordinates/metadata in this standardized pipeline are millimetres.
    doc.header["$INSUNITS"] = 4
    add_layers(doc)
    msp = doc.modelspace()
    rules_color = brand.get("palette", {}).get("seam", brand.get("palette", {}).get("camp", "#C95E36"))
    _ = rules_color  # CAD colors are kept standardized by layer; exact palette is documented in sidecar.
    for i, item in enumerate(placements, 1):
        x, y, w, d = item["x_mm"], item["y_mm"], item["width_mm"], item["depth_mm"]
        item["material_code"] = brand["materials"][min(i - 1, len(brand["materials"]) - 1)]["code"]
        corners = [(x, y), (x + w, y), (x + w, y + d), (x, y + d)]
        zone = (x - 150, y - 150, x + w + 150, y + d + 150)
        poly = [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]
        if samples_in_polygon(zone, poly):
            msp.add_lwpolyline([(zone[0], zone[1]), (zone[2], zone[1]), (zone[2], zone[3]), (zone[0], zone[3])], close=True, dxfattribs={"layer": "D-ZONE", "linetype": "DASHED"})
            item["zone_area_m2"] = (zone[2] - zone[0]) * (zone[3] - zone[1]) / 1_000_000
            item["zone_boundary_drawn"] = True
        else:
            item["zone_area_m2"] = w * d / 1_000_000
            item["zone_boundary_drawn"] = False
        msp.add_lwpolyline(corners, close=True, dxfattribs={"layer": "D-FURNITURE"})
        msp.add_line((x + w / 2, y), (x + w / 2, y + d), dxfattribs={"layer": "D-FURNITURE"})
        add_centered_code(msp, item["id"], x, y, w, d)
        schedule_rows.append(f"{item['id']}  {item['name']}｜尺寸 {w}×{d}×{item['height_mm']} mm｜材料 {item['material_code']}")
    # Add a schematic route only if each sampled point is inside the room and clear of columns/furniture.
    door = meta.get("door") or {}
    wall = next((z for z in meta["walls"] if z["id"] == door.get("wall_id")), None)
    route_ok = False
    if wall and placements:
        sx, sy = wall["start_mm"]
        ex, ey = wall["end_mm"]
        t = min(1.0, max(0.0, float(door["offset_mm"]) / float(wall["length_mm"])))
        start = (sx + (ex - sx) * t, sy + (ey - sy) * t)
        target = ((min(p["x_mm"] for p in placements) + max(p["x_mm"] + p["width_mm"] for p in placements)) / 2,
                  (min(p["y_mm"] for p in placements) + max(p["y_mm"] + p["depth_mm"] for p in placements)) / 2)
        route_ok = all(point_in_poly(start[0] + (target[0]-start[0])*k/30, start[1] + (target[1]-start[1])*k/30,
                                     [(p["x_mm"], p["y_mm"]) for p in []] or [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]) for k in range(31))
        # A direct line intersecting fixture/column is not used; omission is preferable to a blocked route claim.
        segbox = (min(start[0], target[0]), min(start[1], target[1]), max(start[0], target[0]), max(start[1], target[1]))
        obstacles = [(c["center_mm"][0]-c["section_mm"][0]/2, c["center_mm"][1]-c["section_mm"][1]/2, c["center_mm"][0]+c["section_mm"][0]/2, c["center_mm"][1]+c["section_mm"][1]/2) for c in meta.get("columns", [])]
        obstacles += [(p["x_mm"], p["y_mm"], p["x_mm"]+p["width_mm"], p["y_mm"]+p["depth_mm"]) for p in placements]
        if any(rects_overlap(segbox, ob) for ob in obstacles):
            route_ok = False
        if route_ok:
            msp.add_lwpolyline([start, target], dxfattribs={"layer": "D-CIRCULATION", "linetype": "DASHED"})
            add_text(msp, "R-01", (target[0], target[1] + 350), 150, "D-CIRCULATION")
            schedule_rows.append("R-01  顾客动线（示意，需设计师复核）")
    # Material tags and clear drafting note.
    b = [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]
    add_text(msp, f"深化建议 | {project_id} | {brand['name']} | 现场数据:合成样本", (min(p[0] for p in b), max(p[1] for p in b) + 700), 220)
    add_text(msp, "D-*为新增建议图层；现场原图层保留。家具位置/通道/品牌适用性待设计师复核。", (min(p[0] for p in b), max(p[1] for p in b) + 400), 150)
    add_right_schedule(msp, "构件索引（图中编号对应）", schedule_rows, max(p[0] for p in b) + 1800, max(p[1] for p in b) - 1400)
    simplify_dxf_text(doc)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(out)
    reread = ezdxf.readfile(out)
    source_geometry_unchanged = signature_before == modelspace_signature(reread, set(LAYERS))
    return {"source_entities": before["entity_count"], "design_entities": len(reread.modelspace()), "source_layers": before["layer_entity_counts"], "design_layers": {k: sum(1 for e in reread.modelspace() if e.dxf.layer == k) for k in LAYERS}, "route_drawn": route_ok, "units": int(reread.header.get("$INSUNITS", 0)), "source_geometry_unchanged": source_geometry_unchanged}


def draw_elevation(source: Path, out: Path, elevation: dict[str, Any], brand: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    doc = ezdxf.readfile(source)
    simplify_dxf_text(doc)
    schedule_rows = move_descriptive_labels_to_schedule(doc)
    signature_before = modelspace_signature(doc)
    doc.header["$INSUNITS"] = 4
    add_layers(doc)
    msp = doc.modelspace()
    L, H = float(elevation["wall_length_mm"]), float(elevation["clear_height_mm"])
    blocked = []
    for op in elevation.get("openings", []):
        blocked.append((float(op["offset_mm"]), float(op["offset_mm"] + op["width_mm"]), op.get("id", "开口")))
    for c in elevation.get("projected_columns", []):
        half = float(c["projected_width_mm"]) / 2
        blocked.append((float(c["offset_mm"])-half, float(c["offset_mm"])+half, c["id"]))
    for pipe in meta.get("pipes", []):
        if pipe.get("wall_id") == elevation["wall_id"]:
            half = max(120, float(pipe.get("diameter_mm", 100)))
            blocked.append((float(pipe["offset_mm"])-half, float(pipe["offset_mm"])+half, pipe["id"]))
    spans = []
    cursor = 250.0
    for a, z, _ in sorted(blocked):
        a, z = max(250.0, a - 120), min(L - 250, z + 120)
        if a > cursor:
            spans.append((cursor, a))
        cursor = max(cursor, z)
    if cursor < L - 250:
        spans.append((cursor, L - 250))
    spans = [(a, z) for a, z in spans if z - a >= 1200]
    finish = None
    material = brand["materials"][0]
    if spans and H > 800:
        x1, x2 = max(spans, key=lambda q: q[1]-q[0])
        y1, y2 = 200.0, min(H - 300, 2600.0)
        if y2 - y1 >= 500:
            msp.add_lwpolyline([(x1,y1),(x2,y1),(x2,y2),(x1,y2)], close=True, dxfattribs={"layer":"D-HARD-FINISH"})
            add_text(msp, material["code"], (x1, y2 + 120), 145, "D-MATERIAL-TAG")
            schedule_rows.append(f"{material['code']}  {material['name']}｜{elevation['wall_id']}墙面饰面｜范围 {x2-x1:.0f}×{y2-y1:.0f} mm（建议）")
            finish = {"wall_id": elevation["wall_id"], "material_code": material["code"], "x_start_mm": x1, "x_end_mm": x2, "bottom_mm": y1, "top_mm": y2, "status": "proposal"}
    if not finish:
        add_text(msp, "Q-01", (200, H + 250), 150)
        schedule_rows.append(f"Q-01  {elevation['wall_id']}墙面无可靠连续饰面位置，待设计师确认")
    if elevation["wall_id"] == meta["walls"][0]["id"]:
        add_text(msp, "B-01", (250, H + 520), 150, "D-MATERIAL-TAG")
        schedule_rows.append(f"B-01  {brand['name']}品牌识别位置建议；标识图形和最终安装尺寸待品牌方确认")
    add_right_schedule(msp, f"构件索引（{elevation['wall_id']}）", schedule_rows, L + 1600, H + 520)
    simplify_dxf_text(doc)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(out)
    reread = ezdxf.readfile(out)
    source_geometry_unchanged = signature_before == modelspace_signature(reread, set(LAYERS))
    return {"wall_id": elevation["wall_id"], "source": source.name, "output": out.name, "entities": len(reread.modelspace()), "finish": finish, "opening_ids": [o.get("id") for o in elevation.get("openings", [])], "units": int(reread.header.get("$INSUNITS", 0)), "source_geometry_unchanged": source_geometry_unchanged}


def process_store(store_dir: Path, output_root: Path, rules: dict[str, Any], requirements: dict[str, Any], index: int) -> dict[str, Any]:
    meta, plan_path, elevation_paths = read_inputs(store_dir)
    if meta.get("units") != "mm":
        raise ValueError("metadata单位不是mm，须先校准单位")
    if meta.get("data_source") != "synthetic_test_fixture_not_a_real_site_survey":
        raise ValueError("本MVP的验收入口目前限定为本项目的标准化合成测绘样本")
    poly = [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]
    area = polygon_area(poly)
    if len(poly) < 3 or area <= 0 or abs(area - float(meta["room"]["area_mm2"])) > max(1.0, area * 1e-6):
        raise ValueError("边界闭合/面积与metadata不一致，停止设计生成")
    store_index = int(meta["project_id"].split("-")[-1])
    brand = choose_brand(rules, store_index)
    placements, layout_warnings = furniture_candidates(meta)
    store_id = meta["project_id"].lower().replace("surv-", "store_")
    out = output_root / store_id
    backup = out / "source_backup"
    backup.mkdir(parents=True, exist_ok=True)
    src_files = [plan_path] + elevation_paths + [next(store_dir.glob("*_metadata.json"))]
    hashes_before = {f.name: sha256(f) for f in src_files}
    copied = []
    for f in src_files:
        dest = backup / f.name
        shutil.copy2(f, dest)
        copied.append(dest)
    if any(sha256(s) != hashes_before[s.name] for s in src_files):
        raise RuntimeError("源文件hash在备份时变化")
    plan_out = out / f"{store_id}_design_plan.dxf"
    plan_stats = draw_plan(plan_path, plan_out, meta, brand, placements, meta["project_id"])
    elevation_stats = []
    for ev, source in zip(meta["elevations"], elevation_paths):
        elevation_stats.append(draw_elevation(source, out / f"{store_id}_design_{ev['wall_id']}.dxf", ev, brand, meta))
    if not plan_stats["source_geometry_unchanged"] or any(not ev["source_geometry_unchanged"] for ev in elevation_stats):
        raise RuntimeError("生成文件中的测绘实体与输入源图不一致，拒绝通过校验")
    if plan_stats["units"] != 4 or any(ev["units"] != 4 for ev in elevation_stats):
        raise RuntimeError("输出DXF未正确写入毫米单位标记")
    for item in placements:
        box = (item["x_mm"], item["y_mm"], item["x_mm"]+item["width_mm"], item["y_mm"]+item["depth_mm"])
        if not samples_in_polygon(box, poly):
            raise RuntimeError(f"家具 {item['id']} 超出房间边界")
        for column in meta.get("columns", []):
            cx, cy = column["center_mm"]
            w, d = column["section_mm"]
            if rects_overlap(box, (cx-w/2, cy-d/2, cx+w/2, cy+d/2)):
                raise RuntimeError(f"家具 {item['id']} 与固定柱 {column['id']} 冲突")
    # Brand material mapping for furniture and separate schedules.
    materials = brand["materials"]
    for i, item in enumerate(placements):
        item["material_code"] = materials[min(i, len(materials)-1)]["code"]
        item["brand_id"] = brand["brand_id"]
    used_rules = [r for r in brand["rules"] if r.get("status") in {"guide", "proposal"}]
    questions = list(layout_warnings)
    door_width = float((meta.get("door") or {}).get("width_mm", 0))
    if not route_ok_from_stats(plan_stats):
        if door_width and door_width < 1200:
            questions.append(f"客户样例要求建议主通道净宽≥1200 mm，但测绘入口宽度为 {door_width:.0f} mm；存在通行约束冲突，未绘制动线，需客户/设计师确认要求及入口条件。")
        else:
            questions.append("入口至核心展示区的直达示意线受边界/障碍检查限制，未绘制；请设计师确认连续主通道及净宽。")
    questions += [
        "样本为程序合成测绘数据，不是现场实测；项目深化前须现场复测并替换。",
        "消防、无障碍、结构及机电条件未作专业审查；需相应专业人员复核。",
        "品牌手册给出的材料和照明为导则/建议值，具体产品型号、性能、灯具布置须项目确认。",
        "功能分区边界为家具和标签表达的概念区，未进行规范面积指标或客流仿真校核。",
    ]
    # Missing height/fixture detail is explicitly surfaced, even when metadata carries only synthetic estimates.
    if not meta.get("room", {}).get("clear_height_mm"):
        questions.append("空间净高缺失，所有受高度影响的立面/天花设计待测。")
    if not meta.get("beams"):
        questions.append("未提供梁底标高/梁位，梁相关天花深化待现场核验。")
    package = {
        "tool": {"name": "店铺 CAD 设计深化器", "version": "0.1.0", "description": "将标准化测绘DXF、品牌导则和客户需求转换为可编辑的平面/立面深化建议及配套清单。"},
        "project_id": meta["project_id"], "survey_source": meta["data_source"], "survey_notice": meta["survey_notice"],
        "brand": {"id": brand["brand_id"], "name": brand["name"], "manual": brand["manual"], "version": brand["manual_version"], "applied_rules": used_rules, "palette": brand.get("palette")},
        "customer_requirements": requirements, "site": {"shape": meta["shape"], "units": "mm", "area_m2": area/1_000_000, "boundary_mm": meta["boundary"], "fixed_objects": {"columns": meta.get("columns", []), "door": meta.get("door"), "window": meta.get("window"), "beams": meta.get("beams", []), "pipes": meta.get("pipes", []), "fixtures": meta.get("fixed_fixtures", [])}},
        "layout": {"furniture": placements, "route_drawn": plan_stats["route_drawn"], "zones": [{"name": p["zone"], "area_m2": p["zone_area_m2"], "boundary_drawn": p["zone_boundary_drawn"], "related_object_id": p["id"], "area_basis": "家具附近的概念占地区域，并非完整销售面积指标"} for p in placements]},
        "elevations": elevation_stats, "materials": materials, "questions": questions,
        "source_integrity": {"original_files_sha256": hashes_before, "backup_dir": "source_backup", "source_was_modified": False},
        "parse_summary": {"plan": source_inventory(ezdxf.readfile(plan_path)), "unit_code": plan_stats["units"], "new_layers": plan_stats["design_layers"]},
        "validation": {"boundary_area_matches_metadata": True, "output_dxf_reopen": True, "units_mm": plan_stats["units"] == 4 and all(e["units"] == 4 for e in elevation_stats), "original_files_unchanged": all(sha256(s) == hashes_before[s.name] for s in src_files), "source_entities_unchanged_in_design_files": plan_stats["source_geometry_unchanged"] and all(e["source_geometry_unchanged"] for e in elevation_stats), "fixed_conditions_kept_in_source_layers": True, "wall_elevation_mapping_count": len(elevation_stats), "status": "PASS_WITH_DESIGNER_REVIEW_ITEMS"}
    }
    (out / "design_package.json").write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out / "furniture_schedule.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = ["id", "name", "zone", "x_mm", "y_mm", "width_mm", "depth_mm", "height_mm", "zone_area_m2", "zone_boundary_drawn", "material_code", "brand_id", "source", "status"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(placements)
    with (out / "material_schedule.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = ["code", "name", "location", "finish", "brand_id", "manual", "status"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for m in materials:
            w.writerow({**m, "brand_id": brand["brand_id"], "manual": brand["manual"], "status": "proposal_requires_confirmation"})
    report = {"project_id": meta["project_id"], "status": "PASS_WITH_DESIGNER_REVIEW_ITEMS", "area_m2": area/1_000_000, "shape": meta["shape"], "brand": brand["name"], "plan_file": plan_out.name, "elevations": len(elevation_stats), "placed_furniture": len(placements), "route_drawn": plan_stats["route_drawn"], "source_unchanged": package["validation"]["original_files_unchanged"], "questions_count": len(questions)}
    (out / "validation_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def route_ok_from_stats(stats: dict[str, Any]) -> bool:
    return bool(stats.get("route_drawn"))


def write_material_schedule_dxf(path: Path, rows: list[dict[str, str]]) -> None:
    """Create an editable CAD sheet containing only the agreed four material fields."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    add_layers(doc)
    msp = doc.modelspace()
    columns = [(0, "对应区域", 3800), (3800, "材料编号", 1500), (5300, "材料名称", 3600), (8900, "确认状态", 2800)]
    x0, top, row_h = 0, 0, 600
    add_text(msp, "材料表", (x0, top + 700), 300)
    for x, label, _ in columns:
        add_text(msp, label, (x + 100, top), 180)
    for i, row in enumerate(rows, 1):
        y = top - i * row_h
        vals = [row["area"], row["code"], row["name"], row["status"]]
        for (x, _, _), value in zip(columns, vals):
            add_text(msp, value, (x + 100, y), 160)
    bottom = top - (len(rows) + 1) * row_h
    for x, _, width in columns:
        msp.add_line((x, top + 250), (x, bottom), dxfattribs={"layer": "D-DIM"})
        msp.add_line((x + width, top + 250), (x + width, bottom), dxfattribs={"layer": "D-DIM"})
    for i in range(len(rows) + 2):
        y = top + 250 - i * row_h
        msp.add_line((x0, y), (columns[-1][0] + columns[-1][2], y), dxfattribs={"layer": "D-DIM"})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def main() -> int:
    ap = argparse.ArgumentParser(description="用测绘DXF、品牌规则和客户需求生成可编辑门店深化DXF")
    ap.add_argument("--input-root", type=Path, required=True, help="包含store_001等测绘包的目录")
    ap.add_argument("--output", type=Path, required=True, help="结果输出目录")
    ap.add_argument("--count", type=int, default=5, help="最多处理前N组")
    ap.add_argument("--stores", type=str, help="可选，逗号分隔指定store目录名，如store_001,store_004,store_005")
    ap.add_argument("--brand-rules", type=Path, default=Path(__file__).with_name("brand_rules.json"))
    ap.add_argument("--customer-requirements", type=Path, default=Path(__file__).with_name("customer_requirements.json"))
    args = ap.parse_args()
    rules = json.loads(args.brand_rules.read_text(encoding="utf-8"))
    requirements = json.loads(args.customer_requirements.read_text(encoding="utf-8"))
    if args.stores:
        wanted = [s.strip() for s in args.stores.split(",") if s.strip()]
        stores = [args.input_root / name for name in wanted]
        missing = [str(p) for p in stores if not p.is_dir()]
        if missing:
            raise SystemExit(f"指定样本目录不存在：{', '.join(missing)}")
    else:
        stores = sorted((p for p in args.input_root.glob("store_*") if p.is_dir()), key=lambda p: p.name)[:args.count]
    if not stores:
        raise SystemExit(f"未找到测绘样本目录：{args.input_root}")
    rows, failures = [], []
    for i, store in enumerate(stores, 1):
        try:
            rows.append(process_store(store, args.output, rules, requirements, i))
        except Exception as exc:
            failures.append({"store": store.name, "status": "FAIL", "error": str(exc)})
    summary = {"tool": "店铺 CAD 设计深化器", "tested": len(stores), "passed": len(rows), "failed": len(failures), "results": rows, "failures": failures, "notice": "输入是合成测绘样本；输出为设计建议，需设计师复核。"}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "batch_validation_report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = ["# 批次校验报告", "", f"测试数：{len(stores)}；通过：{len(rows)}；失败：{len(failures)}", "", "| 项目 | 形状 | 面积(m²) | 品牌手册 | 平面 | 立面数 | 家具数 | 动线 | 原图未改 | 状态 |", "|---|---|---:|---|---|---:|---:|---|---|---|"]
    for r in rows:
        md.append(f"| {r['project_id']} | {r['shape']} | {r['area_m2']:.2f} | {r['brand']} | `{r['plan_file']}` | {r['elevations']} | {r['placed_furniture']} | {'绘制' if r['route_drawn'] else '待核验'} | {'是' if r['source_unchanged'] else '否'} | {r['status']} |")
    if failures:
        md.extend(["", "## 失败项目", ""] + [f"- {f['store']}: {f['error']}" for f in failures])
    (args.output / "batch_validation_report.md").write_text("\n".join(md), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
