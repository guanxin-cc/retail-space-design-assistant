#!/usr/bin/env node
// DXF drawing inventory, plan-region area estimate, and drawing-type classifier.
// DWG files must first be converted to ASCII DXF by a local CAD converter.
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import { pathToFileURL } from 'node:url';

const UNIT_TO_METRE = { 1: 0.0254, 2: 0.3048, 3: 1609.344, 4: 0.001, 5: 0.01, 6: 1, 7: 1000 };
const TYPE_RULES = [
  ['天花平面图', /天花|吊顶|灯具|反射天花|ceiling|rcp/i],
  ['地面铺装图', /地面|铺装|地砖|地板|floor finish|flooring/i],
  ['平面布置图', /平面布置|家具|展柜|收银|试衣|展示区|展台|furniture|layout|plan/i],
  ['原始结构图', /原始结构|墙体|柱位|隔墙|结构|墙身|existing|partition/i],
  ['立面图', /立面|elevation|正立面|侧立面/i],
  ['剖面图', /剖面|section/i],
  ['节点/详图', /详图|节点|大样|detail/i],
];
const decodeGbk = new TextDecoder('gbk');
const decodeText = (s) => decodeGbk.decode(Uint8Array.from(s, c => c.charCodeAt(0)));
const finite = (x) => Number.isFinite(x);

function areaWithBulges(vertices) {
  let twice = 0;
  for (let i = 0; i < vertices.length; i++) {
    const a = vertices[i], b = vertices[(i + 1) % vertices.length];
    twice += a.x * b.y - b.x * a.y;
    const bulge = a.bulge || 0;
    if (Math.abs(bulge) > 1e-10) {
      const chord = Math.hypot(b.x - a.x, b.y - a.y);
      const theta = 4 * Math.atan(bulge);
      const radius = chord / (2 * Math.sin(Math.abs(theta) / 2));
      const segment = radius * radius * (theta - Math.sin(theta)) / 2;
      twice += 2 * segment;
    }
  }
  return Math.abs(twice / 2);
}

function extent(points) {
  const xs = points.map(p => p.x), ys = points.map(p => p.y);
  return { min_x: Math.min(...xs), min_y: Math.min(...ys), max_x: Math.max(...xs), max_y: Math.max(...ys) };
}

function classify(texts, layers, bounds, drawingName) {
  const within = (t) => !t.point || (t.point.x >= bounds.min_x && t.point.x <= bounds.max_x && t.point.y >= bounds.min_y && t.point.y <= bounds.max_y);
  const evidence = [...texts.filter(within).map(t => t.text), ...layers];
  const haystack = `${drawingName} ${evidence.join(' ')}`;
  const hit = TYPE_RULES.find(([, re]) => re.test(haystack)) || (/(exhibition area|fitting room|cashier|showroom|retail floor plan|\u5e73\u9762)/i.test(haystack) ? ['\u5e73\u9762\u56fe\uff08\u9700\u7ec6\u5206\uff09'] : null);
  const matchedText = texts.filter(within).slice(0, 12).map(t => t.text);
  return { drawing_type: hit?.[0] || '未能确定', classification_confidence: hit ? (matchedText.length ? 0.78 : 0.48) : 0.2, classification_evidence: [...new Set([...matchedText, ...layers.filter(x => /平面|立面|天花|地面|墙|家具|尺寸|标注/i.test(x)).slice(0, 6)])].slice(0, 14) };
}

