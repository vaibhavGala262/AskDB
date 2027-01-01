import threading
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from askkdb.agent.service import RunBusyError, open_agent
from askkdb.api import create_app
from askkdb.config import DbRole, Settings
from askkdb.identity import Role, UserStore
from askkdb.llm.base import LLMRateLimitError, LLMRequest, LLMResponse, LLMUnavailableError
from askkdb.llm.fake import FakeLLM, ScriptStep
from tests.conftest import owner_sql, proposal, unclear

pytestmark = pytest.mark.integration

COUNT = proposal("SELECT count(*) AS n FROM customers")
DELETE = proposal("DELETE FROM refunds WHERE refund_id = :id", id=1)
ASK_FIRST = unclear("Which?", "a", "b")
Headers = dict[str, str]


@pytest.fixture
def people(seeded: Settings) -> dict[str, Headers]:
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        conn.execute("TRUNCATE users CASCADE")
        conn.execute("DELETE FROM approvals")
    store = UserStore(seeded)
    roles = {"ana": Role.ANALYST, "ben": Role.ANALYST, "boss": Role.APPROVER}
    return {n: {"Authorization": f"Bearer {store.add(n, r)}"} for n, r in roles.items()}


@pytest.fixture
def serve(seeded: Settings) -> Iterator[Callable[..., TestClient]]:
    opened: list[TestClient] = []

    def start(*script: ScriptStep) -> TestClient:
        client = TestClient(create_app(seeded, FakeLLM(script)), raise_server_exceptions=False)
        opened.append(client.__enter__())
        return opened[-1]

    yield start
    for client in opened:
        client.__exit__(None, None, None)


def ask(client: TestClient, who: Headers) -> dict[str, Any]:
    reply = client.post("/v1/questions", json={"question": "anything"}, headers=who)
    assert reply.status_code == 200, reply.text
    body: dict[str, Any] = reply.json()
    return body


def test_a_question_over_http(serve: Callable[..., TestClient], people: dict) -> None:
    client = serve(COUNT)
    body = ask(client, people["ana"])
    assert (body["status"], body["result"]["rows"]) == ("answered", [[500]])
    again = client.get(f"/v1/runs/{body['run_id']}", headers=people["ana"]).json()
    assert (again["status"], again["result"]) == ("answered", None)


def test_every_endpoint_needs_a_key(
    serve: Callable[..., TestClient], people: dict, seeded: Settings
) -> None:
    client = serve()
    paths = client.get("/openapi.json").json()["paths"]
    checked = 0
    for path, methods in paths.items():
        if path in ("/healthz", "/readyz"):
            continue
        for method in methods:
            for headers in ({}, {"Authorization": "Bearer askk_wrong"}):
                reply = client.request(method, path, headers=headers, json={})
                assert reply.status_code == 401, (method, path)
                checked += 1
    assert checked >= 18
    UserStore(seeded).disable("ana")
    assert client.get("/v1/workflows", headers=people["ana"]).status_code == 401


def test_other_peoples_runs_look_like_they_do_not_exist(
    serve: Callable[..., TestClient], people: dict
) -> None:
    client = serve(ASK_FIRST, COUNT)
    run_id = ask(client, people["ana"])["run_id"]
    for run in (run_id, "nonsense"):
        for reply in (
            client.get(f"/v1/runs/{run}", headers=people["ben"]),
            client.post(f"/v1/runs/{run}/answer", json={"answer": "1"}, headers=people["ben"]),
        ):
            assert (reply.status_code, reply.json()) == (404, {"detail": "There is no such run."})
    mine = client.post(f"/v1/runs/{run_id}/answer", json={"answer": "1"}, headers=people["ana"])
    assert mine.json()["status"] == "answered"


