#!/usr/bin/env python3
"""Read store survey DXF packages: geometry, entrances, labels, and hard omissions."""
from __future__ import annotations
import argparse, json, math, re
from pathlib import Path
from typing import Any
import ezdxf

REQUIRED_PLAN_LAYERS={"A-WALL","A-DOOR","A-COLUMN","A-BEAM","A-PIPE","A-DIM","A-TEXT","A-BOUNDARY","A-FIXTURE"}
REQUIRED_ELEVATION_LAYERS={"A-WALL","A-DOOR","A-COLUMN","A-BEAM","A-PIPE","A-DIM","A-TEXT","A-GRID"}

def area(poly):
    return abs(sum(poly[i][0]*poly[(i+1)%len(poly)][1]-poly[(i+1)%len(poly)][0]*poly[i][1] for i in range(len(poly)))/2)
def tags(doc):
    out=[]
    for e in doc.modelspace():
        try: out += [v for code,v in e.get_xdata("SURVEYGEN") if code==1000]
        except (ezdxf.DXFError, ValueError): pass
    return out
def labels(doc):
    out=[]
    for e in doc.modelspace():
        if e.dxf.layer.upper() not in {"A-DIM","A-TEXT"}: continue
        if e.dxftype()=="TEXT": text=e.dxf.text
        elif e.dxftype()=="MTEXT": text=e.text
        else: continue
        text=re.sub(r"\\[A-Za-z][^;]*;", "", text).strip()
        if text: out.append({"layer":e.dxf.layer,"text":text})
    return out
def read_group(folder:Path):
    errors=[]; notes=[]; metadata=None
    plans=sorted(folder.glob("*plan.dxf"))
    meta_files=sorted(folder.glob("*metadata.json"))
    if len(plans)!=1: errors.append(f"平面图应有且仅有1张，实际{len(plans)}张")
    if len(meta_files)!=1: errors.append(f"metadata应有且仅有1份，实际{len(meta_files)}份")
    if not plans: return {"group":folder.name,"status":"缺项","area_m2":None,"entrances":[],"labels":[],"missing":errors}
    if len(meta_files)==1:
        try: metadata=json.loads(meta_files[0].read_text(encoding="utf-8"))
        except Exception as ex: errors.append(f"metadata无法读取：{ex}")
    plan=ezdxf.readfile(plans[0]); units=int(plan.header.get("$INSUNITS",0)); layers={x.dxf.name.upper() for x in plan.layers}
    missing_layers=[f"平面图：{x}" for x in sorted(REQUIRED_PLAN_LAYERS-layers)]
    for x in sorted(REQUIRED_PLAN_LAYERS-layers): errors.append(f"平面图缺少约定图层 {x}")
    if units!=4: errors.append(f"平面图单位需为毫米，$INSUNITS={units}")
    boundaries=[]
    for e in plan.modelspace():
        if e.dxf.layer.upper()!="A-BOUNDARY": continue
        pts=[]; closed=False
        if e.dxftype()=="LWPOLYLINE": pts=[(float(p[0]),float(p[1])) for p in e.get_points("xy")]; closed=e.closed
        elif e.dxftype()=="POLYLINE": pts=[(float(v.dxf.location.x),float(v.dxf.location.y)) for v in e.vertices]; closed=e.is_closed
        if closed and len(pts)>=3: boundaries.append((pts,area(pts)))
    if len(boundaries)!=1: errors.append(f"A-BOUNDARY闭合轮廓应恰有1个，实际{len(boundaries)}个")
    area_m2=boundaries[0][1]/1e6 if boundaries else None
    plan_tags=tags(plan); entrances=[]
    for tag in plan_tags:
        m=re.match(r"DOOR\|([^|]+)\|([^|]+)\|([\d.]+)\|([\d.]+)\|([\d.]+)",tag)
        if m: entrances.append({"id":m[1],"wall_id":m[2],"offset_mm":float(m[3]),"width_mm":float(m[4]),"height_mm":float(m[5]),"source":"SURVEYGEN XDATA"})
    if not entrances:
        # Fallback: visible entrance labels are reportable but not geometry-confirmed.
        for x in labels(plan):
            m=re.search(r"\b(D\d{2})\b",x["text"],re.I)
            if m: entrances.append({"id":m[1].upper(),"source":"visible text only; location/dimensions need review"})
    if metadata and isinstance(metadata.get("door"),dict) and metadata["door"].get("side_door"):
        sd=metadata["door"]["side_door"]; entrances.append({"id":sd["id"],"wall_id":sd["wall_id"],"offset_mm":sd["offset_mm"],"width_mm":sd["width_mm"],"height_mm":sd["height_mm"],"source":"metadata (plan XDATA absent)"})
        if not any(t.startswith("DOOR|D02|") for t in plan_tags): errors.append("侧门 D02 仅能从 metadata 读取，平面缺少可解析的门洞几何标签")
    if not any(x["id"]=="D01" for x in entrances): errors.append("缺少主入口 D01 的机器可读门洞标记")
    if not any(x["id"]=="D02" for x in entrances): notes.append("未识别侧门 D02；若本店型要求侧门，请补充")
    plan_labels=labels(plan)
    if not plan_labels: errors.append("平面图缺少 A-DIM/A-TEXT 可读标签")
    elevations=sorted(p for p in folder.glob("*.dxf") if "elevation" in p.name.lower())
    expected=len(metadata.get("walls",[])) if metadata else None
    if expected is not None and len(elevations)!=expected: errors.append(f"立面数量与墙段数不符：墙段{expected}，立面{len(elevations)}")
    elif not elevations: errors.append("未找到立面DXF")
    elevation_info=[]
    found_plan_layers=sorted(layers & REQUIRED_PLAN_LAYERS)
    found_elevation_layers=set()
    missing_elevation_layers=set()
    for f in elevations:
        d=ezdxf.readfile(f); ls={x.dxf.name.upper() for x in d.layers}; miss=sorted(REQUIRED_ELEVATION_LAYERS-ls)
        found_elevation_layers.update(ls & REQUIRED_ELEVATION_LAYERS)
        missing_elevation_layers.update(miss)
        if int(d.header.get("$INSUNITS",0))!=4: errors.append(f"{f.name}单位不是毫米")
        if miss: errors.append(f"{f.name}缺少约定图层：{', '.join(miss)}")
        if d.audit().errors: errors.append(f"{f.name} DXF审计错误数 {len(d.audit().errors)}")
        elevation_info.append({"file":f.name,"labels":labels(d),"tags":tags(d)})
    if plan.audit().errors: errors.append(f"平面DXF审计错误数 {len(plan.audit().errors)}")
    missing_layers.extend(f"立面图：{x}" for x in sorted(missing_elevation_layers))
    return {"group":folder.name,"plan_file":plans[0].name,"units":"mm" if units==4 else f"unit_code_{units}","area_m2":round(area_m2,3) if area_m2 is not None else None,"entrances":entrances,"labels":plan_labels,"plan_tags":plan_tags,"elevation_count":len(elevations),"elevations":elevation_info,"found_plan_layers":found_plan_layers,"found_elevation_layers":sorted(found_elevation_layers),"missing_layers":missing_layers,"missing":errors,"notes":notes,"status":"通过" if not errors else "缺项"}

