"""A triage disposition repeated under its operation ID returns its first result, whatever happened since.

The dispositions that carry a note (``--note``, and ``--duplicate-of``, which always writes one)
used to rebuild their request from the task as it is now, so a retry after success was refused.
"""

from __future__ import annotations

import json
import uuid
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, cli, views
from daymark.api import create_app
from daymark.errors import ClientError

DISPOSITIONS = {
    "accept": {"accept": True},
    "accept with fields": {"accept": True, "priority": 2, "impact": "high"},
    "icebox": {"icebox": True},
    "dismiss": {"dismiss": True},
    "duplicate": {"duplicate_of": "other"},
    "bank": {"bank": True},
    "bank with a date": {"bank": True, "recheck_after": "2031-01-01"},
    "stage": {"stage": "shaping"},
}
NOTES = (None, "Sample reason")
CASES = [(project, name, note) for project in ("bare", "widget") for name in DISPOSITIONS for note in NOTES
         if (project, name) != ("bare", "stage")]  # a bare project has no such stage


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    for project in ("bare", "widget"):
        tasks.add("Sample other work", project=project, id=f"other-{project}")
    return tasks


def arguments(name, project, note):
    chosen = dict(DISPOSITIONS[name])
    if "duplicate_of" in chosen:
        chosen["duplicate_of"] = f"other-{project}"
    if note:
        chosen["note"] = note
    return chosen


def disturb(tasks, item):
    """Change the task after the disposition, as later work would, so a replay cannot recompute."""
    if item["status"] == "parked":
        tasks.resume(item["id"])
        tasks.park(item["id"])
    elif item["status"] == "open":
        tasks.park(item["id"])
    tasks.note(item["id"], "Sample later note")


@pytest.mark.parametrize(("project", "name", "note"), CASES)
def test_every_disposition_replays_after_the_task_has_changed(project, name, note):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project, op="cap")
        chosen = arguments(name, project, note)
        first = tasks.triage(capture["id"], op="decide", **chosen)
        assert tasks.triage(capture["id"], op="decide", **chosen) == first  # straight away
        disturb(tasks, first)
        head, now = store.head("default"), store.get("default", capture["id"])
        assert tasks.triage(capture["id"], op="decide", **chosen) == first
        assert store.head("default") == head and store.get("default", capture["id"]) == now
        assert capture["id"] not in [x["id"] for x in tasks.triage_queue()]


@pytest.mark.parametrize("project", ["bare", "widget"])
def test_a_different_request_under_the_operation_is_still_a_conflict(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project, op="cap")
        tasks.triage(capture["id"], accept=True, note="Sample reason", op="decide")
        head = store.head("default")
        for other in (
            {"accept": True, "note": "Another reason"},
            {"icebox": True, "note": "Sample reason"},
            {"accept": True, "note": "Sample reason", "priority": 1},
            {"note": "Sample reason"},
        ):
            with pytest.raises(DomainError) as error:
                tasks.triage(capture["id"], op="decide", **other)
            assert error.value.code == "conflict", other
        with pytest.raises(DomainError):
            tasks.triage(f"other-{project}", accept=True, note="Sample reason", op="decide")
        assert store.head("default") == head


