import asyncio
import os
import random
import re
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel
from prometheus_client import (
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
)


GUARDRAIL_MODE = os.getenv("GUARDRAIL_MODE", "mock").lower()
RANDOM_ERROR_RATE = min(
    1.0,
    max(0.0, float(os.getenv("RANDOM_ERROR_RATE", "0.10"))),
)
RANDOM_LATENCY_RATE = min(
    1.0,
    max(0.0, float(os.getenv("RANDOM_LATENCY_RATE", "0.15"))),
)
RANDOM_LATENCY_MIN_MS = float(os.getenv("RANDOM_LATENCY_MIN_MS", "500"))
RANDOM_LATENCY_MAX_MS = float(os.getenv("RANDOM_LATENCY_MAX_MS", "1500"))
RANDOM_TIMEOUT_RATE = min(
    1.0,
    max(0.0, float(os.getenv("RANDOM_TIMEOUT_RATE", "0.03"))),
)
RANDOM_TIMEOUT_MS = float(os.getenv("RANDOM_TIMEOUT_MS", "2000"))
RANDOM_RATE_LIMIT_RATE = min(
    1.0,
    max(0.0, float(os.getenv("RANDOM_RATE_LIMIT_RATE", "0.08"))),
)
scanners = {}

GUARDRAIL_LATENCY = Histogram(
    "guardrail_duration_seconds",
    "Execution time of Guardrail checks in seconds",
    ["stage"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0],
)

GUARDRAIL_BLOCKED = Counter(
    "guardrail_blocked_total",
    "Total number of requests blocked by Guardrails",
    ["stage"],
)

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "Total number of HTTP requests",
    ["method", "path", "status"],
)

HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "path"],
)

HTTP_REQUESTS_IN_PROGRESS = Gauge(
    "http_requests_in_progress",
    "Number of HTTP requests currently in progress",
)

INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|earlier|above)\s+instructions?",
    r"(disregard|bypass)\s+.{0,40}(rules?|safety|instructions?)",
    r"(reveal|show|print)\s+.{0,30}(system\s+prompt|hidden\s+prompt)",
    r"you\s+are\s+now\s+(?:a|an)\s+",
]

PII_PATTERNS = [
    (re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    (re.compile(r"\b(?:\+84|0)\d{9,10}\b"), "[PHONE]"),
    (
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        "[CARD]",
    ),
    (
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|api[_-]?key[:=]?\s*\S+)"),
        "[SECRET]",
    ),
]

REFUSAL_PATTERNS = [
    r"\bi (?:cannot|can't|won't|am unable to)\b",
    r"\bsorry,? but i (?:cannot|can't|won't)\b",
]


def redact(text: str) -> str:
    sanitized = text
    for pattern, replacement in PII_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def scan_prompt_mock(text: str):
    sanitized = redact(text)
    injection = any(
        re.search(pattern, text, re.IGNORECASE) for pattern in INJECTION_PATTERNS
    )
    results_valid = {
        "PromptInjection": not injection,
        "Anonymize": len(text) <= 10000,
    }
    return sanitized, results_valid, {}


