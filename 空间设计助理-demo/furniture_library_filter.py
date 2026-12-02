#!/usr/bin/env python3
"""Scan and filter furniture DXF assets using optional metadata constraints.

Usage:
  python furniture_library_filter.py --library "D:\\cad\\家具构建库" \
    --store-type 咖啡厅 --zone 就餐区 --available-width-mm 5000 \
    --available-depth-mm 3500 --available-height-mm 2800 --json-out candidates.json

Missing metadata fields are deliberately not treated as rejection criteria.
"""
from __future__ import annotations
import argparse, json
from pathlib import Path
from typing import Any

def rotations(size: dict[str, Any]):
    w, d = size.get("width"), size.get("depth")
    if not isinstance(w, (int,float)) or not isinstance(d,(int,float)):
        return []
    h=size.get("height")
    return [{"rotation_deg":0,"width_mm":float(w),"depth_mm":float(d),"height_mm":float(h) if isinstance(h,(int,float)) else None},
            {"rotation_deg":90,"width_mm":float(d),"depth_mm":float(w),"height_mm":float(h) if isinstance(h,(int,float)) else None}]

def screen_one(meta_path: Path, store_type: str, zone: str, available: dict[str, Any], style: str|None=None):
    warnings=[]
    try: meta=json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except Exception as exc: return None,[f"metadata无法读取：{exc}"]
    # Each criterion is checked only if the corresponding metadata is present.
    if meta.get("store_types") and store_type not in meta["store_types"]: return None,["店型不匹配"]
    if meta.get("zones") and zone not in meta["zones"]: return None,["分区不匹配"]
    if style and meta.get("styles") and style not in meta["styles"]: return None,["风格不匹配"]
    views=meta.get("views") or {}
    plan_value=views.get("plan")
    if not plan_value: return None,["未提供平面图路径"]
    plan_path=(meta_path.parent/plan_value).resolve()
    if not plan_path.is_file(): return None,[f"平面文件不存在：{plan_path}"]
    size=meta.get("overall_size_mm") or {}
    options=rotations(size)
    if not options: warnings.append("缺少有效长宽，跳过尺寸筛选")
    fit=[]
    for opt in options:
        if available.get("width") is not None and opt["width_mm"]>available["width"]: continue
        if available.get("depth") is not None and opt["depth_mm"]>available["depth"]: continue
        if available.get("height") is not None and opt["height_mm"] is not None and opt["height_mm"]>available["height"]: continue
        fit.append(opt)
    if options and not fit: return None,["所有朝向均超出分区可用尺寸"]
    if size.get("height") is None: warnings.append("高度未知，跳过高度筛选")
    constraints=meta.get("placement_constraints") or {}
    mounting=constraints.get("mounting")
    if mounting and not isinstance(mounting,list): mounting=[mounting]
    item={"id":meta.get("id",meta_path.parent.name),"name":meta.get("name",meta_path.parent.name),
          "metadata_path":str(meta_path),"plan_path":str(plan_path),"front_elevation_path":None,
          "store_type":store_type,"zone":zone,"fit_options":fit,
          "metadata_size_mm":[size.get("width"),size.get("depth")],
          "mounting_options":mounting or [],"avoid_doors":constraints.get("avoid_doors"),
          "below_windows":constraints.get("below_windows"),"base_point":meta.get("base_point",{}),
          "plan_orientation":meta.get("plan_orientation",{}),"warnings":warnings}
    elev=views.get("front_elevation")
    if elev:
        ep=(meta_path.parent/elev).resolve()
        if ep.is_file(): item["front_elevation_path"]=str(ep)
        else: item["warnings"].append(f"立面路径已声明但文件缺失：{ep}")
    else: item["warnings"].append("未声明立面文件，仅可插入平面")
    return item,warnings

def scan(library: Path, store_type: str, zone: str, available: dict[str, Any], style=None):
    results=[]; rejected=[]
    for mp in sorted(library.rglob("metadata.json")):
        item,why=screen_one(mp,store_type,zone,available,style)
        if item: results.append(item)
        else: rejected.append({"metadata":str(mp),"reasons":why})
    return {"library":str(library),"filters":{"store_type":store_type,"zone":zone,"available_mm":available,"style":style},"candidates":results,"rejected":rejected}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--library",type=Path,required=True); ap.add_argument("--store-type",required=True); ap.add_argument("--zone",required=True)
    ap.add_argument("--available-width-mm",type=float); ap.add_argument("--available-depth-mm",type=float); ap.add_argument("--available-height-mm",type=float)
    ap.add_argument("--style"); ap.add_argument("--json-out",type=Path,required=True)
    a=ap.parse_args(); result=scan(a.library,a.store_type,a.zone,{"width":a.available_width_mm,"depth":a.available_depth_mm,"height":a.available_height_mm},a.style)
    a.json_out.parent.mkdir(parents=True,exist_ok=True); a.json_out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(f"合格家具：{len(result['candidates'])}；排除：{len(result['rejected'])}；结果：{a.json_out}")
if __name__=="__main__": main()
