"""Command line entry point."""

from collections import Counter
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Table

from askkdb.config import DbRole, get_settings
from askkdb.db.executor import QueryError, QueryResult
from askkdb.db.seed import reset_database
from askkdb.evaluation import EVAL_DIR, evaluate, load_items
from askkdb.llm.base import LLMError
from askkdb.llm.factory import build_client, build_fallback, model_name
from askkdb.llm.recorded import MissingRecordingError, RecordedLLM
from askkdb.pipeline import UnanswerableError
from askkdb.pipeline import ask as run_pipeline

app = typer.Typer(no_args_is_help=True, help="Ask a database questions in plain English.")
db_app = typer.Typer(no_args_is_help=True, help="Manage the demo database.")
app.add_typer(db_app, name="db")
console = Console()


def _print_result(result: QueryResult) -> None:
    if not result.columns:
        console.print(f"{result.affected_rows} rows affected")
        return
    table = Table(*map(escape, result.columns))
    for row in result.rows:
        table.add_row(*("NULL" if value is None else escape(str(value)) for value in row))
    console.print(table)
    if result.truncated:
        console.print(f"[yellow]Showing the first {len(result.rows)} rows only.[/yellow]")


@app.command()
def ask(question: str) -> None:
    """Ask one question."""
    settings = get_settings()
    try:
        answer = run_pipeline(
            question, build_client(settings), settings, fallback=build_fallback(settings)
        )
    except (LLMError, QueryError, UnanswerableError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(Syntax(answer.sql, "sql", word_wrap=True))
    if answer.params:
        console.print(", ".join(f"{p.name} = {p.value!r}" for p in answer.params), markup=False)
    _print_result(answer.result)
    console.print(f"[dim]{answer.usage.total} tokens[/dim]")


@app.command("eval")
def run_eval(
    split: Annotated[str, typer.Option(help="dev or held_out")] = "dev",
    live: Annotated[bool, typer.Option(help="Call the real model for missing recordings.")] = False,
    delay: Annotated[float, typer.Option(help="Seconds between questions, for rate limits.")] = 0,
) -> None:
    """Score the pipeline against questions with known answers."""
    settings = get_settings()
    llm = RecordedLLM(
        EVAL_DIR / "recordings", model_name(settings), build_client(settings) if live else None
    )
    try:
        outcomes = evaluate(
            load_items(split), lambda q: run_pipeline(q, llm, settings), settings, delay_s=delay
        )
    except MissingRecordingError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    table = Table("id", "ok", "tokens", "detail")
    for o in outcomes:
        # Failures on held-out questions stay hidden, so nobody tunes against them.
        detail = o.detail if split == "dev" else ""
        table.add_row(o.id, "yes" if o.correct else "[red]no[/red]", str(o.tokens), escape(detail))
    console.print(table)
    correct = sum(o.correct for o in outcomes)
    console.print(
        f"{correct}/{len(outcomes)} correct, {sum(o.tokens for o in outcomes)} tokens, "
        f"{llm.live_calls} live calls, model {llm.name}"
    )
    rungs = Counter(o.parse for o in outcomes if o.parse)
    console.print("Replies: " + ", ".join(f"{n} {rung}" for rung, n in rungs.most_common()))


@db_app.command("reset")
def db_reset() -> None:
    """Drop and rebuild the demo data."""
    counts = reset_database(get_settings().conninfo(DbRole.OWNER))
    for table, count in counts.items():
        console.print(f"{table:<15}{count:>7,}")
