(() => {
  const form = document.querySelector('#surveyForm');
  if (!form) return;
  const openingRows = document.querySelector('#openingRows');
  const columnRows = document.querySelector('#columnRows');
  const submitButton = document.querySelector('#generateDrawing');
  const result = document.querySelector('#surveyResult');
  const notice = message => {
    if (typeof window.toast === 'function') window.toast(message);
    else window.alert(message);
  };

  function field(label, name, type = 'number', value = '', options = null) {
    const wrap = document.createElement('label');
    wrap.textContent = label;
    let input;
    if (options) {
      input = document.createElement('select');
      options.forEach(([optionValue, optionLabel]) => {
        const option = document.createElement('option');
        option.value = optionValue;
        option.textContent = optionLabel;
        input.append(option);
      });
    } else {
      input = document.createElement('input');
      input.type = type;
      if (type === 'number') { input.min = '0'; input.step = '10'; }
      if (type === 'text') input.maxLength = 40;
      input.value = value;
    }
    input.dataset.field = name;
    input.required = true;
    wrap.append(input);
    return wrap;
  }

  function addOpening() {
    const row = document.createElement('div');
    row.className = 'survey-repeat-row';
    row.append(
      field('所在墙面', 'side', 'number', '', [['south', '南墙'], ['north', '北墙'], ['west', '西墙'], ['east', '东墙']]),
      field('类型', 'kind', 'number', '', [['window', '窗'], ['door', '门洞']]),
      field('距墙端位置', 'offset', 'number', '0'),
      field('宽度', 'width', 'number', '1200'),
      field('高度', 'height', 'number', '1200'),
      field('窗台高度', 'sill', 'number', '900'),
      removeButton(row),
    );
    openingRows.append(row);
  }

  function addColumn() {
    const row = document.createElement('div');
    row.className = 'survey-repeat-row column-row';
    row.append(
      field('距西侧墙 X', 'x', 'number', '1000'),
      field('距南侧墙 Y', 'y', 'number', '1000'),
      field('柱宽', 'width', 'number', '400'),
      field('柱深', 'depth', 'number', '400'),
      removeButton(row),
    );
    columnRows.append(row);
  }

  function removeButton(row) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'survey-remove';
    button.setAttribute('aria-label', '移除此项');
    button.textContent = '×';
    button.addEventListener('click', () => row.remove());
    return button;
  }

  const rowValues = (container, fields) => [...container.querySelectorAll('.survey-repeat-row')]
    .map(row => Object.fromEntries(fields.map(name => [name, row.querySelector(`[data-field="${name}"]`).value])))
    .filter(item => Object.values(item).some(value => value !== ''));

  document.querySelector('#addOpening').addEventListener('click', addOpening);
  document.querySelector('#addColumn').addEventListener('click', addColumn);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    const data = new FormData(form);
    const payload = {
      projectName: data.get('projectName'),
      width: Number(data.get('width')),
      depth: Number(data.get('depth')),
      height: Number(data.get('height')),
      wallThickness: Number(data.get('wallThickness')),
      entrance: {
        side: data.get('entranceSide'), offset: Number(data.get('entranceOffset')),
        width: Number(data.get('entranceWidth')), height: Number(data.get('entranceHeight')),
      },
      openings: rowValues(openingRows, ['side', 'kind', 'offset', 'width', 'height', 'sill']).map(item => ({
        ...item, offset: Number(item.offset), width: Number(item.width), height: Number(item.height), sill: Number(item.sill),
      })),
      columns: rowValues(columnRows, ['x', 'y', 'width', 'depth']).map(item => ({
        x: Number(item.x), y: Number(item.y), width: Number(item.width), depth: Number(item.depth),
      })),
    };
    submitButton.disabled = true;
    submitButton.innerHTML = '正在生成图纸…';
    try {
      const response = await fetch('/api/generate-drawings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      const contentType = response.headers.get('content-type') || '';
      if (!contentType.includes('application/json')) {
        const detail = (await response.text()).replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 140);
        throw new Error(`本地服务没有返回生成结果（HTTP ${response.status}）。请打开新版页面地址 127.0.0.1:8766。${detail}`);
      }
      const output = await response.json();
      if (!response.ok) throw new Error(output.error || '图纸生成失败');
      const cleanName = String(output.name || 'survey-drawing').replace(/[\\/:*?"<>|]/g, '_').slice(0, 60);
      const previewUrl = output.preview_url;
      document.querySelector('#surveyResultTitle').textContent = `${output.name} · 平面与立面`;
      document.querySelector('#surveyResultMeta').textContent = `平面图 1 张 + 立面图 4 张 · ${output.dimensions.width} × ${output.dimensions.depth} × ${output.dimensions.height} mm · 门窗 ${output.opening_count} 处 · 柱 ${output.column_count} 处`;
      document.querySelector('#surveyPreview').src = previewUrl;
      document.querySelector('#openVectorPreview').href = output.preview_url;
      const download = document.querySelector('#surveyDownloadDxf');
      download.href = output.dxf_url;
      download.download = `${cleanName}.dxf`;
      result.hidden = false;
      result.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      notice('图纸底稿已生成，可预览 SVG 并下载 DXF。');
    } catch (error) {
      notice(`生成失败：${String(error.message || error).slice(0, 180)}`);
    } finally {
      submitButton.disabled = false;
      submitButton.innerHTML = '生成平面与立面图 <span>→</span>';
    }
  });
})();
