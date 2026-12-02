import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const baseUrl = (__ENV.WEB_URL || 'http://host.docker.internal:8000').replace(/\/$/, '');
const gatewaySecret = __ENV.WEB_GATEWAY_SECRET || '';
const actorId = __ENV.TEST_ACTOR_ID || '30700047';
const clientId = __ENV.TEST_CLIENT_ID || '2000000020';
const target = Number(__ENV.TARGET_RPS || 1);
const duration = __ENV.DURATION || '40s';

if (!gatewaySecret) throw new Error('Set WEB_GATEWAY_SECRET through the local environment');
if (!Number.isInteger(target) || target < 1 || target > 5) throw new Error('TARGET_RPS must be between 1 and 5 for this rate-limit check');

const accepted = new Counter('chat_accepted_202');
const limited = new Counter('chat_rate_limited_429');
const otherStatus = new Counter('chat_other_status');

export const options = {
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: { chat_rate_limit: {
    executor: 'constant-arrival-rate',
    rate: target, timeUnit: '1s', duration,
    preAllocatedVUs: target,
    maxVUs: target,
  } },
};

export function setup() {
  const response = http.get(`${baseUrl}/session`, {
    headers: {
      'X-Gateway-Secret': gatewaySecret,
      'X-Actor-Id': actorId,
      'X-Client-Id': clientId,
    },
    tags: { endpoint: 'session_setup' },
  });
  if (response.status !== 200) throw new Error(`Local test session setup failed: HTTP ${response.status}`);
  const cookie = response.cookies.bbagent_bank?.[0]?.value;
  const csrf = response.json('csrf');
  if (!cookie || !csrf) throw new Error('Web session setup did not return the expected cookie and CSRF token');
  return { cookie, csrf };
}

export default function (session) {
  const key = `load-${__VU}-${__ITER}-${Date.now()}`;
  const response = http.post(`${baseUrl}/chat`, JSON.stringify({ message: 'What is my balance?' }), {
    headers: {
      'Content-Type': 'application/json',
      'Cookie': `bbagent_bank=${session.cookie}`,
      'X-CSRF-Token': session.csrf,
      'Idempotency-Key': key,
    },
    timeout: '10s',
    tags: { endpoint: 'chat_submit' },
  });

  if (response.status === 202) accepted.add(1);
  else if (response.status === 429) limited.add(1);
  else otherStatus.add(1);
  check(response, { 'chat accepted or rate-limited': (r) => r.status === 202 || r.status === 429 });
}
