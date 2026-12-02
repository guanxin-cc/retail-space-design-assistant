#!/usr/bin/env python3
"""Insert screened furniture plan DXFs as reusable blocks into a design DXF.

This is the second half of the furniture-library pipeline. It consumes candidates
from furniture_library_filter.scan(), inserts actual linework (not proxy boxes),
and adds elevations only when a real elevation DXF and a known store height exist.
"""
from __future__ import annotations
import hashlib, json, math
from pathlib import Path
from typing import Any
import ezdxf
from ezdxf.addons import Importer
from ezdxf import bbox
from ezdxf.math import Matrix44

def _overlap(a, b, gap=0.0):
    return not (a[2]+gap<=b[0] or b[2]+gap<=a[0] or a[3]+gap<=b[1] or b[3]+gap<=a[1])

def _asset_matches_declared_size(candidate):
    """Reject library drawings whose actual DXF bounds contradict their metadata footprint."""
    try:
        src=ezdxf.readfile(candidate["plan_path"])
        ext=bbox.extents(src.modelspace(),fast=True)
        if not ext.has_data: return False
        actual=(float(ext.extmax.x-ext.extmin.x),float(ext.extmax.y-ext.extmin.y))
        declared=candidate.get("metadata_size_mm")
        if not declared: return True
        expected=(float(declared[0]),float(declared[1]))
        return all(abs(a-e)<=max(50.0,e*0.03) for a,e in zip(actual,expected))
    except Exception:
        return False

