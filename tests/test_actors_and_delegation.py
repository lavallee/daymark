"""Tests for the actor directory, accountable/delegate split, whose_move, and 0.8.3 upgrade."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from daymark import DomainError, Store, Tasks
from daymark.cli import main
from daymark.store import SCHEMA
from daymark.views import whose_move

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)
FIXTURE_083 = Path(__file__).parent / "fixtures" / "daymark-0.8.3.sql"


def test_actor_directory_and_validation():
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="sam", now=NOW)
    sam = t.actor_add("Sam", type="person", id="sam", aliases=["sam-lead", "owner"], principal="sam@studio")
    bot = t.actor_add("Courier", type="agent", id="courier", aliases=["coord", "coord-lead"], principal="courier-bot")
    svc = t.actor_add("Indexer", type="service", id="indexer")

    assert sam["kind"] == "actor"
    assert sam["actor_type"] == "person"
    assert sam["aliases"] == ["sam-lead", "owner"]
    assert sam["messaging_principal"] == "sam@studio"

    assert [a["id"] for a in t.actors()] == ["courier", "indexer", "sam"]
    assert [a["id"] for a in t.actors(type="agent")] == ["courier"]
    assert [a["id"] for a in t.actors(type="service")] == ["indexer"]
    assert bot["actor_type"] == "agent"
    assert svc["actor_type"] == "service"

    # Duplicate aliases (case-insensitive) are refused.
    with pytest.raises(DomainError) as exc:
        t.actor_add("Dup", type="agent", aliases=["Alpha", "alpha"])
    assert exc.value.code == "invalid"

    # Actor-only fields cannot be set on tasks.
    with pytest.raises(DomainError) as exc:
        store.execute("studio", "op-bad-task", "create", {"id": "x", "kind": "task", "title": "T", "aliases": ["a"]}, expected_version=0)
    assert exc.value.code == "invalid"

    # delegate_id belongs only to tasks.
    with pytest.raises(DomainError) as exc:
        store.execute("studio", "op-bad-proj", "create", {"id": "p", "kind": "project", "title": "P", "delegate_id": "courier"}, expected_version=0)
    assert exc.value.code == "invalid"
    store.close()


def test_accountable_delegate_and_alias_resolution_in_inbox_and_ask():
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="sam", now=NOW)
    t.actor_add("Sam", type="person", id="sam", aliases=["owner-sam"], principal="sam-principal")
    t.actor_add("Courier", type="agent", id="courier", aliases=["coord-lead"], principal="courier-svc")
    t.project("Rollout", id="rollout", lead="owner-sam")

    # Assign accountable=Sam (via alias) and delegate=Courier (via messaging principal).
    task = t.add("Draft report", id="draft", project="rollout", assignee="owner-sam", delegate="courier-svc", move="agent")
    assert task["assignee_id"] == "sam"
    assert task["delegate_id"] == "courier"

    # Delegate sees delegated task in their inbox under any of their aliases.
    courier_inbox = t.inbox("coord-lead")
    assert courier_inbox["for"] == "courier"
    assert [x["id"] for x in courier_inbox["to_do"]] == ["draft"]

    # Accountable person sees person-move tasks in their project even when unassigned.
    t.add("Approve budget", id="budget", project="rollout", move="person")
    sam_inbox = t.inbox("sam-principal")
    assert sam_inbox["for"] == "sam"
    assert [x["id"] for x in sam_inbox["to_do"]] == ["budget"]

    # Asking an alias normalizes to canonical actor ID and delivers to inbox via any alias.
    t.ask("draft", "Include appendix?", to="owner-sam", options=["Yes", "No"], recommend=1)
    updated = t.get("draft")
    assert updated["metadata"]["daymark.question"]["to"] == "sam"
    sam_inbox2 = t.inbox("owner-sam")
    assert [q["id"] for q in sam_inbox2["to_answer"]] == ["draft"]

    # Mentions of any alias wake the actor.
    t.note("budget", "Checking with @coord-lead on timing")
    courier_after = t.inbox("courier", after=0)
    assert any(m["id"] == "budget" for m in courier_after["mentions"])
    store.close()


def test_whose_move_precedence_and_show():
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="sam", now=NOW)
    t.actor_add("Sam", type="person", id="sam")
    t.actor_add("Courier", type="agent", id="courier")
    proj = t.project("Rollout", id="rollout", lead="sam")

    # 1. Accountable + delegate with no explicit next_move -> delegate moves.
    task = t.add("Build feature", id="feat", project="rollout", assignee="sam", delegate="courier")
    assert whose_move(task, project=proj, now=NOW) == {"actor": "courier", "role": "delegate", "reason": "delegate"}
    ctx = t.show("feat")
    assert ctx["whose_move"] == {"actor": "courier", "role": "delegate", "reason": "delegate"}

    # 2. Explicit next_move=person shifts whose_move to accountable assignee.
    task = t.edit("feat", move="person")
    assert whose_move(task, project=proj, now=NOW) == {"actor": "sam", "role": "person", "reason": "next_move"}

    # 3. Claim overrides next_move (claim uses wall clock, so evaluate at claim time).
    task = t.claim("feat", minutes=30)
    assert whose_move(task, project=proj, now=datetime.now(UTC)) == {"actor": "sam", "role": "claim", "reason": "claimed"}

    # 4. Open question overrides everything else (and releases claim).
    t.ask("feat", "Ship now?", to="courier", options=["Yes", "Wait"])
    task = t.get("feat")
    assert whose_move(task, project=proj, now=NOW) == {"actor": "courier", "role": "answer", "reason": "question"}

    # 5. Waiting task reports waiting_on.
    w = t.add("Fix roof", id="roof")
    w = t.wait("roof", "roofer")
    assert whose_move(w, now=NOW) == {"actor": "roofer", "role": "wait", "reason": "waiting"}

    # 6. Proposed task reports project lead when unassigned.
    prop = t.propose("Try new layout", id="layout", project="rollout")
    assert whose_move(prop, project=proj, now=NOW) == {"actor": "sam", "role": "decide", "reason": "proposal"}

    # 7. Completed task has no whose_move.
    done_task = t.done("roof")
    assert whose_move(done_task, now=NOW) is None
    store.close()


def test_cli_actor_and_delegate(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("DAYMARK_TZ", "Europe/London")
    for name in ("DAYMARK_DB", "DAYMARK_WORKSPACE", "DAYMARK_ACTOR"):
        monkeypatch.delenv(name, raising=False)

    def run(*argv):
        status = main(list(argv))
        captured = capsys.readouterr()
        return status, captured.out, captured.err

    assert run("init")[0] == 0
    st, out, _ = run("actor", "add", "Sam", "--type", "person", "--id", "sam", "--alias", "lead")
    assert st == 0 and "sam" in out
    st, out, _ = run("actor", "add", "Courier", "--type", "agent", "--id", "courier", "--principal", "courier-bot")
    assert st == 0 and "courier" in out
    st, out, _ = run("actor", "list", "--type", "agent")
    assert st == 0 and "courier" in out and "sam" not in out

    st, out, _ = run("add", "Ship release", "--id", "ship", "--assignee", "lead", "--delegate", "courier-bot")
    assert st == 0
    st, out, _ = run("show", "ship")
    assert st == 0
    assert "assignee: sam" in out
    assert "delegate: courier" in out
    assert "whose move: courier (delegate, delegate)" in out


def test_0_8_3_database_upgrades_in_place(tmp_path):
    path = tmp_path / "from-0.8.3.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(FIXTURE_083.read_text())
    before = {row[0]: json.loads(row[1]) for row in db.execute("SELECT id, data FROM daymark_entities")}
    events_before = db.execute("SELECT count(*) FROM daymark_events").fetchone()[0]
    db.commit()
    db.close()

    # Path-owned upgrade
    store = Store(str(path))
    assert store.stored_schema() == SCHEMA
    for id, old in before.items():
        new = store.get(old["workspace"], id)
        assert new == {
            **old,
            "actor_type": None,
            "aliases": [],
            "messaging_principal": None,
            "delegate_id": None,
            "waiting_detail": None, "bank": None, "obviated": None,
            "actual_duration_minutes": None,
            "day_date": None,
            "capacity_minutes": None,
            "planned_task_ids": [],
        }
    assert store.db.execute("SELECT count(*) FROM daymark_events").fetchone()[0] == events_before
    store.close()

    # Caller-owned connection upgrade
    conn = sqlite3.connect(":memory:")
    conn.executescript(FIXTURE_083.read_text())
    conn.commit()
    s2 = Store(conn)
    assert s2.stored_schema() == SCHEMA
    conn.commit()
    s2.close()
    conn.close()
