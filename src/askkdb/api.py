"""HTTP API. The same agent as the CLI, plus the question of who is asking."""

import math
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from askkdb.agent.service import Agent, RunBusyError, UnknownRunError, open_agent
from askkdb.agent.state import Outcome, PendingApproval, Status
from askkdb.config import DbRole, Settings
from askkdb.db.connection import DatabaseUnavailableError, connect
from askkdb.errors import USER_FACING
from askkdb.followup import FollowUpError
from askkdb.identity import Role, User, UserStore
from askkdb.limits import Limits, SharedWindow
from askkdb.llm.base import LLMClient, LLMError, LLMRateLimitError
from askkdb.llm.usage import DailyLimitError
from askkdb.metrics import LIMITED
from askkdb.reports import Report, ReportError, ReportStore
from askkdb.safety.question import MAX_QUESTION_LENGTH, InvalidQuestionError
from askkdb.workflows import Schedule, Workflow, WorkflowError, WorkflowStore


class Question(BaseModel):
    question: str = Field(max_length=MAX_QUESTION_LENGTH)
    after: str | None = None  # the run this question continues


class Answer(BaseModel):
    answer: str = Field(max_length=MAX_QUESTION_LENGTH)


class Decision(BaseModel):
    approve: bool


class NewWorkflow(BaseModel):
    run_id: str
    name: str = Field(min_length=1, max_length=100)
    schedule: Schedule


class NewReport(BaseModel):
    reason: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)


class Review(BaseModel):
    """Confirm with the right query, or leave it out to dismiss the report."""

    correct_sql: str | None = Field(default=None, min_length=1, max_length=10_000)
    note: str = Field(default="", max_length=MAX_QUESTION_LENGTH)


class WaitingChange(BaseModel):
    run_id: str
    requested_by: str
    sql: str
    params: dict[str, Any]
    approval: PendingApproval


_STATUS_CODES: list[tuple[type[Exception], int]] = [
    (InvalidQuestionError, 422),
    (WorkflowError, 422),
    (ReportError, 422),
    (FollowUpError, 422),
    (UnknownRunError, 404),
    (RunBusyError, 409),
    (DailyLimitError, 429),
    (LLMRateLimitError, 429),
    (LLMError, 502),
    (DatabaseUnavailableError, 503),
]


