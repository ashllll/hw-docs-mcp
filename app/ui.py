"""Minimal self-contained Web UI HTML (zero external CDNs)."""

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HW-Docs · Self-Hosted Hardware Datasheet Hub</title>
<style>
  :root {
    --bg:#0f172a; --card:#1e293b; --card2:#162033; --border:#334155;
    --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --green:#22c55e; --amber:#f59e0b; --red:#ef4444;
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }
  header { padding:16px 24px; border-bottom:1px solid var(--border); background:#111c33; display:flex; flex-wrap:wrap; gap:12px; justify-content:space-between; align-items:center; }
  header h1 { margin:0; font-size:18px; }
  .sub { font-size:12px; color:var(--muted); }
  main { max-width:1280px; margin:18px auto; padding:0 18px 40px; display:grid; gap:16px; }
  .layout { display:grid; grid-template-columns:300px 1fr; gap:16px; align-items:start; }
  @media (max-width:900px) { .layout { grid-template-columns:1fr; } }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; }
  .card h2 { margin:0 0 12px; font-size:15px; display:flex; align-items:center; justify-content:space-between; gap:8px; }
  input[type=text], select { padding:8px 10px; border-radius:6px; border:1px solid var(--border); background:#0f172a; color:var(--text); font-size:13px; }
  button { cursor:pointer; border:none; border-radius:6px; padding:7px 12px; font-size:12px; font-weight:600; background:var(--accent); color:#0b1120; }
  button:hover { filter:brightness(1.08); }
  button.sec { background:#334155; color:var(--text); }
  button.sm { padding:4px 8px; font-size:11px; }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .badge { display:inline-block; font-size:11px; padding:2px 7px; border-radius:999px; background:rgba(56,189,248,.16); color:var(--accent); font-family:monospace; }
  .badge.ok { background:rgba(34,197,94,.16); color:var(--green); }
  .badge.warn { background:rgba(245,158,11,.16); color:var(--amber); }
  .mono { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; }
  .muted { color:var(--muted); font-size:12px; }
  .dropzone { border:2px dashed var(--border); border-radius:8px; padding:16px; text-align:center; background:var(--card2); cursor:pointer; transition:.15s; }
  .dropzone.drag { border-color:var(--accent); background:rgba(56,189,248,.08); }
  .dev-item { padding:8px 10px; border-radius:6px; cursor:pointer; border:1px solid transparent; margin-bottom:4px; }
  .dev-item:hover { background:var(--card2); border-color:var(--border); }
  .dev-item.active { background:rgba(56,189,248,.14); border-color:var(--accent); }
  .hit { border:1px solid var(--border); border-radius:8px; padding:10px 12px; margin-bottom:8px; background:var(--card2); }
  pre { background:#0b1120; border:1px solid var(--border); border-radius:8px; padding:12px; overflow:auto; white-space:pre-wrap; word-break:break-word; font-size:12px; margin:8px 0 0; max-height:460px; }
  .modal { position:fixed; inset:0; background:rgba(0,0,0,.78); display:none; align-items:center; justify-content:center; padding:20px; z-index:99; }
  .modal.open { display:flex; }
  .modal-inner { background:var(--card); border:1px solid var(--border); border-radius:10px; max-width:92vw; max-height:92vh; overflow:auto; padding:14px; }
  .modal-inner img { max-width:100%; height:auto; display:block; border-radius:6px; background:#fff; }
  #toast { position:fixed; right:18px; bottom:18px; background:#22c55e; color:#052e16; padding:8px 14px; border-radius:8px; font-size:13px; font-weight:600; display:none; z-index:100; }
</style>
</head>
<body>
<header>
  <div>
    <h1>HW-Docs · 全自动硬件资料库</h1>
    <div class="sub">自动归类 + 三层索引（L1 总表 / L2 器件速查卡 / L3 页级 FTS5）· MCP 端点 <span id="mcpUrl" class="mono"></span></div>
  </div>
  <div class="row">
    <span id="statBadge" class="badge">0 器件 · 0 文档</span>
    <button class="sec" onclick="triggerIngest()">全库增量刷新</button>
  </div>
</header>

<main>
  <section class="card">
    <h2>页级全文检索（芯片型号 / 引脚 / 寄存器 / I2C 地址 / 原理图关键词）</h2>
    <div class="row">
      <input type="text" id="qInput" placeholder="例如：Strapping Pin / GPIO0 / INA226 / 0x40 / Power Supply" style="flex:1;min-width:220px" onkeydown="if(event.key==='Enter')doSearch()">
      <select id="catFilter" onchange="loadCatalog()">
        <option value="">全部分类</option>
        <option value="01-mcu-soc">01-mcu-soc (MCU/SoC)</option>
        <option value="02-boards">02-boards (开发板/原理图)</option>
        <option value="03-sensors-ic">03-sensors-ic (传感器/IC)</option>
        <option value="04-protocols-std">04-protocols-std (协议规范)</option>
        <option value="05-eda-assets">05-eda-assets (EDA/BOM)</option>
        <option value="06-misc">06-misc (其他)</option>
      </select>
      <button onclick="doSearch()">搜索</button>
    </div>
    <div id="searchResults" style="margin-top:12px"></div>
  </section>

  <div class="layout">
    <section class="card">
      <h2>上传资料（自动归类入库）</h2>
      <div class="row" style="margin-bottom:8px">
        <select id="hintCat" style="flex:1">
          <option value="">分类：自动识别</option>
          <option value="01-mcu-soc">01-mcu-soc</option>
          <option value="02-boards">02-boards</option>
          <option value="03-sensors-ic">03-sensors-ic</option>
          <option value="04-protocols-std">04-protocols-std</option>
          <option value="05-eda-assets">05-eda-assets</option>
          <option value="06-misc">06-misc</option>
        </select>
        <input type="text" id="hintDev" placeholder="可选器件名 slug" style="flex:1">
      </div>
      <div id="dropzone" class="dropzone" onclick="document.getElementById('fileInput').click()">
        <div>拖拽或点击选择 PDF / MD / TXT / CSV / 图片 / ZIP</div>
        <div class="muted" style="margin-top:4px">支持多文件与 SHA256 自动去重，或直接放入共享目录 99-inbox/</div>
        <input type="file" id="fileInput" multiple style="display:none" onchange="uploadFiles(this.files)">
      </div>
      <div id="uploadOut" class="muted" style="margin-top:8px"></div>

      <h2 style="margin-top:18px">器件目录</h2>
      <div id="deviceList" class="muted">加载中...</div>
    </section>

    <section class="card">
      <h2>
        <span id="cardTitle">器件速查卡（L2 README.md）</span>
        <span id="cardMeta" class="muted"></span>
      </h2>
      <div id="cardDocs" class="row" style="margin-bottom:8px"></div>
      <pre id="cardBody">请从左侧选择器件，或在上方搜索关键词。</pre>
    </section>
  </div>
</main>

<div id="imgModal" class="modal" onclick="if(event.target===this)this.classList.remove('open')">
  <div class="modal-inner">
    <div class="row" style="justify-content:space-between;margin-bottom:10px">
      <strong id="modalTitle">页面预览</strong>
      <button class="sec sm" onclick="document.getElementById('imgModal').classList.remove('open')">关闭</button>
    </div>
    <img id="modalImg" src="" alt="page preview">
  </div>
</div>

<div id="toast"></div>

<script>
document.getElementById('mcpUrl').textContent = location.origin + '/mcp';
let catalogData = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function toast(msg, err) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.style.background = err ? '#ef4444' : '#22c55e';
  t.style.color = err ? '#fff' : '#052e16';
  t.style.display = 'block';
  clearTimeout(t._t);
  t._t = setTimeout(() => t.style.display = 'none', 2600);
}

async function loadCatalog() {
  const cat = document.getElementById('catFilter').value;
  const r = await fetch('/api/catalog' + (cat ? '?category=' + encodeURIComponent(cat) : ''));
  catalogData = await r.json();
  document.getElementById('statBadge').textContent = `${catalogData.total_devices || 0} 器件 · ${catalogData.total_docs || 0} 文档`;
  const box = document.getElementById('deviceList');
  const devs = catalogData.devices || [];
  if (!devs.length) {
    box.innerHTML = '<div class="muted">当前资料库为空，拖入 PDF 或放入 99-inbox/ 即可自动归类。</div>';
    return;
  }
  box.innerHTML = devs.map(d => `
    <div class="dev-item" onclick="loadCard('${esc(d.device)}', this)">
      <div class="row" style="justify-content:space-between">
        <strong class="mono">${esc(d.device)}</strong>
        <span class="badge">${d.doc_count}</span>
      </div>
      <div class="muted">${esc(d.category)}</div>
    </div>`).join('');
}

async function loadCard(device, el) {
  document.querySelectorAll('.dev-item').forEach(x => x.classList.remove('active'));
  if (el) el.classList.add('active');
  const r = await fetch('/api/card/' + encodeURIComponent(device));
  if (!r.ok) { toast('读取速查卡失败', true); return; }
  const d = await r.json();
  document.getElementById('cardTitle').textContent = `速查卡：${d.device}`;
  document.getElementById('cardMeta').textContent = `${d.category} · ${d.docs.length} 份文档`;
  document.getElementById('cardDocs').innerHTML = (d.docs || []).map(doc => `
    <button class="sec sm" onclick="readPages('${esc(doc.doc_id)}', 1, Math.min(3, ${doc.total_pages}))">
      读正文 ${esc(doc.filename)} (${doc.total_pages}p)
    </button>
    ${doc.filename.toLowerCase().endsWith('.pdf') ? `<button class="sec sm" onclick="previewPage('${esc(doc.doc_id)}', 1, '${esc(doc.filename)}')">首页 PNG</button>` : ''}
  `).join('');
  document.getElementById('cardBody').textContent = d.readme_md || '(无内容)';
}

async function doSearch() {
  const q = document.getElementById('qInput').value.trim();
  if (!q) return;
  const cat = document.getElementById('catFilter').value;
  let url = `/api/search?q=${encodeURIComponent(q)}&limit=15`;
  if (cat) url += `&category=${encodeURIComponent(cat)}`;
  const r = await fetch(url);
  const d = await r.json();
  const hits = d.results || [];
  const box = document.getElementById('searchResults');
  if (!hits.length) {
    box.innerHTML = '<div class="muted">未检索到匹配页码。</div>';
    return;
  }
  box.innerHTML = hits.map(h => `
    <div class="hit">
      <div class="row" style="justify-content:space-between">
        <div>
          <span class="badge ok">${esc(h.device)}</span>
          <span class="mono">${esc(h.filename)}</span>
          <span class="badge">第 ${h.page} / ${h.total_pages} 页</span>
          <span class="muted">${esc(h.category)}</span>
        </div>
        <div class="row">
          <button class="sec sm" onclick="readPages('${esc(h.doc_id)}', ${h.page}, ${h.page})">读取该页正文</button>
          ${h.page_image_url ? `<button class="sm" onclick="previewPage('${esc(h.doc_id)}', ${h.page}, '${esc(h.filename)}')">预览该页 PNG</button>` : ''}
        </div>
      </div>
      <div class="muted" style="margin-top:6px;color:#cbd5e1">${esc(h.snippet)}</div>
    </div>`).join('');
}

async function readPages(docId, start, end) {
  const r = await fetch(`/api/doc/${encodeURIComponent(docId)}/pages?start=${start}&end=${end}`);
  if (!r.ok) { toast('读取页面失败', true); return; }
  const d = await r.json();
  document.getElementById('cardTitle').textContent = `${d.filename}（第 ${d.start_page}–${d.end_page} / ${d.total_pages} 页）`;
  document.getElementById('cardMeta').textContent = `doc_id: ${d.doc_id}`;
  document.getElementById('cardBody').textContent = (d.pages || []).map(p => `===== Page ${p.page} =====\n${p.content}`).join('\n\n');
}

function previewPage(docId, page, fname) {
  document.getElementById('modalTitle').textContent = `${fname} — 第 ${page} 页`;
  document.getElementById('modalImg').src = `/api/doc/${encodeURIComponent(docId)}/page/${page}.png?t=${Date.now()}`;
  document.getElementById('imgModal').classList.add('open');
}

async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const fd = new FormData();
  for (const f of fileList) fd.append('files', f);
  const hc = document.getElementById('hintCat').value;
  const hd = document.getElementById('hintDev').value.trim();
  if (hc) fd.append('hint_category', hc);
  if (hd) fd.append('hint_device', hd);
  const out = document.getElementById('uploadOut');
  out.textContent = '上传并归类索引中...';
  try {
    const r = await fetch('/api/upload', {method:'POST', body:fd});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || '上传失败');
    const summary = (d.results || []).map(x =>
      x.duplicate ? `跳过重复: ${x.orig_filename} -> ${x.device}` : `已入库: ${x.category}/${x.device}/${x.filename}`
    ).join(' | ');
    out.textContent = summary || '完成';
    toast('上传归类完成');
    loadCatalog();
  } catch (e) {
    out.textContent = e.message;
    toast(e.message, true);
  }
}

async function triggerIngest() {
  toast('开始全库增量扫描...');
  const r = await fetch('/api/ingest', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({rescan_all:true})});
  if (r.ok) {
    toast('全库索引刷新完成');
    loadCatalog();
  } else {
    toast('刷新失败', true);
  }
}

const dz = document.getElementById('dropzone');
dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('drag'); });
dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
dz.addEventListener('drop', e => { e.preventDefault(); dz.classList.remove('drag'); uploadFiles(e.dataTransfer.files); });

loadCatalog();
</script>
</body>
</html>
"""
