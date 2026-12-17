# FastAPI Guardrails + Prometheus + Grafana Benchmark

## 1. Khởi chạy hệ thống
```bash
docker compose up --build -d
```

## 2. Chạy Load Test với k6
```bash
k6 run k6_loadtest.js
```

## 3. Truy vấn PromQL trên Grafana (http://localhost:3000 - admin/admin)
- **Input Guardrail p95:** `histogram_quantile(0.95, sum(rate(guardrail_duration_seconds_bucket{stage="input"}[1m])) by (le))`
- **Input Guardrail p99:** `histogram_quantile(0.99, sum(rate(guardrail_duration_seconds_bucket{stage="input"}[1m])) by (le))`
- **Output Guardrail p95:** `histogram_quantile(0.95, sum(rate(guardrail_duration_seconds_bucket{stage="output"}[1m])) by (le))`
- **Output Guardrail p99:** `histogram_quantile(0.99, sum(rate(guardrail_duration_seconds_bucket{stage="output"}[1m])) by (le))`
