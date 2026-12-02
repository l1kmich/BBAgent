# k6 для BBAgent

Подготовлены k6 smoke/load профили для HTTP health endpoints и пользовательских путей. Измеренные результаты, пороги и рекомендации собраны в [сводке нагрузочного тестирования](../K6-SUMMARY.md). Health-профиль сам по себе читает только `/health` или `/healthz` и не затрагивает платежи или Kafka.

## Требования

- Запущенный локальный BBAgent через Docker Compose. Для доступности всех проверок, включая опциональный voice, используйте `docker compose up -d --build --wait web coordinator_worker voice` (вариант из корневого README без `voice` пропускает этот сервис).
- k6 установлен локально и доступен в `PATH`.

Остальные HTTP-сервисы обычно поднимаются зависимостями Compose. Перед первым прогоном проверьте состояние через `docker compose ps`.

## Подготовленные проверки

| Сервис | URL по умолчанию | Endpoint |
|---|---|---|
| Web/BFF | `http://127.0.0.1:8000` | `/health` |
| Profile-service | `http://127.0.0.1:8101` | `/health` |
| Bank | `http://127.0.0.1:8002` | `/health` |
| Knowledge | `http://127.0.0.1:8081` | `/healthz` |
| Agent | `http://127.0.0.1:8082` | `/health` |
| Voice | `http://127.0.0.1:8003` | `/health` |

Coordinator не публикует HTTP-порт в Compose; его работа идёт через Kafka/RabbitMQ, поэтому этот HTTP-набор его не нагружает. Kafka, RabbitMQ, PostgreSQL и Redis — инфраструктурные зависимости, а не HTTP API для k6.

## Команда запуска (когда будете готовы)

Из корня репозитория:

```powershell
k6 run .\load-tests\k6\health.js
```

По умолчанию используется `PROFILE=smoke` (1 виртуальный пользователь, 10 секунд). Нагрузочный профиль запускается только при явном выборе `PROFILE=load`:

```powershell
$env:PROFILE = 'load'
k6 run .\load-tests\k6\health.js
Remove-Item Env:PROFILE
```

Можно выбрать сервисы через `SERVICES` (например, `web,bank`) и переопределить адреса через `WEB_URL`, `PROFILE_URL`, `BANK_URL`, `KNOWLEDGE_URL`, `AGENT_URL`, `VOICE_URL`.

```powershell
$env:SERVICES = 'web,knowledge'
k6 run .\load-tests\k6\health.js
Remove-Item Env:SERVICES
```

Профили используют общие начальные пороги: менее 1% неуспешных запросов и p95 ниже 1 секунды. Перед эксплуатационным нагрузочным прогоном эти значения и профиль следует согласовать с ожидаемой мощностью стенда. `health.js` даёт только пробную нагрузку на health checks и не измеряет RPS пользовательских операций или LLM.

## Раздельная проверка сервиса и inference provider

Не объединяйте эти измерения: локальный сервис проверяется отдельно с FakeLLM, а provider — прямыми синтетическими запросами. Тесты здесь подготовлены, но не запускаются автоматически.

### Только BBAgent (FakeLLM)

`crush-service.ps1` поднимает отдельный disposable Agent container с FakeLLM и CPU/memory guard, затем выполняет `service-throughput.js` с удвоением целевого RPS на каждой ступени. Каждая ступень завершается полностью; тест останавливается, когда `/health` не отвечает в конце ступени, появляются пропуски итераций из-за насыщения генератора или достигнут заданный предел. Между ступенями рост ошибок сам по себе не останавливает прогон. Генератор по умолчанию предварительно выделяет 2,000 VUs и может динамически расти до `MaxVUs`; по умолчанию ему разрешены 4 CPU/2 GiB, тестовому Agent — 1 CPU/1 GiB. Отдельный монитор раз в секунду пишет CPU, память и `/health`. Это намеренный outage тест только disposable Agent; общий Compose-стек не нагружается.

```powershell
.\load-tests\k6\crush-service.ps1 -StartRps 10 -MaxRps 1000000 -StageSeconds 15 -MaxVUs 2000 -AgentMemory 1g -AgentCpus 1
```