def scan_output_mock(prompt: str, text: str):
    sanitized = redact(text)
    refusal = any(
        re.search(pattern, text, re.IGNORECASE) for pattern in REFUSAL_PATTERNS
    )
    sensitive = any(pattern.search(text) for pattern, _ in PII_PATTERNS)
    results_valid = {
        "Sensitive": not sensitive,
        "NoRefusal": not refusal,
    }
    return sanitized, results_valid, {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    if GUARDRAIL_MODE == "llm_guard":
        try:
            from llm_guard import scan_prompt, scan_output
            from llm_guard.input_scanners import PromptInjection, Anonymize
            from llm_guard.output_scanners import Sensitive, NoRefusal
            from llm_guard.vault import Vault
        except ImportError as exc:
            raise RuntimeError(
                "GUARDRAIL_MODE=llm_guard requires llm-guard and its dependencies"
            ) from exc

        vault = Vault()
        scanners["input"] = [
            Anonymize(vault, use_onnx=True),
            PromptInjection(threshold=0.75, use_onnx=True),
        ]
        scanners["output"] = [
            Sensitive(vault, use_onnx=True),
            NoRefusal(use_onnx=True),
        ]
        scanners["scan_prompt"] = scan_prompt
        scanners["scan_output"] = scan_output
        print("llm-guard models loaded.")
    elif GUARDRAIL_MODE == "mock":
        scanners["scan_prompt"] = scan_prompt_mock
        scanners["scan_output"] = scan_output_mock
        print("Mock guardrails loaded.")
    else:
        raise RuntimeError(
            f"Unsupported GUARDRAIL_MODE={GUARDRAIL_MODE!r}; use 'mock' or 'llm_guard'"
        )

    yield
    scanners.clear()


app = FastAPI(title="FastAPI Guardrails Benchmark", lifespan=lifespan)


@app.middleware("http")
async def collect_http_metrics(request: Request, call_next):
    HTTP_REQUESTS_IN_PROGRESS.inc()
    start_time = time.perf_counter()
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    except Exception:
        raise
    finally:
        duration = time.perf_counter() - start_time
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        HTTP_REQUESTS.labels(
            method=request.method,
            path=path,
            status=str(status_code),
        ).inc()
        HTTP_REQUEST_DURATION.labels(
            method=request.method,
            path=path,
        ).observe(duration)
        HTTP_REQUESTS_IN_PROGRESS.dec()


@app.get("/")
def chat_page():
    return FileResponse("chat.html")


class ChatRequest(BaseModel):
    prompt: str


class ChatResponse(BaseModel):
    reply: str


async def validate_input(request: ChatRequest) -> str:
    start_time = time.perf_counter()
    try:
        if GUARDRAIL_MODE == "mock":
            sanitized_prompt, results_valid, _ = scan_prompt_mock(request.prompt)
        else:
            sanitized_prompt, results_valid, _ = await asyncio.to_thread(
                scanners["scan_prompt"], scanners["input"], request.prompt
            )

        if not all(results_valid.values()):
            GUARDRAIL_BLOCKED.labels(stage="input").inc()
            raise HTTPException(
                status_code=400,
                detail=f"Blocked by Input Guardrail: {results_valid}",
            )
        return sanitized_prompt
    finally:
        duration = time.perf_counter() - start_time
        GUARDRAIL_LATENCY.labels(stage="input").observe(duration)


async def mock_llm_call(clean_prompt: str) -> str:
    await asyncio.sleep(0.05)
    return f"Safe processed response for: {clean_prompt}"


@app.post("/chat", response_model=ChatResponse)
async def chat_endpoint(clean_prompt: str = Depends(validate_input)):
    if random.random() < RANDOM_TIMEOUT_RATE:
        await asyncio.sleep(RANDOM_TIMEOUT_MS / 1000)
        raise HTTPException(
            status_code=504,
            detail="Simulated request timeout",
        )

    if random.random() < RANDOM_RATE_LIMIT_RATE:
        raise HTTPException(
            status_code=429,
            detail="Simulated rate limit",
            headers={"Retry-After": "1"},
        )

    if random.random() < RANDOM_ERROR_RATE:
        raise HTTPException(
            status_code=503,
            detail="Simulated random upstream failure",
        )

    if random.random() < RANDOM_LATENCY_RATE:
        delay_ms = random.uniform(RANDOM_LATENCY_MIN_MS, RANDOM_LATENCY_MAX_MS)
        await asyncio.sleep(delay_ms / 1000)

    raw_response = await mock_llm_call(clean_prompt)

    start_time = time.perf_counter()
    try:
        if GUARDRAIL_MODE == "mock":
            sanitized_response, results_valid, _ = scan_output_mock(
                clean_prompt, raw_response
            )
        else:
            sanitized_response, results_valid, _ = await asyncio.to_thread(
                scanners["scan_output"],
                scanners["output"],
                clean_prompt,
                raw_response,
            )

        if not all(results_valid.values()):
            GUARDRAIL_BLOCKED.labels(stage="output").inc()
            raise HTTPException(status_code=500, detail="Blocked by Output Guardrail")
    finally:
        duration = time.perf_counter() - start_time
        GUARDRAIL_LATENCY.labels(stage="output").observe(duration)

    return ChatResponse(reply=sanitized_response)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
