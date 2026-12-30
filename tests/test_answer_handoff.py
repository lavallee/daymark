"""Answer handoff: default return to asker and optional reassign (--to ACTOR)."""

import json

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks
from daymark.api import create_app
from daymark.cli import main
from daymark.client import Client
from daymark.mcp import TOOLS, call
from daymark.views import whose_move


@pytest.fixture
def store():
    db = Store(":memory:")
    try:
        yield db
    finally:
        db.close()


def _setup_team(store):
    lead = Tasks(store, "w", actor="owner")
    lead.actor_add("Owner", id="owner", type="person")
    lead.actor_add("Peer", id="peer", type="person")
    lead.register("Helper A", id="helper-a")
    lead.register("Helper B", id="helper-b")
    lead.project("Unlocks", id="unlocks", assignee="owner")
    return (
        lead,
        Tasks(store, "w", actor="peer"),
        Tasks(store, "w", actor="helper-a"),
        Tasks(store, "w", actor="helper-b"),
    )


def test_default_answer_returns_move_and_unassigned_task_to_agent_asker(store):
    owner, _peer, helper_a, _helper_b = _setup_team(store)
    proj = owner.get("unlocks")
    helper_a.add("Decide adapter ownership", id="decide-1", project="unlocks", move="person")
    helper_a.ask(
        "decide-1",
        "Should Helper A own the adapter?",
        to="owner",
        options=["Yes, build and maintain", "Build only"],
        recommend=1,
    )
    assert whose_move(owner.get("decide-1"), project=proj) == {
        "actor": "owner",
        "role": "answer",
        "reason": "question",
    }

    answered = owner.answer("decide-1", choice=1)
    assert answered["next_move"] == "agent"
    assert answered["assignee_id"] == "helper-a"
    assert whose_move(answered, project=proj) == {
        "actor": "helper-a",
        "role": "agent",
        "reason": "next_move",
    }
    owner_inbox = owner.inbox()
    assert [t["id"] for t in owner_inbox["to_answer"]] == []
    assert [t["id"] for t in owner_inbox["to_do"]] == []
    helper_inbox = helper_a.inbox()
    assert [t["id"] for t in helper_inbox["answered"]] == ["decide-1"]
    assert [t["id"] for t in helper_inbox["to_do"]] == ["decide-1"]


def test_default_answer_reassigns_person_assigned_task_to_asker(store):
    owner, _peer, helper_a, _helper_b = _setup_team(store)
    proj = owner.get("unlocks")
    helper_a.add(
        "Approve deployment window",
        id="deploy-1",
        project="unlocks",
        assignee="owner",
        move="person",
    )
    helper_a.ask("deploy-1", "Ship tonight?", to="owner", options=["Yes", "Wait"])
    answered = owner.answer("deploy-1", choice=1)
    assert answered["next_move"] == "agent"
    assert answered["assignee_id"] == "helper-a"
    assert whose_move(answered, project=proj) == {
        "actor": "helper-a",
        "role": "agent",
        "reason": "next_move",
    }


def test_default_answer_preserves_existing_agent_assignment(store):
    owner, _peer, helper_a, _helper_b = _setup_team(store)
    helper_a.add(
        "Run migration",
        id="mig-1",
        assignee="helper-b",
        delegate="helper-b",
        move="agent",
    )
    helper_a.ask("mig-1", "Use dry run first?", to="owner", options=["Yes", "No"])
    answered = owner.answer("mig-1", choice=1)
    assert answered["next_move"] == "agent"
    assert answered["assignee_id"] == "helper-b"
    assert answered["delegate_id"] == "helper-b"
    assert whose_move(answered) == {
        "actor": "helper-b",
        "role": "agent",
        "reason": "next_move",
    }


def test_default_answer_returns_to_person_asker(store):
    owner, _peer, helper_a, _helper_b = _setup_team(store)
    owner.add("Confirm invoice total", id="inv-1", assignee="helper-a", move="agent")
    owner.ask("inv-1", "What is the exact total?", to="helper-a")
    answered = helper_a.answer("inv-1", "420 EUR")
    assert answered["next_move"] == "person"
    assert answered["assignee_id"] == "owner"
    assert whose_move(answered) == {
        "actor": "owner",
        "role": "person",
        "reason": "next_move",
    }


