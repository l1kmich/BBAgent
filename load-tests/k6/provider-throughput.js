import http from 'k6/http';
import { check } from 'k6';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';

// Provider-only capacity probe. Sends synthetic prompts directly to an
// OpenAI-compatible endpoint; it does not call BBAgent or include bank data.
const target = Number(__ENV.TARGET_RPS || 1);
const rampSeconds = Number(__ENV.RAMP_SECONDS || 30);
const holdSeconds = Number(__ENV.HOLD_SECONDS || 60);
const baseUrl = (__ENV.LLM_BASE_URL || 'https://openrouter.ai/api/v1').replace(/\/$/, '');
const model = __ENV.LLM_MODEL || 'deepseek/deepseek-v4.1-flash-1017';
const apiKey = __ENV.OPENROUTER_API_KEY || __ENV.LLM_API_KEY || '';
const approvedCap = Number(__ENV.PROVIDER_RPS_CAP || 1);

if (!Number.isInteger(approvedCap) || approvedCap < 1 || approvedCap > 10) {
  throw new Error('PROVIDER_RPS_CAP must be an integer from 1 to 10 for this bounded probe');
}
if (!Number.isInteger(target) || target < 1 || target > approvedCap) {
  throw new Error('TARGET_RPS must be an integer at or below PROVIDER_RPS_CAP');
}
if (!apiKey) throw new Error('Set LLM_API_KEY through a secret environment variable');

const provider429 = new Counter('provider_429');
const inputTokens = new Trend('provider_input_tokens', true);
const outputTokens = new Trend('provider_output_tokens', true);
const rateLimitRemaining = new Trend('provider_rate_limit_remaining', true);

export const options = {
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: { provider_inference: {
    executor: 'ramping-arrival-rate',
    startRate: Math.min(1, target), timeUnit: '1s',
    preAllocatedVUs: Math.min(20, Math.max(2, target * 2)),
    maxVUs: Math.min(40, Math.max(10, target * 4)),
    stages: [
      { duration: `${rampSeconds}s`, target },
      { duration: `${holdSeconds}s`, target },
      { duration: '10s', target: 0 },
    ],
  } },
};

export default function () {
  const response = http.post(`${baseUrl}/chat/completions`, JSON.stringify({
    model,
    messages: [{ role: 'user', content: 'Synthetic benchmark request. Reply with the word OK.' }],
    max_tokens: 8,
    temperature: 0,
    stream: false,
    provider: { zdr: true, data_collection: 'deny' },
  }), {
    headers: { Authorization: `Bearer ${apiKey}`, 'Content-Type': 'application/json' },
    timeout: '60s', tags: { component: 'inference_provider', model },
  });

  if (response.status === 429) provider429.add(1);
  const ok = check(response, { 'provider returned completion': (r) => r.status === 200 });
  if (!ok) exec.test.abort(`Provider returned HTTP ${response.status}; stopping this RPS stage`);
  if (response.status === 200) {
    const remaining = Number(response.headers['X-RateLimit-Remaining']);
    if (Number.isFinite(remaining)) rateLimitRemaining.add(remaining);
    try {
      const usage = response.json('usage');
      if (usage?.prompt_tokens != null) inputTokens.add(Number(usage.prompt_tokens));
      if (usage?.completion_tokens != null) outputTokens.add(Number(usage.completion_tokens));
    } catch (_) {
      // Status and latency remain measurable if a provider omits usage fields.
    }
  }
}
