"""Standalone UI & CORS-free proxy server for the Night Watch Command Center.

Runs separately from `app.api` (e.g. on port 8080) so `app.api` strictly
preserves its `GET /health` and `POST /decide` route contract.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

ROOT = Path(__file__).resolve().parent.parent
UI_HTML = Path(__file__).resolve().parent / "index.html"
NIGHT0_PATH = ROOT / "docs" / "Night_Watch_Night_0.json"

ui_app = FastAPI(title="Night Watch Command Center UI", docs_url=None, redoc_url=None)

# One shared client: building an httpx client per request costs ~150 ms on Windows
# (TLS context setup), which made every proxied call look slow.
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=10.0)
    return _client


@ui_app.on_event("shutdown")
async def _close_client() -> None:
    if _client is not None:
        await _client.aclose()


def _clean_target(target: str) -> str:
    url = target.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    return url


@ui_app.get("/", response_class=HTMLResponse)
async def serve_dashboard() -> HTMLResponse:
    return HTMLResponse(UI_HTML.read_text(encoding="utf-8"))


@ui_app.get("/api/night0")
async def get_night0() -> JSONResponse:
    if not NIGHT0_PATH.exists():
        return JSONResponse(status_code=404, content={"error": "NIGHT0_NOT_FOUND"})
    data = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))
    return JSONResponse(status_code=200, content=data)


@ui_app.get("/api/proxy/health")
async def proxy_health(target: str = Query("http://127.0.0.1:8000")) -> JSONResponse:
    base = _clean_target(target)
    t0 = time.perf_counter()
    try:
        resp = await _http().get(f"{base}/health", timeout=8.0)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text}
        return JSONResponse(
            status_code=200,
            content={"ok": resp.status_code == 200, "status_code": resp.status_code, "latency_ms": elapsed_ms, "body": body},
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return JSONResponse(
            status_code=200,
            content={"ok": False, "status_code": 0, "latency_ms": elapsed_ms, "body": {"error": str(exc)}},
        )


@ui_app.post("/api/proxy/decide")
async def proxy_decide(request: Request, target: str = Query("http://127.0.0.1:8000")) -> JSONResponse:
    base = _clean_target(target)
    raw_bytes = await request.body()
    t0 = time.perf_counter()
    try:
        resp = await _http().post(
            f"{base}/decide",
            content=raw_bytes,
            headers={"Content-Type": "application/json"},
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text}
        return JSONResponse(
            status_code=200,
            content={"status_code": resp.status_code, "latency_ms": elapsed_ms, "body": body},
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return JSONResponse(
            status_code=200,
            content={"status_code": 0, "latency_ms": elapsed_ms, "body": {"error": str(exc)}},
        )
