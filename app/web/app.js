/* 正页 PageFix · 前端交互 */
'use strict';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const S = {
  docId: null,
  doc: null,
  pages: [],
  cur: 0,
  cropOn: false,
  busy: 0,
  meta: null,
  exportType: 'pdf',
  exportMode: 'a4',
  exportDpi: 200,
  previewOpen: false,
  sessionDocs: new Set(),
};

/* ---------------- 基础工具 ---------------- */
function toast(msg, isErr = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = 'toast'; }, isErr ? 4200 : 2200);
}

function setBusy(on, text = '处理中…') {
  const el = $('#busy');
  if (on) {
    S.busy++;
    $('#busyText').textContent = text;
    el.hidden = false;
  } else {
    S.busy = Math.max(0, S.busy - 1);
    if (S.busy === 0) el.hidden = true;
  }
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('json') ? await res.json() : await res.text();
  if (!res.ok) {
    const msg = (data && data.error) || (typeof data === 'string' ? data : '') || `请求失败 (${res.status})`;
    throw new Error(msg);
  }
  return data;
}

function fmtSize(bytes) {
  if (!bytes) return '0 B';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0, n = bytes;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i > 0 ? 1 : 0)} ${u[i]}`;
}

const curPage = () => S.pages[S.cur] || null;

/* 给资源地址追加缓存版本号：服务端缩略图地址本身可能已带 ?v= */
const vurl = (u, v) => (u ? u + (u.includes('?') ? '&' : '?') + 'v=' + (v || 0) : u);

/* 服务端返回的 ocr 摘要 -> 界面用的 _ocr */
const mapPages = (arr) => (arr || []).map((p) => ({
  ...p,
  _ocr: p.ocr ? { text: p.ocr.text, count: p.ocr.count } : null,
}));

function downloadFile(url, name) {
  const a = document.createElement('a');
  a.href = url;
  if (name) a.download = name;
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/* ---------------- 初始化 ---------------- */
async function boot() {
  try {
    S.meta = await api('/api/meta');
    renderFilters();
    renderTemplates();
    renderOcrStatus();
  } catch (e) {
    toast('无法连接服务端：' + e.message, true);
  }
  await startFresh();
  bindGlobal();
}

function renderOcrStatus() {
  const el = $('#ocrStatus');
  if (!el) return;
  const ocr = S.meta?.ocr || {};
  if (ocr.ready) {
    el.className = 'ocr-status ready';
    el.innerHTML = `<i class="dot"></i><span>本地引擎就绪 · ${ocr.backend || ''}</span>`;
  } else {
    el.className = 'ocr-status off';
    el.innerHTML = `<i class="dot"></i><span title="${escapeHtml(ocr.error || '')}">OCR 引擎不可用 · 当前环境缺少 onnxruntime</span>`;
  }
}

/* 每次打开都是全新会话：默认新建空白文档，不再恢复上次扫描内容。
   仍保留 ?doc=<id> 显式打开指定文档（分享链接）。 */
async function startFresh() {
  const fromUrl = new URLSearchParams(location.search).get('doc');
  if (fromUrl) {
    try {
      await loadDoc(fromUrl);
      return;
    } catch (_) { /* 文档已清理或不存在，落到新建空白文档 */ }
  }
  try { localStorage.removeItem('cs:lastDoc'); } catch (_) { /* 忽略 */ }
  try {
    await createDoc('未命名扫描');
  } catch (e) {
    S.docId = null;
    S.pages = [];
    S.cur = 0;
    renderAll();
    toast('新建空白文档失败：' + e.message, true);
  }
}

/* ---------------- 关闭页面自动清空 ---------------- */
let sessionPurged = false;

function purgeSessionOnClose() {
  if (sessionPurged) return;
  sessionPurged = true;
  const ids = [...S.sessionDocs];
  S.sessionDocs.clear();
  try { localStorage.removeItem('cs:lastDoc'); } catch (_) { /* 忽略 */ }
  ids.forEach((id) => {
    const url = `/api/documents/${encodeURIComponent(id)}/purge`;
    let queued = false;
    try {
      if (navigator.sendBeacon) queued = navigator.sendBeacon(url);
    } catch (_) { queued = false; }
    if (!queued) {
      try {
        fetch(url, { method: 'POST', keepalive: true, credentials: 'same-origin' });
      } catch (_) { /* 页面正在卸载，尽力而为 */ }
    }
  });
}

/* ---------------- 文档 ---------------- */
async function createDoc(name) {
  const d = await api('/api/documents', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  S.docId = d.id;
  S.pages = [];
  S.cur = 0;
  S.sessionDocs.add(d.id);
  $('#docTitle').value = d.name;
  renderAll();
  return d.id;
}

async function loadDoc(id) {
  const d = await api('/api/documents/' + id);
  S.docId = d.id;
  S.doc = d;
  S.pages = mapPages(d.pages);
  S.cur = Math.min(S.cur, Math.max(0, S.pages.length - 1));
  S.sessionDocs.add(d.id);
  $('#docTitle').value = d.name;
  renderAll();
}

function renderAll() {
  renderThumbs();
  renderStage();
  renderMeta();
}

/* ---------------- 缩略图 ---------------- */
function renderThumbs() {
  const wrap = $('#thumbs');
  $('#pageCount').textContent = S.pages.length;
  wrap.innerHTML = '';
  S.pages.forEach((p, i) => {
    const el = document.createElement('div');
    el.className = 'thumb' + (i === S.cur ? ' active' : '');
    el.draggable = true;
    el.dataset.i = i;
    el.innerHTML = `
      <img src="${vurl(p.thumb, p._v)}" alt="第 ${i + 1} 页" loading="lazy" />
      <span class="tnum">${i + 1}</span>
      <button class="tdel" title="删除">×</button>`;
    el.addEventListener('click', (ev) => {
      if (ev.target.classList.contains('tdel')) { deletePage(p.id); return; }
      S.cur = i;
      S.cropOn = false;
      $('#chkCrop').checked = false;
      renderAll();
    });
    el.addEventListener('dragstart', (ev) => {
      ev.dataTransfer.setData('text/plain', String(i));
      ev.dataTransfer.effectAllowed = 'move';
      el.classList.add('dragging');
    });
    el.addEventListener('dragend', () => el.classList.remove('dragging'));
    el.addEventListener('dragover', (ev) => { ev.preventDefault(); el.classList.add('drop-target'); });
    el.addEventListener('dragleave', () => el.classList.remove('drop-target'));
    el.addEventListener('drop', async (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      el.classList.remove('drop-target');
      const from = parseInt(ev.dataTransfer.getData('text/plain'), 10);
      if (Number.isNaN(from) || from === i) return;
      const arr = S.pages.slice();
      const [moved] = arr.splice(from, 1);
      arr.splice(i, 0, moved);
      S.pages = arr;
      S.cur = i;
      renderAll();
      try {
        await api(`/api/documents/${S.docId}/reorder`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ order: S.pages.map((x) => x.id) }),
        });
      } catch (e) { toast('排序保存失败：' + e.message, true); }
    });
    wrap.appendChild(el);
  });
}

/* ---------------- 画布 ---------------- */
function renderStage() {
  const p = curPage();
  const empty = $('#emptyState');
  const wrapEl = $('#canvasWrap');
  const img = $('#pageImg');

  if (!p) {
    empty.hidden = false;
    wrapEl.hidden = true;
    $('#navIdx').textContent = '0 / 0';
    return;
  }
  empty.hidden = true;
  wrapEl.hidden = false;

  const src = S.cropOn ? (p.source || p.preview) : p.preview;
  const v = p._v || 0;
  img.src = vurl(src, v);
  $('#navIdx').textContent = `${S.cur + 1} / ${S.pages.length}`;
  $('#btnPrev').disabled = S.cur <= 0;
  $('#btnNext').disabled = S.cur >= S.pages.length - 1;
  $$('.filter').forEach((b) => b.classList.toggle('on', b.dataset.f === (p.filter || 'original')));

  img.onload = () => { drawCrop(); renderMeta(); };
  if (img.complete) { drawCrop(); renderMeta(); }
  if (S.cropOn) drawCrop();
  else $('#cropLayer').innerHTML = '';
}

let cropEls = null;

function drawCrop() {
  const layer = $('#cropLayer');
  const img = $('#pageImg');
  if (!S.cropOn) { layer.innerHTML = ''; cropEls = null; layer.classList.remove('active'); return; }
  const p = curPage();
  if (!p || !p.corners) { layer.innerHTML = ''; cropEls = null; return; }

  const W = img.naturalWidth || 1;
  const H = img.naturalHeight || 1;
  const vb = `0 0 ${W} ${H}`;
  // 只在尺寸变化时重建结构；拖动过程中只改坐标，节点不动，
  // 否则每帧 innerHTML 都会把被抓取的节点删掉，指针捕获随之失效
  if (!cropEls || layer.getAttribute('viewBox') !== vb) buildCrop(layer, W, H);
  paintCrop(p.corners, W, H);
}

function buildCrop(layer, W, H) {
  layer.setAttribute('viewBox', `0 0 ${W} ${H}`);
  layer.classList.add('active');
  const rCorner = Math.max(W, H) / 42;
  const rEdge = Math.max(W, H) / 62;
  const hitCorner = Math.max(W, H) / 20;
  const hitEdge = Math.max(W, H) / 24;
  const cornerG = [0, 1, 2, 3]
    .map((i) => `<g class="handle-g" data-h="${i}"><circle class="hit" r="${hitCorner}"/><circle class="handle" r="${rCorner}"/></g>`)
    .join('');
  const edgeG = [0, 1, 2, 3]
    .map((i) => `<g class="handle-g" data-e="${i}"><circle class="hit" r="${hitEdge}"/><circle class="handle edge" r="${rEdge}"/></g>`)
    .join('');
  layer.innerHTML = `
    <defs>
      <mask id="cutMask">
        <rect x="0" y="0" width="${W}" height="${H}" fill="white"/>
        <polygon id="cutPoly" fill="black"/>
      </mask>
    </defs>
    <rect class="shade" x="0" y="0" width="${W}" height="${H}" mask="url(#cutMask)"/>
    <polygon class="edge" id="edgePoly"/>
    ${cornerG}
    ${edgeG}
  `;
  cropEls = {
    poly: layer.querySelector('#edgePoly'),
    maskPoly: layer.querySelector('#cutPoly'),
    corners: [0, 1, 2, 3].map((i) => layer.querySelector(`[data-h="${i}"]`)),
    edges: [0, 1, 2, 3].map((i) => layer.querySelector(`[data-e="${i}"]`)),
  };
  layer.onpointerdown = onCropDown;
}

function paintCrop(corners, W, H) {
  if (!cropEls) return;
  const pts = corners.map(([x, y]) => [x * W, y * H]);
  const poly = pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
  cropEls.poly.setAttribute('points', poly);
  cropEls.maskPoly.setAttribute('points', poly);
  pts.forEach((p, i) => {
    cropEls.corners[i].setAttribute('transform', `translate(${p[0].toFixed(1)},${p[1].toFixed(1)})`);
    const n = pts[(i + 1) % 4];
    const mx = (p[0] + n[0]) / 2;
    const my = (p[1] + n[1]) / 2;
    cropEls.edges[i].setAttribute('transform', `translate(${mx.toFixed(1)},${my.toFixed(1)})`);
  });
}

let dragState = null;

function onCropDown(ev) {
  const g = ev.target && ev.target.closest ? ev.target.closest('.handle-g') : null;
  if (!g) return;
  const p = curPage();
  if (!p || !p.corners) return;
  ev.preventDefault();
  const img = $('#pageImg');
  dragState = {
    kind: g.dataset.h !== undefined ? 'corner' : 'edge',
    idx: parseInt(g.dataset.h ?? g.dataset.e, 10),
    rect: img.getBoundingClientRect(),
    x0: ev.clientX,
    y0: ev.clientY,
    start: p.corners.map((c) => c.slice()),
  };
  const layer = $('#cropLayer');
  try { layer.setPointerCapture(ev.pointerId); } catch (e) { /* 老浏览器忽略 */ }
  layer.addEventListener('pointermove', onCropMove);
  layer.addEventListener('pointerup', onCropUp);
  layer.addEventListener('pointercancel', onCropUp);
}

function onCropMove(ev) {
  if (!dragState) return;
  const p = curPage();
  if (!p) return;
  const { rect, kind, idx, x0, y0, start } = dragState;
  const nx = clamp01((ev.clientX - rect.left) / rect.width);
  const ny = clamp01((ev.clientY - rect.top) / rect.height);
  // 位移统一按「相对起点」算，避免逐帧累加造成的漂移
  const dx = (ev.clientX - x0) / rect.width;
  const dy = (ev.clientY - y0) / rect.height;
  const cs = start.map((c) => c.slice());

  if (kind === 'corner') {
    cs[idx] = [nx, ny];
  } else {
    // 边中点：整条边沿自身法向平移，只改位置不改倾角
    const a = idx;
    const b = (idx + 1) % 4;
    const ex = (start[b][0] - start[a][0]) * rect.width;
    const ey = (start[b][1] - start[a][1]) * rect.height;
    const len = Math.hypot(ex, ey) || 1;
    const nvx = -ey / len;
    const nvy = ex / len;
    const moveX = dx * rect.width;
    const moveY = dy * rect.height;
    const along = moveX * nvx + moveY * nvy;
    const ox = (nvx * along) / rect.width;
    const oy = (nvy * along) / rect.height;
    cs[a] = [clamp01(start[a][0] + ox), clamp01(start[a][1] + oy)];
    cs[b] = [clamp01(start[b][0] + ox), clamp01(start[b][1] + oy)];
  }
  p.corners = cs;
  paintCrop(cs, $('#pageImg').naturalWidth || 1, $('#pageImg').naturalHeight || 1);
}

const clamp01 = (v) => Math.min(1, Math.max(0, v));

async function onCropUp(ev) {
  const layer = $('#cropLayer');
  if (dragState) {
    try { layer.releasePointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
  }
  layer.removeEventListener('pointermove', onCropMove);
  layer.removeEventListener('pointerup', onCropUp);
  layer.removeEventListener('pointercancel', onCropUp);
  const p = curPage();
  if (!p || !p.corners) { dragState = null; return; }
  dragState = null;
  await saveCorners(p);
}

async function saveCorners(p) {
  try {
    setBusy(true, '重新裁切…');
    const r = await api(`/api/pages/${p.id}/reprocess`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ corners: p.corners }),
    });
    p._v = (p._v || 0) + 1;
    p.thumb = r.page.thumb;
    renderThumbs();
    // 保持裁剪视图，仅刷新底图
    const img = $('#pageImg');
    const src = S.cropOn ? p.source : p.preview;
    img.src = vurl(src, p._v);
  } catch (e) {
    toast('裁切失败：' + e.message, true);
  } finally {
    setBusy(false);
  }
}

/* ---------------- 上传 ---------------- */
const IMG_RE = /\.(jpe?g|png|webp|bmp|gif|tiff?)$/i;
const HEIC_RE = /\.(heic|heif)$/i;

async function uploadFiles(fileList) {
  const picked = [...fileList].filter((f) => f.type.startsWith('image/') || IMG_RE.test(f.name) || HEIC_RE.test(f.name));
  const heic = picked.filter((f) => HEIC_RE.test(f.name));
  const files = picked.filter((f) => !HEIC_RE.test(f.name));
  // 后端没有 pillow-heif，HEIC 解不了，提前说清楚，别让用户等一轮才看到“格式不支持”
  if (heic.length) {
    toast(`${heic.length} 张 HEIC/HEIF 无法直接读取：请用手机相机「兼容性最佳」拍摄，或先转成 JPG`, true);
  }
  if (!files.length) {
    if (!heic.length) toast('未找到可导入的图片', true);
    return;
  }

  if (!S.docId) await createDoc();
  const batch = 3;
  let ok = 0;
  for (let i = 0; i < files.length; i += batch) {
    const chunk = files.slice(i, i + batch);
    const fd = new FormData();
    chunk.forEach((f) => fd.append('files', f));
    fd.append('filter_name', 'enhance');
    fd.append('auto_detect', 'true');
    try {
      setBusy(true, `导入 ${i + 1}-${Math.min(i + batch, files.length)} / ${files.length}`);
      const r = await api(`/api/documents/${S.docId}/pages`, { method: 'POST', body: fd });
      ok += r.pages.length;
      const fresh = await api('/api/documents/' + S.docId);
      const keep = S.pages.length;
      S.doc = fresh;
      S.pages = mapPages(fresh.pages);
      if (r.pages.length) S.cur = Math.min(keep, S.pages.length - 1);
      renderAll();
    } catch (e) {
      toast('导入失败：' + e.message, true);
      break;
    } finally {
      setBusy(false);
    }
  }
  if (ok) toast(`已导入 ${ok} 页`);
}

/* ---------------- 页面操作 ---------------- */
async function reprocess(patch, label = '应用滤镜…') {
  const p = curPage();
  if (!p) return;
  try {
    setBusy(true, label);
    const r = await api(`/api/pages/${p.id}/reprocess`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    Object.assign(p, { rotation: r.page.rotation, filter: r.page.filter, corners: r.page.corners });
    p._v = (p._v || 0) + 1;
    p.thumb = r.page.thumb;
    renderThumbs();
    if (!S.cropOn) {
      const img = $('#pageImg');
      img.src = vurl(p.preview, p._v);
    }
    $('#metaSize').textContent = `${r.page.width} × ${r.page.height}`;
    $$('.filter').forEach((b) => b.classList.toggle('on', b.dataset.f === p.filter));
  } catch (e) {
    toast('处理失败：' + e.message, true);
  } finally {
    setBusy(false);
  }
}

async function deletePage(pageId) {
  if (!confirm('删除这一页？')) return;
  try {
    await api('/api/pages/' + pageId, { method: 'DELETE' });
    S.pages = S.pages.filter((p) => p.id !== pageId);
    S.cur = Math.min(S.cur, Math.max(0, S.pages.length - 1));
    renderAll();
  } catch (e) { toast('删除失败：' + e.message, true); }
}

/* ---------------- 渲染控件 ---------------- */
function renderFilters() {
  const wrap = $('#filters');
  wrap.innerHTML = '';
  (S.meta?.filters || []).forEach((f) => {
    const b = document.createElement('button');
    b.className = 'filter';
    b.dataset.f = f.key;
    b.innerHTML = `<span class="swatch"></span><span>${f.label}</span>`;
    b.addEventListener('click', () => reprocess({ filter: f.key }, '切换滤镜…'));
    wrap.appendChild(b);
  });
}

function renderTemplates() {
  const wrap = $('#idTpl');
  wrap.innerHTML = '';
  (S.meta?.templates || []).forEach((t, i) => {
    const b = document.createElement('button');
    b.dataset.v = t.key;
    b.textContent = t.label;
    if (i === 0) b.classList.add('on');
    b.addEventListener('click', () => {
      $$('#idTpl button').forEach((x) => x.classList.remove('on'));
      b.classList.add('on');
    });
    wrap.appendChild(b);
  });
}

function renderMeta() {
  const p = curPage();
  const hasPage = !!p;
  $('#btnDelPage').disabled = !hasPage;
  $('#btnOcrPage').disabled = !hasPage;
  $('#btnOcrAll').disabled = !S.pages.length;
  $('#btnRotL').disabled = !hasPage;
  $('#btnRotR').disabled = !hasPage;
  $('#btnRedetect').disabled = !hasPage;
  $('#chkCrop').disabled = !hasPage;
  if (!p) {
    $('#metaSize').textContent = '—';
    $('#metaIdx').textContent = '—';
    $('#ocrBox').hidden = true;
    return;
  }
  const img = $('#pageImg');
  $('#metaSize').textContent = img.naturalWidth ? `${img.naturalWidth} × ${img.naturalHeight}` : '—';
  $('#metaIdx').textContent = `${S.cur + 1} / ${S.pages.length}`;
  $('#ocrBox').hidden = !p._ocr;
  if (p._ocr) {
    $('#ocrStat').textContent = `${p._ocr.count} 行`;
    $('#ocrText').textContent = p._ocr.text || '（未识别到文字）';
  }
}

/* ---------------- 事件绑定 ---------------- */
function bindGlobal() {
  // 关闭/离开页面时自动清空本次会话文档；从 bfcache 返回时重新加载为空白会话
  window.addEventListener('pagehide', purgeSessionOnClose);
  window.addEventListener('beforeunload', purgeSessionOnClose);
  window.addEventListener('pageshow', (e) => { if (e.persisted) window.location.reload(); });

  // 文件选择
  $('#btnPick').addEventListener('click', () => $('#fileInput').click());
  $('#btnAddPage').addEventListener('click', () => $('#fileInput').click());
  $('#fileInput').addEventListener('change', async (e) => {
    await uploadFiles(e.target.files);
    e.target.value = '';
  });
  $('#btnCamera').addEventListener('click', () => $('#cameraInput').click());
  $('#cameraInput').addEventListener('change', async (e) => {
    await uploadFiles(e.target.files);
    e.target.value = '';
  });

  // 拖拽导入
  let dragDepth = 0;
  window.addEventListener('dragenter', (e) => {
    if (S.previewOpen || !e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return;
    dragDepth++;
    $('#dropOverlay').hidden = false;
  });
  window.addEventListener('dragleave', () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $('#dropOverlay').hidden = true;
  });
  window.addEventListener('dragover', (e) => { if (!S.previewOpen && e.dataTransfer?.types.includes('Files')) e.preventDefault(); });
  window.addEventListener('drop', async (e) => {
    if (S.previewOpen || !e.dataTransfer?.files?.length) return;
    e.preventDefault();
    dragDepth = 0;
    $('#dropOverlay').hidden = true;
    await uploadFiles(e.dataTransfer.files);
  });

  // 粘贴
  window.addEventListener('paste', async (e) => {
    if (S.previewOpen) return;
    const items = [...(e.clipboardData?.items || [])].filter((i) => i.type.startsWith('image/'));
    if (!items.length) return;
    e.preventDefault();
    const files = items.map((i) => i.getAsFile()).filter(Boolean);
    await uploadFiles(files);
  });

  // 标题
  $('#docTitle').addEventListener('change', async (e) => {
    const name = e.target.value.trim() || '未命名扫描';
    if (!S.docId) return;
    try {
      await api('/api/documents/' + S.docId, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      toast('已重命名');
    } catch (err) { toast('重命名失败：' + err.message, true); }
  });

  // 翻页
  $('#btnPrev').addEventListener('click', () => go(-1));
  $('#btnNext').addEventListener('click', () => go(1));
  const go = (d) => {
    const n = S.cur + d;
    if (n < 0 || n >= S.pages.length) return;
    S.cur = n;
    S.cropOn = $('#chkCrop').checked;
    renderAll();
  };

  // 裁剪开关
  $('#chkCrop').addEventListener('change', (e) => {
    S.cropOn = e.target.checked;
    if (S.cropOn && !curPage()?.corners) {
      toast('本页没有检测到边界，可手动拖动四角');
    }
    renderStage();
  });

  // 旋转
  $('#btnRotL').addEventListener('click', () => {
    const p = curPage(); if (!p) return;
    reprocess({ rotation: ((p.rotation || 0) + 270) % 360 }, '旋转…');
  });
  $('#btnRotR').addEventListener('click', () => {
    const p = curPage(); if (!p) return;
    reprocess({ rotation: ((p.rotation || 0) + 90) % 360 }, '旋转…');
  });
  $('#btnRedetect').addEventListener('click', async () => {
    const p = curPage(); if (!p) return;
    S.cropOn = true;
    $('#chkCrop').checked = true;
    // 交给服务端重新检测：临时重置为整图再触发检测
    try {
      setBusy(true, '检测边界…');
      const res = await fetch(`/api/pages/${p.id}/redetect`, { method: 'POST' });
      const r = await res.json();
      if (!res.ok) throw new Error(r.error || '检测失败');
      p.corners = r.page.corners;
      p._v = (p._v || 0) + 1;
      p.thumb = r.page.thumb;
      renderAll();
    } catch (e) {
      toast('检测失败：' + e.message, true);
    } finally { setBusy(false); }
  });
  $('#btnDelPage').addEventListener('click', () => {
    const p = curPage(); if (p) deletePage(p.id);
  });

  // OCR
  $('#btnOcrPage').addEventListener('click', ocrPage);
  $('#btnOcrAll').addEventListener('click', ocrAll);
  $('#btnCopyText').addEventListener('click', async () => {
    const t = $('#ocrText').textContent;
    try { await navigator.clipboard.writeText(t); toast('已复制'); }
    catch { toast('复制失败，请手动选择文本', true); }
  });

  // 导出
  $('#btnExport').addEventListener('click', openExport);
  $('#btnDoExport').addEventListener('click', doExport);

  // 打印预览
  $('#btnPrint').addEventListener('click', openPreview);
  $('#mbPrint').addEventListener('click', openPreview);
  $('#btnPpClose').addEventListener('click', closePreview);
  $('#btnPpPrint').addEventListener('click', printPreview);
  window.addEventListener('beforeprint', onBeforePrint);
  window.addEventListener('afterprint', onAfterPrint);
  // 工作区内 Ctrl/⌘+P 先进入预览，由用户确认版式后再触发系统打印；
  // 已在预览模式内则放行浏览器默认打印，确保打印的就是预览版式。
  window.addEventListener('keydown', (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;
    if (e.key.toLowerCase() !== 'p') return;
    if (S.previewOpen) {
      // 预览里放行系统打印，但页面图还没就绪时先拦住，避免打出空白页
      if ($('#btnPpPrint').disabled) {
        e.preventDefault();
        toast('页面正在加载，请稍候再打印');
      }
      return;
    }
    e.preventDefault();
    openPreview();
  }, true);
  $('#expType').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    $$('#expType button').forEach((x) => x.classList.remove('on'));
    b.classList.add('on');
    S.exportType = b.dataset.v;
    syncExportFields();
  });
  $('#expMode').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    $$('#expMode button').forEach((x) => x.classList.remove('on'));
    b.classList.add('on');
    S.exportMode = b.dataset.v;
  });
  $('#expDpi').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    $$('#expDpi button').forEach((x) => x.classList.remove('on'));
    b.classList.add('on');
    S.exportDpi = parseInt(b.dataset.v, 10);
  });

  // 文档库
  $('#btnLibrary').addEventListener('click', openLibrary);
  $('#btnNewDoc').addEventListener('click', async () => {
    await createDoc();
    closeModal($('#modalLibrary'));
    toast('已新建文档');
  });

  // 证件
  $('#btnIdcard').addEventListener('click', () => { openModal($('#modalIdcard')); });
  $('#btnDoIdcard').addEventListener('click', doIdcard);

  // 弹窗关闭
  $$('[data-close]').forEach((b) => b.addEventListener('click', () => closeModal(b.closest('.modal'))));
  $$('.modal').forEach((m) => m.addEventListener('click', (e) => { if (e.target === m) closeModal(m); }));
  window.addEventListener('keydown', (e) => {
    if (S.previewOpen) {
      // 预览模式下只响应 Esc 退出，避免方向键/Delete 误操作背后的页面列表
      if (e.key === 'Escape') { e.preventDefault(); closePreview(); }
      return;
    }
    if (e.key === 'Escape') $$('.modal').forEach((m) => m.hidden || closeModal(m));
    if (e.target.matches('input, textarea')) return;
    if (e.key === 'ArrowLeft') { const b = $('#btnPrev'); if (!b.disabled) b.click(); }
    if (e.key === 'ArrowRight') { const b = $('#btnNext'); if (!b.disabled) b.click(); }
    if (e.key === 'Delete' && S.pages.length && !$$('.modal').some((m) => !m.hidden)) {
      const p = curPage();
      if (p) deletePage(p.id);
    }
  });

  // 移动端
  $('#mbPick').addEventListener('click', () => $('#fileInput').click());
  $('#mbFilter').addEventListener('click', () => {
    $('#inspector').classList.toggle('open');
    $('#pagesPanel').classList.remove('open');
  });
  $('#mbPages').addEventListener('click', () => {
    $('#pagesPanel').classList.toggle('open');
    $('#inspector').classList.remove('open');
  });
  $('#mbIdcard').addEventListener('click', () => { openModal($('#modalIdcard')); });
}

/* ---------------- OCR ---------------- */
async function ocrPage() {
  const p = curPage();
  if (!p) { toast('请先导入页面', true); return; }
  if (!S.meta?.ocr?.ready) { toast('OCR 引擎未就绪：' + (S.meta?.ocr?.error || '未安装'), true); return; }
  try {
    setBusy(true, '识别文字…');
    const r = await api(`/api/pages/${p.id}/ocr`, { method: 'POST' });
    p._ocr = { text: r.text, count: r.count, grid: r.grid };
    renderMeta();
    $('#ocrBox').hidden = false;
    toast(`识别完成，共 ${r.count} 行`);
  } catch (e) {
    toast('识别失败：' + e.message, true);
  } finally { setBusy(false); }
}

async function ocrAll() {
  if (!S.pages.length) { toast('请先导入页面', true); return; }
  if (!S.meta?.ocr?.ready) { toast('OCR 引擎未就绪：' + (S.meta?.ocr?.error || '未安装'), true); return; }
  try {
    setBusy(true, `识别 ${S.pages.length} 页…`);
    const r = await api(`/api/documents/${S.docId}/ocr`, { method: 'POST' });
    r.pages.forEach((x) => {
      const p = S.pages.find((y) => y.id === x.page_id);
      if (p) p._ocr = { text: x.text, count: x.count };
    });
    renderMeta();
    toast('全部识别完成');
  } catch (e) {
    toast('识别失败：' + e.message, true);
  } finally { setBusy(false); }
}

/* ---------------- 打印预览 ---------------- */
let previewToken = 0;
let previewDirectPrint = false;
let previewInertEls = null;

function previewDocName() {
  return ($('#docTitle').value || '').trim() || '未命名扫描';
}

function setPreviewInert(on) {
  if (on) {
    previewInertEls = $$('body > *').filter((el) => el.id !== 'printPreview' && el.tagName !== 'SCRIPT');
    previewInertEls.forEach((el) => { el.inert = true; });
  } else if (previewInertEls) {
    previewInertEls.forEach((el) => { el.inert = false; });
    previewInertEls = null;
  }
}

/* 按当前页面顺序生成 A4 纸张版式；使用全尺寸处理图（full）保证打印清晰度 */
function buildPreview() {
  const box = $('#printPreview');
  const sheets = $('#ppSheets');
  const name = previewDocName();
  const total = S.pages.length;

  $('#ppDocName').textContent = name;
  $('#ppDocName').title = name;
  $('#ppMeta').textContent = `自适应纸张 · 共 ${total} 页`;
  box.setAttribute('aria-label', `打印预览：${name}`);
  sheets.innerHTML = '';

  const frag = document.createDocumentFragment();
  S.pages.forEach((p, i) => {
    const sheet = document.createElement('section');
    sheet.className = 'print-sheet';
    sheet.setAttribute('aria-label', `第 ${i + 1} 页，共 ${total} 页`);

    const body = document.createElement('div');
    body.className = 'print-sheet-body';
    const img = document.createElement('img');
    img.src = vurl(p.full || p.preview, p._v);
    img.alt = `${name} 第 ${i + 1} 页`;
    img.draggable = false;
    img.loading = 'eager';
    body.appendChild(img);

    const foot = document.createElement('div');
    foot.className = 'print-sheet-foot';
    const docName = document.createElement('span');
    docName.className = 'pf-name';
    docName.textContent = name;
    const pageNo = document.createElement('span');
    pageNo.className = 'pf-num';
    pageNo.textContent = `第 ${i + 1} 页 / 共 ${total} 页`;
    foot.append(docName, pageNo);

    sheet.append(body, foot);
    frag.appendChild(sheet);
  });
  sheets.appendChild(frag);
}

/* 等所有页面图加载并解码完成（带超时），避免打印早于图片就绪出现空白页 */
async function waitPreviewImages(timeout = 8000) {
  const imgs = $$('#ppSheets img');
  if (!imgs.length) return true;
  const ready = (im) => new Promise((resolve) => {
    const done = () => {
      const d = typeof im.decode === 'function' ? im.decode().catch(() => {}) : Promise.resolve();
      d.then(() => resolve(im.naturalWidth > 0));
    };
    if (im.complete) { done(); return; }
    im.addEventListener('load', done, { once: true });
    im.addEventListener('error', done, { once: true });
  });
  const all = Promise.all(imgs.map(ready)).then((rs) => rs.every(Boolean));
  const timeoutP = new Promise((resolve) => setTimeout(() => resolve(false), timeout));
  return Promise.race([all, timeoutP]);
}

async function openPreview() {
  if (!S.pages.length) { toast('还没有可预览的页面', true); return false; }
  if (S.previewOpen) return true;
  // 让正在编辑的文档标题先失焦提交，预览页脚与保存的名称保持一致
  if (document.activeElement === $('#docTitle')) $('#docTitle').blur();

  const box = $('#printPreview');
  const btn = $('#btnPpPrint');
  S.previewOpen = true;
  const token = ++previewToken;
  buildPreview();
  box.hidden = false;
  document.body.classList.add('preview-open');
  setPreviewInert(true);
  $('#ppViewport').scrollTop = 0;

  btn.disabled = true;
  btn.textContent = '加载中…';
  const ok = await waitPreviewImages();
  if (!S.previewOpen || token !== previewToken) return false;
  btn.disabled = false;
  btn.textContent = '打印';
  if (!ok) toast('部分页面图片未加载完成，可稍候再打印', true);
  btn.focus({ preventScroll: true });
  return ok;
}

function closePreview() {
  if (!S.previewOpen) return;
  S.previewOpen = false;
  previewToken++;
  $('#printPreview').hidden = true;
  $('#ppSheets').innerHTML = '';
  document.body.classList.remove('preview-open');
  setPreviewInert(false);
  const btn = $('#btnPrint');
  if (btn) btn.focus({ preventScroll: true });
}

async function printPreview() {
  if (!S.previewOpen) return;
  const btn = $('#btnPpPrint');
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const ok = await waitPreviewImages(6000);
    if (!S.previewOpen) return;
    if (!ok) toast('有页面图片尚未加载完成，打印结果可能缺页', true);
    // 等两帧让布局稳定，再唤起系统打印对话框
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    if (!S.previewOpen) return;
    window.print();
  } finally {
    setTimeout(() => {
      if (!S.previewOpen) return;
      btn.disabled = false;
      btn.textContent = '打印';
    }, 200);
  }
}

/* 浏览器菜单打印 / 预览内 Ctrl+P 的兜底：确保打印内容始终是预览纸张 */
function onBeforePrint() {
  if (S.previewOpen || !S.pages.length) return;
  buildPreview();
  $('#printPreview').hidden = false;
  previewDirectPrint = true;
}

function onAfterPrint() {
  if (!previewDirectPrint) return;
  previewDirectPrint = false;
  if (!S.previewOpen) {
    $('#printPreview').hidden = true;
    $('#ppSheets').innerHTML = '';
  }
}

/* ---------------- 导出 ---------------- */
function openExport() {
  if (!S.pages.length) { toast('还没有可导出的页面', true); return; }
  $('#exportResult').hidden = true;
  syncExportFields();
  openModal($('#modalExport'));
}

function syncExportFields() {
  const t = S.exportType;
  $('#fieldPdfMode').style.display = t === 'pdf' ? '' : 'none';
  $('#fieldDpi').style.display = t === 'pdf' ? '' : 'none';
  $('#chkSearchable').closest('.field').style.display = t === 'pdf' ? '' : 'none';
  $('#inpGap').closest('.field').style.display = t === 'long' ? '' : 'none';
}

async function doExport() {
  const btn = $('#btnDoExport');
  btn.disabled = true;
  const box = $('#exportResult');
  box.hidden = false;
  box.innerHTML = '正在生成，请稍候…';
  try {
    const payload = {
      type: S.exportType,
      mode: S.exportMode,
      dpi: S.exportDpi,
      searchable: $('#chkSearchable').checked,
      watermark: $('#inpWatermark').value.trim(),
      gap: parseInt($('#inpGap').value, 10) || 0,
    };
    const r = await api(`/api/documents/${S.docId}/export`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    box.innerHTML = `
      <div>生成成功：<a href="${r.file}" download="${r.name}">${r.name}</a></div>
      <div style="color:var(--muted);margin-top:4px">${fmtSize(r.size)}${r.pages ? ` · ${r.pages} 页` : ''}${r.text_layer ? ' · 含文字层' : ''}</div>`;
    downloadFile(r.file, r.name);
  } catch (e) {
    box.innerHTML = `<span class="err">导出失败：${e.message}</span>`;
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- 文档库 ---------------- */
async function openLibrary() {
  openModal($('#modalLibrary'));
  const grid = $('#libGrid');
  grid.innerHTML = '<div style="color:var(--muted);font-size:12px">加载中…</div>';
  try {
    const docs = await api('/api/documents');
    grid.innerHTML = '';
    $('#libEmpty').hidden = docs.length > 0;
    docs.forEach((d) => {
      const el = document.createElement('div');
      el.className = 'lib-item' + (d.id === S.docId ? ' on' : '');
      const date = new Date(d.updated_at * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
      el.innerHTML = `
        <div class="lib-thumb ${d.thumb ? '' : 'empty-thumb'}">${d.thumb ? `<img src="${d.thumb}" loading="lazy">` : '空文档'}</div>
        <div class="lib-meta">
          <div class="lib-name">${escapeHtml(d.name)}</div>
          <div class="lib-sub">${d.page_count} 页 · ${date}</div>
        </div>
        <button class="lib-del" title="删除">×</button>`;
      el.addEventListener('click', async (ev) => {
        if (ev.target.classList.contains('lib-del')) {
          ev.stopPropagation();
          if (!confirm(`删除文档「${d.name}」？此操作不可恢复。`)) return;
          await api('/api/documents/' + d.id, { method: 'DELETE' });
          if (d.id === S.docId) {
            S.docId = null; S.pages = []; S.cur = 0;
            S.sessionDocs.delete(d.id);
            $('#docTitle').value = '未命名扫描';
            renderAll();
          }
          openLibrary();
          return;
        }
        await loadDoc(d.id);
        closeModal($('#modalLibrary'));
      });
      grid.appendChild(el);
    });
  } catch (e) {
    grid.innerHTML = `<span class="err">加载失败：${e.message}</span>`;
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* ---------------- 证件拼版 ---------------- */
async function doIdcard() {
  const input = $('#idFiles');
  if (!input.files.length) { toast('请先选择证件照片', true); return; }
  const btn = $('#btnDoIdcard');
  btn.disabled = true;
  const box = $('#idResult');
  box.hidden = false;
  box.textContent = '正在排版…';
  try {
    const fd = new FormData();
    [...input.files].forEach((f) => fd.append('files', f));
    const tpl = $('#idTpl button.on')?.dataset.v || 'idcard';
    fd.append('template', tpl);
    fd.append('fmt', $('#chkIdPdf').checked ? 'pdf' : 'jpg');
    const r = await api('/api/idcard', { method: 'POST', body: fd });
    box.innerHTML = `<div>生成成功：<a href="${r.file}" download="${r.name}">${r.name}</a></div>
      <div style="color:var(--muted);margin-top:4px">${fmtSize(r.size)} · A4 300dpi</div>`;
    downloadFile(r.file, r.name);
  } catch (e) {
    box.innerHTML = `<span class="err">生成失败：${e.message}</span>`;
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- 弹窗 ---------------- */
function openModal(m) { m.hidden = false; }
function closeModal(m) { if (m) m.hidden = true; }

boot();
