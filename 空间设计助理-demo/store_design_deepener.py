#!/usr/bin/env python3
"""Editable DXF store-design deepening MVP. Survey inputs are never overwritten."""
from __future__ import annotations

import argparse
import csv
import ctypes
import hashlib
import json
import math
import posixpath
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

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


def modelspace_signature(doc: Any, exclude_layers: set[str] | None = None,
                         exclude_entity_types: set[str] | None = None) -> list[str]:
    exclude_layers = exclude_layers or set()
    exclude_entity_types = exclude_entity_types or set()
    signature = []
    for entity in doc.modelspace():
        if entity.dxf.layer in exclude_layers or entity.dxftype() in exclude_entity_types:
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
    # Fallback for common drafting terms when the Windows NLS mapper is absent.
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


def _text_box(entity: Any) -> tuple[float, float, float, float] | None:
    """Approximate a source text footprint for collision-aware design labels."""
    kind = entity.dxftype()
    if kind not in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
        return None
    text = str(entity.dxf.get("text", "")).replace("\\P", " ").replace("\\~", " ")
    if not text:
        return None
    height_attr = "char_height" if kind == "MTEXT" else "height"
    height = float(entity.dxf.get(height_attr, 120) or 120)
    lines = text.splitlines() or [text]
    width = max(len(line) for line in lines) * height * 0.72
    box_height = max(1, len(lines)) * height * 1.25
    insert = entity.dxf.insert
    x, y = float(insert.x), float(insert.y)
    rotation = math.radians(float(entity.dxf.get("rotation", 0)))
    if abs(rotation) > 1e-6:
        # Expand the rotated text rectangle to its conservative axis-aligned box.
        w, h = width, box_height
        width = abs(w * math.cos(rotation)) + abs(h * math.sin(rotation))
        box_height = abs(w * math.sin(rotation)) + abs(h * math.cos(rotation))
    return x - 10, y - 10, x + width + 10, y + box_height + 10


def add_code_without_overlap(msp: Any, code: str, x: float, y: float, width: float, depth: float,
                             boundary: list[tuple[float, float]], occupied: list[tuple[float, float, float, float]]) -> None:
    """Place a furniture ID near its object without colliding with source or new labels."""
    text_height = min(150.0, max(110.0, min(width, depth) * 0.22))
    text_width = max(360.0, len(code) * text_height * 0.72)
    text_height *= 1.25
    gap = 90.0
    candidates = [
        (x + (width - text_width) / 2, y + (depth - text_height) / 2),
        (x + (width - text_width) / 2, y + depth + gap),
        (x + width + gap, y + (depth - text_height) / 2),
        (x - text_width - gap, y + (depth - text_height) / 2),
        (x + (width - text_width) / 2, y - text_height - gap),
        (x + gap, y + depth + gap),
        (x + width - text_width - gap, y - text_height - gap),
        (x + width + gap, y + depth - text_height),
        (x - text_width - gap, y - text_height),
    ]
    def inside(px: float, py: float) -> bool:
        return point_in_poly(px, py, boundary)
    selected = None
    for tx, ty in candidates:
        box = (tx, ty, tx + text_width, ty + text_height)
        corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
        if not all(inside(px, py) for px, py in corners):
            continue
        if any(rects_overlap(box, old, gap=45) for old in occupied):
            continue
        selected = (tx, ty, box)
        break
    if selected is None:
        # Fallback is outside the object's footprint and remains linked by a leader;
        # later IDs still reserve its footprint so they cannot stack on top of it.
        tx, ty = candidates[1]
        box = (tx, ty, tx + text_width, ty + text_height)
        selected = (tx, ty, box)
    tx, ty, box = selected
    entity = msp.add_text(code, dxfattribs={"insert": (tx, ty), "height": text_height / 1.25, "layer": "D-TEXT"})
    occupied.append(box)
    if tx < x - gap or tx > x + width + gap or ty < y - gap or ty > y + depth + gap:
        start = (x + width / 2, y + depth / 2)
        end = (tx + text_width / 2, ty + text_height / 2)
        msp.add_line(start, end, dxfattribs={"layer": "D-TEXT", "linetype": "DASHED"})


def snap_door_lines_to_boundary(doc: Any, boundary: list[tuple[float, float]], tolerance_mm: float = 50.0) -> int:
    """Snap near-wall A-DOOR line endpoints onto the measured boundary in the output copy."""
    moved = 0
    for entity in doc.modelspace():
        if entity.dxftype() != "LINE" or entity.dxf.layer.upper() != "A-DOOR":
            continue
        for attr in ("start", "end"):
            point = entity.dxf.get(attr)
            px, py = float(point.x), float(point.y)
            best = None
            for a, b in zip(boundary, boundary[1:] + boundary[:1]):
                dx, dy = b[0] - a[0], b[1] - a[1]
                length2 = dx * dx + dy * dy
                if length2 <= 1e-9:
                    continue
                t = max(0.0, min(1.0, ((px-a[0])*dx + (py-a[1])*dy) / length2))
                qx, qy = a[0] + t * dx, a[1] + t * dy
                distance = math.hypot(px-qx, py-qy)
                if best is None or distance < best[0]:
                    best = (distance, qx, qy)
            if best and 1e-6 < best[0] <= tolerance_mm:
                entity.dxf.set(attr, (best[1], best[2], float(point.z)))
                moved += 1
    return moved


