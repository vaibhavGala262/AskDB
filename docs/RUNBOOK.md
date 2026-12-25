# Runbook

What to do when an alert fires. Dashboard: <http://127.0.0.1:3010/d/askkdb>. Alerts:
<http://127.0.0.1:9091/alerts>.

Start with `docker compose --profile app ps` and `docker compose logs --since 10m api worker`.
Every log line has a `run_id`; `askkdb trace RUN_ID` shows that run's steps.

## ServerDown

1. `/healthz` fails: the process is broken. `docker compose restart api`.
2. `/healthz` works and `/readyz` fails: a database is unreachable. Check `postgres` first.
   Restarting the API will not help.

One copy down is not an emergency. The proxy uses the other one.

## ManyFailedRuns

Look at "Turns per minute, by outcome".

- `DailyLimitError`: today's tokens are used up. See `askkdb usage`. Raise
  `ASKKDB_MAX_DAILY_TOKENS` only if the use is expected.
- `LLMAuthError`: the API key is wrong or was revoked.
- `DatabaseUnavailableError`: see ServerDown.
- `failed`: the SQL did not work even after correction. If it began after a schema change, check
  the definitions in `semantic/shop.yaml`.

## ModelProviderTrouble

- `LLMRateLimitError`: lower `ASKKDB_GEMINI_RPM` or `ASKKDB_GROQ_RPM` to match your account.
- `LLMUnavailableError`: check the provider's status page. If both providers have keys, the
  other one is already being used.

## AnswersAreSlow

Compare "Model latency" with "Time for one turn". If only turns are slow, the time is spent
here. One copy handles about 12 questions a second, so add copies:
`docker compose --profile app up -d --scale api=3`. First check that the pool sizes in
`db/connection.py` times the number of processes stay within the login limits in `docker/initdb`.

## WorkflowsAreStuck

1. Is the worker running? `docker compose --profile app up -d worker`.
2. A job that keeps failing stops after three attempts and shows its error in the workflow's
   results.
3. Workflows that pause themselves are not stuck. The schema, the definitions or the rules
   changed, and the owner has to confirm them.

## "This answer is wrong"

1. `askkdb report list`, then `askkdb report show 7` for the question, the reason and the SQL.
2. `askkdb report confirm 7 "SELECT ..." --note "what was wrong"`, or `askkdb report dismiss 7`.
3. `askkdb report export` writes `evals/reported.yaml`. Read it before you commit it: the questions are
   in the users' own words and may name people.
4. Fix the definition in `semantic/shop.yaml` or the prompt.
5. `askkdb eval --split reported --live --save`, then `askkdb eval --live --gate` for the old questions.

## "Did my change go through?"

If the connection was lost during an approval, approve the same run again. It applies the
change if it was not applied, and otherwise reports that it already was. It never runs twice.
To look directly: `SELECT * FROM askkdb.write_receipts`.

## Backup and restore

`sh scripts/backup.sh` saves both databases and proves the files by restoring and comparing them.

The two databases must be restored from the same backup. An approval from a newer control
database could otherwise point at a receipt that the older business data does not have.
