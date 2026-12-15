"""Banking a capture is a decision about it, recorded whichever command banks it (decision A36).

Observed on 0.14.0: intake, ``bank ID``, ``resume``, ``park`` returned the capture to the triage
queue, while the same steps with ``triage ID --bank`` kept it out.
"""

from __future__ import annotations

import json
import uuid
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, cli, views
from daymark.api import create_app

PROJECTS = ("bare", "widget")
BANK = {"recheck_after": None, "about": [], "watching": {}, "checked_at": None}


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def queue(tasks):
    return [x["id"] for x in tasks.triage_queue()]


def comes_back(tasks, id):
    """Take the task out of the bank and shelve it again; say whether it then awaits triage."""
    tasks.resume(id)
    tasks.park(id)
    return id in queue(tasks)


def earlier_capture(store, project, op):
    """What 0.13.0 `intake` wrote: no intake record; the triage stage where the project has one."""
    where = {"stage": "triage"} if project == "widget" else {"status": "parked"}
    return store.execute("default", op, "create", {
        "kind": "task", "title": "Earlier sample", "project_id": project, "priority": 0, **where,
    }, expected_version=0, actor="sam")


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("how", ["bank", "bank with a note", "triage"])
def test_a_banked_capture_stays_decided_whichever_command_banked_it(project, how):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project, source="chat:70:5", meta={"channel": "chat"})
        assert queue(tasks) == [capture["id"]]
        if how == "triage":
            banked = tasks.triage(capture["id"], bank=True)
        else:
            banked = tasks.bank(capture["id"], **({"note": "Sample reason"} if "note" in how else {}))
        # Only the flag changes: the source and the provenance stay (A34).
        assert banked["metadata"][views.INTAKE] == {"untriaged": False, "source": "chat:70:5", "meta": {"channel": "chat"}}
        assert banked["bank"] and queue(tasks) == []
        assert not comes_back(tasks, capture["id"])
        assert tasks.agenda()["untriaged"] == 0


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("how", ["bank", "triage"])
def test_a_capture_from_an_earlier_release_is_decided_by_banking_it(project, how):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        old = earlier_capture(store, project, "cap-old")
        assert queue(tasks) == [old["id"]]
        banked = tasks.bank(old["id"]) if how == "bank" else tasks.triage(old["id"], bank=True)
        assert banked["metadata"] == {views.INTAKE: {"untriaged": False}}
        assert not comes_back(tasks, old["id"])


@pytest.mark.parametrize("project", PROJECTS)
def test_a_task_that_was_never_captured_gets_no_record(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.add("Sample open work", project=project, id="open")
        tasks.add("Sample shelved work", project=project, id="shelved")
        tasks.park("shelved")
        tasks.intake("Sample active capture", project, active=True, op="active")
        active = tasks.intake("Sample active capture", project, active=True, op="active")
        for id in ("open", "shelved", active["id"]):
            before = tasks.show(id)["entity"]["metadata"]
            banked = tasks.bank(id)
            assert banked["bank"] and banked["metadata"] == before
        assert tasks.show("open")["entity"]["metadata"] == {} == tasks.show("shelved")["entity"]["metadata"]
        assert queue(tasks) == []


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("note", [None, "Sample reason"])
def test_bank_replays_after_the_capture_has_changed(project, note):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project)
        chosen = {"recheck_after": "2031-01-01", **({"note": note} if note else {})}
        first = tasks.bank(capture["id"], op="bank-1", **chosen)
        assert tasks.bank(capture["id"], op="bank-1", **chosen) == first
        assert not comes_back(tasks, capture["id"])
        head = store.head("default")
        assert tasks.bank(capture["id"], op="bank-1", **chosen) == first
        assert store.head("default") == head and tasks.show(capture["id"])["entity"]["bank"] is None
        with pytest.raises(DomainError) as error:
            tasks.bank(capture["id"], op="bank-1", **{**chosen, "recheck_after": "2032-01-01"})
        assert error.value.code == "conflict"


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("note", [None, "Sample reason"])
def test_a_bank_recorded_by_0_14_0_replays_after_the_upgrade(project, note):
    """0.14.0 `bank ID` sent the status and the bank record and nothing else, on a capture too."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project)
        fields = {"id": capture["id"], "status": "parked", "bank": dict(BANK)}
        if note is None:
            first = store.execute("default", "bank-old", "update", fields, expected_version=1, actor="sam")
        else:
            note_op = str(uuid.uuid5(uuid.NAMESPACE_URL, "daymark:note:bank-old"))
            done = store.batch("default", [
                {"operation_id": note_op, "action": "note", "expected_version": 1,
                 "payload": {"id": capture["id"], "text": note, "author": "sam"}},
                {"operation_id": "bank-old", "action": "update", "payload": fields, "expected_version": 2},
            ], atomic=True, actor="sam")
            first = done["results"][-1]["result"]
        assert first["metadata"] == {views.INTAKE: {"untriaged": True}}
        chosen = {"note": note} if note else {}
        head = store.head("default")
        assert tasks.bank(capture["id"], op="bank-old", **chosen) == first
        tasks.note(capture["id"], "Sample later note")
        head = store.head("default")
        assert tasks.bank(capture["id"], op="bank-old", **chosen) == first and store.head("default") == head
        # The earlier write recorded no decision and a replay cannot add one. Banking it again does.
        again = tasks.bank(capture["id"], op="bank-new")
        assert again["metadata"] == {views.INTAKE: {"untriaged": False}}
        assert tasks.bank(capture["id"], op="bank-new") == again
        assert not comes_back(tasks, capture["id"])


@pytest.mark.parametrize("project", PROJECTS)
def test_a_decided_capture_is_written_once(project):
    """Banking, keeping and re-banking a capture that is already decided leaves its record alone."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project, source="chat:70:5")
        tasks.triage(capture["id"], accept=True)
        record = {"untriaged": False, "source": "chat:70:5"}
        for step in (tasks.bank, tasks.bank_keep, tasks.bank):
            assert step(capture["id"])["metadata"] == {views.INTAKE: record}
        taken_into_the_bank = tasks.intake("Sample banked idea", project, bank=True)
        assert tasks.bank(taken_into_the_bank["id"], recheck_after="2031-01-01")["metadata"] == {
            views.INTAKE: {"untriaged": False}}


