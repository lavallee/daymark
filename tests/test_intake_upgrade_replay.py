"""An intake operation recorded by 0.13.0 replays after the upgrade instead of conflicting."""

from __future__ import annotations

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, views
from daymark.api import create_app
from daymark.errors import ClientError


def earlier_capture(store, op, title="Sample idea", project="bare", **extra):
    """What 0.13.0 `intake` sent: a create with no intake record."""
    payload = {"kind": "task", "title": title, "project_id": project, "priority": 0, **extra}
    if "stage" not in payload:  # 0.13.0 sent the stage alone where the project had a triage stage.
        payload["status"] = "parked"
    return store.execute("default", op, "create", payload, expected_version=0, actor="sam")


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def test_an_earlier_capture_replays_and_a_different_request_still_conflicts():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        old = earlier_capture(store, "cap-old")
        head = store.head("default")
        # 0.13.0 dropped the source on a project with no source field, so the same command replays.
        for arguments in ({}, {"source": "chat:70:5"}):
            again = tasks.intake("Sample idea", "bare", op="cap-old", **arguments)
            assert (again["id"], again["version"]) == (old["id"], 1) and again["metadata"] == {}
        assert store.head("default") == head and [x["id"] for x in tasks.triage_queue()] == [old["id"]]
        # Anything that was not the first request is still refused, and writes nothing.
        for arguments in (
            {"title": "Another idea"},
            {"title": "Sample idea", "priority": 2},
            {"title": "Sample idea", "active": True},
            {"title": "Sample idea", "meta": {"channel": "chat"}},
        ):
            with pytest.raises(DomainError) as error:
                tasks.intake(arguments.pop("title"), "bare", op="cap-old", **arguments)
            assert (error.value.code, str(error.value)) == ("conflict", "Operation ID reused with a different request")
        assert store.head("default") == head


def test_a_product_capture_with_its_source_value_replays():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        # 0.13.0 stored the source exactly as given, padding included.
        earlier_capture(store, "cap-w", "Sample zoom bug", "widget", stage="triage", type="bug",
                        values={"source": " chat:70:6 "})
        again = tasks.intake("Sample zoom bug", "widget", type="bug", source=" chat:70:6 ", op="cap-w")
        assert again["values"] == {"source": " chat:70:6 "} and again["version"] == 1
        with pytest.raises(DomainError):
            tasks.intake("Sample zoom bug", "widget", type="bug", source="chat:70:7", op="cap-w")


@pytest.mark.parametrize("source", [
    "https://chat.example.test/workspace/aaaaaaaaaaaaaaaa/thread/bbbbbbbbbbbbbbbbbbbb/message/cccccccccccccccccccc"
    + "?received=2030-05-01T09:30:00Z",
    "a:b:" + "x" * 600,
])
def test_an_earlier_capture_whose_source_is_not_an_address_replays(source):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        bare = earlier_capture(store, "u1", "Sample from a deep link")
        wide = earlier_capture(store, "u2", "Sample from a deep link", "widget", stage="triage",
                               type="feature", values={"source": source})
        head = store.head("default")
        for op, project, first in (("u1", "bare", bare), ("u2", "widget", wide)):
            again = tasks.intake("Sample from a deep link", project, source=source, op=op)
            assert (again["id"], again["version"]) == (first["id"], 1)
        assert store.head("default") == head


def test_the_fallback_never_writes_and_a_new_operation_is_a_new_capture():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        made = tasks.intake("Sample idea", "bare", source="chat:70:5", op="cap-new")
        assert made["metadata"][views.INTAKE] == {"untriaged": True, "source": "chat:70:5"}
        # A capture made by this release replays on its own payload, and a changed one conflicts.
        assert tasks.intake("Sample idea", "bare", source="chat:70:5", op="cap-new") == made
        with pytest.raises(DomainError):
            tasks.intake("Sample idea", "bare", source="chat:70:9", op="cap-new")
        assert len(tasks.triage_queue()) == 1


def test_an_earlier_capture_replays_over_http():
    with closing(Store(":memory:")) as store:
        workspace(store)
        old = earlier_capture(store, "cap-old")
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            remote = Tasks(client, "default")
            assert remote.intake("Sample idea", "bare", op="cap-old")["id"] == old["id"]
            with pytest.raises((DomainError, ClientError)):
                remote.intake("Another idea", "bare", op="cap-old")
        assert len(Tasks(store).triage_queue()) == 1


def test_an_earlier_capture_with_a_blank_source_replays_on_both_project_kinds():
    """0.13.0 kept a blank ``--source`` as the field value where the project had the field."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        for blank in ("", " "):
            on_product = earlier_capture(store, f"p{blank!r}", project="widget", stage="triage", type="bug",
                                         values={"source": blank})
            on_bare = earlier_capture(store, f"b{blank!r}")
            head = store.head("default")
            assert tasks.intake("Sample idea", "widget", type="bug", source=blank, op=f"p{blank!r}")["id"] == on_product["id"]
            assert tasks.intake("Sample idea", "bare", source=blank, op=f"b{blank!r}")["id"] == on_bare["id"]
            assert store.head("default") == head
