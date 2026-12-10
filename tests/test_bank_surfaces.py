"""The bank through the command line, MCP and the HTTP service."""

from __future__ import annotations

import json
from contextlib import closing

from fastapi.testclient import TestClient

from daymark import Store, Tasks, cli, mcp
from daymark.api import create_app
from daymark.client import Client


def run(db, *argv, capsys):
    status = cli.main(["--db", db, "--as", "sam", *argv])
    out = capsys.readouterr().out
    return status, out


def call(tasks, name, read_only=False, **arguments):
    reply = mcp.handle(
        tasks,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        read_only=read_only,
    )
    return reply["result"] if "result" in reply else reply["error"]


def test_cli_bank_pick_list_keep_and_obviate(tmp_path, capsys):
    db = str(tmp_path / "bank.sqlite3")
    for title, id, minutes, priority in (("Round the corners", "round", 20, 3), ("Tidy docs", "docs", 90, 2)):
        assert run(db, "add", title, "--id", id, "--minutes", str(minutes), "--priority", str(priority), capsys=capsys)[0] == 0
    assert run(db, "add", "Blocker", "--id", "blocker", capsys=capsys)[0] == 0
    status, out = run(db, "bank", "round", "--recheck-after", "2099-01-01", "--about", "blocker", "--json", capsys=capsys)
    assert status == 0 and json.loads(out)["status"] == "parked"
    assert run(db, "bank", "docs", capsys=capsys)[0] == 0
    # Nothing banked shows in the working reads; the count is all that does.
    status, out = run(db, "ready", "--json", capsys=capsys)
    assert "round" not in out and "docs" not in out
    status, out = run(db, "agenda", "--json", capsys=capsys)
    assert json.loads(out)["banked"] == 2
    status, out = run(db, "bank", "pick", "--fit", "30", "--json", capsys=capsys)
    assert [x["id"] for x in json.loads(out)] == ["round"]
    status, out = run(db, "bank", "pick", "--json", capsys=capsys)
    assert [x["id"] for x in json.loads(out)] == ["docs", "round"]
    assert json.loads(run(db, "bank", "list", "--due", "--json", capsys=capsys)[1]) == []
    assert run(db, "done", "blocker", capsys=capsys)[0] == 0
    due = json.loads(run(db, "bank", "list", "--due", "--json", capsys=capsys)[1])
    assert [x["id"] for x in due] == ["round"] and "blocker" in due[0]["due_because"][0]
    assert run(db, "bank", "keep", "round", capsys=capsys)[0] == 0
    assert json.loads(run(db, "bank", "list", "--due", "--json", capsys=capsys)[1]) == []
    # Without a standing grant, obviate files a proposal and says so.
    status, out = run(db, "obviate", "docs", "--by", "https://example.test/commit/1", "--evidence", "Rewritten", capsys=capsys)
    assert status == 0 and "decider must accept" in out
    assert run(db, "actor", "add", "sam", "--type", "person", capsys=capsys)[0] == 0
    assert run(db, "grant", "add", "--scope", "bank.obviate", "--for", "sam", capsys=capsys)[0] == 0
    status, out = run(db, "obviate", "docs", "--by", "https://example.test/commit/1", "--evidence", "Rewritten", "--json", capsys=capsys)
    result = json.loads(out)
    assert status == 0 and result["status"] == "cancelled" and result["obviated"]["by"].endswith("/commit/1")
    status, out = run(db, "show", "docs", capsys=capsys)
    assert "obviated by https://example.test/commit/1" in out and "Rewritten" in out
    status, out = run(db, "bank", "round", "--recheck-after", "someday", capsys=capsys)
    assert status != 0
    assert run(db, "resume", "round", "--json", capsys=capsys)[0] == 0
    assert json.loads(run(db, "agenda", "--json", capsys=capsys)[1])["banked"] == 0


def test_cli_intake_and_triage_bank(tmp_path, capsys):
    db = str(tmp_path / "pm.sqlite3")
    assert run(db, "project", "add", "Widget", "--id", "widget", "--preset", "product", capsys=capsys)[0] == 0
    status, out = run(db, "intake", "Corner radius differs", "--project", "widget", "--bank", "--json", capsys=capsys)
    banked = json.loads(out)
    assert status == 0 and banked["bank"]["since"]
    status, out = run(db, "intake", "Another", "--project", "widget", "--json", capsys=capsys)
    other = json.loads(out)["id"]
    assert run(db, "triage", other, "--bank", "--json", capsys=capsys)[0] == 0
    rm = json.loads(run(db, "roadmap", "widget", "--json", capsys=capsys)[1])
    assert rm["triage"] == [] and rm["health"]["triage_count"] == 0
    assert json.loads(run(db, "bank", "list", "--json", capsys=capsys)[1]).__len__() == 2


