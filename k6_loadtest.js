import http from 'k6/http';
import { check } from 'k6';

export const options = {
  scenarios: {
    chat_load: {
      executor: 'constant-vus',
      vus: Number(__ENV.VUS || 50),
      duration: __ENV.DURATION || '2m',
      gracefulStop: '30s',
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<2500', 'p(99)<3000'],
    http_req_failed: ['rate<0.30'],
  },
};

export default function () {
  const baseUrl = __ENV.BASE_URL || 'http://localhost:8000';
  const url = `${baseUrl}/chat`;
  const payload = JSON.stringify({
    prompt: 'Please summarize the Q3 financial performance for Acme Corp.',
  });
  const params = {
    headers: { 'Content-Type': 'application/json' },
    timeout: '3s',
  };

  const res = http.post(url, payload, params);
  check(res, {
    'status is 200': (r) => r.status === 200,
  });
}
