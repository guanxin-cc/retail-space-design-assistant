(() => {
  const css = document.createElement('style');
  css.textContent = `
  .context-trigger{border:1px solid #d4ddd4;border-radius:7px;background:#fffefa;color:#315d4d;padding:8px 11px;font:10px 'Noto Serif SC';cursor:pointer}
  .context-trigger:hover{border-color:#789487;background:#f1f5ec}
  .context-overlay{position:fixed;inset:0;z-index:30;background:#16211ed9;display:none;padding:3vh 3vw;backdrop-filter:blur(5px)}
  .context-overlay.open{display:block}.context-board{height:94vh;max-width:1500px;margin:auto;background:#f7f6ef;border:1px solid #dce1d9;border-radius:16px;overflow:hidden;display:flex;flex-direction:column;box-shadow:0 24px 90px #0005}
  .context-head{display:flex;align-items:center;justify-content:space-between;gap:20px;padding:20px 26px;background:#fbfaf6;border-bottom:1px solid #dce1d9}
  .context-kicker{font:9px 'DM Mono';letter-spacing:.16em;color:#748279}.context-title{margin:5px 0 0;font:600 20px 'Noto Serif SC';color:#20352b}.context-subtitle{margin:5px 0 0;color:#748279;font:10px/1.6 'Noto Serif SC'}
  .context-head-actions{display:flex;align-items:center;gap:8px}.context-head-actions button{border:1px solid #d7ded5;border-radius:7px;padding:8px 11px;background:#fffefa;color:#315d4d;font:10px 'Noto Serif SC';cursor:pointer}.context-head-actions button:disabled{opacity:.6;cursor:wait}.context-head-actions .context-close{font-size:17px;padding:4px 10px}.context-head-actions .context-view.active{background:#315d4d;color:#fffefa;border-color:#315d4d}.context-refresh-status{min-width:145px;color:#77847c;font:9px 'Noto Serif SC'}.context-refresh-status[data-state="error"]{color:#a84e37}.context-refresh-status[data-state="success"]{color:#315d4d}
  .context-body{min-height:0;flex:1;display:grid;grid-template-columns:minmax(320px,.78fr) minmax(0,1.5fr)}
  .context-rail{min-height:0;overflow:auto;padding:18px;border-right:1px solid #dce1d9;background:#f1f2eb}.context-summary{display:grid;grid-template-columns:repeat(3,1fr);gap:7px;margin-bottom:14px}.context-stat{padding:10px;border:1px solid #dce1d9;border-radius:8px;background:#fbfaf6}.context-stat small{display:block;color:#7d8982;font:8px 'DM Mono'}.context-stat strong{display:block;margin-top:5px;color:#294638;font:600 16px 'DM Mono'}
  .context-filters{display:grid;grid-template-columns:1fr 1fr;gap:7px;margin-bottom:11px}.context-filters input,.context-filters select{min-width:0;border:1px solid #d9dfd6;border-radius:7px;padding:8px;background:#fffefa;color:#33483c;font:9px 'Noto Serif SC'}.context-filters input{grid-column:1/-1}.context-filters select[aria-label="平台"]{border-color:#9aaf9e;background:#eef3e9;color:#294638;font-weight:600}
  .context-entry{width:100%;display:block;text-align:left;margin:0 0 7px;padding:11px 12px;border:1px solid #dce1d9;border-radius:8px;background:#fffefa;color:#33483c;cursor:pointer}.context-entry:hover,.context-entry.selected{border-color:#71917d;background:#f6f8f1}.context-entry.selected{box-shadow:inset 3px 0 #315d4d}.context-entry-top{display:flex;justify-content:space-between;gap:8px;align-items:center}.context-entry strong{font:600 10px 'Noto Serif SC'}.context-entry time,.context-entry small{color:#87928a;font:8px 'DM Mono'}.context-entry-meta{display:flex;gap:6px;flex-wrap:wrap;margin-top:7px}.context-chip{padding:3px 6px;border-radius:9px;background:#eef2e9;color:#496b58;font:8px 'Noto Serif SC'}.context-delta{margin-top:7px;color:#748279;font:8px 'DM Mono'}
  .context-detail{min-width:0;min-height:0;overflow:auto;padding:22px 26px}.context-detail-empty{height:100%;display:grid;place-items:center;color:#7b8880;font:12px 'Noto Serif SC';text-align:center}.context-detail-header{display:flex;justify-content:space-between;gap:14px;align-items:flex-start;padding-bottom:15px;border-bottom:1px solid #dce1d9}.context-detail-header h3{margin:0;color:#253d30;font:600 16px 'Noto Serif SC'}.context-detail-header p{margin:6px 0 0;color:#77847c;font:9px/1.6 'DM Mono';overflow-wrap:anywhere}.context-length{white-space:nowrap;color:#315d4d;font:10px 'DM Mono'}
  .context-block{margin-top:14px;border:1px solid #dce1d9;border-radius:9px;background:#fffefa;overflow:hidden}.context-block summary{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:11px 13px;cursor:pointer;color:#2d4b3a;font:600 10px 'Noto Serif SC';list-style:none}.context-block summary::-webkit-details-marker{display:none}.context-block summary:after{content:'＋';color:#829187}.context-block[open] summary:after{content:'−'}.context-block pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:45vh;overflow:auto;margin:0;padding:13px;border-top:1px solid #e8ebe4;background:#f8f8f3;color:#34483b;font:9px/1.65 'DM Mono','Noto Serif SC'}.context-message{padding:12px 14px;border-top:1px solid #e8ebe4}.context-message:first-of-type{border-top:0}.context-role{display:flex;justify-content:space-between;color:#315d4d;font:600 9px 'DM Mono';text-transform:uppercase}.context-message pre{max-height:38vh;margin-top:8px;padding:11px;border-radius:6px}
  .context-empty-list{padding:25px 12px;text-align:center;color:#7b8880;font:10px/1.7 'Noto Serif SC'}
  @media(max-width:760px){.context-overlay{padding:0}.context-board{height:100vh;border-radius:0}.context-head{padding:14px}.context-body{grid-template-columns:1fr;grid-template-rows:minmax(185px,.45fr) minmax(0,1fr)}.context-rail{border-right:0;border-bottom:1px solid #dce1d9;padding:10px}.context-summary{margin-bottom:8px}.context-entry{padding:8px;margin-bottom:5px}.context-detail{padding:14px}}
  `;
  document.head.append(css);
  const header = document.querySelector('.identity-head');
  if (!header) return;
  const button = document.createElement('button');
  button.className = 'context-trigger'; button.type = 'button'; button.textContent = '上下文看板';
  header.prepend(button);
  const overlay = document.createElement('div');
  overlay.className = 'context-overlay';
  overlay.innerHTML = `<section class="context-board" role="dialog" aria-modal="true" aria-label="LLM 上下文看板">
    <header class="context-head"><div><div class="context-kicker">MODEL INPUT / WORKFLOW TRACE</div><h2 class="context-title">上下文看板</h2><p class="context-subtitle">模型上下文展示实际发送内容；流程工具结果展示每次任务的步骤、工具输入输出摘要和详细返回值。按平台分别查看。</p></div><div class="context-head-actions"><button type="button" class="context-view active" data-view="model">模型上下文</button><button type="button" class="context-view" data-view="tools">流程工具结果</button><span class="context-refresh-status" role="status" aria-live="polite"></span><button type="button" data-refresh>刷新记录</button><button type="button" class="context-close" aria-label="关闭">×</button></div></header>
    <div class="context-body"><aside class="context-rail"><div class="context-summary"></div><div class="context-filters"><input type="search" placeholder="搜索提示词、输入内容、项目编号" aria-label="搜索上下文"><select aria-label="平台"><option value="">全部平台</option></select><select aria-label="调用类型"><option value="">所有调用</option></select></div><div class="context-list"></div></aside><main class="context-detail"><div class="context-detail-empty">选择一条模型调用<br>查看当时的完整上下文</div></main></div>
  </section>`;
  document.body.append(overlay);
  const list = overlay.querySelector('.context-list');
  const detail = overlay.querySelector('.context-detail');
  const summary = overlay.querySelector('.context-summary');
  const refreshButton=overlay.querySelector('[data-refresh]'),refreshStatus=overlay.querySelector('.context-refresh-status');
  let records = [], workflowTasks = [], selectedId = '', selectedTaskId = '', view='model', refreshSequence=0;
  const escape = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const bytesText = count => count >= 1000 ? `${(count/1000).toFixed(1)}k 字符` : `${count} 字符`;
  const pretty = value => JSON.stringify(value ?? {}, null, 2);
  const durationText = ms => {
    if(ms===null||ms===undefined||!Number.isFinite(Number(ms)))return '未记录';
    ms=Math.max(0,Number(ms));
    if(ms<1000)return `${Math.round(ms)} 毫秒`;
    if(ms<60000)return `${(ms/1000).toFixed(2)} 秒`;
    const minutes=Math.floor(ms/60000),seconds=((ms%60000)/1000).toFixed(1);
    return `${minutes} 分 ${seconds} 秒`;
  };
  const liveStepDuration = step => step.duration_ms!==null&&step.duration_ms!==undefined
    ? durationText(step.duration_ms)
    : step.status==='in_progress'&&step.started_at
      ? `${durationText(Date.now()-new Date(step.started_at).getTime())}（进行中）`
      : step.status==='completed'||step.status==='failed'?'未记录（旧记录或步骤未单独计时）':'未开始';
  const platformName = value => ({web:'网页',feishu:'飞书',wecom:'企业微信',scheduler:'定时任务'}[value]||value||'未知平台');
  const previousInConversation = item => records.slice(records.indexOf(item)+1).find(x=>x.channel===item.channel&&x.conversation_id===item.conversation_id);
  function fillSelect(select, values, current, label) {
    const chosen=select.value || current || '';
    const allLabel=label==='平台'?'全部平台':'所有调用';
    select.innerHTML=`<option value="">${allLabel}</option>`+[...new Set(values.filter(Boolean))].map(v=>`<option value="${escape(v)}">${escape(label==='平台'?platformName(v):v)}</option>`).join('');
    select.value=chosen;
  }
  function filtered() {
    const q=overlay.querySelector('input[type=search]').value.trim().toLowerCase();
    const channel=overlay.querySelectorAll('select')[0].value, workflow=overlay.querySelectorAll('select')[1].value;
    return records.filter(item=>{
      if(channel&&item.channel!==channel)return false;
      if(workflow&&item.workflow!==workflow)return false;
      if(!q)return true;
      return `${item.project_id} ${item.workflow} ${item.channel} ${JSON.stringify(item.messages)} ${JSON.stringify(item.context_parts)}`.toLowerCase().includes(q);
    });
  }
  function renderList() {
    if(view==='tools'){renderToolList();return}
    const items=filtered();
    summary.innerHTML=`<div class="context-stat"><small>调用记录</small><strong>${records.length}</strong></div><div class="context-stat"><small>最新记录</small><strong>${records[0]?escape(records[0].created_at.slice(11,16)):'—'}</strong></div><div class="context-stat"><small>项目记忆</small><strong>${records.filter(x=>x.project_id).length}</strong></div>`;
    fillSelect(overlay.querySelectorAll('select')[0],records.map(x=>x.channel),'','平台');
    fillSelect(overlay.querySelectorAll('select')[1],records.map(x=>x.workflow),'','调用类型');
    if(!items.length){list.innerHTML='<div class="context-empty-list">没有匹配的上下文记录。运行一次聊天、历史检索或图纸深化后，这里会显示实际模型输入。</div>';return}
    list.innerHTML=items.map((item,index)=>{
      const older=previousInConversation(item);
      const delta=older?item.char_count-older.char_count:null;
      const deltaText=delta===null?'首次记录':`${delta>=0?'+':''}${bytesText(delta)} 对比上一调用`;
      const date=new Date(item.created_at).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
      return `<button type="button" class="context-entry ${item.snapshot_id===selectedId?'selected':''}" data-id="${escape(item.snapshot_id)}"><div class="context-entry-top"><strong>${escape(item.context_parts?.stage||item.workflow||'模型调用')}</strong><time>${escape(date)}</time></div><div class="context-entry-meta"><span class="context-chip">平台：${escape(platformName(item.channel))}</span><span class="context-chip">${escape(item.model||'')}</span>${item.project_id?`<span class="context-chip">项目 ${escape(item.project_id)}</span>`:''}</div><div class="context-delta">${bytesText(item.char_count)} · 约 ${item.estimated_tokens} tokens · ${deltaText}</div></button>`;
    }).join('');
    list.querySelectorAll('.context-entry').forEach(node=>node.addEventListener('click',()=>{selectedId=node.dataset.id;renderList();renderDetail(records.find(x=>x.snapshot_id===selectedId))}));
  }
  function renderToolList(){
    const channel=overlay.querySelectorAll('select')[0].value;
    const q=overlay.querySelector('input[type=search]').value.trim().toLowerCase();
    const items=workflowTasks.filter(item=>(!channel||item.channel===channel)&&(!q||`${item.task_id} ${item.title} ${item.status} ${item.channel}`.toLowerCase().includes(q)));
    summary.innerHTML=`<div class="context-stat"><small>历史检索任务</small><strong>${workflowTasks.length}</strong></div><div class="context-stat"><small>最新任务</small><strong>${workflowTasks[0]?escape((workflowTasks[0].updated_at||'').slice(11,16)):'—'}</strong></div><div class="context-stat"><small>工具结果</small><strong>${workflowTasks.reduce((sum,x)=>sum+(x.tool_count||0),0)}</strong></div>`;
    fillSelect(overlay.querySelectorAll('select')[0],[...records.map(x=>x.channel),...workflowTasks.map(x=>x.channel)],'','平台');
    overlay.querySelectorAll('select')[1].hidden=true;
    if(!items.length){list.innerHTML='<div class="context-empty-list">这个平台还没有可查看的历史案例检索任务。完成一次检索后，测绘解析、案例排序、上下文加载等工具结果会显示在这里。</div>';detail.innerHTML='<div class="context-detail-empty">选择一条历史检索任务<br>查看完整工具流程</div>';return}
    list.innerHTML=items.map(item=>`<button type="button" class="context-entry ${item.task_id===selectedTaskId?'selected':''}" data-task="${escape(item.task_id)}"><div class="context-entry-top"><strong>${escape(item.title||'历史案例检索')}</strong><time>${escape(new Date(item.updated_at||item.created_at).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}))}</time></div><div class="context-entry-meta"><span class="context-chip">平台：${escape(platformName(item.channel))}</span><span class="context-chip">${escape(item.status||'')}</span><span class="context-chip">${item.tool_count||0} 个工具结果</span><span class="context-chip">步骤 ${item.current_step||0}/${item.plan_count||0}</span></div><div class="context-delta">任务 ${escape(item.task_id)}</div></button>`).join('');
    list.querySelectorAll('[data-task]').forEach(node=>node.addEventListener('click',()=>{selectedTaskId=node.dataset.task;renderList();renderToolDetail(selectedTaskId)}));
  }
  async function renderToolDetail(taskId){
    if(!taskId){detail.innerHTML='<div class="context-detail-empty">选择一条历史检索任务<br>查看完整工具流程</div>';return}
    detail.innerHTML='<div class="context-empty-list">正在读取任务步骤和工具记录…</div>';
    try{
      const userId=window.getDesignerUserId?window.getDesignerUserId():'web-user';
      const task=workflowTasks.find(x=>x.task_id===taskId);const channel=task?.channel||'web';
      const response=await fetch(`/api/workflow-traces/${encodeURIComponent(taskId)}?channel=${encodeURIComponent(channel)}&user_id=${encodeURIComponent(userId)}&_=${Date.now()}`,{cache:'no-store'});
      const data=await response.json();if(!response.ok)throw new Error(data.error||'读取流程记录失败');
      const tools=data.tool_results||[];
      const plan=(data.plan||[]).map(step=>`<article class="context-message"><div class="context-role"><span>步骤 ${step.step} · ${escape(step.title)}</span><span>${escape(step.status)} · <span data-step-start="${escape(step.status==='in_progress'?step.started_at||'':'')}">${escape(liveStepDuration(step))}</span></span></div><div class="context-delta">任务 ID：${escape(step.task_id||data.task_id)}${step.started_at?` · 开始 ${escape(step.started_at)}`:''}${step.completed_at?` · 结束 ${escape(step.completed_at)}`:''}</div></article>`).join('');
      const toolBlocks=tools.map((item,index)=>`<details class="context-block" data-tool-index="${index+1}"><summary>${escape(item.tool)} <span>${escape(item.status)} · ${escape(item.recorded_at||'')}</span></summary><div class="context-message"><div class="context-delta">${escape(item.summary||'')}</div><pre class="tool-detail-json">展开时读取详细工具返回值…</pre></div></details>`).join('');
      const activity=(data.activity_log||[]).slice(-30).map(item=>`<article class="context-message"><div class="context-role"><span>步骤 ${item.step} · ${escape(item.title||'流程进度')}</span><span>${escape(item.status||'')} · ${escape(item.step_duration_ms==null?(item.status==='in_progress'?'进行中':'未记录'):durationText(item.step_duration_ms))}</span></div><div class="context-delta">任务 ID：${escape(item.task_id||data.task_id)} · ${escape(item.at||'')}<br>${escape(item.message||'')}</div></article>`).join('');
      const totalDuration=data.duration_ms!=null?durationText(data.duration_ms):['running','awaiting_delivery'].includes(data.status)&&data.created_at?`${durationText(Date.now()-new Date(data.created_at).getTime())}（进行中）`:'未记录（旧记录）';
      detail.innerHTML=`<div class="context-detail-header"><div><h3>${escape(data.workflow==='history_search'?'历史案例检索':data.workflow||'工作流')} · ${escape(data.status||'')}</h3><p>${escape(platformName(data.channel))} · 任务 ID ${escape(data.task_id)}<br>${escape(data.created_at||'')} · 更新 ${escape(data.updated_at||'')}${data.finished_at?` · 完成 ${escape(data.finished_at)}`:''}</p></div><span class="context-length">总耗时 ${escape(totalDuration)}<br>${tools.length} 个工具结果</span></div><details class="context-block" open><summary>任务计划与每步耗时（${(data.plan||[]).length} 步）</summary>${plan||'<div class="context-empty-list">无步骤记录</div>'}</details><details class="context-block"><summary>进度记录（${(data.activity_log||[]).length} 条）</summary>${activity||'<div class="context-empty-list">无进度记录</div>'}</details><h3 style="margin:18px 0 6px;color:#294638;font:600 13px 'Noto Serif SC'">工具调用与返回值</h3>${toolBlocks||'<div class="context-empty-list">没有工具返回值</div>'}${data.error?`<div class="context-block"><summary>流程错误</summary><pre>${escape(data.error)}</pre></div>`:''}`;
      detail.querySelectorAll('details[data-tool-index]').forEach(node=>node.addEventListener('toggle',async()=>{if(!node.open||node.dataset.loaded)return;node.dataset.loaded='1';const index=node.dataset.toolIndex;const pre=node.querySelector('pre');try{const response=await fetch(`/api/workflow-traces/${encodeURIComponent(taskId)}/tools/${index}?channel=${encodeURIComponent(channel)}&user_id=${encodeURIComponent(userId)}&_=${Date.now()}`,{cache:'no-store'});const payload=await response.json();if(!response.ok)throw new Error(payload.error||'读取工具结果失败');pre.textContent=pretty(payload.details)}catch(error){pre.textContent=`读取失败：${error.message}`}}));
      updateLiveDurations();
    }catch(error){detail.innerHTML=`<div class="context-empty-list">读取失败：${escape(error.message)}</div>`}
  }
  function updateLiveDurations(){
    detail.querySelectorAll('[data-step-start]').forEach(node=>{
      const started=node.dataset.stepStart;if(!started)return;
      node.textContent=`${durationText(Date.now()-new Date(started).getTime())}（进行中）`;
    });
  }
  function renderDetail(item) {
    if(!item){detail.innerHTML='<div class="context-detail-empty">选择一条模型调用<br>查看当时的完整上下文</div>';return}
    const parts=item.context_parts||{};
    const prior=previousInConversation(item);
    const priorParts=prior?.context_parts||{};
    const changedKeys=[...new Set([...Object.keys(priorParts),...Object.keys(parts)])].filter(key=>JSON.stringify(priorParts[key])!==JSON.stringify(parts[key]));
    const changedNames={base_system_prompt:'系统提示',system_prompt:'系统提示与 Skill',designer_preferences:'设计师偏好',project_memory:'项目记忆',conversation_history:'历史对话',current_input:'本轮输入',stage:'调用阶段'};
    const partLabels={base_system_prompt:'System Prompt',system_prompt:'系统提示与 Skill',designer_preferences:'设计师偏好',project_memory:'当前项目记忆',conversation_history:'历史对话',current_input:'本轮输入'};
    const pieces=Object.entries(partLabels).filter(([key])=>parts[key]!==undefined&&parts[key]!==null&&parts[key]!==''&&!(Array.isArray(parts[key])&&!parts[key].length)&&!(typeof parts[key]==='object'&&!Array.isArray(parts[key])&&!Object.keys(parts[key]).length));
    detail.innerHTML=`<div class="context-detail-header"><div><h3>${escape(parts.stage||item.workflow||'模型调用')}</h3><p>${escape(item.channel)} · ${escape(item.conversation_id||'无会话 ID')} · ${escape(item.project_id||'普通问答，无当前项目')}<br>${escape(item.created_at)} · ${escape(item.model)}</p></div><span class="context-length">${bytesText(item.char_count)}<br>≈ ${item.estimated_tokens} tokens</span></div>
      <div class="context-block"><summary>和上一条模型调用相比</summary><div class="context-message"><div class="context-role"><span>${prior?`变化了 ${changedKeys.length} 项`:'当前账号的首条记录'}</span><span>${prior?`${item.char_count-prior.char_count>=0?'+':''}${bytesText(item.char_count-prior.char_count)}`:''}</span></div><div class="context-delta">${prior?(changedKeys.map(key=>changedNames[key]||key).map(escape).join(' · ')||'上下文内容相同'):'还没有可对比的较早记录'}</div></div></div>
      <details class="context-block" open><summary>实际发送给模型的 messages（${(item.messages||[]).length} 条）<span>逐条原文</span></summary>${(item.messages||[]).map(message=>`<article class="context-message"><div class="context-role"><span>${escape(message.role)}</span><span>${bytesText((message.content||'').length)}</span></div><pre>${escape(message.content)}</pre></article>`).join('')}</details>
      <details class="context-block"><summary>上下文来源拆分（${pieces.length} 项）<span>偏好 / 历史 / 项目</span></summary>${pieces.map(([key,label])=>`<article class="context-message"><div class="context-role"><span>${escape(label)}</span><span>${bytesText(typeof parts[key]==='string'?parts[key].length:pretty(parts[key]).length)}</span></div><pre>${escape(typeof parts[key]==='string'?parts[key]:pretty(parts[key]))}</pre></article>`).join('')||'<div class="context-empty-list">无额外拆分信息</div>'}</details>`;
  }
  async function refresh() {
    const sequence=++refreshSequence;
    refreshButton.disabled=true;
    refreshStatus.dataset.state='loading';
    refreshStatus.textContent='正在请求最新记录…';
    list.innerHTML='<div class="context-empty-list">正在读取模型调用记录…</div>';
    try {
      const userId=window.getDesignerUserId?window.getDesignerUserId():'web-user';
      const response=await fetch(`/api/llm-context?channel=web&user_id=${encodeURIComponent(userId)}&_=${Date.now()}`,{cache:'no-store'});
      const data=await response.json();if(!response.ok)throw new Error(data.error||'读取上下文失败');
      if(sequence!==refreshSequence)return;
      records=data.snapshots||[];
      const selectedChannel=overlay.querySelectorAll('select')[0].value;
      const channels=selectedChannel?[selectedChannel]:['web','feishu','wecom'];
      const traces=await Promise.all(channels.map(channel=>fetch(`/api/workflow-traces?channel=${encodeURIComponent(channel)}&user_id=${encodeURIComponent(userId)}&_=${Date.now()}`,{cache:'no-store'}).then(async r=>{const body=await r.json();if(!r.ok)throw new Error(body.error||'读取流程结果失败');return body.tasks||[]})));
      workflowTasks=traces.flat().sort((a,b)=>String(b.updated_at||'').localeCompare(String(a.updated_at||'')));
      selectedId=records[0]?.snapshot_id||'';selectedTaskId=workflowTasks[0]?.task_id||'';renderList();
      if(view==='tools')renderToolDetail(selectedTaskId);else renderDetail(records.find(x=>x.snapshot_id===selectedId));
      refreshStatus.dataset.state='success';
      refreshStatus.textContent=`已刷新 · ${records.length} 次模型调用 · ${workflowTasks.length} 个检索任务 · ${new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit'})}`;
    } catch(error) {
      if(sequence!==refreshSequence)return;
      refreshStatus.dataset.state='error';refreshStatus.textContent=`刷新失败：${error.message}`;
      list.innerHTML=`<div class="context-empty-list">${escape(error.message)}<br>检查服务器是否已重启，以及 /api/llm-context 是否可访问。</div>`;
    } finally {if(sequence===refreshSequence)refreshButton.disabled=false}
  }
  button.addEventListener('click',()=>{overlay.classList.add('open');refresh()});
  overlay.querySelector('.context-close').addEventListener('click',()=>overlay.classList.remove('open'));
  overlay.addEventListener('click',event=>{if(event.target===overlay)overlay.classList.remove('open')});
  refreshButton.addEventListener('click',refresh);
  setInterval(updateLiveDurations,1000);
  overlay.querySelector('input[type=search]').addEventListener('input',()=>{renderList();if(view==='tools')renderToolDetail(selectedTaskId)});
  overlay.querySelectorAll('select').forEach((node,index)=>node.addEventListener('change',()=>{if(index===0)refresh();else renderList()}));
  overlay.querySelectorAll('[data-view]').forEach(node=>node.addEventListener('click',()=>{view=node.dataset.view;overlay.querySelectorAll('[data-view]').forEach(button=>button.classList.toggle('active',button===node));overlay.querySelectorAll('select')[1].hidden=view==='tools';overlay.querySelector('input[type=search]').placeholder=view==='tools'?'搜索任务编号、步骤或状态':'搜索提示词、输入内容、项目编号';renderList();if(view==='tools')renderToolDetail(selectedTaskId);else renderDetail(records.find(x=>x.snapshot_id===selectedId))}));
  document.addEventListener('keydown',event=>{if(event.key==='Escape')overlay.classList.remove('open')});
})();