def test_mcp_acts_and_views_and_read_only(tmp_path):
    store = Store(tmp_path / "mcp.sqlite3")
    tasks = Tasks(store, actor="courier")
    tasks.project("Widget", id="widget", preset="product")
    tasks.add("Round the corners", id="round", minutes=15, priority=2, project="widget")
    tasks.add("Lonely", id="lonely")

    banked = call(tasks, "daymark_act", action="bank", id="round", recheck_after="2099-01-01", about=["widget"])
    assert not banked.get("isError") and "parked" in banked["content"][0]["text"]
    intake = call(tasks, "daymark_act", action="intake", text="Banked from intake", project="widget", disposition="bank")
    assert not intake.get("isError")
    parked = call(tasks, "daymark_act", action="park", id="lonely", text="Not now")
    assert not parked.get("isError")
    new = call(tasks, "daymark_act", action="intake", text="Fresh", project="widget")
    fresh_id = new["content"][0]["text"].split()[0]
    assert not call(tasks, "daymark_act", action="triage", id=fresh_id, disposition="bank").get("isError")

    listed = call(tasks, "daymark_view", view="bank", json=True)["structuredContent"]
    assert listed["count"] == 3 and {x["id"] for x in listed["items"]} >= {"round"}
    picked = call(tasks, "daymark_view", view="bank", mode="pick", fit=30, json=True)["structuredContent"]
    assert [x["id"] for x in picked["items"]] == ["round"]
    assert call(tasks, "daymark_view", view="bank", mode="due", json=True)["structuredContent"]["count"] == 0
    kept = call(tasks, "daymark_act", action="bank_keep", id="round", text="Still fine")
    assert not kept.get("isError")

    proposal = call(tasks, "daymark_act", action="obviate", id="round", by="msg:thread-1", evidence="Dropped")
    assert not proposal.get("isError") and "decider must accept" in proposal["content"][0]["text"]
    refused = call(tasks, "daymark_act", action="obviate", id="round", by="msg:thread-1")
    assert refused["isError"] is True
    Tasks(store, actor="boss").actor_add("boss", type="person", id="boss")
    Tasks(store, actor="boss").grant_add("bank.obviate", grantee="courier")
    closed = call(tasks, "daymark_act", action="obviate", id="round", by="msg:thread-1", evidence="Dropped")
    assert not closed.get("isError") and "cancelled" in closed["content"][0]["text"]

    # A read-only session reads the bank and can write none of it.
    assert not call(tasks, "daymark_view", read_only=True, view="bank", json=True).get("isError")
    for action, extra in (("bank", {"id": "lonely"}), ("obviate", {"id": "lonely", "by": "x", "evidence": "y"})):
        denied = call(tasks, "daymark_act", read_only=True, action=action, **extra)
        assert "forbidden" in json.dumps(denied).lower() or denied.get("isError")
    assert tasks.show("lonely")["entity"]["status"] == "parked"


def test_http_reads_operations_and_grant_match():
    auth = {"agent-token": {"workspace": "lab", "principal": "courier"}, "lead-token": {"workspace": "lab", "principal": "lead"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        lead = Tasks(store, "lab", actor="lead")
        lead.actor_add("lead", type="person", id="lead")
        lead.add("Match the corners", id="round", minutes=10, priority=2)
        lead.add("Big job", id="big", minutes=240, priority=1)
        with Client("http://sample.invalid", "agent-token", transport=server._transport) as c:
            work = Tasks(c, "ignored", actor="courier")
            work.bank("round", recheck_after="2099-01-01")
            work.bank("big")
            assert work.agenda()["banked"] == 2
            assert [x["id"] for x in work.bank_list()] == ["round", "big"]
            assert work.bank_list(due=True) == []
            assert [x["id"] for x in work.bank_pick(fit=30)] == ["round"]
            assert [x["id"] for x in work.bank_pick()] == ["big", "round"]
            # No grant over HTTP: a proposal. Granted: direct, with the authenticated actor recorded.
            proposed = work.obviate("round", by="msg:1", evidence="Dropped")
            assert proposed["proposal"]["status"] == "proposed"
            lead.grant_add("bank.obviate", grantee="courier")
            closed = work.obviate("big", by="msg:2", evidence="Dropped too")
            assert closed["status"] == "cancelled" and closed["obviated"]["by_actor"] == "courier"
            assert work.agenda()["banked"] == 1
            # Another actor's grant is never visible through the match route.
        other = server.get("/v1/grants/match", params={"scope": "bank.obviate"}, headers={"Authorization": "Bearer lead-token"})
        assert other.json() == {"grant": None}
        mine = server.get("/v1/grants/match", params={"scope": "bank.obviate"}, headers={"Authorization": "Bearer agent-token"})
        assert mine.json()["grant"]["scope"] == "bank.obviate"
