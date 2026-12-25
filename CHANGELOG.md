# Changelog

Each version is a git tag.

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
