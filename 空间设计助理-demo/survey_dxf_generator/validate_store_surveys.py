#!/usr/bin/env python3
"""Independent DXF read-back and dataset consistency checks."""
from __future__ import annotations

import json
import math
import argparse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import ezdxf


REQUIRED_LAYERS = {"A-WALL", "A-DOOR", "A-COLUMN", "A-BEAM", "A-PIPE", "A-WINDOW",
                   "A-DIM", "A-TEXT", "A-BOUNDARY", "A-FIXTURE", "A-GRID"}


def polygon_area(vertices: list[tuple[float, float]]) -> float:
    """Independent shoelace implementation applied to the DXF's saved vertices."""
    acc = 0.0
    for i, (x1, y1) in enumerate(vertices):
        x2, y2 = vertices[(i + 1) % len(vertices)]
        acc += x1 * y2 - x2 * y1
    return abs(acc) / 2


def point_in_polygon(point: tuple[float, float], vertices: list[tuple[float, float]]) -> bool:
    x, y = point
    inside = False
    for i, (x1, y1) in enumerate(vertices):
        x2, y2 = vertices[(i + 1) % len(vertices)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def point_edge_distance(point: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(point[0] - (a[0] + t * dx), point[1] - (a[1] + t * dy))


def proper_cross(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]) -> bool:
    def orient(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return orient(a, b, c) * orient(a, b, d) < 0 and orient(c, d, a) * orient(c, d, b) < 0


def xdata_values(doc: Any, appid: str = "SURVEYGEN") -> list[str]:
    values = []
    for entity in doc.modelspace():
        if entity.has_xdata(appid):
            values.extend(str(value) for code, value in entity.get_xdata(appid) if code == 1000)
    return values


def validate_shop(shop_item: dict[str, Any]) -> dict[str, Any]:
    shop = shop_item["shop"]
    meta = shop_item["metadata"]
    folder: Path = shop_item["directory"]
    errors: list[str] = []
    checks: list[str] = []
    expected_files = [meta["plan_file"], Path(meta["plan_file"]).with_name(f"{shop.project_id.lower()}_metadata.json").name]
    expected_files += [record["file"] for record in meta["elevations"]]
    for name in expected_files:
        if not (folder / name).is_file():
            errors.append(f"缺少文件：{name}")
    if errors:
        return {"project_id": shop.project_id, "shape": shop.shape, "area_m2": meta["room"]["area_m2"],
                "elevation_count": len(meta["elevations"]), "status": "FAIL", "checks": checks, "errors": errors}

    plan_doc = ezdxf.readfile(folder / meta["plan_file"])
    plan_msp = plan_doc.modelspace()
    boundary_entities = [e for e in plan_msp if e.dxf.layer == "A-BOUNDARY" and e.dxftype() == "LWPOLYLINE"]
    if len(boundary_entities) != 1:
        errors.append(f"平面图应有 1 条闭合 A-BOUNDARY，实际 {len(boundary_entities)} 条")
    else:
        boundary = boundary_entities[0]
        vertices = [(float(v[0]), float(v[1])) for v in boundary.get_points("xy")]
        if not boundary.closed:
            errors.append("DXF 中的室内边界未闭合")
        if len(vertices) != len(meta["boundary"]):
            errors.append("DXF 边界顶点数与 metadata 不一致")
        for i in range(len(vertices)):
            for j in range(i + 1, len(vertices)):
                if j in (i, (i + 1) % len(vertices)) or i == (j + 1) % len(vertices):
                    continue
                if proper_cross(vertices[i], vertices[(i + 1) % len(vertices)], vertices[j], vertices[(j + 1) % len(vertices)]):
                    errors.append(f"DXF 边界边 {i + 1} 与边 {j + 1} 自相交")
        computed_area = polygon_area(vertices)
        expected_area = float(meta["room"]["area_mm2"])
        if abs(computed_area - expected_area) > max(1.0, expected_area * 1e-8):
            errors.append(f"DXF 独立面积 {computed_area:.2f} mm² 与 metadata {expected_area:.2f} mm² 不一致")
        if abs(computed_area / 1e6 - meta["room"]["area_m2"]) > .0001:
            errors.append("m² 面积换算不一致")
        checks.append("DXF 平面闭合边界和独立面积复算通过")
    if plan_doc.header.get("$INSUNITS") != 4:
        errors.append(f"平面 DXF $INSUNITS 应为毫米(4)，实际 {plan_doc.header.get('$INSUNITS')}")
    plan_layer_names = {layer.dxf.name for layer in plan_doc.layers}
    if not REQUIRED_LAYERS.issubset(plan_layer_names):
        missing = sorted(REQUIRED_LAYERS - plan_layer_names)
        errors.append(f"平面图缺少图层：{', '.join(missing)}")
    if plan_doc.audit().errors:
        errors.append(f"平面 DXF 审计发现 {len(plan_doc.audit().errors)} 个错误")
    plan_tags = xdata_values(plan_doc)
    checks.append("平面 DXF 可重新读取，单位、图层已检查")

    elevations: dict[str, tuple[Any, list[str]]] = {}
    all_tags = {"plan": plan_tags}
    if len(meta["elevations"]) != len(meta["walls"]):
        errors.append("立面数量必须与边界墙段数量一致")
    for record in meta["elevations"]:
        path = folder / record["file"]
        doc = ezdxf.readfile(path)
        if doc.header.get("$INSUNITS") != 4:
            errors.append(f"{record['file']} 单位不是毫米")
        layers = {layer.dxf.name for layer in doc.layers}
        if not REQUIRED_LAYERS.issubset(layers):
            errors.append(f"{record['file']} 缺少规范图层")
        if doc.audit().errors:
            errors.append(f"{record['file']} DXF 审计发现 {len(doc.audit().errors)} 个错误")
        tags = xdata_values(doc)
        elevations[record["wall_id"]] = (doc, tags)
        all_tags[record["wall_id"]] = tags
        wall = next((w for w in meta["walls"] if w["id"] == record["wall_id"]), None)
        if not wall or abs(wall["length_mm"] - record["wall_length_mm"]) > .1:
            errors.append(f"立面 {record['wall_id']} 与平面墙段长度不一致")
        if abs(record["clear_height_mm"] - meta["room"]["clear_height_mm"]) > .1:
            errors.append(f"立面 {record['wall_id']} 层高与平面参数不一致")
    checks.append(f"{len(elevations)} 张逐墙立面均可重新读取，墙长和层高对应")

    # Paired feature tags are written into both plan and the corresponding elevation.
    door = meta["door"]
    wall_lengths = {wall["id"]: float(wall["length_mm"]) for wall in meta["walls"]}
    if door["wall_id"] not in wall_lengths or door["offset_mm"] < 0 or door["width_mm"] <= 0 or door["offset_mm"] + door["width_mm"] > wall_lengths.get(door["wall_id"], 0):
        errors.append("门洞超出其对应墙段")
    door_expected = f"DOOR|{door['id']}|{door['wall_id']}|{door['offset_mm']:.1f}|{door['width_mm']:.1f}|{door['height_mm']:.1f}"
    if door_expected not in plan_tags or door_expected not in all_tags.get(door["wall_id"], []):
        errors.append("門洞在平面與對應立面中的識別/位置/尺寸標記不一致")
    else:
        checks.append("门洞位置、宽度、高度在平面与对应立面一致")
    window = meta["window"]
    if window:
        if window["wall_id"] not in wall_lengths or window["offset_mm"] < 0 or window["width_mm"] <= 0 or window["offset_mm"] + window["width_mm"] > wall_lengths.get(window["wall_id"], 0):
            errors.append("窗洞超出其对应墙段")
        if window["wall_id"] == door["wall_id"] and max(door["offset_mm"], window["offset_mm"]) < min(door["offset_mm"] + door["width_mm"], window["offset_mm"] + window["width_mm"]):
            errors.append("门窗开口在同一墙段上发生重叠")
        top = window["head_height_mm"]
        window_expected = f"WINDOW|{window['id']}|{window['wall_id']}|{window['offset_mm']:.1f}|{window['width_mm']:.1f}|{window['sill_height_mm']:.1f}|{top:.1f}"
        if window_expected not in plan_tags or window_expected not in all_tags.get(window["wall_id"], []):
            errors.append("窗在平面与对应立面的识别/位置/尺寸标记不一致")
        else:
            checks.append("窗洞位置、宽度、窗台和窗顶高度在平面与对应立面一致")
    for beam in meta["beams"]:
        beam_prefix = f"BEAM|{beam['id']}|{beam['wall_id']}|{beam['offset_mm']:.1f}|{beam['span_mm']:.1f}|{beam['bottom_height_mm']:.1f}|{beam['depth_mm']:.1f}"
        if beam_prefix not in all_tags.get(beam["wall_id"], []):
            errors.append(f"梁 {beam['id']} 对应立面的高度/尺寸标记不一致")
    if meta["beams"]:
        checks.append("平面不绘梁投影；梁信息保留并与对应立面核对")
    for pipe in meta["pipes"]:
        if pipe["wall_id"] not in wall_lengths or not 0 <= pipe["offset_mm"] <= wall_lengths.get(pipe["wall_id"], 0):
            errors.append(f"管道 {pipe['id']} 锚点超出墙段")
        tag = f"PIPE|{pipe['id']}|{pipe['wall_id']}|{pipe['offset_mm']:.1f}|{pipe['diameter_mm']:.1f}|{pipe['bottom_height_mm']:.1f}|{pipe['top_height_mm']:.1f}"
        if tag not in plan_tags or tag not in all_tags.get(pipe["wall_id"], []):
            errors.append(f"管道 {pipe['id']} 平面与立面数据不一致")
    if meta["pipes"]:
        checks.append("固定立管平面位置、管径和立面高度一致")

    boundary_coords = [(float(p["x_mm"]), float(p["y_mm"])) for p in meta["boundary"]]
    for col in meta["columns"]:
        x, y = col["center_mm"]
        sx, sy = col["section_mm"]
        tag = f"COLUMN|{col['id']}|{x:.1f}|{y:.1f}|{sx:.1f}|{sy:.1f}|{col['height_mm']:.1f}"
        if tag not in plan_tags:
            errors.append(f"柱 {col['id']} 缺少平面实体数据")
        if not any(any(t.startswith(f"COLUMN|{col['id']}|") for t in tags) for wall, tags in all_tags.items() if wall != "plan"):
            errors.append(f"柱 {col['id']} 缺少立面投影")
        clearance = min(point_edge_distance((x, y), boundary_coords[i], boundary_coords[(i + 1) % len(boundary_coords)])
                        for i in range(len(boundary_coords)))
        required = math.hypot(sx / 2, sy / 2) + 100
        if not point_in_polygon((x, y), boundary_coords) or clearance < required:
            errors.append(f"柱 {col['id']} 不在室内边界内或与墙边净距不足")
    if meta["columns"]:
        checks.append(f"{len(meta['columns'])} 根柱有平面定位及立面投影")

    if not meta["survey_notice"].strip() or meta["data_source"] != "synthetic_test_fixture_not_a_real_site_survey":
        errors.append("缺少合成数据/人工实测提示")
    checks.append("元数据注明合成数据，未冒称真实测绘")
    return {"project_id": shop.project_id, "shape": shop.shape, "area_m2": meta["room"]["area_m2"],
            "elevation_count": len(meta["elevations"]), "status": "PASS" if not errors else "FAIL",
            "checks": checks, "errors": errors}


def validate_dataset(shops: list[dict[str, Any]], output_dir: Path) -> dict[str, Any]:
    results = [validate_shop(item) for item in shops]
    report = {"total": len(results), "passed": sum(r["status"] == "PASS" for r in results), "stores": results}
    (output_dir / "validation_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 门店测绘 DXF 自动校验报告", "", f"生成/校验组数：{report['total']}；通过：{report['passed']}；失败：{report['total'] - report['passed']}", "",
             "所有输入均为合成测试数据，不代表实际现场测绘。", "", "| 项目 | 形状 | 室内净面积 | 立面数 | 状态 |", "|---|---|---:|---:|---|"]
    for result in results:
        lines.append(f"| {result['project_id']} | {result['shape']} | {result['area_m2']:.2f} m² | {result['elevation_count']} | {result['status']} |")
    for result in results:
        lines.extend(["", f"## {result['project_id']}：{result['status']}", ""])
        lines.extend([f"- 通过：{check}" for check in result["checks"]])
        lines.extend([f"- 错误：{error}" for error in result["errors"]] or ["- 错误：无"])
    lines.extend(["", "## 检查项目", "", "- DXF 重新读取、毫米单位、规范图层。", "- A-BOUNDARY 闭合，使用 DXF 已保存顶点独立复算面积。", "- 立面墙段长度、层高与平面元数据对应。", "- 门窗、梁、立管在平面及对应立面使用相同结构化实体标记。", "- 柱具备平面定位和至少一个立面投影。", "- 元数据显式标注合成数据来源。", ""])
    (output_dir / "validation_report.md").write_text("\n".join(lines), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="重新校验 output/store_NNN 中已生成的 DXF 图组")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "output",
                        help="含 store_NNN 子目录的输出目录")
    args = parser.parse_args()
    items = []
    for folder in sorted(args.output.glob("store_*")):
        metadata_files = list(folder.glob("*_metadata.json"))
        if len(metadata_files) != 1:
            print(f"跳过 {folder.name}：metadata 文件数量为 {len(metadata_files)}")
            continue
        meta = json.loads(metadata_files[0].read_text(encoding="utf-8"))
        shop = SimpleNamespace(project_id=meta["project_id"], shape=meta["shape"])
        items.append({"shop": shop, "metadata": meta, "directory": folder})
    report = validate_dataset(items, args.output)
    print(f"校验完成：{report['passed']}/{report['total']} 组通过；报告：{(args.output / 'validation_report.md').resolve()}")
    return 0 if report["passed"] == report["total"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
