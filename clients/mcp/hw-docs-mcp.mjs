#!/usr/bin/env node
/**
 * Stdio MCP bridge v2.0 for hw-docs-mcp (Stateless Streamable HTTP /mcp).
 *
 * - Zero external dependencies (Node.js >= 18 built-in fetch + readline).
 * - Supports Bearer authentication via `--token <tok>`, `HW_DOCS_TOKEN`, or `MCP_AUTH_TOKEN`.
 * - Preserves large base64 `ImageContent` responses from `hw_render_region` / `hw_read_pages`.
 * - Endpoint resolution order:
 *     1) CLI flag: `--url http://host:8091`
 *     2) `HW_DOCS_URLS="http://primary:8091,http://fallback:8091"`
 *     3) `HW_DOCS_URL="http://host:8091"`
 *     4) Default: `http://127.0.0.1:8091`
 */

import readline from 'node:readline';

function parseCliArgs(argv) {
  let url = '';
  let token = '';
  for (let i = 0; i < argv.length; i++) {
    if ((argv[i] === '--url' || argv[i] === '-u') && argv[i + 1]) {
      url = argv[++i].trim();
    } else if (argv[i].startsWith('--url=')) {
      url = argv[i].slice('--url='.length).trim();
    } else if ((argv[i] === '--token' || argv[i] === '-t') && argv[i + 1]) {
      token = argv[++i].trim();
    } else if (argv[i].startsWith('--token=')) {
      token = argv[i].slice('--token='.length).trim();
    }
  }
  return { url, token };
}

const cli = parseCliArgs(process.argv.slice(2));
const AUTH_TOKEN = (cli.token || process.env.HW_DOCS_TOKEN || process.env.MCP_AUTH_TOKEN || '').trim();

const CANDIDATE_BASES = (() => {
  const list = [];
  if (cli.url) list.push(cli.url);
  if (process.env.HW_DOCS_URLS) {
    for (const u of process.env.HW_DOCS_URLS.split(',')) {
      if (u.trim()) list.push(u.trim());
    }
  }
  if (process.env.HW_DOCS_URL?.trim()) {
    list.push(process.env.HW_DOCS_URL.trim());
  }
  if (list.length === 0) {
    list.push('http://127.0.0.1:8091');
  }
  return [...new Set(list.map((u) => u.replace(/\/+$/, '').replace(/\/mcp$/i, '')))];
})();

let activeBase = null;
let lastProbeMs = 0;
let inflightProbe = null;
let negotiatedVersion = '2025-06-18';

function buildHeaders(extra = {}) {
  const h = { ...extra };
  if (AUTH_TOKEN) {
    h['Authorization'] = `Bearer ${AUTH_TOKEN}`;
  }
  return h;
}

async function probeBase(force = false) {
  const now = Date.now();
  if (!force && activeBase && now - lastProbeMs < 30_000) {
    return activeBase;
  }
  if (!force && inflightProbe) {
    return inflightProbe;
  }
  inflightProbe = (async () => {
    for (const base of CANDIDATE_BASES) {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 1800);
      try {
        const res = await fetch(`${base}/health`, {
          headers: buildHeaders(),
          signal: ctrl.signal,
        });
        if (res.ok) {
          activeBase = base;
          lastProbeMs = Date.now();
          return base;
        }
      } catch {
        // try next candidate
      } finally {
        clearTimeout(t);
      }
    }
    throw new Error(
      `Cannot reach hw-docs server (tried: ${CANDIDATE_BASES.join(', ')}). Set HW_DOCS_URL or HW_DOCS_URLS.`
    );
  })();
  try {
    return await inflightProbe;
  } finally {
    inflightProbe = null;
  }
}

async function forwardMcp(msg) {
  if (msg.method === 'initialize' && msg.params?.protocolVersion) {
    negotiatedVersion = msg.params.protocolVersion;
  }

  let base;
  try {
    base = await probeBase(false);
  } catch {
    base = await probeBase(true);
  }

  async function postTo(urlBase) {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 120_000);
    try {
      const res = await fetch(`${urlBase}/mcp`, {
        method: 'POST',
        headers: buildHeaders({
          'Content-Type': 'application/json',
          Accept: 'application/json',
          'MCP-Protocol-Version': negotiatedVersion,
        }),
        body: JSON.stringify(msg),
        signal: ctrl.signal,
      });
      const text = await res.text();
      if (!res.ok) {
        const httpErr = new Error(`HTTP ${res.status}: ${text.slice(0, 300)}`);
        httpErr.status = res.status;
        throw httpErr;
      }
      return text.trim() ? JSON.parse(text) : null;
    } finally {
      clearTimeout(t);
    }
  }

  try {
    return await postTo(base);
  } catch (firstErr) {
    // Do NOT fail over and replay Bearer tokens to alternate hosts on auth rejections (HD-07)
    if (firstErr?.status === 401 || firstErr?.status === 403) {
      throw firstErr;
    }
    try {
      const fallback = await probeBase(true);
      if (fallback !== base) {
        return await postTo(fallback);
      }
    } catch {
      // ignore and rethrow original error
    }
    throw firstErr;
  }
}

