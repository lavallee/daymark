"""The same request may complete while a second caller is reading its input."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, ClientError, DomainError, Store, Tasks
from daymark.api import create_app


@pytest.fixture(params=["local", "http"])
def team(request):
    with closing(Store(":memory:")) as store:
        local = Tasks(store, actor="worker")
        local.goal("A complete index", id="g")
        local.condition("Entries agree", id="c", goal="g")
        local.add("Look up entries", id="work")
        if request.param == "local":
            yield local, store
            return
        app = create_app(store, {"test": {"workspace": "default", "principal": "worker"}})
        with TestClient(app) as http, Client("http://testserver", "test", transport=http._transport) as client:
            yield Tasks(client, actor="worker"), store


def during_get(monkeypatch, tasks, store, target, write):
    """Commit after the first empty receipt lookup and before returning the input."""
    first = {}
    original = tasks.engine.get

    def get(*args):
        if args[-1] == target:
            monkeypatch.setattr(tasks.engine, "get", original)
            first["result"] = write()
            first["head"] = store.head("default")
        return original(*args)

    monkeypatch.setattr(tasks.engine, "get", get)
    return first


@pytest.mark.parametrize("verb", [
    "note", "assess", "assess-note", "link", "report", "answer", "answer-unversioned",
    "bank", "bank-note", "bank-reviewed", "pin",
])
def test_concurrent_identical_request_replays_exactly_once(team, monkeypatch, verb):
    t, store = team
    target = "work"
    if verb.startswith("assess"):
        target = "c"
    elif verb == "pin":
        target = "g"
    elif verb.startswith("bank"):
        t.bank("work", about=["c"])
    elif verb == "report":
        target = "path"
        t.path("c", "Inspect entries", test="Compare spelling", stop="Mismatch", reviewer="desk", id=target)
        t.accept(target)
    elif verb.startswith("answer"):
        Tasks(store, actor="desk").ask(target, "Check the ledger?", to="worker")
    options = {"op": "same", "expected_version": t.get(target)["version"]}
    if verb == "answer-unversioned":
        options.pop("expected_version")
    if verb == "bank-reviewed":
        options["review_token"] = t.show(target)["review_token"]

    def write():
        if verb == "note":
            return t.note(target, "Read the entries", **options)
        if verb.startswith("assess"):
            note = "Signed copy" if verb == "assess-note" else None
            return t.assess(target, "met", evidence_refs=["copy:1"], evidence=note, **options)
        if verb == "link":
            return t.link(target, "c", **options)
        if verb == "report":
            return t.report(target, "against", evidence="One mismatch", ref="copy:1", **options)
        if verb.startswith("answer"):
            return t.answer(target, "Yes", **options)
        if verb.startswith("bank"):
            return t.bank_keep(target, note=None if verb == "bank" else "Read later", **options)
        return t.set_bottleneck(target, "c", **options)

    first = during_get(monkeypatch, t, store, target, write)
    assert write() == first["result"]
    assert store.head("default") == first["head"]


def test_receipt_appearing_during_read_still_checks_the_request(team, monkeypatch):
    t, store = team
    options = {"op": "same", "expected_version": 1}
    first = during_get(monkeypatch, t, store, "c", lambda: t.assess("c", "unmet", **options))
    with pytest.raises(ClientError if isinstance(t.engine, Client) else DomainError) as conflict:
        t.assess("c", "met", **options)
    assert conflict.value.code == "conflict"
    assert t.get("c") == first["result"]
    assert store.head("default") == first["head"]
