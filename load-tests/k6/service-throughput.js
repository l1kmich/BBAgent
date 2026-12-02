import http from 'k6/http';
import { check } from 'k6';

// One constant-arrival-rate crush stage. crush-service.ps1 doubles TARGET_RPS
// between invocations until the disposable Agent fails or the generator saturates.

const target = Number(__ENV.TARGET_RPS || 10);
const duration = __ENV.DURATION || '15s';
const maxVUs = Number(__ENV.MAX_VUS || 2000);
const preAllocatedVUs = Number(__ENV.PREALLOCATED_VUS || Math.min(2000, maxVUs));
const endpoint = __ENV.AGENT_URL || 'http://host.docker.internal:8182';
const token = __ENV.AGENT_SERVICE_TOKEN || '';
if (!Number.isInteger(target) || target < 1 || target > 1000000) throw new Error('TARGET_RPS must be between 1 and 1000000');
if (!/^https?:\/\/(localhost|127\.0\.0\.1|host\.docker\.internal):8182$/.test(endpoint)) throw new Error('Service crush test is locked to the disposable local Agent port 8182');
if (!Number.isInteger(maxVUs) || maxVUs < 10 || maxVUs > 10000) throw new Error('MAX_VUS must be between 10 and 10000');
if (!Number.isInteger(preAllocatedVUs) || preAllocatedVUs < 1 || preAllocatedVUs > maxVUs) throw new Error('PREALLOCATED_VUS must be between 1 and MAX_VUS');
if (!token) throw new Error('Set AGENT_SERVICE_TOKEN through a secret environment variable');

export const options = {
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: { llm_steps: {
    executor: 'constant-arrival-rate',
    rate: target, timeUnit: '1s', duration,
    preAllocatedVUs,
    maxVUs,
  } },
  thresholds: {
    // Let each stage finish so the wrapper can distinguish a dead Agent from
    // a temporarily saturated generator and record the full failure window.
    dropped_iterations: ['count==0'],
    http_req_duration: ['p(95)<5001', 'p(99)<5001'],
  },
};

export default function () {
  const id = `${__VU}-${__ITER}-${Date.now()}`;
  const payload = JSON.stringify({
    schema_version: 1, run_id: `load-${id}`, step_id: `step-${id}`,
    trace_id: `load-${id}`, message: 'What is my balance?',
    history: [], observations: [], allowed_actions: ['answer'],
  });
  const response = http.post(`${endpoint}/steps`, payload, {
    headers: { 'Content-Type': 'application/json', 'X-Service-Token': token, 'X-Trace-Id': `load-${id}` },
    timeout: '5s', tags: { endpoint: 'agent_steps' },
  });
  check(response, { 'Agent returns a decision': (r) => r.status === 200 });
}
