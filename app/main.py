"""
FastAPI REST + Streamable HTTP MCP JSON-RPC 2.0 (/mcp) + Web Console for Hardware Docs Library.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from engine import CATEGORIES, DOCS_DIR, HardwareDocsEngine, now_iso
from ui import INDEX_HTML

SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL_SECONDS") or os.environ.get("SCAN_INTERVAL") or "20")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
engine = HardwareDocsEngine()


async def _inbox_watcher():
    while True:
        try:
            await asyncio.to_thread(engine.scan_inbox, 2.0)
        except Exception as e:
            print(f"[{now_iso()}] [watcher] error: {type(e).__name__}: {e}", flush=True)
        await asyncio.sleep(SCAN_INTERVAL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await asyncio.to_thread(engine.sync_all, True)
    task = asyncio.create_task(_inbox_watcher())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="HW-Docs Hardware Library & MCP Server", version="1.0.0", lifespan=lifespan)


def _base_url(request: Request) -> str:
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    fwd_host = request.headers.get("x-forwarded-host")
    if fwd_host:
        fwd_proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        return f"{fwd_proto}://{fwd_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


# ---------- Web UI & Health ----------

@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(INDEX_HTML)


@app.get("/health")
def health():
    cat = engine.get_catalog()
    return {
        "status": "ok",
        "time": now_iso(),
        "total_devices": cat.get("total_devices", 0),
        "total_docs": cat.get("total_docs", 0),
    }


# ---------- REST API ----------

@app.get("/api/catalog")
def api_catalog(category: str | None = Query(default=None)):
    return engine.get_catalog(category=category)


@app.get("/api/card/{device}")
def api_card(device: str):
    card = engine.get_card(device)
    if not card:
        raise HTTPException(status_code=404, detail=f"Device '{device}' not found")
    return card


@app.get("/api/search")
def api_search(
    request: Request,
    q: str = Query(..., min_length=1),
    category: str | None = Query(default=None),
    device: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
):
    results = engine.search(q, category=category, device=device, limit=limit, base_url=_base_url(request))
    return {"query": q, "count": len(results), "results": results}


@app.get("/api/doc/{doc_id}/pages")
def api_doc_pages(
    request: Request,
    doc_id: str,
    start: int = Query(default=1, ge=1),
    end: int | None = Query(default=None, ge=1),
):
    data = engine.read_pages(doc_id, start_page=start, end_page=end, base_url=_base_url(request))
    if not data:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return data


@app.get("/api/doc/{doc_id}/page/{page}.png")
def api_doc_page_png(doc_id: str, page: int):
    png = engine.render_page_png(doc_id, page=page, dpi=150)
    if not png:
        raise HTTPException(status_code=404, detail="Page image not available")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.post("/api/upload")
async def api_upload(
    files: list[UploadFile] | None = File(default=None),
    file: UploadFile | None = File(default=None),
    hint_category: str | None = Form(default=None),
    hint_device: str | None = Form(default=None),
):
    uploads: list[UploadFile] = []
    if files:
        uploads.extend(files)
    if file:
        uploads.append(file)
    if not uploads:
        raise HTTPException(status_code=400, detail="Missing 'file' or 'files' upload field")

    if hint_category and hint_category not in CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid hint_category, must be one of {CATEGORIES}")

    inbox = os.path.join(DOCS_DIR, "99-inbox")
    os.makedirs(inbox, exist_ok=True)
    all_results = []
    for uf in uploads:
        orig_name = os.path.basename(uf.filename or "upload.bin")
        dest = os.path.join(inbox, orig_name)
        idx = 2
        base, ext = os.path.splitext(orig_name)
        while os.path.exists(dest):
            dest = os.path.join(inbox, f"{base}_{idx}{ext}")
            idx += 1
        data = await uf.read()
        if not data:
            all_results.append({"status": "skipped", "orig_filename": orig_name, "reason": "empty file"})
            continue
        with open(dest, "wb") as f:
            f.write(data)
        res = await asyncio.to_thread(
            engine.ingest_file,
            dest,
            orig_name,
            hint_category or None,
            hint_device or None,
        )
        all_results.extend(res)

    return {"ok": True, "count": len(all_results), "results": all_results}


class IngestBody(BaseModel):
    rescan_all: bool = True


@app.post("/api/ingest")
async def api_ingest(body: IngestBody | None = None):
    rescan_all = body.rescan_all if body is not None else True
    out = await asyncio.to_thread(engine.sync_all, rescan_all)
    return {"ok": True, **out}


class ReclassifyBody(BaseModel):
    doc_id: str
    category: str
    device: str


@app.post("/api/reclassify")
async def api_reclassify(body: ReclassifyBody):
    try:
        out = await asyncio.to_thread(engine.reclassify, body.doc_id, body.category, body.device)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not out:
        raise HTTPException(status_code=404, detail=f"Document '{body.doc_id}' not found")
    return out


@app.delete("/api/doc/{doc_id}")
async def api_delete_doc(doc_id: str):
    out = await asyncio.to_thread(engine.delete_doc, doc_id)
    if not out:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return out


# ---------- Standard MCP JSON-RPC 2.0 (Streamable HTTP) ----------

MCP_TOOLS = [
    {
        "name": "hw_catalog",
        "description": (
            "List all indexed hardware devices and documents (L1 catalog) in the self-hosted hardware datasheet library. "
            "Always query real datasheets via hw_catalog / hw_search before answering pinout, register, or electrical-spec questions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional category filter (01-mcu-soc / 02-boards / 03-sensors-ic / 04-protocols-std / 05-eda-assets / 06-misc)",
                    "enum": CATEGORIES,
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_get_card",
        "description": (
            "Fetch the L2 quick-reference README.md card (doc list, doc_id, summary, PDF bookmark page map, and manual notes) "
            "for a hardware device. Read the card first to locate chapters, then call hw_read_pages for exact pages."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Device slug or model keyword, e.g. esp32-s3-wroom-1, ina226",
                }
            },
            "required": ["device"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_search",
        "description": (
            "Full-text page-level SQLite FTS5 search across all indexed hardware PDFs/docs (pinouts, Strapping Pins, GPIOs, "
            "registers, I2C addresses, electrical specs). Returns doc_id, exact page number, snippet, and PNG preview URL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query, e.g. 'Strapping Pin', '0x40', 'INA226 alert'"},
                "category": {"type": "string", "description": "Optional category filter", "enum": CATEGORIES},
                "device": {"type": "string", "description": "Optional device slug filter, e.g. esp32-s3-wroom-1"},
                "limit": {"type": "integer", "description": "Maximum results to return (default 10, max 50)", "default": 10},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_read_pages",
        "description": (
            "Read exact page text (start_page to end_page, up to 8 pages per call) and 150 DPI PNG preview URLs "
            "for a given doc_id without flooding the LLM context window with an entire datasheet."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "Document ID from hw_catalog / hw_get_card / hw_search"},
                "start_page": {"type": "integer", "description": "1-based start page", "minimum": 1},
                "end_page": {"type": "integer", "description": "1-based end page (optional, defaults to start_page; max 8 pages per call)", "minimum": 1},
            },
            "required": ["doc_id", "start_page"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_ingest",
        "description": (
            "Trigger immediate scanning of 99-inbox/ (auto-classification, SHA256 dedup, L1/L2/L3 index update); "
            "set rescan_all=true to also incrementally sync the entire library."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rescan_all": {"type": "boolean", "description": "Also incrementally rescan 01-*..06-* directories (default true)", "default": True}
            },
            "additionalProperties": False,
        },
    },
]


def _rpc_ok(req_id: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})


def _rpc_err(req_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


@app.get("/mcp")
def mcp_info():
    return {
        "name": "hw-docs",
        "version": "1.0.0",
        "transport": "streamable-http",
        "protocolVersion": "2024-11-05",
        "tools": [t["name"] for t in MCP_TOOLS],
    }


@app.post("/mcp")
async def mcp_endpoint(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return _rpc_err(None, -32700, "Parse error")

    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _rpc_err(payload.get("id") if isinstance(payload, dict) else None, -32600, "Invalid Request")

    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    # Notifications have no id and expect 202 Accepted with empty body
    if method == "notifications/initialized" or (req_id is None and method.startswith("notifications/")):
        return Response(status_code=202)

    if method == "initialize":
        client_ver = params.get("protocolVersion") or "2024-11-05"
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": client_ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "hw-docs", "version": "1.0.0"},
            },
        )

    if method == "ping":
        return _rpc_ok(req_id, {})

    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": MCP_TOOLS})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        base = _base_url(request)
        try:
            if name == "hw_catalog":
                data = engine.get_catalog(category=args.get("category"))
            elif name == "hw_get_card":
                dev = str(args.get("device", "")).strip()
                if not dev:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'device'"}], "isError": True})
                data = engine.get_card(dev)
                if not data:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": f"Device '{dev}' not found in hardware catalog."}], "isError": True})
            elif name == "hw_search":
                q = str(args.get("query", "")).strip()
                if not q:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'query'"}], "isError": True})
                hits = engine.search(
                    q,
                    category=args.get("category"),
                    device=args.get("device"),
                    limit=int(args.get("limit", 10)),
                    base_url=base,
                )
                data = {"query": q, "count": len(hits), "results": hits}
            elif name == "hw_read_pages":
                doc_id = str(args.get("doc_id", "")).strip()
                if not doc_id:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'doc_id'"}], "isError": True})
                start_p = int(args.get("start_page", 1))
                end_p = int(args["end_page"]) if args.get("end_page") is not None else None
                data = engine.read_pages(doc_id, start_page=start_p, end_page=end_p, base_url=base)
                if not data:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": f"Document '{doc_id}' not found."}], "isError": True})
            elif name == "hw_ingest":
                rescan = bool(args.get("rescan_all", True))
                data = await asyncio.to_thread(engine.sync_all, rescan)
            else:
                return _rpc_err(req_id, -32601, f"Unknown tool: {name}")

            return _rpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            )
        except Exception as e:
            return _rpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": f"Tool execution error: {type(e).__name__}: {e}"}],
                    "isError": True,
                },
            )

    return _rpc_err(req_id, -32601, f"Method not found: {method}")
