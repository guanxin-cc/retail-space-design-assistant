"""Independent post-generation checks for store-design packages."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import ezdxf


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def check_store(folder: Path) -> dict:
    package_file = folder / "design_package.json"
    if not package_file.exists():
        return {"store": folder.name, "status": "FAIL", "errors": ["design_package.json缺失"]}
    package = json.loads(package_file.read_text(encoding="utf-8"))
    errors = []
    plan = folder / f"{folder.name}_design_plan.dxf"
    elevations = sorted(folder.glob(f"{folder.name}_design_W*.dxf"))
    required_count = int(package.get("validation", {}).get("wall_elevation_mapping_count", 0))
    if not plan.exists():
        errors.append("设计平面DXF缺失")
    if len(elevations) != required_count or len(elevations) < 4:
        errors.append(f"立面文件数量不匹配：期望{required_count}，实际{len(elevations)}")
    for path in ([plan] if plan.exists() else []) + elevations:
        try:
            doc = ezdxf.readfile(path)
            if int(doc.header.get("$INSUNITS", 0)) != 4:
                errors.append(f"{path.name}单位标记不是毫米")
            if len(doc.modelspace()) == 0:
                errors.append(f"{path.name}模型空间为空")
        except Exception as exc:
            errors.append(f"{path.name}无法回读：{exc}")
    if plan.exists():
        doc = ezdxf.readfile(plan)
        missing_layers = [name for name in ("D-ZONE", "D-FURNITURE", "D-CIRCULATION", "D-HARD-FINISH", "D-MATERIAL-TAG", "D-TEXT") if name not in doc.layers]
        if missing_layers:
            errors.append("缺少设计图层：" + ", ".join(missing_layers))
        if len([e for e in doc.modelspace() if e.dxf.layer == "D-FURNITURE"]) == 0:
            errors.append("没有家具/设备深化对象")
    for name, expected in package.get("source_integrity", {}).get("original_files_sha256", {}).items():
        backup = folder / "source_backup" / name
        if not backup.exists() or digest(backup) != expected:
            errors.append(f"源图备份hash校验失败：{name}")
    validation = package.get("validation", {})
    if not validation.get("source_entities_unchanged_in_design_files"):
        errors.append("设计DXF中的源实体几何一致性未通过")
    if not validation.get("original_files_unchanged"):
        errors.append("输入原文件完整性未通过")
    return {"store": package.get("project_id", folder.name), "status": "PASS" if not errors else "FAIL", "shape": package.get("site", {}).get("shape", ""), "brand": package.get("brand", {}).get("name", ""), "area_m2": package.get("site", {}).get("area_m2"), "plan": plan.name, "elevations": len(elevations), "furniture": len(package.get("layout", {}).get("furniture", [])), "units_mm": validation.get("units_mm"), "source_unchanged": validation.get("original_files_unchanged"), "errors": errors}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path, help="生成结果目录，例如 runs/test_5")
    args = ap.parse_args()
    rows = [check_store(p) for p in sorted(args.output.glob("store_*")) if p.is_dir()]
    failures = [row for row in rows if row["status"] != "PASS"]
    report = {"output": str(args.output), "tested": len(rows), "passed": len(rows)-len(failures), "failed": len(failures), "results": rows}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "independent_validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"校验目录：{args.output}", f"测试 {len(rows)} 组；通过 {len(rows)-len(failures)}；失败 {len(failures)}", ""]
    for row in rows:
        lines.append(f"- {row['store']} | {row['status']} | {row.get('shape')} | {row.get('brand')} | 平面+{row.get('elevations')}立面 | 家具{row.get('furniture')}件 | 源图未改={row.get('source_unchanged')}")
        lines.extend([f"  - {e}" for e in row["errors"]])
    (args.output / "independent_validation.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
