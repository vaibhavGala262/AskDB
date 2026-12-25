"""v4: approving a statement is not the same as approving its effects.

Between the preview and the approval, other people keep using the database, processes
crash and buttons get pressed twice.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from askkdb.agent.graph import Steps
from askkdb.agent.service import Agent, RunBusyError, UnknownRunError, open_agent
from askkdb.agent.state import Outcome, Status
from askkdb.approvals import ApprovalStore
from askkdb.config import DbRole, Settings
from askkdb.db import writes
from askkdb.llm.fake import FakeLLM
from tests.conftest import make_agent, owner_sql, proposal

pytestmark = pytest.mark.integration

# Three customers with a known status, no orders, and one subscription.
SETUP = """
INSERT INTO shop.customers (customer_id, full_name, email, country, status, created_at)
VALUES (9001, 'Test A', 'a@t', 'Testland', 'inactive', '2026-01-01'),
       (9002, 'Test B', 'b@t', 'Testland', 'inactive', '2026-01-01'),
       (9003, 'Test C', 'c@t', 'Testland', 'active',   '2026-01-01');
INSERT INTO shop.subscriptions (customer_id, plan, monthly_price, status, started_at)
VALUES (9001, 'pro', 49, 'active', '2026-01-01');
"""
DELETE = proposal(
    "DELETE FROM customers WHERE country = :c AND status = :s", c="Testland", s="inactive"
)
RAISE_PRICE = proposal(
    "UPDATE subscriptions SET monthly_price = monthly_price + 1 WHERE customer_id = :id", id=9001
)
PRICE = "SELECT monthly_price::int FROM shop.subscriptions WHERE customer_id = 9001"


@pytest.fixture
def testland(shop: Settings) -> Settings:
    owner_sql(shop, SETUP)
    return shop


def remaining(settings: Settings) -> list[int]:
    found = owner_sql(settings, "SELECT customer_id FROM shop.customers WHERE country = 'Testland'")
    return sorted(row[0] for row in found)


def request(agent: Agent) -> Outcome:
    outcome = agent.ask("remove inactive customers", actor="asker")
    assert outcome.status is Status.AWAITING_APPROVAL, outcome.message
    return outcome


def test_preview_changes_nothing_and_approval_applies(testland: Settings) -> None:
    agent = make_agent(testland, [DELETE])
    waiting = request(agent)
    assert waiting.approval is not None
    assert [key for key, _ in waiting.approval.effects.direct.rows] == ["9001", "9002"]
    assert remaining(testland) == [9001, 9002, 9003]

    done = agent.decide(waiting.run_id, approved=True, actor="boss")
    assert (done.status, done.message) == (Status.APPLIED, "2 rows deleted.")
    assert remaining(testland) == [9003]
    receipt = owner_sql(
        testland,
        "SELECT actor, row_count FROM askkdb.write_receipts WHERE approval_id = %s",
        waiting.approval.approval_id,
    )
    assert receipt == [("boss", 2)]


def test_rejecting_changes_nothing_and_is_final(testland: Settings) -> None:
    agent = make_agent(testland, [DELETE])
    run_id = request(agent).run_id
    assert agent.decide(run_id, approved=False, actor="boss").status is Status.REJECTED
    assert agent.decide(run_id, approved=True, actor="boss").status is Status.REJECTED
    assert remaining(testland) == [9001, 9002, 9003]


def test_linked_rows_are_disclosed(testland: Settings) -> None:
    approval = request(make_agent(testland, [DELETE])).approval
    assert approval is not None
    (linked,) = approval.effects.knock_on
    assert (linked.table, linked.action, len(linked.rows)) == ("subscriptions", "deleted", 1)


@pytest.mark.parametrize(
    "meanwhile",
    [
        # Still two inactive customers, but not the same two. Counting would miss it.
        """UPDATE shop.customers SET status = CASE customer_id WHEN 9001 THEN 'active'
           ELSE 'inactive' END WHERE customer_id IN (9001, 9003)""",
        # The same customers, but one was edited after the preview.
        "UPDATE shop.customers SET full_name = 'Renamed' WHERE customer_id = 9001",
        # One more customer now matches.
        "UPDATE shop.customers SET status = 'inactive' WHERE customer_id = 9003",
        # The same customers, but more would be lost through a linked table.
        """INSERT INTO shop.subscriptions (customer_id, plan, monthly_price, status, started_at)
           VALUES (9002, 'pro', 49, 'active', '2026-01-01')""",
    ],
    ids=["swapped rows", "edited row", "extra row", "extra linked row"],
)
def test_approval_is_void_if_the_effect_changed(testland: Settings, meanwhile: str) -> None:
    agent = make_agent(testland, [DELETE])
    waiting = request(agent)
    owner_sql(testland, meanwhile)
    done = agent.decide(waiting.run_id, approved=True, actor="boss")
    assert done.status is Status.STALE
    assert remaining(testland) == [9001, 9002, 9003]
    assert waiting.approval is not None
    assert not owner_sql(
        testland,
        "SELECT 1 FROM askkdb.write_receipts WHERE approval_id = %s",
        waiting.approval.approval_id,
    )


def test_a_row_that_appears_after_the_final_check_is_left_alone(
    testland: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gap between checking and changing, where a row lock would not help."""
    agent = make_agent(testland, [DELETE])
    run_id = request(agent).run_id

    def measure_then_someone_edits(*args: Any) -> writes.Effects:
        effects = real_measure(*args)
        owner_sql(
            testland, "UPDATE shop.customers SET status = 'inactive' WHERE customer_id = 9003"
        )
        return effects

    real_measure = writes._measure
    monkeypatch.setattr(writes, "_measure", measure_then_someone_edits)
    assert agent.decide(run_id, approved=True, actor="boss").status is Status.APPLIED
    assert remaining(testland) == [9003]


