# FastAPI Guardrails + Prometheus + Grafana Benchmark

## 1. Khởi chạy hệ thống
```bash
docker compose up --build -d
```

Mặc định API dùng guardrail giả lập nhẹ dựa trên regex/rule
(`GUARDRAIL_MODE=mock`). Chế độ này không tải model.

Để thử llm-guard, cần cài riêng `llm-guard[onnxruntime]` và
`onnxruntime`, rồi đặt `GUARDRAIL_MODE=llm_guard`; các model có thể
tốn nhiều dung lượng và không được cài mặc định trong image này.

## 2. Chạy Load Test với k6

Chạy k6 bằng Docker cùng Docker Compose network:
```bash
docker compose run --rm k6
```

Hoặc chạy k6 như một service rồi xem log:
```bash
docker compose up -d k6
docker compose logs -f k6
```

## 3. Truy vấn PromQL trên Grafana (http://localhost:3000 - admin/admin)
- **Input Guardrail p95:** `histogram_quantile(0.95, sum(rate(guardrail_duration_seconds_bucket{stage="input"}[1m])) by (le))`
- **Input Guardrail p99:** `histogram_quantile(0.99, sum(rate(guardrail_duration_seconds_bucket{stage="input"}[1m])) by (le))`
- **Output Guardrail p95:** `histogram_quantile(0.95, sum(rate(guardrail_duration_seconds_bucket{stage="output"}[1m])) by (le))`
- **Output Guardrail p99:** `histogram_quantile(0.99, sum(rate(guardrail_duration_seconds_bucket{stage="output"}[1m])) by (le))`