function stitchLineLoops(lines, tolerance) {
  if (!(tolerance > 0) || lines.length < 3) return [];
  const nodes=new Map(),edges=[],edgeSet=new Set();
  const nodeFor=(x,y)=>{const k=`${Math.round(x/tolerance)},${Math.round(y/tolerance)}`;if(!nodes.has(k))nodes.set(k,{key:k,x,y,edges:[]});return nodes.get(k);};
  for(const line of lines){const a=nodeFor(line.x1,line.y1),b=nodeFor(line.x2,line.y2);if(a===b)continue;const ek=[a.key,b.key].sort().join('|');if(edgeSet.has(ek))continue;edgeSet.add(ek);const e={a,b};edges.push(e);a.edges.push(e);b.edges.push(e);}
  const seen=new Set(),loops=[];
  for(const node of nodes.values()){
    if(seen.has(node.key))continue;const stack=[node],component=[];seen.add(node.key);
    while(stack.length){const n=stack.pop();component.push(n);for(const e of n.edges){const other=e.a===n?e.b:e.a;if(!seen.has(other.key)){seen.add(other.key);stack.push(other);}}}
    if(component.length<3||component.some(n=>n.edges.length!==2))continue;
    const start=component[0],points=[{x:start.x,y:start.y}];let current=start,previous=null,guard=0;
    do{const edge=current.edges.find(e=>e!==previous);if(!edge)break;const next=edge.a===current?edge.b:edge.a;previous=edge;current=next;if(current!==start)points.push({x:current.x,y:current.y});guard++;}while(current!==start&&guard<=component.length+1);
    if(current!==start||points.length<3)continue;const raw_area=areaWithBulges(points);if(raw_area>0)loops.push({layer:'散线拼接',raw_area,bounds:extent(points),vertices:points.length,points,source_entity:'LINE_STITCHED'});
  }
  return loops;
}

async function parseDxf(filename, joinTolerance=1) {
  const rl = readline.createInterface({ input: fs.createReadStream(filename, { encoding: 'latin1' }), crlfDelay: Infinity });
  let pairCodeLine = null, section = '', entityType = null, entity = {}, inHeader = false, headerVar = null;
  const counts = {}, layerCounts = {}, layers = new Set(), texts = [], candidates = [], allClosedPolys = [], primitives = [];
  let unitsCode = 0, entityCount = 0, dimensions = 0, inserts = 0, lwPolylines = 0;
  function finishEntity() {
    if (!entityType || section !== 'ENTITIES') return;
    entityCount++;
    counts[entityType] = (counts[entityType] || 0) + 1;
    const layer = decodeText(entity[8]?.at(-1) || '0');
    layers.add(layer); layerCounts[layer] = (layerCounts[layer] || 0) + 1;
    if (entityType === 'DIMENSION') dimensions++;
    if (entityType === 'INSERT') inserts++;
    if (entityType === 'LINE' && entity[10] && entity[11]) primitives.push({type:'line',x1:Number(entity[10][0]),y1:Number(entity[20]?.[0]||0),x2:Number(entity[11][0]),y2:Number(entity[21]?.[0]||0)});
    if (entityType === 'CIRCLE' && entity[10] && entity[40]) primitives.push({type:'circle',x:Number(entity[10][0]),y:Number(entity[20]?.[0]||0),r:Number(entity[40][0])});
    if (entityType === 'ARC' && entity[10] && entity[40]) primitives.push({type:'arc',x:Number(entity[10][0]),y:Number(entity[20]?.[0]||0),r:Number(entity[40][0]),a:Number(entity[50]?.[0]||0),b:Number(entity[51]?.[0]||0)});
    if (entityType === 'LWPOLYLINE') {
      lwPolylines++;
      const closed = ((Number(entity[70]?.[0]) || 0) & 1) !== 0;
      const verts = [];
      let last = null;
      for (const [code, value] of entity.pairs) {
        if (code === 10) { last = { x: Number(value), y: NaN, bulge: 0 }; verts.push(last); }
        else if (code === 20 && last) last.y = Number(value);
        else if (code === 42 && last) last.bulge = Number(value);
      }
      if (verts.length >= 2 && verts.every(v => finite(v.x) && finite(v.y))) primitives.push({type:'poly',points:verts.map(v=>[v.x,v.y]),closed});
      if (closed && verts.length >= 3 && verts.every(v => finite(v.x) && finite(v.y))) {
        const rawArea = areaWithBulges(verts), bounds = extent(verts);
        allClosedPolys.push({ layer, vertices: verts.length, raw_area: rawArea, bounds });
        if (rawArea > 0) candidates.push({ layer, raw_area: rawArea, bounds, vertices: verts.length, points: verts.map(v => ({x:v.x,y:v.y})), source_entity: 'LWPOLYLINE' });
      }
    }
    if (['TEXT', 'MTEXT', 'ATTRIB', 'ATTDEF'].includes(entityType)) {
      const raw = [...(entity[1] || []), ...(entity[3] || [])].join('');
      const text = decodeText(raw).replace(/\\[A-Za-z][^;]*;/g, '').replace(/[{}]/g, '').replace(/\\P/g, ' ').trim();
      if (text) texts.push({ text: text.slice(0, 300), layer, point: entity[10] ? { x: Number(entity[10][0]), y: Number(entity[20]?.[0] || 0) } : null });
    }
  }
  for await (const line of rl) {
    if (pairCodeLine === null) { pairCodeLine = line; continue; }
    const code = Number(pairCodeLine.trim()), value = line.trimEnd(); pairCodeLine = null;
    if (!Number.isFinite(code)) continue;
    if (code === 0) {
      finishEntity(); entityType = value; entity = { pairs: [] };
      if (value === 'SECTION') { section = ''; inHeader = false; }
      if (value === 'ENDSEC') { section = ''; inHeader = false; }
    } else if (code === 2 && entityType === 'SECTION') {
      section = value; inHeader = section === 'HEADER';
    } else if (section === 'ENTITIES' && entityType) {
      (entity[code] ||= []).push(value); entity.pairs.push([code, value]);
    } else if (inHeader) {
      if (code === 9) headerVar = value;
      else if (headerVar === '$INSUNITS' && code === 70) { unitsCode = Number(value); headerVar = null; }
    }
  }
  finishEntity();
  const lineSegments=primitives.filter(p=>p.type==='line');
  const stitched=stitchLineLoops(lineSegments,joinTolerance);
  candidates.push(...stitched);
  return { filename, units_code: unitsCode, entity_count: entityCount, entity_types: counts, layer_counts: layerCounts, layers: [...layers], texts, dimensions, inserts, lwpolylines: lwPolylines, closed_polylines: allClosedPolys, stitched_line_loops:stitched.length, candidates, primitives };
}

