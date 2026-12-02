(() => {
  const $ = (selector) => document.querySelector(selector);
  const files = { brief: null, brand: null, survey: [] };
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const designerUserId = () => window.getDesignerUserId ? window.getDesignerUserId() : (localStorage.getItem('spaceDesignDesignerId') || 'web-user');
  let result = null;

  function bindDrop(dropId, inputId, nameId, key) {
    const drop = $(dropId), input = $(inputId);
    input.addEventListener('change', () => setFile(input.files?.[0], nameId, key));
    drop.addEventListener('dragover', event => { event.preventDefault(); drop.classList.add('over'); });
    drop.addEventListener('dragleave', () => drop.classList.remove('over'));
    drop.addEventListener('drop', event => {
      event.preventDefault(); drop.classList.remove('over');
      const file = event.dataTransfer.files?.[0]; if (file) setFile(file, nameId, key);
    });
  }
  function setFile(file, nameId, key) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.docx')) return notify('请上传 .docx Word 文件。');
    files[key] = file; $(nameId).textContent = file.name;
  }
  function notify(message) {
    const node = $('#historySearchStatus'); node.textContent = message;
    node.dataset.state = message.startsWith('检索完成') ? 'success' : message.startsWith('处理失败') ? 'error' : 'info';
  }
  function toBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader(); reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = reject; reader.readAsDataURL(file);
    });
  }
  function labelCard(title, item, detail = '') {
    item = item || {};
    return `<article class="case-label-card"><span>${title}</span><strong>${escapeHtml(item.value || '待确认')}</strong><small>${escapeHtml([item.source && `来源：${item.source}`, item.source_quote && `“${item.source_quote}”`, detail, item.status].filter(Boolean).join(' · '))}</small></article>`;
  }
  function requirementGroup(title, entries) {
    const rows = (entries || []).map((entry, i) => `<div class="extract-row"><span class="row-num">${String(i + 1).padStart(2,'0')}</span><div>${escapeHtml(String(entry).replace(/^\s*[A-Za-z][\w.-]*\s*[:：]\s*/,''))}</div></div>`).join('');
    return `<section class="extract-group"><h3>${title}<span class="count">${(entries || []).length} 项</span></h3><div class="extract-rows">${rows || '<div class="extract-row"><span class="row-num">—</span><div>未提取到明确内容</div></div>'}</div></section>`;
  }
  function conflictGroup(conflicts) {
    const rows=(conflicts||[]).map(item=>{
      const evidence=(item.evidence||[]).map(value=>typeof value==='string'?value:JSON.stringify(value)).join('；');
      return `<li><strong>${escapeHtml(item.disposition||'待确认')} · ${escapeHtml(item.description||item.conflict_id||'条款冲突')}</strong>${item.basis?`<div>处理依据：${escapeHtml(item.basis)}</div>`:''}${evidence?`<div>证据：${escapeHtml(evidence)}</div>`:''}${item.confirm_with?`<div>确认对象：${escapeHtml(item.confirm_with)}</div>`:''}</li>`;
    }).join('');
    return rows?`<section class="extract-missing"><h3>品牌条款冲突 / 裁决状态</h3><ol>${rows}</ol></section>`:'';
  }
  function render(data) {
    const labels = data.case_labels || {}, brief = data.brief || {}, brand = data.brand || {};
    const area = labels.area || {};
    const editor = $('#historySearchReportEditor');
    const brandConflicts=brand.conflicts||brand.structured?.conflicts||[];
    editor.innerHTML = `<div class="extract-document"><div class="extract-intro"><span>以下标签从任务书和品牌手册的结构化结果直接生成；检索还会比较场地信息与门头招牌要求。</span><span>任务书：${escapeHtml(files.brief?.name || '已上传')}　｜　品牌手册：${escapeHtml(files.brand?.name || '已上传')}</span></div><section class="case-labels"><div class="case-labels-head"><strong>品牌、店型、面积</strong><span>品牌和店型按规则匹配；面积按数值距离计算</span></div><div class="case-label-grid">${labelCard('品牌',labels.brand)}${labelCard('店型',labels.store_type)}${labelCard('面积',area,area.area_m2 != null ? `检索数值：${area.area_m2} m²` : '')}</div></section><div class="extract-columns">${requirementGroup('任务书需求',brief.requirements)}${requirementGroup('品牌手册要求',brand.requirements)}</div>${conflictGroup(brandConflicts)}<section class="extract-missing"><h3>尚缺信息 / 待确认</h3><div class="extract-columns">${requirementGroup('任务书待补充',brief.missing)}${requirementGroup('品牌手册待补充',brand.missing)}</div></section><div class="designer-edit-note">排期、截止日期、来源和待确认问题不会参与检索排序。</div></div>`;
    $('#historySearchReportPanel').hidden = false;
  }
  function renderMatch(match) {
    const panel = $('#historySearchResultPanel'); panel.hidden = false;
    const meta = $('#searchMatchMeta'), reasons = $('#searchMatchReasons'), pdf = $('#searchMatchPdf');
    const download = $('#searchMatchDxf'), error = $('#searchMatchError'), analysis = $('#searchMatchAnalysis');
    if (!match) {
      meta.innerHTML = '<strong>没有找到可用的历史案例</strong>';
      reasons.textContent = '请先在“历史案例库”添加带平面 DXF 的案例，并完善品牌、店型和面积标签。';
      pdf.hidden = true; download.hidden = true; error.hidden = true; analysis.hidden = true; return;
    }
    const area = match.area_display || (match.area_m2 != null ? `${match.area_m2} m²` : '面积待补');
    meta.innerHTML = `<strong>${escapeHtml(match.brand || '未标注品牌')}</strong> · ${escapeHtml(match.store_type || '店型待补')} · ${escapeHtml(area)} · ${escapeHtml(match.origin || '历史案例')} · 匹配度 ${Number(match.match_score || 0)}%`;
    reasons.textContent = (match.match_reasons || []).join('；') || '按可用的品牌、店型和面积标签排序。';
    const review = match.case_analysis;
    if (review) {
      const dimensions = (review.dimensions || []).map(item => `<li><strong>${escapeHtml(item.dimension || '比较维度')}</strong>：当前项目 ${escapeHtml(item.current_project || '未知')}；历史案例 ${escapeHtml(item.historical_case || '未知')}；${escapeHtml(item.judgment || '未知')}。${(item.evidence || []).length ? `依据：${(item.evidence || []).map(escapeHtml).join('；')}` : ''}</li>`).join('');
      const borrow = (review.borrowable_points || []).map(item => `<li>${escapeHtml(item.point || '')}${item.basis ? `（依据：${escapeHtml(item.basis)}）` : ''}${item.value_for_current_project ? `<div>对当前项目的价值：${escapeHtml(item.value_for_current_project)}</div>` : ''}${item.adaptation ? `<div>适配方式：${escapeHtml(item.adaptation)}</div>` : ''}</li>`).join('');
      const limits = (review.limitations || []).map(item => `<li>${escapeHtml(item.item || '')}：${escapeHtml(item.impact || '')}${item.confirm_with ? `（待向${escapeHtml(item.confirm_with)}确认）` : ''}</li>`).join('');
      analysis.innerHTML = `<h3>案例可比性分析 · ${escapeHtml(review.comparability || '待判断')}</h3>${review.conclusion ? `<div class="analysis-conclusion">${escapeHtml(review.conclusion)}</div>` : ''}${dimensions ? `<strong>比较依据</strong><ul>${dimensions}</ul>` : ''}${borrow ? `<strong>可借鉴</strong><ul>${borrow}</ul>` : ''}${limits ? `<strong>限制与未知</strong><ul>${limits}</ul>` : ''}${review.status === 'analysis_unavailable' ? `<p>分析服务暂不可用：${escapeHtml(review.error || '未知错误')}。检索匹配仍然有效。</p>` : ''}<small>本次上传的测绘 DXF 已单独解析；历史候选案例的 DXF 图面未在可比性分析中解析。解析到的面积是候选值，不代表设计或施工审核结论。</small>`;
      analysis.hidden = false;
    } else { analysis.innerHTML = ''; analysis.hidden = true; }
    if (match.dxf_url) { download.href = match.dxf_url; download.hidden = false; } else download.hidden = true;
    const previewPdf = match.pdf_url || match.fallback_pdf_url;
    if (previewPdf) {
      pdf.src = previewPdf; pdf.hidden = false;
      if (!match.pdf_url && match.pdf_error) { error.textContent = `分析报告 PDF 生成失败，当前预览为案例原图 PDF：${match.pdf_error}`; error.hidden = false; }
      else error.hidden = true;
    } else { pdf.removeAttribute('src'); pdf.hidden = true; error.textContent = `PDF 预览暂不可用：${match.pdf_error || '未知原因'}；仍可下载 DXF 图纸包。`; error.hidden = false; }
  }

  bindDrop('#searchDropBrief', '#searchBriefFile', '#searchBriefName', 'brief');
  bindDrop('#searchDropBrand', '#searchBrandFile', '#searchBrandName', 'brand');
  function addSurveyFiles(fileList) {
    const incoming=[...fileList].filter(file=>file.name.toLowerCase().endsWith('.dxf'));
    if(!incoming.length){notify('所选内容中没有 DXF 文件。');return;}
    const combined=new Map([...files.survey,...incoming].map(file=>[file.webkitRelativePath||file.name,file]));
    files.survey=[...combined.values()];
    $('#searchSurveyNames').textContent=`已选择 ${files.survey.length} 个 DXF；提交后会解析图层、文字、尺寸和封闭区域候选。候选面积需人工确认。`;
  }
  $('#searchSurveyFiles').addEventListener('change',event=>addSurveyFiles(event.currentTarget.files));
  $('#searchSurveyFolder').addEventListener('change',event=>addSurveyFiles(event.currentTarget.files));
  $('#searchModelSelect').addEventListener('change', async event => {
    if (window.saveModelSelection) await window.saveModelSelection(event.currentTarget);
  });
  $('#historySearchBtn').addEventListener('click', async event => {
    const button = event.currentTarget;
    if (!files.brief || !files.brand || !files.survey.length) { notify('请上传任务书、品牌手册，以及至少一个测绘 DXF 文件或文件夹。'); return; }
    button.disabled = true; button.textContent = '提取与检索中…';
      notify('正在解析测绘 DXF、结构化任务书和品牌手册，并按指定字段比较历史案例…');
    $('#historySearchResultPanel').hidden = true;
    try {
      const config = await fetch('/api/config').then(r => r.json());
      if (!config.configured) throw Error('后端未读取到 .env 中的 DeepSeek API Key。');
      const payload={workflow:'history_search',channel:'web',user_id:designerUserId(),project_id:localStorage.getItem('spaceDesignActiveProjectId')||'',brief:await toBase64(files.brief),brand:await toBase64(files.brand),brief_name:files.brief.name,brand_name:files.brand.name,notes:$('#searchNotes').value};
      if(files.survey.length)payload.surveys=await Promise.all(files.survey.map(async file=>({name:file.webkitRelativePath||file.name,data:await toBase64(file)})));
      const response = await fetch('/api/gateway/dispatch', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload) });
      const data = await response.json(); if (!response.ok) throw Error(data.error || `服务返回 HTTP ${response.status}`);
      result = data;if(data.project_id)localStorage.setItem('spaceDesignActiveProjectId',data.project_id);render(data); renderMatch(data.history_match);
      const cad=data.cad_analysis||{}, drawings=Array.isArray(cad.drawings)?cad.drawings:[];
      const parsed=drawings.filter(item=>item.status==='parsed').length;
      const regions=drawings.reduce((sum,item)=>sum+(Array.isArray(item.regions)?item.regions.length:0),0);
      const cadSummary=`测绘解析 ${parsed}/${drawings.length} 份 DXF，封闭区域候选 ${regions} 个（面积需确认）。`;
      const matchSummary=data.history_match ? `找到相似度 ${data.history_match.match_score}% 的历史案例。` : '案例库中没有可匹配的历史图纸。';
      notify(`${data.project_id ? `检索完成，项目档案已保存（${data.project_id}）。` : '检索完成。'}${matchSummary}${cadSummary}`);
      $('#historySearchResultPanel').scrollIntoView({behavior:'smooth',block:'start'});
    } catch (error) { notify(`处理失败：${error.message}`); }
    finally { button.disabled = false; button.innerHTML = '提取并检索 <span>→</span>'; }
  });
})();
