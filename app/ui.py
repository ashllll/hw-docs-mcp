"""Self-contained Web Console (no external CDN dependencies) for hw-docs-mcp v2.0."""

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>HW-Docs 硬件文档库 &amp; MCP 控制台 v2</title>
<style>
  :root {
    --bg: #0f172a; --card: #1e293b; --card2: #162033; --border: #334155;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.55;
  }
  header {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;
    padding: 12px 22px; border-bottom: 1px solid var(--border); background: #0b1220;
    position: sticky; top: 0; z-index: 20;
  }
  header h1 { margin: 0; font-size: 18px; display: flex; align-items: center; gap: 8px; }
  .header-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .pill { font-size: 11px; padding: 3px 9px; border-radius: 999px; background: #1e293b; color: var(--accent); border: 1px solid #334155; }
  .pill.ok { color: var(--ok); border-color: #166534; }
  .pill.warn { color: var(--warn); border-color: #92400e; }
  .token-input { width: 170px; padding: 5px 9px; font-size: 12px; }
  .wrap { display: grid; grid-template-columns: 310px 1fr; gap: 18px; padding: 18px 22px; max-width: 1640px; margin: 0 auto; }
  @media (max-width: 960px) { .wrap { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 15px; margin-bottom: 14px; }
  .card h2 { margin: 0 0 10px; font-size: 15px; color: var(--accent); display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .dropzone {
    border: 2px dashed #475569; border-radius: 10px; padding: 18px 12px; text-align: center;
    cursor: pointer; transition: .15s; background: #0f172a80;
  }
  .dropzone.drag { border-color: var(--accent); background: #0ea5e920; }
  .dropzone p { margin: 4px 0; color: var(--muted); font-size: 12.5px; }
  .btn {
    background: var(--accent); color: #082f49; border: none; border-radius: 7px;
    padding: 6px 12px; font-weight: 600; cursor: pointer; font-size: 12.5px; white-space: nowrap;
  }
  .btn:hover { filter: brightness(1.08); }
  .btn.sec { background: #334155; color: var(--text); }
  .btn.sm { padding: 4px 9px; font-size: 11.5px; }
  .btn.warn { background: #78350f; color: #fde68a; }
  input[type=text], input[type=password], select {
    background: #0f172a; border: 1px solid var(--border); color: var(--text);
    border-radius: 7px; padding: 7px 10px; font-size: 13px;
  }
  input[type=text], input[type=password] { width: 100%; }
  .search-bar { display: flex; gap: 8px; flex-wrap: wrap; }
  .search-bar input { flex: 1; min-width: 180px; }
  .search-bar select { width: auto; min-width: 125px; }
  .cat-group { margin-bottom: 12px; }
  .cat-title { font-size: 11.5px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin: 8px 0 4px; }
  .dev-item {
    display: flex; justify-content: space-between; align-items: center;
    padding: 6px 9px; border-radius: 7px; cursor: pointer; font-size: 13px; margin-bottom: 2px;
  }
  .dev-item:hover, .dev-item.active { background: #334155; color: #fff; }
  .badge { font-size: 11px; padding: 1px 7px; border-radius: 999px; background: #0f172a; color: var(--muted); border: 1px solid #334155; }
  .badge.ok { color: var(--ok); border-color: #166534; }
  .badge.warn { color: var(--warn); border-color: #92400e; }
  .badge.info { color: var(--accent); border-color: #0369a1; }
  .hit { border: 1px solid var(--border); border-radius: 9px; padding: 11px 13px; margin-bottom: 10px; background: #0f172a80; }
  .hit-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 5px; }
  .hit-snip { font-size: 13px; color: #cbd5e1; white-space: pre-wrap; word-break: break-word; }
  .errata-box {
    margin-top: 8px; padding: 7px 10px; border-radius: 7px;
    background: #451a0366; border: 1px solid #92400e; font-size: 12px; color: #fde68a;
  }
  .errata-box a { color: #fbbf24; cursor: pointer; text-decoration: underline; margin-left: 6px; }
  .doc-row {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
    padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; margin-bottom: 6px; background: var(--card2);
  }
  .doc-actions { display: flex; gap: 6px; flex-wrap: wrap; }
  pre.md {
    background: #0b1220; border: 1px solid var(--border); border-radius: 9px;
    padding: 13px; overflow: auto; max-height: 460px; font-size: 12.5px; white-space: pre-wrap;
  }
  .toc-tree { max-height: 360px; overflow: auto; font-size: 13px; }
  .toc-row {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 4px 8px; border-radius: 6px; cursor: pointer;
  }
  .toc-row:hover { background: #334155; }
  .reg-table { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }
  .reg-table th, .reg-table td { border: 1px solid var(--border); padding: 5px 8px; text-align: left; vertical-align: top; }
  .reg-table th { background: #0b1220; color: var(--accent); }
  .log { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: var(--muted); max-height: 150px; overflow: auto; margin-top: 8px; }
  .roi-toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; }
  .roi-toolbar input { width: 160px; padding: 5px 8px; font-size: 12px; }
  .page-img { max-width: 100%; border-radius: 8px; border: 1px solid var(--border); margin-top: 6px; background: #fff; }
  .muted { color: var(--muted); font-size: 12.5px; }
  .mcp-box { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; background: #0b1220; padding: 9px; border-radius: 8px; border: 1px solid var(--border); word-break: break-all; }
</style>
</head>
<body>
<header>
  <h1>🔌 HW-Docs 硬件文档库 <span class="pill" id="verPill">v2.0</span></h1>
  <div class="header-right">
    <span class="pill" id="capPill">检测能力中…</span>
    <span id="stats" class="muted">加载中…</span>
    <input type="password" id="tokenInput" class="token-input" placeholder="Bearer Token (可选)" title="如后端配置了 MCP_AUTH_TOKEN（默认同时保护写接口；仅显式设 PROTECT_REST_MUTATIONS=0 可关闭），请在此填入" />
  </div>
</header>

<div class="wrap">
  <aside>
    <div class="card">
      <h2>📤 拖入上传文档 <button class="btn sec sm" id="rescanBtn">重新扫描</button></h2>
      <div class="dropzone" id="dropzone">
        <strong>点击或拖拽文件到此</strong>
        <p>支持 PDF / Markdown / TXT / CSV / 图片 / <b>.svd</b> / <b>.kicad_sch</b> / <b>.kicad_sym</b> / ZIP</p>
        <p>自动识别芯片型号、建目录树、解析寄存器与网表</p>
        <input type="file" id="fileInput" multiple style="display:none" />
      </div>
      <div class="log" id="uploadLog"></div>
    </div>

    <div class="card">
      <h2>📚 器件目录 (L1)</h2>
      <input type="text" id="filterDev" placeholder="过滤器件名 / 类别…" style="margin-bottom:8px" />
      <div id="catalogList" class="muted">加载中…</div>
    </div>

    <div class="card">
      <h2>🤖 MCP 接入地址</h2>
      <div class="mcp-box" id="mcpUrl"></div>
      <p class="muted" style="margin:6px 0 0">Streamable HTTP (<code>/mcp</code>) · 支持 8 个工具：<code>hw_catalog</code> / <code>hw_get_card</code> / <code>hw_get_toc</code> / <code>hw_search</code> / <code>hw_read_pages</code> / <code>hw_render_region</code> / <code>hw_lookup_register</code> / <code>hw_ingest</code></p>
    </div>
  </aside>

  <main>
    <div class="card">
      <h2>🔎 全文混合检索 (双路 FTS5 + 同义词 + 勘误联动)</h2>
      <div class="search-bar">
        <input type="text" id="searchInput" placeholder="输入关键词，如：ESP32-S3 GPIO0 strapping / 深度睡眠功耗 / SPI1 / ADC…" />
        <select id="docTypeSelect" title="按文档类型过滤">
          <option value="">全部文档类型</option>
          <option value="datasheet">Datasheet</option>
          <option value="trm">TRM / 参考手册</option>
          <option value="errata">Errata / 勘误表</option>
          <option value="schematic">Schematic / 原理图</option>
          <option value="pinout">Pinout / 引脚图</option>
          <option value="svd">CMSIS-SVD 寄存器</option>
          <option value="appnote">AppNote / 应用笔记</option>
          <option value="guide">Guide / 指南</option>
        </select>
        <button class="btn" id="searchBtn">检索</button>
      </div>
      <div id="searchResults" style="margin-top:12px"></div>
    </div>

    <div class="card" id="detailCard">
      <h2 id="detailTitle">📄 器件速查卡 (L2)</h2>
      <div id="detailBody" class="muted">在左侧选择一个器件，或上方输入关键词开始检索。</div>
    </div>

    <div class="card" id="tocCard" style="display:none">
      <h2 id="tocTitle">📑 文档层级目录 (TOC) <button class="btn sec sm" onclick="document.getElementById('tocCard').style.display='none'">关闭</button></h2>
      <div id="tocBody" class="toc-tree"></div>
    </div>

    <div class="card" id="regCard" style="display:none">
      <h2 id="regTitle">🧮 CMSIS-SVD 寄存器速查</h2>
      <div class="search-bar" style="margin-bottom:8px">
        <input type="text" id="regQueryInput" placeholder="输入外设/寄存器/位域关键字，如 GPIO / CR1 / ENABLE…" />
        <button class="btn sm" id="regSearchBtn">查询寄存器</button>
      </div>
      <div id="regBody" class="muted"></div>
    </div>

    <div class="card" id="viewerCard" style="display:none">
      <h2 id="viewerTitle">📖 页面阅读器 &amp; 高清 ROI 裁剪</h2>
      <div id="viewerToolbar" class="roi-toolbar" style="display:none"></div>
      <div id="viewerBody"></div>
    </div>
  </main>
</div>

<script>
const $ = s => document.querySelector(s);
let catalogData = null;
let currentDevice = null;
let currentView = { docId: null, page: 1, isImage: false };

const tokenInput = $('#tokenInput');
tokenInput.value = sessionStorage.getItem('hw_docs_token') || '';
tokenInput.addEventListener('change', () => {
  const v = tokenInput.value.trim();
  if (v) sessionStorage.setItem('hw_docs_token', v);
  else sessionStorage.removeItem('hw_docs_token');
});

function authHeaders(extra = {}) {
  const tok = tokenInput.value.trim();
  return tok ? Object.assign({ 'Authorization': 'Bearer ' + tok }, extra) : extra;
}

$('#mcpUrl').textContent = location.origin + '/mcp';

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

function jsArg(v) {
  return esc(JSON.stringify(String(v == null ? '' : v)));
}

async function loadHealth() {
  try {
    const r = await fetch('/health');
    const h = await r.json();
    const caps = h.capabilities || {};
    const pill = $('#capPill');
    const syncTxt = h.sync_status === 'syncing' ? ' · 后台同步中' : '';
    pill.textContent = `${caps.fts_tokenizer || 'fts5'} · SVD:${caps.svd_parser || 'xml'} · KiCad:${caps.kicad_parser || 'sexpr'}${syncTxt}`;
    pill.className = 'pill ' + (h.sync_status === 'syncing' ? 'warn' : 'ok');
    if (h.sync_status === 'syncing') setTimeout(loadHealth, 3000);
  } catch (e) {}
}

async function loadCatalog() {
  try {
    const r = await fetch('/api/catalog');
    if (!r.ok) return;
    catalogData = await r.json();
    $('#stats').textContent = `${catalogData.total_devices || 0} 器件 · ${catalogData.total_docs || 0} 文档`;
    renderCatalog();
  } catch (e) {
    $('#catalogList').innerHTML = '<div class="muted">加载目录失败。</div>';
  }
}

function renderCatalog() {
  if (!catalogData) return;
  const kw = ($('#filterDev').value || '').trim().toLowerCase();
  const byCat = {};
  for (const d of (catalogData.devices || [])) {
    if (kw && !d.device.toLowerCase().includes(kw) && !d.category.toLowerCase().includes(kw)) continue;
    (byCat[d.category] = byCat[d.category] || []).push(d);
  }
  const cats = Object.keys(byCat).sort();
  if (!cats.length) {
    $('#catalogList').innerHTML = '<div class="muted">暂无匹配的器件文档，拖入文件即可自动入库。</div>';
    return;
  }
  let html = '';
  for (const c of cats) {
    html += `<div class="cat-group"><div class="cat-title">${esc(c)}</div>`;
    for (const d of byCat[c]) {
      const act = currentDevice === d.device ? ' active' : '';
      html += `<div class="dev-item${act}" data-dev="${esc(d.device)}">
        <span>${esc(d.device)}</span>
        <span class="badge">${d.doc_count}</span>
      </div>`;
    }
    html += '</div>';
  }
  $('#catalogList').innerHTML = html;
  document.querySelectorAll('.dev-item').forEach(el => {
    el.onclick = () => loadCard(el.dataset.dev);
  });
}

async function loadCard(device) {
  currentDevice = device;
  renderCatalog();
  $('#tocCard').style.display = 'none';
  $('#detailTitle').innerHTML = `<span>📄 器件速查卡 · ${esc(device)}</span>`;
  $('#detailBody').innerHTML = '<span class="muted">加载中…</span>';
  const r = await fetch('/api/card/' + encodeURIComponent(device));
  if (!r.ok) {
    $('#detailBody').innerHTML = '<span class="muted">未找到该器件。</span>';
    return;
  }
  const data = await r.json();
  let docsHtml = '';
  let hasSvd = false;
  for (const doc of (data.docs || [])) {
    const ext = (doc.ext || (doc.filename && doc.filename.includes('.') ? '.' + doc.filename.split('.').pop() : '')).toLowerCase();
    if (ext === '.svd' || doc.doc_type === 'svd') hasSvd = true;
    const canImg = ['.pdf', '.png', '.jpg', '.jpeg', '.webp'].includes(ext);
    docsHtml += `<div class="doc-row">
      <div>
        <strong>${esc(doc.filename)}</strong>
        <span class="badge info">${esc(doc.doc_type)}</span>
        ${doc.version ? `<span class="badge">${esc(doc.version)}</span>` : ''}
        <span class="muted">${doc.total_pages} 页</span>
      </div>
      <div class="doc-actions">
        <button class="btn sec sm" onclick="viewToc(${jsArg(doc.doc_id)}, ${jsArg(doc.filename)})">目录 TOC</button>
        <button class="btn sec sm" onclick="viewPages(${jsArg(doc.doc_id)}, 1, 3)">读文本</button>
        ${canImg ? `<button class="btn sm" onclick="viewRegion(${jsArg(doc.doc_id)}, 1, 150, '')">原图 / ROI</button>` : ''}
      </div>
    </div>`;
  }
  $('#detailBody').innerHTML = docsHtml + `<pre class="md">${esc(data.readme_md || '')}</pre>`;
  if (hasSvd) {
    $('#regCard').style.display = 'block';
    $('#regTitle').textContent = `🧮 CMSIS-SVD 寄存器速查 · ${device}`;
    searchRegisters(device, '');
  } else {
    $('#regCard').style.display = 'none';
  }
}

async function searchRegisters(device, query) {
  const dev = device || currentDevice;
  if (!dev) return;
  $('#regBody').innerHTML = '<span class="muted">查询中…</span>';
  const url = `/api/registers?device=${encodeURIComponent(dev)}&q=${encodeURIComponent(query || '')}&limit=30`;
  const r = await fetch(url);
  if (!r.ok) {
    $('#regBody').innerHTML = '<span class="muted">寄存器查询失败。</span>';
    return;
  }
  const data = await r.json();
  const regs = data.registers || [];
  if (!regs.length) {
    $('#regBody').innerHTML = '<span class="muted">未找到匹配的寄存器。</span>';
    return;
  }
  let html = `<table class="reg-table"><thead><tr><th>外设</th><th>寄存器</th><th>绝对地址</th><th>偏移</th><th>读写 / 复位</th><th>位域与说明</th></tr></thead><tbody>`;
  for (const reg of regs) {
    const flds = (reg.fields || []).slice(0, 12).map(f => `<code>${esc(f.name)}${esc(f.bits)}</code>`).join(' ');
    html += `<tr>
      <td><b>${esc(reg.peripheral)}</b><div class="muted">${esc(reg.base_address)}</div></td>
      <td><code>${esc(reg.reg_name)}</code></td>
      <td><code>${esc(reg.abs_address)}</code></td>
      <td><code>${esc(reg.address_offset)}</code></td>
      <td>${esc(reg.access || '-')}<div class="muted">${esc(reg.reset_value)}</div></td>
      <td>${esc(reg.description || '')}${flds ? `<div style="margin-top:3px">${flds}</div>` : ''}</td>
    </tr>`;
  }
  html += '</tbody></table>';
  $('#regBody').innerHTML = html;
}

$('#regSearchBtn').onclick = () => searchRegisters(currentDevice, $('#regQueryInput').value.trim());
$('#regQueryInput').onkeydown = e => { if (e.key === 'Enter') searchRegisters(currentDevice, $('#regQueryInput').value.trim()); };

async function viewToc(docId, filename) {
  $('#tocCard').style.display = 'block';
  $('#tocTitle').innerHTML = `<span>📑 目录树 · ${esc(filename)}</span><button class="btn sec sm" onclick="document.getElementById('tocCard').style.display='none'">关闭</button>`;
  $('#tocBody').innerHTML = '<span class="muted">加载目录中…</span>';
  const r = await fetch(`/api/doc/${encodeURIComponent(docId)}/toc`);
  if (!r.ok) { $('#tocBody').innerHTML = '<span class="muted">加载目录失败</span>'; return; }
  const data = await r.json();
  const nodes = data.nodes || [];
  if (!nodes.length) {
    $('#tocBody').innerHTML = '<span class="muted">该文档未包含结构化书签/章节目录。</span>';
    return;
  }
  let html = '';
  for (const n of nodes) {
    const pad = Math.max(0, (n.level - 1) * 14);
    html += `<div class="toc-row" style="padding-left:${8 + pad}px" onclick="viewPages(${jsArg(docId)}, ${n.start_page}, ${Math.min(n.end_page, n.start_page + 2)})">
      <span>${esc(n.title)} ${n.has_tables ? '<span class="badge info">表</span>' : ''}</span>
      <span class="muted">p.${n.start_page}${n.end_page > n.start_page ? '-' + n.end_page : ''}</span>
    </div>`;
  }
  $('#tocBody').innerHTML = html;
  $('#tocCard').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

async function doSearch() {
  const q = $('#searchInput').value.trim();
  const dt = $('#docTypeSelect').value;
  if (!q) return;
  $('#searchResults').innerHTML = '<div class="muted">检索中…</div>';
  let url = `/api/search?q=${encodeURIComponent(q)}&limit=20`;
  if (dt) url += `&doc_type=${encodeURIComponent(dt)}`;
  const r = await fetch(url);
  if (!r.ok) {
    $('#searchResults').innerHTML = '<div class="muted">检索请求失败。</div>';
    return;
  }
  const data = await r.json();
  const hits = data.results || [];
  if (!hits.length) {
    $('#searchResults').innerHTML = '<div class="muted">未命中任何页面。</div>';
    return;
  }
  let html = '';
  for (const h of hits) {
    const canImg = Boolean(h.page_image_url);
    let errHtml = '';
    if (h.errata_warnings && h.errata_warnings.length) {
      const items = h.errata_warnings.map(ew => {
        const eid = ew.errata_doc_id || ew.doc_id || '';
        const esnip = ew.warning_snippet || ew.snippet || '';
        return `<div>• <b>${esc(ew.filename)}</b> p.${ew.page}: ${esc(esnip)} ${eid ? `<a onclick="viewPages(${jsArg(eid)}, ${ew.page}, ${ew.page})">查看勘误</a>` : ''}</div>`;
      }).join('');
      errHtml = `<div class="errata-box">⚠️ <strong>同器件 Silicon Errata 勘误预警：</strong>${items}</div>`;
    }
    html += `<div class="hit">
      <div class="hit-head">
        <div>
          <strong>${esc(h.device)}</strong> / ${esc(h.filename)}
          <span class="badge info">${esc(h.doc_type)}</span>
          <span class="badge">p.${h.page}/${h.total_pages}</span>
          ${h.section ? `<span class="badge ok">${esc(h.section)}</span>` : ''}
        </div>
        <div class="doc-actions">
          <button class="btn sec sm" onclick="viewPages(${jsArg(h.doc_id)}, ${h.page}, ${h.page})">看文本</button>
          <button class="btn sec sm" onclick="viewToc(${jsArg(h.doc_id)}, ${jsArg(h.filename)})">目录</button>
          ${canImg ? `<button class="btn sm" onclick="viewRegion(${jsArg(h.doc_id)}, ${h.page}, 150, '')">原图</button>
                      <button class="btn warn sm" onclick="viewRegion(${jsArg(h.doc_id)}, ${h.page}, 350, '', ${jsArg(q)})">高清 ROI</button>` : ''}
        </div>
      </div>
      <div class="hit-snip">${esc(h.snippet || '')}</div>
      ${errHtml}
    </div>`;
  }
  $('#searchResults').innerHTML = html;
}

async function viewPages(docId, start, end) {
  $('#viewerCard').style.display = 'block';
  $('#viewerToolbar').style.display = 'none';
  $('#viewerTitle').textContent = `📖 文本阅读 · ${docId} (p.${start}-${end})`;
  $('#viewerBody').innerHTML = '<span class="muted">加载中…</span>';
  const r = await fetch(`/api/doc/${encodeURIComponent(docId)}/pages?start=${start}&end=${end}`);
  if (!r.ok) {
    $('#viewerBody').innerHTML = '<span class="muted">加载页面失败。</span>';
    return;
  }
  const data = await r.json();
  let html = '';
  if (data.errata_warnings && data.errata_warnings.length) {
    const items = data.errata_warnings.map(ew => {
      const eid = ew.errata_doc_id || ew.doc_id || '';
      const esnip = ew.warning_snippet || ew.snippet || '';
      return `<div>• <b>${esc(ew.filename)}</b> p.${ew.page}: ${esc(esnip)} ${eid ? `<a onclick="viewPages(${jsArg(eid)}, ${ew.page}, ${ew.page})">查看勘误</a>` : ''}</div>`;
    }).join('');
    html += `<div class="errata-box" style="margin-bottom:10px">⚠️ <strong>同器件 Silicon Errata 勘误预警：</strong>${items}</div>`;
  }
  for (const p of (data.pages || [])) {
    const pageTxt = p.content != null ? p.content : (p.text || '');
    html += `<div style="margin-bottom:12px">
      <div class="hit-head">
        <div><strong>第 ${p.page} 页</strong> ${p.section ? `<span class="badge ok">${esc(p.section)}</span>` : ''}</div>
        ${p.page_image_url ? `<button class="btn sm" onclick="viewRegion(${jsArg(docId)}, ${p.page}, 150, '')">查看本页原图 / ROI</button>` : ''}
      </div>
      <pre class="md">${esc(pageTxt)}</pre>
    </div>`;
  }
  $('#viewerBody').innerHTML = html || '<span class="muted">无内容</span>';
  $('#viewerCard').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function viewRegion(docId, page, dpi = 150, quadrant = '', focusQuery = '') {
  currentView = { docId, page, isImage: true };
  $('#viewerCard').style.display = 'block';
  const tb = $('#viewerToolbar');
  tb.style.display = 'flex';
  tb.innerHTML = `
    <label class="muted">页码:</label>
    <input type="text" id="roiPage" value="${page}" style="width:62px" />
    <select id="roiDpi">
      <option value="150" ${dpi==150?'selected':''}>150 DPI (全页预览)</option>
      <option value="300" ${dpi==300?'selected':''}>300 DPI (高清)</option>
      <option value="400" ${dpi==400?'selected':''}>400 DPI (原理图微距)</option>
    </select>
    <select id="roiQuad">
      <option value="" ${quadrant==''?'selected':''}>全页</option>
      <option value="TL" ${quadrant=='TL'?'selected':''}>左上 (TL)</option>
      <option value="TR" ${quadrant=='TR'?'selected':''}>右上 (TR)</option>
      <option value="BL" ${quadrant=='BL'?'selected':''}>左下 (BL)</option>
      <option value="BR" ${quadrant=='BR'?'selected':''}>右下 (BR)</option>
      <option value="TOP" ${quadrant=='TOP'?'selected':''}>上半页 (TOP)</option>
      <option value="BOTTOM" ${quadrant=='BOTTOM'?'selected':''}>下半页 (BOTTOM)</option>
      <option value="LEFT" ${quadrant=='LEFT'?'selected':''}>左半页 (LEFT)</option>
      <option value="RIGHT" ${quadrant=='RIGHT'?'selected':''}>右半页 (RIGHT)</option>
      <option value="CENTER" ${quadrant=='CENTER'?'selected':''}>居中 (CENTER)</option>
    </select>
    <input type="text" id="roiFocus" value="${esc(focusQuery)}" placeholder="自动聚焦关键词 (focus)" />
    <button class="btn sm" onclick="refreshRegion()">渲染</button>
    <button class="btn sec sm" onclick="viewPages(${jsArg(docId)}, parseInt($('#roiPage').value)||1, parseInt($('#roiPage').value)||1)">切回文本</button>
  `;
  refreshRegion();
  $('#viewerCard').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function refreshRegion() {
  const { docId } = currentView;
  const pg = Math.max(1, parseInt($('#roiPage').value) || 1);
  const dpi = parseInt($('#roiDpi').value) || 150;
  const quad = $('#roiQuad').value;
  const focus = ($('#roiFocus').value || '').trim();
  const qs = new URLSearchParams({ dpi: String(dpi) });
  if (quad) qs.set('quadrant', quad);
  if (focus) { qs.set('focus', focus); qs.set('highlight', focus); }
  const imgUrl = `/api/doc/${encodeURIComponent(docId)}/page/${pg}/region.png?${qs.toString()}`;
  $('#viewerTitle').textContent = `🖼️ 页面渲染 · ${docId} p.${pg} (${dpi} DPI${quad ? ' · ' + quad : ''}${focus ? ' · 聚焦:' + focus : ''})`;
  $('#viewerBody').innerHTML = `<img class="page-img" src="${imgUrl}" alt="page render" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'muted',textContent:'无法渲染该页码或区域（请检查页码范围）。'}))" />`;
}

async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const fd = new FormData();
  for (const f of fileList) fd.append('files', f);
  $('#uploadLog').textContent = `正在上传并解析 ${fileList.length} 个文件…`;
  try {
    const r = await fetch('/api/upload', { method: 'POST', headers: authHeaders(), body: fd });
    const data = await r.json();
    if (!r.ok) {
      $('#uploadLog').textContent = `❌ 上传失败 (${r.status}): ${data.error || data.detail || 'Unauthorized'}`;
      return;
    }
    const lines = (data.results || []).map(x =>
      x.status === 'ingested' ? `✅ ${x.orig_filename} → ${x.category}/${x.device}/${x.filename}`
      : x.status === 'duplicate' ? `♻️ ${x.orig_filename} (已存在: ${x.device})`
      : `⚠️ ${x.orig_filename || 'file'}: ${x.status || x.error}`
    );
    $('#uploadLog').textContent = lines.join('\n') || '完成';
    await loadCatalog();
  } catch (e) {
    $('#uploadLog').textContent = '❌ 上传异常: ' + e;
  }
}

const dz = $('#dropzone'), fi = $('#fileInput');
dz.onclick = () => fi.click();
fi.onchange = () => { uploadFiles(fi.files); fi.value = ''; };
dz.ondragover = e => { e.preventDefault(); dz.classList.add('drag'); };
dz.ondragleave = () => dz.classList.remove('drag');
dz.ondrop = e => { e.preventDefault(); dz.classList.remove('drag'); uploadFiles(e.dataTransfer.files); };

$('#rescanBtn').onclick = async () => {
  $('#uploadLog').textContent = '正在扫描 99-inbox 与文档库…';
  try {
    const r = await fetch('/api/ingest', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ rescan_all: true }),
    });
    const d = await r.json();
    if (!r.ok) {
      $('#uploadLog').textContent = `❌ 扫描失败 (${r.status}): ${d.error || d.detail || 'Unauthorized'}`;
      return;
    }
    const inboxCnt = Array.isArray(d.inbox_processed) ? d.inbox_processed.length : (d.inbox_ingested || 0);
    const libCnt = Array.isArray(d.library_added) ? d.library_added.length : (d.library_synced || 0);
    const prunedCnt = Array.isArray(d.pruned) ? d.pruned.length : 0;
    $('#uploadLog').textContent = `✅ 扫描完成：inbox 处理 ${inboxCnt}，库内同步 ${libCnt}${prunedCnt ? '，清理失效 ' + prunedCnt : ''}`;
    await loadCatalog();
  } catch (e) {
    $('#uploadLog').textContent = '❌ 扫描异常: ' + e;
  }
};

$('#searchBtn').onclick = doSearch;
$('#searchInput').onkeydown = e => { if (e.key === 'Enter') doSearch(); };
$('#filterDev').oninput = renderCatalog;

loadHealth();
loadCatalog();
</script>
</body>
</html>
"""