def plan_library_placements(candidates, boundary, walls, door=None, columns=None,
                            door_clearance_mm=350.0, column_clearance_mm=250.0, step_mm=250.0,
                            occupied_boxes=None):
    """Place metadata-sized furniture inside the polygon, avoiding door swing and columns.

    Furniture with an against_wall mounting constraint prefers a wall-touching position.
    For booths, metadata can set plan_orientation.back_wall_side='+Y'; when omitted,
    a name containing '卡座' uses +Y as the rear wall side.
    """
    columns=columns or []; xs=[p[0] for p in boundary]; ys=[p[1] for p in boundary]
    xmin,xmax,ymin,ymax=min(xs),max(xs),min(ys),max(ys)
    def inside(x,y):
        for a,b in zip(boundary,boundary[1:]+boundary[:1]):
            dx,dy=b[0]-a[0],b[1]-a[1]; ll=dx*dx+dy*dy
            if ll>0:
                t=max(0,min(1,((x-a[0])*dx+(y-a[1])*dy)/ll)); qx,qy=a[0]+t*dx,a[1]+t*dy
                if (x-qx)**2+(y-qy)**2<=1: return True
        state=False; j=len(boundary)-1
        for i,(xi,yi) in enumerate(boundary):
            xj,yj=boundary[j]
            if (yi>y)!=(yj>y) and x<(xj-xi)*(y-yi)/((yj-yi) or 1e-12)+xi: state=not state
            j=i
        return state
    door_boxes=[]
    if door:
        wid=door.get('wall_id'); wall=next((w for w in walls if w.get('id')==wid),None)
        if wall:
            a,b=wall['start_mm'],wall['end_mm']; length=float(wall.get('length_mm') or ((b[0]-a[0])**2+(b[1]-a[1])**2)**.5)
            t=float(door.get('offset_mm',0))/max(length,1); cx=a[0]+(b[0]-a[0])*t; cy=a[1]+(b[1]-a[1])*t
            radius=float(door.get('width_mm',900))+float(door_clearance_mm)
            door_boxes.append((cx-radius,cy-radius,cx+radius,cy+radius))
    col_boxes=[]
    for c in columns:
        cx,cy=c['center_mm']; w,d=c['section_mm']; col_boxes.append((cx-w/2,cy-d/2,cx+w/2,cy+d/2))
    placed=list(occupied_boxes or []); result=[]
    for c in candidates:
        if not _asset_matches_declared_size(c):
            continue
        opts=c.get('fit_options') or []; selected=None
        mounting=c.get('mounting_options') or []; against='against_wall' in mounting
        rear_plus_y=(c.get('plan_orientation') or {}).get('back_wall_side')=='+Y' or ('卡座' in c.get('name','')) or str(c.get('id','')).upper().startswith('BOOTH')
        # fit_options already contains the correctly swapped footprint for 90 degrees.
        # Add the opposite-facing orientation only; do not swap the dimensions a second time.
        expanded=[]
        for opt in opts:
            base=int(opt['rotation_deg'])%360
            for rot in (base, (base+180)%360):
                if not any(existing[1] == rot for existing in expanded):
                    expanded.append((opt,rot))
        for opt,rot in expanded:
            w,d=float(opt['width_mm']),float(opt['depth_mm'])
            step=float(step_mm)
            xvals=[xmin+100+i*step for i in range(max(0,int((xmax-w-xmin-200)/step)+1))]
            yvals=[ymin+100+i*step for i in range(max(0,int((ymax-d-ymin-200)/step)+1))]
            # Include exact wall-aligned positions for the furniture's local +Y rear side.
            if against and rear_plus_y:
                for wall in walls:
                    a,b=wall['start_mm'],wall['end_mm']
                    horizontal=abs(a[1]-b[1])<=1
                    coord=a[1] if horizontal else a[0]
                    if rot==0 and horizontal: yvals.append(coord-d)
                    elif rot==180 and horizontal: yvals.append(coord)
                    elif rot==90 and not horizontal: xvals.append(coord)
                    elif rot==270 and not horizontal: xvals.append(coord-w)
            for x in sorted(set(round(v,2) for v in xvals)):
                for y in sorted(set(round(v,2) for v in yvals)):
                    box=(x,y,x+w,y+d)
                    if not all(inside(px,py) for px,py in [(x,y),(x+w,y),(x+w,y+d),(x,y+d),(x+w/2,y+d/2)]): continue
                    if any(_overlap(box,z,door_clearance_mm) for z in door_boxes): continue
                    if any(_overlap(box,z,column_clearance_mm) for z in col_boxes): continue
                    if any(_overlap(box,z,150) for z in placed): continue
                    # Validate the required rear edge against an actual wall segment, not the room bbox.
                    wall_match=None; wall_gap=float('inf')
                    if against and rear_plus_y:
                        if rot in (0,180): axis='h'; target=(y+d if rot==0 else y); seg=(x,x+w); needed=w
                        else: axis='v'; target=(x if rot==90 else x+w); seg=(y,y+d); needed=d
                        for wall in walls:
                            a,b=wall['start_mm'],wall['end_mm']
                            horizontal=abs(a[1]-b[1])<=1
                            if (axis=='h')!=horizontal: continue
                            coord=a[1] if axis=='h' else a[0]
                            gap=abs(target-coord)
                            wseg=(min(a[0],b[0]),max(a[0],b[0])) if axis=='h' else (min(a[1],b[1]),max(a[1],b[1]))
                            overlap=max(0,min(seg[1],wseg[1])-max(seg[0],wseg[0]))
                            if gap<=150 and overlap>=0.8*needed and gap<wall_gap: wall_gap=gap; wall_match=wall
                        if wall_match is None: continue
                    elif against:
                        wall_gap=min(abs(y-ymin),abs(y+d-ymax),abs(x-xmin),abs(x+w-xmax))
                        if wall_gap>150: continue
                    else:
                        wall_gap=min(abs(y-ymin),abs(y+d-ymax),abs(x-xmin),abs(x+w-xmax))
                    score=wall_gap if against else abs((x+w/2)-(xmin+xmax)/2)+abs((y+d/2)-(ymin+ymax)/2)
                    candidate=(score,{'candidate_id':c['id'],'x_mm':x,'y_mm':y,'rotation_deg':rot,'width_mm':w,'depth_mm':d,'wall_gap_mm':wall_gap,'wall_id':wall_match.get('id') if wall_match else None,'back_wall_side':'+Y' if rear_plus_y and wall_match else None,'door_keepout':door_boxes[0] if door_boxes else None})
                    if selected is None or candidate[0]<selected[0]: selected=candidate
        if selected:
            p=selected[1]; placed.append((p['x_mm'],p['y_mm'],p['x_mm']+p['width_mm'],p['y_mm']+p['depth_mm'])); result.append(p)
    return result

