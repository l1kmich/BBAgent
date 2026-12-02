import http from 'k6/http';
import { check, group } from 'k6';

const services = {
  web: { url: __ENV.WEB_URL || 'http://127.0.0.1:8000', path: '/health' },
  profile: { url: __ENV.PROFILE_URL || 'http://127.0.0.1:8101', path: '/health' },
  bank: { url: __ENV.BANK_URL || 'http://127.0.0.1:8002', path: '/health' },
  knowledge: { url: __ENV.KNOWLEDGE_URL || 'http://127.0.0.1:8081', path: '/healthz' },
  agent: { url: __ENV.AGENT_URL || 'http://127.0.0.1:8082', path: '/health' },
  voice: { url: __ENV.VOICE_URL || 'http://127.0.0.1:8003', path: '/health' },
};

const selected = (__ENV.SERVICES || Object.keys(services).join(','))
  .split(',')
  .map((name) => name.trim().toLowerCase())
  .filter(Boolean);

const unknown = selected.filter((name) => !services[name]);
if (unknown.length) {
  throw new Error(`Unknown service(s): ${unknown.join(', ')}. Choose: ${Object.keys(services).join(', ')}`);
}

const profile = (__ENV.PROFILE || 'smoke').toLowerCase();
const profiles = {
  smoke: { vus: 1, duration: '10s' },
  // Health-only capacity probe. VUs are not a fixed RPS; use
  // service-throughput.js for constant-arrival-rate on Agent /steps.
  load: { stages: [{ duration: '1m', target: 5 }, { duration: '3m', target: 5 }, { duration: '1m', target: 0 }] },
};
if (!profiles[profile]) {
  throw new Error(`Unknown PROFILE: ${profile}. Choose smoke or load.`);
}

export const options = {
  ...profiles[profile],
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<1000'],
  },
};

export default function () {
  for (const name of selected) {
    const service = services[name];
    group(`${name} health`, () => {
      const response = http.get(`${service.url}${service.path}`, {
        tags: { service: name, endpoint: 'health' },
        timeout: '5s',
      });
      check(response, {
        'health endpoint returns 200': (res) => res.status === 200,
      });
    });
  }
}