RPS начинается с 10, затем удваивается до недоступности сервиса, насыщения генератора или заданного предела (максимум 1,000,000). Если появляются `dropped_iterations`, stage metrics нельзя считать точным пределом сервиса; к каждому уровню сохраняются offered RPS, завершенные запросы, ошибки и p50/p95/p99, а также CPU/memory/health samples. Сводки и логи сохраняются в `load-tests/results`. Прогон с точными целями 500→1,000 RPS (`service-crush-20261202-134530-*`) применил 10,000 VUs и не зарегистрировал dropped iterations: за 15 секунд при цели 500 поступило 7,501 запросов, при цели 1,000 — 15,103; доля ошибок составила 32.30% и 29.03%. `/health` не отвечал в шести и семи выборках соответственно, после остановки нагрузки отвечал снова; контейнер процесса оставался запущенным. Сводная частота k6 ниже цели из-за пятсекундного drain после окна нагрузки; смотрите ATP для p95/p99, успешной пропускной способности и сопоставления с другими повторениями.

### Kafka/Web E2E latency (FakeLLM)

`e2e-chat.py` uses the Web container's configured local gateway secret, submits synthetic read-balance prompts, listens for the first versioned SSE update, then polls the terminal run state. It is capped at 0.4 RPS and 50 requests to stay below the shared chat limiter; it does not create drafts or submit payments in the `read_balance` scenario. From the repository root, save the aggregate result and remove its temporary container copy:

```powershell
Get-Content .\load-tests\e2e-chat.py -Raw | docker exec -i bbagent-web-1 python - --requests 10 --rps 0.2 --timeout 30 --output /tmp/bbagent-e2e-chat.json
docker cp bbagent-web-1:/tmp/bbagent-e2e-chat.json .\load-tests\results\e2e-chat-result.json
docker exec bbagent-web-1 rm -f /tmp/bbagent-e2e-chat.json
```

For the dependent repeat-payment chain, submit five synthetic requests, create only unsigned drafts, and cancel every draft before starting the next request:

```powershell
Get-Content .\load-tests\e2e-chat.py -Raw | docker exec -i bbagent-web-1 python - --scenario repeat_payment_cancel --requests 5 --rps 0.2 --timeout 45 --output /tmp/bbagent-e2e-repeat-cancel.json
docker cp bbagent-web-1:/tmp/bbagent-e2e-repeat-cancel.json .\load-tests\results\e2e-repeat-cancel-result.json
docker exec bbagent-web-1 rm -f /tmp/bbagent-e2e-repeat-cancel.json
```

The recorded 50-sample Kafka/FakeLLM read-balance run completed all requests; p95 first-SSE update was 534 ms and p95 completion 1,081 ms. The repeat-payment flow prepared and cancelled five unsigned drafts; p95 draft preparation was 1,219 ms. To sample queue depth concurrently, start this in a second PowerShell terminal before the E2E command:

```powershell
.\load-tests\monitor-rabbitmq-queue.ps1 -OutputPath .\load-tests\results\rabbitmq-queue.csv -DurationSeconds 200 -IntervalSeconds 2
```

The saved 71 queue samples for the 50-request run showed maximum `ai.steps` depth 0 ready/0 unacknowledged and one consumer. Queue age and worker pool saturation are not sampled. The reported p99 values are nearest-rank results from small smoke samples and should not be treated as tail-latency guarantees.

### Только inference provider

`provider-throughput.js` посылает напрямую в OpenAI-compatible endpoint короткий synthetic prompt, без Agent и банковских данных. Сначала запросите допустимую квоту и бюджет у владельца ключа. Скрипт по умолчанию запускает 1 RPS, жёсткий предел сейчас 10 RPS и аварийно останавливается на первом ответе, отличном от 200 (в том числе 429).

```powershell
$env:OPENROUTER_API_KEY = '<provider key from your secret store>'
$env:LLM_MODEL = 'deepseek/deepseek-v4.1-flash-1017'
$env:PROVIDER_RPS_CAP = '1'
$env:TARGET_RPS = '1'
k6 run .\load-tests\k6\provider-throughput.js
```

После проверки результата повышайте согласованный предел и целевую нагрузку только до следующей ступени 2, 5, 10 RPS. Меняйте предел лишь после подтверждения провайдерской квоты и бюджета. После прогона очищайте переменные среды текущей сессии. Порядок, собираемые метрики, критерии сервиса и остановки описаны в ATP.

Скрипт использует локальные host-порты из `docker-compose.yml`. Для k6 в контейнере замените URL на сетевые имена compose-сервисов и внутренний порт `8000` (например, `http://web:8000`).
