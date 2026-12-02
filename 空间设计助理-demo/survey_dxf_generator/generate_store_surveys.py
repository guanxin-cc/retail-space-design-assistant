#!/usr/bin/env python3
"""Generate deterministic, internally consistent store survey DXF drawing sets.

All drawing coordinates are real millimetres. Site measurements in this dataset
are synthetic fixtures for software testing and are explicitly labelled as such.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    import ezdxf
    from ezdxf import units
except ImportError as exc:  # pragma: no cover - exercised by CLI error path
    raise SystemExit("缺少 ezdxf。请运行: python -m pip install -r requirements.txt") from exc


ROOT = Path(__file__).resolve().parent
DEFAULT_OUTPUT = ROOT / "output"
TOL = 1e-6

LAYER_DEFS = {
    "A-WALL": (7, "CONTINUOUS", "墙体内外边线"),
    "A-DOOR": (1, "CONTINUOUS", "门洞、门扇和开启弧线"),
    "A-COLUMN": (3, "CONTINUOUS", "柱体及其投影"),
    "A-BEAM": (4, "CONTINUOUS", "梁信息及立面表达；平面不绘制梁投影"),
    "A-PIPE": (6, "DASHED", "管线、立管和给排水点"),
    "A-WINDOW": (5, "CONTINUOUS", "窗及固定开口"),
    "A-DIM": (2, "CONTINUOUS", "尺寸线和尺寸文字"),
    "A-TEXT": (7, "CONTINUOUS", "图签和文字说明"),
    "A-BOUNDARY": (30, "CENTER", "用于面积计算的室内边界"),
    "A-FIXTURE": (8, "CONTINUOUS", "其他固定设施"),
    "A-GRID": (9, "DASHED", "立面基准线"),
}


@dataclass
class Shop:
    index: int
    project_id: str
    shape: str
    width: float
    depth: float
    height: float
    wall_thickness: float
    polygon: list[tuple[float, float]]
    door: dict[str, Any]
    window: dict[str, Any] | None
    columns: list[dict[str, Any]]
    beam: dict[str, Any]
    pipes: list[dict[str, Any]]
    water_points: list[dict[str, Any]]


def cross(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def signed_area(poly: list[tuple[float, float]]) -> float:
    return sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
               for i in range(len(poly))) / 2


def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def on_segment(a: tuple[float, float], b: tuple[float, float], p: tuple[float, float]) -> bool:
    return abs(cross(a, b, p)) < TOL and min(a[0], b[0]) - TOL <= p[0] <= max(a[0], b[0]) + TOL and min(a[1], b[1]) - TOL <= p[1] <= max(a[1], b[1]) + TOL


def segments_intersect(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]) -> bool:
    o1, o2, o3, o4 = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
    if o1 * o2 < -TOL and o3 * o4 < -TOL:
        return True
    return ((abs(o1) < TOL and on_segment(a, b, c)) or (abs(o2) < TOL and on_segment(a, b, d)) or
            (abs(o3) < TOL and on_segment(c, d, a)) or (abs(o4) < TOL and on_segment(c, d, b)))


def validate_polygon(poly: list[tuple[float, float]], label: str = "轮廓") -> None:
    if len(poly) < 3:
        raise ValueError(f"{label}至少需要 3 个不同顶点")
    if any(distance(poly[i], poly[(i + 1) % len(poly)]) < 100 for i in range(len(poly))):
        raise ValueError(f"{label}包含长度小于 100 mm 的边")
    if abs(signed_area(poly)) < 1_000_000:
        raise ValueError(f"{label}面积小于 1 m²")
    n = len(poly)
    for i in range(n):
        for j in range(i + 1, n):
            if j in (i, (i + 1) % n) or i == (j + 1) % n:
                continue
            if segments_intersect(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n]):
                raise ValueError(f"{label}存在自相交：边 {i + 1} 与边 {j + 1}")
    if signed_area(poly) < 0:
        poly.reverse()


def point_in_polygon(p: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    inside = False
    x, y = p
    for i, (x1, y1) in enumerate(poly):
        x2, y2 = poly[(i + 1) % len(poly)]
        if on_segment((x1, y1), (x2, y2), p):
            return True
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def point_segment_distance(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / denom))
    return distance(p, (a[0] + t * dx, a[1] + t * dy))


def room_clearance(p: tuple[float, float], poly: list[tuple[float, float]]) -> float:
    return min(point_segment_distance(p, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def line_intersection(p: tuple[float, float], v: tuple[float, float], q: tuple[float, float], w: tuple[float, float]) -> tuple[float, float]:
    den = v[0] * w[1] - v[1] * w[0]
    if abs(den) < TOL:
        raise ValueError("相邻墙段平行，无法生成墙厚偏移")
    t = ((q[0] - p[0]) * w[1] - (q[1] - p[1]) * w[0]) / den
    return p[0] + t * v[0], p[1] + t * v[1]


def offset_polygon(poly: list[tuple[float, float]], offset: float) -> list[tuple[float, float]]:
    """Offset a CCW polygon outward by the same distance on each side."""
    shifted = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        nx, ny = dy / length, -dx / length  # outward normal for CCW boundary
        shifted.append(((a[0] + nx * offset, a[1] + ny * offset), (dx, dy)))
    result = []
    for i in range(len(poly)):
        prev = shifted[(i - 1) % len(poly)]
        curr = shifted[i]
        result.append(line_intersection(prev[0], prev[1], curr[0], curr[1]))
    validate_polygon(result, "墙体外边线")
    if abs(signed_area(result)) <= abs(signed_area(poly)):
        raise ValueError("墙厚偏移造成墙体外轮廓异常")
    return result


def shape_polygon(shape: str, w: float, d: float, rng: random.Random) -> list[tuple[float, float]]:
    if shape == "矩形":
        return [(0, 0), (w, 0), (w, d), (0, d)]
    if shape == "正方形":
        side = min(w, d)
        return [(0, 0), (side, 0), (side, side), (0, side)]
    if shape == "L型":
        cut_x, cut_y = w * rng.uniform(.40, .60), d * rng.uniform(.38, .60)
        return [(0, 0), (w, 0), (w, cut_y), (cut_x, cut_y), (cut_x, d), (0, d)]
    if shape == "T型":
        left, right = w * rng.uniform(.28, .36), w * rng.uniform(.64, .72)
        cross_y = d * rng.uniform(.52, .66)
        return [(0, 0), (w, 0), (w, cross_y), (right, cross_y), (right, d), (left, d), (left, cross_y), (0, cross_y)]
    if shape == "凹字形(U型)":
        left, right = w * rng.uniform(.26, .34), w * rng.uniform(.66, .74)
        notch_y = d * rng.uniform(.42, .58)
        return [(0, 0), (w, 0), (w, d), (right, d), (right, notch_y), (left, notch_y), (left, d), (0, d)]
    if shape == "多边形":
        return [(0, 0), (w * .78, 0), (w, d * .34), (w * .82, d), (w * .18, d * .90), (0, d * .38)]
    if shape == "不规则形":
        return [(0, 0), (w * .72, 0), (w, d * .18), (w * .86, d * .52),
                (w * .62, d * .52), (w * .62, d), (w * .14, d * .92), (0, d * .55)]
    raise ValueError(f"未知轮廓类型：{shape}")


def edge_info(poly: list[tuple[float, float]]) -> list[dict[str, Any]]:
    edges = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        edges.append({"id": f"W{i + 1:02d}", "index": i, "start": a, "end": b,
                      "length": length, "tangent": (dx / length, dy / length),
                      "inward": (-dy / length, dx / length), "outward": (dy / length, -dx / length)})
    return edges


def choose_non_overlapping_openings(edges: list[dict[str, Any]], rng: random.Random) -> tuple[dict[str, Any], dict[str, Any] | None]:
    candidates = sorted(edges, key=lambda e: e["length"], reverse=True)
    door_edge = candidates[0]
    door_width = min(1800.0, door_edge["length"] * .30)
    door_s = (door_edge["length"] - door_width) * rng.uniform(.43, .57)
    side_edge = next((e for e in candidates[1:] if e["length"] >= 3200), None)
    side_door = None
    if side_edge:
        side_width = min(900.0, side_edge["length"] * .18)
        side_door = {"id": "D02", "wall_id": side_edge["id"],
                     "offset_mm": round((side_edge["length"]-side_width)*.5, 1),
                     "width_mm": round(side_width, 1), "height_mm": 2100.0,
                     "swing": "内开", "type": "单扇平开侧门"}
    door = {"id": "D01", "wall_id": door_edge["id"], "offset_mm": round(door_s, 1),
            "width_mm": round(door_width, 1), "height_mm": 2300.0, "swing": "内开",
            "type": "双扇平开正门", "leaf_count": 2, "hinge": "两侧" , "side_door": side_door}
    # Survey test drawings intentionally omit windows; openings are doors only.
    return door, None


def make_shop(index: int, shape: str, rng: random.Random, cfg: dict[str, Any]) -> Shop:
    w = rng.randint(cfg["width_range_mm"][0] // 100, cfg["width_range_mm"][1] // 100) * 100
    d = rng.randint(cfg["depth_range_mm"][0] // 100, cfg["depth_range_mm"][1] // 100) * 100
    if shape == "正方形":
        side = rng.randint(5800, 7800) // 100 * 100
        w = d = side
    h = rng.randint(cfg["height_range_mm"][0] // 100, cfg["height_range_mm"][1] // 100) * 100
    wall = rng.choice(cfg["wall_thickness_mm"])
    poly = shape_polygon(shape, w, d, rng)
    validate_polygon(poly, f"store_{index:03d}室内轮廓")
    outer = offset_polygon(poly, wall)
    validate_polygon(outer, f"store_{index:03d}墙体外轮廓")
    edges = edge_info(poly)
    door, window = choose_non_overlapping_openings(edges, rng)
    object_counts = cfg["object_counts"]
    if object_counts["windows"] == 0:
        window = None

    # Select columns from a deterministic coarse grid, keeping them inside the room and
    # at least the clearance required by the section and a practical 500 mm buffer.
    xs = [max(x for x, _ in poly) * f for f in (.35, .50, .65)]
    ys = [max(y for _, y in poly) * f for f in (.35, .50, .65)]
    candidates = [(x, y) for y in ys for x in xs if point_in_polygon((x, y), poly)
                  and room_clearance((x, y), poly) >= 800]
    rng.shuffle(candidates)
    columns: list[dict[str, Any]] = []
    max_columns = min(object_counts["columns_max"], len(candidates))
    for center in candidates:
        if len(columns) >= max_columns:
            break
        if any(distance(center, tuple(c["center_mm"])) < 1200 for c in columns):
            continue
        columns.append({"id": f"C{len(columns) + 1:02d}", "center_mm": [round(center[0], 1), round(center[1], 1)],
                        "section_mm": [400.0, 400.0], "height_mm": h, "shape": "矩形柱"})

    # Give the ceiling beam and fixed pipework a wall anchor so their elevations are
    # derived from the same wall segment as their plan symbols.
    no_opening = [e for e in edges if e["id"] != door["wall_id"] and (not window or e["id"] != window["wall_id"])]
    feature_edge = max(no_opening or edges, key=lambda e: e["length"])
    beam_span = min(2600.0, feature_edge["length"] * .52)
    beam_s = (feature_edge["length"] - beam_span) / 2
    beam = None
    if object_counts["beams"]:
        beam = {"id": "B01", "wall_id": feature_edge["id"], "offset_mm": round(beam_s, 1),
                "span_mm": round(beam_span, 1), "projection_mm": 300.0,
                "bottom_height_mm": h - 600.0, "depth_mm": 300.0,
                "expression": "平面为吊顶下梁投影；立面为梁底标高和下挂高度"}
    pipe_s = feature_edge["length"] * .78
    pipe = {"id": "P01", "wall_id": feature_edge["id"], "offset_mm": round(pipe_s, 1),
            "diameter_mm": 100.0, "bottom_height_mm": 300.0, "top_height_mm": h - 200.0,
            "type": "固定排水立管", "plan_position_mm": None}
    water = {"id": "F01", "wall_id": feature_edge["id"], "offset_mm": round(feature_edge["length"] * .64, 1),
             "height_mm": 450.0, "type": "给水点", "plan_position_mm": None}
    pipes = [pipe] if object_counts["pipes"] else []
    water_points = [water] if object_counts["water_points"] else []
    for feature in pipes + water_points:
        e = next(e for e in edges if e["id"] == feature["wall_id"])
        s = feature["offset_mm"]
        feature["plan_position_mm"] = [round(e["start"][0] + e["tangent"][0] * s, 1),
                                        round(e["start"][1] + e["tangent"][1] * s, 1)]

    return Shop(index, f"SURV-{index:03d}", shape, w, d, h, wall, poly, door, window,
                columns, beam, pipes, water_points)


def new_doc() -> tuple[Any, Any]:
    doc = ezdxf.new("R2013", setup=True)
    doc.units = units.MM
    doc.header["$INSUNITS"] = units.MM
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LUNITS"] = 2
    for name, (color, linetype, _) in LAYER_DEFS.items():
        if linetype not in doc.linetypes:
            doc.linetypes.new(linetype, dxfattribs={"description": linetype})
        if name not in doc.layers:
            doc.layers.new(name, dxfattribs={"color": color, "linetype": linetype})
    return doc, doc.modelspace()


def add_tag(entity: Any, value: str) -> Any:
    """Attach machine-readable survey feature identity and dimensions to a DXF entity."""
    doc = entity.doc
    if "SURVEYGEN" not in doc.appids:
        doc.appids.new("SURVEYGEN")
    entity.set_xdata("SURVEYGEN", [(1000, value)])
    return entity


def add_text(msp: Any, text: str, pos: tuple[float, float], height: float, layer: str = "A-TEXT", rotation: float = 0) -> None:
    msp.add_text(text, dxfattribs={"insert": pos, "height": height, "rotation": rotation, "layer": layer, "style": "Standard"})


def add_line(msp: Any, a: tuple[float, float], b: tuple[float, float], layer: str, linetype: str | None = None) -> None:
    attrs = {"layer": layer}
    if linetype:
        attrs["linetype"] = linetype
    msp.add_line(a, b, dxfattribs=attrs)


def add_rect(msp: Any, x1: float, y1: float, x2: float, y2: float, layer: str, closed: bool = True) -> None:
    msp.add_lwpolyline([(x1, y1), (x2, y1), (x2, y2), (x1, y2)], close=closed, dxfattribs={"layer": layer})


def interp(edge: dict[str, Any], s: float, normal_offset: float = 0) -> tuple[float, float]:
    a, t, n = edge["start"], edge["tangent"], edge["inward"]
    return a[0] + t[0] * s + n[0] * normal_offset, a[1] + t[1] * s + n[1] * normal_offset


def draw_split_wall(msp: Any, a: tuple[float, float], b: tuple[float, float], openings: list[tuple[float, float]], layer: str) -> None:
    length = distance(a, b)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    spans = sorted((max(0.0, lo), min(length, hi)) for lo, hi in openings)
    cursor = 0.0
    for lo, hi in spans:
        if lo > cursor + 1:
            add_line(msp, (a[0] + ux * cursor, a[1] + uy * cursor), (a[0] + ux * lo, a[1] + uy * lo), layer)
        cursor = max(cursor, hi)
    if cursor < length - 1:
        add_line(msp, (a[0] + ux * cursor, a[1] + uy * cursor), b, layer)


def draw_plan(shop: Shop, path: Path) -> None:
    doc, msp = new_doc()
    poly = shop.polygon
    edges = edge_info(poly)
    outer = offset_polygon(poly, shop.wall_thickness)
    msp.add_lwpolyline(poly, close=True, dxfattribs={"layer": "A-BOUNDARY"})
    door = shop.door
    doors = [door] + ([door["side_door"]] if door.get("side_door") else [])
    window = shop.window
    for i, edge in enumerate(edges):
        op = []
        for opening_door in doors:
            if opening_door["wall_id"] == edge["id"]:
                op.append((opening_door["offset_mm"], opening_door["offset_mm"] + opening_door["width_mm"]))
        if window and window["wall_id"] == edge["id"]:
            op.append((window["offset_mm"], window["offset_mm"] + window["width_mm"]))
        draw_split_wall(msp, edge["start"], edge["end"], op, "A-WALL")
        # Project each inner opening endpoint onto the actual offset outer wall segment.
        outer_a, outer_b = outer[i], outer[(i + 1) % len(outer)]
        outer_len = distance(outer_a, outer_b)
        ux, uy = (outer_b[0]-outer_a[0])/outer_len, (outer_b[1]-outer_a[1])/outer_len
        outer_openings = []
        for opening_door in doors:
            if opening_door["wall_id"] == edge["id"]:
                stations=[]
                for station in (opening_door["offset_mm"], opening_door["offset_mm"]+opening_door["width_mm"]):
                    px,py=interp(edge,station)
                    stations.append((px-outer_a[0])*ux+(py-outer_a[1])*uy)
                outer_openings.append((min(stations),max(stations)))
        if window and window["wall_id"] == edge["id"]:
            stations=[]
            for station in (window["offset_mm"],window["offset_mm"]+window["width_mm"]):
                px,py=interp(edge,station); stations.append((px-outer_a[0])*ux+(py-outer_a[1])*uy)
            outer_openings.append((min(stations),max(stations)))
        draw_split_wall(msp, outer_a, outer_b, outer_openings, "A-WALL")
        # End caps connect inner/outer faces; the opening jambs are drawn separately.
        for s in (0.0, edge["length"]):
            inner_pt = interp(edge, s)
            outer_edge = {**edge, "start": outer[i], "tangent": ((outer[(i+1)%len(outer)][0]-outer[i][0])/distance(outer[i], outer[(i+1)%len(outer)]), (outer[(i+1)%len(outer)][1]-outer[i][1])/distance(outer[i], outer[(i+1)%len(outer)]))}
            out_len = distance(outer[i], outer[(i+1)%len(outer)])
            outer_pt = (outer_edge["start"][0] + outer_edge["tangent"][0] * (0 if s == 0 else out_len),
                        outer_edge["start"][1] + outer_edge["tangent"][1] * (0 if s == 0 else out_len))
            add_line(msp, inner_pt, outer_pt, "A-WALL")

        # Wall ID and actual length sit just inside their wall for reliable traceability.
        mid = interp(edge, edge["length"] / 2, 240)
        angle = math.degrees(math.atan2(edge["tangent"][1], edge["tangent"][0]))
        if angle > 90 or angle < -90:
            angle = (angle + 180) % 360
        add_text(msp, f"{edge['id']}  {edge['length']:.0f}", mid, 130, "A-DIM", angle)

        for opening_door in doors:
          if opening_door["wall_id"] == edge["id"]:
            s, width = opening_door["offset_mm"], opening_door["width_mm"]
            hinge = interp(edge, s)
            other = interp(edge, s + width)
            if opening_door["id"] != "D02":
                add_tag(msp.add_line(hinge, other, dxfattribs={"layer": "A-DOOR"}),
                        f"DOOR|{opening_door['id']}|{edge['id']}|{s:.1f}|{width:.1f}|{opening_door['height_mm']:.1f}")
            leaf_width = width / 2 if opening_door.get("leaf_count",1)==2 else width
            hinges = [(s, 1), (s+width, -1)] if opening_door.get("leaf_count",1)==2 else [(s,1)]
            for hs, direction in hinges:
                hinge_point = interp(edge,hs)
                # Both leaves open toward the outside; direction only selects which
                # closed-position half of the doorway the hinge swings from.
                leaf_end = (hinge_point[0] + edge["outward"][0]*leaf_width, hinge_point[1] + edge["outward"][1]*leaf_width)
                # Parallel leaf lines; the outer line starts exactly at the jamb/wall connection.
                normal=(edge["outward"][0]*40,edge["outward"][1]*40)
                add_line(msp, hinge_point, leaf_end, "A-DOOR")
                hx,hy=hinge_point[0]+edge["tangent"][0]*40*direction,hinge_point[1]+edge["tangent"][1]*40*direction
                ex,ey=leaf_end[0]+edge["tangent"][0]*40*direction,leaf_end[1]+edge["tangent"][1]*40*direction
                add_line(msp, (hx,hy), (ex,ey), "A-DOOR")
                start_angle=math.degrees(math.atan2(leaf_end[1]-hinge_point[1],leaf_end[0]-hinge_point[0]))
                closed_pt=interp(edge,hs+leaf_width*direction)
                end_angle=math.degrees(math.atan2(closed_pt[1]-hinge_point[1],closed_pt[0]-hinge_point[0]))
                while end_angle < start_angle: end_angle += 360
                if end_angle-start_angle > 180: start_angle,end_angle=end_angle,start_angle+360
                msp.add_arc(hinge_point,leaf_width,start_angle,end_angle,dxfattribs={"layer":"A-DOOR"})
            for ss in (s, s + width):
                pin, pout = interp(edge, ss), interp(edge, ss, -shop.wall_thickness)
                add_line(msp, pin, pout, "A-DOOR")
            add_text(msp, f"{opening_door['id']} {width:.0f}x{opening_door['height_mm']:.0f}", interp(edge, s + width / 2, 480), 130, "A-DIM")

        if window and window["wall_id"] == edge["id"]:
            s, width = window["offset_mm"], window["width_mm"]
            for ss in (s, s + width):
                pin, pout = interp(edge, ss), interp(edge, ss, -shop.wall_thickness)
                add_line(msp, pin, pout, "A-WINDOW")
            add_tag(msp.add_line(interp(edge, s), interp(edge, s + width), dxfattribs={"layer": "A-WINDOW"}),
                    f"WINDOW|{window['id']}|{edge['id']}|{s:.1f}|{width:.1f}|{window['sill_height_mm']:.1f}|{window['head_height_mm']:.1f}")
            add_text(msp, f"{window['id']} {window['width_mm']:.0f}", interp(edge, s + width / 2, 420), 130, "A-DIM")

    # Beam data is retained in metadata and elevations, but intentionally omitted from plan view.

    for pipe in shop.pipes:
        x, y = pipe["plan_position_mm"]
        add_tag(msp.add_circle((x, y), pipe["diameter_mm"] / 2, dxfattribs={"layer": "A-PIPE"}),
                f"PIPE|{pipe['id']}|{pipe['wall_id']}|{pipe['offset_mm']:.1f}|{pipe['diameter_mm']:.1f}|{pipe['bottom_height_mm']:.1f}|{pipe['top_height_mm']:.1f}")
        add_line(msp, (x - 150, y), (x + 150, y), "A-PIPE")
        add_line(msp, (x, y - 150), (x, y + 150), "A-PIPE")
        add_text(msp, f"{pipe['id']} DN{pipe['diameter_mm']:.0f}", (x + 100, y + 100), 120, "A-PIPE")
    for fixture in shop.water_points:
        x, y = fixture["plan_position_mm"]
        msp.add_circle((x, y), 60, dxfattribs={"layer": "A-FIXTURE"})
        add_text(msp, f"{fixture['id']} 給水", (x + 90, y + 100), 120, "A-FIXTURE")

    for col in shop.columns:
        x, y = col["center_mm"]
        sx, sy = col["section_mm"]
        add_tag(msp.add_lwpolyline([(x-sx/2,y-sy/2),(x+sx/2,y-sy/2),(x+sx/2,y+sy/2),(x-sx/2,y+sy/2)], close=True, dxfattribs={"layer":"A-COLUMN"}),
                f"COLUMN|{col['id']}|{x:.1f}|{y:.1f}|{sx:.1f}|{sy:.1f}|{col['height_mm']:.1f}")
        add_line(msp, (x - sx / 2, y), (x + sx / 2, y), "A-COLUMN")
        add_line(msp, (x, y - sy / 2), (x, y + sy / 2), "A-COLUMN")
        add_text(msp, f"{col['id']} {sx:.0f}x{sy:.0f}", (x + sx / 2 + 80, y + sy / 2 + 60), 120, "A-COLUMN")

    minx, miny = min(x for x, _ in outer), min(y for _, y in outer)
    add_text(msp, f"{shop.project_id} | {shop.shape} | 單位:mm | 合成測試數據", (minx, miny - 900), 220)
    add_text(msp, f"室內淨高 {shop.height:.0f} | 室內面積 {abs(signed_area(poly))/1e6:.2f} m2 | 墙厚 {shop.wall_thickness:.0f}",
             (minx, miny - 1250), 160)
    add_text(msp, "面積邊界：A-BOUNDARY 室內淨邊；本測試圖非實際現場測繪", (minx, miny - 1550), 140)
    doc.saveas(path)


def draw_elevation(shop: Shop, edge: dict[str, Any], path: Path) -> dict[str, Any]:
    doc, msp = new_doc()
    length, h = edge["length"], shop.height
    wall_id = edge["id"]
    # Elevations use true developed wall length x clear height; they are orthographic
    # elevations, not rotated plan drawings.
    add_line(msp, (0, 0), (length, 0), "A-WALL")
    add_line(msp, (length, 0), (length, h), "A-WALL")
    add_line(msp, (length, h), (0, h), "A-WALL")
    add_line(msp, (0, h), (0, 0), "A-WALL")
    add_line(msp, (0, 0), (length, 0), "A-GRID", "DASHED")

    openings = []
    if shop.door["wall_id"] == wall_id:
        door = shop.door
        s, end = door["offset_mm"], door["offset_mm"] + door["width_mm"]
        openings.append({"id": door["id"], "type": "door", "offset_mm": s, "width_mm": door["width_mm"],
                         "bottom_height_mm": 0.0, "top_height_mm": door["height_mm"]})
        add_tag(msp.add_lwpolyline([(s,0),(end,0),(end,door["height_mm"]),(s,door["height_mm"])], close=True, dxfattribs={"layer":"A-DOOR"}),
                f"DOOR|{door['id']}|{wall_id}|{s:.1f}|{door['width_mm']:.1f}|{door['height_mm']:.1f}")
        add_line(msp, (s, 0), (end, door["height_mm"]), "A-DOOR")
        add_text(msp, f"{door['id']} {door['width_mm']:.0f}x{door['height_mm']:.0f}", (s, door["height_mm"] + 120), 130, "A-DIM")
    side_door = shop.door.get("side_door")
    if side_door and side_door["wall_id"] == wall_id:
        s, end = side_door["offset_mm"], side_door["offset_mm"] + side_door["width_mm"]
        openings.append({"id": side_door["id"], "type": "door", "offset_mm": s, "width_mm": side_door["width_mm"], "bottom_height_mm": 0.0, "top_height_mm": side_door["height_mm"]})
        add_tag(msp.add_lwpolyline([(s,0),(end,0),(end,side_door["height_mm"]),(s,side_door["height_mm"])], close=True, dxfattribs={"layer":"A-DOOR"}), f"DOOR|{side_door['id']}|{wall_id}|{s:.1f}|{side_door['width_mm']:.1f}|{side_door['height_mm']:.1f}")
        add_text(msp, f"{side_door['id']} 单扇侧门", (s, side_door["height_mm"] + 120), 130, "A-DIM")
    if shop.window and shop.window["wall_id"] == wall_id:
        win = shop.window
        s, end = win["offset_mm"], win["offset_mm"] + win["width_mm"]
        bottom, top = win["sill_height_mm"], win["head_height_mm"]
        openings.append({"id": win["id"], "type": "window", "offset_mm": s, "width_mm": win["width_mm"],
                         "bottom_height_mm": bottom, "top_height_mm": top})
        add_tag(msp.add_lwpolyline([(s,bottom),(end,bottom),(end,top),(s,top)], close=True, dxfattribs={"layer":"A-WINDOW"}),
                f"WINDOW|{win['id']}|{wall_id}|{s:.1f}|{win['width_mm']:.1f}|{bottom:.1f}|{top:.1f}")
        add_line(msp, (s, bottom), (end, bottom), "A-WINDOW")
        add_line(msp, (s, top), (end, top), "A-WINDOW")
        add_text(msp, f"{win['id']} {win['width_mm']:.0f}x{win['height_mm']:.0f} 窗台{bottom:.0f}", (s, top + 120), 130, "A-DIM")

    beam = shop.beam
    if beam and beam["wall_id"] == wall_id:
        x1, x2 = beam["offset_mm"], beam["offset_mm"] + beam["span_mm"]
        y1, y2 = beam["bottom_height_mm"], beam["bottom_height_mm"] + beam["depth_mm"]
        add_tag(msp.add_lwpolyline([(x1,y1),(x2,y1),(x2,y2),(x1,y2)], close=True, dxfattribs={"layer":"A-BEAM"}),
                f"BEAM|{beam['id']}|{wall_id}|{beam['offset_mm']:.1f}|{beam['span_mm']:.1f}|{beam['bottom_height_mm']:.1f}|{beam['depth_mm']:.1f}")
        add_text(msp, f"{beam['id']} 梁底{y1:.0f} 下挂{beam['depth_mm']:.0f}", (x1, y1 - 180), 120, "A-BEAM")

    projected_columns = []
    for col in shop.columns:
        cx, cy = col["center_mm"]
        tx, ty = edge["tangent"]
        longitudinal = (cx - edge["start"][0]) * tx + (cy - edge["start"][1]) * ty
        sx, sy = col["section_mm"]
        projected_width = abs(tx) * sx + abs(ty) * sy
        x1, x2 = longitudinal - projected_width / 2, longitudinal + projected_width / 2
        if x2 > 0 and x1 < length:
            x1, x2 = max(0, x1), min(length, x2)
            add_tag(msp.add_lwpolyline([(x1,0),(x2,0),(x2,col["height_mm"]),(x1,col["height_mm"])], close=True, dxfattribs={"layer":"A-COLUMN"}),
                    f"COLUMN|{col['id']}|{x1:.1f}|{projected_width:.1f}|{col['height_mm']:.1f}")
            add_text(msp, f"{col['id']} 柱投影 {projected_width:.0f}", (x1, col["height_mm"] + 100), 120, "A-COLUMN")
            projected_columns.append({"id": col["id"], "offset_mm": round(longitudinal, 1),
                                      "projected_width_mm": round(projected_width, 1),
                                      "height_mm": col["height_mm"], "depth_from_wall_mm": round(room_clearance((cx, cy), shop.polygon), 1)})

    for pipe in shop.pipes:
        if pipe["wall_id"] != wall_id:
            continue
        x, dia = pipe["offset_mm"], pipe["diameter_mm"]
        add_tag(msp.add_lwpolyline([(x-dia/2,pipe["bottom_height_mm"]),(x+dia/2,pipe["bottom_height_mm"]),(x+dia/2,pipe["top_height_mm"]),(x-dia/2,pipe["top_height_mm"])], close=True, dxfattribs={"layer":"A-PIPE"}),
                f"PIPE|{pipe['id']}|{wall_id}|{x:.1f}|{dia:.1f}|{pipe['bottom_height_mm']:.1f}|{pipe['top_height_mm']:.1f}")
        add_text(msp, f"{pipe['id']} DN{dia:.0f} EL{pipe['bottom_height_mm']:.0f}-{pipe['top_height_mm']:.0f}", (x + dia / 2 + 80, pipe["top_height_mm"] - 120), 110, "A-PIPE")
    for fixture in shop.water_points:
        if fixture["wall_id"] == wall_id:
            x, y = fixture["offset_mm"], fixture["height_mm"]
            msp.add_circle((x, y), 75, dxfattribs={"layer": "A-FIXTURE"})
            add_text(msp, f"{fixture['id']} H={y:.0f}", (x + 100, y), 110, "A-FIXTURE")

    # Overall width/height dimensions and a consistent title block.
    dim_y = -500
    add_line(msp, (0, dim_y), (length, dim_y), "A-DIM")
    add_line(msp, (0, dim_y - 100), (0, dim_y + 100), "A-DIM")
    add_line(msp, (length, dim_y - 100), (length, dim_y + 100), "A-DIM")
    add_text(msp, f"{length:.0f}", (length / 2 - 180, dim_y - 190), 150, "A-DIM")
    add_line(msp, (length + 500, 0), (length + 500, h), "A-DIM")
    add_line(msp, (length + 400, 0), (length + 600, 0), "A-DIM")
    add_line(msp, (length + 400, h), (length + 600, h), "A-DIM")
    add_text(msp, f"{h:.0f}", (length + 650, h / 2), 150, "A-DIM", 90)
    add_text(msp, f"{shop.project_id} | 立面 {wall_id} | 对应平面边界段 {wall_id} | {shop.shape} | 单位:mm",
             (0, h + 650), 220)
    add_text(msp, "本图为室内正投影立面；柱为沿视线投影，管线/梁以对应墙段定位", (0, h + 350), 140)
    doc.saveas(path)
    return {"wall_id": wall_id, "file": path.name, "wall_length_mm": round(length, 1),
            "clear_height_mm": h, "openings": openings, "projected_columns": projected_columns,
            "beam_id": beam["id"] if beam and beam["wall_id"] == wall_id else None,
            "pipe_ids": [p["id"] for p in shop.pipes if p["wall_id"] == wall_id],
            "fixture_ids": [f["id"] for f in shop.water_points if f["wall_id"] == wall_id]}


def json_safe_shop(shop: Shop, elevation_records: list[dict[str, Any]], plan_name: str) -> dict[str, Any]:
    edges = edge_info(shop.polygon)
    return {
        "schema_version": "1.0", "project_id": shop.project_id,
        "data_source": "synthetic_test_fixture_not_a_real_site_survey",
        "survey_notice": "本数据为固定随机种子生成的合成测试数据，不代表真实现场测绘。实际设计前必须现场复测并由设计师核验。",
        "shape": shop.shape, "units": "mm", "plan_file": plan_name,
        "room": {"width_bbox_mm": shop.width, "depth_bbox_mm": shop.depth,
                 "clear_height_mm": shop.height, "wall_thickness_mm": shop.wall_thickness,
                 "area_mm2": round(abs(signed_area(shop.polygon)), 2),
                 "area_m2": round(abs(signed_area(shop.polygon)) / 1_000_000, 4),
                 "perimeter_mm": round(sum(e["length"] for e in edges), 2)},
        "boundary": [{"x_mm": round(x, 2), "y_mm": round(y, 2)} for x, y in shop.polygon],
        "walls": [{"id": e["id"], "start_mm": [round(v, 2) for v in e["start"]],
                   "end_mm": [round(v, 2) for v in e["end"]], "length_mm": round(e["length"], 2),
                   "elevation_file": f"{shop.project_id.lower()}_elevation_{e['index'] + 1:02d}_{e['id'].lower()}.dxf"}
                  for e in edges],
        "door": shop.door, "window": shop.window,
        "columns": shop.columns, "beams": [shop.beam] if shop.beam else [], "pipes": shop.pipes,
        "fixed_fixtures": shop.water_points, "elevations": elevation_records,
        "layer_legend": {name: info[2] for name, info in LAYER_DEFS.items()},
        "geometry_policy": {"area_boundary": "A-BOUNDARY is the interior net boundary; wall thickness offsets outward",
                            "plan_beam": "beam is intentionally omitted from plan view; retained in elevation and metadata",
                            "column_elevation": "column is shown as orthographic sightline projection and records distance from wall",
                            "non_derivable_data": "height, door/window opening, beam and pipe data are explicit synthetic parameters"}
    }


def write_shop(shop: Shop, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    plan_name = f"{shop.project_id.lower()}_plan.dxf"
    draw_plan(shop, out_dir / plan_name)
    records = []
    for edge in edge_info(shop.polygon):
        name = f"{shop.project_id.lower()}_elevation_{edge['index'] + 1:02d}_{edge['id'].lower()}.dxf"
        records.append(draw_elevation(shop, edge, out_dir / name))
    metadata = json_safe_shop(shop, records, plan_name)
    metadata_path = out_dir / f"{shop.project_id.lower()}_metadata.json"
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


def default_config() -> dict[str, Any]:
    return {"seed": 20261020, "count": 10,
            "shape_cycle": ["矩形", "正方形", "L型", "T型", "凹字形(U型)", "多边形", "不规则形", "矩形", "L型", "不规则形"],
            "width_range_mm": [6200, 11200], "depth_range_mm": [6500, 12800],
            "height_range_mm": [3000, 4300], "wall_thickness_mm": [180, 200, 240],
            "object_counts": {"doors": 1, "windows": 0, "columns_max": 2, "beams": 1,
                              "pipes": 1, "water_points": 1}}


def load_config(path: Path | None, seed: int | None, count: int | None) -> dict[str, Any]:
    cfg = default_config()
    if path:
        user_cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg.update(user_cfg)
    if seed is not None:
        cfg["seed"] = seed
    if count is not None:
        cfg["count"] = count
    for key in ("width_range_mm", "depth_range_mm", "height_range_mm"):
        bounds = cfg[key]
        if len(bounds) != 2 or bounds[0] <= 0 or bounds[1] < bounds[0]:
            raise ValueError(f"配置 {key} 必须是递增的两个正数")
    if cfg["count"] < 1 or cfg["count"] > 100:
        raise ValueError("count 必须在 1 到 100 之间")
    counts = default_config()["object_counts"]
    counts.update(cfg.get("object_counts", {}))
    cfg["object_counts"] = counts
    if counts["doors"] != 1:
        raise ValueError("object_counts.doors 当前必须为 1，入口门是图组必需对象")
    if counts["columns_max"] < 0 or counts["columns_max"] > 10:
        raise ValueError("object_counts.columns_max 必须在 0 到 10 之间")
    for name in ("windows", "beams", "pipes", "water_points"):
        if counts[name] not in (0, 1):
            raise ValueError(f"object_counts.{name} 当前支持 0 或 1")
    if not cfg["shape_cycle"]:
        raise ValueError("shape_cycle 不能为空")
    return cfg


def main() -> int:
    parser = argparse.ArgumentParser(description="生成门店测绘平面与逐墙立面 DXF 测试数据")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="输出目录（默认 output/）")
    parser.add_argument("--config", type=Path, help="JSON 配置路径")
    parser.add_argument("--seed", type=int, help="覆盖随机种子")
    parser.add_argument("--count", type=int, help="覆盖生成组数")
    args = parser.parse_args()
    try:
        cfg = load_config(args.config, args.seed, args.count)
        rng = random.Random(cfg["seed"])
        args.output.mkdir(parents=True, exist_ok=True)
        shops = []
        for i in range(1, cfg["count"] + 1):
            shape = cfg["shape_cycle"][(i - 1) % len(cfg["shape_cycle"])]
            shop = make_shop(i, shape, rng, cfg)
            directory = args.output / f"store_{i:03d}"
            metadata = write_shop(shop, directory)
            shops.append({"shop": shop, "metadata": metadata, "directory": directory})
        # Imported lazily to keep generator usable on its own.
        from validate_store_surveys import validate_dataset
        report = validate_dataset(shops, args.output)
        print(f"生成完成：{len(shops)} 组，输出目录：{args.output.resolve()}")
        print(f"自动校验：{report['passed']}/{report['total']} 组通过；报告：{(args.output / 'validation_report.md').resolve()}")
        return 0 if report["passed"] == report["total"] else 2
    except Exception as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
