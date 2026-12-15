"""`bank ID` repeated under its operation ID returns its first result.

Observed on 0.14.0: every retry of `bank ID --op X` without a note was refused as a different
request, because the retry sent back the `since` stamp the kernel had added to the first one.
"""

from __future__ import annotations

import json
import uuid
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, cli
from daymark.api import create_app

PROJECTS = ("bare", "widget")
REQUESTS = [{}, {"recheck_after": "2031-01-01"}, {"about": ["watched"]}, {"note": "Sample reason"},
            {"note": "Sample reason", "about": ["watched"], "recheck_after": "2031-01-01"}]


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    for project in PROJECTS:
        tasks.add("Sample idle work", project=project, id=f"idle-{project}")
    tasks.add("Sample watched work", id="watched")
    return tasks


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("request_", REQUESTS, ids=lambda r: "+".join(sorted(r)) or "plain")
def test_bank_replays_at_once_and_after_everything_has_changed(project, request_):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        id = f"idle-{project}"
        first = tasks.bank(id, op="bank-1", **request_)
        assert first["status"] == "parked" and first["bank"]["since"]
        assert tasks.bank(id, op="bank-1", **request_) == first
        # What it watches changes state, and the task itself leaves the bank.
        tasks.done("watched")
        tasks.resume(id)
        head = store.head("default")
        assert tasks.bank(id, op="bank-1", **request_) == first
        assert store.head("default") == head and tasks.show(id)["entity"]["status"] == "open"
        others = [{**request_, "recheck_after": "2032-02-02"}, {**request_, "about": [f"idle-{PROJECTS[project == 'bare']}"]}]
        others += [{k: v for k, v in request_.items() if k != dropped} for dropped in ("recheck_after", "about")
                   if dropped in request_]
        for other in others:
            with pytest.raises(DomainError) as error:
                tasks.bank(id, op="bank-1", **other)
            assert error.value.code == "conflict" and store.head("default") == head, other


@pytest.mark.parametrize("state", ["archived", "cancelled"])
@pytest.mark.parametrize("note", [None, "Sample reason"])
def test_a_replay_survives_the_task_being_archived_or_cancelled(state, note):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        chosen = {"note": note} if note else {}
        first = tasks.bank("idle-bare", op="bank-1", **chosen)
        (tasks.archive if state == "archived" else tasks.cancel)("idle-bare")
        head = store.head("default")
        assert tasks.bank("idle-bare", op="bank-1", **chosen) == first and store.head("default") == head
        with pytest.raises(DomainError) as error:  # A new request on it is refused, as before.
            tasks.bank("idle-bare", op="bank-2", **chosen)
        assert error.value.code in ("invalid", "conflict") and store.head("default") == head


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("note", [None, "Sample reason"])
def test_a_bank_recorded_by_0_14_0_replays_after_the_upgrade(project, note):
    """The stored request: status and a bank record without `since`; with a note, an atomic pair."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        id = f"idle-{project}"
        fields = {"id": id, "status": "parked",
                  "bank": {"recheck_after": None, "about": ["watched"], "watching": {"watched": "open"}, "checked_at": None}}
        if note is None:
            first = store.execute("default", "bank-old", "update", fields, expected_version=1, actor="sam")
        else:
            note_op = str(uuid.uuid5(uuid.NAMESPACE_URL, "daymark:note:bank-old"))
            done = store.batch("default", [
                {"operation_id": note_op, "action": "note", "expected_version": 1,
                 "payload": {"id": id, "text": note, "author": "sam"}},
                {"operation_id": "bank-old", "action": "update", "payload": fields, "expected_version": 2},
            ], atomic=True, actor="sam")
            assert done["committed"]
            first = done["results"][-1]["result"]
        chosen = {"about": ["watched"], **({"note": note} if note else {})}
        assert tasks.bank(id, op="bank-old", **chosen) == first
        tasks.done("watched")
        tasks.resume(id)
        head = store.head("default")
        assert tasks.bank(id, op="bank-old", **chosen) == first and store.head("default") == head


def test_bank_replays_over_http_and_from_the_command_line(tmp_path, capsys):
    with closing(Store(":memory:")) as store:
        workspace(store)
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            remote = Tasks(client, "default")
            for op, chosen in (("h1", {}), ("h2", {"note": "Sample reason"})):
                first = remote.bank("idle-bare", op=op, **chosen)
                remote.resume("idle-bare")
                assert remote.bank("idle-bare", op=op, **chosen) == first

    db = str(tmp_path / "bank.sqlite3")

    def run(*argv):
        status = cli.main(["--db", db, "--as", "sam", *argv])
        return status, capsys.readouterr().out

    assert run("add", "Sample idle work", "--id", "idle")[0] == 0
    status, first = run("bank", "idle", "--recheck-after", "2031-01-01", "--op", "bank-1", "--json")
    assert status == 0 and json.loads(first)["id"] == "idle"
    assert run("bank", "idle", "--recheck-after", "2031-01-01", "--op", "bank-1", "--json") == (0, first)
