"""Tests for simple, idempotent agent registration across Python, CLI and MCP."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from daymark import DomainError, Store, Tasks
from daymark.cli import main
from daymark.mcp import TOOLS, handle

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_register_defaults_slug_principal_and_idempotency():
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="courier", now=NOW)

    first = t.register("Courier Bot")
    assert first["kind"] == "actor"
    assert first["id"] == "courier-bot"
    assert first["title"] == "Courier Bot"
    assert first["actor_type"] == "agent"
    assert first["messaging_principal"] == "courier-bot"
    assert first["version"] == 1

    # Repeating registration is a no-op and returns the same record.
    again = t.register("Courier Bot")
    assert again["id"] == "courier-bot"
    assert again["version"] == 1
    assert len(t.actors(type="agent")) == 1

    # Matching by display name or alias also returns the existing actor.
    by_slug = t.register("courier-bot")
    assert by_slug["id"] == "courier-bot"
    assert by_slug["version"] == 1

    # Explicitly adding aliases or changing principal updates the existing agent.
    updated = t.register("Courier Bot", aliases=["runner", "Runner"], principal="courier-svc")
    assert updated["id"] == "courier-bot"
    assert updated["aliases"] == ["runner"]
    assert updated["messaging_principal"] == "courier-svc"
    assert updated["version"] == 2

    # Subsequent calls preserve existing aliases and add only new ones.
    merged = t.register("Courier Bot", aliases=["helper"])
    assert merged["aliases"] == ["runner", "helper"]
    assert merged["messaging_principal"] == "courier-svc"
    assert merged["version"] == 3
    store.close()


def test_register_self_from_actor_and_refuses_anonymous_default():
    store = Store(":memory:")
    named = Tasks(store, "studio", actor="scout", now=NOW)
    me = named.register()
    assert me["id"] == "scout"
    assert me["title"] == "scout"
    assert me["actor_type"] == "agent"
    assert me["messaging_principal"] == "scout"

    # Generic default actor "agent" must name itself explicitly.
    anon = Tasks(store, "studio", actor="agent", now=NOW)
    with pytest.raises(DomainError) as exc:
        anon.register()
    assert exc.value.code == "invalid"
    assert any("daymark register" in detail for detail in exc.value.details)

    # Supplying --id alone uses the ID as the name too.
    by_id = anon.register(id="indexer", type="service")
    assert by_id["id"] == "indexer"
    assert by_id["title"] == "indexer"
    assert by_id["actor_type"] == "service"
    store.close()


def test_register_guards_people_non_actors_archived_and_type_mismatch():
    store = Store(":memory:")
    sam = Tasks(store, "studio", actor="sam", now=NOW)
    sam.actor_add("Sam", type="person", id="sam", aliases=["lead"])
    sam.project("Launch", id="launch")

    bot = Tasks(store, "studio", actor="helper", now=NOW)

    # Cannot register type="person" through register.
    with pytest.raises(DomainError) as exc:
        bot.register("Robin", type="person")
    assert exc.value.code == "invalid"

    # Cannot take an active person's ID or name.
    with pytest.raises(DomainError) as exc:
        bot.register("Sam")
    assert exc.value.code == "forbidden"

    # Cannot collide with a non-actor entity ID.
    with pytest.raises(DomainError) as exc:
        bot.register("Launch")
    assert exc.value.code == "conflict"
    assert any("--id" in detail for detail in exc.value.details)

    # Archived agent gives a clear unarchive hint.
    reg = bot.register("Scout")
    bot.archive(reg["id"])
    with pytest.raises(DomainError) as exc:
        bot.register("Scout")
    assert exc.value.code == "conflict"
    assert any("unarchive scout" in detail for detail in exc.value.details)

    # Type mismatch between agent and service is reported cleanly.
    bot.register("Indexer", type="service")
    with pytest.raises(DomainError) as exc:
        bot.register("Indexer", type="agent")
    assert exc.value.code == "conflict"
    assert any("actor identify indexer --type agent" in detail for detail in exc.value.details)
    store.close()


def test_register_op_replay_and_conflict():
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="scout", now=NOW)

    first = t.register("Scout", op="reg-1")
    replay = t.register("Scout", op="reg-1")
    assert replay["id"] == first["id"] == "scout"
    assert replay["version"] == 1

    # Different op when already registered still returns the existing agent cleanly.
    repeat = t.register("Scout", op="reg-2")
    assert repeat["id"] == "scout"
    assert repeat["version"] == 1

    # Reusing the same op for a different actor remains a conflict.
    with pytest.raises(DomainError) as exc:
        t.register("Other", op="reg-1")
    assert exc.value.code == "conflict"
    store.close()


def test_error_hints_guide_agents_to_register():
    store = Store(":memory:")
    sam = Tasks(store, "studio", actor="sam", now=NOW)
    sam.actor_add("Sam", type="person", id="sam")

    bot = Tasks(store, "studio", actor="helper", now=NOW)
    # Unknown assignee error points to daymark register.
    with pytest.raises(DomainError) as exc:
        bot.add("Draft notes", assignee="ghost")
    assert exc.value.code == "invalid"
    assert any("daymark register" in detail for detail in exc.value.details)

    # Non-person calling actor_add with default type="person" points to daymark register.
    with pytest.raises(DomainError) as exc:
        bot.actor_add("Helper")
    assert exc.value.code == "forbidden"
    assert any("daymark register" in detail for detail in exc.value.details)
    store.close()


def test_cli_register_and_idempotency(tmp_path, capsys):
    db = str(tmp_path / "reg.sqlite3")

    def run(*args):
        capsys.readouterr()
        code = main(["--db", db, "--workspace", "studio", *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    assert run("init")[0] == 0

    code, out, _ = run("register", "Scout", "--alias", "scout-bot", "--json")
    assert code == 0
    created = json.loads(out)
    assert created["id"] == "scout"
    assert created["actor_type"] == "agent"
    assert created["aliases"] == ["scout-bot"]
    assert created["messaging_principal"] == "scout"

    # Re-running the same CLI command succeeds idempotently.
    code, out, _ = run("register", "Scout", "--json")
    assert code == 0
    again = json.loads(out)
    assert again["id"] == "scout"
    assert again["version"] == 1

    # --as NAME register with no positional name registers itself.
    code, out, _ = run("--as", "runner", "register", "--json")
    assert code == 0
    self_reg = json.loads(out)
    assert self_reg["id"] == "runner"
    assert self_reg["actor_type"] == "agent"

    code, out, _ = run("actor", "list")
    assert code == 0
    assert "scout" in out and "runner" in out


def test_mcp_register_and_actors_view():
    assert len(json.dumps(TOOLS)) < 7200
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="scout", now=NOW)

    def call_tool(name, arguments):
        resp = handle(
            t,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        )
        assert not resp["result"].get("isError"), resp
        return resp["result"]

    # Register self via MCP using caller's actor name.
    res = call_tool("daymark_act", {"action": "register"})
    assert "scout" in res["content"][0]["text"]

    # Register a named agent with aliases and principal, then repeat idempotently.
    res2 = call_tool(
        "daymark_act",
        {"action": "register", "text": "Courier", "set": ["mail-bot"], "by": "courier-svc"},
    )
    assert "courier" in res2["content"][0]["text"]
    res3 = call_tool("daymark_act", {"action": "register", "text": "Courier"})
    assert "courier" in res3["content"][0]["text"]

    # List registered actors via MCP daymark_view (text and structured JSON).
    text_view = call_tool("daymark_view", {"view": "actors", "kind": "agent"})
    text = text_view["content"][0]["text"]
    assert "courier" in text and "scout" in text

    json_view = call_tool("daymark_view", {"view": "actors", "kind": "agent", "json": True})
    data = json_view["structuredContent"]
    assert sorted(item["id"] for item in data["items"]) == ["courier", "scout"]
    store.close()