def resolve_text_collisions(msp: Any) -> dict[str, int]:
    """Nudge overlapping CAD labels apart while keeping them near their source point."""
    entities = [e for e in msp if e.dxftype() in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}]
    accepted: list[tuple[float, float, float, float]] = []
    moved = unresolved = 0
    offsets = []
    for distance in (100, 180, 260, 360, 500, 700, 950, 1250, 1600):
        offsets.extend(((0, distance), (distance, 0), (0, -distance), (-distance, 0),
                        (distance, distance), (-distance, distance),
                        (distance, -distance), (-distance, -distance)))
    for entity in entities:
        original = entity.dxf.insert
        ox, oy, oz = float(original.x), float(original.y), float(original.z)
        box = _text_box(entity)
        if box is None or not any(rects_overlap(box, prior, gap=55) for prior in accepted):
            if box is not None:
                accepted.append(box)
            continue
        chosen = None
        for dx, dy in offsets:
            entity.dxf.insert = (ox + dx, oy + dy, oz)
            candidate = _text_box(entity)
            if candidate is not None and not any(rects_overlap(candidate, prior, gap=55) for prior in accepted):
                chosen = candidate
                break
        if chosen is None:
            entity.dxf.insert = (ox, oy, oz)
            unresolved += 1
            if box is not None:
                accepted.append(box)
        else:
            accepted.append(chosen)
            moved += 1
    return {"moved": moved, "unresolved": unresolved}


def infer_door_from_plan(doc: Any, boundary: list[tuple[float, float]]) -> dict[str, Any] | None:
    """Recover the entry location from door lines that coincide with a closed plan boundary."""
    candidates = []
    for index, (a, b) in enumerate(zip(boundary, boundary[1:] + boundary[:1]), 1):
        dx, dy = b[0]-a[0], b[1]-a[1]
        length = math.hypot(dx, dy)
        if length <= 1e-6:
            continue
        ux, uy = dx/length, dy/length
        for entity in doc.modelspace():
            if entity.dxftype() != "LINE" or entity.dxf.layer.upper() != "A-DOOR":
                continue
            p1, p2 = entity.dxf.start, entity.dxf.end
            x1, y1, x2, y2 = float(p1.x), float(p1.y), float(p2.x), float(p2.y)
            t1, t2 = (x1-a[0])*ux+(y1-a[1])*uy, (x2-a[0])*ux+(y2-a[1])*uy
            d1, d2 = abs((x1-a[0])*uy-(y1-a[1])*ux), abs((x2-a[0])*uy-(y2-a[1])*ux)
            span = abs(t2-t1)
            lo, hi = sorted((t1, t2))
            if d1 <= 2 and d2 <= 2 and 500 <= span <= 2400 and lo >= -2 and hi <= length + 2:
                candidates.append((span, index, (lo+hi)/2))
    if not candidates:
        return None
    width, wall_index, offset = max(candidates, key=lambda row: row[0])
    return {"id": "D01", "wall_id": f"W{wall_index:02d}", "offset_mm": offset,
            "width_mm": width, "height_mm": 0, "swing": "按原图表达", "source": "由A-DOOR边界线推定，需设计师核验"}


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


