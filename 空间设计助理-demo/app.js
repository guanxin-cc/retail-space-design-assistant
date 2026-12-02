const $=s=>document.querySelector(s);let files={brief:null,brand:null,survey:[]},state=null,selected=0;
function toast(s){let t=$('#toast');t.textContent=s;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),3000)}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}

async function loadConfig(){try{let r=await fetch('/api/config'),c=await r.json();$('#keyStatus').textContent=c.configured?'后端 API 已就绪':'后端未读取到 .env 中的 API Key';$('#keyStatus').dataset.state=c.configured?'ready':'missing';if($('#searchKeyStatus')){$('#searchKeyStatus').textContent=c.configured?'后端 API 已就绪':'后端未读取到 .env 中的 API Key';$('#searchKeyStatus').dataset.state=c.configured?'ready':'missing'}if(c.model){$('#modelSelect').value=c.model;if($('#searchModelSelect'))$('#searchModelSelect').value=c.model}}catch{$('#keyStatus').textContent='无法连接本地后端';if($('#searchKeyStatus'))$('#searchKeyStatus').textContent='无法连接本地后端'}}
window.saveModelSelection=async function saveModelSelection(select){const other=select.id==='modelSelect'?'#searchModelSelect':'#modelSelect';if($(other))$(other).value=select.value;try{const r=await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:select.value})}),d=await r.json();if(!r.ok)throw Error(d.error||'模型切换失败');toast(`已切换模型：${d.model}`)}catch(e){toast(e.message)}}
$('#modelSelect').addEventListener('change',e=>saveModelSelection(e.currentTarget));
function bindDrop(id,key){let el=$(id),input=el.querySelector('input');input.onchange=()=>setFile(input.files[0],key);el.addEventListener('dragover',e=>{e.preventDefault();el.classList.add('over')});el.addEventListener('dragleave',()=>el.classList.remove('over'));el.addEventListener('drop',e=>{e.preventDefault();el.classList.remove('over');if(e.dataTransfer.files[0])setFile(e.dataTransfer.files[0],key)})}
function setFile(f,k){if(!f)return;if(!f.name.toLowerCase().endsWith('.docx'))return toast('请选择 .docx Word 文件');files[k]=f;$('#'+(k==='brief'?'briefName':'brandName')).textContent=f.name}
bindDrop('#dropBrief','brief');bindDrop('#dropBrand','brand');
const dwgInput=$('#dwgFile'),dwgFolderInput=$('#dwgFolderInput'),dwgDrop=$('#dropDwg');
function selectDxfFiles(fileList){
  const picked=[...fileList].filter(f=>f.name.toLowerCase().endsWith('.dxf'));
  if(!picked.length)return toast('所选内容中没有 DXF 文件；DWG 请先转换为 DXF。');
  const unique=new Map(picked.map(f=>[f.webkitRelativePath||f.name,f]));
  files.survey=[...unique.values()];
  const first=files.survey[0];
  $('#dwgName').textContent=files.survey.length===1?first.name:`已选择 ${files.survey.length} 个 DXF 文件`;
  let fileListBox=$('#dwgFileList');
  if(fileListBox){fileListBox.hidden=false;fileListBox.textContent=files.survey.map(f=>f.webkitRelativePath||f.name).join('\n')}
  $('#dwgPreview').hidden=false;
  const snapshot=$('#dwgSnapshot'),notice=$('#cadNotice');
  const baseName=first.name.replace(/\.[^.]+$/,'');
  const isSample=baseName==='01-\u53e5\u5bb9\u5e97\u5e73\u9762\u7cfb\u7edf\u56fe';
  if(isSample&&files.survey.length===1){
    snapshot.src='/cad/converted/siteplan-preview.png';
    snapshot.hidden=false;
    notice.hidden=true;
    $('#dwgMeta').textContent='\u56fe\u7eb8\u56fe\u7247\u9884\u89c8';
  }else{
    snapshot.hidden=true;
    snapshot.removeAttribute('src');
    notice.hidden=false;
    $('#dwgMeta').textContent=`${files.survey.length} 个 DXF 文件已加入输入`;
  }
}
dwgInput.onchange=()=>selectDxfFiles(dwgInput.files);
dwgFolderInput.onchange=()=>selectDxfFiles(dwgFolderInput.files);
$('#chooseDxf').onclick=()=>dwgInput.click();
$('#chooseDxfFolder').onclick=()=>dwgFolderInput.click();
dwgDrop.addEventListener('dragover',e=>{e.preventDefault();dwgDrop.classList.add('over')});
dwgDrop.addEventListener('dragleave',()=>dwgDrop.classList.remove('over'));
dwgDrop.addEventListener('drop',e=>{e.preventDefault();dwgDrop.classList.remove('over');selectDxfFiles(e.dataTransfer.files)});
$('#replaceDwg').onclick=()=>dwgInput.click();
function b64(f){return new Promise((res,rej)=>{let r=new FileReader();r.onload=()=>res(r.result.split(',')[1]);r.onerror=rej;r.readAsDataURL(f)})}
window.getDesignerUserId=window.getDesignerUserId||function(){
  let id=localStorage.getItem('spaceDesignDesignerId');
  if(!id){id='web_'+(crypto.randomUUID?crypto.randomUUID():`${Date.now()}_${Math.random().toString(36).slice(2)}`);localStorage.setItem('spaceDesignDesignerId',id)}
  return id;
};
function setIdentityStatus(message,state='info'){
  const node=$('#identityStatus');
  if(!node)return;
  node.textContent=message;
  node.dataset.state=state;
}
async function identityRequest(path,payload){
  const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({channel:'web',user_id:window.getDesignerUserId(),...payload})});
  const data=await response.json();
  if(!response.ok)throw Error(data.error||'账号操作失败');
  return data;
}
function renderDesignerProjects(projects,activeProjectId){
  const list=$('#designerProjectList');
  if(!list)return;
  list.replaceChildren();
  if(!projects.length){
    const empty=document.createElement('small');
    empty.textContent='当前账号还没有项目档案。首次提交完整任务书、品牌手册和测绘 DXF 后会自动建立项目。';
    list.append(empty);
    return;
  }
  for(const project of projects){
    const row=document.createElement('article');
    row.className='identity-project';
    const title=document.createElement('strong');
    title.textContent=project.project_name||project.brand||project.project_id;
    const meta=document.createElement('span');
    const area=project.target_area_m2!=null?`${project.target_area_m2} m²`:'面积待补';
    meta.textContent=[project.store_type||'店型待补',area,project.active?'当前项目':''].filter(Boolean).join(' · ');
    const select=document.createElement('button');
    select.type='button';
    select.textContent=project.active?'当前使用中':'切换到此项目';
    select.disabled=Boolean(project.active);
    select.onclick=async()=>{
      try{
        await identityRequest('/api/projects/active',{project_id:project.project_id});
        localStorage.setItem('spaceDesignActiveProjectId',project.project_id);
        setIdentityStatus(`已切换到项目 ${project.project_id}。后续工作流会读取该项目记忆。`,'success');
        await loadDesignerProjects();
      }catch(error){setIdentityStatus(`项目切换失败：${error.message}`,'error')}
    };
    const memoryButton=document.createElement('button');
    memoryButton.type='button';
    memoryButton.textContent='查看项目记忆';
    const memory=document.createElement('pre');
    memory.className='identity-memory';
    memory.hidden=true;
    memoryButton.onclick=async()=>{
      if(!memory.hidden){memory.hidden=true;memoryButton.textContent='查看项目记忆';return}
      memoryButton.disabled=true;
      try{
        const userId=encodeURIComponent(window.getDesignerUserId());
        const response=await fetch(`/api/projects/${encodeURIComponent(project.project_id)}?channel=web&user_id=${userId}`);
        const data=await response.json();
        if(!response.ok)throw Error(data.error||'项目记忆读取失败');
        const memories=(data.memories||[]).map(item=>({
          type:item.memory_type,version:item.version,status:item.status,payload:item.payload
        }));
        memory.textContent=JSON.stringify({project:data.project,files:data.files,runs:data.runs,memories},null,2).slice(0,16000);
        memory.hidden=false;memoryButton.textContent='收起项目记忆';
      }catch(error){setIdentityStatus(`项目记忆读取失败：${error.message}`,'error')}
      finally{memoryButton.disabled=false}
    };
    row.append(title,meta,select,memoryButton,memory);
    list.append(row);
  }
}
async function loadDesignerProjects(){
  try{
    const userId=encodeURIComponent(window.getDesignerUserId());
    const response=await fetch(`/api/projects?channel=web&user_id=${userId}`);
    const data=await response.json();
    if(!response.ok)throw Error(data.error||'无法读取项目档案');
    if(data.active_project_id)localStorage.setItem('spaceDesignActiveProjectId',data.active_project_id);
    else localStorage.removeItem('spaceDesignActiveProjectId');
    renderDesignerProjects(data.projects||[],data.active_project_id||'');
    setIdentityStatus(`当前网页身份已关联设计师账号 ${data.designer_id}。`,'success');
  }catch(error){setIdentityStatus(`项目档案读取失败：${error.message}`,'error')}
}
$('#makeIdentityCode')?.addEventListener('click',async()=>{
  const button=$('#makeIdentityCode');
  button.disabled=true;
  try{
    const data=await identityRequest('/api/identity/pair-code',{});
    const code=$('#identityCode');
    code.textContent=data.code;
    code.hidden=false;
    setIdentityStatus('绑定码已生成。请在飞书或企业微信中发送“绑定码 '+data.code+'”。绑定码 10 分钟有效。','success');
  }catch(error){setIdentityStatus(`生成绑定码失败：${error.message}`,'error')}
  finally{button.disabled=false}
});
$('#bindIdentityCode')?.addEventListener('click',async()=>{
  const input=$('#identityCodeInput');
  const code=input.value.trim();
  if(!code){setIdentityStatus('请先输入飞书或企业微信生成的绑定码。','error');return}
  const button=$('#bindIdentityCode');
  button.disabled=true;
  try{
    const data=await identityRequest('/api/identity/bind',{code});
    input.value='';
    setIdentityStatus(`绑定成功。当前网页身份已关联设计师账号 ${data.designer_id}。`,'success');
    await loadDesignerProjects();
  }catch(error){setIdentityStatus(`绑定失败：${error.message}`,'error')}
  finally{button.disabled=false}
});
function preferenceValue(value){
  if(Array.isArray(value))return value.filter(Boolean).join('、');
  return typeof value==='string'?value:'';
}
async function loadDesignerPreferences(){
  const userId=encodeURIComponent(window.getDesignerUserId());
  const response=await fetch(`/api/designer/preferences?channel=web&user_id=${userId}`);
  const data=await response.json();
  if(!response.ok)throw Error(data.error||'无法读取主创偏好');
  const preferences=data.preferences||{};
  if($('#preferenceFocus'))$('#preferenceFocus').value=preferenceValue(preferences.focus_dimensions);
  if($('#preferenceExpression'))$('#preferenceExpression').value=preferenceValue(preferences.presentation_style);
  if($('#preferenceRevisions'))$('#preferenceRevisions').value=preferenceValue(preferences.common_revision_notes);
}
$('#saveDesignerPreferences')?.addEventListener('click',async()=>{
  const button=$('#saveDesignerPreferences');
  const preferences={
    focus_dimensions:$('#preferenceFocus')?.value.trim()||'',
    presentation_style:$('#preferenceExpression')?.value.trim()||'',
    common_revision_notes:$('#preferenceRevisions')?.value.trim()||'',
  };
  button.disabled=true;
  try{
    await identityRequest('/api/designer/preferences',{preferences});
    setIdentityStatus('主创偏好已保存。之后新建的对话和图纸任务会载入这版偏好。','success');
  }catch(error){setIdentityStatus(`主创偏好保存失败：${error.message}`,'error')}
  finally{button.disabled=false}
});
$('.identity-menu')?.addEventListener('toggle',event=>{
  if(!event.currentTarget.open)return;
  loadDesignerPreferences().catch(error=>setIdentityStatus(`主创偏好读取失败：${error.message}`,'error'));
});
$('#loadDesignerProjects')?.addEventListener('click',loadDesignerProjects);
$('#newProjectMemory')?.addEventListener('click',async()=>{
  const button=$('#newProjectMemory');
  button.disabled=true;
  try{
    await identityRequest('/api/projects/active',{project_id:''});
    localStorage.removeItem('spaceDesignActiveProjectId');
    setIdentityStatus('已开始新项目会话。提交完整任务书、品牌手册和测绘 DXF 并启动工作流后，会建立独立项目档案。','success');
    await loadDesignerProjects();
  }catch(error){setIdentityStatus(`新建项目失败：${error.message}`,'error')}
  finally{button.disabled=false}
});
function setRunStatus(message,state='info'){const node=$('#runStatus');if(node){node.textContent=message;node.dataset.state=state}}
function setRunProgress(message,percent,state='info'){
  const panel=$('#runProgress'),fill=$('#runProgressFill'),value=$('#runProgressValue'),track=panel?.querySelector('[role="progressbar"]');
  if(panel)panel.hidden=false;
  if(message)setRunStatus(message,state);
  if(panel)panel.dataset.state=state;
  if(fill)fill.style.width=`${Math.max(0,Math.min(100,Number(percent)||0))}%`;
  if(value)value.textContent=`${Math.max(0,Math.min(100,Math.round(Number(percent)||0)))}%`;
  if(track)track.setAttribute('aria-valuenow',String(Math.max(0,Math.min(100,Math.round(Number(percent)||0)))));
}
function setupRunActivity(){
  let panel=$('#runActivity');if(panel)return panel;
  const style=document.createElement('style');style.textContent=`.run-activity{display:grid;gap:9px;margin-top:10px;padding:12px;border:1px solid #e0e5dd;border-radius:11px;background:#fbfcf9}.run-activity[hidden]{display:none}.run-activity-head{display:flex;justify-content:space-between;align-items:center;color:#43554b;font:600 11px 'Noto Serif SC'}.run-activity-head span{color:#849087;font:9px 'DM Mono'}.run-activity-list{display:grid;gap:7px;max-height:390px;overflow:auto;padding:1px 5px 1px 0}.run-step{position:relative;padding:9px 11px 10px 13px;border:1px solid #e8ece5;border-left:3px solid #d6ddd4;border-radius:8px;background:white}.run-step[data-state=active]{border-left-color:#4f83d9;background:#f8fbff}.run-step[data-state=error]{border-left-color:#c46e4e;background:#fff9f5}.run-step-head{display:flex;align-items:center;gap:8px;margin-bottom:6px}.run-step-number{min-width:54px;padding:4px 7px;border:1px solid #e3e7e0;border-radius:14px;color:#879189;text-align:center;font:8px 'DM Mono'}.run-step-category{color:#40564a;font:600 10px 'Noto Serif SC'}.run-step[data-category=思考] .run-step-category{color:#a27434}.run-step-title{color:#3b4841;font:600 10px 'Noto Serif SC'}.run-step-state{margin-left:auto;color:#879189;font:8px 'Noto Serif SC'}.run-step-message{color:#647169;font:10px/1.65 'Noto Serif SC';overflow-wrap:anywhere}.run-step[data-state=error] .run-step-message{color:#a64f38}`;document.head.appendChild(style);
  panel=document.createElement('section');panel.id='runActivity';panel.className='run-activity';panel.hidden=true;panel.setAttribute('aria-live','polite');panel.innerHTML='<div class="run-activity-head"><strong>生成过程</strong><span id="runActivityCount">0 个步骤</span></div><div class="run-activity-list" id="runActivityList"></div>';
  $('#runProgress')?.after(panel);return panel;
}
function resetRunActivity(){const panel=setupRunActivity(),list=$('#runActivityList');list.replaceChildren();panel.hidden=false;$('#runActivityCount').textContent='处理中';}
function appendRunStep(event,stateOverride=null){
  const panel=setupRunActivity(),list=$('#runActivityList');panel.hidden=false;
  const previous=list.lastElementChild;if(previous&&previous.dataset.state==='active'){previous.dataset.state='done';const badge=previous.querySelector('.run-step-state');if(badge)badge.textContent='已完成'}
  const state=stateOverride||(event.type==='error'?'error':'active'),row=document.createElement('article');row.className='run-step';row.dataset.state=state;row.dataset.category=event.category||'行动';
  const head=document.createElement('div');head.className='run-step-head';
  const number=document.createElement('span');number.className='run-step-number';number.textContent=`STEP ${String(event.step||list.children.length+1).padStart(2,'0')}`;
  const category=document.createElement('span');category.className='run-step-category';category.textContent=event.category||'行动';
  const title=document.createElement('strong');title.className='run-step-title';title.textContent=event.title||'执行中';
  const badge=document.createElement('span');badge.className='run-step-state';badge.textContent=state==='done'?'已完成':state==='error'?'未完成':'进行中';
  head.append(number,category,title,badge);const detail=document.createElement('div');detail.className='run-step-message';detail.textContent=event.message||'';row.append(head,detail);list.append(row);
  $('#runActivityCount').textContent=`${list.children.length} 个步骤`;
  if(state==='done'||state==='error'){for(const item of list.children){if(item!==row&&item.dataset.state==='active'){item.dataset.state='done';item.querySelector('.run-step-state').textContent='已完成'}}}
  list.scrollTop=list.scrollHeight;
}
async function runWithProgress(payload,onExtracted){
  const response=await fetch('/api/gateway/dispatch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  if(!response.ok){let body='';try{body=(await response.json()).error||''}catch{}throw Error(body||`服务返回 HTTP ${response.status}`)}
  if(!response.body?.getReader)throw Error('当前浏览器不支持实时进度读取，请更新浏览器后重试。');
  const reader=response.body.getReader(),decoder=new TextDecoder('utf-8');let buffer='',result=null;
  const handleFrame=frame=>{
    const data=frame.split(/\r?\n/).filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trim()).join('\n');
    if(!data)return;const event=JSON.parse(data);
    if(event.type==='progress'){setRunProgress(event.message,event.percent??0);if(event.step)appendRunStep(event)}
    else if(event.type==='extracted'){if(onExtracted)onExtracted(event)}
    else if(event.type==='error'){appendRunStep(event,'error');setRunProgress(event.message,Number.parseInt($('#runProgressValue')?.textContent)||0,'error');throw Error(event.message||'处理失败')}
    else if(event.type==='complete'){result=event.result;appendRunStep(event,'done');setRunProgress(event.message||'处理完成。',100,'success')}
  };
  while(true){
    const {value,done}=await reader.read();buffer+=decoder.decode(value||new Uint8Array(),{stream:!done});
    const frames=buffer.split(/\r?\n\r?\n/);buffer=frames.pop()||'';frames.forEach(handleFrame);
    if(done)break;
  }
  if(buffer.trim())handleFrame(buffer);
  if(!result)throw Error('进度连接已结束，但服务器没有返回最终结果。');
  return result;
}
$('#runBtn').onclick=async()=>{
  const b=$('#runBtn');
  try{
    setRunStatus('正在检查模型连接与已上传资料…');
    const conf=await fetch('/api/config').then(r=>r.json()).catch(()=>({configured:false}));
    if(!conf.configured){setRunStatus('后端未读取到项目根目录 .env 中的 DeepSeek API Key。','error');return toast('后端 API Key 未配置，请检查 .env 文件')}
    if(!files.brief||!files.brand){setRunStatus('请先添加项目任务书和品牌手册 Word 文件。','error');return toast('请先分别添加任务书和品牌手册')}
    if(!files.survey.length){setRunStatus('请先上传至少一个场地 DXF 文件，或选择包含 DXF 的文件夹。','error');return toast('请先上传场地 DXF 图纸')}
    b.disabled=true;b.innerHTML='正在处理 <b>…</b>';
    state=null;$('#deepeningPanel').classList.remove('show');
    resetRunActivity();
    setRunProgress(`已选择 ${files.survey.length} 张 DXF，正在读取文件并准备发送…`,2);
    appendRunStep({step:'准备',category:'行动',title:'读取上传文件',message:'正在读取任务书、品牌手册和场地 DXF，并准备发送到本地服务。'});
    await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:$('#modelSelect').value})});
    const payload={workflow:'deepening',channel:'web',user_id:window.getDesignerUserId(),project_id:localStorage.getItem('spaceDesignActiveProjectId')||'',brief:await b64(files.brief),brand:await b64(files.brand),brief_name:files.brief.name,brand_name:files.brand.name,surveys:await Promise.all(files.survey.map(async f=>({name:f.webkitRelativePath||f.name,data:await b64(f)}))),survey_unit:$('#surveyUnit').value,clear_height_mm:$('#clearHeight')?.value||null,notes:$('#notes').value};
    appendRunStep({step:'准备完成',category:'行动',title:'文件读取完成',message:`已读取任务书、品牌手册和 ${files.survey.length} 份 DXF，正在建立实时处理连接。`},'done');
    setRunProgress('资料已读取，正在连接模型并启动深化流程…',4);
    const onExtracted=event=>{
      state={case_id:event.case_id,brief:event.brief,brand:event.brand,case_labels:event.case_labels,ranked:event.ranked,deepening:null};
      selected=0;render();
    };
    const d=await runWithProgress(payload,onExtracted);
    state=d;selected=0;if(d.project_id)localStorage.setItem('spaceDesignActiveProjectId',d.project_id);render();renderDeepening();
    setRunProgress(`完成：已处理 ${d.deepening?.input_count||files.survey.length} 张 DXF，报告已显示在页面。`,100,'success');
    toast(d.project_id?`项目已保存：${d.project_id}`:'任务书和品牌手册提取、深化图纸生成完成');
  }catch(e){setRunProgress(`处理失败：${e.message.slice(0,260)}`,Number.parseInt($('#runProgressValue')?.textContent)||0,'error');toast('处理失败：'+e.message.slice(0,220))}
  finally{b.disabled=false;b.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>'}
};
let activeScheme=0;
function chooseScheme(index){
  const d=state?.deepening;if(!d)return;
  const schemes=d.schemes?.length?d.schemes:[{id:1,name:'方案一',pdf_url:d.pdf_url,design_direction:'深化结果预览'}];
  activeScheme=Math.max(0,Math.min(index,schemes.length-1));const scheme=schemes[activeScheme];
  document.querySelectorAll('.scheme-tab').forEach((button,i)=>{button.classList.toggle('active',i===activeScheme);button.setAttribute('aria-selected',i===activeScheme?'true':'false')});
  $('#deepeningPdf').src=scheme.pdf_url||d.pdf_url;$('#downloadPdf').href=scheme.pdf_url||d.pdf_url;
  $('#deepeningMeta').textContent=`${scheme.name} · ${scheme.design_direction||'设计师比选稿'} · ${d.project} · ${d.area_m2} m²（以测绘边界为准）`;
}
function renderDeepening(){
  const d=state?.deepening;if(!d)return;const panel=$('#deepeningPanel');panel.classList.add('show');
  const schemes=d.schemes?.length?d.schemes:[{id:1,name:'方案一',pdf_url:d.pdf_url,design_direction:'深化结果预览'}];
  $('#schemeSwitch').innerHTML=schemes.map((x,i)=>`<button class="scheme-tab${i===0?' active':''}" type="button" role="tab" aria-selected="${i===0?'true':'false'}"><strong>${esc(x.name)}</strong><span>${esc(x.design_direction||'设计师比选稿')}</span></button>`).join('');
  [...document.querySelectorAll('.scheme-tab')].forEach((button,i)=>button.addEventListener('click',()=>chooseScheme(i)));
  $('#downloadDxf').href=d.dxf_url;chooseScheme(0);
  $('#deepeningSummary').textContent=`深化程序已按两种布局取向分别运行。${(d.drawing_results||[]).map(x=>`${x.name}：${x.status==='ok'?`平面已生成，识别 ${x.boundary_candidates} 个闭合轮廓候选`:x.status==='linked_elevation'?'已与平面关联并收入立面页':`未生成：${x.error}`}`).join('；')}。方案用于设计师比较，尺寸和构件仍需复核。`;
  $('#deepeningMissing').innerHTML=(d.missing||[]).map(x=>`<li>${esc(x)}</li>`).join('');$('#saveGeneratedCase').dataset.caseId=d.case_id;panel.scrollIntoView({behavior:'smooth',block:'start'});
}
$('#saveGeneratedCase').onclick=async()=>{const b=$('#saveGeneratedCase'),caseId=b.dataset.caseId;if(!caseId)return toast('没有可保存的生成案例');b.disabled=true;try{const r=await fetch('/api/save-case',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({case_id:caseId})}),d=await r.json();if(!r.ok)throw Error(d.error||'保存失败');b.textContent='已存入历史案例库';toast('平面图、立面图及品牌、店型、面积标签已存入历史案例库')}catch(e){toast(e.message)}finally{b.disabled=false}};
function cleanExtractItem(value){return String(value??'').replace(/^\s*[A-Za-z][A-Za-z0-9_.-]*\s*[:：]\s*/,'').trim()}
function extractRow(value,index){
  const keywords=/(面积|客群|预算|工期|开业|入口|试衣间|收银台|陈列|通道|品牌标志|品牌识别|材质|主色|照明|消防|机电|物业|层高|柱位|门头)/g;
  const text=esc(cleanExtractItem(value)).replace(keywords,'<mark>$1</mark>');
  return `<div class="extract-row"><span class="row-num">${String(index+1).padStart(2,'0')}</span><div>${text||'（未提供具体内容）'}</div></div>`;
}
function extractCard(title,mark,items){
  const rows=(items||[]).map(extractRow).join('')||'<div class="extract-row"><span class="row-num">—</span><div>未提取到明确条目，请核对原文件。</div></div>';
  return `<section class="extract-group"><h3><span class="doc-mark">${mark}</span>${title}<span class="count">${(items||[]).length} 项</span></h3><div class="extract-rows">${rows}</div></section>`;
}
function conflictSection(items){
  const rows=(items||[]).map(item=>{
    const evidence=(item.evidence||[]).map(value=>typeof value==='string'?value:JSON.stringify(value)).join('；');
    return `<li><strong>${esc(item.disposition||'待确认')} · ${esc(item.description||item.conflict_id||'条款冲突')}</strong>${item.basis?`<div>处理依据：${esc(item.basis)}</div>`:''}${evidence?`<div>证据：${esc(evidence)}</div>`:''}${item.confirm_with?`<div>确认对象：${esc(item.confirm_with)}</div>`:''}</li>`;
  }).join('');
  return rows?`<section class="extract-missing"><h3>品牌条款冲突 / 裁决状态</h3><ol>${rows}</ol></section>`:'';
}
function caseLabelCard(title,item,area=false){
  item=item||{};const value=item.value||'待确认';
  const source=item.source?`来源：${item.source}`:'来源：未找到明确依据';
  const quote=item.source_quote?`“${item.source_quote}”`:'';
  const searchArea=area&&item.area_m2?`检索数值：${item.area_m2} m²`:'';
  return `<article class="case-label-card"><span>${title}</span><strong>${esc(value)}</strong><small>${esc([source,quote,searchArea,item.status||'待确认'].filter(Boolean).join(' · '))}</small></article>`;
}
function render(){
  const brief=state?.brief||{requirements:[],missing:[]},brand=state?.brand||{requirements:[],missing:[]};
  const labels=state?.case_labels||{};
  const missingBrief=brief.missing||[],missingBrand=brand.missing||[];
  const editor=$('#reportEditor');
  const brandConflicts=brand.conflicts||brand.structured?.conflicts||[];
  editor.innerHTML=`<div class="extract-document"><div class="extract-intro"><span>先提取两份文档的设计依据，再归纳供案例检索使用的品牌、店型和面积。</span><span>任务书：${esc(files.brief?.name||'已上传文件')}　｜　品牌手册：${esc(files.brand?.name||'已上传文件')}</span></div><section class="case-labels"><div class="case-labels-head"><strong>案例检索标签</strong><span>用于后续按品牌、店型和面积匹配历史案例</span></div><div class="case-label-grid">${caseLabelCard('品牌',labels.brand)}${caseLabelCard('店型',labels.store_type)}${caseLabelCard('面积',labels.area,true)}</div></section><div class="extract-columns">${extractCard('任务书需求','任务',brief.requirements||[])}${extractCard('品牌手册要求','品牌',brand.requirements||[])}</div>${conflictSection(brandConflicts)}<section class="extract-missing"><h3>尚缺信息 / 待确认</h3><div class="extract-columns">${extractCard('任务书待补充','补',missingBrief)}${extractCard('品牌手册待补充','补',missingBrand)}</div></section><div class="designer-edit-note"><strong>设计师补充与修订</strong><br>点击本区域或上方任一条目即可修改；Word 下载将导出当前页面文字。</div></div>`;
  $('#reportPanel').classList.add('show');$('#reportPanel').scrollIntoView({behavior:'smooth',block:'start'});
}
$('#downloadReport').onclick=async()=>{let text=$('#reportEditor').innerText.trim();if(!text)return toast('报告内容为空');let b=$('#downloadReport');b.disabled=true;b.textContent='正在导出…';try{let r=await fetch('/api/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({report_text:text})});if(!r.ok){let d=await r.json();throw Error(d.error||'报告导出失败')}let blob=await r.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='任务书与品牌手册需求提取.docx';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);toast('已下载网页中当前编辑的报告')}catch(e){toast(e.message)}finally{b.disabled=false;b.textContent='下载提取结果 Word ↓'}};
loadConfig();
const contextDashboardScript=document.createElement('script');
contextDashboardScript.src='/context-dashboard.js?v=20261202-3';
document.body.append(contextDashboardScript);


