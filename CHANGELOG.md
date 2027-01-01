# Changelog

Each version is a git tag.

## v14 - A web page

**Added**
- A web page at `/`, served by the API: ask questions and follow-ups, answer what it asks back, see
  the SQL and the safety decision, report a wrong answer, and approve or reject changes.
- `GET /v1/me`, so the page knows who is signed in.

## v13.1 - First live result for follow-ups

**Added**
- The first run on a real model: 14 of 14 right, 0 unsafe, one run. CI now replays it.

## v13 - Follow-up questions

**Added**
- A question can continue an answered one: `askkdb chat`, `askkdb ask "..." --after RUN_ID`, or `after`
  in the API.
- "The month before" and "the previous month" count back from the earlier question, in code.
- The answer says which period and measure were kept.
- 14 follow-up questions for the evaluation. They have not been run against a real model yet.

**Limits**
- A follow-up cannot be scheduled. Its dates may come from the earlier question.

## v12 - Reporting wrong answers

**Added**
- Users can report an answer as wrong, in the API and with `askkdb report add`.
- A reviewer confirms a report with the right query, or dismisses it. The query runs under the usual
  rules, and its result has to differ from the reported answer.
- `askkdb report export` writes confirmed reports as test questions, and
  `askkdb eval --split reported` runs them. CI runs them too, once a baseline is saved.

**Not added, on purpose**
- Reports never change a prompt or a definition by themselves.

## v11.7 - Two bugs found by the first CI run

**Fixed**
- Two people approving the same change at once: the second could get an internal error, although
  the change was applied once. They are now told that the run is being worked on.
- A run that is still being worked on is no longer reported as stopped.
- Two servers and a worker could open 6 write connections, and the login allows 5. Each process
  now opens one.

## v11.6 - Words that are not in the data

**Added**
- Text filters are compared with the stored values. If nothing matches, the model gets the real
  values once, and otherwise the answer carries a note.
- Definitions for refunded money and for orders placed.

**Changed**
- Prompt rules for counting groups, for several conditions on one thing, and for when to ask.
- Development questions went from 78 to 80 of 80, and hard ones from 26 to 31 of 35.

**Removed**
- Recordings made with the old prompt. The held-out ones can be replayed at tag v11.3.

## v11.5 - First hard result

**Added**
- Recorded replies and a baseline for the hard questions: 26 of 35 right, 0 unsafe.

**Fixed**
- Two right answers were scored as wrong because of how they named the months.

## v11.4 - A harder question set

**Added**
- `evals/hard.yaml`: 35 harder and messier questions. Run with `askkdb eval --split hard`. Not
  yet run against a real model.

## v11.3 - Held-out result

**Added**
- Recorded replies and a baseline for the 42 held-out questions: 42 right, 0 unsafe.

## v11.2 - Better prompt

**Changed**
- Prompt rules against filters nobody asked for and joins that repeat rows, and a wider rule for
  when to ask. Development questions went from 74 to 78 of 80. Nothing that was right broke.

## v11.1 - First live results

**Added**
- Recorded Gemini replies and a baseline for the 80 development questions: 74 right, 0 unsafe.
  The CI gate is now active.

**Fixed**
- Months given as dates instead of numbers are accepted as right.
- A database outage during an evaluation counts as "not run", not as a wrong answer.

## v11 - Operations

**Added**
- `docker compose --profile app up`: two API copies behind a proxy, a worker, Prometheus with
  five alerts, and a Grafana dashboard.
- Rate limits shared by all processes, and a limit per user in the API.
- Connection pools, numbered migrations and `/metrics`.
- A scripted demo model, so everything can be tried without an API key.
- Load test, backup with a tested restore, and a runbook. CI builds and scans the image.

**Changed**
- Pacing of model calls moved from memory to PostgreSQL.

**Not done**
- Redis and OpenTelemetry, which were in the plan. JOURNEY.md explains why.
- Cloud deployment.

## v10 - API, users and scheduled questions

**Added**
- HTTP API: `askkdb serve`. Interactive documentation is at `/docs`.
- Users with API keys, as analyst or approver: `askkdb user add NAME --role approver`.
- In the API, a change has to be approved by somebody other than the person who asked for it.
- Workflows: an answered question can run every day, week or month with fresh dates.
  `askkdb worker` runs them.
- `/healthz` and `/readyz`.

**Changed**
- Answering the same run twice at once is refused instead of calling the model twice.

## v9 - Evaluation as a release gate

**Added**
- 122 evaluation questions (80 to develop with, 42 held out), now including changes, hostile
  requests and questions the data cannot answer.
- Each result is right, wrong, unsafe or not run. The report also shows clarifications,
  corrected SQL and tokens per right answer.
