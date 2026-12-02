(() => {
  const $ = (selector) => document.querySelector(selector);
  const status = $('#identityStatus');
  const userId = window.getDesignerUserId ? window.getDesignerUserId() : 'web-user';
  const codeButton = $('#makeIdentityCode');
  const bindButton = $('#bindIdentityCode');
  const popover = $('.identity-popover');
  if (!popover) return;

  const preferenceLabel = document.createElement('label');
  preferenceLabel.textContent = '我的主创偏好（只影响关注点和表达方式）';
  const preferenceEditor = document.createElement('textarea');
  preferenceEditor.rows = 4;
  preferenceEditor.placeholder = '例如：优先核对动线净宽；说明采用条目和尺寸表；常要求标清立面分格';
  Object.assign(preferenceEditor.style, {display:'block',width:'100%',boxSizing:'border-box',marginTop:'6px',padding:'9px',border:'1px solid #dce1d9',borderRadius:'7px',font:'10px/1.55 sans-serif',resize:'vertical'});
  preferenceLabel.append(preferenceEditor);
  const preferenceButton = document.createElement('button');
  preferenceButton.type = 'button'; preferenceButton.textContent = '保存主创偏好';
  const preferenceNote = document.createElement('small');
  preferenceNote.textContent = '仅保存设计师明确输入的偏好，不自动把模型推测写入长期记忆。';
  const projectsButton = $('#loadDesignerProjects');
  const projectsList = $('#designerProjectList');
  const clearProjectButton = document.createElement('button');
  clearProjectButton.type='button'; clearProjectButton.textContent='开始新项目（清除当前项目）';
  popover.insertBefore(clearProjectButton, projectsButton || null);
  // Insert editable per-designer preferences before the project archive action.
  popover.insertBefore(preferenceLabel, projectsButton || null);
  popover.insertBefore(preferenceButton, projectsButton || null);
  popover.insertBefore(preferenceNote, projectsButton || null);

  async function request(path, payload) {
    const response = await fetch(path, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({channel:'web', user_id:userId, ...payload})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `请求失败（HTTP ${response.status}）`);
    return data;
  }
  async function get(path) {
    const response = await fetch(`${path}?channel=web&user_id=${encodeURIComponent(userId)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `请求失败（HTTP ${response.status}）`);
    return data;
  }
  function escape(value) { return String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])); }
  async function loadPreferences() {
    try {
      const data = await get('/api/designer/preferences');
      const value = data.preferences || {};
      preferenceEditor.value = typeof value === 'string' ? value : (value.text || JSON.stringify(value, null, 2));
    } catch (error) { if (status) status.textContent = `读取偏好失败：${error.message}`; }
  }
  async function loadProjects() {
    if (!projectsList || !projectsButton) return;
    projectsButton.disabled = true;
    try {
      const data = await get('/api/projects');
      const activeId=data.active_project_id || '';
      if(activeId)localStorage.setItem('spaceDesignActiveProjectId',activeId);
      else localStorage.removeItem('spaceDesignActiveProjectId');
      const projects = data.projects || [];
      projectsList.innerHTML = projects.length ? projects.map(project => {
        const title = project.project_name || project.brand || project.store_type || '未命名项目';
        const tags = [project.brand, project.store_type, project.target_area_m2 != null ? `${project.target_area_m2} m²` : '面积待确认'].filter(Boolean).join(' · ');
        const files = (project.files || []).map(file => `${file.filename} v${file.version}`).join('、');
        const memories = (project.latest_memories || []).map(item => `${item.memory_type} ${item.status}`).join('；');
        return `<article class="identity-project"><strong>${escape(title)}${project.active?' · 当前':''}</strong><span>${escape(tags)}<br>项目号：${escape(project.project_id)}<br>资料：${escape(files || '暂无')}<br>记忆：${escape(memories || '尚未提取')}</span><button type="button" data-activate-project="${escape(project.project_id)}">设为当前项目</button><button type="button" data-project-detail="${escape(project.project_id)}">展开结构化记忆</button><pre class="identity-memory" data-memory-view="${escape(project.project_id)}" hidden></pre></article>`;
      }).join('') : '<small>当前设计师账号下还没有完整项目档案。完整上传任务书、品牌手册和 DXF，并运行历史检索或深化流程后会建立档案。</small>';
    } catch (error) { projectsList.textContent = `读取项目失败：${error.message}`; }
    finally { projectsButton.disabled = false; }
  }
  clearProjectButton.addEventListener('click',async()=>{
    clearProjectButton.disabled=true;
    try{await request('/api/projects/active',{project_id:''});localStorage.removeItem('spaceDesignActiveProjectId');status.textContent='当前项目已清除；下次上传完整资料后将新建项目档案。';await loadProjects();}
    catch(error){status.textContent=`清除失败：${error.message}`;}
    finally{clearProjectButton.disabled=false;}
  });
  projectsList?.addEventListener('click',async event=>{
    const detailButton=event.target.closest('[data-project-detail]');
    if(detailButton){
      const projectId=detailButton.dataset.projectDetail,box=projectsList.querySelector(`[data-memory-view="${CSS.escape(projectId)}"]`);
      if(box.hidden){detailButton.disabled=true;try{const response=await fetch(`/api/projects/${encodeURIComponent(projectId)}?channel=web&user_id=${encodeURIComponent(userId)}`);const data=await response.json();if(!response.ok)throw new Error(data.error||'读取失败');box.textContent=JSON.stringify({project:data.project,memories:data.memories,runs:data.runs},null,2);box.hidden=false;detailButton.textContent='收起结构化记忆';}catch(error){status.textContent=`读取项目记忆失败：${error.message}`;}finally{detailButton.disabled=false;}}
      else{box.hidden=true;detailButton.textContent='展开结构化记忆';}
      return;
    }
    const button=event.target.closest('[data-activate-project]');if(!button)return;
    button.disabled=true;
    try{const projectId=button.dataset.activateProject;await request('/api/projects/active',{project_id:projectId});localStorage.setItem('spaceDesignActiveProjectId',projectId);status.textContent=`已切换到项目 ${projectId}；网页、飞书和企业微信共享此当前项目。`;await loadProjects();}
    catch(error){status.textContent=`切换失败：${error.message}`;}
    finally{button.disabled=false;}
  });

  codeButton?.addEventListener('click', async () => {
    codeButton.disabled = true;
    try {
      const data = await request('/api/identity/pair-code', {});
      const code = $('#identityCode'); code.textContent = data.code; code.hidden = false;
      status.textContent = '在飞书或企业微信中发送“绑定码 ' + data.code + '”，10 分钟内完成绑定。';
    } catch (error) { status.textContent = `生成失败：${error.message}`; }
    finally { codeButton.disabled = false; }
  });
  bindButton?.addEventListener('click', async () => {
    const code = $('#identityCodeInput').value.trim();
    if (!code) { status.textContent = '请先粘贴绑定码。'; return; }
    bindButton.disabled = true;
    try {
      const data = await request('/api/identity/bind', {code});
      localStorage.removeItem('spaceDesignActiveProjectId');
      status.textContent = `绑定成功。网页与聊天渠道现在共享设计师账号 ${data.designer_id}。`;
      await Promise.all([loadPreferences(), loadProjects()]);
    } catch (error) { status.textContent = `绑定失败：${error.message}`; }
    finally { bindButton.disabled = false; }
  });
  preferenceButton.addEventListener('click', async () => {
    preferenceButton.disabled = true;
    try {
      let preferences;
      try { preferences = JSON.parse(preferenceEditor.value || '{}'); }
      catch { preferences = {text: preferenceEditor.value.trim()}; }
      if (typeof preferences !== 'object' || preferences === null || Array.isArray(preferences)) throw new Error('请输入 JSON 对象或普通偏好文字。');
      await request('/api/designer/preferences', {preferences});
      status.textContent = '主创偏好已保存；下次任务提取和普通问答会读取。';
    } catch (error) { status.textContent = `保存偏好失败：${error.message}`; }
    finally { preferenceButton.disabled = false; }
  });
  projectsButton?.addEventListener('click', loadProjects);
  loadPreferences();
})();
