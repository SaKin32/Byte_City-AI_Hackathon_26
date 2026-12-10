"""FastAPI application exposing only GET /health and POST /decide."""

from __future__ import annotations

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.compiler import RuleCompiler
from app.sequencer import Sequencer
from app.store import InMemoryStore
from app.validation import ValidationError, parse_raw_body

load_dotenv()

store = InMemoryStore()
compiler = RuleCompiler(cache=store.compiled_rule_cache)
sequencer = Sequencer(store, compiler=compiler)

app = FastAPI(
    title="Night Watch",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.exception_handler(ValidationError)
async def validation_error_handler(_request: Request, exc: ValidationError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"error": exc.error_code})


@app.exception_handler(RequestValidationError)
async def framework_validation_handler(_request: Request, _exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = "INTERNAL_ERROR" if exc.status_code >= 500 else "BAD_REQUEST"
    return JSONResponse(status_code=exc.status_code, content={"error": code})


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})


@app.get("/health")
async def health() -> JSONResponse:
    """Health readiness endpoint required within 90 s of first call."""
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Synchronous event decision endpoint."""
    raw_bytes = await request.body()
    raw_payload = parse_raw_body(raw_bytes)
    status_code, body = await sequencer.dispatch(raw_payload)
    return JSONResponse(status_code=status_code, content=body)
