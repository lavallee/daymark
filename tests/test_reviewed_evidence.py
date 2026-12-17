"""A condition's version alone cannot say what the reviewer saw."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks
from daymark.api import create_app
from daymark.errors import ClientError


@pytest.fixture
def team():
    with closing(Store(":memory:")) as store:
        worker = Tasks(store, actor="worker")
        worker.goal("Check all branches", id="g")
        worker.condition("Cases covered", goal="g", id="c")
        worker.path("c", "Check the end", id="t", reviewer="reader",
                    test="Compare the last two cases", stop="Find an exception")
        worker.accept("t")
        yield worker, Tasks(store, actor="reader")


def displayed(tasks):
    row = tasks.guide("g")["conditions"][0]
    return {"expected_version": row["version"], "evidence_token": row["evidence_token"]}


@pytest.mark.parametrize("event", ["report", "note", "link", "goal", "unlink"])
def test_late_evidence_invalidates_only_related_assessments(team, event):
    worker, reader = team
    before = displayed(reader)
    if event == "report":
        worker.report("t", "against", ref="case:2", evidence="Exception", expected_version=2)
    elif event == "note":
        worker.note("t", "Check case two")
    elif event == "link":
        worker.add("An alternative", advances=["c"])
    elif event == "unlink":
        worker.edit("t", advances=[])
    else:
        worker.edit("g", title="Check every case twice")
    after = displayed(reader)
    assert after["evidence_token"] != before["evidence_token"]
    assert after["expected_version"] == before["expected_version"]
    with pytest.raises(DomainError) as error:
        reader.assess("c", "met", evidence="Already checked", **before)
    assert error.value.code == "conflict"
    assert reader.get("c")["condition"] == "unknown"
    assert reader.get("c")["notes"] == []


@pytest.mark.parametrize("note", [None, "Checked the source"])
def test_evidence_is_checked_inside_the_write_and_replay_recovers_the_verdict(team, monkeypatch, note):
    worker, reader = team
    before = displayed(reader)
    store = worker.engine
    method = "batch" if note else "execute"
    commit = getattr(store, method)

    def concurrent(*args, **kwargs):
        monkeypatch.setattr(store, method, commit)
        worker.note("t", "An unresolved objection")
        return commit(*args, **kwargs)

    monkeypatch.setattr(store, method, concurrent)
    with pytest.raises(DomainError) as error:
        reader.assess("c", "met", evidence=note, **before)
    assert error.value.code == "conflict"
    checked = displayed(reader)
    worker.add("Other work")
    options = {"evidence": note, "evidence_refs": ["source:1"], "op": "assess", **checked}
    saved = reader.assess("c", "partly_met", **options)
    fact = reader.guide("g")["conditions"][0]
    assert fact["assessment_version"] == 2 and fact["evidence_refs"] == ["source:1"]
    assert fact["evidence"] == ([note] if note else [])
    worker.note("t", "A later objection")
    assert reader.assess("c", "partly_met", **options) == saved
    with pytest.raises(DomainError):
        reader.assess("c", "partly_met", **{**options, **displayed(reader)})


def test_assessment_precondition_travels_to_the_http_store(team):
    worker, reader = team
    app = create_app(worker.engine, {"token": {"workspace": "default", "principal": reader.actor}})
    with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
        remote = Tasks(client, actor="reader")
        old = displayed(remote)
        worker.note("t", "A new report")
        with pytest.raises((DomainError, ClientError)) as error:
            remote.assess("c", "met", **old)
        assert error.value.code == "conflict"
        args = {"op": "judge", "evidence": "Verified", **displayed(remote)}
        result = remote.assess("c", "unmet", **args)
        worker.note("t", "A later observation")
        assert remote.assess("c", "unmet", **args) == result


@pytest.mark.parametrize("state", [False, [], {}, None, "", "yes", 0])
def test_state_is_explicit(team, state):
    _, reader = team
    with pytest.raises(DomainError) as error:
        reader.assess("c", state)
    assert error.value.code == "invalid"
    assert reader.get("c")["version"] == 1


@pytest.mark.parametrize("evidence", ["Checked", None])
@pytest.mark.parametrize("when", ["before", "after"])
def test_unrelated_suffix_is_not_a_legacy_pair(team, evidence, when):
    _, reader = team
    if when == "before":
        reader.note("t", "Extra report", op="research:evidence")
    result = reader.assess("c", "met", evidence=evidence, op="research")
    if when == "after":
        reader.note("c", "Draft annex", op="research:evidence")
    assert reader.assess("c", "met", evidence=evidence, op="research") == result


@pytest.mark.parametrize("token", [False, " ", "0" * 31, "a" * 33, "Z" * 32])
def test_malformed_guards_are_rejected(team, token):
    _, reader = team
    with pytest.raises(DomainError) as error:
        reader.assess("c", "met", evidence_token=token, expected_version=1)
    assert error.value.code == "invalid"


def test_cli_and_mcp_assessments_share_one_guard(tmp_path, capsys):
    import json

    from daymark.cli import main
    from daymark.mcp import call

    path = tmp_path / "reviews.db"
    with closing(Store(path)) as store:
        t = Tasks(store, actor="reader")
        t.goal("A checkable outcome", id="g")
        t.condition("A checkable condition", goal="g", id="c")
        t.add("A linked task", advances=["c"], id="t")
        cli = ["--db", str(path), "--as", "reader"]
        assert main([*cli, "guide", "g", "--json"]) == 0
        row = json.loads(capsys.readouterr().out)["conditions"][0]
        cmd = [*cli, "assess", "c", "met", "--if-version", str(row["version"]), "--if-evidence"]
        act = {"action": "assess", "id": "c", "state": "met", "expected_version": row["version"],
               "review_token": row["evidence_token"], "op": "check"}
        t.note("t", "Wait for the second check")
        assert main([*cmd, row["evidence_token"]]) == 4
        with pytest.raises(DomainError):
            call(t, "daymark_act", act)
        act["review_token"] = displayed(t)["evidence_token"]
        call(t, "daymark_act", act)
        assert t.get("c")["condition"] == "met"
        assert main([*cmd, act["review_token"], "--op", "check"]) == 0
        assert t.get("c")["version"] == 2
