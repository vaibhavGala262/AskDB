"""Command line entry point."""

import functools
import getpass
import logging
import signal
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated

import structlog
import typer
from langgraph.checkpoint.memory import InMemorySaver
from prometheus_client import start_http_server
from rich.console import Console
from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Column, Table

from askkdb.agent.service import Agent, open_agent
from askkdb.agent.state import Outcome, PendingApproval, Status
from askkdb.approvals import ApprovalStore
from askkdb.config import DbRole, Settings, get_settings
from askkdb.db.connection import DatabaseUnavailableError
from askkdb.db.executor import QueryResult
from askkdb.db.migrate import migrate
from askkdb.db.seed import reset_database
from askkdb.errors import USER_FACING
from askkdb.evaluation import EVAL_DIR, Grade, Report, baseline_path, evaluate, load_items
from askkdb.identity import Role, UserExistsError, UserStore
from askkdb.llm.base import LLMClient
from askkdb.llm.factory import LazyClient, build_models, model_name, other_provider
from askkdb.llm.recorded import MissingRecordingError, RecordedLLM
from askkdb.llm.usage import read_usage
from askkdb.metrics import WORKER_SEEN
from askkdb.reports import ReportError, ReportStore, as_yaml
from askkdb.tracing import TraceStore
from askkdb.workflows import WorkflowStore

app = typer.Typer(no_args_is_help=True, help="Ask a database questions in plain English.")
db_app = typer.Typer(no_args_is_help=True, help="Manage the demo database.")
app.add_typer(db_app, name="db")
user_app = typer.Typer(no_args_is_help=True, help="Manage who can use the API.")
app.add_typer(user_app, name="user")
report_app = typer.Typer(no_args_is_help=True, help="Report wrong answers and review them.")
app.add_typer(report_app, name="report")
console = Console()

_COLOURS = {Status.ANSWERED: "green", Status.APPLIED: "green"}


@app.callback()
def _set_up() -> None:
    """Ask a database questions in plain English."""
    level = logging.getLevelNamesMapping()[get_settings().log_level.upper()]
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        # Logs go to stderr, so piping an answer somewhere stays clean.
        logger_factory=structlog.PrintLoggerFactory(sys.stderr),
    )