def furniture_candidates(meta: dict[str, Any], variant: int = 1, requirements: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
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
    req = requirements or {}
    req_items = req.get("requirements", []) if isinstance(req, dict) else []
    req_text = " ".join(str(x.get("value", "")) if isinstance(x, dict) else str(x) for x in req_items)
    store_type = str(req.get("store_type") or req.get("store_category") or req.get("门店类型") or "").strip().lower()
    is_bar = store_type in {"酒吧", "bar", "pub"}
    if is_bar:
        specs = [
            ("B-01", "吧台", 2600, 700, 1050, "吧台"),
            ("B-02", "后吧酒水柜", 2200, 450, 2200, "后吧"),
            ("B-03", "双人高脚桌01", 700, 700, 1050, "散座"),
            ("B-04", "双人高脚桌02", 700, 700, 1050, "散座"),
        ]
        specs.extend((f"B-{i+5:02d}", f"吧台高脚凳{i+1}", 420, 420, 750, "散座") for i in range(4))
    else:
        specs = [
            ("F-01", "中岛展示架", 1200, 600, 1200, "中岛展示"),
            ("F-02", "收银台", 1600, 600, 950, "收银"),
        ]
    if not is_bar:
        fitting = re.search(r"试衣间\s*(?:不少于|至少|约|设置)?\s*(\d+)", req_text)
        fitting_count = max(1, min(4, int(fitting.group(1)))) if fitting else 1
        specs.extend((f"F-{i+3:02d}", f"试衣间{i}号", 1200, 1500, 2400, "试衣") for i in range(1, fitting_count + 1))
        seating = re.search(r"等候座椅\s*(?:不少于|至少|约)?\s*(\d+)", req_text)
        seating_count = max(0, min(4, int(seating.group(1)))) if seating else (1 if "座椅" in req_text or "等候" in req_text else 0)
        specs.extend((f"F-{fitting_count+4+i:02d}", f"等候座椅{i+1}", 500, 500, 450, "等候") for i in range(seating_count))
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    for obj_id, name, w, d, h, zone in specs:
        # Search from central region toward the perimeter in deterministic 250 mm increments.
        candidates = []
        x_candidates = sorted(set(range(int(xmin + 100), int(xmax - w - 99), 250)) | {int(xmin + 100), int(xmax - w - 100)})
        y_candidates = sorted(set(range(int(ymin + 100), int(ymax - d - 99), 250)) | {int(ymin + 100), int(ymax - d - 100)})
        for x in x_candidates:
            for y in y_candidates:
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
                edge_dist = min(x - xmin, xmax - (x + w), y - ymin, ymax - (y + d))
                # Fitting rooms and waiting seats are wall-oriented; the display island stays central.
                if zone in {"试衣", "等候"}:
                    score = edge_dist * 2 + dist * 0.15
                elif zone == "收银":
                    score = dist + edge_dist * 0.2
                else:
                    score = dist * 1.4 + edge_dist * 0.4
                candidates.append((score if variant == 1 else -score, box))
        if not candidates:
            warnings.append(f"{name}未找到同时满足边界、柱体和入口净空的可靠位置，已留待设计师布置。")
            continue
        _, b = min(candidates, key=lambda q: q[0])
        bx, by = b[0], b[1]
        edge_gaps = [(abs(by-ymin), "W01"), (abs((bx+w)-xmax), "W02"), (abs((by+d)-ymax), "W03"), (abs(bx-xmin), "W04")]
        gap, wall_id = min(edge_gaps)
        wall_offset = {"W01": bx-xmin, "W02": by-ymin, "W03": xmax-(bx+w), "W04": ymax-(by+d)}[wall_id]
        placed.append({"id": obj_id, "name": name, "zone": zone, "x_mm": bx, "y_mm": by, "width_mm": w, "depth_mm": d, "height_mm": h, "material_code": "BRAND_SELECTED", "wall_id": wall_id if gap <= 150 else None, "wall_gap_mm": gap, "wall_offset_mm": wall_offset, "source": "客户样例需求建议值；待设计师确认", "status": "proposal"})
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
    # Annotation positions/text are normalized for readability; geometry remains byte-for-byte
    # equivalent in the source layers and is the invariant checked here.
    signature_before = modelspace_signature(doc, exclude_entity_types={"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})
    # Coordinates/metadata in this standardized pipeline are millimetres.
    doc.header["$INSUNITS"] = 4
    add_layers(doc)
    msp = doc.modelspace()
    rules_color = brand.get("palette", {}).get("seam", brand.get("palette", {}).get("camp", "#C95E36"))
    _ = rules_color  # CAD colors are kept standardized by layer; exact palette is documented in sidecar.
    occupied_label_boxes = [box for entity in msp if (box := _text_box(entity)) is not None]
    for i, item in enumerate(placements, 1):
        x, y, w, d = item["x_mm"], item["y_mm"], item["width_mm"], item["depth_mm"]
        selected_material = choose_material_for_area(brand.get("materials", []), item.get("zone") or item.get("name", ""))
        item["material_code"] = selected_material["code"] if selected_material else "待匹配"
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
        add_code_without_overlap(msp, item["id"], x, y, w, d, poly, occupied_label_boxes)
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
    add_text(msp, f"深化建议 | {project_id} | {brand['name']} | {meta.get('survey_notice', '现场数据待核验')}", (min(p[0] for p in b), max(p[1] for p in b) + 700), 220)
    add_text(msp, "D-*为新增建议图层；现场原图层保留。家具位置/通道/品牌适用性待设计师复核。", (min(p[0] for p in b), max(p[1] for p in b) + 400), 150)
    add_right_schedule(msp, "构件索引（图中编号对应）", schedule_rows, max(p[0] for p in b) + 1800, max(p[1] for p in b) - 1400)
    text_layout = resolve_text_collisions(msp)
    simplify_dxf_text(doc)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(out)
    reread = ezdxf.readfile(out)
    source_geometry_unchanged = signature_before == modelspace_signature(reread, set(LAYERS), {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})
    return {"source_entities": before["entity_count"], "design_entities": len(reread.modelspace()), "source_layers": before["layer_entity_counts"], "design_layers": {k: sum(1 for e in reread.modelspace() if e.dxf.layer == k) for k in LAYERS}, "route_drawn": route_ok, "units": int(reread.header.get("$INSUNITS", 0)), "source_geometry_unchanged": source_geometry_unchanged, "text_layout": text_layout}


def draw_elevation(source: Path, out: Path, elevation: dict[str, Any], brand: dict[str, Any], meta: dict[str, Any], placements: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    doc = ezdxf.readfile(source)
    simplify_dxf_text(doc)
    schedule_rows = move_descriptive_labels_to_schedule(doc)
    signature_before = modelspace_signature(doc, exclude_entity_types={"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})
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
    projected_furniture = []
    for item in placements or []:
        if item.get("wall_id") != elevation["wall_id"] or H <= 0 or float(item["height_mm"]) > H - 200:
            continue
        # Only project frontage furniture if its interval is clear of openings and fixed obstacles.
        offset = float(item.get("wall_offset_mm", 0))
        width = float(item["width_mm"] if elevation["wall_id"] in {"W01", "W03"} else item["depth_mm"])
        occupied = any(offset < b and offset + width > a for a, b, _ in blocked)
        if occupied:
            continue
        y0, y1 = 0.0, float(item["height_mm"])
        msp.add_lwpolyline([(offset,y0),(offset+width,y0),(offset+width,y1),(offset,y1)], close=True, dxfattribs={"layer":"D-FURNITURE"})
        add_text(msp, item["id"], (offset+40,y1+80), 120, "D-TEXT")
        projected_furniture.append(item["id"])
    material = choose_material_for_area(brand.get("materials", []), "墙面") or {"code": "待匹配", "name": "墙面材料待选"}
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
    text_layout = resolve_text_collisions(msp)
    simplify_dxf_text(doc)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(out)
    reread = ezdxf.readfile(out)
    source_geometry_unchanged = signature_before == modelspace_signature(reread, set(LAYERS), {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})
    return {"wall_id": elevation["wall_id"], "source": source.name, "output": out.name, "entities": len(reread.modelspace()), "finish": finish, "projected_furniture": projected_furniture, "opening_ids": [o.get("id") for o in elevation.get("openings", [])], "units": int(reread.header.get("$INSUNITS", 0)), "source_geometry_unchanged": source_geometry_unchanged, "text_layout": text_layout}


def process_store(store_dir: Path, output_root: Path, rules: dict[str, Any], requirements: dict[str, Any], index: int, brand_override: dict[str, Any] | None = None, variant: int = 1, on_progress=None) -> dict[str, Any]:
    meta, plan_path, elevation_paths = read_inputs(store_dir)
    if meta.get("units") != "mm":
        raise ValueError("metadata单位不是mm，须先校准单位")
    if not meta.get("data_source"):
        raise ValueError("metadata缺少数据来源标记")
    poly = [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]
    area = polygon_area(poly)
    if len(poly) < 3 or area <= 0 or abs(area - float(meta["room"]["area_mm2"])) > max(1.0, area * 1e-6):
        raise ValueError("边界闭合/面积与metadata不一致，停止设计生成")
    if on_progress: on_progress("测绘边界和面积校验通过；正在结合门店需求、品牌规则和空间条件安排功能分区…", 12)
    store_index = int(meta["project_id"].split("-")[-1])
    brand = brand_override or choose_brand(rules, store_index)
    placements, layout_warnings = furniture_candidates(meta, variant, requirements)
    if on_progress: on_progress(f"功能分区与家具布置已完成（{len(placements)} 件候选家具）；正在备份原始测绘文件…", 18)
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
    if on_progress: on_progress("原始图纸备份完成，正在绘制平面深化图…", 24)
    plan_out = out / f"{store_id}_design_plan.dxf"
    plan_stats = draw_plan(plan_path, plan_out, meta, brand, placements, meta["project_id"])
    if on_progress: on_progress("平面深化图已生成，正在逐墙生成立面图…", 42)
    elevation_stats = []
    for index, (ev, source) in enumerate(zip(meta["elevations"], elevation_paths), 1):
        if on_progress:
            on_progress(f"正在绘制立面 {index}/{len(elevation_paths)}（{ev['wall_id']}）…", 42+42*index/max(1,len(elevation_paths)))
        elevation_stats.append(draw_elevation(source, out / f"{store_id}_design_{ev['wall_id']}.dxf", ev, brand, meta, placements))
    if on_progress: on_progress("各墙面立面已生成；正在核对原图完整性、单位、家具边界和固定柱冲突…", 88)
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
    for item in placements:
        selected_material = choose_material_for_area(materials, item.get("zone") or item.get("name", ""))
        item["material_code"] = selected_material["code"] if selected_material else "待匹配"
        item["brand_id"] = brand["brand_id"]
    used_rules = [r for r in brand["rules"] if r.get("status") in {"guide", "proposal"}]
    questions = list(layout_warnings)
    for missing_material in brand.get("unmatched_material_requirements", []):
        questions.append(f"品牌手册材料要求“{missing_material['brand_requirement']}”未能匹配材料库：{missing_material['reason']}；请设计师补充材料或确认替代项。")
    door_width = float((meta.get("door") or {}).get("width_mm", 0))
    if not route_ok_from_stats(plan_stats):
        if door_width and door_width < 1200:
            questions.append(f"客户样例要求建议主通道净宽≥1200 mm，但测绘入口宽度为 {door_width:.0f} mm；存在通行约束冲突，未绘制动线，需客户/设计师确认要求及入口条件。")
        else:
            questions.append("入口至核心展示区的直达示意线受边界/障碍检查限制，未绘制；请设计师确认连续主通道及净宽。")
    questions += [
        meta.get("survey_notice", "现场测绘数据需在方案落地前复核。"),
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
        "elevations": elevation_stats, "materials": materials,
        "material_catalog_matches": brand.get("material_matches", []),
        "unmatched_material_requirements": brand.get("unmatched_material_requirements", []), "questions": questions,
        "source_integrity": {"original_files_sha256": hashes_before, "backup_dir": "source_backup", "source_was_modified": False},
        "parse_summary": {"plan": source_inventory(ezdxf.readfile(plan_path)), "unit_code": plan_stats["units"], "new_layers": plan_stats["design_layers"]},
        "validation": {"boundary_area_matches_metadata": True, "output_dxf_reopen": True, "units_mm": plan_stats["units"] == 4 and all(e["units"] == 4 for e in elevation_stats), "original_files_unchanged": all(sha256(s) == hashes_before[s.name] for s in src_files), "source_entities_unchanged_in_design_files": plan_stats["source_geometry_unchanged"] and all(e["source_geometry_unchanged"] for e in elevation_stats), "fixed_conditions_kept_in_source_layers": True, "wall_elevation_mapping_count": len(elevation_stats), "status": "PASS_WITH_DESIGNER_REVIEW_ITEMS"}
    }
    (out / "design_package.json").write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out / "furniture_schedule.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = ["id", "name", "zone", "x_mm", "y_mm", "width_mm", "depth_mm", "height_mm", "zone_area_m2", "zone_boundary_drawn", "material_code", "brand_id", "wall_id", "wall_offset_mm", "wall_gap_mm", "source", "status"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(placements)
    with (out / "material_schedule.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = ["code", "name", "location", "finish", "brand_id", "manual", "status"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for m in materials:
            w.writerow({**m, "brand_id": brand["brand_id"], "manual": brand["manual"], "status": "proposal_requires_confirmation"})
    if on_progress: on_progress("图纸校验完成，正在写入方案报告…", 96)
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
    top, row_h = 0, 600
    add_text(msp, "材料表", (0, 950), 300)
    for x, label, _ in columns: add_text(msp, label, (x + 100, top), 180)
    for i, row in enumerate(rows, 1):
        y = top - i * row_h
        for (x, _, _), value in zip(columns, [row["area"], row["code"], row["name"], row["status"]]):
            add_text(msp, value, (x + 100, y), 160)
    bottom = top - (len(rows) + 1) * row_h
    for x, _, width in columns:
        msp.add_line((x, top + 250), (x, bottom), dxfattribs={"layer": "D-DIM"})
        msp.add_line((x + width, top + 250), (x + width, bottom), dxfattribs={"layer": "D-DIM"})
    for i in range(len(rows) + 2):
        y = top + 250 - i * row_h
        msp.add_line((0, y), (columns[-1][0] + columns[-1][2], y), dxfattribs={"layer": "D-DIM"})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def load_material_catalog(path: Path) -> list[dict[str, str]]:
    """Read the material catalog's first worksheet, including inline/shared Excel strings."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
          "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
    with zipfile.ZipFile(path) as archive:
        book = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels.findall("p:Relationship", ns)}
        first = book.find("m:sheets/m:sheet", ns)
        if first is None:
            return []
        target = targets.get(first.attrib.get(f"{{{ns['r']}}}id", ""))
        if not target:
            return []
        sheet_name = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.findall(".//m:t", ns)) for si in shared_root.findall("m:si", ns)]
        root = ET.fromstring(archive.read(sheet_name))
        rows = root.findall("m:sheetData/m:row", ns)
        if not rows:
            return []

        def col_index(ref: str) -> int:
            letters = re.match(r"[A-Z]+", ref.upper())
            result = 0
            for letter in letters.group(0) if letters else "":
                result = result * 26 + ord(letter) - 64
            return result - 1

        def read_cell(cell: Any) -> str:
            if cell.attrib.get("t") == "inlineStr":
                return "".join(t.text or "" for t in cell.findall(".//m:t", ns)).strip()
            val = cell.find("m:v", ns)
            if val is None or val.text is None:
                return ""
            if cell.attrib.get("t") == "s":
                try:
                    return shared[int(val.text)].strip()
                except (ValueError, IndexError):
                    return ""
            return val.text.strip()

        headers = {col_index(c.attrib["r"]): read_cell(c) for c in rows[0].findall("m:c", ns)}
        result = []
        for row in rows[1:]:
            vals = {col_index(c.attrib["r"]): read_cell(c) for c in row.findall("m:c", ns)}
            record = {name: vals.get(index, "") for index, name in headers.items() if name}
            if record.get("材料编号") and record.get("材料名称"):
                result.append(record)
        return result


MATERIAL_MATCH_GROUPS = [
    (("微水泥", "矿物质感", "矿物肌理", "矿物涂料"), ("MAT-WL-004", "MAT-WL-002"), "矿物肌理/微水泥"),
    (("浅橡木", "橡木", "木饰面", "浅木", "木纹", "木质"), ("MAT-WL-003", "MAT-FX-001", "MAT-CL-003", "MAT-FL-002"), "木质/木纹"),
    (("深色金属", "哑光金属", "黑色金属", "金属", "钢材", "不锈钢"), ("MAT-MT-001", "MAT-FX-002", "MAT-MT-002", "MAT-CT-003"), "金属饰面"),
    (("耐磨防滑", "防滑地面", "防滑地材", "防滑地板"), ("MAT-FL-001", "MAT-FL-005", "MAT-FX-003"), "耐磨/防滑"),
    (("水磨石", "磨石砖"), ("MAT-FL-003",), "水磨石"),
    (("仿木砖", "木纹砖", "地砖", "瓷砖"), ("MAT-FL-002", "MAT-FL-001", "MAT-FL-003"), "瓷砖/地砖"),
    (("天然石", "石材", "岩板"), ("MAT-FL-004", "MAT-TP-002", "MAT-TP-001"), "石材/岩板"),
    (("乳胶漆", "墙漆"), ("MAT-WL-001",), "墙面涂料"),
    (("艺术涂料", "涂料", "肌理涂料"), ("MAT-WL-002", "MAT-WL-004"), "涂料/肌理"),
    (("文化砖", "红砖", "白砖"), ("MAT-WL-005",), "文化砖"),
    (("木格栅", "格栅吊顶"), ("MAT-CL-003",), "木格栅"),
    (("铝方通",), ("MAT-CL-004",), "铝方通"),
    (("石膏板", "吊顶"), ("MAT-CL-001", "MAT-CL-004", "MAT-CL-003"), "吊顶材料"),
    (("窗帘", "布艺", "阻燃布"), ("MAT-TX-001",), "窗帘/织物"),
    (("软包", "面料", "卡座"), ("MAT-TX-002",), "软包面料"),
    (("钢化玻璃", "夹胶玻璃", "玻璃", "橱窗"), ("MAT-GL-001", "MAT-GL-002"), "玻璃"),
    (("射灯", "轨道灯", "重点照明", "商品照明"), ("MAT-LT-001",), "重点照明"),
    (("线性灯", "灯槽", "灯光", "照明", "色温", "显色"), ("MAT-LT-002", "MAT-LT-001"), "灯具/照明"),
    (("防火板",), ("MAT-FX-001", "MAT-CT-002"), "防火饰面"),
    (("吸音", "声学"), ("MAT-FX-004",), "吸音/声学材料"),
]


def match_brand_materials(entries: list[Any], catalog: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Match explicit product/material terms from brand requirements to the catalog."""
    by_code = {row.get("材料编号", ""): row for row in catalog}
    matches: list[dict[str, Any]] = []
    unmatched: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for rule in entries if isinstance(entries, list) else []:
        if not isinstance(rule, dict):
            continue
        field = str(rule.get("field") or "")
        if not any(token in field.lower() for token in ("material", "材料", "饰面", "lighting", "照明", "灯光")):
            continue
        value = str(rule.get("value") or rule.get("requirement") or "").strip()
        if not value:
            continue
        clauses = [p.strip(" ：:，,、；;。/|()（）") for p in re.split(r"[、，,；;。|]+", value)] or [value]
        for clause in clauses:
            if len(clause) < 2:
                continue
            if not any(token in clause for token in ("材料", "木", "石", "砖", "金属", "钢", "玻璃", "漆", "涂", "板", "地面", "墙", "饰面", "柜体", "台面", "窗帘", "织物", "灯具", "灯带", "射灯", "照明", "色温", "显色")):
                continue
            match = next(((next((by_code[c] for c in codes if c in by_code), None), reason)
                          for aliases, codes, reason in MATERIAL_MATCH_GROUPS if any(a in clause for a in aliases)), None)
            if match and match[0]:
                row, reason = match
                code = row.get("材料编号", "")
                if (code, clause) in seen:
                    continue
                seen.add((code, clause))
                material = {"code": code, "name": row.get("材料名称", ""),
                            "category": row.get("材料类别", ""), "location": row.get("适用部位", "待确认"),
                            "finish": row.get("颜色与表面处理", ""), "budget_tier": row.get("预算档位", ""),
                            "unit": row.get("单位", ""), "catalog_match": True}
                matches.append({"material": material, "brand_requirement": clause,
                                "source_quote": str(rule.get("source_quote") or clause),
                                "source_location": str(rule.get("source_location") or "品牌手册提取"),
                                "strength": str(rule.get("strength") or rule.get("type") or "建议"),
                                "match_reason": reason, "status": "建议，待设计师确认"})
            else:
                key = (field, clause)
                if not any((row["field"], row["brand_requirement"]) == key for row in unmatched):
                    unmatched.append({"field": field, "brand_requirement": clause,
                                      "source_quote": str(rule.get("source_quote") or clause),
                                      "source_location": str(rule.get("source_location") or "品牌手册提取"),
                                      "reason": "材料库未能匹配到确定的材料项，需设计师选择或补充材料"})
    return matches, unmatched


def choose_material_for_area(materials: list[dict[str, Any]], area: str) -> dict[str, Any] | None:
    """Prefer a catalog item whose recorded application area fits a drawing element."""
    if not materials:
        return None
    by_area = {
        "墙面": (("墙面", "形象墙", "立面", "柱面"), ("墙面材料", "饰面材料")),
        "中岛展示": (("展示", "柜体", "饰面"), ("柜体材料", "饰面材料", "金属材料")),
        "收银": (("收银", "台面", "柜体"), ("柜体材料", "台面材料", "金属材料")),
        "试衣": (("帘", "隔断", "饰面"), ("织物软装", "墙面材料", "饰面材料")),
        "等候": (("软包", "面料", "座椅"), ("织物软装",)),
        "吧台": (("吧台", "台面", "不锈钢", "柜体"), ("台面材料", "柜体材料", "金属材料")),
        "后吧": (("柜体", "金属", "饰面"), ("柜体材料", "金属材料", "饰面材料")),
    }
    terms, categories = next((spec for key, spec in by_area.items() if key in area), ((area,), ()))
    valid = [m for m in materials if m.get("catalog_match", True)]
    scored = []
    for material in valid:
        location = str(material.get("location", ""))
        category = str(material.get("category", ""))
        score = 3 * sum(word in location for word in terms) + 2 * sum(word in category for word in categories)
        if score:
            scored.append((score, material))
    return max(scored, key=lambda item: item[0])[1] if scored else None


def _uploaded_brand(brand_data: dict[str, Any]) -> dict[str, Any]:
    """Map the website's extracted brand-manual fields to the tool's design schema."""
    structured = brand_data.get("structured", brand_data) if isinstance(brand_data, dict) else {}
    structured = structured if isinstance(structured, dict) else {}
    entries = structured.get("requirements", [])
    rules = []
    for i, item in enumerate(entries, 1):
        if not isinstance(item, dict):
            continue
        value = str(item.get("value") or item.get("requirement") or "").strip()
        if not value:
            continue
        strength = str(item.get("strength") or item.get("type") or "建议")
        field = str(item.get("field") or "brand_rule")
        rules.append({"id": f"LLM-{i:03d}", "category": field, "item": field,
                      "requirement": value, "priority": "mandatory" if "强制" in strength else "recommended",
                      "status": "guide" if "强制" in strength else "proposal",
                      "source": str(item.get("source_location") or item.get("source_quote") or "品牌手册提取")})
    catalog_path = Path(__file__).with_name("门店装修材料库.xlsx")
    catalog = load_material_catalog(catalog_path) if catalog_path.is_file() else []
    matches, unmatched = match_brand_materials(entries, catalog)
    materials = [entry["material"] for entry in matches]
    if not materials:
        materials = [{"code": "待匹配", "name": "品牌材料要求（材料库未匹配）", "location": "待设计师指定",
                      "finish": "请依据品牌手册原文和材料库选材", "catalog_match": False}]
    return {"brand_id": "UPLOADED", "name": str(structured.get("brand") or structured.get("brand_name") or "上传品牌"),
            "manual": str(structured.get("source_document") or "用户上传品牌手册"),
            "manual_version": str(structured.get("manual_version") or "版本待确认"),
            "rules": rules, "materials": materials, "material_matches": matches,
            "unmatched_material_requirements": unmatched, "palette": structured.get("palette", {})}


def infer_elevation_height(paths: list[Path]) -> tuple[float, str] | None:
    candidates = []
    for path in paths:
        try: doc = ezdxf.readfile(path)
        except Exception: continue
        for e in doc.modelspace():
            if e.dxftype() != "LWPOLYLINE" or not e.closed: continue
            pts = [(float(p[0]),float(p[1])) for p in e.get_points("xy")]
            if len(pts) < 4: continue
            w=max(x for x,y in pts)-min(x for x,y in pts); h=max(y for x,y in pts)-min(y for x,y in pts)
            if 1800 <= h <= 7000 and 2000 <= w <= 30000 and h < w: candidates.append((w*h,h,path.name))
    if not candidates: return None
    _,h,name=max(candidates)
    return h, f"由立面图 {name} 的合理闭合轮廓识别，需设计师确认"


def process_uploaded_store(plan_path: Path, elevation_paths: list[Path], output_dir: Path,
                           brief_data: dict[str, Any], brand_data: dict[str, Any], unit: str = "mm", variant: int = 1,
                           clear_height_mm: float | None = None, on_progress=None) -> dict[str, Any]:
    """Website entry point: adapt uploaded DXFs and extracted docs, then run process_store()."""
    if unit != "mm":
        raise ValueError(f"当前深化器要求输入 DXF 单位为毫米；收到 {unit}，请先校准/转换。")
    if on_progress: on_progress("正在读取测绘图边界、墙段和入口位置…", 3)
    plan_path = Path(plan_path)
    elevation_paths = [Path(p) for p in elevation_paths]
    height_source = "设计师填写"
    if clear_height_mm in (None, ""):
        inferred = infer_elevation_height(elevation_paths)
        if inferred: clear_height_mm, height_source = inferred
    if clear_height_mm not in (None, "") and not 1800 <= float(clear_height_mm) <= 10000:
        raise ValueError("空间净高须在 1800–10000 mm 之间。")
    clear_height = float(clear_height_mm) if clear_height_mm not in (None, "") else 0
    work_input = Path(output_dir) / "_normalized_input"
    work_input.mkdir(parents=True, exist_ok=True)
    inputs = [plan_path, *elevation_paths]
    copied = []
    for source in inputs:
        target = work_input / source.name
        if target.resolve() != source.resolve():
            shutil.copy2(source, target)
        copied.append(target)
    doc = ezdxf.readfile(copied[0])
    preferred = {"A-BOUNDARY", "A-WALL", "BOUNDARY", "WALL", "0"}
    candidates = []
    for entity in doc.modelspace():
        points, closed = [], False
        if entity.dxftype() == "LWPOLYLINE":
            points = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
            closed = bool(entity.closed)
        elif entity.dxftype() == "POLYLINE":
            points = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in entity.vertices]
            closed = bool(entity.is_closed)
        if not closed or len(points) < 3 or entity.dxf.layer.upper() not in preferred:
            continue
        area = polygon_area(points)
        if 20_000_000 <= area <= 5_000_000_000:
            candidates.append((area, points))
    if not candidates:
        raise ValueError(f"{plan_path.name} 未找到合理面积的闭合场地边界多段线（优先图层 A-BOUNDARY/A-WALL）；请先在 CAD 中闭合场地边界。")
    area, boundary = max(candidates, key=lambda x: x[0])
    if on_progress: on_progress("场地闭合边界已识别，正在整理现场测绘数据…", 8)
    snapped_door_points = snap_door_lines_to_boundary(doc, boundary)
    if snapped_door_points:
        # This is a working copy under _normalized_input; uploaded originals remain untouched.
        doc.saveas(copied[0])
        doc = ezdxf.readfile(copied[0])
    door = infer_door_from_plan(doc, boundary)
    walls, elevations = [], []
    for i, (a, b) in enumerate(zip(boundary, boundary[1:] + boundary[:1]), 1):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        wall_id = f"W{i:02d}"
        walls.append({"id": wall_id, "start_mm": list(a), "end_mm": list(b), "length_mm": length})
        if i <= len(elevation_paths):
            elevations.append({"wall_id": wall_id, "file": elevation_paths[i - 1].name,
                               "wall_length_mm": length, "clear_height_mm": clear_height,
                               "openings": [], "projected_columns": []})
    if door:
        for elevation in elevations:
            if elevation["wall_id"] == door["wall_id"]:
                elevation["openings"].append({"id": door["id"],
                                              "offset_mm": door["offset_mm"]-door["width_mm"]/2,
                                              "width_mm": door["width_mm"],
                                              "height_mm": door["height_mm"]})
    survey_notice = "边界取自上传DXF闭合多段线；入口、门窗、柱梁管线和净高未由程序确认，需设计师复核。"
    if door:
        survey_notice = (f"边界取自上传DXF闭合多段线；入口{door['id']}位于{door['wall_id']}，"
                         f"宽{door['width_mm']:.0f} mm，由A-DOOR图元推定并按边界校准，需设计师核验。")
    xs, ys = [p[0] for p in boundary], [p[1] for p in boundary]
    metadata = {
        "schema_version": "1.0", "project_id": "SURV-90001",
        "data_source": "user_uploaded_dxf_boundary_unverified",
        "survey_notice": survey_notice,
        "shape": "DXF闭合轮廓", "units": "mm", "plan_file": copied[0].name,
        "room": {"width_bbox_mm": max(xs)-min(xs), "depth_bbox_mm": max(ys)-min(ys),
                 "clear_height_mm": clear_height, "clear_height_source": height_source if clear_height else "待设计师填写", "wall_thickness_mm": 0, "area_mm2": area,
                 "area_m2": area / 1_000_000, "perimeter_mm": sum(w["length_mm"] for w in walls)},
        "boundary": [{"x_mm": x, "y_mm": y} for x, y in boundary], "walls": walls,
        "door": door, "window": None, "columns": [], "beams": [], "pipes": [],
        "fixed_fixtures": [], "elevations": elevations,
    }
    (work_input / "uploaded_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    requirements = brief_data.get("structured", brief_data) if isinstance(brief_data, dict) else {}
    result = process_store(work_input, Path(output_dir), {"brands": []}, requirements, 90001, _uploaded_brand(brand_data), variant, on_progress=on_progress)
    out = Path(output_dir) / "store_90001"
    package_path = out / "design_package.json"
    package = json.loads(package_path.read_text(encoding="utf-8"))
    store_type = str(requirements.get("store_type") or requirements.get("store_category") or requirements.get("门店类型") or "").strip().lower() if isinstance(requirements, dict) else ""
    if store_type in {"酒吧", "bar", "pub"}:
        library_path = Path(r"D:\cad\家具构建库")
        library_report = {"library": str(library_path), "attempted": True, "inserted": [], "skipped": []}
        if library_path.is_dir():
            try:
                from furniture_library_filter import scan as scan_furniture_library
                from furniture_dxf_inserter import plan_library_placements, insert_plan_furniture
                site = json.loads((work_input / "uploaded_metadata.json").read_text(encoding="utf-8"))
                available = {"width": site["room"]["width_bbox_mm"], "depth": site["room"]["depth_bbox_mm"],
                             "height": site["room"].get("clear_height_mm") or None}
                furniture_scan = scan_furniture_library(library_path, "酒吧", "就餐区", available)
                library_candidates = furniture_scan["candidates"]
                boundary = [(float(p["x_mm"]), float(p["y_mm"])) for p in site["boundary"]]
                walls = [{**w, "start_mm": tuple(w["start_mm"]), "end_mm": tuple(w["end_mm"])} for w in site["walls"]]
                occupied = [(p["x_mm"], p["y_mm"], p["x_mm"]+p["width_mm"], p["y_mm"]+p["depth_mm"])
                            for p in package.get("layout", {}).get("furniture", [])]
                library_placements = plan_library_placements(library_candidates, boundary, walls, site.get("door"),
                    site.get("columns"), occupied_boxes=occupied)
                plan_path_out = out / result["plan_file"]
                plan_doc = ezdxf.readfile(plan_path_out)
                inserted = insert_plan_furniture(plan_doc, library_candidates, library_placements)
                id_to_candidate = {c["id"]: c for c in library_candidates}
                for placement in library_placements:
                    if not any(x.get("id") == placement["candidate_id"] for x in inserted["inserted"]):
                        continue
                    candidate = id_to_candidate[placement["candidate_id"]]
                    code = f"B-{len(package.get('layout', {}).get('furniture', []))+1:02d}"
                    plan_doc.modelspace().add_text(code, dxfattribs={"insert": (placement["x_mm"], placement["y_mm"]),
                        "height": 140, "layer": "D-TEXT"})
                    package.setdefault("layout", {}).setdefault("furniture", []).append({
                        "id": code, "name": candidate["name"], "zone": "休息/就餐区",
                        "x_mm": placement["x_mm"], "y_mm": placement["y_mm"],
                        "width_mm": placement["width_mm"], "depth_mm": placement["depth_mm"],
                        "height_mm": candidate.get("fit_options", [{}])[0].get("height_mm"),
                        "wall_id": placement.get("wall_id"), "wall_gap_mm": placement.get("wall_gap_mm"),
                        "back_wall_side": placement.get("back_wall_side"),
                        "source": "家具库DXF；实际尺寸通过外包框复核；需设计师确认",
                        "status": "proposal", "material_code": "待确认"})
                plan_doc.saveas(plan_path_out)
                library_report.update({"candidate_count": len(library_candidates), "placements": library_placements,
                                       "inserted": inserted["inserted"], "skipped": inserted["skipped"],
                                       "rejected_by_filter": furniture_scan["rejected"]})
            except Exception as exc:
                library_report["skipped"].append({"reason": f"家具库插入失败：{type(exc).__name__}: {exc}"})
        else:
            library_report["skipped"].append({"reason": "未找到D:\\cad\\家具构建库；酒吧卡座需设计师手动布置"})
        package["furniture_library"] = library_report
        csv_path = out / "furniture_schedule.csv"
        fields = ["id", "name", "zone", "x_mm", "y_mm", "width_mm", "depth_mm", "height_mm", "zone_area_m2",
                  "zone_boundary_drawn", "material_code", "brand_id", "wall_id", "wall_offset_mm", "wall_gap_mm",
                  "source", "status"]
        with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore"); writer.writeheader()
            writer.writerows(package.get("layout", {}).get("furniture", []))
    package["customer_requirements"] = requirements
    package["brand"]["extracted_manual_requirements"] = brand_data.get("structured", brand_data) if isinstance(brand_data, dict) else brand_data
    package["questions"].append("上传立面仅按边界线段顺序临时关联；开口、柱、梁、管线和净高需设计师确认。" if elevation_paths else "未提供立面图，无法生成可信立面深化；需补充现场立面测绘。")
    material_names = {m.get("code"): m.get("name", "待补充") for m in package.get("materials", [])}
    material_rows = []
    for match in package.get("material_catalog_matches", []):
        material = match.get("material", {})
        code = material.get("code") or "待匹配"
        status = "品牌强制要求，选型待确认" if "强制" in str(match.get("strength", "")) else "品牌建议，待设计师确认"
        material_rows.append({"area": material.get("location") or "品牌手册要求适用部位待确认",
                              "code": code, "name": material.get("name") or "待设计师选材", "status": status})
    for missing in package.get("unmatched_material_requirements", []):
        material_rows.append({"area": "品牌手册要求适用部位待确认", "code": "待匹配",
                              "name": missing.get("brand_requirement", "品牌材料要求"),
                              "status": "材料库无对应项，待设计师确认"})
    for item in package.get("layout", {}).get("furniture", []):
        code = item.get("material_code")
        if code and code != "待匹配":
            material_rows.append({"area": item.get("zone") or item.get("name", "家具区域"), "code": code, "name": material_names.get(code, "待补充"), "status": "建议，待设计师确认"})
    for elevation in package.get("elevations", []):
        finish = elevation.get("finish")
        if finish:
            code = finish.get("material_code", "")
            material_rows.append({"area": f"{elevation.get('wall_id', '')}墙面饰面", "code": code, "name": material_names.get(code, "待补充"), "status": "建议，待设计师确认"})
    material_rows = list({(r["area"], r["code"], r["name"]): r for r in material_rows}.values())
    material_dxf = out / "store_90001_design_材料表.dxf"
    write_material_schedule_dxf(material_dxf, material_rows)
    package["material_schedule"] = {"file": material_dxf.name, "columns": ["对应区域", "材料编号", "材料名称", "确认状态"], "rows": material_rows}
    package_path.write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8")
    result["placed_furniture"] = len(package.get("layout", {}).get("furniture", []))
    report_path = out / "validation_report.json"
    if report_path.is_file():
        validation_report = json.loads(report_path.read_text(encoding="utf-8"))
        validation_report["placed_furniture"] = result["placed_furniture"]
        if package.get("furniture_library"):
            validation_report["furniture_library_inserted"] = len(package["furniture_library"].get("inserted", []))
            validation_report["furniture_library_skipped"] = package["furniture_library"].get("skipped", [])
        report_path.write_text(json.dumps(validation_report, ensure_ascii=False, indent=2), encoding="utf-8")
    result.update({"area_m2": area / 1_000_000, "boundary_candidates": len(candidates),
                   "output_dir": str(out), "plan_dxf": str(out / result["plan_file"]),
                   "elevation_files": [str(out / f"store_90001_design_W{i:02d}.dxf") for i in range(1, len(elevation_paths) + 1)],
                   "material_schedule_dxf": str(material_dxf),
                   "missing": package["questions"]})
    return result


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