def test_answer_explicit_to_reassigns_to_agent_or_person(store):
    owner, _peer, helper_a, helper_b = _setup_team(store)
    proj = owner.get("unlocks")

    helper_a.add("Build adapter", id="t-agent", project="unlocks", delegate="helper-a", move="person")
    helper_a.ask("t-agent", "Who should build it?", to="owner", options=["Helper A", "Helper B"])
    handed = owner.answer("t-agent", choice=2, to="helper-b", op="ans-agent")
    assert handed["next_move"] == "agent"
    assert handed["assignee_id"] == "helper-b"
    assert handed["delegate_id"] is None
    assert whose_move(handed, project=proj) == {
        "actor": "helper-b",
        "role": "agent",
        "reason": "next_move",
    }
    assert [t["id"] for t in helper_b.inbox()["to_do"]] == ["t-agent"]
    # Exact replay succeeds; changing `to` on the same op fails with conflict.
    assert owner.answer("t-agent", choice=2, to="helper-b", op="ans-agent") == handed
    with pytest.raises(DomainError) as conflict:
        owner.answer("t-agent", choice=2, to="helper-a", op="ans-agent")
    assert conflict.value.code == "conflict"

    # Reassign to another person.
    helper_a.add("Legal sign-off", id="t-person", project="unlocks", move="person")
    helper_a.ask("t-person", "Should Peer review this?", to="owner", options=["Yes", "No"])
    handed_person = owner.answer("t-person", choice=1, to="peer")
    assert handed_person["next_move"] == "person"
    assert handed_person["assignee_id"] == "peer"
    assert whose_move(handed_person, project=proj) == {
        "actor": "peer",
        "role": "person",
        "reason": "next_move",
    }


def test_answer_to_validation(store):
    owner, _peer, helper_a, _helper_b = _setup_team(store)
    helper_a.add("Check target", id="t-val", move="person")
    helper_a.ask("t-val", "Proceed?", to="owner")
    with pytest.raises(DomainError) as blank:
        owner.answer("t-val", "Yes", to="   ")
    assert blank.value.code == "invalid"
    with pytest.raises(DomainError) as unknown:
        owner.answer("t-val", "Yes", to="nonexistent-actor")
    assert unknown.value.code == "invalid"


def test_answer_handoff_cli(tmp_path, capsys):
    db = str(tmp_path / "t.sqlite3")

    def run(*args, actor=None):
        prefix = ["--db", db] + (["--as", actor] if actor else [])
        code = main(prefix + list(args))
        return code, capsys.readouterr()

    assert run("init")[0] == 0
    assert run("actor", "add", "Owner", "--id", "owner", "--type", "person")[0] == 0
    assert run("register", "Helper A", "--id", "helper-a")[0] == 0
    assert run("register", "Helper B", "--id", "helper-b")[0] == 0
    assert run("project", "add", "Unlocks", "--id", "unlocks", "--lead", "owner")[0] == 0

    # Default handoff back to asker.
    assert run("add", "Decide scope", "--id", "cli-1", "--project", "unlocks", "--move", "person", actor="helper-a")[0] == 0
    assert run("ask", "cli-1", "Keep in scope?", "--to", "owner", "--option", "Yes", "--option", "No", actor="helper-a")[0] == 0
    code, out = run("answer", "cli-1", "--choice", "1", "--json", actor="owner")
    assert code == 0
    data = json.loads(out.out)
    assert data["next_move"] == "agent"
    assert data["assignee_id"] == "helper-a"

    # Explicit --to reassigns to helper-b.
    assert run("add", "Build tool", "--id", "cli-2", "--project", "unlocks", "--move", "person", actor="helper-a")[0] == 0
    assert run("ask", "cli-2", "Who builds?", "--to", "owner", "--option", "A", "--option", "B", actor="helper-a")[0] == 0
    code, out = run("answer", "cli-2", "--choice", "2", "--to", "helper-b", "--json", actor="owner")
    assert code == 0
    data = json.loads(out.out)
    assert data["next_move"] == "agent"
    assert data["assignee_id"] == "helper-b"

    # Unknown --to fails with exit code 5 (invalid).
    assert run("add", "Bad handoff", "--id", "cli-3", "--move", "person", actor="helper-a")[0] == 0
    assert run("ask", "cli-3", "Ready?", "--to", "owner", actor="helper-a")[0] == 0
    code, _ = run("answer", "cli-3", "Yes", "--to", "ghost", actor="owner")
    assert code == 5


