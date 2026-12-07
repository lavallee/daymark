"""Tests for typed asks, autonomous standing grants, propose-only policy, and K5 anchors."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from daymark import DomainError, Store, Tasks
from daymark.cli import main

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_typed_ask_and_standing_grant_suppression():
    store = Store(":memory:")
    agent = Tasks(store, "studio", actor="courier", timezone="Europe/London", now=NOW)
    person = Tasks(store, "studio", actor="sam", timezone="Europe/London", now=NOW)
    agent.add("Publish patch", id="pub")

    # 1. Typed ask with response_kind, intent, end_state, and grant_scope.
    agent.ask(
        "pub",
        "Publish patch v1.2?",
        to="sam",
        options=["Approve", "Hold"],
        recommend=1,
        kind="approve",
        intent="Fixes login timeout",
        end_state="Release published and verified",
        grant_scope="publish:patch",
    )
    inbox = person.inbox("sam")
    assert len(inbox["to_answer"]) == 1
    item = inbox["to_answer"][0]
    assert item["response_kind"] == "approve"
    assert item["intent"] == "Fixes login timeout"
    assert item["end_state"] == "Release published and verified"
    assert item["grant_scope"] == "publish:patch"

    # 2. Answer with make_standing=True creates a visible, scoped standing grant.
    res = person.answer("pub", choice=1, make_standing=True)
    grant = res["standing_grant"]
    assert grant["scope"] == "publish:patch"
    assert grant["grantee"] == "courier"
    assert grant["response_kind"] == "approve"
    assert grant["active"] is True

    # 3. A subsequent matching ask is auto-approved and never blocks the inbox!
    agent.add("Publish patch 2", id="pub2")
    auto = agent.ask(
        "pub2",
        "Publish patch v1.3?",
        to="sam",
        kind="approve",
        grant_scope="publish:patch",
    )
    assert auto["auto_approved_by"] == grant["id"]
    assert auto["next_move"] is None
    assert person.inbox("sam")["to_answer"] == []
    assert any("Auto-approved under standing grant" in n["text"] for n in auto["notes"])

    # 4. Revoking the grant restores normal blocking asks.
    revoked = person.grant_revoke(grant["id"])
    assert revoked["active"] is False
    assert revoked["revoked_by"] == "sam"
    assert person.grants() == []
    assert len(person.grants(include_revoked=True)) == 1

    agent.add("Publish patch 3", id="pub3")
    blocked = agent.ask("pub3", "Publish patch v1.4?", to="sam", kind="approve", grant_scope="publish:patch")
    assert "auto_approved_by" not in blocked
    assert blocked["next_move"] == "answer"
    assert [q["id"] for q in person.inbox("sam")["to_answer"]] == ["pub3"]
    store.close()


def test_autonomous_agent_created_grants_and_propose_only_policy():
    store = Store(":memory:")
    agent = Tasks(store, "studio", actor="courier", timezone="Europe/London", now=NOW)
    person = Tasks(store, "studio", actor="sam", timezone="Europe/London", now=NOW)

    # Autonomy-first: agents may create visible, audited, revocable grants too.
    g = agent.grant_add("ci:rerun", grantee="courier", kind="approve", rationale="Routine CI reruns")
    assert g["granted_by"] == "courier"
    assert g["active"] is True
    assert [x["id"] for x in person.grants()] == [g["id"]]

    # Propose-only actor policy: junior-bot may propose, not create open tasks directly.
    person.set_propose_only(["junior-bot"])
    assert person.propose_only() == ["junior-bot"]
    junior = Tasks(store, "studio", actor="junior-bot", timezone="Europe/London", now=NOW)
    with pytest.raises(DomainError) as exc:
        junior.add("Direct task")
    assert exc.value.code == "forbidden"
    prop = junior.propose("Suggested task")
    assert prop["status"] == "proposed"
    store.close()


def test_k5_anchors_and_backward_lead_time_proposals():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    t.project("Move house", id="move")
    t.add("Moving day", id="day", project="move", is_milestone=True, due="2030-06-28")

    proposals = t.prepare("day", ["Book van:21d", "Pack kitchen:7d"])
    assert len(proposals) == 2
    assert all(p["status"] == "proposed" for p in proposals)
    assert all(p["project_id"] == "move" and p["milestone_id"] == "day" for p in proposals)
    assert proposals[0]["planned"]["date"] == "2030-06-07"
    assert proposals[1]["planned"]["date"] == "2030-06-21"

    # Re-running prepare on the same anchor refuses duplicate source_refs.
    with pytest.raises(DomainError) as exc:
        t.prepare("day", ["Book van:21d"])
    assert exc.value.code == "conflict"
    store.close()


def test_cli_grants_and_prepare(tmp_path, monkeypatch, capsys):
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
    st, out, _ = run("grant", "add", "--scope", "docs:sync", "--for", "courier", "--kind", "approve", "--id", "g1")
    assert st == 0 and "g1" in out and "active" in out
    st, out, _ = run("grant", "list")
    assert st == 0 and "docs:sync" in out
    st, out, _ = run("grant", "revoke", "g1")
    assert st == 0 and "revoked" in out

    assert run("add", "Launch", "--id", "launch", "--due", "2030-05-20")[0] == 0
    st, out, _ = run("prepare", "launch", "--step", "Draft notes:10d", "--step", "Dry run:3d")
    assert st == 0 and "Draft notes" in out and "Dry run" in out
