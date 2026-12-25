"""Numbers for dashboards and alerts, taken from the same events as traces.

Labels only hold values from short fixed lists. A user name or run id as a label would
create a new time series for each one and slowly overload Prometheus.
"""

from typing import Any

from prometheus_client import Counter, Gauge, Histogram

_SECONDS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40, 90)

TURNS = Counter("askkdb_turns_total", "Turns of a run, by how they ended", ["outcome"])
TURN_SECONDS = Histogram("askkdb_turn_seconds", "Time for one turn", buckets=_SECONDS)
LLM_CALLS = Counter("askkdb_llm_calls_total", "Model calls that got a reply", ["model"])
LLM_TOKENS = Counter("askkdb_llm_tokens_total", "Tokens used", ["model"])
LLM_SECONDS = Histogram("askkdb_llm_seconds", "Model latency", ["model"], buckets=_SECONDS)
LLM_PROBLEMS = Counter(
    "askkdb_llm_problems_total", "Retries and providers given up on", ["model", "kind"]
)
SQL_SENT_BACK = Counter("askkdb_sql_sent_back_total", "SQL the model had to correct")
LIMITED = Counter("askkdb_user_limited_total", "Requests refused by the limit per user")
JOBS = Counter("askkdb_workflow_jobs_total", "Scheduled jobs finished", ["status"])
JOBS_WAITING = Gauge("askkdb_workflow_jobs_waiting", "Jobs that are due and not started")
OLDEST_JOB = Gauge("askkdb_workflow_oldest_job_seconds", "Age of the oldest such job")
WORKER_SEEN = Gauge("askkdb_worker_last_loop_timestamp", "When the worker last went round")


def observe_turn(events: list[dict[str, Any]], seconds: float, error: str | None) -> None:
    status = next((e["status"] for e in reversed(events) if e.get("status")), "waiting")
    TURNS.labels(error or status).inc()
    TURN_SECONDS.observe(seconds)
    for event in events:
        if event["step"] == "llm_call":
            LLM_CALLS.labels(event["model"]).inc()
            LLM_TOKENS.labels(event["model"]).inc(event["tokens"])
            LLM_SECONDS.labels(event["model"]).observe(event["ms"] / 1000)
        elif event["step"] in ("llm_retry", "provider_gave_up"):
            LLM_PROBLEMS.labels(event["model"], event["error"]).inc()
        elif event.get("sent_back"):
            SQL_SENT_BACK.inc()
