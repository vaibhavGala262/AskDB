"""Ask questions from many users at once and report how long the answers took.

Run it against the demo model, so that it measures this application and spends no tokens:

    ASKKDB_LLM_PROVIDER=demo ASKKDB_DEMO_LATENCY_S=0.5 ASKKDB_USER_RPM=100000 \\
        docker compose --profile app up -d --wait
    ASKKDB_LOAD_KEY=askk_... uv run python scripts/load_test.py --users 20 --seconds 20
"""

import argparse
import os
import statistics
import threading
import time
from collections import Counter

import httpx

QUESTIONS = ["How many customers do we have?", "What was our revenue last month?"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8010")
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args()
    headers = {"Authorization": f"Bearer {os.environ['ASKKDB_LOAD_KEY']}"}
    times: list[float] = []
    results: Counter[str] = Counter()
    # One client for everybody. Building one per user costs more than the requests do.
    client = httpx.Client(
        base_url=args.url,
        headers=headers,
        timeout=60,
        limits=httpx.Limits(max_connections=args.users),
    )
    client.get("/healthz")
    stop_at = time.monotonic() + args.seconds

    def user(number: int) -> None:
        while time.monotonic() < stop_at:
            started = time.monotonic()
            try:
                body = {"question": QUESTIONS[number % len(QUESTIONS)]}
                reply = client.post("/v1/questions", json=body)
                good = reply.status_code == 200 and reply.json()["status"] == "answered"
                results["answered" if good else f"HTTP {reply.status_code}"] += 1
            except httpx.HTTPError as exc:
                results[type(exc).__name__] += 1
            times.append(time.monotonic() - started)

    threads = [threading.Thread(target=user, args=(n,)) for n in range(args.users)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    p95 = statistics.quantiles(times, n=20)[-1]
    print(
        f"{args.users} users: {len(times) / args.seconds:.1f} requests/s, "
        f"half under {statistics.median(times):.2f}s, 95% under {p95:.2f}s, {dict(results)}"
    )


if __name__ == "__main__":
    main()
