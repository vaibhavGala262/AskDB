"""A wrong answer goes in, and a test question that catches it comes out."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from askkdb import cli
from askkdb.agent.state import Outcome, Status
from askkdb.config import DbRole, Settings
from askkdb.evaluation import EvalItem, Grade, evaluate
from askkdb.reports import Report, ReportError, ReportStore, as_yaml
from tests.conftest import make_agent, owner_sql, proposal, unclear
from tests.integration.test_api import Headers, ask, people, serve  # noqa: F401

pytestmark = pytest.mark.integration

ACTIVE = "SELECT count(*) FROM customers WHERE status = 'active'"
ALL = "SELECT count(*) FROM customers"
NOW = datetime(2026, 7, 1, tzinfo=UTC)


@pytest.fixture
def reports(seeded: Settings) -> ReportStore:
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        conn.execute("DELETE FROM reports")
    return ReportStore(seeded)


def wrong_answer(settings: Settings, sql: str = ACTIVE, **params: object) -> Outcome:
    return make_agent(settings, [proposal(sql, **params)]).ask("How many customers?", actor="ana")


def confirm(store: ReportStore, report: Report, sql: str = ALL) -> Report:
    return store.confirm(report.report_id, by="boss", correct_sql=sql, note="", now=NOW)


def test_a_reported_mistake_becomes_a_test_that_catches_it(
    seeded: Settings, reports: ReportStore
) -> None:
    report = reports.add(wrong_answer(seeded), by="ana", reason="inactive ones are missing")
    assert [r.report_id for r in reports.waiting()] == [report.report_id]
    confirm(reports, report)
    assert reports.waiting() == []

    [item] = [EvalItem.model_validate(i) for i in yaml.safe_load(as_yaml(reports.confirmed()))]
    same_mistake, fixed = proposal(ACTIVE), proposal(ALL)
    results = [
        evaluate([item], make_agent(seeded, [reply]), seeded)[0].grade
        for reply in (same_mistake, fixed)
    ]
    assert results == [Grade.WRONG, Grade.RIGHT]


def test_what_the_user_answered_is_part_of_the_test(seeded: Settings, reports: ReportStore) -> None:
    agent = make_agent(seeded, [unclear("Which?", "all", "active"), proposal(ACTIVE)])
    run = agent.answer(agent.ask("How many customers?", actor="ana").run_id, "1")
    item = confirm(reports, reports.add(run, by="ana", reason="I said all")).as_test()
    assert item.answer == "all"
    script = [unclear("Which?", "all", "active"), proposal(ALL)]
    assert evaluate([item], make_agent(seeded, script), seeded)[0].grade is Grade.RIGHT


def test_a_reviewer_may_use_datasets(seeded: Settings, reports: ReportStore) -> None:
    report = reports.add(wrong_answer(seeded), by="ana", reason="wrong")
    done = confirm(reports, report, "SELECT sum(net_amount) FROM completed_order_values")
    assert done.correct_sql and done.correct_sql.startswith("WITH completed_order_values AS")


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (ACTIVE, "same result"),
        ("SELECT count(*) AS total FROM customers WHERE status IN ('active')", "same result"),
        ("SELECT full_name FROM customers WHERE status = 'nothing'", "no rows"),
        ("DELETE FROM refunds", "has to be a SELECT"),
        ("SELECT email FROM customers", "does not work"),
        ("SELECT nothing FROM customers", "does not work"),
        ("SELECT pg_sleep(1)", "does not work"),
        ("not sql at all", "does not work"),
        ("SELECT a.order_id FROM order_items a, order_items b, order_items c", "does not work"),
    ],
)
def test_a_reviewer_can_be_wrong_too(
    seeded: Settings, reports: ReportStore, sql: str, message: str
) -> None:
    report = reports.add(wrong_answer(seeded), by="ana", reason="wrong")
    refunds = owner_sql(seeded, "SELECT count(*) FROM shop.refunds")
    with pytest.raises(ReportError, match=message):
        confirm(reports, report, sql)
    assert reports.get(report.report_id).decision is None
    assert owner_sql(seeded, "SELECT count(*) FROM shop.refunds") == refunds


def test_the_order_of_rows_can_be_the_mistake(seeded: Settings, reports: ReportStore) -> None:
    names = "SELECT name FROM products ORDER BY product_id"
    report = reports.add(wrong_answer(seeded, names), by="ana", reason="upside down")
    assert confirm(reports, report, f"{names} DESC").as_test().ordered


def test_an_answer_that_never_came_can_be_reported(seeded: Settings, reports: ReportStore) -> None:
    run = make_agent(seeded, [proposal(None, "No such data.")]).ask("customers?", actor="ana")
    assert run.status is Status.CANNOT_ANSWER
    assert confirm(reports, reports.add(run, by="ana", reason="there is")).correct_sql


def test_reported_values_are_compared_too(seeded: Settings, reports: ReportStore) -> None:
    run = wrong_answer(seeded, "SELECT count(*) FROM customers WHERE status = :s", s="active")
    report = reports.add(run, by="ana", reason="wrong")
    with pytest.raises(ReportError, match="same result"):
        confirm(reports, report, ACTIVE)


def test_only_finished_answers_once_and_with_a_reason(
    seeded: Settings, reports: ReportStore
) -> None:
    waiting = make_agent(seeded, [unclear("Which?", "a", "b")]).ask("anything", actor="ana")
    with pytest.raises(ReportError, match="finished"):
        reports.add(waiting, by="ana", reason="wrong")
    run = wrong_answer(seeded)
    with pytest.raises(ReportError, match="Say what"):
        reports.add(run, by="ana", reason="  ")
    reports.add(run, by="ana", reason="wrong")
    with pytest.raises(ReportError, match="already reported"):
        reports.add(run, by="ana", reason="wrong")


def test_the_first_decision_stands(seeded: Settings, reports: ReportStore) -> None:
    report = reports.add(wrong_answer(seeded), by="ana", reason="wrong")
    reports.dismiss(report.report_id, by="boss", note="It is right.", now=NOW)
    with pytest.raises(ReportError, match="already dismissed"):
        confirm(reports, report)
    assert reports.confirmed() == []


def test_reporting_over_http(
    serve: Callable[..., TestClient],  # noqa: F811
    people: dict[str, Headers],  # noqa: F811
    reports: ReportStore,
) -> None:
    client = serve(proposal(ACTIVE), proposal(ACTIVE))
    ana, ben, boss = people["ana"], people["ben"], people["boss"]
    path = f"/v1/runs/{ask(client, ana)['run_id']}/report"
    assert client.post(path, json={"reason": "wrong"}, headers=ben).status_code == 404
    made = client.post(path, json={"reason": "wrong"}, headers=ana)
    assert made.status_code == 201
    review = f"/v1/reports/{made.json()['report_id']}"
    # Only an approver sees reports, because they hold other people's questions.
    assert client.get("/v1/reports", headers=ana).status_code == 403
    assert client.post(review, json={"correct_sql": ALL}, headers=ana).status_code == 403
    assert len(client.get("/v1/reports", headers=boss).json()) == 1
    assert client.post(review, json={"correct_sql": ACTIVE}, headers=boss).status_code == 422
    done = client.post(review, json={"correct_sql": ALL, "note": "n"}, headers=boss).json()
    assert (done["decision"], done["decided_by"]) == ("confirmed", "boss")
    assert client.post("/v1/reports/999999", json={}, headers=boss).status_code == 404

    own = client.post(
        f"/v1/runs/{ask(client, boss)['run_id']}/report", json={"reason": "wrong"}, headers=boss
    ).json()
    review = f"/v1/reports/{own['report_id']}"
    assert client.post(review, json={"correct_sql": ALL}, headers=boss).status_code == 403
    assert client.post(review, json={}, headers=boss).json()["decision"] == "dismissed"


def test_reviewing_from_the_command_line(
    command_line: Settings, reports: ReportStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "EVAL_DIR", tmp_path)

    def run(*args: object, code: int = 0) -> str:
        result = CliRunner().invoke(cli.app, ["report", *map(str, args)])
        assert result.exit_code == code, result.output
        return result.output

    assert "no confirmed reports" in run("export")
    number = reports.add(wrong_answer(command_line), by="ana", reason="some are missing").report_id
    assert "some are missing" in run("list")
    assert "waiting" in run("show", number)
    assert "same result" in " ".join(run("confirm", number, ACTIVE, code=1).split())
    run("confirm", number, ALL, "--note", "count everybody")
    assert "already confirmed" in run("dismiss", number, code=1)
    assert "no such report" in run("show", 999999, code=1)
    run("export")
    [item] = yaml.safe_load((tmp_path / "reported.yaml").read_text("utf-8"))
    assert (item["question"], item["category"]) == ("How many customers?", "reported")