def _block_for_asset(dst, candidate: dict[str, Any], rotation: float):
    src=ezdxf.readfile(candidate["plan_path"])
    source_key=hashlib.sha1(str(Path(candidate['plan_path']).resolve()).encode()).hexdigest()[:8]
    key=f"FURN_{candidate['id']}_{source_key}_{int(rotation)%360}"
    name="".join(c if c.isalnum() or c=="_" else "_" for c in key)[:60]
    if name in dst.blocks: return name
    source=src.modelspace()
    ext=bbox.extents(source,fast=True)
    if not ext.has_data: raise ValueError(f"家具DXF无可用图形：{candidate['plan_path']}")
    bp=candidate.get("base_point",{}).get("plan")
    if isinstance(bp,(list,tuple)) and len(bp)>=2: bx,by=float(bp[0]),float(bp[1])
    else: bx,by=float(ext.extmin.x),float(ext.extmin.y)
    block=dst.blocks.new(name=name)
    clones=[]
    angle=float(rotation)%360
    for ent in source:
        clone=ent.copy()
        clone.transform(Matrix44.translate(-bx,-by,0))
        if angle:
            clone.transform(Matrix44.z_rotate(math.radians(angle)))
        clones.append(clone)
    # A block reference rotates around its insertion point. Normalize the rotated
    # furniture footprint first so planned (x,y) remains the lower-left of its bbox.
    rotated_ext=bbox.extents(clones,fast=True)
    if rotated_ext.has_data:
        minx,miny=float(rotated_ext.extmin.x),float(rotated_ext.extmin.y)
        if abs(minx)>1e-9 or abs(miny)>1e-9:
            for clone in clones:
                clone.transform(Matrix44.translate(-minx,-miny,0))
    importer=Importer(src,dst)
    importer.import_entities(clones,block)
    importer.finalize()
    return name

def insert_plan_furniture(doc, candidates: list[dict[str,Any]], placements: list[dict[str,Any]]):
    """Each placement must provide candidate_id, x_mm, y_mm, optional rotation_deg."""
    msp=doc.modelspace(); by_id={c["id"]:c for c in candidates}; inserted=[]; skipped=[]
    if "D-FURNITURE" not in doc.layers: doc.layers.new("D-FURNITURE",dxfattribs={"color":5})
    for p in placements:
        c=by_id.get(p.get("candidate_id"))
        if not c: skipped.append({"placement":p,"reason":"找不到已筛选家具"}); continue
        opts=c.get("fit_options",[]); rot=float(p.get("rotation_deg",opts[0]["rotation_deg"] if opts else 0))
        if opts and not any(int(float(o["rotation_deg"]))%180==int(rot)%180 for o in opts):
            skipped.append({"placement":p,"reason":"旋转角度不在通过尺寸校验的朝向中"}); continue
        if c.get("avoid_doors") and p.get("door_keepout") and _overlap((p['x_mm'],p['y_mm'],p['x_mm']+p['width_mm'],p['y_mm']+p['depth_mm']),p['door_keepout']):
            skipped.append({"placement":p,"reason":"家具与门洞/门扇净空区重叠"}); continue
        try:
            block=_block_for_asset(doc,c,rot)
            ext=bbox.extents(doc.blocks[block],fast=True)
            expected_w=float(p.get("width_mm",0)); expected_d=float(p.get("depth_mm",0))
            actual_w=float(ext.extmax.x-ext.extmin.x); actual_d=float(ext.extmax.y-ext.extmin.y)
            tol_w=max(50.0,expected_w*0.03); tol_d=max(50.0,expected_d*0.03)
            if abs(actual_w-expected_w)>tol_w or abs(actual_d-expected_d)>tol_d:
                skipped.append({"placement":p,"reason":f"家具DXF实际外包尺寸{actual_w:.0f}×{actual_d:.0f} mm与元数据/规划尺寸{expected_w:.0f}×{expected_d:.0f} mm不符，已跳过以避免侵入门洞或墙体"}); continue
            actual_box=(float(p["x_mm"]),float(p["y_mm"]),float(p["x_mm"])+actual_w,float(p["y_mm"])+actual_d)
            if c.get("avoid_doors") and p.get("door_keepout") and _overlap(actual_box,p["door_keepout"]):
                skipped.append({"placement":p,"reason":"家具真实DXF外包框进入门洞/门扇净空区"}); continue
            ref=msp.add_blockref(block,(float(p["x_mm"]),float(p["y_mm"])),dxfattribs={"layer":"D-FURNITURE"})
            inserted.append({"id":c["id"],"name":c["name"],"block":block,"x_mm":float(p["x_mm"]),"y_mm":float(p["y_mm"]),"rotation_deg":rot,"wall_id":p.get("wall_id"),"actual_bbox_mm":list(actual_box)})
        except Exception as exc: skipped.append({"placement":p,"reason":f"DXF插入失败：{type(exc).__name__}: {exc}"})
    return {"inserted":inserted,"skipped":skipped}

