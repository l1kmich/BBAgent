"""Low-rate, read-only Kafka/BFF E2E latency probe for a synthetic actor."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
from collections import Counter
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

TERMINAL = {"complete", "failed", "waiting_confirmation", "clarify", "cancelled"}


def percentile(samples: list[float], value: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(value * len(ordered)) - 1)]


def sse_first_update(client: httpx.Client, run_id: str, timeout: float) -> dict | None:
    with client.stream("GET", f"/runs/{run_id}/events?after=0", timeout=timeout) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line.startswith("data:"):
                event = json.loads(line.removeprefix("data:").strip())
                if int(event.get("version", 0)) > 0:
                    return event
    return None


def wait_terminal(client: httpx.Client, run_id: str, deadline: float) -> dict:
    while monotonic() < deadline:
        response = client.get(f"/runs/{run_id}")
        response.raise_for_status()
        run = response.json()
        if run.get("status") in TERMINAL:
            return run
        sleep(0.1)
    raise TimeoutError("Run did not reach a terminal state before timeout")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=10)
    parser.add_argument("--rps", type=float, default=0.2, help="Must stay below the shared chat limiter")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--scenario", choices=("read_balance", "repeat_payment_cancel"), default="read_balance")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    origin = urlsplit(args.url)
    if (origin.scheme not in {"http", "https"} or origin.hostname not in {"localhost", "127.0.0.1", "::1"}
            or origin.username or origin.password or origin.path not in {"", "/"} or origin.query or origin.fragment):
        parser.error("--url must be the origin of a loopback BFF")
    if not 1 <= args.requests <= 50:
        parser.error("--requests must be from 1 to 50 to keep this probe bounded")
    if args.scenario == "repeat_payment_cancel" and args.requests > 10:
        parser.error("repeat_payment_cancel is capped at 10 synthetic draft-and-cancel cycles")
    if not 0 < args.rps <= 0.4:
        parser.error("--rps must be at most 0.4 to stay below the 30/minute chat limiter")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    secret = os.getenv("BBAGENT_GATEWAY_SECRET") or os.getenv("WEB_GATEWAY_SECRET")
    if not secret:
        parser.error("Set the local BBAGENT_GATEWAY_SECRET or WEB_GATEWAY_SECRET environment variable")

    actor = os.getenv("TEST_ACTOR_ID", "30700047")
    client_id = os.getenv("TEST_CLIENT_ID", "2000000020")
    event_latencies: list[float] = []
    completion_latencies: list[float] = []
    statuses: Counter[str] = Counter()
    run_states: Counter[str] = Counter()
    trace_operations: Counter[str] = Counter()
    cleanup_states: Counter[str] = Counter()
    submission_times: list[float] = []
    cleanup_latencies: list[float] = []
    cleanups = 0
    errors = 0

    with httpx.Client(base_url=args.url, timeout=args.timeout, trust_env=False) as client:
        ready = client.get("/health/ready")
        ready.raise_for_status()
        if ready.json().get("mode") != "kafka":
            parser.error("The E2E probe requires the running Kafka-mode Web service")
        session = client.get("/session", headers={
            "X-Gateway-Secret": secret,
            "X-Actor-Id": actor,
            "X-Client-Id": client_id,
            "X-Can-Sign": "false",
        })
        session.raise_for_status()
        csrf = session.json()["csrf"]

        test_started = monotonic()
        next_arrival = test_started
        for _ in range(args.requests):
            delay = next_arrival - monotonic()
            if delay > 0:
                sleep(delay)
            request_started = monotonic()
            submission_times.append(request_started)
            message = "Повтори последний платёж за аренду" if args.scenario == "repeat_payment_cancel" else "Сколько денег на моём счёте?"
            response = client.post("/chat", headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"e2e-load-{uuid4()}",
            }, json={"message": message})
            statuses[str(response.status_code)] += 1
            if response.status_code == 429:
                next_arrival += 1 / args.rps
                continue
            if response.status_code != 202:
                errors += 1
                next_arrival += 1 / args.rps
                continue

            run_id = response.json()["run_id"]
            try:
                event = sse_first_update(client, run_id, args.timeout)
                if event is None:
                    raise TimeoutError("No versioned SSE update received")
                event_latencies.append((monotonic() - request_started) * 1000)
                run = wait_terminal(client, run_id, monotonic() + args.timeout)
                completion_latencies.append((monotonic() - request_started) * 1000)
                final_status = str(run.get("status", "unknown"))
                run_states[final_status] += 1
                run_trace = run.get("trace") or []
                trace_operations.update(str(step.get("operation", "unknown")) for step in run_trace)
                expected_status = "complete" if args.scenario == "read_balance" else "waiting_confirmation"
                if final_status != expected_status:
                    errors += 1
                if args.scenario == "repeat_payment_cancel" and sum(
                        step.get("operation") == "bank_read:get_transactions" for step in run_trace) < 2:
                    errors += 1
                if args.scenario == "repeat_payment_cancel" and run.get("payment"):
                    payment = run["payment"]
                    if payment.get("signed_at"):
                        raise RuntimeError("Refusing to touch a signed payment")
                    cleanup_started = monotonic()
                    cancelled = client.post(
                        f"/payments/{payment['id']}/cancel",
                        headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"e2e-cancel-{uuid4()}"},
                        json={"version": payment["version"]},
                    )
                    cancelled.raise_for_status()
                    cleanup = wait_terminal(client, run_id, monotonic() + args.timeout)
                    cleanup_latencies.append((monotonic() - cleanup_started) * 1000)
                    cleanup_states[str(cleanup.get("status", "unknown"))] += 1
                    if cleanup.get("status") == "cancelled":
                        cleanups += 1
                    else:
                        errors += 1
            except Exception:
                errors += 1
            next_arrival += 1 / args.rps

        elapsed = monotonic() - test_started

    summary = {
        "mode": "kafka",
        "llm_provider": "fake",
        "prompt_class": "repeat_historical_payment_then_cancel" if args.scenario == "repeat_payment_cancel" else "synthetic_read_balance",
        "offered_rps": args.rps,
        "elapsed_seconds": round(elapsed, 3),
        "chat_submission_rps": round((len(submission_times) - 1) / (submission_times[-1] - submission_times[0]), 3)
        if len(submission_times) > 1 and submission_times[-1] > submission_times[0] else None,
        "requests": args.requests,
        "http_status_counts": dict(statuses),
        "terminal_run_states": dict(run_states),
        "trace_operation_counts": dict(trace_operations),
        "draft_cleanup_states": dict(cleanup_states),
        "unsigned_draft_cancellations": cleanups,
        "application_errors": errors,
        "first_sse_update_ms": {
            "count": len(event_latencies),
            "p50": percentile(event_latencies, 0.50),
            "p95": percentile(event_latencies, 0.95),
            "p99": percentile(event_latencies, 0.99),
        },
        "end_to_end_completion_ms": {
            "count": len(completion_latencies),
            "p50": percentile(completion_latencies, 0.50),
            "p95": percentile(completion_latencies, 0.95),
            "p99": percentile(completion_latencies, 0.99),
            "mean": round(statistics.mean(completion_latencies), 3) if completion_latencies else None,
        },
        "draft_cancel_cleanup_ms": {
            "count": len(cleanup_latencies),
            "p50": percentile(cleanup_latencies, 0.50),
            "p95": percentile(cleanup_latencies, 0.95),
            "p99": percentile(cleanup_latencies, 0.99),
        },
    }
    output = os.path.abspath(args.output)
    with open(output, "w", encoding="utf-8") as file:
        json.dump(summary, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
