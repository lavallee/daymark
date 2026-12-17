"""Retry authority and preparation requests against a reopened store."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks
from daymark.api import create_app

NOW = datetime(2030, 4, 3, 15, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
GRANT = {"scope": "check", "grantee": "worker", "actor": "lead", "granted_by": "lead", "op": "issue"}
STEPS = ["Gather supplies:5d", {"title": "Test", "lead_days": 2, "minutes": 30}]


def desk(db, actor="worker"):
    return Tasks(db, actor=actor, timezone="UTC")


def anchor(db):
    tasks = desk(db)
    tasks.project("Release", id="release")
    tasks.add("Launch", id="day", due="2030-06-28", project="release", is_milestone=True)
    return tasks


def test_grant_and_revoke_replay_from_local_receipts_only(tmp_path):
    path = tmp_path / "grants.db"
    with closing(Store(path)) as db:
        before = db.export("default")
        original = db.create_grant("default", **GRANT, now=NOW)
        revoke = {"grant_id": original["id"], "revoked_by": "lead", "op": "revoke"}
        revoked = db.revoke_grant("default", **revoke, now=NOW)
    with closing(Store(path)) as db:
        assert db.create_grant("default", **GRANT, now=LATER) == original
        assert db.revoke_grant("default", **revoke, now=LATER) == revoked
        assert db.revoke_grant("default", original["id"], revoked_by="other", now=LATER) == revoked
        assert not db.list_grants("default")
        assert db.list_grants("default", include_revoked=True) == [{**revoked, "expired": False}]
        assert db.export("default") == before
        for change in ({"grant_id": "other"}, {"revoked_by": "other"}, {"op": "issue"}):
            with pytest.raises(DomainError) as error:
                db.revoke_grant("default", **{**revoke, **change})
            assert error.value.code == "conflict"


@pytest.mark.parametrize("change", [
    {"scope": "other"}, {"grantee": "other"}, {"actor": "other"}, {"granted_by": "other"},
    {"id": "chosen"}, {"expires_at": LATER}, {"rationale": "More"}, {"response_kind": "do"},
])
def test_grant_intent_is_bound_to_actor_and_every_input(change):
    with closing(Store(":memory:")) as db:
        original = db.create_grant("default", **GRANT)
        with pytest.raises(DomainError) as error:
            db.create_grant("default", **{**GRANT, **change})
        assert error.value.code == "conflict"
        assert [g["id"] for g in db.list_grants("default")] == [original["id"]]


def test_legacy_grant_id_cannot_be_overwritten_or_reactivated():
    with closing(Store(":memory:")) as db:
        db.create_grant("default", id="legacy", scope="one")
        for active in (True, False):
            with pytest.raises(DomainError) as error:
                db.create_grant("default", id="legacy", scope="two")
            assert error.value.code == "conflict"
            grant, = db.list_grants("default", include_revoked=True)
            assert grant["scope"] == "one" and grant["active"] is active
            db.revoke_grant("default", "legacy")


def test_only_the_issuing_person_can_widen_or_renew_a_live_bank_grant():
    with closing(Store(":memory:")) as db:
        lead, other = desk(db, "lead"), desk(db, "other")
        lead.actor_add("Lead", id="lead")
        lead.actor_add("Other", id="other")
        original = lead.grant_add("bank.obviate", grantee="worker", id="bank")
        for actor, scope, grantee in (
            (other, "bank.obviate", "*"), (lead, "check", "*"), (lead, "bank.obviate", "another"),
        ):
            with pytest.raises(DomainError) as error:
                actor.grant_add(scope, grantee=grantee, id="bank")
            assert error.value.code == "conflict"
            assert lead.grants() == [{**original, "expired": False}]
        renewed = lead.grant_add("bank.obviate", grantee="worker", expires_at="2099-01-01", id="bank")
        assert renewed["expires_at"] and renewed["grantee"] == "worker"
        assert lead.grant_add("bank.obviate", id="bank")["grantee"] == "*"
        lead.grant_revoke("bank")
        with pytest.raises(DomainError) as error:
            lead.grant_add("bank.obviate", id="bank")
        assert error.value.code == "conflict"
        assert not lead.grants()


def test_grants_are_scoped_to_exact_workspace_and_id():
    with closing(Store(":memory:")) as db:
        db.create_grant("team:a", scope="check", id="one")
        for workspace in ("team", "TEAM:A", "team:_", "team:%"):
            assert db.list_grants(workspace) == []
        with pytest.raises(DomainError) as error:
            db.revoke_grant("team", "a:one")
        assert error.value.code == "not_found"
        assert db.matching_grant("team:a", scope="check")


def test_padding_cannot_redirect_standing_authority_or_consume_a_question():
    with closing(Store(":memory:")) as db:
        asker, reader = desk(db, " worker "), desk(db, "lead")
        asker.add("Check sample", id="t")
        asker.ask("t", "Check it?", to="lead", grant_scope="check")
        before = db.export("default")
        with pytest.raises(DomainError) as error:
            reader.answer("t", "Proceed", make_standing=True, op="answer")
        assert error.value.code == "invalid"
        with pytest.raises(DomainError):
            db.create_grant("default", scope="check", grantee=" worker ")
        assert not reader.grants(include_revoked=True)
        assert db.export("default") == before
        assert "standing_grant" not in reader.answer("t", "Proceed", op="answer")


@pytest.mark.parametrize("direct", [True, False])
def test_obviation_replays_original_route_after_closure_and_grant_change(tmp_path, direct):
    path = tmp_path / "obviate.db"
    request = {"by": "ref:replacement", "evidence": "Already covered", "op": "close"}
    with closing(Store(path)) as db:
        lead, worker = desk(db, "lead"), desk(db)
        lead.actor_add("Lead", id="lead")
        lead.add("Old", id="old")
        if direct:
            grant = lead.grant_add("bank.obviate", grantee="worker")
        original = worker.obviate("old", **request)
        if direct:
            lead.grant_revoke(grant["id"])
        else:
            lead.edit("old", title="Changed")
            lead.accept(original["proposal"]["id"])
            lead.grant_add("bank.obviate", grantee="worker")
        before = db.export("default")
    with closing(Store(path)) as db:
        assert desk(db).obviate("old", **request) == original
        for actor, evidence in (("other", request["evidence"]), ("worker", "New")):
            with pytest.raises(DomainError) as error:
                desk(db, actor).obviate("old", **{**request, "evidence": evidence})
            assert error.value.code == "conflict"
        assert db.export("default") == before


def test_prepare_cold_replay_binds_order_steps_and_original_anchor_version(tmp_path):
    path = tmp_path / "prepare.db"
    request = {"anchor_id": "day", "steps": STEPS, "op": "prep", "expected_version": 1}
    with closing(Store(path)) as db:
        tasks = anchor(db)
        original = tasks.prepare(**request)
        assert db.receipt("default", "prep")
        tasks.edit("day", title="Changed", due="")
        tasks.accept(original[0]["id"])
        before = db.export("default")
    with closing(Store(path)) as db:
        assert desk(db).prepare(**request) == original
        for change in (
            {"steps": STEPS[:1]}, {"steps": [*STEPS, "Extra:1d"]}, {"steps": STEPS[::-1]},
            {"steps": [STEPS[0], {**STEPS[1], "minutes": 20}]}, {"anchor_id": "other"},
            {"expected_version": 2}, {"expected_version": None},
        ):
            with pytest.raises(DomainError) as error:
                desk(db).prepare(**{**request, **change})
            assert error.value.code == "conflict"
        with pytest.raises(DomainError) as error:
            desk(db, "other").prepare(**request)
        assert error.value.code == "conflict"
        assert db.export("default") == before


def test_prepare_refusal_rolls_back_children_and_receipts():
    with closing(Store(":memory:")) as db:
        tasks = anchor(db)
        before = db.export("default")
        for invalid in ("No lead", {"title": "Invalid", "lead_days": 2, "minutes": -1}):
            with pytest.raises(DomainError):
                tasks.prepare("day", [STEPS[0], invalid], op="prepare")
            assert db.export("default") == before
        with pytest.raises(DomainError) as error:
            tasks.prepare("day", STEPS, op="prepare", expected_version=2)
        assert error.value.code == "conflict"
        assert db.export("default") == before
        assert len(tasks.prepare("day", STEPS, op="prepare", expected_version=1)) == 2


def test_prepare_checks_the_anchor_at_commit_and_on_http_replay(monkeypatch):
    with closing(Store(":memory:")) as db:
        tasks = anchor(db)
        auth = {"token": {"workspace": "default", "principal": "worker"}}
        with TestClient(create_app(db, auth)) as http, (
            Client("http://testserver", "token", transport=http._transport)
        ) as client:
            remote = desk(client)
            batch = db.batch

            def edit_before_batch(*args, **kwargs):
                tasks.edit("day", due="2030-07-13")
                return batch(*args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(db, "batch", edit_before_batch)
                with pytest.raises(DomainError) as error:
                    remote.prepare("day", STEPS, op="race", expected_version=1)
            assert error.value.code == "conflict"
            assert db.receipt("default", "race") is None
            assert db.receipt("default", "race:1") is None
            assert [task["id"] for task in db.list("default", kind="task")] == ["day"]
            original = remote.prepare("day", STEPS, op="race", expected_version=2)
            assert original[0]["planned"]["date"] == "2030-07-08"
            tasks.edit("day", due="")
            assert remote.prepare("day", STEPS, op="race", expected_version=2) == original


def test_new_parent_receipt_survives_unrelated_suffix_and_changed_assignee_alias():
    with closing(Store(":memory:")) as db:
        tasks = anchor(db)
        tasks.actor_add("Tool", type="agent", id="one", aliases=["tester"])
        steps = [{**STEPS[1], "assignee": "tester"}]
        original = tasks.prepare("day", steps, op="prepare")
        tasks.actor_identify("one", aliases=[])
        tasks.actor_add("Replacement", type="agent", id="two", aliases=["tester"])
        tasks.add("Independent", op="prepare:2")
        before = db.export("default")
        assert tasks.prepare("day", steps, op="prepare") == original
        assert db.export("default") == before


def test_partial_snapshot_cannot_turn_new_preparation_into_legacy_or_extend_it():
    with closing(Store(":memory:")) as source, closing(Store(":memory:")) as target:
        tasks = anchor(source)
        tasks.prepare("day", STEPS, op="prep")
        snapshot = source.export("default")
        snapshot["operations"] = [
            row for row in snapshot["operations"] if row["operation_id"] != "prep"
        ]
        target.import_snapshot("default", snapshot, operation_id="import", expected_version=0)
        before = target.export("default")
        for steps in (STEPS, [*STEPS, "Extra:1d"]):
            with pytest.raises(DomainError) as error:
                desk(target).prepare("day", steps, op="prep")
            assert error.value.code == "conflict"
        assert target.export("default") == before


def legacy_child(tasks, index):
    title, days, date = [("Gather supplies", 5, "2030-06-23"), ("Test", 2, "2030-06-26")][index - 1]
    return tasks.propose(
        title, plan=date, project="release", milestone="day", minutes=30 if index == 2 else None,
        description=f"Preparation ({days}d before day: Launch)",
        source=f"daymark:prepare:day:{index}", op=f"legacy:{index}",
    )


def test_prepare_can_only_replay_matching_legacy_children():
    with closing(Store(":memory:")) as db:
        tasks = anchor(db)
        original = [legacy_child(tasks, index) for index in (1, 2)]
        tasks.edit("day", title="Moved", due="2030-07-02")
        before = db.export("default")
        for steps in (STEPS[:1], [*STEPS, "Extra:1d"], ["Gather supplies:4d", STEPS[1]]):
            with pytest.raises(DomainError) as error:
                tasks.prepare("day", steps, op="legacy")
            assert error.value.code == "conflict"
        assert tasks.prepare("day", STEPS, op="legacy") == original
        assert db.export("default") == before


@pytest.mark.parametrize("index,steps", [(1, STEPS), (2, STEPS), (2, STEPS[:1])])
def test_prepare_cannot_complete_partial_legacy_receipts(index, steps):
    with closing(Store(":memory:")) as db:
        tasks = anchor(db)
        legacy_child(tasks, index)
        before = db.export("default")
        with pytest.raises(DomainError) as error:
            tasks.prepare("day", steps, op="legacy")
        assert error.value.code == "conflict"
        assert db.export("default") == before


def test_concurrent_prepare_and_grant_commit_once(tmp_path):
    path = tmp_path / "race.db"
    with closing(Store(path)) as db:
        anchor(db)
    barrier = Barrier(2)

    def submit():
        with closing(Store(path)) as db:
            barrier.wait(timeout=10)
            grant = db.create_grant("default", **GRANT)
            barrier.wait(timeout=10)
            return grant, desk(db).prepare("day", STEPS, op="p" * 200, expected_version=1)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = [workers.submit(submit) for _ in range(2)]
        assert first.result() == second.result()
    with closing(Store(path)) as db:
        assert len(desk(db).grants()) == 1
        assert len(db.list("default", kind="task")) == 3


def test_grant_retry_at_the_cli_cannot_restore_revoked_authority(tmp_path, capsys):
    import json

    from daymark.cli import main

    path = tmp_path / "grants.db"
    with closing(Store(path)) as store:
        desk(store, "lead").actor_add("Lead", id="lead", type="person")

    def run(args):
        assert main(["--db", str(path), "--as", "lead", "grant", *args, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    add = ["add", "--scope", "bank.obviate", "--for", "worker", "--op", "issue"]
    issued = run(add)
    revoke = ["revoke", issued["id"], "--op", "withdraw"]
    revoked = run(revoke)
    assert run(add) == issued and run(revoke) == revoked
    assert run(["list"]) == []


def test_relative_grant_expiry_is_resolved_only_on_first_submission():
    with closing(Store(":memory:")) as store:
        early = Tasks(store, actor="lead", now=NOW, timezone="UTC")
        late = Tasks(store, actor="lead", now=NOW + timedelta(days=5), timezone="UTC")
        saved = early.grant_add("review", grantee="worker", expires_at="tomorrow", op="trial")
        assert late.grant_add("review", grantee="worker", expires_at="tomorrow", op="trial") == saved
        assert late.grants() == []
        with pytest.raises(DomainError) as changed:
            late.grant_add("review", grantee="worker", expires_at="fri", op="trial")
        assert changed.value.code == "conflict"


@pytest.mark.parametrize("target,extra", [([], {}), ("day", {"assignee": True}), ("day", {"assignee": []}),
                                          ("day", {"delegate": 0}), ("day", {"delegate": " "})])
def test_malformed_preparation_target_or_assignment_never_creates_a_proposal(target, extra):
    with closing(Store(":memory:")) as store:
        t = anchor(store)
        before = store.head("default")
        with pytest.raises(DomainError) as error:
            t.prepare(target, [{"title": "Proofread", "lead_days": 2, **extra}])
        assert error.value.code == "invalid"
        assert store.head("default") == before


def test_direct_obviation_retry_can_target_a_reopened_proposal():
    with closing(Store(":memory:")) as store:
        lead = desk(store, "lead")
        worker = desk(store)
        lead.actor_add("Lead", id="lead", type="person")
        worker.add("Check one", id="old")
        proposal = worker.obviate("old", by="source:1", evidence="Already covered")["proposal"]
        lead.accept(proposal["id"])
        lead.reopen(proposal["id"])
        lead.grant_add("bank.obviate", grantee="worker")
        args = {"by": "source:2", "evidence": "A second check", "op": "close"}
        saved = worker.obviate(proposal["id"], **args)
        assert worker.obviate(proposal["id"], **args) == saved


def test_scoped_question_recovers_the_original_route_after_grant_changes():
    with closing(Store(":memory:")) as db:
        lead, worker = desk(db, "lead"), desk(db)
        worker.add("Share the result", id="check")
        grant = lead.grant_add("review", grantee="worker")
        request = {"to": "lead", "kind": "approve", "grant_scope": "review", "op": "first"}
        original = worker.ask("check", "Ready?", **request)
        assert original["auto_approved_by"] == grant["id"]
        lead.grant_revoke(grant["id"])
        before = db.head("default")
        assert worker.ask("check", "Ready?", **request) == original
        for change in ({"to": "desk"}, {"grant_scope": "other"}, {"kind": "review"}):
            with pytest.raises(DomainError):
                worker.ask("check", "Ready?", **{**request, **change})
        assert not lead.grants() and db.head("default") == before
        pending = {**request, "op": "second"}
        waiting = worker.ask("check", "Ready?", **pending)
        assert "auto_approved_by" not in waiting
        lead.grant_add("review", grantee="worker")
        assert worker.ask("check", "Ready?", **pending) == waiting
        assert lead.inbox()["to_answer"][0]["id"] == "check"


def test_optional_empty_legacy_preparation_assignment():
    with closing(Store(":memory:")) as db:
        t = anchor(db)
        first = t.propose(
            "Gather supplies", plan="2030-06-23", project="release", milestone="day", assignee=None,
            description="Preparation (5d before day: Launch)",
            source="daymark:prepare:day:1", op="legacy:1",
        )
        before = db.export("default")
        request = [{"title": "Gather supplies", "lead_days": 5, "assignee": None}]
        assert t.prepare("day", request, op="legacy") == [first]
        assert db.export("default") == before


@pytest.mark.parametrize("authorized", [False, True])
def test_alias_change_preserves_keyed_local_question_route(authorized):
    with closing(Store(":memory:")) as db:
        t = desk(db)
        t.actor_add("First", id="one", aliases=["reviewer"], type="agent")
        t.add("Check", id="check")
        if authorized:
            t.grant_add("share", grantee="worker")
        args = {"to": "reviewer", "grant_scope": "share", "op": "ask"}
        original = t.ask("check", "Ready?", **args)
        t.actor_identify("one", aliases=[])
        t.actor_add("Second", id="two", aliases=["reviewer"], type="agent")
        before = db.head("default")
        assert t.ask("check", "Ready?", **args) == original
        assert not t.inbox("two")["to_answer"]
        assert db.head("default") == before