@pytest.mark.parametrize("project", PROJECTS)
def test_what_is_not_live_is_still_refused_and_keeps_its_record(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        gone = tasks.intake("Sample archived idea", project)
        dropped = tasks.intake("Sample cancelled idea", project)
        tasks.archive(gone["id"])
        tasks.cancel(dropped["id"])
        head = store.head("default")
        for id in (gone["id"], dropped["id"]):
            with pytest.raises(DomainError) as error:
                tasks.bank(id)
            assert error.value.code in ("invalid", "conflict")
            assert tasks.show(id)["entity"]["metadata"] == {views.INTAKE: {"untriaged": True}}
        assert store.head("default") == head and queue(tasks) == []


def test_another_writer_s_metadata_is_kept():
    """The record is written from the read the write is versioned against, as `triage ID` writes it."""
    with closing(Store(":memory:")) as store:
        tasks, other = workspace(store), Tasks(store, actor="pat")
        capture = tasks.intake("Sample idea", "bare")
        real, fired = store.get, []

        def get(workspace_id, id):
            found = real(workspace_id, id)
            if id == capture["id"] and not fired:
                fired.append(True)  # After bank has read the record, and before it writes.
                other.edit(id, metadata={**found["metadata"], "sample.plugin": {"kept": True}})
            return found

        store.get = get
        try:
            banked = tasks.bank(capture["id"])
        finally:
            store.get = real
        assert fired and banked["metadata"] == {"sample.plugin": {"kept": True}, views.INTAKE: {"untriaged": False}}


def test_bank_over_http_records_the_decision():
    with closing(Store(":memory:")) as store:
        workspace(store)
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            remote = Tasks(client, "default")
            for project in PROJECTS:
                capture = remote.intake("Sample idea", project)
                old = earlier_capture(store, project, f"old-{project}")
                first = remote.bank(capture["id"], note="Sample reason", op=f"bank-{project}")
                assert remote.bank(old["id"])["metadata"] == {views.INTAKE: {"untriaged": False}}
                assert not comes_back(remote, capture["id"]) and not comes_back(remote, old["id"])
                assert remote.bank(capture["id"], note="Sample reason", op=f"bank-{project}") == first


@pytest.mark.parametrize("preset", [None, "product"])
def test_the_command_line_steps_from_the_report(tmp_path, capsys, preset):
    db = str(tmp_path / "bank.sqlite3")

    def run(*argv):
        status = cli.main(["--db", db, "--as", "sam", *argv])
        return status, capsys.readouterr().out

    assert run("project", "add", "Sample", "--id", "p", *(["--preset", preset] if preset else []))[0] == 0
    captured = json.loads(run("intake", "Sample idea", "--project", "p", "--json")[1])["id"]
    assert [x["id"] for x in json.loads(run("triage", "--json")[1])] == [captured]
    status, first = run("bank", captured, "--op", "bank-1", "--json")
    assert status == 0 and run("bank", captured, "--op", "bank-1", "--json") == (0, first)
    assert run("resume", captured)[0] == 0 and run("park", captured)[0] == 0
    assert json.loads(run("triage", "--json")[1]) == []
    assert run("bank", captured, "--op", "bank-1", "--json") == (0, first)
    assert json.loads(run("agenda", "--json")[1])["untriaged"] == 0


@pytest.mark.parametrize("project", PROJECTS)
def test_triage_bank_under_one_operation_with_another_date_is_a_conflict(project):
    """It used to return the first result whatever date the retry asked for."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project)
        first = tasks.triage(capture["id"], bank=True, recheck_after="2031-01-01", op="tri-1")
        assert tasks.triage(capture["id"], bank=True, recheck_after="2031-01-01", op="tri-1") == first
        for other in ("2032-02-02", None):
            with pytest.raises(DomainError) as error:
                tasks.triage(capture["id"], bank=True, recheck_after=other, op="tri-1")
            assert error.value.code == "conflict"


def test_a_0_14_0_disposition_on_an_earlier_capture_in_the_triage_stage_replays_without_a_record():
    """0.14.0 wrote no record for a task in the triage stage; a retry of that operation must not add one."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        old = earlier_capture(store, "widget", "cap-old")
        first = store.execute("default", "tri-old", "update", {"id": old["id"], "stage": "backlog"},
                              expected_version=1, actor="sam")
        head = store.head("default")
        again = tasks.triage(old["id"], accept=True, op="tri-old")
        assert again == first and again["metadata"] == {} and store.head("default") == head
        # A new decision on one that still waits writes the record.
        other = earlier_capture(store, "widget", "cap-other")
        assert tasks.triage(other["id"], accept=True)["metadata"] == {views.INTAKE: {"untriaged": False}}