def test_unrelated_changes_do_not_void_it(testland: Settings) -> None:
    agent = make_agent(testland, [DELETE])
    waiting = request(agent)
    owner_sql(testland, "UPDATE shop.customers SET full_name = 'X' WHERE customer_id = 9003")
    done = agent.decide(waiting.run_id, approved=True, actor="boss")
    assert done.status is Status.APPLIED


def test_rows_locked_by_someone_else_do_not_hang(testland: Settings) -> None:
    agent = make_agent(testland, [DELETE])
    waiting = request(agent)
    with psycopg.connect(testland.conninfo(DbRole.OWNER)) as other:
        other.execute("UPDATE shop.customers SET full_name = 'X' WHERE customer_id = 9001")
        done = agent.decide(waiting.run_id, approved=True, actor="boss")
    assert (done.status, "in use" in done.message) == (Status.FAILED, True)
    assert remaining(testland) == [9001, 9002, 9003]


def test_approving_twice_applies_once(testland: Settings) -> None:
    agent = make_agent(testland, [RAISE_PRICE])
    run_id = request(agent).run_id
    for _ in range(2):
        assert agent.decide(run_id, approved=True, actor="boss").status is Status.APPLIED
    assert owner_sql(testland, PRICE) == [(50,)]


def test_two_people_approving_at_once_applies_once(testland: Settings) -> None:
    with open_agent(testland, FakeLLM([RAISE_PRICE])) as agent:
        run_id = request(agent).run_id

    def approve(name: str) -> str:
        with open_agent(testland, FakeLLM([])) as own_process:
            try:
                return own_process.decide(run_id, approved=True, actor=name).status
            except RunBusyError:
                return "busy"

    with ThreadPoolExecutor() as pool:
        statuses = list(pool.map(approve, ["ann", "bob"]))
    assert Status.APPLIED in statuses
    assert set(statuses) <= {Status.APPLIED, "busy"}
    assert owner_sql(testland, PRICE) == [(50,)]


