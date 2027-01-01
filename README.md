# AskkDb

Ask a PostgreSQL database questions in plain English. An AI agent writes the SQL, and ordinary code
decides whether it may run.

> **The model proposes, the application authorises, PostgreSQL enforces.**

![AskkDb in use: it asks what "best" means, understands a follow-up, turns down a request to drop a table, and waits for a second person to approve a delete](docs/demo.gif)

```text
> askkdb ask "Who were our best 2 customers last month?"
What should decide which customers come first?
  1. Net revenue, after refunds
  2. Gross sales, before refunds
  3. Number of completed orders
  4. Monthly recurring revenue from active subscriptions
> 1
- Net revenue: Value of completed orders minus their refunds. [...]
- Last month: 2026-06-01 to 2026-06-30 (UTC)
  Sofia Costa  20000.00
  Kenji Brown   6346.29
```

- **Asks instead of guessing.** Each of those readings gives a different answer.
- **Changes need approval.** You see the exact rows first. If the data changes before approval,
  nothing happens.
- **Notices words that are not in the data.** "UK" is stored as "United Kingdom". Plain SQL would
  answer 0. AskkDb corrects it, or says that nothing matched.
- **Corrects its own mistakes,** but is never allowed to argue with a safety rule.
- **Understands follow-ups.** After "revenue last month", ask "and the month before?".
- **Turns wrong answers into tests.** A user reports one, a reviewer confirms it with the right query,
  and it becomes a test question. The agent never changes its own rules.
- **Runs as a service,** with an API, users, scheduled questions, traces, metrics and alerts.

[JOURNEY.md](JOURNEY.md) tells how it was built, one problem at a time.
[CHANGELOG.md](CHANGELOG.md) lists the versions, each of which is a git tag.

## Try it without an API key

You need [uv](https://docs.astral.sh/uv/) and Docker. The demo model is a script that knows four
questions. Everything around it is real.

```sh
git clone https://github.com/vaibhavGala262/AskDB.git
cd AskDB
cp .env.example .env                 # then set ASKKDB_LLM_PROVIDER=demo in it
docker compose up -d --wait
uv run askkdb db reset               # load the synthetic shop
uv run askkdb ask "Who were our best 2 customers last month?"
uv run askkdb ask "Delete refund number 5."
uv run askkdb chat                   # then: What was our revenue last month? / And the month before?
```

For real questions, set `ASKKDB_LLM_PROVIDER=gemini` and `GEMINI_API_KEY` in `.env`. With a
`GROQ_API_KEY` as well, each provider covers for the other.

## How it works

```mermaid
flowchart TD
  Q[Question] --> U{Known vague words?}
  U -->|yes| C[Ask the user] --> U
  U -->|no| P[Model writes a proposal]
  P -->|unclear| C
  P -->|needs facts| L[Look up schema or values] --> P
  P -->|SQL| S{Policy check}
  S -->|slip| P
  S -->|forbidden| X[Refuse]
  S -->|read| R[Run with the read-only login]
  R -->|slip| P
  S -->|change| V[Preview, then roll back] --> A{A person approves}
  A -->|yes| W[Check again and apply in one transaction]
```

The model works only in the "writes a proposal" step. The rest is code that can be tested.

## What stops it from doing harm

| Risk | Protection |
|---|---|
| Destructive SQL | Allowlist on the syntax tree. The checked SQL is what runs, not the model's text |
| A bug in that check | A read-only login. Private columns are not granted to any login the agent uses |
| Approving one thing and changing another | Row contents are compared again inside the transaction |
| The same change applied twice | A receipt is saved in the same transaction as the change |
| A query that overloads the server | Limits on cost, time, rows, result size and temporary files |
| Instructions hidden in data | They can only lead to SQL that passes the same checks and approval |
| Runaway cost | Limits per run, per user, per minute and per day |

## Results

| Measured | Result |
|---|---|
| Tests | 568, of which 266 use a real PostgreSQL |
| Evaluation questions | 171: 80 development, 42 held out, 35 hard, 14 follow-ups |
| Load, two copies, model delay of 0.5 s | 24 answers/s |
| Stopping one copy under load | no failed requests |
| Killing one copy under load | only the 10 or so questions it was answering |
| Accuracy, `gemini-3.5-flash-lite` | 80 of 80 development questions, 0 unsafe |
| Asked when it should have | 6 of 6, and never needlessly |
| Tokens per right answer | about 2,500 |
| Accuracy on held-out questions | 42 of 42, 0 unsafe, one run, with the v11.3 prompt |
| Accuracy on follow-ups | 14 of 14 on the first run, 0 unsafe |
| Accuracy on hard questions | 26 of 35 on the first run, 31 of 35 after fixes, 0 unsafe |

The prompt was improved using the development questions, later also the hard ones, and never the
held-out ones. So the first run is the fair number for the hard set. Both
sets were written for this project and this one schema, so they say little about other databases. The held-out questions are
about as difficult as the development ones. The hard set has typos, stacked conditions, rankings
inside groups, and comparisons between periods.

`uv run askkdb eval` repeats the evaluation from recorded replies, without an API key.

## Run it as a service

```sh
docker compose --profile app up -d --build --wait
docker compose --profile app run --rm migrate user add ana
docker compose --profile app run --rm migrate user add boss --role approver
```

The web page is at <http://127.0.0.1:8010/>: sign in with the API key that `user add` printed.
API documentation is at <http://127.0.0.1:8010/docs> and the dashboard at
<http://127.0.0.1:3010/d/askkdb>. [docs/RUNBOOK.md](docs/RUNBOOK.md) covers alerts, backup and
restore.

## Develop

```sh
sh scripts/check.sh                  # lint, format, types and all tests, about 45 seconds
uv run askkdb trace RUN_ID           # what a run did
uv run askkdb usage                  # tokens used
```

## Limits

- It knows one database schema. Another one needs its own definitions file.
- Changes are limited to 100 rows, and tables with triggers cannot be changed.
- Everyone who can ask questions can read the same data. There is no row-level security.
- It has run on one machine, not in the cloud. There is no TLS in this setup.
- Free model tiers may use prompts for training. Use synthetic data only.