const FALLBACK_TOOLS = [
  {
    name: 'hw_catalog',
    description: 'List indexed hardware devices and documents (L1 catalog), including has_errata and has_svd flags.',
    inputSchema: {
      type: 'object',
      properties: {
        category: { type: 'string', description: 'Optional category filter: 01-mcu-soc..06-misc' },
      },
    },
  },
  {
    name: 'hw_get_card',
    description: 'Fetch L2 quick-reference README.md card (doc_id list, summary, chapter skeleton, SVD overview, manual notes).',
    inputSchema: {
      type: 'object',
      properties: { device: { type: 'string', description: 'Device slug or model keyword' } },
      required: ['device'],
    },
  },
  {
    name: 'hw_get_toc',
    description: 'Retrieve untruncated hierarchical Table of Contents (node_id, start_page, end_page, has_tables).',
    inputSchema: {
      type: 'object',
      properties: {
        doc_id: { type: 'string' },
        max_level: { type: 'integer' },
        parent_id: { type: 'string' },
      },
      required: ['doc_id'],
    },
  },
  {
    name: 'hw_search',
    description: 'Hybrid Contextual BM25 + Trigram page search across datasheets, TRMs, schematics, and errata (auto-attaches errata_warnings).',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string' },
        category: { type: 'string' },
        device: { type: 'string' },
        doc_type: { type: 'string' },
        version: { type: 'string' },
        limit: { type: 'integer' },
      },
      required: ['query'],
    },
  },
  {
    name: 'hw_read_pages',
    description: 'Read exact page text (1-8 pages) with section breadcrumbs and automatic Silicon Errata warnings.',
    inputSchema: {
      type: 'object',
      properties: {
        doc_id: { type: 'string' },
        start_page: { type: 'integer' },
        end_page: { type: 'integer' },
        include_images: { type: 'boolean' },
      },
      required: ['doc_id', 'start_page'],
    },
  },
  {
    name: 'hw_render_region',
    description: 'High-DPI (300-600 DPI) ROI zoom/crop on dense schematics or pinouts, returning native MCP ImageContent PNG.',
    inputSchema: {
      type: 'object',
      properties: {
        doc_id: { type: 'string' },
        page: { type: 'integer' },
        focus_query: { type: 'string' },
        quadrant: { type: 'string' },
        bbox: { type: 'array', items: { type: 'number' } },
        highlight_query: { type: 'string' },
        dpi: { type: 'integer' },
      },
      required: ['doc_id'],
    },
  },
  {
    name: 'hw_lookup_register',
    description: 'Deterministic CMSIS-SVD register, offset, reset value, and bitfield lookup.',
    inputSchema: {
      type: 'object',
      properties: {
        device: { type: 'string' },
        peripheral: { type: 'string' },
        register: { type: 'string' },
        query: { type: 'string' },
        limit: { type: 'integer' },
      },
      required: ['device'],
    },
  },
  {
    name: 'hw_ingest',
    description: 'Trigger immediate scanning of 99-inbox/ and optional full library sync.',
    inputSchema: {
      type: 'object',
      properties: { rescan_all: { type: 'boolean' } },
    },
  },
];

function send(obj) {
  if (!obj) return;
  process.stdout.write(JSON.stringify(obj) + '\n');
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on('line', async (line) => {
  if (!line.trim()) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }
  if (!msg || typeof msg !== 'object' || Array.isArray(msg)) {
    return;
  }

  const isNotification =
    !('id' in msg) ||
    msg.id === undefined ||
    msg.id === null ||
    (typeof msg.method === 'string' && msg.method.startsWith('notifications/'));

  try {
    const resp = await forwardMcp(msg);
    if (!isNotification) {
      send(resp);
    }
  } catch (err) {
    if (isNotification) return;
    if (err?.status === 401 || err?.status === 403) {
      send({
        jsonrpc: '2.0',
        id: msg.id,
        error: {
          code: -32001,
          message: `[hw-docs-mcp] Authentication rejected (${err.message}). Pass --token or set HW_DOCS_TOKEN matching server MCP_AUTH_TOKEN.`,
        },
      });
      return;
    }
    if (msg.method === 'initialize') {
      send({
        jsonrpc: '2.0',
        id: msg.id,
        result: {
          protocolVersion: msg.params?.protocolVersion || '2025-06-18',
          capabilities: { tools: {}, resources: {}, prompts: {} },
          serverInfo: { name: 'hw-docs-bridge', version: '2.0.0' },
        },
      });
      return;
    }
    if (msg.method === 'tools/list') {
      send({ jsonrpc: '2.0', id: msg.id, result: { tools: FALLBACK_TOOLS } });
      return;
    }
    send({
      jsonrpc: '2.0',
      id: msg.id,
      error: { code: -32000, message: `[hw-docs-mcp] ${err.message}` },
    });
  }
});
