"""A standing grant and its answer commit once, with local-only authority."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks
from daymark.api import create_app
from daymark.client import Client


def ask(store, *, scope="check", actor="runner"):
    runner = Tasks(store, actor=actor)
    runner.add("Check a sample", id="t")
    task = runner.ask("t", "Run the check?", to="reader", kind="approve", grant_scope=scope)
    reader = Tasks(store, actor="reader")
    key = reader.inbox()["to_answer"][0]["key"]
    return reader, {"id": "t", "text": "Proceed", "question_key": key,
                    "expected_version": task["version"], "op": "answer"}


def test_cold_retry_cannot_attach_authority_to_an_ordinary_answer(tmp_path):
    path = tmp_path / "answers.db"
    with closing(Store(path)) as db:
        reader, request = ask(db)
        original = reader.answer(**request)
    with closing(Store(path)) as db:
        reader = Tasks(db, actor="reader")
        assert reader.answer(**request) == original
        for _ in range(2):
            with pytest.raises(DomainError) as error:
                reader.answer(**request, make_standing=True, grant_scope="more")
            assert error.value.code == "conflict"
        assert reader.grants(include_revoked=True) == []
        assert reader.get("t") == original


@pytest.mark.parametrize("value", ["false", "true", 0, 1, None, {}, []])
def test_standing_intent_is_a_boolean_even_on_first_submission(value):
    with closing(Store(":memory:")) as db:
        reader, request = ask(db)
        before = db.export("default")
        with pytest.raises(DomainError) as error:
            reader.answer(**request, make_standing=value)
        assert error.value.code == "invalid"
        assert db.export("default") == before and not reader.grants(include_revoked=True)


def test_one_grant_survives_cold_replay_and_revocation_stays_in_force(tmp_path):
    path = tmp_path / "grants.db"
    with closing(Store(path)) as db:
        reader, request = ask(db)
        request.update(make_standing=True, grant_rationale="Review completed")
        original = reader.answer(**request)
        grant = original["standing_grant"]
        assert grant["scope"] == "check" and grant["response_kind"] == "approve"
        assert grant["grantee"] == "runner" and grant["granted_by"] == "reader"
        assert grant["rationale"] == "Review completed"
        reader.note("t", "Later note")
        reader.grant_revoke(grant["id"])
        before = db.export("default")
    with closing(Store(path)) as db:
        reader = Tasks(db, actor="reader")
        for _ in range(2):
            assert reader.answer(**request) == original
        assert reader.grants() == []
        revoked, = reader.grants(include_revoked=True)
        assert revoked["id"] == grant["id"] and not revoked["active"]
        assert db.export("default") == before


@pytest.mark.parametrize("change", [
    {"make_standing": False}, {"grant_scope": "more"}, {"grant_rationale": "Different purpose"},
    {"text": "Decline"}, {"heard_from": "other"}, {"actor": "other"},
])
def test_operation_is_bound_to_grant_intent_and_answering_actor(change):
    with closing(Store(":memory:")) as db:
        reader, request = ask(db)
        request.update(make_standing=True, grant_scope="check", grant_rationale="One kind of check")
        original = reader.answer(**request)
        actor = change.get("actor", "reader")
        changed = {**request, **change}
        changed.pop("actor", None)
        with pytest.raises(DomainError) as error:
            Tasks(db, actor=actor).answer(**changed)
        assert error.value.code == "conflict"
        assert [g["id"] for g in reader.grants()] == [original["standing_grant"]["id"]]
        assert reader.answer(**request) == original


@pytest.mark.parametrize("change", [
    {}, {"grant_scope": ""}, {"grant_scope": False}, {"grant_scope": "x" * 201},
    {"grant_scope": "check", "grant_rationale": []},
    {"grant_scope": "check", "grant_rationale": "x" * 1001},
    {"grant_scope": "bank.obviate", "heard_from": "lead"},
])
def test_missing_invalid_or_forbidden_grant_leaves_question_answerable(change):
    with closing(Store(":memory:")) as db:
        reader, request = ask(db, scope=None)
        before = db.export("default")
        with pytest.raises(DomainError):
            reader.answer(**request, make_standing=True, **change)
        assert db.export("default") == before and not reader.grants(include_revoked=True)
        assert "standing_grant" not in reader.answer(**request)


def test_late_grant_failure_rolls_back_question_batch_grant_and_receipts(monkeypatch):
    with closing(Store(":memory:")) as db:
        reader, request = ask(db)
        before = db.export("default")
        issue = db.create_grant

        def fail(*args, **kwargs):
            issue(*args, **kwargs)
            raise DomainError("conflict", "Simulated late refusal")

        with monkeypatch.context() as patch:
            patch.setattr(db, "create_grant", fail)
            with pytest.raises(DomainError, match="late refusal"):
                reader.answer(**request, make_standing=True)
        assert db.export("default") == before and not reader.grants(include_revoked=True)
        granted = reader.answer(**request, make_standing=True)
        assert [g["id"] for g in reader.grants()] == [granted["standing_grant"]["id"]]


def test_imported_answer_cannot_restore_authority_from_an_entity_receipt():
    with closing(Store(":memory:")) as source, closing(Store(":memory:")) as target:
        reader, request = ask(source)
        request.update(make_standing=True, grant_scope="private-scope", grant_rationale="private reason")
        grant = reader.answer(**request)["standing_grant"]
        snapshot = source.export("default")
        serialized = json.dumps(snapshot)
        assert grant["id"] not in serialized and "private" not in serialized
        target.import_snapshot("default", snapshot, operation_id="import", expected_version=0)
        other = Tasks(target, actor="reader")
        before = target.export("default")
        with pytest.raises(DomainError) as error:
            other.answer(**request)
        assert error.value.code == "conflict"
        assert target.export("default") == before and not other.grants(include_revoked=True)


def test_concurrent_cold_retries_commit_once(tmp_path):
    path = tmp_path / "concurrent.db"
    with closing(Store(path)) as db:
        _, request = ask(db)
    barrier = Barrier(2)

    def answer():
        with closing(Store(path)) as db:
            barrier.wait(timeout=10)
            return Tasks(db, actor="reader").answer(**request, make_standing=True)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = [workers.submit(answer) for _ in range(2)]
        result = first.result()
        assert second.result() == result
    with closing(Store(path)) as db:
        grant, = db.list_grants("default")
        assert grant["id"] == result["standing_grant"]["id"]
        assert len(db.get("default", "t")["notes"]) == 2


def test_caller_owns_the_outer_transaction():
    with closing(sqlite3.connect(":memory:")) as conn, closing(Store(conn)) as db:
        reader, request = ask(db)
        conn.commit()
        before = db.export("default")
        reader.answer(**request, make_standing=True)
        assert conn.in_transaction and len(reader.grants()) == 1
        conn.rollback()
        assert db.export("default") == before and not reader.grants(include_revoked=True)


def test_http_submission_refuses_unsupported_grant_without_consuming_question():
    with closing(Store(":memory:")) as db:
        reader, request = ask(db)
        auth = {"token": {"workspace": "default", "principal": "reader"}}
        with TestClient(create_app(db, auth)) as http, (
            Client("http://testserver", "token", transport=http._transport)
        ) as client:
            remote = Tasks(client, actor="reader")
            before = db.export("default")
            with pytest.raises(DomainError, match="local"):
                remote.answer(**request, make_standing=True)
            assert db.export("default") == before and not reader.grants()
            assert remote.answer(**request)["version"] > request["expected_version"]


def test_partial_import_with_an_answer_step_but_no_batch_cannot_mint_a_grant():
    with closing(Store(":memory:")) as source, closing(Store(":memory:")) as target:
        reader, request = ask(source)
        reader.answer(**request)
        snapshot = source.export("default")
        snapshot["operations"] = [
            row for row in snapshot["operations"] if row["operation_id"] != request["op"]
        ]
        target.import_snapshot("default", snapshot, operation_id="import", expected_version=0)
        other = Tasks(target, actor="reader")
        before = target.export("default")
        with pytest.raises(DomainError) as error:
            other.answer(**request, make_standing=True)
        assert error.value.code == "conflict"
        assert target.export("default") == before and not other.grants(include_revoked=True)


def test_a_configuration_receipt_collision_rolls_back_the_answer():
    with closing(Store(":memory:")) as db:
        reader, request = ask(db)
        db.set_policy("default", deciders=["reader"], expected_version=0, operation_id=request["op"])
        before = db.export("default")
        with pytest.raises(DomainError) as error:
            reader.answer(**request, make_standing=True)
        assert error.value.code == "conflict"
        assert db.export("default") == before and not reader.grants(include_revoked=True)
        assert "standing_grant" not in reader.answer(**request)


@pytest.mark.parametrize("asker", [None, " * "])
def test_malformed_asker_cannot_turn_a_targeted_grant_into_a_wildcard(asker):
    with closing(Store(":memory:")) as db:
        reader, request = ask(db)
        metadata = reader.get("t")["metadata"]
        metadata["daymark.question"]["by"] = asker
        changed = reader.edit("t", metadata=metadata)
        request["expected_version"] = changed["version"]
        with pytest.raises(DomainError) as error:
            reader.answer(**request, make_standing=True)
        assert error.value.code == "invalid"
        assert reader.get("t") == changed and not reader.grants(include_revoked=True)