def project_front_elevations(doc, candidates, placements, wall_id: str, clear_height_mm: float|None,
                             openings: list[dict[str,Any]]|None=None):
    """Project matched front-elevation blocks only when asset and height data exist."""
    openings=openings or []; by_id={c["id"]:c for c in candidates}; result=[]
    if not clear_height_mm: return [{"status":"skipped","reason":"空间净高未知"}]
    msp=doc.modelspace()
    for p in placements:
        if p.get("wall_id")!=wall_id: continue
        c=by_id.get(p.get("candidate_id"),{}); path=c.get("front_elevation_path")
        if not path: result.append({"id":p.get("candidate_id"),"status":"skipped","reason":"缺少对应立面DXF"}); continue
        fit=c.get("fit_options",[]); height=next((x.get("height_mm") for x in fit if x.get("height_mm") is not None),None)
        if height is None: result.append({"id":c.get("id"),"status":"skipped","reason":"家具高度未知"}); continue
        if float(height)>float(clear_height_mm): result.append({"id":c.get("id"),"status":"skipped","reason":"家具高于空间净高"}); continue
        off=float(p.get("wall_offset_mm",0)); width=float(p.get("wall_width_mm",0))
        if any(off < float(o["offset_mm"])+float(o["width_mm"]) and off+width > float(o["offset_mm"]) for o in openings):
            result.append({"id":c.get("id"),"status":"skipped","reason":"投影与门窗开口冲突"}); continue
        src=ezdxf.readfile(path); ext=bbox.extents(src.modelspace(),fast=True)
        blockname="FURN_ELEV_"+hashlib.sha1((c["id"]+wall_id).encode()).hexdigest()[:12]
        if blockname not in doc.blocks:
            bp=c.get("base_point",{}).get("front_elevation"); bx,by=(float(bp[0]),float(bp[1])) if isinstance(bp,(list,tuple)) else (float(ext.extmin.x),float(ext.extmin.y))
            block=doc.blocks.new(blockname); importer=Importer(src,doc); clones=[]
            for ent in src.modelspace():
                clone=ent.copy()
                try: clone.transform(Matrix44.translate(-bx,-by,0))
                except (AttributeError,TypeError): pass
                clones.append(clone)
            importer.import_entities(clones,block); importer.finalize()
        msp.add_blockref(blockname,(off,0),dxfattribs={"layer":"D-FURNITURE"})
        result.append({"id":c["id"],"status":"inserted","wall_id":wall_id})
    return result

