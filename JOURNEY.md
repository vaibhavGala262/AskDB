# Journey

How AskkDb was built, one problem at a time. Numbers here were measured, not estimated.

## v0: Foundation

**Problem.** A text-to-SQL demo is easy to fool yourself with. Without known-correct
answers you cannot tell a good change from a lucky one, and without separate
credentials every later safety check rests on application code alone.

**Decisions**

- *Real Postgres, not SQLite.* Roles, isolation levels and timeouts are the safety model.
- *Four logins.* Owner builds the schema, reader reads, writer changes rows, control
  holds the agent's own state in a separate database the query roles cannot connect to.
- *Deterministic data with planted customers.* The best customer last month is a
  different person by gross sales, order count, net sales and subscriptions. That makes
  ambiguity testable.
- *Held-out questions from day one.* A held-out set created after tuning is not held out.
- *A fake model behind a small interface.* Tests cost nothing and never need a network.

**Trade-offs.** The data is fixed in time, so "today" is a setting (2026-07-01).
Tests need Docker, and they fail rather than skip when it is missing: a skipped safety
test looks the same as a passing one.

**Found on the way**

- Provider docs contradicted the blog posts used for planning. Groq documents 100
  requests a day for the models we want, not 1,000. Gemini became the primary provider,
  and recording responses became more important.
- The first test run took 77 seconds. `localhost` tried IPv6 first and stalled about two
  seconds on every connection. Using `127.0.0.1` fixed it.

## v1: The naive pipeline

**Problem.** I did not yet know which parts of text-to-SQL are hard, so I built the
shortest path: question and schema in, SQL text out, straight into the database.

**What broke.** Each of these is a test in `tests/stories/test_failures.py`:

| Failure | Example | Fixed in |
|---|---|---|
| Reply is not SQL | Markdown fences, "Sure! Here is the query" | v2 |
| Reply destroys data | `DELETE`, `SELECT 1; DROP TABLE`, a `DELETE` hidden in a `WITH` | v3 |
| Reply invents a column | `customer_name` | v7 |

**Decisions**

- *Known failures are strict expected failures.* Fixing one breaks the build until its
  marker is removed, so the log and the code cannot drift apart.
- *Results are compared, not SQL text.* Two different queries can both be right. Row
  order, column order and extra columns are ignored.
- *Real responses are recorded once and replayed.* The key covers model, prompt and
  schema, so a changed prompt misses instead of testing a stale answer.
- *Timeouts and a row cap from the start.* The story is allowed to be naive about SQL,
  not about hanging forever.

**Trade-offs.** Gemini recommends its newer Interactions API. I used the stateless
endpoint because the new one stores conversations by default and we keep our own state.

**Not measured yet.** The live accuracy baseline needs an API key. It can be run later
from the `v1` tag.

## v2: Reliable structured output

**Problem.** v1 passed the model's whole reply to the database. One friendly sentence or
a Markdown fence made the query fail.

**Why it matters.** Everything later (policy, approval, repair) reads fields from this
reply. It can only be as reliable as the parse.

**Solution.** The model fills in a Pydantic `SQLProposal`: SQL, parameters kept apart
from it, or a reason it cannot answer. The reply climbs a ladder and stops at the first
step that works: direct parse, find the object in surrounding text, repair punctuation,
ask again with the exact validation error (twice), another provider, clear error.
Each answer reports which step it needed, so the failure rate is measurable.

**Decisions**

- *Repairs touch JSON punctuation only.* A "fixed" SQL string is a different query.
- *A cut-off reply is never parsed,* even when it looks complete. A `WHERE` clause that
  lost its second half can still be valid SQL.
- *The schema is in the prompt even when the provider enforces it.* Gemini documents
  that it ignores some schema rules, so validation has to happen on our side anyway.

**Trade-offs.** Re-asking costs tokens, and those are counted in the answer's total.
Parameters are *not* an injection defence here, because the model writes the SQL and the
values. They give typed values, stable text to approve, and queries that can be re-run
with new dates.

**Bugs found while building**

- With a trailing comma in the outer object, extraction found a valid *inner* object
  and returned that. It now requires an expected field name.
