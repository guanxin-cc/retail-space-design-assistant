from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os, tempfile, subprocess, shutil, sys, uuid, importlib.util, math, difflib
import time
import threading
from pathlib import Path
import json, zipfile, re, html, io, base64
from http.client import IncompleteRead, RemoteDisconnected
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree as ET
from urllib.parse import urlsplit, unquote, quote, parse_qs
from survey_cad import generate_survey_outputs
from pypdf import PdfReader, PdfWriter
from agent_gateway import AgentGateway
from task_state import TaskState
from project_memory import ProjectMemoryStore
from tools import call_tool, list_tools
from tools.project_tools import register_project_tools
from tools.history_retrieval import retrieval_profile, rank_cases
from tools.history_case import (load_history_analysis_context, validate_history_case_analysis,
                                generate_history_analysis_pdf)

ROOT = Path(__file__).resolve().parent
gateway = AgentGateway(ROOT)
PROJECT_MEMORY = ProjectMemoryStore(ROOT)
def load_project_env():
    env_path=ROOT/'.env'
    if not env_path.is_file(): return
    for raw_line in env_path.read_text(encoding='utf-8').splitlines():
        line=raw_line.strip()
        if not line or line.startswith('#') or '=' not in line: continue
        name,value=line.split('=',1); name=name.strip(); value=value.strip()
        if len(value)>=2 and value[0]==value[-1] and value[0] in ('"', "'"): value=value[1:-1]
        if name: os.environ.setdefault(name,value)
load_project_env()
# Use packages installed in the active Python environment. The bundled
# survey_dxf_generator/.vendor tree can be ACL-restricted on Windows; putting
# it first on sys.path makes imports pick up unreadable NumPy/ezdxf binaries.
DATA = ROOT / 'data'
GENERATED_CASES = ROOT / 'generated_cases'
HISTORY_CASES = ROOT / 'history_cases'
STORE_METADATA_PATH = ROOT / 'history_store_metadata.json'
STORE_TYPES = ['咖啡厅','服装店','酒吧','宠物店','奶茶店']
PROMPTS = ROOT / 'prompts'
SKILLS = ROOT / 'skills'
NS = {'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
LLM = {'api_key':os.environ.get('DEEPSEEK_API_KEY','').strip(), 'base_url':os.environ.get('DEEPSEEK_BASE_URL','https://api.deepseek.com').strip().rstrip('/'), 'model':os.environ.get('DEEPSEEK_MODEL','deepseek-flash').strip()}
SUPPORTED_MODELS={'deepseek-flash','deepseek-v4-pro','deepseek-v4-flash'}
LLM_CALL_LOG = DATA / 'deepseek_calls.jsonl'
_LLM_CALL_LOG_LOCK = threading.Lock()
_LLM_CALL_TURNS = {}

def _append_llm_call_event(event):
    """Append one live, credential-free DeepSeek request/response event to JSONL."""
    try:
        LLM_CALL_LOG.parent.mkdir(parents=True, exist_ok=True)
        line=json.dumps(event,ensure_ascii=False,default=str,separators=(',',':'))+'\n'
        encoded=line.encode('utf-8')
        with _LLM_CALL_LOG_LOCK:
            # Keep the live trace bounded while preserving the most recent calls.
            if LLM_CALL_LOG.exists() and LLM_CALL_LOG.stat().st_size + len(encoded) > 25 * 1024 * 1024:
                rotated=LLM_CALL_LOG.with_suffix('.jsonl.1')
                try:
                    if rotated.exists(): rotated.unlink()
                    LLM_CALL_LOG.replace(rotated)
                except OSError:
                    pass
            with LLM_CALL_LOG.open('ab') as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
    except Exception as error:
        # Observability failures must not stop a design workflow.
        print(f'[deepseek-trace] 写入调用记录失败：{error}')

def _llm_trace_identity(metadata):
    metadata=metadata if isinstance(metadata,dict) else {}
    request_id=str(metadata.get('request_id') or metadata.get('event_id') or metadata.get('project_run_id') or '').strip()
    if not request_id:
        request_id='llmreq_'+uuid.uuid4().hex
    with _LLM_CALL_LOG_LOCK:
        turn=_LLM_CALL_TURNS.get(request_id,0)+1
        _LLM_CALL_TURNS[request_id]=turn
    return request_id,turn

def begin_project_memory_run(req, gateway_event, case_id, workflow):
    """Persist a project only when documents and at least one survey DXF are present."""
    if not isinstance(gateway_event, dict): return None
    designer_id=str(gateway_event.get('designer_id') or '')
    if not designer_id:
        designer_id=PROJECT_MEMORY.resolve_designer_id(
            gateway_event.get('channel','web'),gateway_event.get('user_id','web-user'),gateway_event.get('tenant_id',''))
    inputs=[]
    for role,field,filename in (
        ('brief','brief','brief_name'),('brand','brand','brand_name')):
        encoded=req.get(field)
        if encoded:
            inputs.append({'kind':role,'filename':req.get(filename) or ('项目任务书.docx' if role=='brief' else '品牌手册.docx'),
                           'content':base64.b64decode(encoded,validate=True)})
    survey_names=req.get('survey_names') if isinstance(req.get('survey_names'),list) else []
    for index,item in enumerate(req.get('surveys') or [],1):
        if not isinstance(item,dict) or not item.get('data'): continue
        inputs.append({'kind':'survey','filename':item.get('name') or (survey_names[index-1] if index<=len(survey_names) else f'survey_{index:02d}.dxf'),
                       'content':base64.b64decode(item['data'],validate=True)})
    project_id=str(req.get('project_id') or PROJECT_MEMORY.get_active_project_id(designer_id) or '')
    project=PROJECT_MEMORY.begin_project_run(
        designer_id,case_id,workflow,inputs,project_id=project_id,
        channel=str(gateway_event.get('channel') or ''))
    if project:
        gateway_event['project_id']=project['project_id']
        gateway_event['project_run_id']=project['run_id']
    return project

def designer_preference_context(preferences):
    preferences=preferences if isinstance(preferences,dict) else {}
    if not preferences: return ''
    serialized=json.dumps(preferences,ensure_ascii=False)
    return ('\n\n【当前设计师的主创偏好】以下内容仅用于表达方式和关注重点，属于个人工作偏好，'
            '不是客户需求、品牌强制条款或现场事实；不得写入这些字段，不得覆盖高优先级要求。'
            '\n'+serialized[:4000])

def designer_preference_prompt(designer_id):
    preferences=PROJECT_MEMORY.get_preferences(str(designer_id or '')) if designer_id else {}
    return designer_preference_context(preferences)

def ordinary_chat_system_prompt():
    prompt_path=PROMPTS/'普通问答系统提示词.md'
    if prompt_path.is_file():
        return prompt_path.read_text(encoding='utf-8').strip()
    return ('你是门店空间设计助理。用简体中文简洁、准确地帮助设计师处理门店设计问题；'
            '只返回 JSON 对象 {"reply":"答复"}，不声称执行未实际运行的工作流。')

def current_project_memory_prompt(gateway_event):
    if not isinstance(gateway_event,dict): return ''
    designer_id=str(gateway_event.get('designer_id') or '')
    project_id=str(gateway_event.get('project_id') or '')
    if not designer_id or not project_id:return ''
    try: snapshot=PROJECT_MEMORY.get_project_memory_snapshot(designer_id,project_id)
    except Exception:return ''
    memories=[{'type':item.get('memory_type'),'version':item.get('version'),
               'status':item.get('status'),'payload':item.get('payload')}
              for item in snapshot.get('memories',[])]
    if not memories:return ''
    payload=json.dumps(memories,ensure_ascii=False,default=str)
    return ('\n\n【当前项目的既有记忆】供跨渠道延续项目背景。版本状态与来源随数据保留；'
            '本次新上传的任务书、品牌手册和 DXF 是本次任务的直接依据，若与旧记忆不同，以本次输入为准；'
            'CAD 面积仍需边界/单位核验，机器校验不能替代人工或专业审查。\n'+payload[:7000])

def update_project_memories(project, designer_id, brief, brand, labels, drawing_result=None, survey_files=None,
                            include_documents=True):
    if not project: return
    project_id=project['project_id']
    brief_data=brief.get('structured',brief) if isinstance(brief,dict) else {}
    brand_data=brand.get('structured',brand) if isinstance(brand,dict) else {}
    label_data=labels if isinstance(labels,dict) else {}
    def value(item): return item.get('value') if isinstance(item,dict) else item
    PROJECT_MEMORY.update_project_profile(project_id,designer_id,
        project_name=str(value(brief_data.get('project_name')) or brief_data.get('source_document') or ''),
        brand=str(value(label_data.get('brand')) or ''),
        store_type=str(value(label_data.get('store_type')) or ''),
        target_area_m2=(label_data.get('area') or {}).get('area_m2') if isinstance(label_data.get('area'),dict) else None)
    file_ids=project.get('file_ids',{})
    if include_documents:
        PROJECT_MEMORY.save_memory(project_id,'structured_brief',brief_data,file_ids.get('brief',[]),'extracted')
        PROJECT_MEMORY.save_memory(project_id,'structured_brand_manual',brand_data,file_ids.get('brand',[]),'extracted')
    if drawing_result is not None:
        # A successful design generation is not evidence that the source survey passed validation.
        # Keep output provenance separately; only save_project_cad_analysis may set verified status.
        PROJECT_MEMORY.save_memory(project_id,'deepening_outputs',{
            'project_area_m2':drawing_result.get('area_m2'),
            'input_count':drawing_result.get('input_count'),
            'input_drawings':drawing_result.get('input_drawings',[]),
            'drawing_results':drawing_result.get('drawing_results',[]),
            'generated_boundary_candidates':drawing_result.get('boundary_candidates',[]),
        },file_ids.get('survey',[]),'generated')

def analyze_uploaded_surveys(surveys, unit=''):
    """Return compact parser facts for archived DXFs; never treats candidates as confirmed boundaries."""
    node=shutil.which('node') or (r'D:\develop\node\node.exe' if Path(r'D:\develop\node\node.exe').exists() else None)
    if not node: return {'status':'unavailable','error':'本机未找到 Node.js CAD 分析运行环境。','drawings':[]}
    analyzer=ROOT/'cad_area_analyzer.mjs'
    reports=[]
    with tempfile.TemporaryDirectory(prefix='project-cad-memory-') as temp_dir:
        temp=Path(temp_dir)
        for index,item in enumerate(surveys or [],1):
            name=Path(str(item.get('name') or f'survey_{index}.dxf').replace('\\','/')).name
            if not name.lower().endswith('.dxf'): continue
            source=temp/f'{index:03d}_{name}'
            output=temp/f'{index:03d}_analysis.json'
            source.write_bytes(base64.b64decode(item['data'],validate=True))
            command=[node,str(analyzer),str(source),'--out',str(output)]
            if unit in ('mm','cm','m','inch','foot'): command.extend(['--units',unit])
            result=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,timeout=300)
            if result.returncode:
                reports.append({'source_file':name,'status':'parse_failed','error':(result.stderr or result.stdout or 'CAD 解析失败')[-1200:]})
                continue
            payload=json.loads(output.read_text(encoding='utf-8'))
            for drawing in payload.get('drawings',[]):
                compact_regions=[]
                for region in drawing.get('regions',[]):
                    compact_regions.append({key:region.get(key) for key in (
                        'region_id','region_kind','drawing_type','classification_confidence','classification_evidence',
                        'area','area_unit','area_method','boundary_source','bounds','vertices','layer',
                        'similar_geometry_group','similar_geometry_count','duplicate_status','needs_review','review_reason')})
                inventory=drawing.get('inventory') or {}
                reports.append({'source_file':name,'status':'parsed','units':drawing.get('units'),
                    'units_source':drawing.get('units_source'),'inventory':{
                        'entity_count':inventory.get('entity_count'),'entity_types':inventory.get('entity_types',[]),
                        'layers':inventory.get('layers',[]),'dimensions':inventory.get('dimensions',[]),
                        'inserts':inventory.get('inserts',[]),'extracted_text_count':inventory.get('extracted_text_count'),
                        'extracted_texts':inventory.get('extracted_texts',[])[:120]},
                    'regions':compact_regions,'limitations':drawing.get('limitations',[])})
    return {'status':'parsed' if reports and all(x.get('status')=='parsed' for x in reports) else 'partial',
            'drawing_count':len(reports),'drawings':reports,
            'area_policy':'此处列出的面积均为候选封闭区域；未由设计师确认边界前不得作为最终门店面积。'}