def test_a_change_needs_a_second_person(
    serve: Callable[..., TestClient], people: dict, shop: Settings
) -> None:
    client = serve(DELETE, DELETE)
    run_id = ask(client, people["ana"])["run_id"]
    yes = {"approve": True}
    assert client.get("/v1/approvals", headers=people["ana"]).status_code == 403
    refused = client.post(f"/v1/approvals/{run_id}", json=yes, headers=people["ana"])
    assert refused.status_code == 403

    own = ask(client, people["boss"])["run_id"]
    assert client.post(f"/v1/approvals/{own}", json=yes, headers=people["boss"]).status_code == 403
    withdrawn = client.post(f"/v1/approvals/{own}", json={"approve": False}, headers=people["boss"])
    assert withdrawn.json()["status"] == "rejected"

    [waiting] = client.get("/v1/approvals", headers=people["boss"]).json()
    assert (waiting["run_id"], waiting["requested_by"]) == (run_id, "ana")
    done = client.post(f"/v1/approvals/{run_id}", json=yes, headers=people["boss"])
    assert done.json()["status"] == "applied"
    receipt = owner_sql(shop, "SELECT count(*) FROM shop.refunds WHERE refund_id = 1")
    assert receipt == [(0,)]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMRateLimitError("busy"), 429),
        (LLMUnavailableError("down"), 502),
        (RuntimeError("secret detail"), 500),
    ],
)
def test_failures_have_honest_status_codes(
    serve: Callable[..., TestClient], people: dict, error: Exception, code: int
) -> None:
    reply = serve(error).post("/v1/questions", json={"question": "x"}, headers=people["ana"])
    assert reply.status_code == code
    assert "secret" not in reply.text


def test_bad_input_is_rejected(serve: Callable[..., TestClient], people: dict) -> None:
    client = serve()
    for question in ("  ", "x" * 1001):
        reply = client.post("/v1/questions", json={"question": question}, headers=people["ana"])
        assert reply.status_code == 422


def test_ready_only_when_the_databases_answer(
    seeded: Settings, serve: Callable[..., TestClient]
) -> None:
    client = serve()
    assert client.get("/readyz").status_code == 200
    broken = create_app(
        seeded.model_copy(update={"db_port": 1, "connect_timeout_s": 1}), FakeLLM([])
    )
    unreachable = TestClient(broken)  # without its start-up, which also needs the database
    assert unreachable.get("/healthz").status_code == 200
    assert unreachable.get("/readyz").status_code == 503


def test_a_double_click_does_not_call_the_model_twice(seeded: Settings) -> None:
    entered, release = threading.Event(), threading.Event()

    class Slow(FakeLLM):
        def complete(self, request: LLMRequest) -> LLMResponse:
            if "User answered" in request.messages[1].content:
                entered.set()
                assert release.wait(10)
            return super().complete(request)

    llm = Slow([ASK_FIRST, COUNT])
    with open_agent(seeded, llm) as agent:
        run_id = agent.ask("anything", actor="t").run_id
        first = threading.Thread(target=agent.answer, args=(run_id, "1"))
        first.start()
        assert entered.wait(10)
        with pytest.raises(RunBusyError):
            agent.answer(run_id, "1")
        release.set()
        first.join()
        assert agent.show(run_id).status == "answered"
    assert len(llm.requests) == 2


def test_keys_are_not_stored(seeded: Settings, people: dict) -> None:
    key = people["ana"]["Authorization"].removeprefix("Bearer ")
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        rows = conn.execute("SELECT u::text FROM users u").fetchall()
    assert rows and key not in str(rows)


def test_the_web_page_is_public_but_its_data_is_not(
    serve: Callable[..., TestClient], people: dict
) -> None:
    client = serve()
    page = client.get("/")
    assert page.status_code == 200 and "AskkDb" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert client.get("/web/app.js").status_code == 200
    assert client.get("/web/app.css").status_code == 200
    assert client.get("/web/other.py").status_code == 404
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/me", headers=people["boss"]).json() == {
        "name": "boss",
        "role": "approver",
    }
