"""A participant joins at most one ready contribution to a specific outcome."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from daymark import DomainError, Store, Tasks


def seed(store, count=3, workspace="default"):
    lead = Tasks(store, workspace, actor="lead")
    lead.goal("Verify an argument", id="proof")
    lead.goal("Resolve something unrelated", id="elsewhere")
    lead.condition("A different question", id="other", goal="elsewhere")
    lead.add("Unrelated urgent job", move="agent", id="urgent", priority=1, advances=["other"])
    for i in range(count):
        lead.condition(f"Obligation {i}", id=f"case-{i}", goal="proof")
        for j in range(2):
            lead.path(f"case-{i}", f"Check branch {j}", id=f"work-{i}-{j}",
                      reviewer="reviewer", test="Check the step", stop="The claim fails")
            lead.accept(f"work-{i}-{j}")
    return lead


def test_racing_workers_spread_across_conditions_and_replay_after_turnover(tmp_path):
    path = tmp_path / "work.db"
    with closing(Store(path)) as store:
        lead = seed(store)
        before = store.head("default")
        members = 10
        line = Barrier(members)

        def arrive(n):
            with closing(Store(path)) as connection:
                tasks = Tasks(connection, actor=f"worker-{n}")
                line.wait(timeout=30)
                picked = tasks.join("proof", op=f"race-{n}")
                assert tasks.join("proof", op=f"race-{n}") == picked
                assert tasks.join("proof", op=f"another-{n}") is None
                return picked

        with ThreadPoolExecutor(max_workers=members) as team:
            answers = list(team.map(arrive, range(members)))
        picks = [t for t in answers if t]
        assert len(picks) == 3 and store.head("default") == before + 3
        assert {t["advances"][0] for t in picks} == {f"case-{i}" for i in range(3)}
        assert lead.swarm("proof")["state"] == "full"
        for i, task in enumerate(answers):
            if task:
                assert task["claimed_by"] == f"worker-{i}"
                Tasks(store, actor=f"worker-{i}").release(task["id"])
        for i, task in enumerate(answers):
            worker = Tasks(store, actor=f"worker-{i}")
            assert worker.join("proof", op=f"race-{i}") == task
        assert lead.swarm("proof")["active_count"] == 0
        assert lead.get("urgent")["claimed_by"] is None


def test_actor_aliases_delegate_roles_and_review_holds():
    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        lead.actor_add("Named worker", id="worker", aliases=["alias"], type="agent")
        lead.actor_add("Reviewer", id="reviewer", aliases=["review"], type="agent")
        lead.edit("work-0-0", delegate="worker")
        assert lead.swarm("proof")["available_count"] == 1
        assert not lead.swarm("proof", for_actor="review")["pick"]
        alias = Tasks(store, actor="alias")
        assert alias.swarm("proof")["pick"]["id"] == "work-0-0"
        selected = alias.join("proof", minutes=15)
        assert lead.swarm("proof", for_actor="worker")["state"] == "busy"
        assert Tasks(store, actor="worker").join("proof") is None
        alias.report(selected["id"], "against", evidence="One missing case", ref="fixture:2",
                     expected_version=selected["version"])
        lead.add("Independent check", id="extra", move="agent", advances=["case-0"])
        critic = Tasks(store, actor="review")
        assert critic.swarm("proof")["state"] == "review" and critic.join("proof") is None
        key = critic.inbox()["to_answer"][0]["key"]
        critic.answer("work-0-0", choice=3, question_key=key)
        assert "work-0-0" not in {row["id"] for row in alias.swarm("proof")["available"]}
        alias.resume("work-0-0", op="resume")
        assert alias.swarm("proof")["pick"]["disposition"] == "resumed"
        assert alias.join("proof")["id"] == "work-0-0"
        assert alias.resume("work-0-0", op="resume")["claimed_by"] is None


def test_options_are_bound_to_the_receipt_and_no_distinct_actor_means_no_claim():
    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        head = store.head("default")
        assert lead.swarm("proof")["available_count"] == 2
        assert store.head("default") == head
        with pytest.raises(DomainError):
            Tasks(store).join("proof")
        for invalid in (True, 0, 65, 3.0, "2", None):
            with pytest.raises(DomainError):
                lead.join("proof", max_active=invalid)
            with pytest.raises(DomainError):
                lead.swarm("proof", max_active=invalid)
        assert lead.join("proof", max_active=1, op="bound")
        assert Tasks(store, actor="another").join("proof", max_active=1) is None
        for edits in ({"max_active": 2}, {"minutes": 7}, {"goal": "elsewhere"}):
            with pytest.raises(DomainError) as conflict:
                lead.join(**{"goal": "proof", "max_active": 1, **edits}, op="bound")
            assert conflict.value.code == "conflict"
        with pytest.raises(DomainError):
            Tasks(store, actor="guest").join("proof", max_active=1, op="bound")
        assert Tasks(store, actor="other", now="2199-01-01T00:00:00Z").join("proof", max_active=1) is None


def test_same_view_and_selection_across_cli_http_and_agent_tools(tmp_path, capsys, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from daymark.api import create_app
    from daymark.cli import main
    from daymark.client import Client
    from daymark.mcp import call, handle

    monkeypatch.delenv("DAYMARK_ACTOR", raising=False)
    db = tmp_path / "join.sqlite3"
    with closing(Store(db)) as store:
        lead = seed(store, 2, workspace="crew")
        seed(store, 1)
        local = Tasks(store, "crew", actor="agent-a")
        expected = local.swarm("proof", max_active=2)
        cli = ["--db", str(db), "--workspace", "crew"]
        args = ["--as", "agent-a", "swarm", "proof", "--max-active", "2"]
        assert main(cli + args + ["--json"]) == 0
        assert json.loads(capsys.readouterr().out) == expected
        assert main(cli + args) == 0
        assert "work-0-0" in capsys.readouterr().out
        assert main(cli + ["join", "proof"]) == 5
        assert "--as NAME" in capsys.readouterr().err
        app = create_app(store, {"fixture": {"workspace": "crew", "principal": "agent-a"}})
        with TestClient(app) as server, Client("http://example.invalid", "fixture", transport=server._transport) as client:
            remote = Tasks(client, actor="someone-else")
            assert remote.swarm("proof", max_active=2) == expected
            assert remote.swarm("proof", for_actor="other")["actor"] == "other"
            body = {"goal": "proof", "operation_id": "http", "max_active": 2}
            assert server.post("/v1/swarm/join", json=body).status_code == 401
            for extra in ({"actor": "guest"}, {"minutes": True}, {"max_active": "2"}, {"max_active": 66}):
                assert server.post("/v1/swarm/join", json={**body, **extra},
                                   headers={"Authorization": "Bearer fixture"}).status_code == 422
            client.read_only = True
            assert remote.swarm("proof", max_active=2) == expected
            with pytest.raises(DomainError):
                remote.join("proof", max_active=2, op="http")
            client.read_only = False
            result = remote.join("proof", max_active=2, op="http")
            assert result["claimed_by"] == "agent-a" and result["id"] == expected["pick"]["id"]
            assert local.join("proof", max_active=2, op="http") == result
            assert local.join("proof", max_active=2, op="empty") is None
        view = {"view": "swarm", "id": "proof", "max_active": 2, "json": True}
        def run(tool, arguments):
            return handle(lead, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": arguments}})["result"]
        row = run("daymark_view", view)["structuredContent"]
        assert row == lead.swarm("proof", max_active=2)
        act = {"action": "join", "id": "proof", "max_active": 2, "op": "mcp"}
        with pytest.raises(DomainError):
            call(lead, "daymark_act", act, read_only=True)
        with pytest.raises(DomainError):
            call(lead, "daymark_view", {"view": "swarm"})
        with pytest.raises(DomainError):
            call(lead, "daymark_act", {**act, "by": "agent-b"})
        chosen = run("daymark_act", act)["structuredContent"]
        assert chosen["id"] == row["pick"]["id"] and chosen["claimed_by"] == "lead"
        assert run("daymark_act", {**act, "op": "next"})["structuredContent"] == {"task": None}
        assert main(cli + ["--as", "agent-c", "join", "proof", "--max-active", "2", "--json"]) == 0
        assert capsys.readouterr().out.strip() == "null"
        local.release(result["id"])
        assert main(cli + ["--as", "agent-c", "join", "proof", "--max-active", "2", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["claimed_by"] == "agent-c"
        assert not Tasks(store).get("work-0-0")["claimed_by"]


def test_guarded_join_refuses_a_changed_pick_and_binds_both_fields():
    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        first = lead.swarm("proof")["pick"]
        pin = {"expected_task": first["id"], "expected_version": first["version"]}
        for args in ({"expected_task": first["id"]}, {"expected_version": 2}, {**pin, "expected_version": True}):
            with pytest.raises(DomainError):
                lead.join("proof", **args)
        lead.edit("work-0-1", priority=1)
        for args in (pin, {**pin, "expected_task": "work-0-1"}):
            with pytest.raises(DomainError) as conflict:
                lead.join("proof", op="pick", **args)
            assert conflict.value.code == "conflict"
        assert not lead.swarm("proof")["active"]
        chosen = lead.swarm("proof")["pick"]
        guard = {"expected_task": chosen["id"], "expected_version": chosen["version"]}
        signed = lead.join("proof", op="pick", **guard)
        assert signed["id"] == chosen["id"]
        assert lead.join("proof", op="pick", **guard) == signed
        with pytest.raises(DomainError):
            lead.join("proof", op="pick")
        with pytest.raises(DomainError):
            lead.join("proof", op="pick", **pin)
        with pytest.raises(DomainError):
            lead.join("proof", **pin)


def test_expired_worker_loses_slot_and_cannot_release_successors_claim(monkeypatch):
    from datetime import timedelta

    import daymark.store as clock

    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        worker = Tasks(store, actor="worker")
        first = worker.join("proof", minutes=1, max_active=1, op="initial")
        now = clock.normalize_now
        expired = now(first["claim_until"]) + timedelta(seconds=1)
        monkeypatch.setattr(clock, "normalize_now", lambda value=None: now(value) if value else expired)
        with pytest.raises(DomainError):
            worker.release(first["id"], note="No longer mine", require_live=True)
        assert not worker.get(first["id"])["notes"]
        second = lead.join("proof", minutes=30, max_active=1)
        assert second["id"] == first["id"] and second["claimed_by"] == "lead"
        assert worker.join("proof", minutes=1, max_active=1, op="initial") == first
        with pytest.raises(DomainError):
            worker.report(first["id"], "supports", evidence="Old work", ref="artifact:1",
                          expected_version=first["version"])
        with pytest.raises(DomainError):
            worker.release(second["id"], note="Wrong worker", require_live=True)
        assert lead.get(second["id"]) == second
        assert lead.release(second["id"], note="Continue with the exception", require_live=True)["claimed_by"] is None


def test_claim_held_by_an_unusual_alias_still_counts_for_the_same_worker():
    with closing(Store(":memory:")) as store:
        lead = seed(store)
        lead.actor_add("Named worker", type="agent", id="worker", aliases=["alias"])
        held = Tasks(store, actor="aLiAs").join("proof")
        assert held and lead.swarm("proof", for_actor="worker")["state"] == "busy"
        assert Tasks(store, actor="worker").join("proof") is None


@pytest.mark.parametrize("action", ["archive", "done"])
def test_no_new_contributions_from_a_closed_project(action):
    with closing(Store(":memory:")) as store:
        t = Tasks(store, actor="worker")
        t.goal("Answer a question", id="g")
        t.condition("Two checks agree", goal="g", id="c")
        t.project("Prior project", id="p", goal="g")
        t.path("c", "Check one", test="Probe", stop="At failure", reviewer="reader", id="test", project="p")
        t.accept("test")
        getattr(t, action)("p")
        assert t.swarm("g")["available_count"] == 0
        assert t.join("g") is None
        assert t.take() is None
        assert t.guide("g")["next"]["kind"] == "revisit"


def test_an_alias_used_as_another_workers_id_does_not_reserve_both_slots():
    with closing(Store(":memory:")) as store:
        lead = seed(store, 2)
        lead.actor_add("Earlier worker", id="first", type="agent", aliases=["other-worker"])
        lead.actor_add("New worker", id="other-worker", type="agent")
        newer = Tasks(store, actor="other-worker")
        assert newer.join("proof")
        earlier = Tasks(store, actor="first")
        assert earlier.swarm("proof")["state"] == "available"
        assert earlier.join("proof")


@pytest.mark.parametrize("state", ["bank", "archive-condition", "archive-task"])
def test_shelving_work_cannot_hide_a_live_commitment(state):
    with closing(Store(":memory:")) as store:
        lead = seed(store, 2)
        signed = lead.join("proof", max_active=1)
        if state == "bank":
            lead.bank(signed["id"])
        elif state == "archive-condition":
            lead.archive(signed["advances"][0])
        else:
            lead.archive(signed["id"])
            # Archiving the task itself explicitly relinquishes its lease.
            assert lead.get(signed["id"])["claimed_by"] is None
            assert lead.swarm("proof", max_active=1)["active_count"] == 0
            assert lead.join("proof", max_active=1)["id"] != signed["id"]
            return
        assert lead.get(signed["id"])["claimed_by"] == "lead"
        view = lead.swarm("proof", max_active=1)
        assert view["active_count"] == 1 and view["state"] == "busy"
        assert view["active"][0]["id"] == signed["id"]
        assert lead.join("proof", max_active=1) is None
        assert Tasks(store, actor="guest").join("proof", max_active=1) is None


def test_pending_review_survives_archiving_the_condition():
    with closing(Store(":memory:")) as store:
        lead = seed(store, 2)
        reader = Tasks(store, actor="reviewer")
        task = lead.join("proof")
        lead.report(task["id"], "against", evidence="Counterexample", ref="example:1",
                    expected_version=task["version"])
        lead.add("Separate test", move="agent", advances=["case-1"])
        lead.archive(task["advances"][0])
        assert reader.inbox()["to_answer"]
        assert reader.swarm("proof")["state"] == "review"
        assert reader.join("proof") is None


@pytest.mark.parametrize("state", ["park", "bank", "archive"])
def test_stopping_a_counterexample_cannot_confirm_the_goal(state):
    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        lead.cancel("work-0-1")
        lead.assess("case-0", "met")
        lead.report("work-0-0", "against", evidence="Counterexample", ref="example:1", expected_version=2)
        reviewer = Tasks(store, actor="reviewer")
        reviewer.answer("work-0-0", choice=3, question_key=reviewer.inbox()["to_answer"][0]["key"])
        getattr(lead, state)("work-0-0")
        guide = lead.guide("proof")
        assert guide["next"]["kind"] == "assess"
        assert guide["conditions"][0]["reports_since_assessed"] == ["work-0-0"]
        assert lead.join("proof") is None


def test_review_owner_and_next_move_obey_the_current_directory_and_task():
    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        lead.cancel("work-0-1")
        lead.actor_add("First actor", id="first", aliases=["reviewer"], type="agent")
        lead.actor_add("New actor", id="reviewer", type="agent")
        lead.report("work-0-0", "against", evidence="Counterexample", ref="example:1", expected_version=2)
        other = Tasks(store, actor="first")
        assert not other.inbox()["to_answer"]
        assert not other.guide("proof")["next"]["mine"]
        reviewer = Tasks(store, actor="reviewer")
        reviewer.answer("work-0-0", choice=3, question_key=reviewer.inbox()["to_answer"][0]["key"])
        lead.resume("work-0-0")
        lead.edit("work-0-0", move="person")
        assert lead.guide("proof")["next"]["kind"] == "person"


def test_remote_inbox_and_answer_use_credential_workspace():
    from fastapi.testclient import TestClient

    from daymark.api import create_app
    from daymark.client import Client

    with closing(Store(":memory:")) as store:
        lead = seed(store, 1, workspace="lab")
        lead.report("work-0-0", "against", evidence="Counterexample", ref="example:1", expected_version=2)
        app = create_app(store, {"token": {"workspace": "lab", "principal": "reviewer"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as api:
            remote = Tasks(api)
            key = remote.inbox()["to_answer"][0]["key"]
            assert key.startswith("q:lab:")
            result = remote.answer("work-0-0", choice=3, question_key=key, op="review")
            assert remote.answer("work-0-0", choice=3, question_key=key, op="review") == result


def test_large_team_guide_obeys_the_connection_variable_limit():
    import sqlite3

    with closing(Store(":memory:")) as store:
        lead = seed(store, 1)
        for n in range(1, 31):
            lead.condition(f"Case {n}", goal="proof", id=f"extra-{n}")
        store.db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 32)
        assert len(lead.explore("proof")["conditions"]) == 31
        assert len(lead.guide("proof")["conditions"]) == 31
        assert lead.swarm("proof")["pick"]