def save_project_cad_analysis(project, report):
    if not project:return
    file_ids=(project.get('file_ids') or {}).get('survey',[])
    report=report if isinstance(report,dict) else {'status':'unavailable','drawings':[]}
    drawings=report.get('drawings') if isinstance(report.get('drawings'),list) else []
    parsed=[item for item in drawings if isinstance(item,dict) and item.get('status')=='parsed']
    layers={str(layer.get('name') or '').strip().upper()
            for drawing in parsed
            for layer in ((drawing.get('inventory') or {}).get('layers') or [])
            if isinstance(layer,dict) and int(layer.get('count') or 0)>0}
    # Required baseline layers from the survey DXF convention. Columns, beams,
    # pipes, windows and fixtures are conditional on the actual site.
    required_layers={'A-WALL','A-DOOR','A-DIM','A-TEXT','A-BOUNDARY'}
    missing_layers=sorted(required_layers-layers)
    areas=[region.get('area') for drawing in parsed for region in (drawing.get('regions') or [])
           if isinstance(region,dict) and region.get('area_unit')=='m²'
           and isinstance(region.get('area'),(int,float)) and 20 <= region['area'] <= 5000]
    all_parsed=bool(drawings) and len(parsed)==len(drawings)
    units_resolved=all_parsed and all(item.get('units') not in ('unknown',None,'') for item in parsed)
    has_area_boundary=bool(areas)
    required_layers_present=not missing_layers
    passed=all_parsed and units_resolved and has_area_boundary and required_layers_present
    validation={
        'status':'passed' if passed else 'needs_review',
        'checks':{
            'all_dxf_parsed':all_parsed,
            'all_units_resolved':units_resolved,
            'area_candidate_20_to_5000_m2_present':has_area_boundary,
            'required_layers_present':required_layers_present,
            'missing_required_layers':missing_layers,
        },
        'candidate_areas_m2':areas,
        'manual_review_required':True,
        'criteria_version':'survey-validation-v1',
        'scope':'通过仅表示 DXF 可解析、单位已知、基础图层齐备且存在面积范围内的闭合边界候选；候选是否为真实室内净边界仍需设计师确认，不代表现场复测、消防、结构、机电或施工审查。',
    }
    report['validation']=validation
    PROJECT_MEMORY.save_memory(project['project_id'],'cad_analysis_facts',report,file_ids,
                               'extracted' if report.get('status')=='parsed' else 'needs_review')
    PROJECT_MEMORY.save_memory(project['project_id'],'survey_validation',validation,file_ids,
                               'verified' if passed else 'needs_review')

def generate_drawing_bundle(surveys, brief, brand, notes, case_dir, unit='mm', clear_height_mm=None, on_progress=None):
    """Run uploaded DXFs through the deepener, convert its DXFs, and create review PDFs."""
    from store_design_deepener import process_uploaded_store
    converter_path = ROOT / '店铺CAD设计深化器-交付包' / 'dxf_to_pdf.py'
    spec = importlib.util.spec_from_file_location('store_dxf_to_pdf', converter_path)
    if not spec or not spec.loader:
        raise RuntimeError(f'找不到 DXF 转 PDF 脚本：{converter_path}')
    converter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(converter)
    if not surveys:
        raise ValueError('请上传至少一个 DXF 文件。')
    def progress(message, percent):
        if on_progress: on_progress(message, percent)
    progress('正在保存上传的 DXF 文件，并准备识别平面图和立面图…', 40)
    case_dir.mkdir(parents=True, exist_ok=True)
    input_dir=case_dir/'输入图纸'; input_dir.mkdir(exist_ok=True)
    stored=[]
    for i,item in enumerate(surveys,1):
        name=str(item.get('name') or f'drawing_{i:02d}.dxf')
        if not name.lower().endswith('.dxf'):
            continue
        content=base64.b64decode(item.get('data',''),validate=True)
        if not content: raise ValueError(f'{name} 文件为空。')
        path=input_dir/f'{i:02d}_{Path(name.replace(chr(92),"/")).name}'
        path.write_bytes(content); stored.append((name,path))
    if not stored: raise ValueError('上传内容中没有可处理的 DXF 文件。')
    def kind(name):
        n=Path(name.replace('\\','/')).stem.lower()
        return 'elevation' if ('elevation' in n or '立面' in n) else ('plan' if ('plan' in n or '平面' in n) else '')
    plans=[p for p in stored if kind(p[0])=='plan']
    elevations=[p for p in stored if kind(p[0])=='elevation']
    if not plans:
        plans=[next((p for p in stored if p not in elevations),stored[0])]
    progress(f'已保存 {len(stored)} 份 DXF：识别到 {len(plans)} 张平面图、{len(elevations)} 张立面图；正在建立平立面关联…', 41)
    successful=[]; results=[]
    total_runs=max(1,len(plans)*2)
    for idx,(source_name,plan_path) in enumerate(plans,1):
        paired=[p[1] for p in elevations]
        variants=[]
        for variant in (1,2):
            variant_dir=case_dir/f'drawing_{idx:02d}'/f'scheme_{variant}'
            run_index=(idx-1)*2+(variant-1)
            run_start=42+46*run_index/total_runs
            run_end=42+46*(run_index+1)/total_runs
            progress(f'正在深化第 {idx}/{len(plans)} 张平面图：生成方案{variant}的平面、立面与材料表…',run_start)
            def deepener_progress(message, local_percent):
                progress(f'方案{variant}：{message}',run_start+(run_end-run_start)*max(0,min(100,local_percent))/100)
            result=process_uploaded_store(plan_path,paired,variant_dir,brief,brand,unit,variant,
                clear_height_mm=clear_height_mm,on_progress=deepener_progress)
            output_dir=Path(result['output_dir'])
            plan_dxf=Path(result['plan_dxf'])
            elevation_dxfs=[Path(path) for path in result.get('elevation_files',[])]
            material_dxf=Path(result['material_schedule_dxf']) if result.get('material_schedule_dxf') else None
            generated_dxfs=[p for p in [plan_dxf,*elevation_dxfs,material_dxf] if p and p.is_file()]
            if not generated_dxfs:
                raise RuntimeError(f'方案{variant}没有生成可转换的深化 DXF。')
            converted=[]
            for file_index,dxf_path in enumerate(generated_dxfs,1):
                convert_percent=run_start+(run_end-run_start)*(78+20*file_index/len(generated_dxfs))/100
                progress(f'方案{variant}：正在转换 PDF（第 {file_index}/{len(generated_dxfs)} 张：{dxf_path.name}）…',
                    run_start+(run_end-run_start)*(77+20*(file_index-1)/len(generated_dxfs))/100)
                converted_for_file=converter.convert_dxf_files(
                    [dxf_path],variant_dir/'converted_pdf',layout_name='auto',page_size='A3',
                    orientation='auto',color_mode='monochrome',margin_mm=10,overwrite=True)
                converted.extend(converted_for_file)
                if all(item.get('status')=='success' for item in converted_for_file):
                    progress(f'方案{variant}：{dxf_path.name} 的 PDF 页面已生成。',convert_percent)
                else:
                    progress(f'方案{variant}：{dxf_path.name} 的 PDF 转换未全部成功，正在整理错误信息…',convert_percent)
            failures=[item for item in converted if item.get('status')!='success']
            if failures:
                details='；'.join(f"{Path(item['source']).name}: {item.get('error','转换失败')}" for item in failures)
                raise RuntimeError(f'方案{variant} DXF 转 PDF 失败：{details}')
            progress(f'方案{variant}：正在按图纸顺序合并 {len(converted)} 页 PDF…',
                run_start+(run_end-run_start)*0.99)
            pdf=variant_dir/f'scheme-{variant}.pdf'; writer=PdfWriter()
            for item in converted:
                writer.append(item['pdf'])
            with pdf.open('wb') as stream: writer.write(stream)
            result['pdf']=str(pdf.relative_to(case_dir)); result['dxf_dir']=str(output_dir.relative_to(case_dir))
            variants.append(result)
            progress(f'方案{variant}已完成：深化图和 PDF 已生成。',run_end)
        successful.append((idx,source_name,variants))
        results.append({'name':source_name,'status':'ok','area_m2':variants[0]['area_m2'],'boundary_candidates':variants[0]['boundary_candidates']})
    scheme_pdfs=[]
    for variant in (1,2):
        target=case_dir/f'scheme-{variant}.pdf'; writer=PdfWriter()
        for _,_,variants in successful: writer.append(str(case_dir/variants[variant-1]['pdf']))
        with target.open('wb') as stream: writer.write(stream)
        scheme_pdfs.append(target)
    shutil.copy2(scheme_pdfs[0],case_dir/'drawing-preview.pdf')
    zip_path=case_dir/'可编辑DXF图纸包.zip'
    progress('正在合并每个方案的 PDF 页面，并打包全部可编辑 DXF…',94)
    with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED) as archive:
        for path in case_dir.rglob('*.dxf'): archive.write(path,path.relative_to(case_dir).as_posix())
    progress('图纸、PDF 和 DXF 文件包已整理完成。',98)
    first=successful[0][2][0]
    return {'project':f'上传场地图纸（{len(stored)} 份）','area_m2':first['area_m2'],'pdf':scheme_pdfs[0].name,'dxf_zip':zip_path.name,
            'schemes':[{'id':1,'name':'方案一','pdf':scheme_pdfs[0].name,'design_direction':'深化器布局方案一'},
                       {'id':2,'name':'方案二','pdf':scheme_pdfs[1].name,'design_direction':'深化器布局方案二'}],
            'case_id':case_dir.name,'input_count':len(stored),'input_drawings':[x[0] for x in stored],
            'drawing_results':results,'missing':first.get('missing',[]),
            'plan_dxf':str(Path(first['plan_dxf']).relative_to(case_dir)),'elevations':first.get('elevation_files',[]),
            'boundary_candidates':first['boundary_candidates']}


def docx_text(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        root = ET.fromstring(z.read('word/document.xml'))
    return '\n'.join(''.join(t.text or '' for t in p.findall('.//w:t', NS)) for p in root.findall('.//w:p', NS))

def get_sections(text):
    lines = [re.sub(r'^\s*[•·▪-]\s*','',x.strip()) for x in text.splitlines() if x.strip()]
    return lines

def extract(text, kind):
    lines=get_sections(text)
    if kind=='brief':
        keys=['项目名称','品牌','店型','面积','地址','预算','开业','交付','客群','功能','风格','需求','空间','门店','试衣','收银','等候','陈列','动线','消防','柱','入口','材料','机电','物业','颜色']
        items=[x for x in lines if any(k in x for k in keys)]
        must=['项目与店型','场地面积与地址','目标客群与经营目标','功能分区及数量','预算与工期','风格与设计倾向','特殊限制及待确认项']
    else:
        keys=['品牌','定位','客群','风格','色彩','材质','门头','陈列','收银','试衣','照明','标识','禁止','标准','要求']
        items=[x for x in lines if any(k in x for k in keys)]
        must=['品牌定位与目标客群','视觉风格与色彩','空间/功能标准','陈列与动线要求','材料/照明/标识要求','禁用项与例外规则','手册版本与来源']
    return {'requirements':items,'checklist':must,'missing':[x for x in must if not any(any(word in line for word in x.replace('与',' ').replace('及',' ').replace('、',' ').split()) for line in items)]}

def read_jsons():
    return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(DATA.glob('*.json'))]

def read_store_metadata():
    if not STORE_METADATA_PATH.is_file(): return []
    try:
        value=json.loads(STORE_METADATA_PATH.read_text(encoding='utf-8'))
        if not isinstance(value,list): return []
        clean=[]
        for item in value:
            if not isinstance(item,dict): continue
            drawings=[]
            for drawing in item.get('drawings',[]):
                if not isinstance(drawing,dict) or drawing.get('category') not in ('plan','elevation'): continue
                drawings.append({k:drawing[k] for k in ('id','name','category','size','url') if k in drawing})
            # Retain structured retrieval fields when loading metadata; older
            # case cards remain valid with only brand/type/area and drawings.
            preserved={k:v for k,v in item.items() if k not in {'drawings','_files','_score','_reasons','_score_breakdown'}}
            clean.append({**preserved,'id':str(item.get('id') or ''),'brand':str(item.get('brand') or item.get('name') or ''),
                'kind':str(item.get('kind') or ''),'area_m2':item.get('area_m2'),'origin':item.get('origin') or 'user_uploaded','drawings':drawings})
        if clean != value: write_store_metadata(clean)
        return clean
    except (OSError,json.JSONDecodeError): return []

def write_store_metadata(records):
    STORE_METADATA_PATH.parent.mkdir(parents=True,exist_ok=True)
    temp=STORE_METADATA_PATH.with_suffix('.json.tmp')
    temp.write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf-8')
    temp.replace(STORE_METADATA_PATH)

def store_type_from_extraction(brief):
    values=[]
    structured=brief.get('structured',brief) if isinstance(brief,dict) else {}
    if isinstance(structured,dict):
        for item in structured.get('requirements',[]):
            if isinstance(item,dict): values.extend([str(item.get('field','')),str(item.get('value',''))])
        values.extend(str(structured.get(k,'')) for k in ('store_type','store_format','brand_store_type'))
    text=' '.join(values)
    aliases={'咖啡厅':('咖啡','咖啡馆'),'服装店':('服装','服饰','女装','男装'),'酒吧':('酒吧','bar'),'宠物店':('宠物',),'奶茶店':('奶茶',)}
    for kind,words in aliases.items():
        if any(word.lower() in text.lower() for word in words): return kind
    return ''

