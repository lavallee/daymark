"""Inbox `to_do` for an agent that was handed work by assignment (A35).

All records are synthetic.
"""

import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from daymark import Store, Tasks
from daymark.api import create_app
from daymark.cli import main
from daymark.client import Client
from daymark.mcp import call
from daymark.views import whose_move

NOW = "2026-03-02T09:00:00+00:00"


@pytest.fixture
def store():
    db = Store(":memory:")
    try:
        yield db
    finally:
        db.close()


def at(store, actor="lead"):
    return Tasks(store, "w", actor=actor, now=NOW, timezone="UTC")


@pytest.fixture
def board(store):
    lead = at(store)
    lead.actor_add("Pat", type="person", id="pat")
    lead.actor_add("Runner", type="agent", id="runner", aliases=["run-bot"])
    lead.actor_add("Helper", type="agent", id="helper")
    lead.project("Sample shelf", id="shelf")
    return lead


def to_do(store, name):
    return [task["id"] for task in at(store, name).inbox(name)["to_do"]]


def test_assigned_agent_move_without_a_delegate_reaches_the_assignee(store, board):
    # The observed case: a task in a plain project, no assignee, then
    # `edit ID --assignee AGENT --move agent`.
    board.add("Sort the sample crates", id="sort", project="shelf")
    board.edit("sort", assignee="runner", move="agent")
    task = board.show("sort")
    assert task["whose_move"] == {"actor": "runner", "role": "agent", "reason": "next_move"}
    view = at(store, "runner").inbox("runner")
    assert [(x["id"], x["key"]) for x in view["to_do"]] == [("sort", "t:w:sort")]
    assert view["waking"] == 1 and view["followups"] == []
    assert to_do(store, "run-bot") == ["sort"]  # Any spelling of the actor.
    assert to_do(store, "helper") == []


def test_assigned_agent_with_no_move_set_is_also_the_doer(store, board):
    board.add("Count the sample crates", id="count", assignee="runner")
    task = store.get("w", "count")
    assert whose_move(task) == {"actor": "runner", "role": "assignee", "reason": "assignee"}
    assert to_do(store, "runner") == ["count"]


def test_delegate_still_works_and_takes_the_task_from_the_assignee(store, board):
    board.add("Label the sample crates", id="label", assignee="pat", delegate="runner")
    board.add("Weigh the sample crates", id="weigh", assignee="runner", delegate="helper", move="agent")
    assert to_do(store, "runner") == ["label"]
    assert to_do(store, "helper") == ["weigh"]  # The delegate does it, not the assigned agent.
    assert to_do(store, "pat") == []


def test_assigned_and_delegated_to_the_same_agent_is_listed_once(store, board):
    board.add("Stack the sample crates", id="stack", assignee="runner", delegate="runner", move="agent")
    board.add("Wrap the sample crates", id="wrap", assignee="runner", delegate="runner")
    view = at(store, "runner").inbox("runner")
    assert sorted(x["id"] for x in view["to_do"]) == ["stack", "wrap"]
    assert view["waking"] == 2


def test_a_follow_up_assigned_to_its_agent_is_listed_once(store, board):
    # The second observed case: a follow-up for an agent, also assigned to it.
    board.add("Sample subject", id="subject")
    made = board.followup("subject", "Check the sample again", after="5min", for_="runner")
    board.edit(made["id"], assignee="runner")
    later = Tasks(store, "w", actor="runner", now="2026-03-02T09:10:00+00:00", timezone="UTC")
    assert at(store, "runner").inbox("runner")["waking"] == 0  # Not started yet.
    view = later.inbox("runner")
    assert [x["id"] for x in view["followups"]] == [made["id"]]
    assert view["to_do"] == [] and view["waking"] == 1