def test_answer_handoff_http_api(store):
    local = Tasks(store, "w", actor="owner")
    local.actor_add("Owner", id="owner", type="person")
    local.register("Helper A", id="helper-a")
    local.register("Helper B", id="helper-b")
    local.project("Unlocks", id="unlocks", assignee="owner")
    app = create_app(
        store,
        {
            "tok-owner": {"workspace": "w", "principal": "owner"},
            "tok-a": {"workspace": "w", "principal": "helper-a"},
            "tok-b": {"workspace": "w", "principal": "helper-b"},
        },
    )
    with TestClient(app) as http:
        def tasks(token):
            return Tasks(Client("http://testserver", token, transport=http._transport), "w")

        owner, helper_a, _helper_b = tasks("tok-owner"), tasks("tok-a"), tasks("tok-b")

        # Default return to asker over HTTP.
        helper_a.add("Decide route", id="http-1", project="unlocks", move="person")
        helper_a.ask("http-1", "Approve route?", to="owner", options=["Approve", "Defer"])
        answered = owner.answer("http-1", choice=1, op="http-ans-1")
        assert answered["next_move"] == "agent"
        assert answered["assignee_id"] == "helper-a"

        # Explicit reassign with `to` over HTTP.
        helper_a.add("Ship patch", id="http-2", project="unlocks", move="person")
        helper_a.ask("http-2", "Hand off to Helper B?", to="owner", options=["Yes", "No"])
        reassigned = owner.answer("http-2", choice=1, to="helper-b", op="http-ans-2")
        assert reassigned["next_move"] == "agent"
        assert reassigned["assignee_id"] == "helper-b"
        assert owner.answer("http-2", choice=1, to="helper-b", op="http-ans-2") == reassigned


def test_answer_handoff_mcp(store):
    assert len(json.dumps(TOOLS)) < 7200
    owner, _peer, helper_a, _helper_b = _setup_team(store)

    # Default handoff via MCP.
    helper_a.add("Review policy", id="mcp-1", project="unlocks", move="person")
    call(
        helper_a,
        "daymark_act",
        {"action": "ask", "id": "mcp-1", "text": "Adopt policy?", "recipient": "owner", "set": ["Yes", "No"]},
    )
    call(owner, "daymark_act", {"action": "answer", "id": "mcp-1", "choice": 1})
    item = owner.get("mcp-1")
    assert item["next_move"] == "agent"
    assert item["assignee_id"] == "helper-a"

    # Explicit `to` via MCP (to agent and to person).
    helper_a.add("Ship migration", id="mcp-2", project="unlocks", move="person")
    call(
        helper_a,
        "daymark_act",
        {"action": "ask", "id": "mcp-2", "text": "Who ships?", "recipient": "owner", "set": ["A", "B"]},
    )
    call(owner, "daymark_act", {"action": "answer", "id": "mcp-2", "choice": 2, "to": "helper-b"})
    item2 = owner.get("mcp-2")
    assert item2["next_move"] == "agent"
    assert item2["assignee_id"] == "helper-b"

    helper_a.add("Board review", id="mcp-3", project="unlocks", move="person")
    call(
        helper_a,
        "daymark_act",
        {"action": "ask", "id": "mcp-3", "text": "Send to Peer?", "recipient": "owner", "set": ["Yes", "No"]},
    )
    call(owner, "daymark_act", {"action": "answer", "id": "mcp-3", "choice": 1, "to": "peer"})
    item3 = owner.get("mcp-3")
    assert item3["next_move"] == "person"
    assert item3["assignee_id"] == "peer"