def archive_generated_case(case_id, meta):
    """Copy only scheme one's plan/elevation DXFs and searchable labels."""
    source_root=(GENERATED_CASES/case_id).resolve()
    target_root=HISTORY_CASES/case_id
    target_root.mkdir(parents=True,exist_ok=True)
    sources=[]
    plan=meta.get('plan_dxf')
    if not plan:
        plan=next((p for p in source_root.glob('drawing_01/scheme_1/**/store_*_design_plan.dxf')),None)
    if plan: sources.append(('plan',Path(plan) if Path(plan).is_absolute() else source_root/plan))
    elevation_items=meta.get('elevations') or list(source_root.glob('drawing_01/scheme_1/**/store_*_design_W*.dxf'))
    for item in elevation_items:
        candidate=Path(item)
        sources.append(('elevation',candidate if candidate.is_absolute() else source_root/candidate))
    drawings=[]
    for index,(category,path) in enumerate(sources,1):
        path=path.resolve()
        if not path.is_relative_to(source_root) or not path.is_file() or path.suffix.lower()!='.dxf': continue
        dest_dir=target_root/category; dest_dir.mkdir(parents=True,exist_ok=True)
        shutil.copy2(path,dest_dir/path.name)
        drawings.append({'id':f'{category}-{index:02d}','name':path.name,'category':category,'path':f'{category}/{path.name}','url':f'/history_cases/{case_id}/{category}/{path.name}'})
    if not any(d['category']=='plan' for d in drawings): raise ValueError('案例没有可归档的平面 DXF。')
    brand_data=meta.get('brand') if isinstance(meta.get('brand'),dict) else {}
    brand_name=str(brand_data.get('brand') or '').strip()
    if not brand_name:
        for item in brand_data.get('requirements',[]):
            if isinstance(item,dict) and 'brand' in str(item.get('field','')).lower():
                brand_name=str(item.get('value') or '').strip()[:120]
                if brand_name: break
    extracted=meta.get('case_labels') if isinstance(meta.get('case_labels'),dict) else None
    if extracted:
        brand_name=(extracted.get('brand') or {}).get('value') or brand_name
        kind=(extracted.get('store_type') or {}).get('value') or store_type_from_extraction(meta.get('brief'))
        area_info=extracted.get('area') or {}
        area_m2=area_info.get('area_m2')
        area_display=area_info.get('value')
    else:
        kind=store_type_from_extraction(meta.get('brief'))
        area_m2=meta.get('area_m2')
        area_display=f"{area_m2} m²" if area_m2 is not None else None
    brief_data=meta.get('brief') if isinstance(meta.get('brief'),dict) else {}
    brand_manual_data=meta.get('brand') if isinstance(meta.get('brand'),dict) else {}
    record={'id':case_id,'brand':brand_name,'kind':kind,'area_m2':area_m2,'origin':'ai_generated',
            'area_display':area_display,'drawings':drawings,
            'task_brief':brief_data.get('structured',brief_data),
            'brand_manual':brand_manual_data.get('structured',brand_manual_data)}
    (target_root/'case.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    return record

def match(brief, brand):
    query=' '.join(brief['requirements']+brand['requirements']).lower()
    scored=[]
    for item in read_jsons():
        text=' '.join(str(v) for v in item.values()).lower()
        words=['服装','零售','试衣','陈列','收银','街铺','商场','社区','年轻','面积','风格','客群','入口']
        score=sum(1 for w in words if w in query and w in text)
        area=re.search(r'(\d+)\s*(?:㎡|平米|平方米)',query)
        if area:
            target=int(area.group(1)); diff=abs(target-item.get('area_sqm',target)); score+=max(0,10-diff//10)
        scored.append((score,item))
    return sorted(scored,key=lambda x:x[0],reverse=True)

def normalize_store_type_value(value):
    text=str(value or '').strip().lower()
    aliases={'咖啡厅':('咖啡','咖啡馆'),'服装店':('服装','服饰','女装','男装','零售服饰'),'酒吧':('酒吧','bar'),'宠物店':('宠物',),'奶茶店':('奶茶',)}
    for canonical,words in aliases.items():
        if any(word.lower() in text for word in words): return canonical
    return text

def read_history_cases():
    """Combine user-uploaded cases and AI-archived cases into one searchable list."""
    if GENERATED_CASES.exists():
        for old_folder in (p for p in GENERATED_CASES.iterdir() if p.is_dir()):
            old_meta=old_folder/'saved.json'
            archive_meta=HISTORY_CASES/old_folder.name/'case.json'
            if old_meta.is_file() and not archive_meta.exists():
                try:
                    old=json.loads(old_meta.read_text(encoding='utf-8'))
                    if old.get('status')=='saved_to_case_library': archive_generated_case(old_folder.name,old)
                except Exception: pass
    records=[]; seen=set()
    for item in read_store_metadata():
        records.append(item); seen.add(str(item.get('id')))
    if HISTORY_CASES.exists():
        for folder in HISTORY_CASES.iterdir():
            meta_path=folder/'case.json'
            if not folder.is_dir() or not meta_path.is_file() or folder.name in seen: continue
            try:
                item=json.loads(meta_path.read_text(encoding='utf-8'))
                item.setdefault('origin','ai_generated')
                # Older archived AI cases already have structured source data
                # in generated_cases/<id>/saved.json; backfill the richer card.
                if not item.get('task_brief') or not item.get('brand_manual'):
                    saved_path=GENERATED_CASES/folder.name/'saved.json'
                    if saved_path.is_file():
                        saved=json.loads(saved_path.read_text(encoding='utf-8'))
                        if saved.get('status')=='saved_to_case_library':
                            if not item.get('task_brief') and isinstance(saved.get('brief'),dict):
                                item['task_brief']=saved['brief']
                            if not item.get('brand_manual') and isinstance(saved.get('brand'),dict):
                                item['brand_manual']=saved['brand']
                            if not item.get('task_brief') or not item.get('brand_manual'):
                                pass
                            else:
                                meta_path.write_text(json.dumps(item,ensure_ascii=False,indent=2),encoding='utf-8')
                records.append(item); seen.add(str(item.get('id') or folder.name))
            except (OSError,json.JSONDecodeError): pass
    usable=[]
    for item in records:
        case_id=str(item.get('id') or '')
        drawings=[]
        for drawing in item.get('drawings',[]):
            if not isinstance(drawing,dict) or drawing.get('category') not in ('plan','elevation'): continue
            name=Path(str(drawing.get('name') or '')).name
            path=(HISTORY_CASES/case_id/drawing['category']/name).resolve()
            if name.lower().endswith('.dxf') and path.is_relative_to(HISTORY_CASES.resolve()) and path.is_file():
                drawings.append({'name':name,'category':drawing['category'],'path':path})
        if not any(d['category']=='plan' for d in drawings): continue
        item['_files']=sorted(drawings,key=lambda d:(d['category']!='plan',d['name'].lower()))
        usable.append(item)
    return usable

def closest_history_case(labels, brief=None, brand_manual=None):
    labels=labels if isinstance(labels,dict) else {}
    profile=retrieval_profile(brief or {},brand_manual or {})
    # Backward compatibility for callers that only provide the old three labels.
    profile['brand']=profile['brand'] or str((labels.get('brand') or {}).get('value') or '').strip()
    profile['store_type']=profile['store_type'] or normalize_store_type_value((labels.get('store_type') or {}).get('value'))
    profile['area_m2']=profile['area_m2'] or (labels.get('area') or {}).get('area_m2')
    ranked=rank_cases(profile,read_history_cases())
    if not ranked: return None
    best=ranked[0]
    best['_retrieval_profile']={k:profile.get(k) for k in ('brand','store_type','area_m2','site_area_and_location','storefront_signage')}
    return best

def history_case_ranking(labels, brief=None, brand_manual=None):
    """Return a safe, compact score ledger for workflow observability."""
    labels=labels if isinstance(labels,dict) else {}
    profile=retrieval_profile(brief or {},brand_manual or {})
    profile['brand']=profile['brand'] or str((labels.get('brand') or {}).get('value') or '').strip()
    profile['store_type']=profile['store_type'] or normalize_store_type_value((labels.get('store_type') or {}).get('value'))
    profile['area_m2']=profile['area_m2'] or (labels.get('area') or {}).get('area_m2')
    ranked=rank_cases(profile,read_history_cases())
    rows=[]
    for index,item in enumerate(ranked,1):
        rows.append({
            'rank':index,'case_id':str(item.get('id') or ''),
            'name':str(item.get('name') or item.get('project_name') or item.get('id') or '未命名案例'),
            'brand':item.get('brand') or '',
            'store_type':item.get('kind') or item.get('store_type') or '',
            'area_m2':item.get('area_m2'),
            'score':round(float(item.get('_score') or 0)*100,2),
            'score_breakdown':item.get('_score_breakdown') or {},
            'reasons':item.get('_reasons') or [],
            'origin':'AI生成案例' if item.get('origin')=='ai_generated' else '用户上传案例',
            'drawing_count':len(item.get('_files') or []),
        })
    return {'query_profile':{k:profile.get(k) for k in ('brand','store_type','area_m2','site_area_and_location','storefront_signage')},
            'candidate_count':len(rows),'ranking':rows}

def analyze_history_case(analysis_context, designer_id='', gateway_event=None):
    """Run the LLM reasoning stage of the explicit historical-case tool plan."""
    if not isinstance(analysis_context,dict): return None
    skill_path=SKILLS/'historical-case-analysis'/'SKILL.md'
    if not skill_path.is_file():
        return {'status':'insufficient_data','error':'未找到历史案例分析 Skill 文件。'}
    skill_text=skill_path.read_text(encoding='utf-8')
    if skill_text.startswith('---'):
        parts=skill_text.split('---',2)
        if len(parts)==3: skill_text=parts[2].strip()
    skill_text += '\n\n' + designer_preference_prompt(designer_id)
    skill_text += ('\n\n# 本次执行位置\n'
        '工作流编排器已调用 load_history_analysis_context，并把其完整结果放入 analysis_context。'
        '现在只执行计划第 3 步：基于上下文分析并返回规定 JSON。不得自行声称调用了工具；'
        'PDF 工具和渠道发送由编排器在本次分析完成后依序执行。')
    try:
        analysis_input=json.dumps({'analysis_context':analysis_context},ensure_ascii=False)
        event=gateway_event if isinstance(gateway_event,dict) else {}
        result=llm_chat(skill_text,analysis_input,context_metadata={
            'designer_id':str(designer_id or event.get('designer_id') or ''),
            'channel':str(event.get('channel') or 'web'),'workflow':'history_search',
            'request_id':str(event.get('event_id') or event.get('project_run_id') or ''),
            'conversation_id':str(event.get('conversation_id') or ''),'project_id':str(event.get('project_id') or ''),
            'context_parts':{'stage':'历史案例可借鉴性分析','system_prompt':skill_text,
                'designer_preferences':PROJECT_MEMORY.get_preferences(designer_id) if designer_id else {},
                'conversation_history':[],'project_memory':analysis_context,
                'current_input':analysis_input}
        })
        if not isinstance(result,dict): raise ValueError('模型未返回 JSON 对象。')
        result.setdefault('status','insufficient_data')
        result.setdefault('comparability','无法判断')
        result.setdefault('dimensions',[])
        result.setdefault('borrowable_points',[])
        result.setdefault('limitations',[])
        result.setdefault('conclusion','资料不足，建议补充案例信息后再判断。')
        return result
    except Exception as error:
        # Preserve the deterministic match even if the optional narrative analysis fails.
        message=str(error)[:500]
        return {'status':'analysis_unavailable','comparability':'无法判断','dimensions':[],
            'borrowable_points':[],'limitations':[{'item':'案例分析模型调用失败','impact':message or '无法生成可靠的可借鉴结论','confirm_with':'设计师'}],
            'conclusion':'模型分析未完成；可查看附带的历史案例图纸，分析结论需稍后重试。','error':message}

def prepare_history_match_exports(candidate, run_id, case_dir):
    if not candidate: return None
    files=candidate.get('_files',[])
    zip_path=case_dir/'history-match-dxf.zip'
    with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED) as archive:
        for item in files: archive.write(item['path'],f"{item['category']}/{item['name']}")
    result={'case_id':candidate.get('id'),'brand':candidate.get('brand') or '待补充品牌',
        'store_type':candidate.get('kind') or '待补充店型','area_m2':candidate.get('area_m2'),
        'area_display':candidate.get('area_display'),'origin':'AI生成案例' if candidate.get('origin')=='ai_generated' else '用户上传案例',
        'match_score':round(candidate.get('_score',0)*100),'match_reasons':candidate.get('_reasons',[]),
        'similarity_breakdown':candidate.get('_score_breakdown',{}),
        'drawing_count':len(files),'dxf_url':f'/generated_cases/{run_id}/history-match-dxf.zip'}
    try:
        converter_path=ROOT/'店铺CAD设计深化器-交付包'/'dxf_to_pdf.py'
        spec=importlib.util.spec_from_file_location('history_dxf_to_pdf',converter_path)
        if not spec or not spec.loader: raise RuntimeError('找不到 DXF 转 PDF 转换器。')
        converter=importlib.util.module_from_spec(spec); spec.loader.exec_module(converter)
        pdf_path=case_dir/'history-drawings.pdf'; writer=PdfWriter()
        with tempfile.TemporaryDirectory(prefix='history-match-pages-') as temp_dir:
            converted=converter.convert_dxf_files([x['path'] for x in files],Path(temp_dir),
                layout_name='auto',page_size='A3',orientation='auto',color_mode='monochrome',margin_mm=10,overwrite=True)
            failed=[x for x in converted if x.get('status')!='success']
            if failed: raise RuntimeError('；'.join(str(x.get('error') or Path(x['source']).name) for x in failed))
            if not converted: raise RuntimeError('案例中没有可转换的图纸。')
            for item in converted: writer.append(item['pdf'])
            with pdf_path.open('wb') as stream: writer.write(stream)
        result['_drawing_pdf_path']=str(pdf_path)
    except Exception as error:
        result['drawing_pdf_error']=str(error)
    return result

def record_llm_context(messages, context_metadata=None):
    """Store prompt telemetry for the context dashboard; API credentials are never stored."""
    metadata=context_metadata if isinstance(context_metadata,dict) else {}
    designer_id=str(metadata.get('designer_id') or '')
    if not designer_id:
        return
    try:
        PROJECT_MEMORY.record_llm_context(designer_id,messages,metadata,LLM['model'])
    except Exception as error:
        # Context observability must never break the design workflow.
        print(f'[context-dashboard] snapshot write failed: {error}')

def llm_chat(system_prompt, user_text, history=None, context_metadata=None):
    if not LLM['api_key']:
        raise ValueError('请先在页面顶部“模型设置”中填写并保存 API Key。')
    url=LLM['base_url'].rstrip('/')+'/chat/completions'
    messages=[{'role':'system','content':str(system_prompt or '')}]
    for item in history or []:
        if isinstance(item,dict) and item.get('role') in ('user','assistant'):
            messages.append({'role':item['role'],'content':str(item.get('content') or '')})
    messages.append({'role':'user','content':str(user_text or '')})
    payload={'model':LLM['model'],'response_format':{'type':'json_object'},'messages':messages}
    record_llm_context(messages,context_metadata)
    metadata=context_metadata if isinstance(context_metadata,dict) else {}
    request_id,turn=_llm_trace_identity(metadata)
    call_id='llmcall_'+uuid.uuid4().hex
    context_parts=metadata.get('context_parts') if isinstance(metadata.get('context_parts'),dict) else {}
    trace_common={
        'request_id':request_id,'turn':turn,'call_id':call_id,'model':LLM['model'],
        'channel':str(metadata.get('channel') or ''),'workflow':str(metadata.get('workflow') or ''),
        'conversation_id':str(metadata.get('conversation_id') or ''),
        'project_id':str(metadata.get('project_id') or ''),
        'stage':str(context_parts.get('stage') or ''),
    }
    started_at=time.time()
    _append_llm_call_event({
        **trace_common,'event':'request_started',
        'timestamp':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(timespec='milliseconds'),
        'messages':messages,
    })
    print(f"[deepseek-trace] 请求 {request_id} 第{turn}轮开始 · {trace_common['stage'] or trace_common['workflow'] or '模型调用'}")
    req=Request(url,data=json.dumps(payload,ensure_ascii=False).encode('utf-8'),headers={'Authorization':'Bearer '+LLM['api_key'],'Content-Type':'application/json'},method='POST')
    # A refused TCP connection (WinError 10061 on Windows) can be transient
    # when the provider/proxy/network briefly rejects a new connection. Retry
    # it just like resets and timeouts instead of failing the whole workflow
    # on the first refusal.
    transient_errors=(IncompleteRead, RemoteDisconnected, ConnectionResetError, ConnectionRefusedError, TimeoutError)
    data=None
    response_content=None
    try:
        for attempt in range(3):
            try:
                with urlopen(req,timeout=180) as response:
                    data=json.loads(response.read().decode('utf-8'))
                break
            except transient_errors as e:
                if attempt==2:
                    raise RuntimeError('模型接口响应被中途截断，已自动重试 3 次仍未完成。请稍后重试，或检查代理/防火墙是否中断了长连接。') from e
                time.sleep(1.5*(attempt+1))
            except HTTPError as e:
                detail=e.read().decode('utf-8','replace')[:1500]
                raise RuntimeError(f'模型接口返回 HTTP {e.code}：{detail}') from e
            except URLError as e:
                if isinstance(e.reason,transient_errors) and attempt<2:
                    time.sleep(1.5*(attempt+1)); continue
                raise RuntimeError(f'无法连接模型接口：{e.reason}') from e
        content=data['choices'][0]['message']['content']
        response_content=content
        try:
            parsed=json.loads(content)
        except json.JSONDecodeError as error:
            raise RuntimeError('模型没有返回有效 JSON，请检查模型名称或接口兼容性。') from error
        _append_llm_call_event({
            **trace_common,'event':'response_received','ok':True,
            'timestamp':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(timespec='milliseconds'),
            'duration_ms':round((time.time()-started_at)*1000),
            'raw_response':content,'parsed_response':parsed,'usage':data.get('usage'),
            'finish_reason':(data.get('choices') or [{}])[0].get('finish_reason'),
        })
        print(f"[deepseek-trace] 请求 {request_id} 第{turn}轮已返回 · {round((time.time()-started_at)*1000)} ms")
        return parsed
    except Exception as error:
        _append_llm_call_event({
            **trace_common,'event':'request_failed','ok':False,
            'timestamp':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(timespec='milliseconds'),
            'duration_ms':round((time.time()-started_at)*1000),
            'error':str(error)[:2000],
            'raw_response':response_content,
            'provider_error_body':getattr(error,'provider_error_body',None),
        })
        raise

def normalize_extraction(data):
    def format_item(item):
        if isinstance(item,str): return item
        field=str(item.get('field','信息'))
        value=str(item.get('value','未提供'))
        if not item.get('value') and item.get('why'): value=str(item['why'])
        qualifiers='；'.join(str(item[k]) for k in ('type','strength','confirm_with') if item.get(k))
        source=item.get('source_quote') or item.get('source_location')
        return f"{field}：{value}"+(f"（{qualifiers}）" if qualifiers else '')+(f"〔来源：{source}〕" if source else '')
    requirements=[format_item(x) for x in data.get('requirements',[]) if isinstance(x,(str,dict))]
    missing=[format_item(x) for x in data.get('missing_requirements',[]) if isinstance(x,(str,dict))]
    conflicts=[item for item in data.get('conflicts',[]) if isinstance(item,dict)]
    return {'requirements':requirements,'missing':missing,'conflicts':conflicts,'structured':data}

def extract_with_llm(brief_bytes, brand_bytes, notes='', on_progress=None, task_state=None, include_case_labels=True):
    if on_progress: on_progress('正在读取任务书和品牌手册的 Word 正文…', 5)
    brief_text=docx_text(brief_bytes)
    if notes.strip(): brief_text+='\n\n【设计师补充说明】\n'+notes.strip()
    brand_text=docx_text(brand_bytes)
    brief_prompt=(PROMPTS/'任务书需求提取.prompt.md').read_text(encoding='utf-8')
    requirement_skill=SKILLS/'requirement-decomposition'/'SKILL.md'
    if requirement_skill.exists():
        skill_text=requirement_skill.read_text(encoding='utf-8')
        # SKILL.md metadata describes routing; only its operational body belongs in the model prompt.
        if skill_text.startswith('---'):
            parts=skill_text.split('---',2)
            if len(parts)==3: skill_text=parts[2].strip()
        brief_prompt += '\n\n# 已启用 Skill：门店设计需求拆解\n' + skill_text
    brand_prompt=(PROMPTS/'品牌规范提取.prompt.md').read_text(encoding='utf-8')
    brand_skill=SKILLS/'brand-manual-extraction'/'SKILL.md'
    if brand_skill.exists():
        skill_text=brand_skill.read_text(encoding='utf-8')
        # Keep routing metadata out of the model instructions; inject the executable Skill body.
        if skill_text.startswith('---'):
            parts=skill_text.split('---',2)
            if len(parts)==3: skill_text=parts[2].strip()
        brand_prompt += '\n\n# 已启用 Skill：品牌手册提取\n' + skill_text
    gateway_event=task_state.state.get('gateway_event',{}) if task_state else {}
    preference_snapshot=(task_state.state.get('designer_preferences') if task_state else None)
    if not isinstance(preference_snapshot,dict):
        preference_snapshot=PROJECT_MEMORY.get_preferences(gateway_event.get('designer_id','') if isinstance(gateway_event,dict) else '')
    preference_context=designer_preference_context(preference_snapshot)
    project_context=current_project_memory_prompt(gateway_event)
    brief_prompt += preference_context + project_context
    brand_prompt += preference_context + project_context
    def snapshot_metadata(stage, prompt, user_input):
        event=gateway_event if isinstance(gateway_event,dict) else {}
        return {
            'designer_id':str(event.get('designer_id') or ''),
            'channel':str(event.get('channel') or ''),
            'workflow':str(event.get('workflow') or 'deepening'),
            'request_id':str(event.get('event_id') or event.get('project_run_id') or ''),
            'conversation_id':str(event.get('conversation_id') or ''),
            'project_id':str(event.get('project_id') or ''),
            'context_parts':{
                'stage':stage,
                'system_prompt':prompt,
                'designer_preferences':preference_snapshot or {},
                'project_memory':project_context,
                'conversation_history':[],
                'current_input':user_input,
            }
        }
    if on_progress: on_progress('正在调用模型提取任务书：店型、面积、客群、功能、预算、工期和限制…', 8)
    brief_input=f'来源文件：项目任务书\n\n{brief_text}'
    brief=normalize_extraction(llm_chat(brief_prompt, brief_input, context_metadata=snapshot_metadata('任务书提取',brief_prompt,brief_input)))
    if on_progress: on_progress('任务书需求已结构化；正在核对必填字段并整理待确认项…', 18)
    if on_progress: on_progress('正在调用模型提取品牌手册：分类门头、收银、陈列、动线、材料等条款并核对冲突…', 21)
    brand_input=json.dumps({
        'source_document':'品牌手册',
        'brand_manual_text':brand_text,
        'task_brief_for_conflict_check':brief.get('structured',brief),
        'task_brief_usage':'仅用于核对项目适用性和发现 manual_vs_brief 冲突；不得把任务书内容写成品牌规定。',
    },ensure_ascii=False)
    brand=normalize_extraction(llm_chat(brand_prompt, brand_input, context_metadata=snapshot_metadata('品牌手册提取',brand_prompt,brand_input)))
    if task_state:
        task_state.update_extraction(brief,brand)
    if on_progress: on_progress('品牌规范、适用范围和冲突已结构化；正在核对强制项与待确认项…', 32)
    if include_case_labels:
        label_prompt=(PROMPTS/'案例检索标签提取.prompt.md').read_text(encoding='utf-8')
        label_prompt += preference_context
        if on_progress: on_progress('任务书和品牌手册需求已提取；正在归纳品牌、店型和面积检索标签…', 34)
        label_context={'task_brief':brief.get('structured',brief),'brand_manual':brand.get('structured',brand)}
        if task_state:
            label_context['agent_context']=task_state.context_for_agent()
        labels_input=json.dumps(label_context,ensure_ascii=False)
        labels=normalize_case_labels(llm_chat(label_prompt,labels_input,context_metadata=snapshot_metadata('品牌与店型标签提取',label_prompt,labels_input)))
    else:
        # History retrieval builds the three display/index fields from already
        # structured data; it does not spend another model call re-extracting them.
        if on_progress: on_progress('文档结构化完成；正在从字段值生成检索条件…', 34)
        labels=case_labels_from_structured(brief,brand)
    if task_state:
        task_state.update_extraction(brief,brand,labels)
        task_state.record_tool_result('需求与品牌提取',{
            'task_brief':brief,'brand_manual':brand,'case_labels':labels
        },summary='保存任务书、品牌规范、检索标签和来源证据。')
    if on_progress: on_progress('品牌、店型和面积标签已整理；缺失项标记为待确认。', 35)
    return brief,brand,labels

def case_labels_from_structured(brief, brand_manual):
    profile=retrieval_profile(brief,brand_manual)
    brand_value=profile.get('brand') or ''
    kind_value=profile.get('store_type') or ''
    area_value=profile.get('area_m2')
    return normalize_case_labels({
        'brand':{'value':brand_value or None,'source':'品牌手册结构化字段','status':'已提取' if brand_value else '待确认'},
        'store_type':{'value':kind_value or None,'source':'任务书结构化字段','status':'已提取' if kind_value else '待确认'},
        'area':{'value':f'{area_value:g} m²' if area_value else None,'area_m2':area_value,
                'source':'任务书场地面积字段','status':'已提取' if area_value else '待确认'},
    })

def normalize_case_labels(data):
    """Keep searchable labels separate from the detailed requirement extraction."""
    data=data if isinstance(data,dict) else {}
    def as_item(value):
        if isinstance(value,dict): return value
        return {'value':value} if isinstance(value,str) else {}
    brand=as_item(data.get('brand'))
    store_type=as_item(data.get('store_type'))
    area=as_item(data.get('area'))
    text=str(area.get('value') or area.get('area_text') or '').strip()
    numeric=area.get('area_m2')
    try: numeric=float(numeric) if numeric not in (None,'') else None
    except (TypeError,ValueError): numeric=None
    if numeric is not None and (not math.isfinite(numeric) or numeric<=0): numeric=None
    if numeric is None and text:
        match_area=re.search(r'(\d+(?:\.\d+)?)\s*(?:[-–—~至到]\s*(\d+(?:\.\d+)?))?\s*(?:㎡|m²|m2|平方米|平米)',text,re.I)
        if match_area:
            low=float(match_area.group(1)); high=float(match_area.group(2) or low)
            numeric=(low+high)/2
    if not text and numeric is not None: text=f'{numeric:g} m²'
    def clean(item):
        value=item.get('value')
        if value in ('',None,'null','未提供','未明确'): value=None
        source=str(item.get('source') or '').strip()
        if source.lower()=='null': source=''
        quote=str(item.get('source_quote') or '').strip()
        if quote.lower()=='null': quote=''
        return {'value':str(value).strip() if value is not None else None,
                'source':source or None,
                'source_quote':quote or None,
                'status':'待确认' if value is None or item.get('status')=='待确认' else '已提取'}
    kind=clean(store_type)
    kind_value=kind['value'] or ''
    kind_aliases={'咖啡厅':('咖啡','咖啡馆'),'服装店':('服装','服饰','女装','男装'),'酒吧':('酒吧','bar'),'宠物店':('宠物',),'奶茶店':('奶茶',)}
    for canonical,aliases in kind_aliases.items():
        if any(alias.lower() in kind_value.lower() for alias in aliases):
            kind['value']=canonical
            break
    return {'brand':clean(brand),'store_type':kind,
            'area':{**clean({**area,'value':text or area.get('value')}),'area_m2':numeric}}

def docx_bytes(title, paragraphs):
    w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    def p(txt, bold=False, size=22):
        return '<w:p><w:pPr><w:spacing w:after="120"/></w:pPr><w:r><w:rPr>'+('<w:b/>' if bold else '')+f'<w:sz w:val="{size}"/>'+'</w:rPr><w:t xml:space="preserve">'+html.escape(txt)+'</w:t></w:r></w:p>'
    body=p(title,True,34)+''.join(p(x, x.startswith('【')) for x in paragraphs)
    document=f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{w}"><w:body>{body}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr></w:body></w:document>'
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels','<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml',document)
    return out.getvalue()

class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, obj):
        b=json.dumps(obj,ensure_ascii=False).encode('utf-8')
        self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        request_path=unquote(urlsplit(self.path).path)
        if request_path=='/api/tools':
            return self.send_json(200,{'count':len(list_tools()),'tools':list_tools()})
        if request_path=='/api/gateway/status':
            return self.send_json(200,gateway.config_status())
        query=parse_qs(urlsplit(self.path).query)
        if request_path in ('/api/projects','/api/designer/preferences'):
            channel=(query.get('channel') or ['web'])[0]
            user_id=(query.get('user_id') or [''])[0]
            tenant_id=(query.get('tenant_id') or [''])[0]
            if not user_id: return self.send_json(400,{'error':'缺少 Gateway 渠道用户 ID。'})
            try:
                designer_id=PROJECT_MEMORY.resolve_designer_id(channel,user_id,tenant_id)
                if request_path=='/api/projects':
                    return self.send_json(200,{'designer_id':designer_id,'active_project_id':PROJECT_MEMORY.get_active_project_id(designer_id),'projects':PROJECT_MEMORY.list_projects(designer_id)})
                return self.send_json(200,{'designer_id':designer_id,'preferences':PROJECT_MEMORY.get_preferences(designer_id)})
            except Exception as e: return self.send_json(400,{'error':str(e)})
        if request_path=='/api/llm-context':
            channel=(query.get('channel') or ['web'])[0]
            user_id=(query.get('user_id') or [''])[0]
            tenant_id=(query.get('tenant_id') or [''])[0]
            if not user_id:return self.send_json(400,{'error':'缺少 Gateway 渠道用户 ID。'})
            try:
                designer_id=PROJECT_MEMORY.resolve_designer_id(channel,user_id,tenant_id)
                snapshots=PROJECT_MEMORY.list_llm_contexts(designer_id,limit=40)
                return self.send_json(200,{'designer_id':designer_id,'count':len(snapshots),'snapshots':snapshots})
            except Exception as e:return self.send_json(400,{'error':str(e)})
        if request_path=='/api/workflow-traces':
            user_id=(query.get('user_id') or [''])[0]
            tenant_id=(query.get('tenant_id') or [''])[0]
            channel=(query.get('channel') or ['web'])[0]
            if not user_id:return self.send_json(400,{'error':'缺少网页设计师账号 ID。'})
            if channel not in ('web','feishu','wecom'):
                return self.send_json(400,{'error':'平台只支持 web、feishu 或 wecom。'})
            try:
                viewer_id=PROJECT_MEMORY.resolve_designer_id('web',user_id,tenant_id)
                rows=[]
                if GENERATED_CASES.is_dir():
                    for state_file in GENERATED_CASES.glob('*/task_state.json'):
                        try:
                            state=json.loads(state_file.read_text(encoding='utf-8'))
                            event=state.get('gateway_event') if isinstance(state.get('gateway_event'),dict) else {}
                            owner=str(event.get('designer_id') or '')
                            if not owner and event.get('user_id'):
                                owner=PROJECT_MEMORY.resolve_designer_id(str(event.get('channel') or 'web'),str(event.get('user_id')),str(event.get('tenant_id') or ''))
                            if owner!=viewer_id or state.get('workflow')!='history_search':continue
                            event_channel=str(event.get('channel') or 'web')
                            if event_channel!=channel:continue
                            plan=state.get('plan') if isinstance(state.get('plan'),list) else []
                            tools=state.get('tool_results') if isinstance(state.get('tool_results'),list) else []
                            rows.append({'task_id':str(state.get('task_id') or state_file.parent.name),
                                'workflow':state.get('workflow'),'status':state.get('status'),
                                'channel':event_channel,'created_at':state.get('created_at'),
                                'updated_at':state.get('updated_at'),'current_step':state.get('current_step'),
                                'duration_ms':state.get('duration_ms'),
                                'plan_count':len(plan),'tool_count':len(tools),
                                'title':str((plan[min(max(int(state.get('current_step') or 1)-1,0),len(plan)-1)].get('title') if plan else '历史案例检索'))})
                        except (OSError,ValueError,TypeError):
                            continue
                rows.sort(key=lambda item:str(item.get('updated_at') or ''),reverse=True)
                return self.send_json(200,{'designer_id':viewer_id,'channel':channel,'count':len(rows),'tasks':rows[:40]})
            except Exception as e:return self.send_json(400,{'error':str(e)})
        trace_detail=re.fullmatch(r'/api/workflow-traces/([a-f0-9]{12})',request_path)
        trace_tool=re.fullmatch(r'/api/workflow-traces/([a-f0-9]{12})/tools/(\d+)',request_path)
        if trace_detail or trace_tool:
            user_id=(query.get('user_id') or [''])[0]
            tenant_id=(query.get('tenant_id') or [''])[0]
            channel=(query.get('channel') or ['web'])[0]
            if not user_id:return self.send_json(400,{'error':'缺少网页设计师账号 ID。'})
            try:
                viewer_id=PROJECT_MEMORY.resolve_designer_id('web',user_id,tenant_id)
                task_id=(trace_detail or trace_tool).group(1)
                task_file=(GENERATED_CASES/task_id/'task_state.json').resolve()
                case_root=(GENERATED_CASES/task_id).resolve()
                if not task_file.is_relative_to(GENERATED_CASES.resolve()) or not task_file.is_file():
                    return self.send_json(404,{'error':'没有找到此工作流记录。'})
                state=json.loads(task_file.read_text(encoding='utf-8'))
                event=state.get('gateway_event') if isinstance(state.get('gateway_event'),dict) else {}
                owner=str(event.get('designer_id') or '')
                if not owner and event.get('user_id'):
                    owner=PROJECT_MEMORY.resolve_designer_id(str(event.get('channel') or 'web'),str(event.get('user_id')),str(event.get('tenant_id') or ''))
                if owner!=viewer_id or event.get('channel','web')!=channel or state.get('workflow')!='history_search':
                    return self.send_json(404,{'error':'没有找到此工作流记录。'})
                tools=state.get('tool_results') if isinstance(state.get('tool_results'),list) else []
                if trace_tool:
                    index=int(trace_tool.group(2))-1
                    if index<0 or index>=len(tools):return self.send_json(404,{'error':'没有找到此工具结果。'})
                    filename=Path(str(tools[index].get('details_ref') or '')).name
                    if not re.fullmatch(r'\d{2}_[A-Za-z0-9_-]+\.json',filename):return self.send_json(404,{'error':'工具结果引用无效。'})
                    detail_file=(case_root/'task_details'/filename).resolve()
                    if not detail_file.is_relative_to(case_root) or not detail_file.is_file():return self.send_json(404,{'error':'没有找到工具结果详情。'})
                    return self.send_json(200,{'task_id':task_id,'tool':tools[index].get('tool'),'details':json.loads(detail_file.read_text(encoding='utf-8'))})
                safe_tools=[{key:item.get(key) for key in ('tool','status','summary','recorded_at')} for item in tools]
                return self.send_json(200,{'task_id':task_id,'workflow':state.get('workflow'),'status':state.get('status'),
                    'channel':event.get('channel','web'),'created_at':state.get('created_at'),'updated_at':state.get('updated_at'),
                    'finished_at':state.get('finished_at'),'duration_ms':state.get('duration_ms'),
                    'current_step':state.get('current_step'),'plan':state.get('plan',[]),'tool_results':safe_tools,
                    'activity_log':state.get('activity_log',[]),'error':state.get('error')})
            except Exception as e:return self.send_json(400,{'error':str(e)})
        project_detail=re.fullmatch(r'/api/projects/(p_[a-f0-9]{24})',request_path)
        if project_detail:
            channel=(query.get('channel') or ['web'])[0]
            user_id=(query.get('user_id') or [''])[0]
            tenant_id=(query.get('tenant_id') or [''])[0]
            if not user_id:return self.send_json(400,{'error':'缺少 Gateway 渠道用户 ID。'})
            try:
                designer_id=PROJECT_MEMORY.resolve_designer_id(channel,user_id,tenant_id)
                return self.send_json(200,PROJECT_MEMORY.get_project_memory_snapshot(designer_id,project_detail.group(1)))
            except Exception as e:return self.send_json(404,{'error':str(e)})
        task_match=re.fullmatch(r'/api/tasks/([a-f0-9]{12})',request_path)
        if task_match:
            task_file=(GENERATED_CASES/task_match.group(1)/'task_state.json').resolve()
            if task_file.is_relative_to(GENERATED_CASES.resolve()) and task_file.is_file():
                try: return self.send_json(200,json.loads(task_file.read_text(encoding='utf-8')))
                except (OSError,json.JSONDecodeError) as e: return self.send_json(500,{'error':f'任务状态读取失败：{e}'})
            return self.send_json(404,{'error':'没有找到该任务状态。'})
        detail_match=re.fullmatch(r'/api/tasks/([a-f0-9]{12})/details/(\d{2}_[A-Za-z0-9_-]+\.json)',request_path)
        if detail_match:
            detail_file=(GENERATED_CASES/detail_match.group(1)/'task_details'/detail_match.group(2)).resolve()
            case_root=(GENERATED_CASES/detail_match.group(1)).resolve()
            if detail_file.is_relative_to(case_root) and detail_file.is_file():
                try: return self.send_json(200,json.loads(detail_file.read_text(encoding='utf-8')))
                except (OSError,json.JSONDecodeError) as e: return self.send_json(500,{'error':f'工具细节读取失败：{e}'})
            return self.send_json(404,{'error':'没有找到该工具结果。'})
        if request_path=='/gateway/wecom':
            try:
                answer=gateway.wecom_verify_url(parse_qs(urlsplit(self.path).query))
                self.send_response(200); self.send_header('Content-Type','text/plain; charset=utf-8')
                self.send_header('Content-Length',str(len(answer.encode('utf-8')))); self.end_headers(); self.wfile.write(answer.encode('utf-8'))
            except Exception as e: self.send_error(403,str(e))
            return
        history_match=re.fullmatch(r'/history_cases/([A-Za-z0-9_-]{1,80})/(plan|elevation)/([^/]+\.dxf)',request_path,re.I)
        if history_match:
            file_path=(HISTORY_CASES/history_match.group(1)/history_match.group(2).lower()/history_match.group(3)).resolve()
            if file_path.is_relative_to(HISTORY_CASES.resolve()) and file_path.is_file():
                payload=file_path.read_bytes()
                self.send_response(200); self.send_header('Content-Type','application/dxf'); self.send_header('Content-Disposition',f'attachment; filename="drawing.dxf"; filename*=UTF-8\'\'{quote(file_path.name)}'); self.send_header('Content-Length',str(len(payload))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(payload); return
            self.send_error(404); return
        # Stable ASCII aliases keep browser preview/download links reliable even
        # when older case metadata contains Chinese filenames.
        generated_alias=re.fullmatch(r'/generated_cases/([a-f0-9]{12})/(dxf-bundle\.zip|design-report\.pdf|scheme-[12]\.pdf)', request_path)
        legacy_generated=re.fullmatch(r'/generated_cases/([a-f0-9]{12})/(?:可编辑DXF图纸包\.zip|门店设计深化建议\.pdf)', request_path)
        if generated_alias or legacy_generated:
            match=generated_alias or legacy_generated
            case_dir=(GENERATED_CASES/match.group(1)).resolve()
            requested_name=generated_alias.group(2) if generated_alias else request_path.rsplit('/',1)[-1]
            filename='可编辑DXF图纸包.zip' if requested_name in ('dxf-bundle.zip','可编辑DXF图纸包.zip') else '门店设计深化建议.pdf'
            if requested_name in ('scheme-1.pdf','scheme-2.pdf'):
                scheme_file=(case_dir/requested_name).resolve()
                if scheme_file.is_file(): filename=requested_name
            file_path=(case_dir/filename).resolve()
            if case_dir.is_relative_to(GENERATED_CASES.resolve()) and file_path.is_relative_to(case_dir) and file_path.is_file():
                payload=file_path.read_bytes()
                content_type='application/zip' if filename.endswith('.zip') else 'application/pdf'
                disposition='attachment; filename="dxf-bundle.zip"' if filename.endswith('.zip') else 'inline; filename="design-report.pdf"'
                self.send_response(200); self.send_header('Content-Type',content_type); self.send_header('Content-Disposition',disposition); self.send_header('Content-Length',str(len(payload))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(payload); return
            self.send_error(404); return
        if request_path=='/api/config':
            return self.send_json(200,{'configured':bool(LLM['api_key']),'base_url':LLM['base_url'],'model':LLM['model']})
        if request_path=='/api/store-metadata':
            return self.send_json(200,{'store_types':STORE_TYPES,'cases':read_store_metadata()})
        if request_path=='/api/sites':
            b=json.dumps(read_jsons(),ensure_ascii=False).encode(); self.send_response(200); self.send_header('Content-Type','application/json; charset=utf-8'); self.end_headers(); self.wfile.write(b); return
        if request_path=='/api/saved-cases':
            rows=[]
            # Convert previously saved, rich case records into the compact drawing-only archive once.
            if GENERATED_CASES.exists():
                for old_folder in (p for p in GENERATED_CASES.iterdir() if p.is_dir()):
                    old_meta=old_folder/'saved.json'
                    archived=HISTORY_CASES/old_folder.name/'case.json'
                    if old_meta.is_file() and not archived.exists():
                        try:
                            old=json.loads(old_meta.read_text(encoding='utf-8'))
                            if old.get('status')=='saved_to_case_library': archive_generated_case(old_folder.name,old)
                        except Exception: pass
            if HISTORY_CASES.exists():
                for folder in sorted((p for p in HISTORY_CASES.iterdir() if p.is_dir()), key=lambda p:p.stat().st_mtime, reverse=True):
                    meta=folder/'case.json'
                    if meta.exists():
                        try:
                            rows.append(json.loads(meta.read_text(encoding='utf-8')))
                        except Exception: pass
            return self.send_json(200, rows)
        path=(ROOT/'index.html') if request_path=='/' else ROOT/request_path.lstrip('/')
        path=path.resolve()
        if path.is_relative_to(ROOT.resolve()) and path.exists() and path.is_file():
            content_type={'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8','.svg':'image/svg+xml; charset=utf-8','.pdf':'application/pdf','.dxf':'application/dxf','.zip':'application/zip'}.get(path.suffix,'application/octet-stream')
            b=path.read_bytes(); self.send_response(200); self.send_header('Content-Type',content_type)
            if path.suffix.lower()=='.zip': self.send_header('Content-Disposition','attachment; filename="dxf-bundle.zip"')
            elif path.suffix.lower()=='.pdf': self.send_header('Content-Disposition','inline')
            self.send_header('Content-Length',str(len(b))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(b)
        else: self.send_error(404)
    def do_POST(self):
        if self.path == '/api/cad/analyze':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if size <= 0 or size > 600 * 1024 * 1024:
                    return self.send_json(413, {'error':'DXF 文件为空或超过 600 MB。'})
                filename = os.path.basename(unquote(self.headers.get('X-File-Name', 'drawing.dxf')))
                if not filename.lower().endswith('.dxf'):
                    return self.send_json(415, {'error':'当前网页分析器接收 DXF。请先在本机 CAD/ODA 中将 DWG 另存为 DXF。'})
                node = shutil.which('node') or (r'D:\develop\node\node.exe' if Path(r'D:\develop\node\node.exe').exists() else None)
                if not node:
                    return self.send_json(503, {'error':'本机 Node.js 未找到，无法启动 CAD 分析器。'})
                with tempfile.TemporaryDirectory(prefix='cad-analysis-') as temp_dir:
                    dxf_path = Path(temp_dir) / filename
                    out_path = Path(temp_dir) / 'analysis.json'
                    with dxf_path.open('wb') as output:
                        remaining = size
                        while remaining:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk: raise ValueError('DXF 上传未完整接收。')
                            output.write(chunk); remaining -= len(chunk)
                    command = [node, str(ROOT/'cad_area_analyzer.mjs'), str(dxf_path), '--out', str(out_path)]
                    unit = self.headers.get('X-Drawing-Unit', '').lower()
                    if unit in ('mm','cm','m','inch','foot'): command.extend(['--units', unit])
                    tolerance = self.headers.get('X-Join-Tolerance', '')
                    if tolerance:
                        value = float(tolerance)
                        if value < 0 or value > 10000: raise ValueError('拼接容差需在 0 到 10000 图纸单位之间。')
                        command.extend(['--join-tolerance', str(value)])
                    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=300)
                    if result.returncode:
                        return self.send_json(422, {'error':(result.stderr or result.stdout or 'CAD 分析失败')[-1600:]})
                    report = json.loads(out_path.read_text(encoding='utf-8'))
                    if report.get('drawings'):
                        report['drawings'][0]['drawing_id'] = filename
                        report['drawings'][0]['source_file'] = filename
                    return self.send_json(200, report)
            except subprocess.TimeoutExpired:
                return self.send_json(408, {'error':'图纸解析超过 5 分钟，请先在 CAD 中清理或拆分图纸。'})
            except Exception as e:
                return self.send_json(400, {'error':str(e)})
        n=int(self.headers.get('Content-Length','0'))
        if n > 100 * 1024 * 1024:
            return self.send_json(413, {'error':'本次上传总量超过 100 MB，请压缩或清理 DXF 后重试。'})
        raw=self.rfile.read(n)
        request_path=unquote(urlsplit(self.path).path)
        delivery_match=re.fullmatch(r'/api/tasks/([a-f0-9]{12})/delivery',request_path)
        if delivery_match:
            try:
                payload=json.loads(raw.decode('utf-8')) if raw else {}
                task_id=delivery_match.group(1)
                state_path=(GENERATED_CASES/task_id/'task_state.json').resolve()
                if not state_path.is_relative_to(GENERATED_CASES.resolve()) or not state_path.is_file():
                    return self.send_json(404,{'error':'找不到对应任务状态。'})
                task_state=TaskState.resume(state_path)
                task_state.record_channel_delivery(payload.get('channel','feishu'),payload.get('status','failed'),
                    payload.get('files',[]),payload.get('error',''))
                return self.send_json(200,{'ok':True,'status':task_state.state.get('status'),
                    'channel_delivery':task_state.state.get('channel_delivery')})
            except Exception as error:
                return self.send_json(400,{'error':str(error)[:800]})
        if request_path in ('/api/identity/pair-code','/api/identity/bind','/api/designer/preferences','/api/projects/active'):
            try:
                req=json.loads(raw.decode('utf-8'))
                channel=str(req.get('channel') or 'web')
                user_id=str(req.get('user_id') or '')
                tenant_id=str(req.get('tenant_id') or '')
                if not user_id: return self.send_json(400,{'error':'缺少 Gateway 渠道用户 ID。'})
                if request_path=='/api/identity/pair-code':
                    return self.send_json(200,PROJECT_MEMORY.issue_pair_code(channel,user_id,tenant_id))
                if request_path=='/api/identity/bind':
                    designer_id=PROJECT_MEMORY.bind_identity(channel,user_id,str(req.get('code') or ''),tenant_id)
                    return self.send_json(200,{'ok':True,'designer_id':designer_id})
                designer_id=PROJECT_MEMORY.resolve_designer_id(channel,user_id,tenant_id)
                if request_path=='/api/projects/active':
                    PROJECT_MEMORY.set_active_project(designer_id,str(req.get('project_id') or ''))
                    return self.send_json(200,{'ok':True,'designer_id':designer_id,'active_project_id':PROJECT_MEMORY.get_active_project_id(designer_id)})
                preferences=req.get('preferences')
                if not isinstance(preferences,dict): return self.send_json(400,{'error':'preferences 必须为 JSON 对象。'})
                PROJECT_MEMORY.set_preferences(designer_id,preferences)
                return self.send_json(200,{'ok':True,'designer_id':designer_id,'preferences':PROJECT_MEMORY.get_preferences(designer_id)})
            except Exception as e: return self.send_json(400,{'error':str(e)})
        if request_path=='/gateway/wecom':
            try:
                message=gateway.parse_wecom_callback(raw,parse_qs(urlsplit(self.path).query))
                sender=message.findtext('FromUserName') or ''; receiver=message.findtext('ToUserName') or ''
                def immediate_reply(): return gateway.wecom_ack(sender,receiver)
                response=gateway.submit_wecom(message,immediate_reply)
                self.send_response(200); self.send_header('Content-Type','application/xml; charset=utf-8')
                self.send_header('Content-Length',str(len(response))); self.end_headers(); self.wfile.write(response)
            except Exception as e: self.send_error(400,str(e))
            return
        gateway_event=None
        if self.path=='/api/gateway/dispatch':
            try:
                gateway_payload=json.loads(raw.decode('utf-8'))
                requested_channel=str(gateway_payload.get('channel') or 'web')
                gateway_event=gateway.normalize(gateway_payload,requested_channel,
                    self.headers.get('X-User-Id') or str(gateway_payload.get('user_id') or 'web-user'))
                self.gateway_event=gateway_event.to_dict()
                self.path=gateway.workflow_path(gateway_event)
            except (ValueError,TypeError,json.JSONDecodeError) as e:
                return self.send_json(400,{'error':f'Gateway 请求无效：{e}'})
        if self.path=='/api/history-search':
            if gateway_event is None:
                return self.send_json(404,{'error':'请通过 Agent Gateway 提交检索任务。'})
            task_state=None; project=None
            try:
                req=json.loads(raw.decode('utf-8'))
                if not req.get('brief') or not req.get('brand'):
                    return self.send_json(400,{'error':'请同时上传项目任务书和品牌手册 Word 文件。'})
                surveys=req.get('surveys') or ([{'name':req.get('survey_name','survey.dxf'),'data':req.get('survey')}] if req.get('survey') else [])
                if not surveys:
                    return self.send_json(400,{'error':'历史案例搜索还需要至少一个测绘 DXF 文件，或包含 DXF 的文件夹。'})
                case_id=uuid.uuid4().hex[:12]
                case_dir=GENERATED_CASES/case_id
                case_dir.mkdir(parents=True,exist_ok=True)
                project=begin_project_memory_run(req,getattr(self,'gateway_event',None),case_id,'history_search')
                designer_id=str(getattr(self,'gateway_event',{}).get('designer_id') or '')
                input_names=['项目任务书.docx','品牌手册.docx']+[str(item.get('name') or 'survey.dxf') for item in surveys]
                task_state=TaskState(case_dir,case_id,'history_search',getattr(self,'gateway_event',None),
                    input_names,PROJECT_MEMORY.get_preferences(designer_id))
                task_state.update_progress({'percent':2,'title':'校验输入','message':'开始检查任务书和品牌手册','status':'in_progress'})
                task_state.update_progress({'percent':4,'title':'输入检查完成','message':'任务书和品牌手册已收到','status':'completed'})
                task_state.update_progress({'percent':6,'title':'解析测绘图','message':f'正在解析 {len(surveys)} 份 DXF 的图层、文字、尺寸和封闭区域候选…','status':'in_progress'})
                try:
                    cad_analysis=call_tool('read_survey_drawings',surveys=surveys,unit=req.get('survey_unit',''))
                except Exception as cad_error:
                    cad_analysis={'status':'unavailable','error':str(cad_error)[:1200],
                        'drawing_count':0,'drawings':[],
                        'area_policy':'未能完成 DXF 解析；请人工复核图纸。'}
                if project:
                    save_project_cad_analysis(project,cad_analysis)
                task_state.record_tool_result('测绘图解析',cad_analysis,
                    summary=f"解析 {len(surveys)} 份测绘 DXF，输出图层、标注和面积候选事实。")
                task_state.update_progress({'percent':10,'title':'测绘图解析完成','message':'测绘图结构信息已整理；候选面积仍需设计师确认。','status':'completed'})
                def extraction_progress(message,percent):
                    task_state.update_progress({'percent':percent,'title':message[:100],'message':message,'status':'completed' if any(x in message for x in ('已提取','已结构化','已整理','缺失项标记')) else 'in_progress'})
                brief,brand,labels=call_tool('extract_project_documents',brief_bytes=base64.b64decode(req['brief']),
                    brand_bytes=base64.b64decode(req['brand']),notes=req.get('notes',''),on_progress=extraction_progress,
                    task_state=task_state,include_case_labels=False)
                if project:
                    update_project_memories(project,self.gateway_event['designer_id'],brief,brand,labels)
                task_state.update_progress({'percent':40,'title':'检索历史案例','message':'按品牌、店型、面积及指定结构化类别匹配历史图纸','status':'in_progress'})
                candidate=call_tool('search_history_case',labels=labels,brief=brief,brand_manual=brand)
                ranking=history_case_ranking(labels,brief,brand)
                task_state.record_tool_result('历史案例评分排序',ranking,
                    summary=f"已对 {ranking.get('candidate_count',0)} 个可用案例计算总分与分项相似度，并按得分排序。")
                result=call_tool('package_history_case_exports',candidate=candidate,run_id=case_id,case_dir=case_dir) if candidate else None
                analysis_context=None
                if result:
                    task_state.record_tool_result('选中历史案例',{
                        'case_id':result.get('case_id'),'brand':result.get('brand'),'store_type':result.get('store_type'),
                        'area_m2':result.get('area_m2'),'match_score':result.get('match_score'),
                        'score_breakdown':candidate.get('_score_breakdown',{}),'match_reasons':result.get('match_reasons',[]),
                        'drawing_count':result.get('drawing_count')},
                        summary='已选出最高排序的可用历史案例，并保存分项匹配依据。')
                    task_state.record_tool_result('准备案例图纸文件',{
                        'dxf_archive':Path(str(result.get('dxf_url') or '')).name,
                        'drawings_pdf':Path(str(result.get('_drawing_pdf_path') or '')).name or None,
                        'drawing_pdf_error':result.get('drawing_pdf_error')},
                        status='completed' if result.get('_drawing_pdf_path') else 'partial',
                        summary='已打包候选案例 DXF，并尝试转换候选平面/立面图 PDF。')
                    task_state.update_progress({'percent':44,'title':'加载分析上下文','message':'正在将任务书、品牌手册、测绘解析和选中案例卡载入分析上下文…','status':'in_progress'})
                    analysis_context=call_tool('load_history_analysis_context',task_brief=brief,brand_manual=brand,
                        survey_analysis=cad_analysis,selected_case=candidate,match_score=result.get('match_score'),
                        match_reasons=result.get('match_reasons'),
                        designer_preferences=PROJECT_MEMORY.get_preferences(designer_id))
                    context_ref=task_state.record_tool_result('加载历史案例分析上下文',analysis_context,
                        summary='将当前项目需求、品牌条款、测绘事实和选中案例卡装入后续分析上下文。')
                    task_state.update_progress({'percent':50,'title':'分析案例可借鉴性','message':'分析上下文已保存，正在基于证据判断可借鉴做法、适配方式与限制…','status':'in_progress'})
                    analysis=analyze_history_case(analysis_context,designer_id,getattr(self,'gateway_event',None))
                    if not isinstance(analysis,dict):
                        analysis={'status':'analysis_unavailable','comparability':'无法判断','dimensions':[],
                            'borrowable_points':[],'limitations':[{'item':'分析流程没有返回结构化结果','impact':'无法形成可靠的案例借鉴建议','confirm_with':'设计师'}],
                            'conclusion':'案例图纸仍可供查看，但可借鉴性分析未完成。'}
                    analysis=call_tool('validate_history_case_analysis',report=analysis,context=analysis_context)
                    task_state.record_tool_result('校验历史案例分析结果',analysis.get('validation',{}),
                        summary='校验输出结构并剔除无法在已载入上下文中核对依据的借鉴点。')
                    task_state.record_tool_result('历史案例可借鉴性分析',analysis,
                        summary='基于已保存的上下文输出可借鉴点、适配条件和限制。')
                    result['case_analysis']=analysis
                    task_state.update_progress({'percent':72,'title':'生成分析与图纸 PDF','message':'正在将分析说明和历史案例图纸合并为最终 PDF…','status':'in_progress'})
                    try:
                        pdf_result=call_tool('generate_history_analysis_pdf',report=analysis,context=analysis_context,
                            output_path=case_dir/'history-match.pdf',drawings_pdf=result.get('_drawing_pdf_path'))
                        result['pdf_url']=f'/generated_cases/{case_id}/history-match.pdf'
                        result['pdf_page_count']=pdf_result.get('page_count')
                        result['pdf_size_bytes']=pdf_result.get('size_bytes')
                        result['pdf_includes_case_drawings']=pdf_result.get('includes_case_drawings',False)
                        task_state.record_tool_result('生成历史案例分析 PDF',pdf_result,
                            summary='已生成分析报告 PDF，并按可用情况附加历史案例平面/立面图纸。')
                        task_state.add_artifact('history-match.pdf','history_case_analysis_pdf')
                    except Exception as pdf_error:
                        result['pdf_error']=str(pdf_error)[:800]
                        fallback_pdf=Path(str(result.get('_drawing_pdf_path') or ''))
                        if fallback_pdf.is_file():
                            result['fallback_pdf_url']=f'/generated_cases/{case_id}/{fallback_pdf.name}'
                        task_state.record_tool_result('生成历史案例分析 PDF',{'status':'failed','error':str(pdf_error)[:800]},
                            status='failed',summary='分析报告 PDF 生成失败。')
                    result.pop('_drawing_pdf_path',None)
                    if result.get('drawing_pdf_error'):
                        result['pdf_error']=result.get('pdf_error') or result['drawing_pdf_error']
                    result['analysis_context_ref']=context_ref
                task_state.record_tool_result('历史案例检索',{
                    'case_labels':labels,'match':result,'case_analysis':(result or {}).get('case_analysis'),
                    'retrieval_profile':(candidate or {}).get('_retrieval_profile'),
                    'score_breakdown':(candidate or {}).get('_score_breakdown'),
                    'candidate_found':bool(candidate),'cad_analysis':cad_analysis,
                },summary='保存匹配案例、按类别计算的相似度及排序依据。')
                (case_dir/'history_search.json').write_text(json.dumps({
                    'brief':brief,'brand':brand,'case_labels':labels,'cad_analysis':cad_analysis,
                    'matched_case_id':(result or {}).get('case_id'),
                    'match_score':(result or {}).get('match_score'),
                    'case_analysis':(result or {}).get('case_analysis'),
                    'pdf_url':(result or {}).get('pdf_url'),
                    'pdf_error':(result or {}).get('pdf_error'),
                    'gateway_event':getattr(self,'gateway_event',None)
                },ensure_ascii=False,indent=2),encoding='utf-8')
                task_state.add_artifact('history_search.json','history_search_result')
                channel=str(getattr(self,'gateway_event',{}).get('channel') or 'web')
                if channel=='feishu' and result and result.get('pdf_url'):
                    task_state.update_progress({'percent':95,'title':'等待飞书交付','message':'案例分析 PDF 已生成，等待 Gateway 上传并发送附件。','status':'in_progress'})
                    task_state.finish('awaiting_delivery')
                else:
                    task_state.update_progress({'percent':100,'title':'历史案例结果已整理','message':'匹配信息、分析报告和可用图纸结果已经保存','status':'completed'})
                    task_state.finish('completed')
                if project: PROJECT_MEMORY.finish_run(project['run_id'],'completed')
                response={'case_id':case_id,'brief':brief,'brand':brand,
                    'case_labels':labels,'history_match':result,'cad_analysis':cad_analysis,
                    'gateway_event':getattr(self,'gateway_event',None),
                    'task_state_url':f'/api/tasks/{case_id}'}
                if project: response['project_id']=project['project_id']
                return self.send_json(200,response)
            except Exception as e:
                if task_state: task_state.finish('failed',e)
                if project: PROJECT_MEMORY.finish_run(project['run_id'],'failed')
                return self.send_json(400,{'error':str(e)})
        if self.path=='/api/history-match':
            try:
                req=json.loads(raw.decode('utf-8'))
                case_id=str(req.get('case_id') or '')
                if not re.fullmatch(r'[a-f0-9]{12}',case_id):
                    return self.send_json(400,{'error':'历史案例检索编号无效。'})
                case_dir=(GENERATED_CASES/case_id).resolve()
                if not case_dir.is_relative_to(GENERATED_CASES.resolve()) or not case_dir.is_dir():
                    return self.send_json(404,{'error':'找不到本次提取任务，无法执行历史案例检索。'})
                labels=req.get('case_labels')
                if not isinstance(labels,dict):
                    return self.send_json(400,{'error':'缺少品牌、店型和面积检索标签。'})
                stored=json.loads((case_dir/'history_search.json').read_text(encoding='utf-8')) if (case_dir/'history_search.json').is_file() else {}
                brief=stored.get('brief',{}); brand=stored.get('brand',{}); cad_analysis=stored.get('cad_analysis',{})
                candidate=call_tool('search_history_case',labels=labels,brief=brief,brand_manual=brand)
                result=call_tool('package_history_case_exports',candidate=candidate,run_id=case_id,case_dir=case_dir) if candidate else None
                if result:
                    analysis_context=call_tool('load_history_analysis_context',task_brief=brief,brand_manual=brand,
                        survey_analysis=cad_analysis,selected_case=candidate,match_score=result.get('match_score'),
                        match_reasons=result.get('match_reasons'))
                    analysis=analyze_history_case(analysis_context)
                    analysis=call_tool('validate_history_case_analysis',report=analysis,context=analysis_context)
                    result['case_analysis']=analysis
                    try:
                        pdf_result=call_tool('generate_history_analysis_pdf',report=analysis,context=analysis_context,
                            output_path=case_dir/'history-match.pdf',drawings_pdf=result.get('_drawing_pdf_path'))
                        result.update({'pdf_url':f'/generated_cases/{case_id}/history-match.pdf',
                            'pdf_page_count':pdf_result.get('page_count'),'pdf_size_bytes':pdf_result.get('size_bytes')})
                    except Exception as pdf_error:
                        result['pdf_error']=str(pdf_error)[:800]
                        fallback_pdf=Path(str(result.get('_drawing_pdf_path') or ''))
                        if fallback_pdf.is_file(): result['fallback_pdf_url']=f'/generated_cases/{case_id}/{fallback_pdf.name}'
                    result.pop('_drawing_pdf_path',None)
                return self.send_json(200,{'case_id':case_id,'history_match':result})
            except Exception as e:
                return self.send_json(400,{'error':str(e)})
        if self.path=='/api/store-drawing':
            try:
                store_id=self.headers.get('X-Store-Id','').strip()
                category=self.headers.get('X-Drawing-Type','').strip().lower()
                filename=Path(unquote(self.headers.get('X-File-Name','drawing.dxf'))).name
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',store_id): return self.send_json(400,{'error':'门店案例编号无效。'})
                if category not in ('plan','elevation'): return self.send_json(400,{'error':'图纸类型仅支持平面图或立面图。'})
                if not filename.lower().endswith('.dxf') or not raw: return self.send_json(415,{'error':'历史案例仅接收非空 DXF 平面图和立面图。'})
                records=read_store_metadata(); record=next((x for x in records if x.get('id')==store_id),None)
                if not record: return self.send_json(404,{'error':'请先保存案例的品牌、店型和面积标签。'})
                target=(HISTORY_CASES/store_id/category/filename).resolve()
                if not target.is_relative_to(HISTORY_CASES.resolve()): return self.send_json(400,{'error':'文件路径无效。'})
                target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(raw)
                drawing={'id':uuid.uuid4().hex[:16],'name':filename,'category':category,'size':len(raw),'url':f'/history_cases/{store_id}/{category}/{filename}'}
                drawings=[x for x in record.get('drawings',[]) if not (x.get('category')==category and x.get('name')==filename)]
                drawings.append(drawing); record['drawings']=drawings
                records=[record]+[x for x in records if x.get('id')!=store_id]
                write_store_metadata(records)
                return self.send_json(200,{'ok':True,'drawing':drawing,'case':record})
            except OSError as e: return self.send_json(500,{'error':f'DXF 保存失败：{e}'})
        if self.path=='/api/delete-store-drawing':
            try:
                req=json.loads(raw.decode('utf-8')); store_id=str(req.get('store_id','')); drawing_id=str(req.get('drawing_id',''))
                records=read_store_metadata(); record=next((x for x in records if x.get('id')==store_id),None)
                if not record: return self.send_json(404,{'error':'找不到门店案例。'})
                drawing=next((x for x in record.get('drawings',[]) if x.get('id')==drawing_id),None)
                if not drawing: return self.send_json(404,{'error':'找不到该图纸。'})
                file_path=(HISTORY_CASES/store_id/drawing['category']/drawing['name']).resolve()
                if file_path.is_relative_to(HISTORY_CASES.resolve()) and file_path.is_file(): file_path.unlink()
                record['drawings']=[x for x in record.get('drawings',[]) if x.get('id')!=drawing_id]
                write_store_metadata(records)
                return self.send_json(200,{'ok':True,'case':record})
            except Exception as e: return self.send_json(400,{'error':str(e)})
        if self.path=='/api/store-metadata':
            try:
                obj=json.loads(raw.decode('utf-8'))
                store_id=str(obj.get('id') or '').strip()
                brand=str(obj.get('brand') or '').strip()[:120]
                kind=str(obj.get('kind') or '').strip()
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',store_id):
                    return self.send_json(400,{'error':'门店案例编号无效。'})
                if not brand: return self.send_json(400,{'error':'品牌名称不能为空。'})
                if kind not in STORE_TYPES:
                    return self.send_json(400,{'error':f'门店类型必须为：{"、".join(STORE_TYPES)}。'})
                area_raw=obj.get('area_m2')
                area=None if area_raw in (None,'') else float(area_raw)
                if area is None or not math.isfinite(area) or area<=0 or area>1_000_000:
                    return self.send_json(400,{'error':'面积须为大于 0 且不超过 1,000,000 m² 的数字。'})
                old=next((x for x in read_store_metadata() if x.get('id')==store_id),{})
                record={'id':store_id,'brand':brand,'kind':kind,'area_m2':area,'origin':'user_uploaded','drawings':old.get('drawings',[])}
                retrieval_metadata=obj.get('retrieval_metadata')
                if isinstance(retrieval_metadata,dict):
                    for key in ('task_brief','brand_manual','task_metadata','brand_metadata'):
                        if isinstance(retrieval_metadata.get(key),dict): record[key]=retrieval_metadata[key]
                records=[x for x in read_store_metadata() if x.get('id')!=store_id]
                records.insert(0,record)
                write_store_metadata(records)
                return self.send_json(200,{'ok':True,'case':record})
            except (ValueError,TypeError,json.JSONDecodeError) as e:
                return self.send_json(400,{'error':f'门店元数据格式无效：{e}'})
            except OSError as e:
                return self.send_json(500,{'error':f'门店元数据保存失败：{e}'})
        if self.path=='/api/config':
            try:
                obj=json.loads(raw)
                if obj.get('api_key'): return self.send_json(400,{'error':'API Key 仅从项目根目录 .env 读取，网页不接受或保存 API Key。'})
                model=(obj.get('model') or LLM['model']).strip()
                if model not in SUPPORTED_MODELS: return self.send_json(400,{'error':'不支持的模型名称。'})
                LLM['model']=model
                return self.send_json(200,{'configured':bool(LLM['api_key']),'base_url':LLM['base_url'],'model':LLM['model']})
            except Exception as e: return self.send_json(400,{'error':str(e)})
        elif self.path=='/api/generate-drawings':
            try:
                payload=json.loads(raw.decode('utf-8'))
                result=generate_survey_outputs(payload, ROOT/'generated_drawings')
                return self.send_json(200,result)
            except Exception as e:
                return self.send_json(400,{'error':str(e)})
        elif self.path=='/api/test':
            try:
                llm_chat('你是连通性检查助手。只返回 JSON：{"ok":true,"message":"连接成功"}', '返回连接检查结果。')
                return self.send_json(200,{'ok':True,'message':'模型连接成功'})
            except Exception as e: return self.send_json(400,{'ok':False,'error':str(e)})
        if self.path=='/api/run-stream':
            if gateway_event is None:
                return self.send_json(404,{'error':'请通过 Agent Gateway 提交任务。'})
            # The stream has no known Content-Length; close it after the terminal event
            # so fetch readers can reliably observe completion on this HTTP/1.0 server.
            self.close_connection=True
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream; charset=utf-8')
            self.send_header('Cache-Control','no-cache, no-transform')
            self.send_header('Connection','close')
            self.send_header('X-Accel-Buffering','no')
            self.end_headers()
            def emit(event):
                self.wfile.write(('data: '+json.dumps(event,ensure_ascii=False)+'\n\n').encode('utf-8'))
                self.wfile.flush()
            progress_step=0
            task_state=None
            case_id=None
            project=None
            def emit_progress(message, percent, category=None, title=None):
                nonlocal progress_step
                progress_step+=1
                if category is None:
                    analysis_words=('读取','提取','结构化','核对','匹配','识别','分类','校验','分析')
                    category='思考' if any(word in message for word in analysis_words) else '行动'
                if title is None:
                    clean=message.replace('…','').strip()
                    scheme=re.match(r'^(方案[12])[:：]\s*',clean)
                    scheme_label={'方案1':'方案一','方案2':'方案二'}.get(scheme.group(1),'') if scheme else ''
                    if scheme: clean=clean[scheme.end():]
                    title=clean.split('：',1)[0].split('，',1)[0][:30] or '处理中'
                    if scheme_label: title=f'{scheme_label} · {title}'
                # Preserve the original SSE progress display and expose a
                # lightweight state for channel adapters such as Feishu.
                progress_status='in_progress'
                if not any(word in message for word in ('正在','开始')) and any(
                    word in message for word in ('已完成','已生成','已整理','已结构化','已校验','已识别','通过','已接收')
                ):
                    progress_status='completed'
                event={'type':'progress','step':progress_step,'category':category,'title':title,
                      'message':message,'percent':percent,'status':progress_status}
                if task_state:
                    task_state.update_progress(event)
                    event['task_id']=case_id
                emit(event)
            try:
                req=json.loads(raw.decode('utf-8'))
                if not req.get('brief') or not req.get('brand'):
                    raise ValueError('请同时上传项目任务书和品牌手册 Word 文件。')
                surveys=req.get('surveys') or ([{'name':req.get('survey_name','survey.dxf'),'data':req.get('survey')}] if req.get('survey') else [])
                if not surveys:
                    raise ValueError('请上传至少一个场地 DXF 文件，或选择包含 DXF 的文件夹。')
                case_id=uuid.uuid4().hex[:12]
                case_dir=GENERATED_CASES/case_id
                case_dir.mkdir(parents=True,exist_ok=True)
                project=begin_project_memory_run(req,getattr(self,'gateway_event',None),case_id,'deepening')
                designer_id=str(getattr(self,'gateway_event',{}).get('designer_id') or '')
                task_state=TaskState(case_dir,case_id,'deepening',getattr(self,'gateway_event',None),
                    ['项目任务书.docx','品牌手册.docx']+[str(item.get('name') or 'survey.dxf') for item in surveys],
                    PROJECT_MEMORY.get_preferences(designer_id))
                emit_progress('已接收任务书、品牌手册与场地文件，正在校验文件类型和内容…',2,'行动','接收与校验输入')
                emit_progress(f'输入校验通过：任务书、品牌手册及 {len(surveys)} 份 DXF。',4,'行动','输入检查完成')
                brief,brand,case_labels=call_tool('extract_project_documents',brief_bytes=base64.b64decode(req['brief']),
                    brand_bytes=base64.b64decode(req['brand']),notes=req.get('notes',''),on_progress=emit_progress,task_state=task_state)
                if project:
                    update_project_memories(project,self.gateway_event['designer_id'],brief,brand,case_labels)
                    try:
                        cad_analysis=call_tool('read_survey_drawings',surveys=surveys,unit=req.get('survey_unit',''))
                    except Exception as cad_error:
                        cad_analysis={'status':'unavailable','error':str(cad_error)[:1200],
                            'drawings':[],'area_policy':'未能完成 DXF 解析；请人工复核图纸。'}
                    save_project_cad_analysis(project,cad_analysis)
                emit_progress('正在合并任务书与品牌规范的提取结果，形成检索条件…',35,'思考','整理检索条件')
                ranked=match(brief,brand)
                emit_progress(f'场地资料匹配完成：已比较 {len(read_jsons())} 条资料，正在按匹配度排序…',38,'思考','匹配场地资料')
                task_state.record_tool_result('场地资料匹配',{
                    'case_labels':case_labels,
                    'ranked':[{'score':score,'site':site} for score,site in ranked],
                },summary=f'完成 {len(read_jsons())} 条场地资料的匹配排序。')
                result={'case_id':case_id,'brief':brief,'brand':brand,'case_labels':case_labels,
                    'ranked':[{'score':score,'site':site} for score,site in ranked],
                    'gateway_event':getattr(self,'gateway_event',None)}
                (case_dir/'search_context.json').write_text(json.dumps({
                    'case_id':case_id,'brief':brief.get('structured',brief),'brand':brand.get('structured',brand),
                    'case_labels':case_labels,'history_lookup_independent':True,
                    'gateway_event':getattr(self,'gateway_event',None)
                },ensure_ascii=False,indent=2),encoding='utf-8')
                emit({'type':'extracted','case_id':case_id,'brief':brief,'brand':brand,'case_labels':case_labels,
                      'ranked':result['ranked']})
                emit_progress('资料提取完成，正在生成 DXF 和 PDF…',40,'行动','开始深化图纸生成')
                generated=call_tool('deepen_store_drawings',surveys=surveys,brief=brief,brand=brand,
                    notes=req.get('notes',''),case_dir=case_dir,unit=req.get('survey_unit','mm'),
                    clear_height_mm=req.get('clear_height_mm'),on_progress=emit_progress)
                task_state.update_drawing_facts(surveys,generated)
                if project:
                    update_project_memories(project,self.gateway_event['designer_id'],brief,brand,case_labels,
                        generated,surveys,include_documents=False)
                result['deepening']=generated
                if project: result['project_id']=project['project_id']
                for scheme in result['deepening'].get('schemes',[]):
                    scheme['pdf_url']=f'/generated_cases/{case_id}/{scheme["pdf"]}'
                result['deepening']['pdf_url']=result['deepening']['schemes'][0]['pdf_url'] if result['deepening'].get('schemes') else f'/generated_cases/{case_id}/{generated["pdf"]}'
                result['deepening']['dxf_url']=f'/generated_cases/{case_id}/dxf-bundle.zip'
                result['deepening']['plan_url']=f'/generated_cases/{case_id}/{generated["plan_dxf"]}'
                task_state.record_tool_result('深化图纸生成',generated,
                    summary=f"生成 {len(generated.get('drawing_results',[]))} 组图纸，面积约 {generated.get('area_m2', '待确认')} m²。")
                for key in ('pdf_url','dxf_url','plan_url'):
                    if result['deepening'].get(key): task_state.add_artifact(result['deepening'][key],key)
                task_state.add_artifact('saved.json','case_metadata')
                task_state.update_progress({'percent':100,'title':'成果已整理','message':'平面、立面、材料表 DXF/PDF 和待确认项已归档','status':'completed'})
                task_state.finish('completed')
                if project: PROJECT_MEMORY.finish_run(project['run_id'],'completed')
                result['task_state_url']=f'/api/tasks/{case_id}'
                (case_dir/'saved.json').write_text(json.dumps({'case_id':case_id,'project_id':(project or {}).get('project_id'),'name':generated['project'],'area_m2':generated['area_m2'],'created_at':__import__('datetime').datetime.now().isoformat(timespec='seconds'),'status':'draft','pdf_url':result['deepening']['pdf_url'],'schemes':result['deepening'].get('schemes',[]),'dxf_url':result['deepening']['dxf_url'],'plan_url':result['deepening']['plan_url'],'missing':generated['missing'],'brief':brief.get('structured',brief),'brand':brand.get('structured',brand),'case_labels':case_labels,'gateway_event':getattr(self,'gateway_event',None),'task_state_url':f'/api/tasks/{case_id}'},ensure_ascii=False,indent=2),encoding='utf-8')
                emit({'type':'complete','result':result,'task_id':case_id,'task_state_url':f'/api/tasks/{case_id}',
                      'step':progress_step+1,'percent':100,'message':'DXF 和方案 PDF 已生成。','title':'图纸生成完成','category':'行动'})
            except Exception as e:
                if task_state:
                    task_state.finish('failed',e)
                if project: PROJECT_MEMORY.finish_run(project['run_id'],'failed')
                try: emit({'type':'error','task_id':case_id,'task_state_url':f'/api/tasks/{case_id}' if case_id else None,'step':progress_step+1,'message':str(e),'percent':None,'title':'处理失败','category':'行动'})
                except (BrokenPipeError,ConnectionResetError): pass
            return
        if self.path=='/api/run':
            try:
                req=json.loads(raw); brief,brand,case_labels=extract_with_llm(base64.b64decode(req['brief']),base64.b64decode(req['brand']),req.get('notes','')); ranked=match(brief,brand)
                result={'brief':brief,'brand':brand,'case_labels':case_labels,'ranked':[{'score':s,'site':x} for s,x in ranked]}
                surveys=req.get('surveys') or ([{'name':req.get('survey_name','survey.dxf'),'data':req.get('survey')}] if req.get('survey') else [])
                if surveys:
                    case_id=uuid.uuid4().hex[:12]
                    case_dir=GENERATED_CASES/case_id
                    generated=generate_drawing_bundle(surveys, brief, brand, req.get('notes',''), case_dir, req.get('survey_unit','mm'), req.get('clear_height_mm'))
                    result['deepening']=generated
                    for scheme in result['deepening'].get('schemes',[]):
                        scheme['pdf_url']=f'/generated_cases/{case_id}/{scheme["pdf"]}'
                    result['deepening']['pdf_url']=result['deepening']['schemes'][0]['pdf_url'] if result['deepening'].get('schemes') else f'/generated_cases/{case_id}/{generated["pdf"]}'
                    result['deepening']['dxf_url']=f'/generated_cases/{case_id}/dxf-bundle.zip'
                    result['deepening']['plan_url']=f'/generated_cases/{case_id}/{generated["plan_dxf"]}'
                    (case_dir/'saved.json').write_text(json.dumps({'case_id':case_id,'name':generated['project'],'area_m2':generated['area_m2'],'created_at':__import__('datetime').datetime.now().isoformat(timespec='seconds'),'status':'draft','pdf_url':result['deepening']['pdf_url'],'schemes':result['deepening'].get('schemes',[]),'dxf_url':result['deepening']['dxf_url'],'plan_url':result['deepening']['plan_url'],'missing':generated['missing'],'brief':brief.get('structured',brief),'brand':brand.get('structured',brand),'case_labels':case_labels,'gateway_event':getattr(self,'gateway_event',None)},ensure_ascii=False,indent=2),encoding='utf-8')
                return self.send_json(200,result)
            except Exception as e: return self.send_json(400,{'error':str(e)})
        elif self.path=='/api/save-case':
            try:
                req=json.loads(raw); case_id=str(req.get('case_id',''))
                if not re.fullmatch(r'[a-f0-9]{12}',case_id): return self.send_json(400,{'error':'案例编号无效。'})
                meta_path=GENERATED_CASES/case_id/'saved.json'
                if not meta_path.exists(): return self.send_json(404,{'error':'找不到此生成案例。'})
                meta=json.loads(meta_path.read_text(encoding='utf-8'))
                meta['name']=(req.get('name') or meta['name']).strip()[:100]
                archived=archive_generated_case(case_id,meta)
                meta_path.write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
                return self.send_json(200,{'ok':True,'case':archived})
            except Exception as e: return self.send_json(400,{'error':str(e)})
        elif self.path=='/api/report':
            r=json.loads(raw); text=r.get('report_text','').strip()
            if not text: return self.send_json(400,{'error':'报告内容为空。'})
            para=text.splitlines()
            title='门店空间方案需求与场地匹配报告'
            b=docx_bytes(title,para); self.send_response(200); self.send_header('Content-Type','application/vnd.openxmlformats-officedocument.wordprocessingml.document'); self.send_header('Content-Disposition',"attachment; filename*=UTF-8''report.docx"); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        else: self.send_error(404)
    def log_message(self,*a): pass

register_project_tools({
    'brief_and_brand': extract_with_llm,
    'survey_dxf': analyze_uploaded_surveys,
    'history_search': closest_history_case,
    'history_exports': prepare_history_match_exports,
    'deepening': generate_drawing_bundle,
    'history_context': load_history_analysis_context,
    'history_validation': validate_history_case_analysis,
    'history_pdf': generate_history_analysis_pdf,
})

if __name__=='__main__':
    port=int(os.environ.get('PORT','8776'))
    gateway.start_feishu_websocket()
    print(f'Open http://127.0.0.1:{port}')
    ThreadingHTTPServer(('127.0.0.1',port),Handler).serve_forever()
