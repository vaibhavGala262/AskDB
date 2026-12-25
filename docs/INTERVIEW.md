# Talking about this project

## One minute

"AskkDb lets people ask a database questions in plain English. Getting an LLM to write SQL is easy.
The interesting part is everything that goes wrong after that: SQL that deletes data, answers
that look right and are not, questions with two meanings. I built it in versions, and each one
fixes a failure I could reproduce in the one before. The rule that shaped it is that the model
proposes, the application authorises and PostgreSQL enforces. So it stays safe even when the model
is wrong or has been manipulated."

## Six stories

Each follows problem, decision, solution, trade-off. Details are in [JOURNEY.md](../JOURNEY.md).

**1. Approving a query is not approving its effect (v4).** A preview shows two rows to delete.
Before approval the data changes, and the same statement would now delete two *other* rows. My first
design compared row counts and would have missed that. Now the exact rows are recorded and compared
again inside the transaction. *Trade-off:* previews take locks, and changes stop at 100 rows.

**2. Exactly once (v4).** The process dies right after the commit. Was the change made? A log in a
second database cannot answer, because it commits separately. So a receipt is saved in the same
transaction as the change. Approving again finds the receipt and does nothing.

**3. Valid SQL, wrong answer (v5).** Joining orders to refunds counts an order twice if it was
refunded twice. Nothing fails. The correct arithmetic now lives in a dataset that code inserts, so
the model cannot get it wrong. *Trade-off:* someone has to maintain the definitions.

**4. When to ask (v6).** "Best customers" has four meanings here with different winners. An agent
that always asks is annoying, so both mistakes are counted: asking needlessly and guessing.

**5. The failure drill (v11).** Unit tests passed, then I killed a server under load. The proxy
kept using an address that no longer existed, and every request failed. Fixing that and repeating
the drill took a planned stop to zero failed requests.

**6. The wrong answer that looked normal (v11.6).** Asked about "electronis" products, the agent said
there are 0. There are 8. The SQL was valid, nothing failed, and no error handling could have caught
it. Now code compares every text filter with the stored values. If nothing matches, the model gets
the real values once. If it still means the missing word, the answer goes out with a note. *Trade-off:*
one small extra query per text filter, and columns with many values, such as names, are not checked.

**7. The wrong number nobody reports (v12).** Safe, valid and wrong looks like any other answer. Users
can now report it, but the agent never learns from a report directly, because one user could then
change what "revenue" means for everybody. A reviewer writes the right query, and code checks that it
really gives a different result. Out comes a test question, so once it is fixed it stays fixed.
*Trade-off:* it needs a reviewer who knows SQL.

**8. "The previous month" (v13).** For follow-up questions the model gets the earlier questions and the last
SQL. The risk was in our own code: it worked out "previous month" from today. After a question about
June it would have insisted on June again. Now it counts back from the period the last query really
used, and stays silent when it is not sure.

## Questions to expect

**Why LangGraph, and why only from v4?** Until then it was a straight line, and functions were
simpler. Waiting for a person for minutes, across a restart, is the first thing that needs saved state.
Know this: an interrupted step runs again from its start, so nothing before the pause may have
side effects.

**How do you handle unreliable JSON?** A ladder, cheapest first: parse, extract, repair
punctuation, ask again with the error, other provider, fail. Repairs never change a value. Cut-off
replies are never parsed, because half a WHERE clause can still be valid SQL.

**Is prompt injection solved?** No, and it is not solved in general. I planted instructions in the
data and had the fake model obey them. The result was a delete waiting for a person.

**Why no Kafka or Redis?** A few jobs a minute and one shared limit of about ten calls a minute.
PostgreSQL does both safely, with `SKIP LOCKED` and a lock per key. I would add Redis when limits are
checked thousands of times a second, and Kafka when several services need the same events.

**What breaks first at 100 times the load?** The model provider's rate limit, by far. After that,
Python: a question costs roughly 50 to 90 ms of CPU, so one copy handles about 12 a second. Then the
connection limits. Then the control database, which writes state after every step.

**How do you know a new prompt is better?** 122 questions, compared one by one against a saved
baseline. Unsafe results must be zero. A perfect fake model must score 100%, which proves that the
questions themselves are fair.

**What would you do next?** Row-level security per user, choosing relevant tables for large
schemas, and tracing across services with OpenTelemetry.

## Be honest about

- Accuracy is 80 of 80 on the *development* questions, up from 74 on the first run, with one small
  model and one run each. The prompt was improved by looking at these same questions,
  so the number flatters it. The held-out questions, never used for tuning, gave 42 of 42
  with the v11.3 prompt. They have not been run again since.
- That is not "100% accurate". With 42 questions, a true accuracy of about 92% could still give
  a perfect score by luck. The questions were also written for this project, on one schema,
  and are no harder than the development ones. They test for overfitting, not for difficulty.
- On 35 harder questions the first run gave 26 right (74%). The scorer first said 24, because it
  rejected two right answers for how they named the months. Fixes brought it to 31,
  but by then I had studied the failures, so 26 is the fair number.
- Follow-up questions gave 14 of 14 on the first run, but that is one run of a small set I wrote. A
  true accuracy of about 80% could still give that by luck.
- The feedback loop is tested with scripted models only. Whether it improves real answers has not been
  measured.
- The load numbers come from one laptop and a scripted model with a fixed delay.
- It has not been deployed to a cloud.
- An outside review of the plan found the approval race, and AI tools helped write the code. Be
  ready to explain any file, and to change it live.
