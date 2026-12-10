"""Phase 1 tests covering C1-C7 constraints and skeleton endpoints."""

from __future__ import annotations

import asyncio
import importlib
import os
from pathlib import Path

import httpx
import pytest

from app.api import app, store

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def reset_store() -> None:
    store.reset()


@pytest.mark.asyncio
async def test_c4_health_endpoint() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_c2_only_health_and_decide_routes_exposed() -> None:
    routes = {
        (tuple(sorted(r.methods or [])), r.path)
        for r in app.routes
        if hasattr(r, "methods") and not r.path.startswith("/openapi")
    }
    assert ("GET", "/health") in [(m[0], p) for m, p in routes if "GET" in m]
    assert ("POST", "/decide") in [(m[0], p) for m, p in routes if "POST" in m]
    paths = {r.path for r in app.routes}
    assert paths == {"/health", "/decide"}


def _sample_session_start(session_id: str = "S-test") -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:01+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


@pytest.mark.asyncio
async def test_c5_decide_stub_fast_and_no_default_422() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ok_resp = await client.post("/decide", json=_sample_session_start("S-test"))
        bad_resp = await client.post("/decide", content=b"not-json")
    assert ok_resp.status_code == 200
    assert ok_resp.json()["decision"] == "ACK"
    assert bad_resp.status_code == 400
    assert bad_resp.json() == {"error": "MALFORMED_JSON"}


@pytest.mark.asyncio
async def test_c6_burst_30_parallel_requests() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        tasks = [
            client.post("/decide", json=_sample_session_start(f"S-burst-{i}"))
            for i in range(30)
        ]
        responses = await asyncio.gather(*tasks)
    assert len(responses) == 30
    assert all(r.status_code == 200 for r in responses)


def test_c1_c3_all_modules_and_single_worker_dockerfile() -> None:
    for mod in (
        "app.api",
        "app.validation",
        "app.sequencer",
        "app.ledger",
        "app.features",
        "app.engine",
        "app.compiler",
        "app.store",
    ):
        importlib.import_module(mod)

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "--workers 1" in dockerfile
    assert "python:3.11" in dockerfile
    assert (ROOT / "requirements.txt").exists()
    assert (ROOT / ".env.example").exists()


def test_c7_no_night0_hardcoding_and_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    forbidden_literals = ["S-014", "R-ATO-02", "R-ATO-03", "C-113", "A-113", "X-771", "Rakib Traders"]
    for py_file in (ROOT / "app").glob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for literal in forbidden_literals:
            assert literal not in content, f"Forbidden Night 0 literal {literal} in {py_file}"
        assert "AIza" not in content

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore
    import subprocess
    tracked = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", ".env"], text=True).strip()
    assert tracked == ""

    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-from-env")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
    from app.compiler import RuleCompiler

    c = RuleCompiler()
    assert c.api_key == "dummy-key-from-env"
    assert c.model == "gemini-2.5-pro"
