"""
FastAPI REST + Stateless Streamable HTTP MCP (/mcp, 2024-11-05 .. 2026-07-28) + Web Console for Hardware Docs Library v2.0.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import hmac
import json
import os
from typing import Any
import urllib.parse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from engine import (
    CATEGORIES,
    DOCS_DIR,
    EMBEDDING_PROVIDER,
    ENABLE_OCR,
    HardwareDocsEngine,
    get_kicad_parser_name,
    get_svd_parser_name,
    now_iso,
    np as _engine_np,
)
from ui import INDEX_HTML

try:
    import watchfiles
except ImportError:  # pragma: no cover
    watchfiles = None  # type: ignore[assignment]


SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL_SECONDS") or os.environ.get("SCAN_INTERVAL") or "20")
FALLBACK_POLL_SECONDS = int(os.environ.get("FALLBACK_POLL_SECONDS") or "180")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")

# Security & DNS-rebinding guards (optional, off by default for zero-friction LAN usage)
MCP_AUTH_TOKEN = os.environ.get("MCP_AUTH_TOKEN", "").strip()
_raw_protect_rest = os.environ.get("PROTECT_REST_MUTATIONS", "").strip().lower()
if _raw_protect_rest == "":
    # Default ON whenever MCP_AUTH_TOKEN is configured (HD-01 fail-closed default)
    PROTECT_REST_MUTATIONS = bool(MCP_AUTH_TOKEN)
else:
    PROTECT_REST_MUTATIONS = _raw_protect_rest in {"1", "true", "yes", "on"}
TRUST_PROXY_HEADERS = os.environ.get("TRUST_PROXY_HEADERS", "0").strip().lower() in {"1", "true", "yes", "on"}
ALLOW_ANONYMOUS_MCP_READS = os.environ.get("ALLOW_ANONYMOUS_MCP_READS", "0").strip().lower() in {"1", "true", "yes", "on"}
MAX_UPLOAD_MB = max(1, int(os.environ.get("MAX_UPLOAD_MB", "100")))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MCP_ALLOWED_HOSTS = {
    h.strip().lower() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
}
MCP_ALLOWED_ORIGINS = {
    o.strip().lower().rstrip("/") for o in os.environ.get("MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()
}

DOC_TYPES = ["datasheet", "trm", "errata", "schematic", "pinout", "appnote", "guide", "svd", "doc"]
QUADRANTS = ["TL", "TR", "BL", "BR", "TOP", "BOTTOM", "LEFT", "RIGHT", "CENTER"]

engine = HardwareDocsEngine()


# ---------- Hybrid Inbox Watcher (watchfiles event stream + NAS NFS/SMB fallback poll) ----------

async def _hybrid_inbox_watcher() -> None:
    """
    Combines `watchfiles.awatch` (instant OS event notification on local disks, honoring WATCHFILES_FORCE_POLLING)
    with a periodic reconciliation poll because Linux `inotify` silently drops events across NAS SMB/NFS bind mounts.
    """
    inbox_dir = os.path.join(DOCS_DIR, "99-inbox")
    os.makedirs(inbox_dir, exist_ok=True)

    async def _poll_loop(interval: int) -> None:
        while True:
            try:
                await asyncio.to_thread(engine.scan_inbox, 1.5)
            except Exception as e:
                print(f"[{now_iso()}] [watcher-poll] error: {type(e).__name__}: {e}", flush=True)
            await asyncio.sleep(max(5, interval))

    if watchfiles is None:
        await _poll_loop(SCAN_INTERVAL)
        return

    async def _event_loop() -> None:
        force_poll = os.environ.get("WATCHFILES_FORCE_POLLING", "").strip().lower() in {"1", "true", "yes"}
        while True:
            try:
                async for _changes in watchfiles.awatch(
                    inbox_dir,
                    debounce=1200,
                    step=350,
                    force_polling=force_poll or None,
                ):
                    await asyncio.to_thread(engine.scan_inbox, 0.8)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[{now_iso()}] [watcher-event] fallback ({type(e).__name__}: {e})", flush=True)
                await asyncio.sleep(SCAN_INTERVAL)

    await asyncio.gather(_event_loop(), _poll_loop(FALLBACK_POLL_SECONDS))


_sync_state: dict[str, Any] = {
    "status": "starting",
    "started_at": None,
    "finished_at": None,
    "error": None,
}


async def _run_initial_sync() -> None:
    _sync_state["status"] = "syncing"
    _sync_state["started_at"] = now_iso()
    _sync_state["error"] = None
    try:
        await asyncio.to_thread(engine.sync_all, True)
        _sync_state["status"] = "ready"
    except asyncio.CancelledError:
        raise
    except Exception as e:
        _sync_state["status"] = "error"
        _sync_state["error"] = f"{type(e).__name__}: {e}"
    finally:
        _sync_state["finished_at"] = now_iso()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Run initial sync in background so /health responds immediately (prevents Docker healthcheck loops on large NAS libraries)
    init_task = asyncio.create_task(_run_initial_sync())
    watcher_task = asyncio.create_task(_hybrid_inbox_watcher())
    try:
        yield
    finally:
        init_task.cancel()
        watcher_task.cancel()


app = FastAPI(title="HW-Docs Hardware Library & MCP Server", version="2.0.0", lifespan=lifespan)


def _base_url(request: Request) -> str:
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    if TRUST_PROXY_HEADERS:
        fwd_host = request.headers.get("x-forwarded-host")
        if fwd_host:
            fwd_proto = request.headers.get("x-forwarded-proto") or request.url.scheme
            return f"{fwd_proto}://{fwd_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _verify_security_guards(request: Request, require_token: bool = False) -> Response | None:
    """Validate Host/Origin (DNS-rebinding defense) and optional Bearer MCP_AUTH_TOKEN."""
    if MCP_ALLOWED_HOSTS:
        raw_host = (request.headers.get("host") or "").strip()
        parsed_host = (urllib.parse.urlsplit(f"//{raw_host}").hostname or "").strip().lower()
        allowed_hosts = MCP_ALLOWED_HOSTS | {"127.0.0.1", "localhost", "::1", "testserver"}
        if not parsed_host or parsed_host not in allowed_hosts:
            return JSONResponse({"error": f"Disallowed Host header '{parsed_host or '<empty>'}'"}, status_code=403)

    if MCP_ALLOWED_ORIGINS:
        origin = (request.headers.get("origin") or "").strip().lower().rstrip("/")
        if origin and origin not in MCP_ALLOWED_ORIGINS:
            return JSONResponse({"error": f"Disallowed Origin '{origin}'"}, status_code=403)

    if require_token and MCP_AUTH_TOKEN:
        auth = request.headers.get("authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token or not hmac.compare_digest(token, MCP_AUTH_TOKEN):
            return JSONResponse(
                {"error": "Unauthorized: valid Bearer token required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
    return None


# Short-circuit OAuth discovery probes cleanly when operating in simple LAN / Bearer-token mode
@app.get("/.well-known/{path:path}")
def well_known_short_circuit(path: str):
    return Response(status_code=404)


# ---------- Web UI & Health ----------

@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(INDEX_HTML)


@app.get("/health")
def health():
    cat = engine.get_catalog()
    if engine._simple_fts_available:
        fts_tok = "simple"
    elif engine._jieba_available:
        fts_tok = "jieba+unicode61+trigram"
    else:
        fts_tok = "unicode61+trigram"
    vec_backend = (
        "sqlite-vec"
        if engine._sqlite_vec_available
        else ("numpy" if _engine_np is not None else "python")
    )
    return {
        "status": "ok",
        "version": "2.0.0",
        "sync_status": _sync_state["status"],
        "time": now_iso(),
        "total_devices": cat.get("total_devices", 0),
        "total_docs": cat.get("total_docs", 0),
        "capabilities": {
            "fts_tokenizer": fts_tok,
            "svd_parser": get_svd_parser_name(),
            "kicad_parser": get_kicad_parser_name(),
            "vector_backend": vec_backend,
            "sqlite_vec": engine._sqlite_vec_available,
            "embedding_provider": EMBEDDING_PROVIDER if engine._embedder.enabled else "none",
            "ocr_enabled": ENABLE_OCR,
            "watchfiles": watchfiles is not None,
            "auth_required": bool(MCP_AUTH_TOKEN),
        },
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


@app.get("/api/doc/{doc_id}/toc")
def api_doc_toc(
    doc_id: str,
    max_level: int | None = Query(default=None, ge=1, le=8),
    parent_id: str | None = Query(default=None),
):
    toc = engine.get_toc(doc_id, max_level=max_level, parent_id=parent_id)
    if not toc:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return toc


@app.get("/api/registers")
def api_registers(
    device: str = Query(..., min_length=1),
    peripheral: str | None = Query(default=None),
    register: str | None = Query(default=None),
    q: str | None = Query(default=None),
    query: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    eff_q = q if q is not None else query
    return engine.lookup_register(device=device, peripheral=peripheral, register=register, query=eff_q, limit=limit)


@app.get("/api/search")
def api_search(
    request: Request,
    q: str = Query(default=""),
    category: str | None = Query(default=None),
    device: str | None = Query(default=None),
    doc_type: str | None = Query(default=None),
    version: str | None = Query(default=None),
    include_errata: bool = Query(default=True),
    limit: int = Query(default=10, ge=1, le=50),
):
    results = engine.search(
        q,
        category=category,
        device=device,
        limit=limit,
        base_url=_base_url(request),
        doc_type=doc_type,
        version=version,
        include_errata=include_errata,
    )
    return {"query": q, "count": len(results), "results": results}


@app.get("/api/doc/{doc_id}/pages")
def api_doc_pages(
    request: Request,
    doc_id: str,
    start: int = Query(default=1, ge=1),
    end: int | None = Query(default=None, ge=1),
    include_errata: bool = Query(default=True),
):
    data = engine.read_pages(
        doc_id,
        start_page=start,
        end_page=end,
        base_url=_base_url(request),
        include_errata=include_errata,
    )
    if not data:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return data


@app.get("/api/doc/{doc_id}/page/{page}.png")
def api_doc_page_png(doc_id: str, page: int, dpi: int = Query(default=150, ge=72, le=600)):
    png = engine.render_page_png(doc_id, page=page, dpi=dpi)
    if not png:
        raise HTTPException(status_code=404, detail="Page image not available")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/doc/{doc_id}/page/{page}/region.png")
def api_doc_region_png(
    doc_id: str,
    page: int,
    bbox: str | None = Query(default=None, description="Comma-separated normalized x0,y0,x1,y1 in [0..1]"),
    quadrant: str | None = Query(default=None),
    focus: str | None = Query(default=None),
    focus_query: str | None = Query(default=None),
    highlight: str | None = Query(default=None),
    highlight_query: str | None = Query(default=None),
    dpi: int = Query(default=350, ge=72, le=600),
):
    parsed_bbox: list[float] | None = None
    if bbox is not None and bbox.strip() != "":
        try:
            vals = [float(x.strip()) for x in bbox.split(",")]
            if len(vals) != 4:
                raise ValueError("need 4 numbers")
            parsed_bbox = vals
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="Invalid bbox; expected 'x0,y0,x1,y1' with 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0",
            )

    eff_focus = focus if focus is not None else focus_query
    eff_highlight = highlight if highlight is not None else highlight_query
    try:
        res = engine.render_region_png(
            doc_id=doc_id,
            page=page,
            bbox=parsed_bbox,
            quadrant=quadrant,
            focus_query=eff_focus,
            highlight_query=eff_highlight,
            dpi=dpi,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except TimeoutError as e:
        raise HTTPException(status_code=503, detail=str(e))
    if not res:
        raise HTTPException(status_code=404, detail="Region render unavailable for document/page")
    return Response(
        content=res["png_bytes"],
        media_type=res.get("mime_type", "image/png"),
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.post("/api/upload")
async def api_upload(
    request: Request,
    files: list[UploadFile] | None = File(default=None),
    file: UploadFile | None = File(default=None),
    hint_category: str | None = Form(default=None),
    hint_device: str | None = Form(default=None),
):
    denied = _verify_security_guards(request, require_token=PROTECT_REST_MUTATIONS)
    if denied:
        return denied

    uploads: list[UploadFile] = []
    if files:
        uploads.extend(files)
    if file:
        uploads.append(file)
    if not uploads:
        raise HTTPException(status_code=400, detail="Missing 'file' or 'files' upload field")

    if hint_category and hint_category not in CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid hint_category, must be one of {CATEGORIES}")

    staging_dir = os.path.join(engine.data_dir, "upload_staging")
    os.makedirs(staging_dir, exist_ok=True)
    all_results = []
    for uf in uploads:
        raw_name = (uf.filename or "upload.bin").replace("\\", "/")
        orig_name = os.path.basename(raw_name).strip()
        if not orig_name or orig_name in {".", ".."}:
            orig_name = "upload.bin"
        dest = os.path.join(staging_dir, orig_name)
        idx = 2
        base, ext = os.path.splitext(orig_name)
        while os.path.exists(dest):
            dest = os.path.join(staging_dir, f"{base}_{idx}{ext}")
            idx += 1
        written = 0
        try:
            with open(dest, "wb") as f:
                while True:
                    chunk = await uf.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Upload exceeds limit of {MAX_UPLOAD_MB} MB",
                        )
                    f.write(chunk)
        except BaseException:
            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
            raise
        if written == 0:
            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
            all_results.append({"status": "skipped", "orig_filename": orig_name, "reason": "empty file"})
            continue
        try:
            res = await asyncio.to_thread(
                engine.ingest_file,
                dest,
                orig_name,
                hint_category or None,
                hint_device or None,
            )
        finally:
            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
        all_results.extend(res)

    return {"ok": True, "count": len(all_results), "results": all_results}


class IngestBody(BaseModel):
    rescan_all: bool = True


@app.post("/api/ingest")
async def api_ingest(request: Request, body: IngestBody | None = None):
    denied = _verify_security_guards(request, require_token=PROTECT_REST_MUTATIONS)
    if denied:
        return denied
    rescan_all = body.rescan_all if body is not None else True
    out = await asyncio.to_thread(engine.sync_all, rescan_all)
    return {"ok": True, **out}


class ReclassifyBody(BaseModel):
    doc_id: str
    category: str
    device: str


@app.post("/api/reclassify")
async def api_reclassify(request: Request, body: ReclassifyBody):
    denied = _verify_security_guards(request, require_token=PROTECT_REST_MUTATIONS)
    if denied:
        return denied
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
async def api_delete_doc(request: Request, doc_id: str):
    denied = _verify_security_guards(request, require_token=PROTECT_REST_MUTATIONS)
    if denied:
        return denied
    out = await asyncio.to_thread(engine.delete_doc, doc_id)
    if not out:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return out


# ---------- MCP Protocol (Stateless Streamable HTTP, 2024-11-05 .. 2026-07-28) ----------

SERVER_INSTRUCTIONS = (
    "Hardware Datasheet & Schematic Verification Workflow:\n"
    "1. Call `hw_catalog` or `hw_get_card(device)` first to inspect available datasheets, TRMs, Errata, SVD, and schematics.\n"
    "2. Navigate large TRMs via `hw_get_toc(doc_id, max_level=2)` or search directly with `hw_search` (supports hex addresses, register substrings, and ZH/EN keywords).\n"
    "3. Read exact pages via `hw_read_pages` (check any attached `errata_warnings` before recommending peripheral settings).\n"
    "4. For dense schematics or pinout diagrams where 150 DPI blurs labels, call `hw_render_region` at 300-600 DPI with `focus_query`, `quadrant`, or `bbox`.\n"
    "5. When `.svd` is indexed for a chip, call `hw_lookup_register` for exact bitfield offsets and reset values."
)

READONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "idempotentHint": True,
    "destructiveHint": False,
    "openWorldHint": False,
}

MCP_TOOLS = [
    {
        "name": "hw_catalog",
        "description": "List indexed hardware devices and documents (L1 catalog), including has_errata and has_svd flags.",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "Optional category filter", "enum": CATEGORIES}
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_get_card",
        "description": "Fetch L2 device quick-reference card (doc_id list, summary, top-level chapter skeleton, SVD overview, and manual notes).",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Device slug or model alias, e.g. esp32-s3, stm32h743, ina226"}
            },
            "required": ["device"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_get_toc",
        "description": "Retrieve untruncated hierarchical Table of Contents (`node_id`, `start_page`, `end_page`, `has_tables`) for tree-based TRM/datasheet navigation.",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "Document ID from hw_catalog or hw_get_card"},
                "max_level": {"type": "integer", "description": "Max heading depth (e.g. 2 for chapter overview)", "minimum": 1, "maximum": 8},
                "parent_id": {"type": "string", "description": "Expand subtree under a specific node_id, e.g. 'n6'"},
            },
            "required": ["doc_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_search",
        "description": "Hybrid Contextual BM25 + Trigram (+ optional vector) page search across datasheets, TRMs, schematics, and errata. Automatically attaches `errata_warnings` when peripheral bugs exist.",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords, pin/register name, hex address, or ZH/EN hardware term"},
                "category": {"type": "string", "enum": CATEGORIES},
                "device": {"type": "string", "description": "Optional device slug filter"},
                "doc_type": {"type": "string", "enum": DOC_TYPES, "description": "Optional doc type filter"},
                "version": {"type": "string", "description": "Optional doc version filter, e.g. 'v1.5'"},
                "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_read_pages",
        "description": "Read exact page text (up to 8 pages) with section breadcrumbs and automatic same-device Silicon Errata warnings. Set `include_images=true` only when visual inspection of 1-2 pages is needed.",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "Document ID"},
                "start_page": {"type": "integer", "minimum": 1},
                "end_page": {"type": "integer", "minimum": 1, "description": "Inclusive end page (max 8 pages)"},
                "include_images": {"type": "boolean", "default": False, "description": "Attach native ImageContent PNGs (capped at first 2 pages to save context)"},
            },
            "required": ["doc_id", "start_page"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_render_region",
        "description": "High-DPI (300-600 DPI) ROI zoom/crop on dense schematics, pinouts, or timing waveforms. Returns native MCP ImageContent PNG with optional text-match highlight boxes.",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "PDF or image doc_id"},
                "page": {"type": "integer", "minimum": 1, "default": 1},
                "focus_query": {"type": "string", "description": "Auto-center crop around text on vector PDF (e.g. 'U3', 'GPIO45', 'R12')"},
                "quadrant": {"type": "string", "enum": QUADRANTS, "description": "Named overlapping region when bbox is unknown"},
                "bbox": {
                    "type": "array",
                    "items": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "Normalized [x0, y0, x1, y1] in [0.0..1.0]",
                },
                "highlight_query": {"type": "string", "description": "Optional net/pin string to highlight in amber on the rendered PNG"},
                "dpi": {"type": "integer", "default": 350, "minimum": 100, "maximum": 600},
            },
            "required": ["doc_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_lookup_register",
        "description": "Deterministic CMSIS-SVD register, address offset, reset value, and bitfield lookup for devices with indexed `.svd` files.",
        "annotations": READONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Device slug, e.g. stm32h743, esp32-s3"},
                "peripheral": {"type": "string", "description": "Optional peripheral name, e.g. GPIOA, I2C1"},
                "register": {"type": "string", "description": "Optional register name or substring, e.g. MODER, CR1"},
                "query": {"type": "string", "description": "Optional keyword or hex address filter"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "required": ["device"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_ingest",
        "description": "Trigger immediate scanning of 99-inbox/ (PDF/MD/CSV/Image/SVD/KiCad/ZIP) and optional incremental library sync.",
        "annotations": {
            "readOnlyHint": False,
            "idempotentHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "rescan_all": {"type": "boolean", "default": True}
            },
            "additionalProperties": False,
        },
    },
]

MCP_RESOURCES = [
    {
        "uri": "hw://guide/usage",
        "name": "Hardware Docs Retrieval & Verification Guide",
        "mimeType": "text/markdown",
        "description": "Recommended L1 -> L2/TOC -> L3 -> High-DPI ROI & Errata verification workflow.",
    },
    {
        "uri": "hw://catalog",
        "name": "Hardware Library L1 Catalog",
        "mimeType": "application/json",
        "description": "Full list of indexed MCUs, boards, sensors/ICs, protocols, and EDA assets.",
    },
]

MCP_RESOURCE_TEMPLATES = [
    {
        "uriTemplate": "hw://device/{device}/card",
        "name": "Device L2 Quick-Reference Card",
        "mimeType": "text/markdown",
        "description": "L2 README.md card including document IDs, chapter skeleton, SVD summary, and preserved manual notes.",
    }
]

MCP_PROMPTS = [
    {
        "name": "hardware_pin_and_errata_check",
        "description": "Verify pin multiplexing, strapping/boot constraints, voltage tolerances, and silicon errata for a target MCU/IC.",
        "arguments": [
            {"name": "device", "description": "Target chip or board slug", "required": True},
            {"name": "pins_or_peripherals", "description": "Pins or peripherals to verify (e.g. 'GPIO0, GPIO45, I2C1')", "required": True},
        ],
    },
    {
        "name": "schematic_bringup_review",
        "description": "Audit a board schematic PDF or KiCad file against its MCU/PMIC datasheets using high-DPI ROI crops.",
        "arguments": [
            {"name": "board_device", "description": "Board slug in 02-boards", "required": True},
        ],
    },
]


def _rpc_ok(req_id: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})


def _rpc_err(req_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


@app.get("/mcp")
def mcp_info(request: Request):
    denied = _verify_security_guards(request, require_token=(not ALLOW_ANONYMOUS_MCP_READS))
    if denied:
        return denied
    return {
        "name": "hw-docs",
        "version": "2.0.0",
        "transport": "streamable-http",
        "stateless": True,
        "supportedProtocolVersions": ["2024-11-05", "2025-03-26", "2025-06-18", "2026-07-28"],
        "tools": [t["name"] for t in MCP_TOOLS],
    }


@app.post("/mcp")
async def mcp_endpoint(request: Request):
    denied = _verify_security_guards(request, require_token=(not ALLOW_ANONYMOUS_MCP_READS))
    if denied:
        return denied

    try:
        payload = await request.json()
    except Exception:
        return _rpc_err(None, -32700, "Parse error")

    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _rpc_err(payload.get("id") if isinstance(payload, dict) else None, -32600, "Invalid Request")

    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "notifications/initialized" or (req_id is None and method.startswith("notifications/")):
        return Response(status_code=202)

    if method == "initialize":
        client_ver = params.get("protocolVersion") or "2025-06-18"
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": client_ver,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": "hw-docs", "version": "2.0.0"},
                "instructions": SERVER_INSTRUCTIONS,
            },
        )

    if method == "ping":
        return _rpc_ok(req_id, {})

    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": MCP_TOOLS})

    if method == "resources/list":
        return _rpc_ok(req_id, {"resources": MCP_RESOURCES})

    if method == "resources/templates/list":
        return _rpc_ok(req_id, {"resourceTemplates": MCP_RESOURCE_TEMPLATES})

    if method == "resources/read":
        uri = str(params.get("uri", "")).strip()
        if uri == "hw://guide/usage":
            return _rpc_ok(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": SERVER_INSTRUCTIONS}]},
            )
        if uri == "hw://catalog":
            cat = await asyncio.to_thread(engine.get_catalog)
            return _rpc_ok(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(cat, ensure_ascii=False, indent=2)}]},
            )
        if uri.startswith("hw://device/") and uri.endswith("/card"):
            dev = urllib.parse.unquote(uri[len("hw://device/") : -len("/card")]).strip("/")
            card = await asyncio.to_thread(engine.get_card, dev)
            if not card:
                return _rpc_err(req_id, -32002, f"Resource not found: {uri}")
            return _rpc_ok(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": card["readme_md"]}]},
            )
        return _rpc_err(req_id, -32002, f"Unknown resource URI: {uri}")

    if method == "prompts/list":
        return _rpc_ok(req_id, {"prompts": MCP_PROMPTS})

    if method == "prompts/get":
        pname = params.get("name")
        pargs = params.get("arguments") or {}
        if pname == "hardware_pin_and_errata_check":
            dev = pargs.get("device", "<device>")
            targets = pargs.get("pins_or_peripherals", "<pins>")
            prompt_txt = (
                f"Verify `{targets}` on hardware device `{dev}` using hw-docs:\n"
                f"1. Call `hw_get_card(device='{dev}')` to locate datasheet, TRM, errata, and SVD docs.\n"
                f"2. Search pin definitions, strapping/reset states, and electrical limits via `hw_search` and `hw_read_pages`.\n"
                f"3. Check any `errata_warnings` returned (and search `doc_type='errata'` if present) plus `hw_lookup_register` if `.svd` is available.\n"
                f"4. Cite exact document filenames, page numbers, and voltage/test conditions."
            )
            return _rpc_ok(
                req_id,
                {
                    "description": f"Pinout & errata audit for {dev}",
                    "messages": [{"role": "user", "content": {"type": "text", "text": prompt_txt}}],
                },
            )
        if pname == "schematic_bringup_review":
            brd = pargs.get("board_device", "<board>")
            prompt_txt = (
                f"Audit board schematic `{brd}` using hw-docs:\n"
                f"1. Call `hw_get_card(device='{brd}')` to find schematic PDF or KiCad netlist docs.\n"
                f"2. Read schematic text/netlists with `hw_read_pages`, and use `hw_render_region(..., dpi=400, focus_query=...)` "
                f"to zoom into power rails, boot/strapping resistors, I2C pull-ups, and crystal load capacitors."
            )
            return _rpc_ok(
                req_id,
                {
                    "description": f"Schematic bring-up review for {brd}",
                    "messages": [{"role": "user", "content": {"type": "text", "text": prompt_txt}}],
                },
            )
        return _rpc_err(req_id, -32601, f"Unknown prompt: {pname}")

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        base = _base_url(request)
        try:
            if name == "hw_catalog":
                data = await asyncio.to_thread(engine.get_catalog, args.get("category"))
                return _rpc_ok(req_id, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False})

            if name == "hw_get_card":
                dev = str(args.get("device", "")).strip()
                if not dev:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'device'"}], "isError": True})
                data = await asyncio.to_thread(engine.get_card, dev)
                if not data:
                    avail = [d["device"] for d in (await asyncio.to_thread(engine.get_catalog)).get("devices", [])[:25]]
                    hint = f" Available devices include: {', '.join(avail)}" if avail else ""
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": f"Device '{dev}' not found.{hint}"}], "isError": True})
                return _rpc_ok(req_id, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False})

            if name == "hw_get_toc":
                doc_id = str(args.get("doc_id", "")).strip()
                if not doc_id:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'doc_id'"}], "isError": True})
                max_lvl = int(args["max_level"]) if args.get("max_level") is not None else None
                parent_id = str(args["parent_id"]).strip() if args.get("parent_id") else None
                data = await asyncio.to_thread(engine.get_toc, doc_id, max_lvl, parent_id)
                if not data:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": f"Document '{doc_id}' not found."}], "isError": True})
                return _rpc_ok(req_id, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False})

            if name == "hw_search":
                q = str(args.get("query", "")).strip()
                if not q:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'query'"}], "isError": True})
                lim = int(args["limit"]) if args.get("limit") is not None else 10
                hits = await asyncio.to_thread(
                    engine.search,
                    q,
                    args.get("category"),
                    args.get("device"),
                    lim,
                    base,
                    args.get("doc_type"),
                    args.get("version"),
                )
                data = {"query": q, "count": len(hits), "results": hits}
                return _rpc_ok(req_id, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False})

            if name == "hw_read_pages":
                doc_id = str(args.get("doc_id", "")).strip()
                if not doc_id:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'doc_id'"}], "isError": True})
                start_p = int(args["start_page"]) if args.get("start_page") is not None else 1
                end_p = int(args["end_page"]) if args.get("end_page") is not None else None
                data = await asyncio.to_thread(engine.read_pages, doc_id, start_p, end_p, base)
                if not data:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": f"Document '{doc_id}' not found."}], "isError": True})

                content_blocks: list[dict[str, Any]] = [
                    {"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}
                ]
                # Guard context size: attach at most 2 inline base64 PNGs per hw_read_pages call
                if bool(args.get("include_images", False)):
                    for pg_item in data.get("pages", [])[:2]:
                        reg = await asyncio.to_thread(
                            engine.render_region_png, doc_id, int(pg_item["page"]), None, None, None, None, 150
                        )
                        if reg and reg.get("png_bytes"):
                            content_blocks.append(
                                {
                                    "type": "image",
                                    "data": base64.b64encode(reg["png_bytes"]).decode("ascii"),
                                    "mimeType": reg.get("mime_type", "image/png"),
                                }
                            )
                return _rpc_ok(req_id, {"content": content_blocks, "isError": False})

            if name == "hw_render_region":
                doc_id = str(args.get("doc_id", "")).strip()
                if not doc_id:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'doc_id'"}], "isError": True})
                pg = int(args["page"]) if args.get("page") is not None else 1
                dpi = int(args["dpi"]) if args.get("dpi") is not None else 350
                reg = await asyncio.to_thread(
                    engine.render_region_png,
                    doc_id=doc_id,
                    page=pg,
                    bbox=args.get("bbox"),
                    quadrant=args.get("quadrant"),
                    focus_query=args.get("focus_query"),
                    highlight_query=args.get("highlight_query"),
                    dpi=dpi,
                )
                if not reg or not reg.get("png_bytes"):
                    return _rpc_ok(
                        req_id,
                        {"content": [{"type": "text", "text": f"Unable to render page {pg} for document '{doc_id}' (must be PDF or image and within page range)."}], "isError": True},
                    )
                png_bytes = reg.pop("png_bytes")
                b_str = ",".join(str(x) for x in reg["normalized_bbox"])
                hl_q = args.get("highlight_query") or args.get("focus_query")
                hl_part = f"&highlight={urllib.parse.quote(str(hl_q), safe='')}" if hl_q else ""
                reg["region_image_url"] = f"{base}/api/doc/{urllib.parse.quote(doc_id, safe='')}/page/{pg}/region.png?bbox={b_str}&dpi={reg.get('effective_dpi', dpi)}{hl_part}"
                return _rpc_ok(
                    req_id,
                    {
                        "content": [
                            {"type": "text", "text": json.dumps(reg, ensure_ascii=False, indent=2)},
                            {
                                "type": "image",
                                "data": base64.b64encode(png_bytes).decode("ascii"),
                                "mimeType": reg.get("mime_type", "image/png"),
                            },
                        ],
                        "isError": False,
                    },
                )

            if name == "hw_lookup_register":
                dev = str(args.get("device", "")).strip()
                if not dev:
                    return _rpc_ok(req_id, {"content": [{"type": "text", "text": "Error: missing required parameter 'device'"}], "isError": True})
                lim = int(args["limit"]) if args.get("limit") is not None else 20
                data = await asyncio.to_thread(
                    engine.lookup_register,
                    dev,
                    args.get("peripheral"),
                    args.get("register"),
                    args.get("query"),
                    lim,
                )
                return _rpc_ok(req_id, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False})

            if name == "hw_ingest":
                denied = _verify_security_guards(request, require_token=True)
                if denied:
                    return denied
                rescan = bool(args.get("rescan_all", True))
                data = await asyncio.to_thread(engine.sync_all, rescan)
                return _rpc_ok(req_id, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False})

            return _rpc_err(req_id, -32601, f"Unknown tool: {name}")
        except Exception as e:
            return _rpc_ok(
                req_id,
                {"content": [{"type": "text", "text": f"Tool execution error: {type(e).__name__}: {e}"}], "isError": True},
            )

    return _rpc_err(req_id, -32601, f"Method not found: {method}")
