# Changelog

Each version is a git tag.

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
