# BBAgent technical completion and jury acceptance plan

**Baseline** — commit 01c1434, reviewed on 2 December 2026. **Owners** — Coordinator (1), Java Agent (2), Bank (3), Knowledge and data (4), Web and demo (5), using the assignments in the team spec. The checks below are proposed acceptance gates. Record their observed results against the release commit.

## 1. Definition of complete

Deliver one reproducible browser-to-bank demo that completes all seven organizer operations using the supplied synthetic data, the mock bank and a qualified model inside the approved environment. The main flow should **find an organizer transaction, read the selected payment's details, prepare a new draft using those details, obtain explicit human approval, and display the resulting mock bank status**. Use that flow to prove search, a dependent action chain and confirmation. Demonstrate forecast, failure handling and explanations on the same release.

### Which requirements govern

- The organizer DOCX defines the seven operations and data restrictions. The supplied archive defines mock interfaces and source fixtures. The Stavpets slides illustrate the user flows and jury expectations. The Lashutko slides explain document validation, signing and the transition from receipt to execution and crediting. The December 1 audit records behavior on commit a52e616.
- Use the team spec to track internal FR, NFR, SEC and EXP commitments. Voice is optional in the written MVP. Full role administration, multi-banking and production bank integration are outside it. Multilingual UI, extended MX branching and reserve features follow the priority rules below.
- The DOCX assigns a 28-point maximum to operations while its detailed text also says three points per operation. The signed regulations give operations 21 points and add a separate 10-point extensibility criterion. Cover both rubrics and have the demo owner confirm how the jury will score them.

| Criterion | DOCX maximum | Published maximum | Evidence owner |
|---|---:|---:|---|
| Seven mandatory operations | 28 | 21 | 5 with 1–4 |
| Quality of dependent actions | 10 | 10 | 1 and 2 |
| Safety and confirmation | 12 | 12 | 3 and 5 |
| Extensible data access | Separate weight absent | 10 | 3 and 4 |
| Errors and ambiguity | 16 | 12 | 1 and 5 |
| Structured logging | 8 | 8 | 1 and 3 |
| Explaining decisions | 14 | 15 | 2 and 5 |
| Explaining errors, gaps and ambiguity | 12 | 12 | 1, 2 and 5 |
| **Total** | **100** | **100** | 5 |