_WEB = Path(__file__).parent / "web"
_PAGE_FILES = {"index.html": "text/html", "app.css": "text/css", "app.js": "text/javascript"}
# The page loads nothing from anywhere else and runs no inline script.
_PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def _page_file(name: str) -> FileResponse:
    return FileResponse(_WEB / name, media_type=_PAGE_FILES[name], headers=_PAGE_HEADERS)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def create_app(
    settings: Settings,
    llm: LLMClient,
    *,
    fallback: LLMClient | None = None,
    now: Callable[[], datetime] = _utc_now,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with open_agent(settings, llm, fallback=fallback, now=now) as agent:
            app.state.agent = agent
            yield

    app = FastAPI(title="AskkDb", lifespan=lifespan)
    users, workflows = UserStore(settings), WorkflowStore(settings)
    reports = ReportStore(settings)
    bearer = HTTPBearer(auto_error=False)

    def current_user(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> User:
        user = users.find(credentials.credentials) if credentials else None
        if user is None:
            raise HTTPException(401, "A valid API key is needed.", {"WWW-Authenticate": "Bearer"})
        return user

    def current_approver(user: Annotated[User, Depends(current_user)]) -> User:
        if user.role is not Role.APPROVER:
            raise HTTPException(403, "Only an approver can do this.")
        return user

    def the_agent(request: Request) -> Agent:
        agent: Agent = request.app.state.agent
        return agent

    Caller = Annotated[User, Depends(current_user)]
    Approver = Annotated[User, Depends(current_approver)]
    TheAgent = Annotated[Agent, Depends(the_agent)]

    def within_limit(user: User) -> None:
        """One person's script must not use up the model limit everybody shares."""
        wait, _ = SharedWindow(settings, f"user:{user.name}", Limits(settings.user_rpm)).take()
        if wait:
            LIMITED.inc()
            raise HTTPException(
                429, "Too many questions. Wait a moment.", {"Retry-After": str(math.ceil(wait))}
            )

    def own_run(run_id: str, agent: Agent, user: User) -> None:
        # The same reply for "not yours" and "does not exist", so ids cannot be probed.
        if agent.owner(run_id) != user.name:
            raise UnknownRunError("There is no such run.")

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Something went wrong."}, 500)

    async def expected(_: Request, exc: Exception) -> JSONResponse:
        code = next((c for kind, c in _STATUS_CODES if isinstance(exc, kind)), 500)
        return JSONResponse({"detail": str(exc)}, code)

    for kind in (*USER_FACING, WorkflowError, ReportError):
        app.add_exception_handler(kind, expected)

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        """The web page. It holds no data: everything it shows needs an API key."""
        return _page_file("index.html")

    @app.get("/web/{name}", include_in_schema=False)
    def page_file(name: str) -> FileResponse:
        if name not in _PAGE_FILES:
            raise HTTPException(404, "Not found.")
        return _page_file(name)

    # Plain `def` endpoints: FastAPI runs them in threads, which suits blocking work.

    @app.get("/v1/me")
    def who_am_i(user: Caller) -> User:
        return user

    @app.post("/v1/questions")
    def ask(body: Question, user: Caller, agent: TheAgent) -> Outcome:
        within_limit(user)
        return agent.ask(body.question, actor=user.name, after=body.after)

    @app.get("/v1/runs/{run_id}")
    def show_run(run_id: str, user: Caller, agent: TheAgent) -> Outcome:
        """Where a run stands. Result rows are returned once and never stored."""
        own_run(run_id, agent, user)
        return agent.show(run_id)

    @app.post("/v1/runs/{run_id}/answer")
    def answer(run_id: str, body: Answer, user: Caller, agent: TheAgent) -> Outcome:
        own_run(run_id, agent, user)
        within_limit(user)
        return agent.answer(run_id, body.answer)

    @app.get("/v1/approvals")
    def list_approvals(user: Approver, agent: TheAgent) -> list[WaitingChange]:
        return [
            WaitingChange(
                run_id=a.run_id,
                requested_by=a.requested_by,
                sql=a.proposal.sql,
                params={p.name: p.value for p in a.proposal.params},
                approval=PendingApproval(
                    approval_id=str(a.approval_id),
                    expires_at=a.expires_at.isoformat(),
                    effects=a.proposal.effects,
                ),
            )
            for a in agent.approvals.pending(now())
        ]

    @app.post("/v1/approvals/{run_id}")
    def decide(run_id: str, body: Decision, user: Approver, agent: TheAgent) -> Outcome:
        # Anyone may withdraw their own request, but a change needs a second person.
        if body.approve and agent.owner(run_id) == user.name:
            raise HTTPException(403, "Somebody else has to approve your change.")
        return agent.decide(run_id, approved=body.approve, actor=user.name)

    @app.post("/v1/runs/{run_id}/report", status_code=201)
    def report_answer(run_id: str, body: NewReport, user: Caller, agent: TheAgent) -> Report:
        """Say that an answer is wrong."""
        own_run(run_id, agent, user)
        return reports.add(agent.show(run_id), by=user.name, reason=body.reason)

    @app.get("/v1/reports")
    def list_reports(user: Approver) -> list[Report]:
        return reports.waiting()

    @app.post("/v1/reports/{report_id}")
    def review_report(report_id: int, body: Review, user: Approver) -> Report:
        try:
            report = reports.get(report_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        if body.correct_sql is None:
            return reports.dismiss(report_id, by=user.name, note=body.note, now=now())
        if report.reported_by == user.name:
            raise HTTPException(403, "Somebody else has to confirm your report.")
        return reports.confirm(
            report_id, by=user.name, correct_sql=body.correct_sql, note=body.note, now=now()
        )

    @app.post("/v1/workflows", status_code=201)
    def save_workflow(body: NewWorkflow, user: Caller, agent: TheAgent) -> Workflow:
        own_run(body.run_id, agent, user)
        run = agent.show(body.run_id)
        if run.status is not Status.ANSWERED or not run.sql:
            raise WorkflowError("Only a question that was answered can be scheduled.")
        if run.earlier:
            # Its dates may come from the earlier question, and then they would never move on.
            raise WorkflowError("Ask this as one complete question, then schedule that.")
        return workflows.save(
            name=body.name,
            owner=user.name,
            question="\n".join([run.question, *(a.answer for a in run.answered)]),
            sql=run.sql,
            params=run.params,
            schedule=body.schedule,
            now=now(),
        )

    @app.get("/v1/workflows")
    def list_workflows(user: Caller) -> list[Workflow]:
        return workflows.owned_by(user.name)

    @app.get("/v1/workflows/{workflow_id}/results")
    def workflow_results(workflow_id: UUID, user: Caller) -> list[dict[str, Any]]:
        try:
            return workflows.results(workflow_id, user.name)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/v1/workflows/{workflow_id}/{action}")
    def change_workflow(workflow_id: UUID, action: str, user: Caller) -> Workflow:
        if action not in ("pause", "resume"):
            raise HTTPException(404, "Not found.")
        try:
            workflow = workflows.get(workflow_id, user.name)
            if action == "resume":
                return workflows.resume(workflow_id, user.name, now())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        workflows.pause(workflow.workflow_id, "Paused by its owner.")
        return workflows.get(workflow_id, user.name)

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        """For Prometheus. The proxy does not pass this path on to the outside."""
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/healthz")
    def healthy() -> dict[str, str]:
        """The process is up. Does not look at the databases: restarting would not fix them."""
        return {"status": "ok"}

    @app.get("/readyz")
    def ready() -> dict[str, str]:
        """Both databases answer, so this copy can take traffic."""
        try:
            with connect(settings, DbRole.READER) as conn:
                conn.execute("SELECT 1")
            with connect(settings, DbRole.CONTROL) as conn:
                conn.execute("SELECT 1")
        except (DatabaseUnavailableError, psycopg.Error) as exc:
            raise HTTPException(503, "A database is not reachable.") from exc
        return {"status": "ready"}

    return app
