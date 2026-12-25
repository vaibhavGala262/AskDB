from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from askkdb.config import DbRole, Settings
from askkdb.identity import Role, UserStore
from askkdb.proposal import Param
from askkdb.workflows import (
    LEASE,
    MAX_ATTEMPTS,
    Schedule,
    Workflow,
    WorkflowError,
    WorkflowStore,
)
from tests.conftest import owner_sql

pytestmark = pytest.mark.integration

SQL = "SELECT count(*) AS n FROM orders WHERE completed_at >= :a AND completed_at < :b"
JUNE = [Param(name="a", value="2026-06-01"), Param(name="b", value="2026-07-01T00:00:00+00:00")]
SAVED_AT = datetime(2026, 5, 20, 12, tzinfo=UTC)
FIRST_OF_JUNE = datetime(2026, 6, 1, 6, 0, 30, tzinfo=UTC)


@pytest.fixture
def store(seeded: Settings) -> Iterator[WorkflowStore]:
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        conn.execute("TRUNCATE users CASCADE")
    UserStore(seeded).add("ana", Role.ANALYST)
    yield WorkflowStore(seeded)


def save(store: WorkflowStore, sql: str = SQL, params: list[Param] = JUNE) -> Workflow:
    return store.save(
        name="Completed orders",
        owner="ana",
        question="How many orders were completed last month?",
        sql=sql,
        params=params,
        schedule=Schedule(every="month"),
        now=SAVED_AT,
    )


@pytest.mark.parametrize(
    ("every", "now", "slot"),
    [
        ("day", "2026-07-01T06:00", "2026-07-01T06:00"),
        ("day", "2026-07-01T05:59", "2026-06-30T06:00"),
        ("week", "2026-07-01T09:00", "2026-06-29T06:00"),
        ("week", "2026-06-29T05:00", "2026-06-22T06:00"),
        ("month", "2026-07-15T00:00", "2026-07-01T06:00"),
        ("month", "2026-01-01T05:00", "2025-12-01T06:00"),
    ],
)
def test_schedule(every: str, now: str, slot: str) -> None:
    schedule = Schedule.model_validate({"every": every})
    assert schedule.latest_slot(datetime.fromisoformat(now)) == datetime.fromisoformat(slot)


def test_each_run_works_out_its_own_dates(store: WorkflowStore, seeded: Settings) -> None:
    """Saved about June, but the run on 1 June has to report May."""
    workflow = save(store)
    assert [(p.value, p.period, p.edge) for p in workflow.params] == [
        (None, "last month", "start"),
        (None, "last month", "end"),
    ]
    assert store.enqueue_due(FIRST_OF_JUNE) == 1
    assert store.run_next(FIRST_OF_JUNE)
    [job] = store.results(workflow.workflow_id, "ana")
    may = owner_sql(
        seeded,
        "SELECT count(*)::int FROM shop.orders"
        " WHERE completed_at >= '2026-05-01Z' AND completed_at < '2026-06-01Z'",
    )
    assert (job["status"], job["result"]["rows"]) == ("done", [list(may[0])])


@pytest.mark.parametrize(
    ("sql", "params"),
    [
        (SQL.replace(":a", "'2026-06-01'").replace(":b", "'2026-07-01'"), []),
        (SQL, [JUNE[0], Param(name="b", value="2026-06-30")]),
    ],
)
def test_dates_that_would_never_move_are_refused(
    store: WorkflowStore, sql: str, params: list[Param]
) -> None:
    with pytest.raises(WorkflowError, match="last month"):
        save(store, sql, params)


def test_a_slot_runs_once_however_many_workers_there_are(store: WorkflowStore) -> None:
    ids = [save(store).workflow_id for _ in range(5)]
    with ThreadPoolExecutor(4) as pool:
        created = list(pool.map(lambda _: store.enqueue_due(FIRST_OF_JUNE), range(4)))
        ran = list(pool.map(lambda _: store.run_next(FIRST_OF_JUNE), range(12)))
    assert (sum(created), sum(ran)) == (5, 5)
    for workflow_id in ids:
        [job] = store.results(workflow_id, "ana")
        assert (job["status"], job["attempts"]) == ("done", 1)


def test_an_outage_is_not_followed_by_a_flood(store: WorkflowStore) -> None:
    save(store)
    assert store.enqueue_due(FIRST_OF_JUNE + timedelta(days=150)) == 1


def test_a_crashed_workers_job_comes_back_but_not_for_ever(store: WorkflowStore) -> None:
    workflow = save(store)
    store.enqueue_due(FIRST_OF_JUNE)
    now = FIRST_OF_JUNE
    for _ in range(MAX_ATTEMPTS):
        assert store._claim(now) is not None  # claimed, then the worker dies
        assert store.run_next(now) is False  # nobody else takes it during the lease
        now += LEASE
    assert store.run_next(now)
    [job] = store.results(workflow.workflow_id, "ana")
    assert (job["status"], "stopped several times" in job["error"]) == ("failed", True)


def test_a_change_underneath_pauses_it_until_the_owner_agrees(
    store: WorkflowStore, shop: Settings
) -> None:
    workflow = save(store)
    owner_sql(shop, "ALTER TABLE shop.orders ADD COLUMN channel text")
    store.enqueue_due(FIRST_OF_JUNE)
    store.run_next(FIRST_OF_JUNE)
    [job] = store.results(workflow.workflow_id, "ana")
    assert (job["status"], job["result"]) == ("failed", None)
    assert "changed" in (store.get(workflow.workflow_id, "ana").paused_for or "")
    july = FIRST_OF_JUNE + timedelta(days=30)
    assert store.enqueue_due(july) == 0

    store.resume(workflow.workflow_id, "ana", FIRST_OF_JUNE + timedelta(hours=1))
    assert store.enqueue_due(july) == 1
    store.run_next(july)
    assert store.results(workflow.workflow_id, "ana")[0]["status"] == "done"


def test_it_stops_when_its_owner_loses_access(store: WorkflowStore, seeded: Settings) -> None:
    workflow = save(store)
    UserStore(seeded).disable("ana")
    store.enqueue_due(FIRST_OF_JUNE)
    store.run_next(FIRST_OF_JUNE)
    assert "access" in (store.get(workflow.workflow_id, "ana").paused_for or "")


def test_changes_cannot_be_scheduled(store: WorkflowStore) -> None:
    with pytest.raises(WorkflowError, match="not changes"):
        store.save(
            name="x",
            owner="ana",
            question="remove refunds",
            sql="DELETE FROM refunds WHERE refund_id = 1",
            params=[],
            schedule=Schedule(every="day"),
            now=SAVED_AT,
        )


def test_workflows_are_private(store: WorkflowStore) -> None:
    workflow = save(store)
    with pytest.raises(LookupError):
        store.results(workflow.workflow_id, "ben")
