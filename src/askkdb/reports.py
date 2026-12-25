"""Wrong answers that people report, and how they become test questions.

Nothing here teaches the agent anything by itself. If a report changed a definition or a
prompt directly, one mistaken or malicious user could change what "revenue" means for
everybody. So a reviewer has to show the right query, and the only thing that comes out is a
test question. The fix is then an ordinary code change that has to pass every other question.
"""

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, LiteralString

import yaml
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from askkdb.agent.state import Outcome, Status
from askkdb.config import DbRole, Settings
from askkdb.db.connection import Conn, connect
from askkdb.db.executor import QueryError, QueryResult, check_cost, run_query
from askkdb.db.introspect import read_schema
from askkdb.evaluation import EvalItem, results_match
from askkdb.proposal import Param, bind
from askkdb.safety.policy import Kind, PolicyViolationError, review
from askkdb.semantic.layer import SemanticLayer, load_definitions

# Finished without changing data. A wrong change is undone by another change, not by a report.
_REPORTABLE = (Status.ANSWERED, Status.CANNOT_ANSWER, Status.REFUSED, Status.FAILED)
_MAX_ROWS = 10_000


class ReportError(ValueError):
    """The request cannot be done. The message is safe to show."""


class Report(BaseModel):
    report_id: int
    run_id: str
    reported_by: str
    reason: str
    earlier: list[str] = []
    question: str
    replies: list[str]
    sql: str
    params: list[Param]
    created_at: datetime
    decision: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    note: str = ""
    correct_sql: str | None = None
    ordered: bool = False

    def as_test(self) -> EvalItem:
        if self.correct_sql is None:
            raise ReportError("Only a confirmed report can become a test question.")
        return EvalItem(
            id=f"reported-{self.report_id:03}",
            category="reported",
            earlier=self.earlier,
            question=self.question,
            gold_sql=self.correct_sql,
            ordered=self.ordered,
            answer="; ".join(self.replies) or None,
        )


class ReportStore:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _connect(self) -> AbstractContextManager[Conn]:
        return connect(self._settings, DbRole.CONTROL)

    def add(self, run: Outcome, *, by: str, reason: str) -> Report:
        if run.status not in _REPORTABLE:
            raise ReportError("Only a finished answer can be reported.")
        reason = reason.strip()
        if not reason:
            raise ReportError("Say what is wrong with the answer.")
        with self._connect() as conn, conn.cursor(row_factory=class_row(Report)) as cursor:
            cursor.execute(
                """INSERT INTO reports (run_id, reported_by, reason, earlier, question,
                                        replies, sql, params)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING *""",
                [
                    run.run_id,
                    by,
                    reason,
                    Jsonb(run.earlier.questions if run.earlier else []),
                    run.question,
                    Jsonb([a.answer for a in run.answered]),
                    run.sql,
                    Jsonb([p.model_dump() for p in run.params]),
                ],
            )
            report = cursor.fetchone()
        if report is None:
            raise ReportError("This answer was already reported.")
        return report

    def _read(self, sql: LiteralString, *values: Any) -> list[Report]:
        with self._connect() as conn, conn.cursor(row_factory=class_row(Report)) as cursor:
            cursor.execute(sql, values)
            return cursor.fetchall()

    def get(self, report_id: int) -> Report:
        found = self._read("SELECT * FROM reports WHERE report_id = %s", report_id)
        if not found:
            raise LookupError("There is no such report.")
        return found[0]

    def waiting(self) -> list[Report]:
        return self._read("SELECT * FROM reports WHERE decision IS NULL ORDER BY report_id")

    def confirmed(self) -> list[Report]:
        return self._read("SELECT * FROM reports WHERE decision = 'confirmed' ORDER BY report_id")

    def dismiss(self, report_id: int, *, by: str, note: str, now: datetime) -> Report:
        """The answer was right, or the question had no right answer."""
        return self._decide(report_id, "dismissed", by=by, note=note, now=now)

    def confirm(
        self, report_id: int, *, by: str, correct_sql: str, note: str, now: datetime
    ) -> Report:
        """The answer was wrong, and this query gives the right one.

        A reviewer can be mistaken too, so the query has to prove itself: it runs under the
        same rules as any other, and its result has to differ from what the user was given.
        """
        report = self.get(report_id)
        sql, right = self._run(correct_sql)
        if not right.rows:
            raise ReportError("This query returns no rows, so a test could not check anything.")
        if right.truncated:
            raise ReportError("This query returns too many rows to compare.")
        ordered = False
        given = self._given(report)
        if given is not None and results_match(right.rows, given.rows):
            if results_match(right.rows, given.rows, ordered=True):
                raise ReportError(
                    "This query gives the same result as the reported answer. Either the answer "
                    "was right, or this query has the same mistake."
                )
            ordered = True
        return self._decide(
            report_id, "confirmed", by=by, note=note, now=now, correct_sql=sql, ordered=ordered
        )

    def _run(self, sql: str) -> tuple[str, QueryResult]:
        """Run a reviewer's query. It may use datasets, but may do nothing the agent may not."""
        try:
            with connect(self._settings, DbRole.READER) as conn:
                layer = SemanticLayer.bind(load_definitions(), read_schema(conn), conn)
                verdict = review(sql, layer.queryable)
                if verdict.kind is not Kind.READ:
                    raise ReportError("The right answer has to be a SELECT.")
                # Datasets are written out, so a later change to one cannot move the target.
                full = layer.expand(verdict.sql, verdict.tables)
                check_cost(conn, full, None, self._settings.max_plan_cost)
                return full, run_query(conn, full, None, self._settings, max_rows=_MAX_ROWS)
        except (PolicyViolationError, QueryError) as exc:
            raise ReportError(f"This query does not work: {exc}") from exc

    def _given(self, report: Report) -> QueryResult | None:
        """What the reported query returns today. Results are never stored."""
        if not report.sql:
            return None
        try:
            with connect(self._settings, DbRole.READER) as conn:
                verdict = review(report.sql, read_schema(conn))
                if verdict.kind is not Kind.READ:
                    return None
                statement, values = bind(verdict.sql, report.params)
                return run_query(conn, statement, values, self._settings, max_rows=_MAX_ROWS)
        except (PolicyViolationError, QueryError):
            return None  # It did not work then either, or the schema has changed.

    def _decide(
        self,
        report_id: int,
        decision: str,
        *,
        by: str,
        note: str,
        now: datetime,
        correct_sql: str | None = None,
        ordered: bool = False,
    ) -> Report:
        """The first decision stands, as it does for approvals."""
        with self._connect() as conn:
            done = conn.execute(
                """UPDATE reports SET decision = %s, decided_by = %s, decided_at = %s, note = %s,
                                      correct_sql = %s, ordered = %s
                   WHERE report_id = %s AND decision IS NULL""",
                [decision, by, now, note, correct_sql, ordered, report_id],
            ).rowcount
        report = self.get(report_id)
        if not done:
            raise ReportError(f"This report was already {report.decision}.")
        return report


def as_yaml(reports: list[Report]) -> str:
    """The confirmed reports as an evaluation set."""
    header = (
        "# Wrong answers that users reported and a reviewer confirmed.\n"
        "# Written by `askkdb report export`. Read it before you commit it: the questions are\n"
        "# in the users' own words.\n"
    )
    items = [r.as_test().model_dump(mode="json", exclude_defaults=True) for r in reports]
    return header + yaml.safe_dump(items, sort_keys=False, allow_unicode=True, width=100)