def render_text_report(result, input_path:Path):
    """Render only agreed layers, area, entrances, and missing-item summary."""
    lines=[f"门店测绘图解析报告：{result.get('group','未知组')}", "="*42, "约定图层解析："]
    lines.append(f"- 平面图：{', '.join(result.get('found_plan_layers',[])) or '未识别到约定图层'}")
    lines.append(f"- 立面图：{', '.join(result.get('found_elevation_layers',[])) or '未识别到约定图层'}")
    lines.extend(["", "面积："])
    lines.append(f"- {result['area_m2']} m²" if result.get('area_m2') is not None else "- 缺少可计算的闭合面积边界")
    lines.extend(["", "入口："])
    entrances=result.get('entrances',[])
    if entrances:
        for d in entrances:
            dims=[]
            for key,label in (("wall_id","墙段"),("offset_mm","距墙端"),("width_mm","宽"),("height_mm","高")):
                if d.get(key) is not None: dims.append(f"{label} {d[key]}")
            lines.append(f"- {d.get('id','未编号')}："+("，".join(dims) or "尺寸/位置待核验")+f"；来源：{d.get('source','DXF')}")
    else: lines.append("- 缺少可识别的入口")
    lines.extend(["", "图纸缺项："])
    missing=[]
    missing.extend(f"缺少图层 {x}" for x in result.get('missing_layers',[]))
    if result.get('area_m2') is None: missing.append("缺少可计算的面积边界")
    if not entrances: missing.append("缺少出入口信息")
    if not result.get('plan_file'): missing.append("缺少平面图")
    if result.get('elevation_count',0)==0: missing.append("缺少立面图")
    lines.extend(f"- {x}" for x in (missing or ["无"]))
    return "\n".join(lines)+"\n"

def main():
    ap=argparse.ArgumentParser(description="解析约定图层、面积、入口、标签并检查硬性缺项")
    ap.add_argument("input",type=Path,help="包含store_001等组目录的输入目录")
    ap.add_argument("--count",type=int,default=5,help="按目录名排序读取前N组")
    ap.add_argument("--output",type=Path,default=Path("survey_read_report.json"))
    ap.add_argument("--report-dir",type=Path,default=None,help="逐组文字报告输出目录；默认与JSON报告同级并命名为 <报告名>_reports")
    a=ap.parse_args(); groups=sorted(x for x in a.input.iterdir() if x.is_dir())[:a.count]
    if not groups: ap.error("输入目录下未找到门店组文件夹")
    results=[]
    for g in groups:
        try: results.append(read_group(g))
        except Exception as ex: results.append({"group":g.name,"status":"读取失败","missing":[f"DXF解析异常：{type(ex).__name__}: {ex}"]})
    report={"input":str(a.input.resolve()),"groups_checked":len(groups),"passed":sum(x["status"]=="通过" for x in results),"results":results}
    a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    report_dir=a.report_dir or a.output.parent/(a.output.stem+"_reports")
    report_dir.mkdir(parents=True,exist_ok=True)
    for result,group in zip(results,groups):
        (report_dir/f"{group.name}_测绘文字报告.txt").write_text(render_text_report(result,group.resolve()),encoding="utf-8-sig")
    print(json.dumps({k:report[k] for k in ("input","groups_checked","passed")},ensure_ascii=False))
    for r in results: print(f"{r['group']}: {r['status']} area={r.get('area_m2')} sqm entrances={len(r.get('entrances',[]))} missing={len(r.get('missing',[]))}")
    print(f"报告：{a.output.resolve()}")
    print(f"逐组文字报告：{report_dir.resolve()}")
    return 0 if report["passed"]==len(groups) else 2
if __name__=="__main__": raise SystemExit(main())
