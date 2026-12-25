# Changelog

Each version is a git tag.

## v0 - Foundation

**Added**
- Postgres 17 in Docker with separate owner, reader, writer and control logins.
- Deterministic subscription-commerce demo data and `askkdb db reset`.
- `LLMClient` interface with a scripted `FakeLLM`.
- 12 development and 8 held-out evaluation questions with hand-written SQL.
- CI: lint, format, types, tests.
