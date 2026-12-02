# BBAgent implementation evidence · 2 December 2026

The earlier acceptance runs described in this section used an isolated Compose project with PostgreSQL, Kafka, RabbitMQ, Keycloak, Web BFF, Coordinator and worker, Bank, Knowledge and the modified Agent. The working tree extended commit 01c1434. Previously built service images were used with the changed files mounted and the Agent rebuilt. The text stack started without Whisper. This historical record is retained for traceability; the current component and FakeLLM evidence is below.

Live inference used Qwen3.5-2B Q4_K_M under llama.cpp b12904 at temperature 0 with JSON Schema output. The GGUF SHA-256 was aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223. The Agent's known-operation routing and explanations use bank data in code. The live model produced the balance answer. Free-form interpretation beyond the verified prompts remains a separate qualification check. These results qualify the recorded scenarios in this configuration.

## Organizer fixture through the integrated stack

| Check | Observed result | Trace |
|---|---|---|
| Balance | 24,950.00 BYN shown with its source | b9c08e41-a169-4598-858c-284c734ab862 |
| Transaction search | Found the original rent payment and returned document 20095252 as evidence | eebef51f-90da-404c-b15f-e0e1a78192cf |
| No matching transactions | The November 2020 search returned an empty result and a next step | fb552ad4-a872-41e1-888a-de342565cb1d |
| Repeat payment | A search and separate detail read produced a 700.00 BYN draft with the original purpose and document 20095252 cited | 7990d201-125a-439d-b455-ddfe17a25a25 |
| Cancellation | Bank cancelled the same unsigned draft | 7990d201-125a-439d-b455-ddfe17a25a25 |
| Negative amount | Asked for a valid amount with no draft | d51362e1-d0bf-4d1f-a149-aa4c1afe8e14 |
| Missing payment details | Requested amount and beneficiary with no draft | e77e8e9a-460d-4616-b219-d9d8560b2206 |
| Ambiguous beneficiary | Displayed two bank-sourced candidates with no draft | 8c08ef4e-42d5-4c51-8051-5a4d772d5c65 |
| Explain ambiguity | Explained that the bank returned multiple candidates | 06dfcdce-07b0-464a-95a5-96a763f84791 |
| Friday forecast | Calculated 24,950.00 BYN for 27 November 2026 using the fixture's 24 November bank date, with provenance | ed2ff307-f886-4c0a-a115-d6e37dfd4cb5 |

The archive is loaded before running these checks. The S4 and S7 control fixtures clear transactions for the test account, so run those in separate fixture resets. [Smoke runner and setup](../services/web/README.md#сквозная-проверка-текстового-стенда)

## Payment and failure controls

| Check | Observed result | Trace |
|---|---|---|
| Submit a 1,500 BYN draft and replay confirmation | BFF requested an OTP for the draft version. Valid confirmation and replay both returned «Принят банком». | a879c46a-98a8-4f6d-9a16-5147c211dc8a |
| Insufficient funds | Bank refused the 1,500.00 BYN request with 800.00 BYN available, stated a 700.00 BYN deficit and POL-003, and returned no draft. | d75eb640-f540-4a0b-8fdd-f772a82543d6 |
| Explain denial | The follow-up retained POL-003 and the two control amounts. | 57effc54-4e6a-4293-80ba-554634080077 |
| Bank 500 | The simulated 500 was triggered on the actual Balance command and the chat gave a retry option. | 454f5ab4-034d-4578-9430-bbbc0cefb7c0 |
| Explain bank 500 | The response identified the unavailable bank and the attempted account and balance read. | c0a730e4-a9cf-4799-b197-7b357cd1e56f |

Component verification passed 258 Agent tests, 50 Bank tests, 28 Coordinator tests, 20 Knowledge tests and 16 Web BFF tests (1 integrated test skipped without the real stack). The Bank suite also checked source-document integrity and a second seed with a changed amount through the same consumer contract. PostgreSQL-backed service checks used a separate disposable database. Compose configuration and the Web build passed. The Playwright demo/fixture suite passed all 10 scenarios in Chromium.

The isolated Compose FakeLLM acceptance passed all 11 cases, including S1, S2, S3, S6, S7, S8 repeat with signing, S9 and S13. `release_acceptance.py` recorded p50 2,158 ms and p95 8,626 ms for the case set on the local Windows host, with the expected bank state and source IDs. S4 signing remains covered by the Bank/Coordinator/BFF component suites. These results qualify the FakeLLM contour; the exact defense GGUF and Gate D rehearsal remain separate gates.

The current requirement ledger is in the [evidence index](evidence-index.md). Re-run the [acceptance runbook](acceptance-runbook.md) on the exact defense commit before publishing a release result.

Full release sign-off still requires the exact defense build on the defense machine, the remaining internal scenario variants, all post-scenario explanations and measured latency on that build. Use the plan's checklist for those gates. [Technical completion and acceptance plan](technical-completion-and-acceptance-plan.md)