def test_a_note_alone_replays_after_the_task_has_changed():
    """With nothing else to write the note is the whole operation, recorded under the operation ID itself."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        # An open task that was never captured: accepting it writes nothing but the note.
        for op, chosen in (("n1", {"note": "Sample note"}), ("n2", {"accept": True, "note": "Sample note"})):
            item = tasks.add("Sample open work", project="bare")
            first = tasks.triage(item["id"], op=op, **chosen)
            assert first["status"] == "open" and first["version"] == 2
            tasks.park(item["id"])  # now `--accept` would have something to write
            head = store.head("default")
            assert tasks.triage(item["id"], op=op, **chosen) == first
            assert store.head("default") == head
            with pytest.raises(DomainError):
                tasks.triage(item["id"], op=op, **{**chosen, "note": "Another note"})


def recorded_by_0_14_0(store, id, op, fields, note=None):
    """The request 0.14.0 stored for a disposition: one update, or a note and an update in one atomic batch."""
    version = store.get("default", id)["version"]
    if note is None:
        return store.execute("default", op, "update", {"id": id, **fields}, expected_version=version, actor="sam")
    note_op = str(uuid.uuid5(uuid.NAMESPACE_URL, "daymark:note:" + op))
    done = store.batch("default", [
        {"operation_id": note_op, "action": "note", "payload": {"id": id, "text": note, "author": "sam"},
         "expected_version": version},
        {"operation_id": op, "action": "update", "payload": {"id": id, **fields}, "expected_version": version + 1},
    ], atomic=True, actor="sam")
    assert done["committed"]
    return done["results"][-1]["result"]


DECIDED = {views.INTAKE: {"untriaged": False}}
STORED = [
    # project, the arguments, the fields 0.14.0 sent for a capture taken by `intake`
    ("bare", {"accept": True}, {"status": "open", "metadata": DECIDED}),
    ("bare", {"icebox": True}, {"status": "parked", "metadata": DECIDED}),
    ("bare", {"dismiss": True}, {"status": "cancelled", "metadata": DECIDED}),
    ("bare", {"duplicate_of": "other-bare"}, {"status": "cancelled", "metadata": DECIDED}),
    ("bare", {"bank": True},
     {"status": "parked", "bank": {"recheck_after": None, "about": [], "watching": {}, "checked_at": None},
      "metadata": DECIDED}),
    ("widget", {"accept": True}, {"stage": "backlog", "metadata": DECIDED}),
    ("widget", {"stage": "shaping", "impact": "high"},
     {"stage": "shaping", "metadata": DECIDED, "values": {"impact": "high"}}),
    ("widget", {"icebox": True}, {"stage": "icebox", "metadata": DECIDED, "values": {"horizon": "icebox"}}),
    ("widget", {"dismiss": True}, {"stage": "dropped", "metadata": DECIDED}),
    ("widget", {"duplicate_of": "other-widget"}, {"stage": "dropped", "metadata": DECIDED}),
]


@pytest.mark.parametrize(("project", "chosen", "fields"), STORED)
@pytest.mark.parametrize("note", NOTES)
def test_a_disposition_recorded_by_0_14_0_replays_after_the_upgrade(project, chosen, fields, note):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project, op="cap")
        text = note
        if "duplicate_of" in chosen:  # 0.14.0 always wrote this note for a duplicate
            text = f"Duplicate of {chosen['duplicate_of']}" + (f". {note}" if note else "")
        first = recorded_by_0_14_0(store, capture["id"], "decide", fields, text)
        disturb(tasks, first)
        head = store.head("default")
        again = tasks.triage(capture["id"], op="decide", **chosen, **({"note": note} if note else {}))
        assert again == first and store.head("default") == head


def test_a_disposition_recorded_by_0_13_0_replays_without_an_intake_record():
    """0.13.0 kept no intake record, so its dispositions sent none; a replay must not add one."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        for index, note in enumerate(NOTES):
            old = store.execute("default", f"cap{index}", "create", {
                "kind": "task", "title": "Sample idea", "project_id": "bare", "priority": 0, "status": "parked",
            }, expected_version=0, actor="sam")
            first = recorded_by_0_14_0(store, old["id"], f"old{index}", {"status": "open"}, note)
            tasks.park(old["id"])
            head = store.head("default")
            again = tasks.triage(old["id"], accept=True, op=f"old{index}", **({"note": note} if note else {}))
            assert again == first and again["metadata"] == {} and store.head("default") == head


@pytest.mark.parametrize("state", ["archived", "cancelled"])
@pytest.mark.parametrize("note", NOTES)
def test_a_replay_survives_the_task_being_archived_or_cancelled(state, note):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", "widget", op="cap")
        chosen = {"icebox": True, **({"note": note} if note else {})}
        first = tasks.triage(capture["id"], op="decide", **chosen)
        (tasks.archive if state == "archived" else tasks.cancel)(capture["id"])
        head = store.head("default")
        assert tasks.triage(capture["id"], op="decide", **chosen) == first
        assert store.head("default") == head


def test_a_noted_disposition_replays_over_http():
    with closing(Store(":memory:")) as store:
        local = workspace(store)
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            remote = Tasks(client, "default")
            for project in ("bare", "widget"):
                capture = remote.intake("Sample idea", project, op=f"cap-{project}")
                first = remote.triage(capture["id"], dismiss=True, note="Sample reason", op=f"d-{project}")
                noted = remote.triage(f"other-{project}", note="Sample note", op=f"n-{project}")
                local.park(f"other-{project}")
                head = store.head("default")
                assert remote.triage(capture["id"], dismiss=True, note="Sample reason", op=f"d-{project}") == first
                assert remote.triage(f"other-{project}", note="Sample note", op=f"n-{project}") == noted
                assert store.head("default") == head
                with pytest.raises((DomainError, ClientError)):
                    remote.triage(capture["id"], dismiss=True, note="Another reason", op=f"d-{project}")


def test_the_command_line_replays_a_noted_disposition(tmp_path, capsys):
    db = str(tmp_path / "replay.sqlite3")

    def run(*argv):
        status = cli.main(["--db", db, "--as", "sam", *argv])
        return status, capsys.readouterr().out

    assert run("project", "add", "Widget", "--id", "widget", "--preset", "product")[0] == 0
    assert run("add", "Sample other work", "--project", "widget", "--id", "other")[0] == 0
    for flags in (["--accept", "--note", "Sample reason"], ["--duplicate-of", "other"]):
        captured = json.loads(run("intake", "Sample idea", "--project", "widget", "--json")[1])["id"]
        op = "op-" + flags[0]
        status, first = run("triage", captured, *flags, "--op", op, "--json")
        assert status == 0
        assert run("triage", captured, *flags, "--op", op, "--json") == (0, first)
