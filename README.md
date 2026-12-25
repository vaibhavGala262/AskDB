# AskkDb

Ask a Postgres database questions in plain English. AskkDb writes the SQL, checks it,
runs it and shows you the result.

**Status:** in development. [JOURNEY.md](JOURNEY.md) explains each stage: the problem,
the decision and the trade-off. [CHANGELOG.md](CHANGELOG.md) lists what changed.

## Setup

Needs [uv](https://docs.astral.sh/uv/) and Docker.

```sh
cp .env.example .env             # then add your GEMINI_API_KEY
docker compose up -d --wait
uv run askkdb db reset           # load the demo data
sh scripts/check.sh             # lint, format, types, tests
```

The database listens on `127.0.0.1:5433`. All demo data is synthetic.
