"""`daymark triage` with no ID lists what awaits triage, oldest first, and never writes."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, cli, mcp
from daymark.api import create_app

NOW = datetime(2030, 5, 20, 12, 0, tzinfo=UTC)


def run(db, *argv, capsys):
    status = cli.main(["--db", db, "--as", "sam", *argv])
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def call(tasks, name, read_only=False, **arguments):
    reply = mcp.handle(
        tasks,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        read_only=read_only,
    )
    return reply["result"] if "result" in reply else reply["error"]


def backdate(store, id, stamp):
    """Daymark stamps creation itself, so a test that needs a fixed age rewrites the stored record."""
    (data,) = store.db.execute("SELECT data FROM daymark_entities WHERE workspace='default' AND id=?", (id,)).fetchone()
    record = {**json.loads(data), "created_at": stamp}
    store.db.execute("UPDATE daymark_entities SET data=? WHERE workspace='default' AND id=?", (json.dumps(record), id))
    store.db.commit()


def seed(store):
    """Three captures on fixed days across two projects, one banked, plus a task a person shelved."""
    tasks = Tasks(store, actor="sam", timezone="UTC", now=NOW)
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    # Captured out of age order, so the order asserted is by capture time and not by insertion.
    newest = tasks.intake("Sample dark mode", "widget", type="feature", op="w2")
    oldest = tasks.intake("Sample zoom bug", "widget", type="bug", source="chat:70:6", op="w1")
    middle = tasks.intake("Buy sample milk", "bare", op="b1")
    tasks.intake("Round the sample corners", "widget", bank=True, op="w3")
    tasks.add("Paint the sample fence", project="bare", id="fence")
    tasks.park("fence")
    backdate(store, oldest["id"], "2030-05-01T09:00:00+00:00")
    backdate(store, middle["id"], "2030-05-10T09:00:00+00:00")
    backdate(store, newest["id"], "2030-05-20T08:00:00+00:00")
    return tasks


def test_queue_is_oldest_first_with_project_type_source_and_age():
    with closing(Store(":memory:")) as store:
        tasks = seed(store)
        rows = tasks.triage_queue()
        assert [(r["title"], r["project_id"], r["type"], r["source"], r["age_days"]) for r in rows] == [
            ("Sample zoom bug", "widget", "bug", "chat:70:6", 19),
            ("Buy sample milk", "bare", None, None, 10),
            ("Sample dark mode", "widget", "feature", None, 0),
        ]
        assert set(rows[0]) == {"id", "title", "project_id", "type", "source", "stage", "version", "created_at", "age_days"}
        assert [r["title"] for r in tasks.triage_queue(project="bare")] == ["Buy sample milk"]
        assert len(rows) == tasks.agenda()["untriaged"] == tasks.orientation()["untriaged"]
        with pytest.raises(DomainError) as error:
            tasks.triage_queue(project="missing")
        assert error.value.code == "not_found"
        # A decision removes the row; the list itself changes nothing.
        head = store.head("default")
        tasks.triage_queue()
        assert store.head("default") == head
        tasks.triage(rows[0]["id"], accept=True)
        assert [r["title"] for r in tasks.triage_queue()] == ["Buy sample milk", "Sample dark mode"]


def test_cli_lists_without_an_id_and_keeps_the_disposition_form(tmp_path, capsys):
    db = str(tmp_path / "queue.sqlite3")
    # A read never creates a database.
    assert run(db, "triage", capsys=capsys)[0] == 6 and not (tmp_path / "queue.sqlite3").exists()
    assert run(db, "project", "add", "Bare", "--id", "bare", capsys=capsys)[0] == 0
    assert run(db, "triage", capsys=capsys)[:2] == (0, "Nothing is awaiting triage.\n")
    assert run(db, "project", "add", "Widget", "--id", "widget", "--preset", "product", capsys=capsys)[0] == 0
    first = json.loads(run(db, "intake", "Buy sample milk", "--project", "bare", "--json", capsys=capsys)[1])["id"]
    second = json.loads(run(db, "intake", "Sample zoom bug", "--project", "widget", "--type", "bug",
                            "--source", "chat:70:6", "--json", capsys=capsys)[1])["id"]
    status, out, _ = run(db, "triage", capsys=capsys)
    assert status == 0 and out.splitlines() == [
        f"{first}  Buy sample milk  [bare]  today",
        f"{second}  Sample zoom bug  [widget, bug, chat:70:6]  today",
        "2 awaiting triage, oldest first. Decide each: daymark triage ID --accept | --icebox | --dismiss | --bank",
    ]
    rows = json.loads(run(db, "triage", "--project", "widget", "--json", capsys=capsys)[1])
    assert [(r["id"], r["project_id"], r["type"], r["source"], r["age_days"]) for r in rows] == [
        (second, "widget", "bug", "chat:70:6", 0)
    ]
    before = json.loads(run(db, "activity", "--json", capsys=capsys)[1])
    assert run(db, "triage", capsys=capsys)[0] == 0
    assert json.loads(run(db, "activity", "--json", capsys=capsys)[1]) == before
    # A disposition without an ID is refused, not guessed; the ID form is unchanged.
    status, _, err = run(db, "triage", "--accept", capsys=capsys)
    assert status == 5 and "needs the ID" in err
    assert run(db, "triage", "--project", "missing", capsys=capsys)[0] == 3
    assert run(db, "triage", second, "--project", "widget", capsys=capsys)[0] == 5
    status, out, _ = run(db, "triage", second, "--accept", "--stage", "shaping", "--json", capsys=capsys)
    assert status == 0 and json.loads(out)["stage"] == "shaping"
    assert [r["id"] for r in json.loads(run(db, "triage", "--json", capsys=capsys)[1])] == [first]
    assert "1 awaiting triage (captured, undecided; daymark triage lists them)" in run(db, "agenda", capsys=capsys)[1]


def test_mcp_view_lists_the_queue_read_only():
    with closing(Store(":memory:")) as store:
        tasks = seed(store)
        text = call(tasks, "daymark_view", read_only=True, view="triage")
        assert not text.get("isError")
        lines = text["content"][0]["text"].splitlines()
        assert [line.split("  ")[1] for line in lines[:3]] == ["Sample zoom bug", "Buy sample milk", "Sample dark mode"]
        assert lines[0].endswith("[widget, bug, chat:70:6]  19d")
        assert "daymark_act triage id=ID" in lines[-1]
        data = call(tasks, "daymark_view", read_only=True, view="triage", project="bare", json=True)["structuredContent"]
        assert data["count"] == 1 and data["items"][0]["title"] == "Buy sample milk" and data["items"][0]["age_days"] == 10
        refused = call(tasks, "daymark_view", view="triage", id="bare")
        assert refused.get("isError") or "code" in refused


def test_http_route_and_client_agree_with_the_local_read():
    with closing(Store(":memory:")) as store:
        tasks = seed(store)
        local = tasks.triage_queue()
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http:
            headers = {"Authorization": "Bearer token"}
            reply = http.get("/v1/triage", params={"now": NOW.isoformat()}, headers=headers)
            assert reply.status_code == 200 and reply.json() == local
            assert http.get("/v1/triage").status_code == 401
            assert http.get("/v1/triage", params={"project": "missing"}, headers=headers).status_code == 404
            with Client("http://testserver", "token", transport=http._transport, read_only=True) as client:
                remote = Tasks(client, "default", timezone="UTC", now=NOW)
                assert remote.triage_queue() == local
                assert remote.triage_queue(project="bare") == tasks.triage_queue(project="bare")