def test_a_second_approver_is_told_to_wait(
    testland: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a lock they saw a half-saved run, and got an error for a change that worked."""
    entered, release = threading.Event(), threading.Event()
    finish = ApprovalStore.finish

    def slow(*args: Any) -> None:
        entered.set()
        assert release.wait(10)
        finish(*args)

    with open_agent(testland, FakeLLM([RAISE_PRICE])) as agent, ThreadPoolExecutor() as pool:
        run_id = request(agent).run_id
        monkeypatch.setattr(ApprovalStore, "finish", slow)
        first = pool.submit(agent.decide, run_id, approved=True, actor="ann")
        try:
            assert entered.wait(10)
            with pytest.raises(RunBusyError):
                agent.decide(run_id, approved=True, actor="bob")
            with pytest.raises(RunBusyError):
                agent.show(run_id)  # It has not failed, it is not finished yet.
        finally:
            release.set()
        assert first.result().status is Status.APPLIED
        assert agent.decide(run_id, approved=True, actor="bob").status is Status.APPLIED
    assert owner_sql(testland, PRICE) == [(50,)]


def test_a_waiting_change_survives_a_restart(testland: Settings) -> None:
    with open_agent(testland, FakeLLM([RAISE_PRICE])) as agent:
        run_id = request(agent).run_id
    with open_agent(testland, FakeLLM([])) as restarted:
        assert restarted.decide(run_id, approved=True, actor="boss").status is Status.APPLIED
    assert owner_sql(testland, PRICE) == [(50,)]


def test_a_crash_right_after_the_commit_does_not_repeat_the_change(
    testland: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_agent(testland, FakeLLM([RAISE_PRICE])) as agent:
        run_id = request(agent).run_id
        with monkeypatch.context() as patch:

            def die(*_: object) -> None:
                raise KeyboardInterrupt

            # The change is committed, but the run never gets to record that.
            patch.setattr(ApprovalStore, "finish", die)
            with pytest.raises(KeyboardInterrupt):
                agent.decide(run_id, approved=True, actor="boss")
    assert owner_sql(testland, PRICE) == [(50,)]

    # Even a schema change in between must not turn "applied" into "nothing changed".
    owner_sql(testland, "ALTER TABLE shop.products ADD COLUMN extra text")
    with open_agent(testland, FakeLLM([])) as restarted:
        done = restarted.decide(run_id, approved=True, actor="boss")
    assert (done.status, "Already applied" in done.message) == (Status.APPLIED, True)
    assert owner_sql(testland, PRICE) == [(50,)]


def test_a_crash_before_the_change_leaves_it_resumable(
    testland: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_agent(testland, FakeLLM([RAISE_PRICE])) as agent:
        run_id = request(agent).run_id
        with monkeypatch.context() as patch:

            def die(*_: object, **__: object) -> int:
                raise KeyboardInterrupt

            patch.setattr("askkdb.agent.graph.apply", die)
            with pytest.raises(KeyboardInterrupt):
                agent.decide(run_id, approved=True, actor="boss")
    assert owner_sql(testland, PRICE) == [(49,)]
    with open_agent(testland, FakeLLM([])) as restarted:
        assert restarted.decide(run_id, approved=True, actor="boss").status is Status.APPLIED
    assert owner_sql(testland, PRICE) == [(50,)]


def test_an_old_approval_expires(testland: Settings) -> None:
    clock = [datetime(2026, 7, 1, tzinfo=UTC)]
    agent = make_agent(testland, [DELETE], now=lambda: clock[0])
    run_id = request(agent).run_id
    clock[0] += timedelta(seconds=testland.approval_ttl_s)
    assert agent.decide(run_id, approved=True, actor="boss").status is Status.EXPIRED
    assert remaining(testland) == [9001, 9002, 9003]


def test_an_edited_approval_record_is_rejected(testland: Settings) -> None:
    agent = make_agent(testland, [DELETE])
    waiting = request(agent)
    with psycopg.connect(testland.conninfo(DbRole.CONTROL)) as conn:
        conn.execute(
            "UPDATE approvals SET proposal = jsonb_set(proposal, '{sql}', %s) WHERE run_id = %s",
            ['"DELETE FROM refunds"', waiting.run_id],
        )
    assert agent.decide(waiting.run_id, approved=True, actor="x").status is Status.STALE


def test_a_schema_change_voids_the_approval(testland: Settings) -> None:
    agent = make_agent(testland, [DELETE])
    run_id = request(agent).run_id
    owner_sql(testland, "ALTER TABLE shop.products ADD COLUMN extra text")
    assert agent.decide(run_id, approved=True, actor="boss").status is Status.STALE


def test_a_table_with_a_trigger_is_refused(testland: Settings) -> None:
    owner_sql(
        testland,
        """CREATE FUNCTION shop.t() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN OLD; END';
           CREATE TRIGGER sneaky BEFORE DELETE ON shop.subscriptions
           FOR EACH ROW EXECUTE FUNCTION shop.t()""",
    )
    # The trigger is on the linked table, not on the one the statement names.
    outcome = make_agent(testland, [DELETE]).ask("remove them", actor="asker")
    assert (outcome.status, "sneaky" in outcome.message) == (Status.FAILED, True)


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("DELETE FROM refunds", "336 rows"),
        ("UPDATE orders SET order_id = 99999 WHERE order_id = 1", "primary key"),
        ("DELETE FROM products WHERE product_id = 1", "foreign key"),
        ("UPDATE orders SET total_amount = -1 WHERE order_id = 1", "check constraint"),
    ],
)
def test_unsafe_changes_never_reach_a_person(shop: Settings, sql: str, message: str) -> None:
    outcome = make_agent(shop, [proposal(sql)]).ask("do it", actor="asker")
    assert (outcome.status, message in outcome.message) == (Status.FAILED, True), outcome.message


def test_adding_a_row(shop: Settings) -> None:
    insert = proposal(
        "INSERT INTO refunds (order_id, amount, reason, refunded_at)"
        " VALUES (:o, :a, :r, CAST(:t AS timestamptz))",
        o=1, a=5, r="damaged", t="2026-06-30",
    )  # fmt: skip
    agent = make_agent(shop, [insert])
    done = agent.decide(request(agent).run_id, approved=True, actor="boss")
    assert (done.status, done.message) == (Status.APPLIED, "1 row added.")
    assert owner_sql(shop, "SELECT count(*) FROM shop.refunds") == [(337,)]


def test_a_change_that_matches_nothing_needs_no_approval(shop: Settings) -> None:
    nothing = proposal("DELETE FROM refunds WHERE refund_id = -1")
    outcome = make_agent(shop, [nothing]).ask("remove it", actor="asker")
    assert (outcome.status, "nothing to change" in outcome.message) == (Status.ANSWERED, True)


def test_deciding_on_an_unknown_run_is_a_clear_error(seeded: Settings) -> None:
    with pytest.raises(UnknownRunError):
        make_agent(seeded, []).decide("nope", approved=True, actor="x")


def test_only_the_apply_step_can_write() -> None:
    """A map for reviewers: the one place that changes business data."""
    writers = [n for n, f in vars(Steps).items() if callable(f) and "apply" in f.__code__.co_names]
    assert writers == ["apply"]