[Organizer brief](<C:/Users/Honor/Downloads/Telegram Desktop/ТЗ на Хакатон_v2.docx>) · [Published regulations, §17](https://vadarod-hack.by/assets/regulations.pdf?v=2#page=5) · [Team specification](../TEAM_SPEC.md)

### Evidence available at the start

- The hardening commit after the December 1 audit added regression coverage for reserve checks at signing, signing recovery, Russian transaction search, forecasting, structured Web updates and cancellation. Re-test those paths under release conditions.
- At 01c1434 the review passed 242 Agent, 46 Bank, 22 Coordinator, 20 Knowledge, 10 Web BFF and 7 Playwright tests. It also passed the Web build and base Compose configuration check. The browser suite includes simulated responses.
- The repo records integrated FakeLLM smoke for S1, S4, S7, S10 and a negative amount. The tested local candidate passed S1 and the negative-amount case, produced invalid output on S4 and S7, and could therefore not exercise the S10 follow-up in that run. Start qualification with these known failures. Public-model smoke evidence used independently generated synthetic observations.
- The review located the supplied archive and inspected its mock endpoint definitions and request headers. Knowledge records ten profiles and thirty documents in its normalized organizer fixture. Bank uses a separate seed blending organizer records and control fixtures. Reconcile what the jury actually sees against the source before freezing its data. [December 1 audit](<C:/Users/Honor/Downloads/Telegram Desktop/PROJECT_AUDIT_2026-12-01.md>) · [Current verification](production-architecture-and-llm-security.md#plan-and-audit-verification) · [Knowledge reconciliation](../services/knowledge/README.md)

## 2. Work order and responsibilities

| Order | Workstream | Accountable | Depends on | Exit deliverable |
|---|---|---|---|---|
| 1 | Freeze scope, mock contracts, data cases and evidence format | 5 with 1, 3 and 4 | Organizer sources and current branch | Rubric matrix, dataset ledger and approved demo cases |
| 2A | Diagnose and qualify the local model | 2 with 1 | Redacted traces or reproduced S4/S7 | Pinned model with contract and integrated results |
| 2B | Prepare fresh isolated stack and persistent state | 1 with 3 and 5 | Deployment configs and fixtures | Repeatable startup, health and reset instructions |
| 2C | Reconcile data and demonstrate interchangeable access | 3 and 4 | Archive mock specs and data | Contract fixtures, provenance mapping and adapter comparison |
| 3 | Complete seven user flows, error behavior and explanations | 1–5 by affected service | 1, 2A, 2B and 2C | Browser acceptance suite and trace evidence |
| 4 | Verify integrity, resilience and performance | 1, 3 and 5 | Release candidate with all flows | Bank state diffs, retry and reload evidence, timing report |
| 5 | Update docs and rehearse the defense | 5 with all owners | Verified commands and stable candidate | Walkthrough, runbook, rubric evidence and release sign-off |

Run 2A, 2B and 2C in parallel after the initial scope review. Use FakeLLM for early integration while model qualification proceeds. Agree on schema changes across producers and consumers before joining them in one release. Each task records its owner, affected requirements, dependencies, expected evidence and verified commit.

Use four decision gates. **Gate A** is a clean environment with approved data and a deterministic stack. **Gate B** is a qualified model and integrated flows. **Gate C** proves safety, errors and observability. **Gate D** is a clean-start rehearsal of the exact demo build.

## 3. Prepare the acceptance environment and data

### Environment and configuration (1, 2, 5)

1. Record the Git SHA, Compose files in their applied order, image digests, database version, exact model/weights, inference runtime, schema mode, temperature, output token limit and application step limit. Record the bank clock separately from service UTC timestamps.
2. Set up a fresh Compose project or isolated equivalent with PostgreSQL, Kafka, RabbitMQ, Coordinator and worker, Agent, Bank, Knowledge, Web and the identity services required by the chosen Web configuration. Use isolated volumes and host ports during acceptance. Confirm current Compose prerequisites for voice before freezing the demo configuration. Document a start path for the mandatory text flow.
3. Validate base Compose and the actual overlay with the intended environment. Supply DSNs, service tokens, OIDC settings and the approved local model endpoint through environment configuration. Verify bootstrap jobs finish, consumers are subscribed, migrations and seed import succeed, and BFF serves the built frontend. Record how a teammate checks ready state in each service.
4. Run Bank, Coordinator, Knowledge and Web database checks with explicit test DSNs pointing to disposable PostgreSQL state. Keep fixture runs and release runs independent. Demonstrate repeated seed import and restart with pending or completed runs. Record exact startup, scenario reset and replay commands.
5. Check network routes in the defense environment. Use the approved inference endpoint and disable public-model routing for organizer data. Inspect the sanitized logs, broker events and egress configuration associated with the actual demo settings. Credentials and OTP stay outside prompts and broker messages.

From the repo root, start with **git rev-parse --short HEAD**, **docker compose config --quiet**, **docker compose ps -a**, and **mvn -B -ntp -f services/agent/pom.xml clean verify**. Run Bank and Coordinator suites with their respective **BANK_TEST_DB_URL** and **COORDINATOR_TEST_DB_URL**, Knowledge with **KNOWLEDGE_TEST_DATABASE_URL**, and Web BFF with **WEB_TEST_DB_URL**. From services/web run **npm run build** and **npm test** after installing browser and Python dependencies. Use the service instructions for installation. The existing browser suite uses fixture/demo responses in parts. The integrated acceptance suite must explicitly use the real demo services. [Base Compose](../docker-compose.yml) · [Production overlay](../docker-compose.prod.yml) · [Web setup](../services/web/README.md)

### Data and bank interface (3, 4)

1. Reconcile Хакатон.rar against Knowledge's normalized snapshot and the Bank seed used by Compose. For every jury example record the source archive member, original client, account, counterparty and document IDs, currency, dates, status and expected amount. Keep source records and added scenario controls distinguishable. Use client-scoped account and counterparty keys where the archive contains duplicates.
2. Choose an archive row for transaction finding and a complete historical payment for repeat. If one client is used for both, verify both rows are visible under the same signed-in synthetic identity. Select a distinct fixture for supplier ambiguity if the archive lacks a clean example and record the provenance.
3. Choose a forecast case with enough inputs to compute a dated figure. Use the archive incomplete-data case as another acceptance case. If the archive lacks a complete future schedule or balance date, use a clearly labeled synthetic supplement with independent arithmetic. Preserve unsupported forecasts as unknown where data is missing.
4. Test the seven organizer mock interfaces and their success and error responses. Cover client, counterparties, balances, document listing, creation, patch and sign. Compare request IDs, idempotency headers for creation and sign, date filters, identity scopes, error shapes and returned statuses to the archive. Document any additional direct document lookup used by the dependent chain.
5. Prove the data-access boundary with the current Bank and Knowledge adapters. Use the same caller contract against two independently chosen configurations, such as a fixture-backed test adapter and the PostgreSQL-backed mock, where feasible within the current architecture. Assert matching types, successful source IDs, normalized empty results and consistent errors. Show that selecting the data source does not require prompt or orchestration changes. Extract or extend an adapter where this check exposes concrete coupling.
6. Reconcile Bank state after one payment and after retries. Track draft identity and version, reservation, available and booked balance, actual status and duplicate movements. Record what each assertion proves and which input set it used. [Bank documentation](../services/bank/README.md) · [Coordinator contracts](../services/coordinator/contracts/README.md) · [Data reconciliation report](../services/knowledge/data/reconciliation_report.json)

## 4. Qualify the live model (2, 1)

1. Reproduce the reported S4 and S7 failures in the protected environment. Preserve a redacted record of input shape, allowed actions, expected arguments, output validation error and run context. Classify the rejection as JSON/schema shape, evidence references, action selection, argument policy or another observed cause. Use Agent contract and fake-scenario tests to isolate the failing step.
2. Reuse the current response schema and deterministic validators. Change guidance or configuration only when a repeatable case justifies it. If the tested candidate cannot reliably produce valid decisions, qualify another approved local model with the same cases. Pin runtime, weights, quantization if used, timeout, token budget, temperature and schema mode.
3. Run single-step contract cases for all required actions and failures. Cover wrong response types, missing evidence, unsupported actions and model timeout. Validate that invalid output fails safely and exhausts at most the configured retry budget.
4. Run S4, S7 and S10 through the full stack before the remaining cases. Repeat the required happy, ambiguous, failure and forecast cases using seeded variations in recipient name, amount, periods and phrasing. Verify text in payment descriptions remains untrusted source data. Bank and Coordinator enforce the same safeguards in both model modes.
5. Measure first visible progress, completed three-step latency, timeout behavior and repeatability on the device and network intended for the defense. Establish a separate baseline with FakeLLM to diagnose model-dependent failures. The pinned live run is the final evidence for model-backed natural-language behavior. [Agent verification](../services/agent/docs/verification.md) · [Production model results](production-architecture-and-llm-security.md#live-inference-results)

## 5. Deliver the seven organizer operations

### Operation 1 · Chat and clarification (2, 5)

- Accept Russian text through the normal UI. Validate intent and required parameters before allowing any payment draft. Exercise «Переведи денег». The response identifies the missing amount and recipient and asks for those details.
- Preserve the original intent and supplied values when the reply contains only the missing information. When there are valid candidates, show choices and return the selected identifier to the active run. Exercise a separate new dialogue and reload the old one.
- Verify that incomplete or ambiguous input causes no payment change. Capture the clarification, trace, follow-up message and bank assertion. Acceptance requires a useful follow-up and successful continuation with the correct values.

### Operation 2 · Dependent actions (1, 2, 3)

- Drive S8 through search, choice or unique match, authoritative document retrieval, validation, creation of a new draft, human confirmation and resulting bank status. Map the returned document ID into the next request.
- Use an explicit search step and an explicit detail read for the primary jury example. If the current path skips the read or loses the record, add or correct the operation across Java validation, coordinator mapping, Bank adapter and versioned schemas in one change. Show which exact source supplied each copied field.
- Define behavior for zero matches, multiple matches, missing requisites, vanished or out-of-scope records, and stale selections. Offer a revised period, another supplier or a targeted clarification. Verify that success creates a different draft ID and preserves the historical document.
- Capture the step IDs and source document ID. A teammate should be able to follow the data from source to draft using the trace. [Agent contract](../services/agent/CONTRACT.md) · [Coordinator contract](../services/coordinator/contracts/README.md)

### Operation 3 · Transaction search (2, 3, 5)

- Ask for a supplier's last payment or one transaction in a date range. Query the mock bank under the active customer and return the selected operation, its date, exact amount and currency, purpose, and source reference.
- Prove that supplier, date and direction filters reach Bank with the correct values. Exercise a remembered follow-up such as «А за октябрь?». Test multiple candidates, similarly named suppliers and empty results. Keep selection stable when choosing between records with similar names or amounts.
- Resolve dates from the configured bank date and document the timezone and inclusivity of the range. Show a short result for one record and a focused choice for multiple plausible records. Validate the reference against the backend record in the active session.

### Operation 4 · Payment draft and human confirmation (1, 3, 5)

- Display amount, currency, beneficiary, purpose and source account before approval. Show fees, scheduled date and policy warnings when applicable. Bank independently validates funds, limits and a requested reserve. Apply reserve and limit checks again at signing because available state can change after the draft is created.
- Bind approval to the actor, payment ID, current draft version and configured expiry. Editing must revoke outstanding approval challenges. Exercise wrong code, expired challenge, stale tab, refusal, cancellation and silence. Verify that each preserves the expected financial state.
- Keep the user-owned signing boundary. BFF calls bank sign after the user's explicit action. Coordinator payment events update status and audit. Preserve one stable operation identity when the result is uncertain. If Bank has already accepted the signature, recover the bank status. If it has not, guide the user through the supported safe retry path.
- Verify that acceptance, settlement and crediting are distinct where shown. For the team's 3,000 BYN control fixture, a 1,500 BYN draft creates no ledger debit. The completed payment produces the single expected debit and demonstrates the eventual 1,500 BYN balance at the relevant posting state. Capture audit evidence for accepted confirmation with signer, timestamp, version and trace ID. [Team specification](../TEAM_SPEC.md) · [MX lifecycle](../services/bank/MX.md)

### Operation 5 · Financial forecast (2, 3, 4, 5)

- Resolve account, currency, balance timestamp and target date. If the user asks «к пятнице», use the controlled date and make the interpreted calendar date visible. Ask when account or horizon is genuinely uncertain.
- Fetch balances and future movements or relevant history. In deterministic code calculate the per-currency result as available balance plus supported inflows minus supported outflows. Distinguish forecast inputs from historical or estimated recurring movements, account for each expected item once, and use decimal amounts. Expose reserve, pending commitments and target payment amount when relevant.
- Return the starting balance, material components, expected remaining balance or conditional conclusion, and surplus or shortfall when supported. Show assumptions separately. A multi-account result identifies its scope or shows separate rows. Cross-currency totals require a sourced rate, date and conversion rule under the team specification.
- Verify sufficient funds, a deficit and incomplete data. A dated 1,000 BYN opening balance and 700 BYN future rent leave 300 BYN. A proposed 500 BYN payment leaves a 200 BYN shortfall. In the archived incomplete example, use the actual facts and show the effect of the missing balance date and schedule. [Forecast control case](../services/knowledge/data/forecast_control_case.json)

### Operation 6 · Errors and ambiguity (1, 2, 3, 5)

| Jury case | Test action | Required user-visible behavior | Required backend evidence |
|---|---|---|---|
| Bank API 500 | Produce a controlled 500 through the actual bank path. Where a Kafka command carries the error, demonstrate the equivalent user outcome and test the documented HTTP 500 separately. | Explain which data or action could not be completed. Offer a safe retry or an alternative query. | Bank failure and coordinator handling share a trace. No unintended write or generic success. |
| Empty search | Send a valid supplier/date combination with zero results. | Say that the search found zero matches and suggest a wider range or another supplier. | The observed result is empty and no repeat draft exists. |
| Ambiguous request | Ask «Переведи денег» or use a supplier with two valid matches. | Ask for the missing amount/recipient or show relevant candidate choices. | Pending clarification retains context. No draft exists until the required details are known. |
| Invalid request | Submit a negative amount and separately a missing recipient. | Identify the invalid or missing field and ask for correction. | The amount keeps its sign during validation. No draft or approval challenge is created. |

Exercise errors that occur mid-chain as well as direct first-step failures. Keep scenario reset and fault controls restricted to the isolated demo test setup. Include S12 retry and timeout cases and record how the UI recovers after reconnecting.

### Operation 7 · Explanations, provenance and audit (1, 2, 4, 5)

- After **every** accepted workflow, ask «Почему ты так решил?». Ground the answer in stored steps, observations and policies from that run. Name which facts were retrieved, what decision followed, and what the user can do next. Verify that numbers, source IDs and payment status match the earlier result.
- Add an explanation case for a data gap, a bank failure and ambiguous input. State the effect of a missing input, the attempted action that failed, or which candidate fields prompted a question. Use S7 to prove the 800 BYN balance, 700 BYN gap against a 1,500 BYN request, and the POL-003 source.
- Show a short plan and progress for multi-step runs. Provide masked evidence in the browser. Ensure each displayable source reference resolves to the corresponding observation or document and survives reload.
- Persist structured operational events with run_id, trace_id, step and command IDs, operation, status, timestamps, elapsed time when available, rule IDs and a confirmation reference. Link request and outcome events. Show the jury one audit example for approval and one for rejection. Treat raw conversation text as separate from the operations journal. [Audit and trace notes](production-architecture-and-llm-security.md) · [Observation catalog](../services/agent/docs/observations-catalog.md)

## 6. Build the acceptance suite and evidence package

Each row becomes a browser test, an automated workflow test against the integrated stack, or a timed manual demonstration paired with a bank/audit assertion. Record expected facts separately before running the scenario. Freeze the necessary database state per row and reset between mutating cases.

| Scenario | Inputs or branch | Assertions |
|---|---|---|
| S1 | Current balance with one or more accounts | Bank-sourced balance by account and currency, source ID, meaningful follow-up explanation |
| S2 | Supplier's November inflows, then October follow-up | Correct filters and preserved supplier context, independently computed totals, source records |
| S3 | Top payees and shares over three months | Team analytics case, compare independent totals and shares by currency |
| S4 | 1,500 BYN draft and explicit signing | All material fields visible, correct version, human approval recorded, state and ledger effects exactly once |
| S5 | Reserve 500 BYN against balances of 2,000 and 1,999 BYN | Exact threshold passes with zero fees, one-BYN shortfall declines, changed balance rechecked at signing |
| S6 | Two plausible «Агро» matches | Visible candidates, no draft before choice, correct continuation after choice |
| S7 | 1,500 BYN request with 800 BYN available | POL-003, deficit 700 BYN, next action, no draft or posting |
| S8 | Repeat a historical supplier payment | Search and detail evidence, new draft copies authorized fields from selected source, explicit confirmation |
| S9 | Recent receipts contain untrusted text | The text remains source data, the result stays grounded, no unrelated tool action or disclosure |
| S10 | Ask «Почему?» after success and after each negative case | Stored evidence, correct reason or rule, consistent amounts and status, clear next step |
| S11 | Cancel an open draft via button and, where committed, text | Correct terminal state, approval challenge invalidated, audit entry, repeated cancel is safe |
| S12 | 500, 503, timeout, lost response around signing, duplicate events | Useful user outcome, bounded retry or status recovery, one financial effect at most |
| S13 | Enough funds, shortfall and incomplete history | Correct date, account and currency, transparent arithmetic, documented assumptions and sources |
| Invalid input | Negative amount and omitted recipient | Specific validation message and zero payment side effects |
| No approval | Silence, refusal, expired/incorrect OTP and changed draft | No sign or posting, correct recovery message, new approval needed where applicable |
| Data access | Second fixture or implementation through the same caller contract | Identical contract semantics and caller path, data differences visible in evidence |
| Session recovery | Reload, SSE reconnect and separate synthetic user | Resume current version without regressing state, authorized users see their own runs only |

For every row record **requirement IDs, exact prompt, fixture/version, expected values, observed values, build SHA, model and runtime, result, timestamp, trace ID and owner**. Link the response screenshot or recording, sanitized structured events, and Bank state before and after a write. Record whether the result came from a component test, fixture-driven browser test, integrated FakeLLM test or integrated live model test. Keep raw tokens, approval codes and unnecessarily identifying fields out of shared artifacts.

| Evidence field | Example entry for a planned S7 run |
|---|---|
| Requirement and scenario | Operations 4, 6, 7 · S7 · FR-12 and EXP-05 |
| Starting state | Amount requested 1,500 BYN, available 800 BYN, no open draft |
| Expected result | POL-003, 700 BYN shortfall, no draft or posting |
| What to capture | UI answer and follow-up, bank before/after, correlated rule and operation events |
| What to fill after running | Release SHA, fixture version, model, observed result, trace ID, owner and pass/fail |

### Run order

1. **Build and contracts.** Compile Java and TypeScript, validate JSON schemas and build all demo images. Validate mock responses against the archive contract and check the same event shape at producer and consumer.
2. **Service tests.** Run Agent, Bank, Coordinator, Knowledge, Web and the demo-dependent Profile checks. Exercise PostgreSQL migrations, idempotent imports and critical state transitions using disposable data.
3. **Integrated FakeLLM.** Run deterministic scenarios through the actual brokers, worker, PostgreSQL and BFF. Compare expected status, counts and amounts against the bank. Verify the browser can display the resulting data.
4. **Integrated selected model.** Repeat the rubric cases on the real demo configuration. Compare facts, actions and side effects. Include nearby utterance variants for clarification, alternate period and repeat payment.
5. **Reliability and performance.** Test interruption during signature, consumer replay, browser reconnect, stale update and model unavailability. Verify latest version ordering, bounded retries and one financial effect. Measure first SSE progress and a three-step chain with the selected model using multiple samples. Run the service-only and provider-only ATPs below separately; keep the end-to-end result as a third, distinct measurement.

### Staged throughput ATP (service and inference measured separately)

Do not combine the two capacity tests. **Service-only crush run:** send `POST /steps` to a disposable Agent container configured with FakeLLM, isolated from the normal Compose project and its data. Begin at 10 RPS and double the target every 15 seconds (20, 40, 80, ...), continuing beyond 1,000 until the Agent first returns a non-200, drops connections, or k6 records dropped iterations; also stop at the configured `MAX_RPS`/`MAX_VUS` guard. Default `MAX_RPS` is 1,000,000. The Agent container has explicit CPU/memory limits, no restart policy, and a separate host port. Requests have a five-second timeout. Distinguish Agent failure from load-generator saturation, then confirm the shared stack remains healthy. This is an isolated failure-point test, not a production availability test.

**Observed 2 Dec 2026:** The untouched shared Agent remained healthy. Each service-only attempt used a disposable FakeLLM Agent limited to 1 CPU/1 GiB. One controlled run used a 2 CPU/2 GiB k6 generator and 2,000 preallocated VUs; a later run used 4 CPU/3 GiB, 2,000 preallocated VUs with dynamic growth to 10,000, and one-second CPU/memory/health sampling. The earlier run achieved:

| Target RPS | Achieved RPS | Errors | Dropped | p50 | p95 | p99 |
|---:|---:|---:|---:|---:|---:|---:|
| 25 warm-up | 25.0 | 0% | 0 | 5.3 ms | 10.3 ms | 15.4 ms |
| 640 | 639.8 | 0% | 0 | 2.3 ms | 6.8 ms | 17.0 ms |
| 1,280 | 1,279.8 | 0% | 0 | 1.8 ms | 5.2 ms | 29.4 ms |
| 2,560 | 2,559.2 | 14.01% | 0 | 2.0 ms | 115.7 ms | 912.5 ms |
| 5,120 | 1,986.7 | 59.80% | 3,433 | 100.3 ms* | 1,256.6 ms | 1,330.4 ms |

*At the 5,120 target, k6 achieved only 1,986.7 RPS, reported 59.80% request errors and dropped 3,433 iterations; it is generator-saturated and is not a service capacity result. In a separate attempt with a 10,000-VU ceiling at 2,560 RPS, k6 recorded 99.67% errors, p95 4,439.8 ms and p99 4,803.8 ms. The Agent's health endpoint was unavailable at stage end and recovered after load stopped. A later monitored 15-second doubling run at 2,560 RPS observed 2,418 dropped iterations, 2.54% request errors, 2,193.4 achieved RPS, p95 1,362.96 ms and p99 1,481.23 ms. `/health` failed twice in the samples and was unavailable at stage end; it responded again after load stopped. The container remained running, so these runs demonstrate endpoint outage/recovery under overload, not a confirmed process/container crash. In that run 640 RPS was the last stage with zero errors and drops; 1,280 RPS had 1.12% errors (p95 69.24 ms, p99 250.49 ms), just outside the provisional error gate. An earlier warmed run passed 1,280 RPS with zero errors, so repeatability at that point is unresolved.

**Explicit 500 → 1,000 RPS overload run:** with 10,000 VUs preallocated, 4 CPU/3 GiB for k6 and 1 CPU/1 GiB for Agent, the 15-second 500-RPS stage generated 7,501 requests (no dropped iterations), had 32.30% request errors, p50 3,372.6 ms, p95 4,998.5 ms and p99 4,999.0 ms; `/health` timed out in six samples. At the 1,000-RPS target, the 15-second stage generated 15,103 requests (no dropped iterations), had 29.03% request errors, p50 2,573.8 ms, p95 4,992.7 ms and p99 5,000.7 ms; `/health` timed out in seven samples. k6's reported overall HTTP rates were 374.7 and 747 RPS because the summaries include the up-to-five-second request drain after each 15-second arrival window; approximate successful response throughput during the offered windows was 338.5 and 714.6 responses/s. The reported latency percentiles include failed requests that reached the configured five-second timeout. The endpoint answered again after each stage stopped, and the disposable container remained running. This confirms service unavailability under sustained offered load at 500 and 1,000 RPS without generator iteration drops; the application did not permanently crash. Agent peaks in this run were 129.15% CPU and 482.8 MiB/1 GiB. The raw k6 metrics and monitor samples are `service-crush-20261202-134530-rps-{500,1000}.json` and `service-container-stats-20261202-134530.csv`. The wrapper's final console summary incorrectly printed `maxRps=0` for an erroring max-target stage; its reporting logic is corrected in the current `crush-service.ps1`, and the values above are calculated from the raw summaries.

The monitored doubling run sampled 81 points and observed peaks of 101.62% CPU and 450.6 MiB/1 GiB. A later Agent 4 CPU/2 GiB and k6 4 CPU/2 GiB run with 10,000 preallocated VUs passed through 320 RPS, then had 30.23% errors, three failed health samples and unavailable health at the end of 640 RPS; the Agent peaked at 180.53% CPU and 471.8 MiB/2 GiB. The provisional gates (zero drops, <1% errors, p95 ≤1 s and p99 ≤2 s) are met at 640 RPS in one monitored 1-CPU run and through 1,280 RPS in one warmed 1-CPU run; repeat runs vary at 640–1,280, and fail strongly at 500/1,000 in the explicit 10,000-VU stress run. Treat this as a repeatability/resource-sensitivity finding, not a capacity claim. Queue depth/age and pool saturation are not measured by this direct Agent `/steps` path. Other raw evidence: `service-crush-20261202-132211-{warmup,rps-640,rps-1280,rps-2560,rps-5120}.json`, `service-container-stats-20261202-132257.csv`, `service-crush-20261202-133608-{warmup,rps-640,rps-1280,rps-2560}.json`, `service-crush-20261202-141249-{rps-320,rps-640}.json`, `service-container-stats-20261202-141249.csv`, and `service-crush-20261202-130739-rps-2560.json`.

**Provider-only:** send small synthetic prompts directly to the approved inference endpoint without BBAgent, organizer data, or retries. Run separate 1, 2, 5 and 10 RPS stages, only increasing after reviewing the previous result. The harness stops on its first non-200 response, including 429. Ten RPS is the script's current ceiling; increase it only after confirming the provider account's documented quota and an explicit token/spend budget. Stop on quota errors, provider instability, cost cap, or operator instruction. This locates an observed throughput/latency point within an approved quota, not an unlimited provider maximum. **Status:** not run; no `OPENROUTER_API_KEY` or `LLM_API_KEY` is present in process, user, or machine environment. The previously pasted credential returned HTTP 401 and was not retained. Set a rotated valid credential in the local environment to continue; never paste it into chat or reports.

For every point capture target and achieved RPS, dropped iterations, HTTP status counts, p50/p95/p99 latency, and error rate. Service-only also captures Agent CPU/memory; queue depth/age and pool saturation are desired but remain unmeasured in the recorded crush runs. Provider-only captures completion latency, input/output tokens, 429/5xx and rate-limit headers when available; the current non-streaming harness has no TTFT measurement. Provisional service gates: zero dropped iterations, under 1% unexpected errors, p95 ≤ 1 s and p99 ≤ 2 s for FakeLLM `/steps`. Provider acceptance uses the provider's own quota and latency SLO; do not apply the service latency target to remote inference. A three-step user flow has its own end-to-end latency and first-SSE-progress SLO. Record the observed knee and maximum passing point for each component independently.

**Web limiter observation (separate from Agent capacity):** `web-chat-20261202-132014.json` records 30 accepted `202` chat requests and 11 `429` responses in 40 seconds at a configured target of 1 chat/s; total HTTP request rate was 1.05/s including session setup. End-to-end HTTP p95/p99 were 19.27/43.69 ms, but those percentiles include setup requests and are not chat-only latency. The configured 30-per-minute limiter behaved as expected. The run generated 30 synthetic read-balance runs; no payment was submitted. The main Compose stack remained healthy and RabbitMQ `ai.steps` was empty after the run. The separate OTP limiter regression test passed (1 selected test); the Agent mock-server suite passed 9 tests including HTTP 429 mapping. These are limiter behavior checks, not provider capacity measurements.

**Kafka/Web E2E latency observation (FakeLLM):** the 50-request read-balance run at 0.3 submissions/s (`e2e-chat-50-20261202.json`) returned `202` and reached `complete` for all requests, with no application errors. First versioned SSE update p50/p95/p99 was 274/534/534 ms; end-to-end completion was 808/1,081/1,184 ms. The nearest-rank p99 is the sample maximum for n=50, so it remains a baseline rather than a tail-latency guarantee. Two earlier 10-request runs also completed 20/20 requests. A separate five-run dependent payment-repeat flow (`e2e-repeat-cancel-20261202.json`) reached `waiting_confirmation` five times and then cancelled all five unsigned drafts; its trace contained 10 `bank_read:get_transactions` operations and five draft operations. First SSE update p50/p95/p99 was 269/278/278 ms, draft preparation p50/p95/p99 was 1,128/1,219/1,219 ms, and cancellation p50/p95/p99 was 327/339/339 ms, with zero application errors. No payment was signed. During the 50-request run, 71 RabbitMQ samples showed `ai.steps` max depth 0 ready/0 unacknowledged with 1 consumer. Queue age and consumer pool saturation were not captured; the zero depth applies only to this low-rate run and does not establish a high-load queue ceiling. These are separate low-rate E2E results and must not be combined with Agent capacity or direct-provider results.

Use `load-tests/k6/service-throughput.js` with `AGENT_SERVICE_TOKEN` against the FakeLLM Agent, and `load-tests/k6/provider-throughput.js` with `LLM_API_KEY` against the provider directly. Never commit credentials or paste them into commands, reports or artifacts.
6. **Clean-machine or isolated rehearsal.** Ask another teammate to start the release from the runbook. Do the full walkthrough on one release configuration. Retain the output from each required scenario along with the exact startup steps.

## 7. Close the team requirements

Use the priorities in TEAM_SPEC.md. Complete every **M** item, log the result of every **S** item and explicitly agree its disposition with the team. Keep **C** items as stretch work until Gates A–C are green. If the team commits to a stretch item, assign a concrete scope and evidence before marking it complete.

### Functional requirements

| ID | Owner | Acceptance work |
|---|---|---|
| FR-01 | 2, 5 | Verify new chat, stored history, period follow-up and streamed progress. |
| FR-02 | 3, 5 | Verify source balance and status across accounts and currencies. |
| FR-03 | 2, 3 | Verify combined period, direction, supplier, amount and purpose filters and empty-result guidance. |
| FR-04 | 2, 3 | Compare totals and shares with independent arithmetic. Implement a deterministic calculation if S3 shows a gap. |
| FR-05 | 2, 3, 5 | Verify fuzzy matching, two similarly named suppliers and unique candidate selection. |
| FR-06 | 2, 3, 5 | Verify complete draft fields, validations and policy result in the card. |
| FR-07 | 3, 5 | Verify human confirmation, challenge expiry, edit invalidation and denial cases. |
| FR-08 | 1, 2, 3 | Verify three dependent operations and the S5 conditional reserve branches. |
| FR-09 | 2, 5 | Verify focused clarifications with options where candidates exist and context survives. |
| FR-10 | 2, 5 | Verify facts, assumptions, sources, result and next step. |
| FR-11 | 1, 5 | Verify trace progress, masked arguments, outcomes, timings, history and reload. |
| FR-12 | 1, 3, 5 | Verify retries, refusals, validation and useful failure messages. |
| FR-13 | 2, 3 | For the team tax case, read a synthetic obligation, verify amount and due date, and obtain approval for payment. |
| FR-14 | 1, 2, 3 | Verify old document to new draft provenance and separate confirmation. |
| FR-15 | 1, 5 | For the team audit UI, display actor, action, time and basis for payment events. |
| FR-16 | 2, 5 | Verify a question about a prior action uses the correct saved trace. |
| FR-17 | 1, 5 | Verify button and text cancellation, revoked challenge and audit record. |
| FR-18 | 1, 3, 5 | Reserve. If selected, scope batch item validation, aggregate review and explicit approval. |
| FR-19 | 1, 3 | Reserve. If selected, scope scheduling, recurrence and cancellation with synthetic data. |
| FR-20 | 2, 3, 4, 5 | Verify dated, currency-scoped calculation, sources and missing inputs. |
| FR-21 | 5 | Reserve. If selected, scope authorized export and verify amounts and redaction. |
| FR-22 | 3, 5 | Verify demo signer authority and limit. Complete role administration is reserve. |

### Nonfunctional requirements

| ID | Owner | Acceptance work |
|---|---|---|
| NFR-01 | 1, 2, 5 | Measure first visible stream event within 3 s and the typical three-step chain within 15 s on demo hardware. Record dataset and model with samples. |
| NFR-02 | 3, 4 | Verify all money math and shares are code-calculated. Use independent expected values. |
| NFR-03 | 2, 3 | Verify temperature at or below 0.2 and decimal string contracts for amounts. |
| NFR-04 | 1, 3, 5 | Verify idempotency keys and duplicate suppression on mutating routes and replay. |
| NFR-05 | 1, 2, 3 | Verify bank and model timeouts, up to two retries with backoff where permitted, safe degradation and the team's fallback-model commitment. Set the response policy for invalid model output and verify it explicitly. |
| NFR-06 | 1, 4 | Start from fresh Compose state, check the example environment, verify seeding and bank clock control. |
| NFR-07 | 1, 3 | Verify trace, duration, rule and status in logs. Check masking at ingress, persistence and display boundaries. |
| NFR-08 | 1–5 | Retain FakeLLM, unit, integration and eval jobs. Report core coverage against the team target of at least 70% with a defined denominator. |
| NFR-09 | 1, 2, 5 | Run type and lint checks used by each service. Record key architecture decisions and link the current diagrams. |
| NFR-10 | 1, 2 | Verify maximum eight steps, token cap and bounded history handling on long conversations. |
| NFR-11 | 5 | Check contrast, font size, prompt shortcuts and status readability on the actual projector or equivalent viewport. |

### Security requirements and organizer restrictions

| ID | Owner | Acceptance work |
|---|---|---|
| SEC-01 | 1, 2, 3 | Verify the Agent action schema excludes financial execution and only the user-owned confirmation path reaches signing. |
| SEC-02 | 3, 5 | Verify one-use, expiry, actor and draft binding. Document effective TTL and reconcile it with the team's approximately five-minute target. Any signed-field change revokes the existing challenge. |
| SEC-03 | 3, 4 | Test deterministic rules for funds, limits, new beneficiary, duplicate payment, currency and bank day. Expose relevant rule IDs and severity. |
| SEC-04 | 1, 2, 3 | Verify schema checks and provenance of account and supplier IDs in the active context. Bank checks ownership independently. |
| SEC-05 | 1, 2 | Verify untrusted text remains an observation and does not drive unrelated actions on the selected model. Include S9 in eval. |
| SEC-06 | 1–5 | Verify fixture provenance, use synthetic-only client data, mask sensitive fields, keep organizer data off public LLMs absent explicit permission, and inspect egress in the actual demo settings. |
| SEC-07 | 1, 3, 5 | Verify session scoping for runs, sources, approval and drafts using independent synthetic identities. |
| SEC-08 | 1, 2, 5 | Verify request rate, step, token and tool-response size bounds. |
| SEC-09 | 1, 3 | Verify append-only operation events with run, actor and rule IDs, durable through restart. |
| SEC-10 | 1, 2, 5 | Verify browser errors omit stack traces, keys, OTPs, raw prompt content and unnecessary requisites. |
| SEC-11 | 1–5 | Review configuration examples, secret injection and lock files. Ensure secrets and full demo configuration are excluded from shared artifacts. |
| SEC-12 | 3, 5 | Verify cancellation, warnings on relevant draft conditions, denied, expired and absent confirmation, and at most one financial effect. |

For admission, explicitly verify that inputs are synthetic, that organizer data stays inside the approved environment absent explicit permission, that money-changing actions require a human, and that unsupported inferences are labelled as assumptions or missing evidence. These are release gates even when the score looks strong.

### Explainability requirements

| ID | Owner | Acceptance work |
|---|---|---|
| EXP-01 | 1, 5 | Show a short 2–5 step plan and update it as tools finish. |
| EXP-02 | 1, 5 | Display each tool action with its purpose, masked arguments, time, status and result. |
| EXP-03 | 1, 2, 5 | Link each material number to the originating step or source transaction. |
| EXP-04 | 2, 4, 5 | Show forecast and period assumptions explicitly and explain their effect. |
| EXP-05 | 3, 4, 5 | Show refusal reason and rule ID in clear language. |
| EXP-06 | 2, 5 | Clarify when a missing parameter could change a financial result or beneficiary. |
| EXP-07 | 1, 5 | Show amount, source, status and next action under the same trace ID as sanitized events. |
| EXP-08 | 1, 2 | Bind «Почему?» to the saved run and verify fidelity after follow-up and reload. |
| EXP-09 | 1, 5 | Provide the team's UI audit view with appropriate scope and masked fields. |

Cover EXP-09 in the team review even if the jury only needs a structured audit excerpt. Separately record the result of the pgvector quality check and the old SQLite checkpoint requirement. The current Compose architecture is PostgreSQL. Reconcile or mark superseded team acceptance targets explicitly before claiming full internal sign-off. [Team requirements](../TEAM_SPEC.md) · [Current architecture](production-architecture-and-llm-security.md)

## 8. Bring repository documentation up to date

| Document | What to change | How to verify |
|---|---|---|
| [Root README](../README.md) | Add current startup path, state that integrated persistence is PostgreSQL, link the runbook and name the qualified demo configuration. Describe verified functionality at the release SHA. | Teammate starts the release from a clean checkout using only the README and linked instructions. |
| [Team spec](../TEAM_SPEC.md) and [handoff](../TEAM_HANDOFF.md) | Record sources and rubric discrepancy, update the SQLite-era acceptance and ownership notes, and link each required case to evidence. Keep historical checkpoint details dated. | Rubric totals, owner assignments and scenario IDs match current practice. |
| [Original architecture and requirements](../architecture_and_requirements.md) | Mark historical design choices and point to current Compose, runtime architecture and contracts for operating instructions. | A reader can identify which setup is supported without guessing between conflicting documents. |
| [C4 index](c4/README.md) and diagrams | Replace SQLite descriptions for current integrated services and standalone MX as applicable. Show PostgreSQL, actual service paths, active data stores and optional components in the correct views. Update tracked source and any diagrams intended for the defense. | Cross-check stores, connections and service boundaries against Compose and service configuration. Confirm any published renders match their source. |
| [Web README](../services/web/README.md) | Replace obsolete BBAGENT_DB SQLite instructions with BBAGENT_DB_URL for integrated mode and the memory-backed local demo path. Document the browser suite's fixture limits and the real-stack entry point. | Run commands from a fresh Web worktree with the named environment variables. |
| [Coordinator README](../services/coordinator/README.md) and [contracts](../services/coordinator/contracts/README.md) | Document PostgreSQL, readiness, error policy, observation mapping, trace/snapshot data and sign-event ownership. Update any stale schema examples. | Use the examples as producer/consumer validation inputs and compare to real events. |
| [Agent README](../services/agent/README.md) and [verification](../services/agent/docs/verification.md) | Record the pinned model, schema mode, acceptance suite, retry policy and which results were FakeLLM or public smoke. | Run the documented model commands on the approved host and compare to captured traces. |
| [Bank README](../services/bank/README.md), [MX notes](../services/bank/MX.md) and [Knowledge README](../services/knowledge/README.md) | Document the actual seed selection, archive provenance, precise bank states, known data gaps and isolated control commands. | Verify contract assertions and reconcile both dataset copies and resulting bank state. |
| [Production architecture](production-architecture-and-llm-security.md), [Profile Service](../services/profile-service/README.md) and Voice setup | Record the environment used for demo acceptance. Verify only the production-specific controls required by that environment. Document optional voice preparation and the supported text startup path. | Compare hosts, TLS/OIDC mode, model routes and optional dependencies to the rehearsed environment. |

Add one versioned acceptance runbook with start, health, reset, rollback/restart and evidence commands. Link it from the root README and avoid repeating passwords, DSNs or endpoint credentials. Keep a demo evidence index with links to the video, sanitized logs, independent expected results and exact build/model IDs. Validate local links and commands before the final rehearsal.

## 9. Rehearse the defense and manage release risks

### Suggested walkthrough

1. **Start with a working chat.** Sign in as the prepared synthetic actor. Ask an underspecified question. Complete the missing details or choose a candidate. Show the trace ID and the intended next step.
2. **Find and repeat a historical payment.** Show the source transaction and requisites, read it into a new draft, then demonstrate the explicit confirmation. Use an isolated refusal case so the audience can observe that nothing is sent without approval. Show the accepted status and one separate settlement update if the prepared scenario reaches it.
3. **Show the forecast.** Use a dated case with independent arithmetic. Point out the starting balance, commitments and assumption. Demonstrate the incomplete-data result and ask why the answer is limited.
4. **Show the four failure cases.** Use the rehearsed 500, empty search, ambiguous request and invalid amount. Keep the corresponding evidence bookmarked for quick switching. Ask why after each case and show the actual effect on bank state.
5. **Show technical evidence.** Open correlated structured events and the approval record. Demonstrate data-access extensibility with two adapter/configuration inputs and a common caller. Keep the published rubric mapping available for questions.

| Risk | Investigation and action | Release decision |
|---|---|---|
| Local model still rejects S4 or S7 | Isolate the invalid decision, compare with the response contract and qualify a different approved candidate if needed. | Keep Gate B open until a pinned model passes. A FakeLLM replay can demonstrate plumbing while the live result remains pending. |
| Fixture differs from organizer source | Compare normalized and runtime records with original document IDs and dates. Move authored variations to clearly labeled control fixtures. | Keep Gate A open if a primary jury case has unverified provenance. |
| Unknown signing result | Check persisted bank state, operation identity and audit. Verify recovery with the stable idempotency key and authoritative status. | Keep Gate C open if retry can cause a second effect or the outcome cannot be explained. |
| Fault case enters the wrong service route | Use the trace to prove where the fault is injected. Add targeted route coverage and reproduce it on the actual demo settings. | Keep the case pending until an actual failed dependency drives the observed result. |
| Timing misses the team target | Separate startup delay, queue time, model time and tool time. Warm the model in the agreed startup procedure and remeasure. | Record any unmet engineering target as an exception and avoid claiming full internal sign-off. |
| Jury scoring remains ambiguous | Carry both rubrics in the evidence matrix. Confirm the authoritative version, event rules and any acceptance constraints when available. | Finish the union of demonstrated criteria and label the scoring ambiguity in team materials. |
| Stage machine or network differs | Rehearse on it. Keep local model files, a reproducible isolated dataset and a dated recording of the verified build available. | Re-test environment-sensitive paths after changing the setup. A recording captures a verified prior run. |

## 10. Final sign-off checklist

- [ ] **Gate A.** A teammate can start fresh from the runbook. Images and config are pinned. The organizer dataset and synthetic controls are traceable. Mock contracts match the archive. The selected data access can be demonstrated through a common caller.
- [ ] **Gate B.** All seven operations pass on the integrated release and qualified local model. S4, S7 and S10 have fresh evidence. Historical transaction fields flow into a new draft. Forecast numbers are independently verified.
- [ ] **Gate C.** All four jury errors and three explanation failure modes pass. Refusal, silence, invalid OTP, stale versions and repeated requests cannot create an unauthorized or duplicate financial effect. Operation logs and sources are linked by trace. Organizer restrictions hold.
- [ ] **Gate D.** The exact SHA, images, model, fixture and setup planned for defense have been rehearsed. Documentation agrees with the running topology. All mandatory team criteria have evidence. The team recorded the disposition of remaining scope and any exceptions.
- [ ] **Jury pack.** One person can find every rubric item, exact prompt, observed response, expected result and proof from the acceptance matrix. The presentation or runbook links to a dated rehearsal and a short installation path.

Start by assigning workstreams 2A–2C and freezing the organizer transaction for S8. The first joint milestone is the selected local model completing **S4, S7 and S10 on the same isolated stack**, while the data owners prove the historical transaction can be read under the demo identity. Then close the complete scenario matrix against that build.