def test_work_that_is_not_the_assignees_move_stays_out(store, board):
    for id in ("waits", "parked", "done", "gone", "later", "blocked", "held", "asked", "person", "answer"):
        board.add(f"Sample task {id}", id=id, assignee="runner", move="agent")
    board.wait("waits", "helper")
    board.park("parked")
    board.done("done")
    board.cancel("gone")
    board.edit("later", start="2026-03-09")
    board.add("Sample blocker", id="blocker")
    board.edit("blocked", after=["blocker"])
    at(store, "helper").claim("held")
    board.ask("asked", "Which sample shelf?", to="pat")
    board.edit("person", move="person")  # Explicitly the person's move: A23 applies, unchanged.
    board.edit("answer", move="answer")
    board.intake("A sample capture", project="shelf")  # Awaiting triage.
    board.add("Sample proposal", id="proposal", assignee="runner", move="agent", proposed=True)
    assert to_do(store, "runner") == ["answer", "person"]
    assert to_do(store, "helper") == []
    assert [x["id"] for x in at(store, "pat").inbox("pat")["to_answer"]] == ["asked"]


def test_a_person_assignee_sees_what_they_saw_before(store, board):
    # `--move agent` with a person accountable offers the work to any agent's
    # `take`; it is not put in the person's inbox, and neither is unset.
    board.add("Offer the sample crates", id="offer", assignee="pat", move="agent")
    board.add("Own the sample crates", id="own", assignee="pat")
    board.add("Sign the sample form", id="sign", assignee="pat", move="person")
    assert to_do(store, "pat") == ["sign"]
    # An unregistered name and a legacy person record have no agent rule either.
    board.add("Unknown sample", id="unknown", move="agent")
    assert to_do(store, "nobody") == []


def test_project_lead_does_not_inherit_agent_moves(store, board):
    board.edit("shelf", assignee="runner")
    board.add("Dust the sample shelf", id="dust", project="shelf", move="agent")
    assert to_do(store, "runner") == []


def test_every_surface_lists_the_assigned_task(tmp_path, capsys):
    db = str(tmp_path / "t.sqlite3")

    def run(*args, actor="lead"):
        code = main(["--db", db, "--as", actor, *args])
        return code, capsys.readouterr().out

    run("init")
    run("actor", "add", "Runner", "--type", "agent", "--id", "runner")
    run("add", "Sort the sample crates", "--id", "sort")
    run("edit", "sort", "--assignee", "runner", "--move", "agent")
    code, text = run("inbox", "--for", "runner")
    assert code == 0 and "inbox for runner: 1 waiting" in text and "to do  sort  Sort the sample crates" in text
    code, counted = run("inbox", "--for", "runner", "--count")
    assert json.loads(counted)["to_do"] == 1 and json.loads(counted)["waking"] == 1
    code, as_json = run("inbox", "--for", "runner", "--json")
    assert [x["id"] for x in json.loads(as_json)["to_do"]] == ["sort"]
    code, unified = run("inbox", "--for", "runner", "--all-workspaces", "--json")
    assert code == 0 and '"sort"' in unified

    with closing(Store(db)) as store:
        workspace = store.workspaces()[0]["workspace"]
        local = Tasks(store, workspace, actor="runner")
        expected = local.inbox("runner")
        assert [x["id"] for x in expected["to_do"]] == ["sort"]
        # MCP, text and structured.
        assert "to do  sort  Sort the sample crates" in call(local, "daymark_view", {"view": "inbox", "by": "runner"})
        # HTTP: the same Tasks rule over the service's entity reads.
        auth = {"sample": {"principal": "runner", "workspace": workspace}}
        with TestClient(create_app(store, auth)) as service:

            def forward(request):
                response = service.request(
                    request.method, request.url.raw_path.decode(),
                    content=request.content, headers=dict(request.headers),
                )
                return httpx.Response(response.status_code, content=response.content)

            with Client("https://sample.invalid", "sample", transport=httpx.MockTransport(forward)) as client:
                remote = Tasks(client).inbox("runner")
                assert remote["to_do"] == expected["to_do"] and remote["waking"] == 1
