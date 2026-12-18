import time
import asyncio
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel
from prometheus_client import Counter, Gauge, Histogram, generate_latest, CONTENT_TYPE_LATEST

from llm_guard import scan_prompt, scan_output
from llm_guard.input_scanners import PromptInjection, Anonymize
from llm_guard.output_scanners import Sensitive, NoRefusal
from llm_guard.vault import Vault

vault = Vault()
scanners = {}

GUARDRAIL_LATENCY = Histogram(
    "guardrail_duration_seconds",
    "Execution time of Guardrail checks in seconds",
    ["stage"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0]
)

GUARDRAIL_BLOCKED = Counter(
    "guardrail_blocked_total",
    "Total number of requests blocked by Guardrails",
    ["stage"]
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

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("Loading Guardrail models (ONNX enabled)...")
    scanners["input"] = [
        Anonymize(vault, use_onnx=True),
        PromptInjection(threshold=0.75, use_onnx=True)
    ]
    scanners["output"] = [
        Sensitive(vault, use_onnx=True),
        NoRefusal(use_onnx=True)
    ]
    print("Guardrail models loaded successfully.")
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
        HTTP_REQUESTS.labels(method=request.method, path=path, status=str(status_code)).inc()
        HTTP_REQUEST_DURATION.labels(method=request.method, path=path).observe(duration)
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
        sanitized_prompt, results_valid, _ = await asyncio.to_thread(
            scan_prompt, scanners["input"], request.prompt
        )
        if not all(results_valid.values()):
            GUARDRAIL_BLOCKED.labels(stage="input").inc()
            raise HTTPException(
                status_code=400,
                detail=f"Blocked by Input Guardrail: {results_valid}"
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
    raw_response = await mock_llm_call(clean_prompt)

    start_time = time.perf_counter()
    try:
        sanitized_response, results_valid, _ = await asyncio.to_thread(
            scan_output, scanners["output"], clean_prompt, raw_response
        )
        if not all(results_valid.values()):
            GUARDRAIL_BLOCKED.labels(stage="output").inc()
            raise HTTPException(
                status_code=500,
                detail="Blocked by Output Guardrail"
            )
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