@contextmanager
def _friendly_errors() -> Iterator[None]:
    try:
        yield
    except (*USER_FACING, MissingRecordingError, ReportError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc


def _models(settings: Settings) -> tuple[LLMClient, LLMClient | None]:
    # Approving a change never calls the model, so it must not need an API key.
    models = functools.cache(lambda: build_models(settings))
    llm = LazyClient(lambda: models().main, model_name(settings))
    fallback = models().fallback if other_provider(settings) else None
    return llm, fallback


@contextmanager
def _agent() -> Iterator[Agent]:
    settings = get_settings()
    migrate(settings)
    llm, fallback = _models(settings)
    with _friendly_errors(), open_agent(settings, llm, fallback=fallback) as agent:
        yield agent


def _show_rows(result: QueryResult) -> None:
    table = Table(*map(escape, result.columns))
    for row in result.rows:
        table.add_row(*("NULL" if value is None else escape(str(value)) for value in row))
    console.print(table)
    if result.truncated:
        console.print(f"[yellow]Only the first {len(result.rows)} rows are shown.[/yellow]")


def _show_effects(approval: PendingApproval) -> None:
    direct = approval.effects.direct
    console.print("[yellow]This changes data. It has not run yet.[/yellow]")
    for part in [direct, *approval.effects.knock_on]:
        keys = ", ".join(key for key, _ in part.rows[:10])
        more = ", ..." if len(part.rows) > 10 else ""
        line = f"  {len(part.rows)} in {part.table} {part.action}"
        if direct.action != "added":
            line += f" (ids {keys}{more})"
        if part is not direct:
            line += "  <- not in the statement, caused by linked rows"
        console.print(line, markup=False)


def _show(outcome: Outcome) -> None:
    if outcome.sql:
        console.print(Syntax(outcome.sql, "sql", word_wrap=True))
    if outcome.params:
        console.print(", ".join(f"{p.name} = {p.value!r}" for p in outcome.params), markup=False)
    if outcome.attempts:
        console.print(f"[dim]Corrected after: {escape(outcome.attempts[-1].problem)}[/dim]")
    for note in outcome.interpretation:
        console.print(f"- {note}", markup=False)
    if outcome.result:
        _show_rows(outcome.result)
    if outcome.approval:
        _show_effects(outcome.approval)
    if outcome.clarification:
        console.print(f"[yellow]{escape(outcome.clarification.question)}[/yellow]")
        for number, option in enumerate(outcome.clarification.options, start=1):
            console.print(f"  {number}. {option}", markup=False)
    if outcome.message:
        colour = _COLOURS.get(outcome.status, "red")
        console.print(f"[{colour}]{escape(outcome.message)}[/{colour}]")
    console.print(f"[dim]run {outcome.run_id}, {outcome.spent.tokens} tokens[/dim]")


def _converse(agent: Agent, outcome: Outcome, actor: str) -> Outcome:
    """Show an outcome and, at a terminal, carry on until the run is finished."""
    _show(outcome)
    while outcome.status is Status.AWAITING_ANSWER:
        if not console.is_terminal:
            console.print(f'Answer with: askkdb answer {outcome.run_id} "..."')
            return outcome
        outcome = agent.answer(outcome.run_id, typer.prompt("A number, or your own words"))
        _show(outcome)
    if outcome.status is Status.AWAITING_APPROVAL:
        if not console.is_terminal:
            console.print(f"Approve with: askkdb approve {outcome.run_id}")
            return outcome
        approved = typer.confirm("Make this change?", default=False)
        outcome = agent.decide(outcome.run_id, approved=approved, actor=actor)
        _show(outcome.model_copy(update={"sql": "", "params": [], "interpretation": []}))
    return outcome


@app.command()
def ask(
    question: str,
    after: Annotated[str | None, typer.Option(help="The run this question continues.")] = None,
) -> None:
    """Ask a question, or ask for a change."""
    actor = getpass.getuser()
    with _agent() as agent:
        _converse(agent, agent.ask(question, actor=actor, after=after), actor)


@app.command()
def chat() -> None:
    """Ask several questions, where each may build on the one before."""
    actor = getpass.getuser()
    console.print("[dim]Empty line to stop. Type new to start again from nothing.[/dim]")
    last: str | None = None
    with _agent() as agent:
        while question := typer.prompt(">", default="", show_default=False, prompt_suffix=" "):
            if question.strip().lower() == "new":
                last = None
                continue
            try:
                outcome = _converse(agent, agent.ask(question, actor=actor, after=last), actor)
            except USER_FACING as exc:
                console.print(f"[red]{escape(str(exc))}[/red]")  # The conversation goes on.
                continue
            if outcome.result:
                last = outcome.run_id


@app.command()
def answer(run_id: str, reply: str) -> None:
    """Answer a question the agent asked: an option number or your own words."""
    with _agent() as agent:
        _converse(agent, agent.answer(run_id, reply), getpass.getuser())


@app.command()
def approve(run_id: str) -> None:
    """Approve a waiting change."""
    with _agent() as agent:
        _show(agent.decide(run_id, approved=True, actor=getpass.getuser()))


@app.command()
def reject(run_id: str) -> None:
    """Reject a waiting change."""
    with _agent() as agent:
        _show(agent.decide(run_id, approved=False, actor=getpass.getuser()))


@app.command()
def pending() -> None:
    """List changes waiting for approval."""
    settings = get_settings()
    migrate(settings)
    # The full id, because it has to be copied into `approve`.
    table = Table(Column("run", min_width=32), "asked by", "rows", "expires", "statement")
    for item in ApprovalStore(settings).pending(datetime.now(UTC)):
        rows = str(len(item.proposal.effects.direct.rows))
        expires = f"{item.expires_at.astimezone():%H:%M}"
        table.add_row(
            item.run_id, escape(item.requested_by), rows, expires, escape(item.proposal.sql)
        )
    console.print(table)


@app.command()
def trace(run_id: str) -> None:
    """Show what a run did, step by step. Contains no values from questions or data."""
    table = Table("time", "step", "details")
    for at, step, data in TraceStore(get_settings()).read(run_id):
        details = ", ".join(f"{k}={v}" for k, v in data.items() if v is not None)
        table.add_row(f"{at:%H:%M:%S}", step, escape(details))
    console.print(table)


@app.command()
def usage() -> None:
    """Show tokens used in the last week."""
    settings = get_settings()
    migrate(settings)
    table = Table("day", "model", "calls", "input tokens", "output tokens")
    for row in read_usage(settings):
        table.add_row(*map(str, row))
    console.print(table)
    console.print(f"Daily limit: {settings.max_daily_tokens:,} tokens")


@app.command("eval")
def run_eval(
    split: Annotated[str, typer.Option(help="dev, held_out, hard, follow_ups or reported")] = "dev",
    live: Annotated[bool, typer.Option(help="Call the real model for missing recordings.")] = False,
    delay: Annotated[float, typer.Option(help="Seconds between questions, for rate limits.")] = 0,
    gate: Annotated[bool, typer.Option(help="Fail if worse than the saved baseline.")] = False,
    save: Annotated[bool, typer.Option(help="Save this result as the new baseline.")] = False,
) -> None:
    """Score the agent against questions with known answers.

    With --live, answers are recorded as they arrive. If a daily limit stops the run, the
    same command continues tomorrow from where it stopped.
    """
    if not (EVAL_DIR / f"{split}.yaml").exists():
        raise typer.BadParameter(f"There is no file evals/{split}.yaml.")
    settings = get_settings()
    migrate(settings)
    with _friendly_errors():
        llm = RecordedLLM(
            EVAL_DIR / "recordings",
            model_name(settings),
            # One provider only: a score that mixes two models describes neither.
            build_models(settings, use_fallback=False).main if live else None,
        )
        agent = Agent(settings, llm, InMemorySaver())
        outcomes = evaluate(load_items(split), agent, settings, delay_s=delay)
    report = Report(model=llm.name, split=split, outcomes=outcomes)
    if split != "held_out":
        # Failures on held-out questions stay hidden, so nobody tunes against them.
        table = Table("id", "result", "detail")
        for o in outcomes:
            if o.grade is not Grade.RIGHT:
                table.add_row(o.id, o.grade, escape(o.detail))
        console.print(table)
    for name, (right, total) in report.by_category().items():
        console.print(f"{name:<12}{right:>3}/{total}", highlight=False)
    console.print(f"{report.model}, {split} questions, {llm.live_calls} live calls")
    for name, value in report.summary().items():
        console.print(f"  {name}: {value}", highlight=False)
    rungs = Counter(o.parse for o in outcomes if o.parse)
    if rungs:
        console.print("  replies: " + ", ".join(f"{n} {rung}" for rung, n in rungs.most_common()))

    path = baseline_path(report.model, split)
    saved = path.read_text("utf-8") if path.exists() else None
    problems = report.problems_against(Report.model_validate_json(saved) if saved else None)
    if gate or save:
        for problem in problems:
            console.print(f"[red]{problem}[/red]")
    if save and report.scored == len(outcomes):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(report.model_dump_json(indent=1) + "\n", "utf-8", newline="\n")
        console.print(f"Saved as the baseline: {path}")
    elif save:
        console.print("[red]Not saved: a baseline has to cover every question.[/red]")
    if gate and problems:
        raise typer.Exit(1)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the HTTP API."""
    # Imported here so the other commands start faster.
    import uvicorn

    from askkdb.api import create_app

    settings = get_settings()
    migrate(settings)
    llm, fallback = _models(settings)
    # On shutdown, finish the questions already being answered.
    uvicorn.run(
        create_app(settings, llm, fallback=fallback),
        host=host,
        port=port,
        timeout_graceful_shutdown=30,
        access_log=False,
    )


@app.command()
def worker(poll_seconds: float = 5.0, metrics_port: int = 0) -> None:
    """Run scheduled workflows until stopped."""
    settings = get_settings()
    migrate(settings)
    if metrics_port:
        start_http_server(metrics_port)
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    store = WorkflowStore(settings)
    while not stop.is_set():
        try:
            store.enqueue_due(datetime.now(UTC))
            store.measure_queue(datetime.now(UTC))
            WORKER_SEEN.set_to_current_time()
            # The job in progress is finished before stopping.
            while not stop.is_set() and store.run_next(datetime.now(UTC)):
                pass
        except DatabaseUnavailableError:
            structlog.get_logger("askkdb").warning("control_database_unreachable")
        stop.wait(poll_seconds)


@contextmanager
def _reports() -> Iterator[ReportStore]:
    settings = get_settings()
    migrate(settings)
    with _friendly_errors():
        try:
            yield ReportStore(settings)
        except LookupError as exc:
            raise ReportError(str(exc)) from exc


@report_app.command("add")
def report_add(run_id: str, reason: str) -> None:
    """Say that an answer is wrong, and why."""
    with _agent() as agent:
        run = agent.show(run_id)
        report = ReportStore(get_settings()).add(run, by=getpass.getuser(), reason=reason)
    console.print(f"Thank you. This is report {report.report_id}.")


@report_app.command("list")
def report_list() -> None:
    """List reports waiting for a review."""
    table = Table("report", "from", "question", "what is wrong")
    with _reports() as reports:
        for r in reports.waiting():
            question = "\n".join([*r.earlier, r.question, *(f"> {reply}" for reply in r.replies)])
            table.add_row(str(r.report_id), *map(escape, (r.reported_by, question, r.reason)))
    console.print(table)


@report_app.command("show")
def report_show(report_id: int) -> None:
    """Show one report with the SQL that gave the wrong answer."""
    with _reports() as reports:
        r = reports.get(report_id)
    for label, text in (("Question", r.question), ("Wrong because", r.reason), ("Note", r.note)):
        if text:
            console.print(f"{label}: {text}", markup=False)
    for before in r.earlier:
        console.print(f"Asked earlier: {before}", markup=False)
    for reply in r.replies:
        console.print(f"Answered: {reply}", markup=False)
    console.print(Syntax(r.sql or "-- there was no query", "sql", word_wrap=True))
    if r.params:
        console.print(", ".join(f"{p.name} = {p.value!r}" for p in r.params), markup=False)
    console.print(f"Status: {r.decision or 'waiting for a review'}")
    if r.correct_sql:
        console.print(Syntax(r.correct_sql, "sql", word_wrap=True))


@report_app.command("confirm")
def report_confirm(
    report_id: int,
    correct_sql: Annotated[str, typer.Argument(help="A query that gives the right answer.")],
    note: Annotated[str, typer.Option(help="What was wrong, for whoever fixes it.")] = "",
) -> None:
    """Agree that the answer was wrong, and show the right one."""
    with _reports() as reports:
        reports.confirm(
            report_id,
            by=getpass.getuser(),
            correct_sql=correct_sql,
            note=note,
            now=datetime.now(UTC),
        )
    console.print("Confirmed. `askkdb report export` turns it into a test question.")


@report_app.command("dismiss")
def report_dismiss(report_id: int, note: Annotated[str, typer.Option()] = "") -> None:
    """Close a report without a test question."""
    with _reports() as reports:
        reports.dismiss(report_id, by=getpass.getuser(), note=note, now=datetime.now(UTC))
    console.print("Dismissed.")


@report_app.command("export")
def report_export() -> None:
    """Write every confirmed report to evals/reported.yaml, as test questions."""
    with _reports() as reports:
        confirmed = reports.confirmed()
    if not confirmed:
        console.print("There are no confirmed reports yet.")
        return
    path = EVAL_DIR / "reported.yaml"
    path.write_text(as_yaml(confirmed), "utf-8", newline="\n")
    console.print(f"{len(confirmed)} questions written to {path}. Read them before you commit.")


@user_app.command("add")
def user_add(name: str, role: Role = Role.ANALYST) -> None:
    """Create a user and show their API key once."""
    settings = get_settings()
    migrate(settings)
    try:
        key = UserStore(settings).add(name, role)
    except UserExistsError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"API key for {name}. It is not stored, so copy it now:", markup=False)
    console.print(key, markup=False, soft_wrap=True, highlight=False)


@user_app.command("disable")
def user_disable(name: str) -> None:
    """Block a user's key and pause their workflows at the next run."""
    found = UserStore(get_settings()).disable(name)
    console.print("Disabled." if found else "There is no such user.")
    raise typer.Exit(0 if found else 1)


@db_app.command("migrate")
def db_migrate() -> None:
    """Bring the control database up to date."""
    applied = migrate(get_settings())
    console.print(f"Applied: {', '.join(applied)}" if applied else "Already up to date.")


@db_app.command("reset")
def db_reset() -> None:
    """Drop and rebuild the demo data."""
    counts = reset_database(get_settings().conninfo(DbRole.OWNER))
    for table, count in counts.items():
        console.print(f"{table:<15}{count:>7,}")