function previewSvg(primitives, candidate) {
  const b=candidate.bounds,w=b.max_x-b.min_x,h=b.max_y-b.min_y,pad=8,vw=220,vh=136,scale=Math.min((vw-2*pad)/Math.max(w,1),(vh-2*pad)/Math.max(h,1));
  const project=(x,y)=>[pad+(x-b.min_x)*scale,vh-pad-(y-b.min_y)*scale];
  const within=(x,y)=>x>=b.min_x-w*.08&&x<=b.max_x+w*.08&&y>=b.min_y-h*.08&&y<=b.max_y+h*.08;
  let shapes='',used=0;
  for(const item of primitives){
    if(used>=1800)break;
    if(item.type==='line'&&within((item.x1+item.x2)/2,(item.y1+item.y2)/2)){const a=project(item.x1,item.y1),c=project(item.x2,item.y2);shapes+=`<path d="M${a[0].toFixed(1)} ${a[1].toFixed(1)}L${c[0].toFixed(1)} ${c[1].toFixed(1)}"/>`;used++;}
    else if(item.type==='poly'&&item.points.some(p=>within(p[0],p[1]))){const pts=item.points.map(p=>project(p[0],p[1]));shapes+=`<path d="M${pts.map(p=>`${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join('L')}${item.closed?'Z':''}"/>`;used++;}
    else if((item.type==='circle'||item.type==='arc')&&within(item.x,item.y)){const c=project(item.x,item.y),r=item.r*scale;if(item.type==='circle')shapes+=`<circle cx="${c[0]}" cy="${c[1]}" r="${r}"/>`;else{let start=item.a*Math.PI/180,end=item.b*Math.PI/180;if(end<start)end+=Math.PI*2;const p1=project(item.x+item.r*Math.cos(start),item.y+item.r*Math.sin(start)),p2=project(item.x+item.r*Math.cos(end),item.y+item.r*Math.sin(end));shapes+=`<path d="M${p1[0]} ${p1[1]} A${r} ${r} 0 ${end-start>Math.PI?1:0} 0 ${p2[0]} ${p2[1]}"/>`;}used++;}
  }
  const outline=candidate.points.map(p=>project(p.x,p.y));
  const outlinePath=`M${outline.map(p=>`${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join('L')}Z`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${vw} ${vh}"><rect width="100%" height="100%" fill="#202a31"/><g fill="none" stroke="#9da9a6" stroke-width=".7" opacity=".75">${shapes}</g><path d="${outlinePath}" fill="#c98d4c22" stroke="#e4a45a" stroke-width="1.8"/></svg>`;
}

function clusterCandidates(candidates, minArea) {
  // Deduplicate coincident wall/frame contours while keeping the larger useful outlines.
  const sorted = [...candidates].sort((a, b) => b.raw_area - a.raw_area);
  const selected = [];
  for (const c of sorted) {
    if (c.raw_area < minArea) continue;
    const duplicate = selected.some(s => {
      const a = c.bounds, b = s.bounds;
      const scale = Math.max(a.max_x - a.min_x, a.max_y - a.min_y, b.max_x - b.min_x, b.max_y - b.min_y, 1);
      const close = Math.abs(a.min_x-b.min_x)<scale*.002 && Math.abs(a.min_y-b.min_y)<scale*.002 && Math.abs(a.max_x-b.max_x)<scale*.002 && Math.abs(a.max_y-b.max_y)<scale*.002;
      return close;
    });
    if (!duplicate) selected.push(c);
  }
  return selected;
}

function reportFor(parsed, unitsOverride) {
  const unit = unitsOverride || parsed.units_code;
  const metres = UNIT_TO_METRE[unit];
  const usable = clusterCandidates(parsed.candidates, metres ? 4 / (metres * metres) : 0);
  const regions = usable.slice(0, 250).map((c, i) => {
    const cl = classify(parsed.texts, [c.layer], c.bounds, path.basename(parsed.filename));
    const areaSqm = metres ? c.raw_area * metres * metres : null;
    const width = c.bounds.max_x - c.bounds.min_x, height = c.bounds.max_y - c.bounds.min_y;
    const shapeRatio = Math.max(width, height) / Math.max(Math.min(width, height), 1e-9);
    const isPlanCandidate = shapeRatio < 5 && c.vertices >= 4;
    return { region_id: `R-${String(i+1).padStart(3,'0')}`, region_kind: isPlanCandidate ? '平面候选区域' : '其他封闭区域', ...cl, area: areaSqm == null ? null : Number(areaSqm.toFixed(3)), area_unit: areaSqm == null ? null : 'm²', area_method: c.source_entity==='LINE_STITCHED'?'stitched_line_loop_shoelace':'closed_lwpolyline_shoelace_and_bulge', boundary_source:c.source_entity, raw_area: Number(c.raw_area.toFixed(3)), raw_unit: parsed.units_code ? 'drawing_units²' : 'unknown', bounds: c.bounds, points: c.points, preview_svg: previewSvg(parsed.primitives,c), vertices: c.vertices, layer: c.layer, needs_review: true, review_reason: c.source_entity==='LINE_STITCHED'?'该边界由散线按拼接容差闭合，需重点复核端点与边界是否正确':(!metres ? 'DXF 未标明长度单位，需确认单位后才可采用平方米面积' : (!isPlanCandidate ? '形状不像常规平面外轮廓，需查看图纸预览' : '需结合预览确认这是空间边界而非图框、展柜或局部详图')) };
  });
  const repeatGroups = new Map();
  for (const r of regions) {
    const w = r.bounds.max_x-r.bounds.min_x, h = r.bounds.max_y-r.bounds.min_y;
    const dims = [w,h].sort((a,b)=>a-b).map(v=>Math.round(v*10)/10).join('x');
    (repeatGroups.get(dims) || repeatGroups.set(dims, []).get(dims)).push(r.region_id);
  }
  const groupLookup = new Map(); let groupNumber = 1;
  for (const ids of repeatGroups.values()) if (ids.length > 1) {
    const id = `SIM-${String(groupNumber++).padStart(2,'0')}`;
    for (const regionId of ids) groupLookup.set(regionId, { similar_geometry_group: id, similar_geometry_count: ids.length, duplicate_status: '尺寸/外形相似，内容是否重复待人工确认' });
  }
  for (const r of regions) Object.assign(r, groupLookup.get(r.region_id) || { similar_geometry_group: null, similar_geometry_count: 1, duplicate_status: '未发现同尺寸轮廓' });
  return { drawing_id: path.basename(parsed.filename), source_file: parsed.filename, format: 'DXF', units: metres ? ({1:'inch',2:'foot',3:'mile',4:'mm',5:'cm',6:'m',7:'km'}[unit]) : 'unknown', units_source: unitsOverride ? 'manual_override' : (metres ? 'DXF_HEADER' : 'unresolved'), inventory: { entity_count: parsed.entity_count, entity_types: Object.entries(parsed.entity_types).sort((a,b)=>b[1]-a[1]).slice(0,30).map(([type,count])=>({type,count})), dimensions: parsed.dimensions, inserts: parsed.inserts, layers: Object.entries(parsed.layer_counts).sort((a,b)=>b[1]-a[1]).map(([name,count])=>({name,count})), extracted_texts: parsed.texts.slice(0,500), extracted_text_count: parsed.texts.length, closed_lwpolylines: parsed.closed_polylines.length, stitched_line_loops: parsed.stitched_line_loops }, regions, limitations: ['Scattered LINE segments are joined only when endpoint buckets fall within the configured drawing-unit tolerance and form degree-two loops; arcs are not stitched.', 'Candidate regions may be frames, fixtures, or details; verify with the preview and a designer.', 'Type classification uses filename, nearby text, and layer keywords; it is a suggestion, not a construction drawing approval.'] };
}

async function main() {
  const args = process.argv.slice(2);
  if (!args.length || args.includes('--help')) {
    console.log('用法: node cad_area_analyzer.mjs <file.dxf|file.dwg> [more files...] [--out result.json]');
    console.log('DWG 需要先用本地 CAD/ODA File Converter 转为 ASCII DXF；支持传入 DWG 路径，程序会查找同目录同名 DXF。');
    process.exit(args.includes('--help') ? 0 : 2);
  }
  const outIndex = args.indexOf('--out');
  const outPath = outIndex >= 0 ? args[outIndex + 1] : null;
  const unitsIndex = args.findIndex(v => v === '--units' || v.startsWith('--units='));
  const rawUnit = unitsIndex < 0 ? null : (args[unitsIndex] === '--units' ? args[unitsIndex + 1] : args[unitsIndex].split('=')[1]);
  const unitsOverride = rawUnit ? ({inch:1,foot:2,mile:3,mm:4,cm:5,m:6,km:7}[rawUnit.toLowerCase()]) : null;
  if (rawUnit && !unitsOverride) throw new Error(`Unsupported unit: ${rawUnit}`);
  const toleranceIndex = args.indexOf('--join-tolerance');
  const joinTolerance = toleranceIndex >= 0 ? Number(args[toleranceIndex+1]) : 1;
  if (!Number.isFinite(joinTolerance) || joinTolerance < 0) throw new Error('Join tolerance must be a non-negative number.');
  const skip = new Set(['--out','--units','--join-tolerance']);
  if (outIndex >= 0) skip.add(outIndex + 1);
  if (unitsIndex >= 0 && args[unitsIndex] === '--units') skip.add(unitsIndex + 1);
  if (toleranceIndex >= 0) skip.add(toleranceIndex+1);
  const inputs = args.filter((v,i) => !skip.has(i) && v !== '--out' && v !== '--units' && v !== '--join-tolerance' && !v.startsWith('--units='));
  const reports = [];
  for (const input of inputs) {
    let dxfPath = input;
    if (/\.dwg$/i.test(input)) {
      const stem = input.replace(/\.dwg$/i, '');
      const options = [stem + '.dxf', path.join(path.dirname(input), 'converted', path.basename(stem) + '.dxf')];
      dxfPath = options.find(p => fs.existsSync(p));
      if (!dxfPath) {
        reports.push({ drawing_id: path.basename(input), source_file: input, format: 'DWG', status: 'needs_conversion', message: '未找到同名 DXF。请先使用本机 AutoCAD 或 ODA File Converter 转为 ASCII DXF，再重跑此程序。' });
        continue;
      }
    }
    if (!fs.existsSync(dxfPath)) { reports.push({ drawing_id: path.basename(input), status: 'file_not_found', message: `找不到文件: ${dxfPath}` }); continue; }
    console.error(`正在流式解析 ${dxfPath} ...`);
    reports.push(reportFor(await parseDxf(dxfPath,joinTolerance), unitsOverride));
  }
  const output = { schema_version: '1.0', generated_at: new Date().toISOString(), drawings: reports };
  const json = JSON.stringify(output, null, 2);
  if (outPath) fs.writeFileSync(outPath, json, 'utf8');
  else console.log(json);
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) main().catch(err => { console.error(err?.stack || err); process.exit(1); });
