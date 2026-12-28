#!/usr/bin/env node
/**
 * Stdio MCP bridge for hw-docs-mcp (Streamable HTTP /mcp).
 *
 * - Zero external dependencies (Node.js >= 18 built-in fetch + readline).
 * - Configured via:
 *     1) CLI flag: --url http://host:8091
 *     2) HW_DOCS_URLS="http://primary:8091,http://fallback:8091" (comma-separated failover)
 *     3) HW_DOCS_URL="http://host:8091"
 *     4) Default fallback: http://127.0.0.1:8091
 * - Automatically caches the healthy endpoint and retries failover on network change.
 * - Speaks newline-delimited JSON-RPC 2.0 over stdio for Antigravity, Claude Code,
 *   Cursor, Codex, and other MCP clients.
 */

import readline from 'node:readline';

function parseCliUrl(argv) {
  for (let i = 0; i < argv.length; i++) {
    if ((argv[i] === '--url' || argv[i] === '-u') && argv[i + 1]) {
      return argv[i + 1].trim();
    }
    if (argv[i].startsWith('--url=')) {
      return argv[i].slice('--url='.length).trim();
    }
  }
  return '';
}

const cliUrl = parseCliUrl(process.argv.slice(2));

const CANDIDATE_BASES = (() => {
  const list = [];
  if (cliUrl) list.push(cliUrl);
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
  return [...new Set(list.map((u) => u.replace(/\/+$/, '')))];
})();

let activeBase = null;
let lastProbeMs = 0;

async function probeBase(force = false) {
  const now = Date.now();
  if (!force && activeBase && now - lastProbeMs < 30_000) {
    return activeBase;
  }
  for (const base of CANDIDATE_BASES) {
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 1500);
      const res = await fetch(`${base}/health`, { signal: ctrl.signal });
      clearTimeout(t);
      if (res.ok) {
        activeBase = base;
        lastProbeMs = Date.now();
        return base;
      }
    } catch {
      // try next candidate
    }
  }
  throw new Error(
    `Cannot reach hw-docs server (tried: ${CANDIDATE_BASES.join(', ')}). Set HW_DOCS_URL or HW_DOCS_URLS.`
  );
}

async function forwardMcp(msg) {
  let base;
  try {
    base = await probeBase(false);
  } catch {
    base = await probeBase(true);
  }

  async function postTo(urlBase) {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 60_000);
    try {
      const res = await fetch(`${urlBase}/mcp`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify(msg),
        signal: ctrl.signal,
      });
      const text = await res.text();
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}: ${text.slice(0, 300)}`);
      }
      return text.trim() ? JSON.parse(text) : null;
    } finally {
      clearTimeout(t);
    }
  }

  try {
    return await postTo(base);
  } catch (firstErr) {
    // Re-probe once in case network interface switched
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
    description:
      'List all indexed hardware devices and documents (L1 catalog) in the hardware datasheet library. Query this first to see available chips, boards, sensors, and protocols.',
    inputSchema: {
      type: 'object',
      properties: {
        category: {
          type: 'string',
          description:
            'Optional category filter: 01-mcu-soc, 02-boards, 03-sensors-ic, 04-protocols-std, 05-eda-assets, 06-misc',
        },
      },
    },
  },
  {
    name: 'hw_get_card',
    description:
      'Fetch the L2 quick-reference README.md card for a chip or dev board (summary, doc_id list, PDF bookmark page map, manual notes).',
    inputSchema: {
      type: 'object',
      properties: {
        device: {
          type: 'string',
          description: 'Device slug or model keyword, e.g. esp32-s3-wroom-1, ina226',
        },
      },
      required: ['device'],
    },
  },
  {
    name: 'hw_search',
    description:
      'Full-text page-level SQLite FTS5 search across all hardware datasheets (pinouts, Strapping Pins, electrical specs, registers, I2C addresses). Returns doc_id, exact page, snippet, and PNG preview URL.',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'Search keywords (model, pin, register, I2C address, spec)' },
        category: { type: 'string', description: 'Optional category filter' },
        device: { type: 'string', description: 'Optional device slug filter' },
        limit: { type: 'integer', description: 'Result limit (default 10, max 50)' },
      },
      required: ['query'],
    },
  },
  {
    name: 'hw_read_pages',
    description:
      'Read exact page text (1-8 pages per call) and 150 DPI PNG preview URLs for a given doc_id without flooding the context window.',
    inputSchema: {
      type: 'object',
      properties: {
        doc_id: { type: 'string', description: 'doc_id from hw_catalog, hw_get_card, or hw_search' },
        start_page: { type: 'integer', description: '1-based start page' },
        end_page: { type: 'integer', description: '1-based end page (inclusive, max 8 pages)' },
      },
      required: ['doc_id', 'start_page'],
    },
  },
  {
    name: 'hw_ingest',
    description:
      'Trigger immediate scanning of 99-inbox/ (SHA256 dedup, auto-classification, card rebuild, SQLite FTS5 update).',
    inputSchema: {
      type: 'object',
      properties: {
        rescan_all: {
          type: 'boolean',
          description: 'Also incrementally rescan all existing category folders (default true)',
        },
      },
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

  const isNotification = msg.id === undefined || msg.id === null;

  try {
    const resp = await forwardMcp(msg);
    if (!isNotification) {
      send(resp);
    }
  } catch (err) {
    if (isNotification) return;
    // Graceful local fallback for initialize / tools/list if server is momentarily unreachable
    if (msg.method === 'initialize') {
      send({
        jsonrpc: '2.0',
        id: msg.id,
        result: {
          protocolVersion: msg.params?.protocolVersion || '2024-11-05',
          capabilities: { tools: {} },
          serverInfo: { name: 'hw-docs-bridge', version: '1.0.0' },
        },
      });
      return;
    }
    if (msg.method === 'tools/list') {
      send({
        jsonrpc: '2.0',
        id: msg.id,
        result: { tools: FALLBACK_TOOLS },
      });
      return;
    }
    send({
      jsonrpc: '2.0',
      id: msg.id,
      error: {
        code: -32000,
        message: `[hw-docs-mcp] ${err.message}`,
      },
    });
  }
});
