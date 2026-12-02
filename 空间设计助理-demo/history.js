(() => {
  const style = document.createElement('style');
  style.textContent = '.drawing-file-action{border:0;background:transparent;color:#315d4d;font:12px "DM Mono";cursor:pointer;padding:1px 3px}.drawing-file-action:disabled{color:#aab3ad;cursor:default}.drawing-file .dialog-close{font-size:14px;padding:0 2px}.case-drawing-links{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}.case-drawing-links a{padding:7px 9px;border:1px solid #d9dfd6;border-radius:7px;color:#315d4d;font:10px "Noto Serif SC";text-decoration:none}.case-drawing-links a:hover{background:#edf2e9}';
  document.head.append(style);
  const STORE_KEY = 'studio-assist-history-v1';
  const DB_NAME = 'studio-assist-case-files';
  const STORE_TYPES = ['咖啡厅', '服装店', '酒吧', '宠物店', '奶茶店'];
  const planDrawings = [['plan', '平面图', '门店平面及布置 DXF']];
  const elevations = [['elevation', '立面图', '各主要墙面立面 DXF']];
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const navButtons = $$('[data-nav]');
  const homeView = $('.shell');
  const historySearchView = $('#historySearchView');
  const historyView = $('#historyView');
  const storeList = $('#storeList');
  const caseDetail = $('#caseDetail');
  const storeCount = $('#storeCount');
  const dialog = $('#storeDialog');
  const form = $('#storeForm');
  const toast = $('#historyToast');
  let cases = readCases();
  let activeStoreId = cases[0]?.id || null;
  let editingStoreId = null;
  let toastTimer;

  function readCases() {
    try {
      const value = JSON.parse(localStorage.getItem(STORE_KEY) || '[]');
      if (!Array.isArray(value)) return [];
      return value.map(item => ({ id:item.id, brand:String(item.brand || item.name || ''), kind:normalizeStoreType(item.kind),
        area_m2:Number.isFinite(Number(item.area_m2)) && Number(item.area_m2)>0 ? Number(item.area_m2) : null,
        files:(Array.isArray(item.files) ? item.files : []).filter(file=>/\.dxf$/i.test(file.name||'')).map(file=>({...file,category:['north','east','south','west','storefront','feature-wall'].includes(file.category)?'elevation':['structure','layout','floor','ceiling','plan-index','partition'].includes(file.category)?'plan':file.category,stored:Boolean(file.stored||file.url)})).filter(file=>['plan','elevation'].includes(file.category)) }));
    } catch { return []; }
  }

  function normalizeStoreType(value) {
    const text = String(value || '').trim();
    if (STORE_TYPES.includes(text)) return text;
    if (/咖啡/.test(text)) return '咖啡厅';
    if (/服装|服饰|零售/.test(text)) return '服装店';
    if (/酒吧|bar/i.test(text)) return '酒吧';
    if (/宠物/.test(text)) return '宠物店';
    if (/奶茶/.test(text)) return '奶茶店';
    return '';
  }

  function normalizeZones(value) {
    const values = Array.isArray(value) ? value : String(value || '').split(/[,，、;；\n]+/);
    return [...new Set(values.map(x => String(x || '').trim()).filter(Boolean))].slice(0, 30);
  }

  async function saveMetadataToBackend(store) {
    const response = await fetch('/api/store-metadata', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: store.id, brand: store.brand, kind: store.kind, area_m2: store.area_m2 }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '服务器未能保存门店元数据');
    return data.case;
  }

  async function loadBackendMetadata() {
    try {
      const response = await fetch('/api/store-metadata');
      if (!response.ok) return;
      const data = await response.json();
      if (Array.isArray(data.store_types)) populateStoreTypes(data.store_types);
      const serverIds = new Set((data.cases || []).map(record => record.id));
      let changed = false;
      for (const record of data.cases || []) {
        let store = cases.find(item => item.id === record.id);
        if (!store) { store = { ...record, files: [] }; cases.unshift(store); }
        else Object.assign(store, record);
        store.brand = record.brand || store.brand || '';
        store.kind = normalizeStoreType(record.kind);
        store.area_m2 = Number.isFinite(Number(record.area_m2)) && Number(record.area_m2) > 0 ? Number(record.area_m2) : null;
        const localDrawings=(store.files||[]).filter(file=>['plan','elevation'].includes(file.category));
        const remoteDrawings=Array.isArray(record.drawings) ? record.drawings.map(x=>({...x,stored:true})) : [];
        store.files=remoteDrawings.length?remoteDrawings:localDrawings;
        changed = true;
      }
      if (changed) { if (!activeStoreId && cases.length) activeStoreId = cases[0].id; saveCases(); render(); }
      for (const store of cases) {
        if (store.kind && !serverIds.has(store.id)) {
          try { await saveMetadataToBackend(store); } catch { /* Keep the browser copy if server persistence is unavailable. */ }
        }
      }
    } catch { /* Browser-local history remains available if the server is offline. */ }
  }

  function populateStoreTypes(types = STORE_TYPES) {
    const select = $('select[name="kind"]', form);
    if (!select) return;
    const current = select.value;
    select.replaceChildren(new Option('请选择门店类型', ''), ...types.map(type => new Option(type, type)));
    select.value = types.includes(current) ? current : '';
  }

  function saveCases() {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(cases)); }
    catch { notify('浏览器本地存储空间不足，门店信息未能保存。'); }
  }

  function notify(message) {
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('show'), 2800);
  }

  function openDatabase() {
    return new Promise((resolve, reject) => {
      if (!('indexedDB' in window)) return reject(new Error('浏览器不支持本地文件归档'));
      const request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = () => {
        if (!request.result.objectStoreNames.contains('drawings')) request.result.createObjectStore('drawings', { keyPath: 'id' });
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error || new Error('无法打开本地文件归档'));
    });
  }

  async function saveDrawingBlob(id, file) {
    const db = await openDatabase();
    return new Promise((resolve, reject) => {
      const tx = db.transaction('drawings', 'readwrite');
      tx.objectStore('drawings').put({ id, name: file.name, type: file.type, blob: file, savedAt: Date.now() });
      tx.oncomplete = () => { db.close(); resolve(); };
      tx.onerror = () => { const error = tx.error; db.close(); reject(error || new Error('写入文件失败')); };
      tx.onabort = () => { const error = tx.error; db.close(); reject(error || new Error('写入文件失败')); };
    });
  }

  async function removeDrawingBlob(id) {
    try {
      const db = await openDatabase();
      await new Promise((resolve, reject) => {
        const tx = db.transaction('drawings', 'readwrite');
        tx.objectStore('drawings').delete(id);
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
      db.close();
    } catch { /* The metadata can still be removed if browser storage is unavailable. */ }
  }

  async function downloadDrawing(file) {
    if (file.url) { const link=document.createElement('a'); link.href=file.url; link.download=file.name; link.click(); return; }
    try {
      const db = await openDatabase();
      const record = await new Promise((resolve, reject) => {
        const tx = db.transaction('drawings', 'readonly');
        const request = tx.objectStore('drawings').get(file.id);
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      db.close();
      if (!record?.blob) throw new Error('未找到已归档文件');
      const url = URL.createObjectURL(record.blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = file.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    } catch { notify('找不到已归档 DXF，请重新上传源文件。'); }
  }

  function activeStore() { return cases.find(item => item.id === activeStoreId); }
  function formatSize(bytes) {
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  function renderStoreList() {
    storeCount.textContent = `${cases.length} ${cases.length === 1 ? 'STORE' : 'STORES'}`;
    storeList.replaceChildren();
    if (!cases.length) {
      const empty = document.createElement('div');
      empty.className = 'store-empty';
      empty.textContent = '门店案例会显示在这里。';
      storeList.append(empty);
      return;
    }
    cases.forEach(item => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `store-row${item.id === activeStoreId ? ' active' : ''}`;
      button.setAttribute('aria-current', item.id === activeStoreId ? 'true' : 'false');
      const name = document.createElement('strong');
      name.textContent = item.brand || '未命名品牌';
      const meta = document.createElement('span');
      meta.textContent = [item.kind || '店型待补充', item.area_m2 ? `${item.area_m2} m²` : '面积待补充'].join(' · ');
      button.append(name, meta);
      button.addEventListener('click', () => { activeStoreId = item.id; render(); });
      storeList.append(button);
    });
  }

  function categoryCard(category, store) {
    const [id, title, description] = category;
    const files = store.files.filter(file => file.category === id);
    const card = document.createElement('article');
    card.className = 'drawing-card';
    const top = document.createElement('div');
    top.className = 'drawing-card-top';
    const heading = document.createElement('strong');
    heading.textContent = title;
    const number = document.createElement('span');
    number.textContent = `${String(files.length).padStart(2, '0')} FILE${files.length === 1 ? '' : 'S'}`;
    top.append(heading, number);
    const note = document.createElement('p');
    note.textContent = description;
    const uploadLabel = document.createElement('label');
    uploadLabel.className = 'drawing-upload';
    const input = document.createElement('input');
    input.type = 'file';
    input.multiple = true;
    input.accept = '.dxf';
    input.setAttribute('aria-label', `上传${title}`);
    input.addEventListener('change', () => addFiles(id, input.files));
    uploadLabel.append(input, document.createTextNode('＋ 上传图纸'));
    const filesBox = document.createElement('div');
    filesBox.className = 'drawing-files';
    files.forEach(file => {
      const row = document.createElement('div');
      row.className = 'drawing-file';
      const mark = document.createElement('span');
      mark.textContent = file.name.toLowerCase().endsWith('.dwg') ? 'DWG' : file.name.toLowerCase().endsWith('.dxf') ? 'DXF' : 'FILE';
      const filename = document.createElement('span');
      filename.className = 'file-name';
      filename.title = file.name;
      filename.textContent = file.name;
      const size = document.createElement('span');
      size.className = 'file-size';
      size.textContent = formatSize(file.size);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'dialog-close';
      remove.setAttribute('aria-label', `移除${file.name}`);
      remove.textContent = '×';
      remove.addEventListener('click', () => deleteFile(store.id, file.id));
      const download = document.createElement('button');
      download.type = 'button';
      download.className = 'drawing-file-action';
      download.textContent = '↓';
      download.title = '下载已归档文件';
      download.setAttribute('aria-label', `下载${file.name}`);
      download.disabled = !file.stored;
      download.addEventListener('click', () => downloadDrawing(file));
      row.append(mark, filename, size, download, remove);
      filesBox.append(row);
    });
    card.append(top, note, uploadLabel, filesBox);
    return card;
  }

  function renderDetail() {
    const store = activeStore();
    if (!store) {
      caseDetail.innerHTML = '<div class="case-empty"><div><div class="empty-mark">＋</div><h2>建立第一份门店案例</h2><p>记录品牌、店型、面积，并上传平面图和立面图 DXF，供后续查找相似案例。</p><button type="button" class="small-action" data-add-store>新增案例</button></div></div>';
      return;
    }
    caseDetail.replaceChildren();
    const overview = document.createElement('div');
    overview.className = 'case-overview';
    const copy = document.createElement('div');
    const title = document.createElement('h2');
    title.textContent = store.brand || '未命名品牌';
    const meta = document.createElement('p');
    meta.textContent = `已归档平面图 ${store.files.filter(x=>x.category==='plan').length} 张 · 立面图 ${store.files.filter(x=>x.category==='elevation').length} 张`;
    copy.append(title, meta);
    const kind = document.createElement('span');
    kind.className = 'case-kind';
    kind.textContent = store.kind || '门店类型待补充';
    overview.append(copy, kind);
    const metadata = document.createElement('section');
    metadata.className = 'store-metadata';
    const metadataHead = document.createElement('div');
    metadataHead.className = 'store-metadata-head';
    const metadataTitle = document.createElement('div');
    const metadataName = document.createElement('strong');
    metadataName.textContent = '案例检索标签';
    const metadataHint = document.createElement('small');
    metadataHint.textContent = '后续按品牌、店型和面积匹配相似案例。';
    metadataTitle.append(metadataName, metadataHint);
    const editMetadata = document.createElement('button');
    editMetadata.type = 'button';
    editMetadata.className = 'metadata-edit';
    editMetadata.dataset.editStore = store.id;
    editMetadata.textContent = '编辑元数据';
    metadataHead.append(metadataTitle, editMetadata);
    const metadataGrid = document.createElement('div');
    metadataGrid.className = 'metadata-grid';
    const addMetadataItem = (label, value, wide = false) => {
      const cell = document.createElement('div');
      cell.className = `metadata-item${wide ? ' wide' : ''}`;
      const heading = document.createElement('label'); heading.textContent = label;
      const content = document.createElement('strong'); content.textContent = value || '待补充';
      cell.append(heading, content); metadataGrid.append(cell);
    };
    addMetadataItem('品牌', store.brand || '待补充');
    addMetadataItem('店型', store.kind || '待选择');
    addMetadataItem('面积', store.area_m2 ? `${store.area_m2} m²` : '待补充');
    metadata.append(metadataHead, metadataGrid);
    const groups = document.createElement('div');
    groups.className = 'drawing-groups';
    const planGroup = document.createElement('section');
    planGroup.className = 'drawing-group';
    planGroup.innerHTML = '<div class="drawing-group-head"><strong>平面图</strong><span>仅归档 DXF 平面图</span></div>';
    const planGrid = document.createElement('div');
    planGrid.className = 'drawing-grid';
    planDrawings.forEach(item => planGrid.append(categoryCard(item, store)));
    planGroup.append(planGrid);
    const elevationGroup = document.createElement('section');
    elevationGroup.className = 'drawing-group';
    elevationGroup.innerHTML = '<div class="drawing-group-head"><strong>立面图</strong><span>仅归档 DXF 立面图</span></div>';
    const elevationGrid = document.createElement('div');
    elevationGrid.className = 'drawing-grid';
    elevations.forEach(item => elevationGrid.append(categoryCard(item, store)));
    elevationGroup.append(elevationGrid);
    groups.append(planGroup, elevationGroup);
    const note = document.createElement('div');
    note.className = 'history-note';
    note.textContent = '案例库仅保存平面图、立面图 DXF，以及品牌、店型、面积三个检索标签。';
    caseDetail.append(overview, metadata, groups, note);
  }

  async function renderGeneratedCases() {
    const list = $('#generatedCaseList');
    if (!list) return;
    try {
      const response = await fetch('/api/saved-cases');
      const cases = await response.json();
      $('#generatedCaseCount').textContent = `${cases.length} CASES`;
      list.replaceChildren();
      if (!cases.length) { const empty = document.createElement('div'); empty.className = 'store-empty'; empty.textContent = '存入的案例将只保留平面图、立面图及品牌、店型、面积标签。'; list.append(empty); return; }
      for (const item of cases) {
        const card = document.createElement('article'); card.className = 'case-output-card';
        const title = document.createElement('strong'); title.textContent = item.brand || '未标注品牌';
        const meta = document.createElement('p'); meta.textContent = `${item.kind || '店型待补'} · ${item.area_display || (item.area_m2 != null ? `${item.area_m2} m²` : '面积待补')}`;
        const files=document.createElement('div'); files.className='case-drawing-links';
        for(const drawing of item.drawings||[]){const link=document.createElement('a');link.href=drawing.url;link.download=drawing.name;link.textContent=`${drawing.category==='plan'?'平面图':'立面图'} · ${drawing.name}`;files.append(link)}
        card.append(title, meta, files); list.append(card);
      }
    } catch { /* The regular browser-side case archive remains available if server storage is offline. */ }
  }
  function render() { renderStoreList(); renderDetail(); renderGeneratedCases(); }

  async function addFiles(category, fileList) {
    const store = activeStore();
    if (!store || !fileList?.length) return;
    const files = [...fileList];
    const accepted = files.filter(file => /\.dxf$/i.test(file.name));
    if (accepted.length !== files.length) notify('案例库只接收 DXF 平面图或立面图。');
    let savedCount=0;
    for (const file of accepted) {
      try {
        const response=await fetch('/api/store-drawing',{method:'POST',headers:{'Content-Type':'application/dxf','X-Store-Id':store.id,'X-Drawing-Type':category,'X-File-Name':encodeURIComponent(file.name)},body:file});
        const data=await response.json();
        if(!response.ok)throw new Error(data.error||'DXF 上传失败');
        store.files=store.files.filter(x=>!(x.category===category&&x.name===file.name));
        store.files.push({...data.drawing,stored:true});
        savedCount++;
      } catch(error) { notify(`${file.name} 未能保存：${error.message}`); }
    }
    saveCases();
    render();
    if (savedCount) notify(`已归档 ${savedCount} 张 DXF 图纸。`);
  }

  async function deleteFile(storeId, fileId) {
    const store = cases.find(item => item.id === storeId);
    if (!store) return;
    const file=store.files.find(item=>item.id===fileId);
    if(file?.url){
      const response=await fetch('/api/delete-store-drawing',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({store_id:storeId,drawing_id:fileId})});
      const data=await response.json();
      if(!response.ok)return notify(data.error||'删除失败');
    } else await removeDrawingBlob(fileId);
    store.files = store.files.filter(file => file.id !== fileId);
    saveCases();
    render();
  }

  function showDialog(store = null) {
    editingStoreId = store?.id || null;
    form.reset();
    populateStoreTypes();
    $('#storeDialogTitle').textContent = store ? '编辑案例标签' : '新增历史案例';
    $('#saveStoreMeta').textContent = store ? '保存标签' : '创建案例';
    if (store) {
      form.elements.brand.value = store.brand || '';
      form.elements.kind.value = normalizeStoreType(store.kind);
      form.elements.area_m2.value = store.area_m2 ?? '';
    }
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    $('input[name="brand"]', form).focus();
  }

  document.addEventListener('click', event => {
    if (event.target.closest('[data-add-store]')) { showDialog(); return; }
    const edit = event.target.closest('[data-edit-store]');
    if (edit) { const store = cases.find(item => item.id === edit.dataset.editStore); if (store) showDialog(store); }
    if (event.target.closest('[data-close-dialog]')) dialog.close?.();
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const values = new FormData(form);
    const brand = String(values.get('brand') || '').trim();
    const kind = normalizeStoreType(values.get('kind'));
    const areaRaw = String(values.get('area_m2') || '').trim();
    const area_m2 = areaRaw ? Number(areaRaw) : null;
    if (!brand || !STORE_TYPES.includes(kind) || area_m2 === null || !Number.isFinite(area_m2) || area_m2 <= 0) return notify('请填写品牌、指定店型和有效面积。');
    const isNew = !editingStoreId;
    const changes = { brand, kind, area_m2 };
    let store = editingStoreId ? cases.find(item => item.id === editingStoreId) : null;
    if (store) Object.assign(store, changes);
    else {
      store = { id: crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}`, ...changes, files: [] };
      cases.unshift(store);
    }
    store.files = Array.isArray(store.files) ? store.files : [];
    activeStoreId = store.id;
    saveCases();
    const saveButton = $('#saveStoreMeta'); saveButton.disabled = true;
    let syncMessage = '';
    try { await saveMetadataToBackend(store); }
    catch (error) { syncMessage = `浏览器已保存；后端元数据同步失败：${error.message}`; }
    finally { saveButton.disabled = false; }
    render();
    dialog.close?.();
    editingStoreId = null;
    notify(syncMessage || (isNew ? `已创建「${brand}」历史案例。` : `「${brand}」案例标签已保存。`));
  });

  navButtons.forEach(button => button.addEventListener('click', () => {
    const view = button.dataset.nav;
    const history = view === 'history';
    homeView.hidden = view !== 'home';
    if (historySearchView) historySearchView.hidden = view !== 'history-search';
    historyView.hidden = !history;
    navButtons.forEach(item => item.classList.toggle('active', item === button));
    if (history) render();
  }));

  populateStoreTypes();
  render();
  saveCases();
  loadBackendMetadata();
})();