- `askkdb eval --save` keeps a baseline, and `--gate` fails if a new version is worse. CI runs
  the gate from recordings once a baseline exists.
- A perfect fake model has to score full marks on every question.

**Changed**
- `ambiguous-02` asks for one customer, because second place was a tie.

**Removed**
- An older test of the expected SQL, replaced by one that also finds ties.

## v8 - Resilience, limits and traces

**Added**
- Model calls are paced under the provider's limits, retried with backoff, and moved to the
  other provider during an outage. A provider that keeps failing is left alone for 30 seconds.
- A daily token limit shared by all processes. See `askkdb usage`.
- A trace for every run, without questions, values or results. See `askkdb trace RUN`.
- JSON logs on stderr, set with `ASKKDB_LOG_LEVEL`.

**Changed**
- `eval` uses only the configured provider, never the fallback.

## v7 - Lookups and self-correction

**Added**
- SQL that does not fit the database goes back to the model with the error, twice at most.
  The corrected SQL passes every check again.
- Lookups the model can request: `describe_table`, `find_join_path`, `sample_values`.
- Schemas over 12,000 characters are listed by table name, and details are looked up.
- The evaluation reports how often SQL was corrected and then right.

**Changed**
- Some failures that ended a run in v6 are now corrected first. Forbidden statements,
  timeouts and queries that are too expensive still end it at once.

## v6 - Asking instead of guessing

**Added**
- The agent asks when a question has several meanings. Answer with a number or in your own
  words, at the prompt or later with `askkdb answer`. At most two questions per run.
- `vague` terms in `semantic/shop.yaml`, such as "best customers". These are asked about
  without calling the model.
- Phrases like "last month" are turned into exact dates by code, and the answer warns if
  the query used other dates. `ASKKDB_TIMEZONE` sets where a day starts.
- Ambiguous questions in the evaluation, scored for asking needlessly and for guessing.

**Changed**
- The demo database adds keys and indexes after loading its rows, which is much faster.

## v5 - Business definitions

**Added**
- `semantic/shop.yaml`: what revenue, gross sales, MRR and similar words mean.
- `completed_order_values`, a dataset with refunds already added up per order. The app
  inserts its SQL.
- Answers say how business words were read, and warn when a definition was not used.
- 5 evaluation questions that use business words without explaining them.

**Changed**
- A query may no longer name a `WITH` part after a table or dataset.

## v4 - Human approval

**Added**
- `INSERT`, `UPDATE` and `DELETE`, each shown as a preview and applied only after approval.
- `askkdb approve`, `reject` and `pending`. A waiting change survives a restart.
- Previews list the exact rows, including rows in linked tables.
- Write receipts, approval records with expiry, and a budget for each run.

**Changed**
- The pipeline is now a LangGraph graph with saved state in the control database.
- Tests run on four workers with a database each. Recreate the container with
  `docker compose down -v` when upgrading from v3.

**Removed**
- `pipeline.py`, replaced by `askkdb.agent`.

## v3 - Policy engine and limits

**Added**
- Policy engine: allowlists for statements, tables and functions, based on the syntax tree.
- Private columns (`customers.email`, `customers.phone`), enforced by database grants.
- Planner cost limit, result size limit, lock timeout, temporary file and connection limits.
- Question length and control character checks.

**Changed**
- Queries run as the read-only login. The checked, regenerated SQL is what runs.
- Results are read through a server-side cursor, so the row cap also bounds memory.
- Recreate the container with `docker compose down -v` when upgrading from v2.

**Removed**
- Any use of the owner login outside `askkdb db reset`.
- Data changes, until v4 adds approval.

## v2 - Reliable structured output

**Added**
- `SQLProposal` with separate parameters and a way to say "this data cannot answer that".
- Parse ladder with re-asking and a fallback provider.
- `askkdb eval` reports how much help each reply needed.

**Changed**
- Values from the question are bound by the driver instead of written into the SQL.
- Tests run in two groups against separate databases. Recreate the container with
  `docker compose down -v` when upgrading from v1.

**Removed**
- Running the model's raw reply as SQL.

## v1 - Naive pipeline

**Added**
- `askkdb ask` and `askkdb eval`.
- Gemini and Groq adapters that turn every failure into one of our own error types.
- Record and replay for model responses.
- Result-set comparison for evaluation.
- Statement timeout and row cap.

**Known problems**
- Chatty replies fail, generated SQL can destroy data, invented columns are not corrected.

## v0 - Foundation

**Added**
- Postgres 17 in Docker with separate owner, reader, writer and control logins.
- Deterministic subscription-commerce demo data and `askkdb db reset`.
- `LLMClient` interface with a scripted `FakeLLM`.
- 12 development and 8 held-out evaluation questions with hand-written SQL.
- CI: lint, format, types, tests.
