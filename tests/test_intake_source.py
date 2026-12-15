"""An `intake --source` reads in place of the ID wherever an exact source does (A33)."""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, cli, mcp, views
from daymark.api import create_app
from daymark.errors import ClientError

SOURCE = "chat:70:5"


def run(db, *argv, capsys):
    status = cli.main(["--db", db, "--as", "sam", *argv])
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def call(tasks, name, **arguments):
    reply = mcp.handle(
        tasks,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
    )
    return reply["result"] if "result" in reply else reply["error"]


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def test_the_source_is_kept_on_a_project_with_no_source_field():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        bare = tasks.intake("Buy sample milk", "bare", source=SOURCE, op="a1")
        # 0.13.0 dropped the text here: the project declares no `source` field.
        assert bare["values"] == {} and bare["metadata"][views.INTAKE]["source"] == SOURCE
        product = tasks.intake("Sample zoom bug", "widget", source="chat:70:6", op="a2")
        assert product["values"]["source"] == "chat:70:6" and views.capture_source(product) == "chat:70:6"
        assert [x["source"] for x in tasks.roadmap("bare")["triage"]] == [SOURCE]
        assert [x["source"] for x in tasks.triage_queue()] == [SOURCE, "chat:70:6"]
        with pytest.raises(DomainError) as error:
            tasks.intake("Too long", "bare", source="x" * 10_001)
        assert error.value.code == "invalid"


def test_every_source_read_resolves_an_intake_source():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        item = tasks.intake("Buy sample milk", "bare", source=SOURCE, op="a1")
        tasks.note(item["id"], "Asked for oat")
        tasks.edit(item["id"], title="Buy sample oat milk")
        for read in (lambda **how: tasks.show(**how)["entity"]["id"], lambda **how: tasks.brief(**how)["id"]):
            assert read(source=SOURCE) == item["id"]  # --source SYSTEM:KIND:ID
            assert read(id=SOURCE) == item["id"]  # the same text in place of the ID
        brief = tasks.brief(source=SOURCE)
        assert tasks.read_note(None, brief["notes"][0]["id"], source=SOURCE)["text"] == "Asked for oat"
        assert tasks.read_note(SOURCE, brief["notes"][0]["id"])["text"] == "Asked for oat"
        assert tasks.changes_since(source=SOURCE, version=1) == tasks.changes_since(item["id"], version=1)
        assert tasks.changes_since(SOURCE, version=1) == tasks.changes_since(item["id"], version=1)
        found = tasks.search(source=SOURCE)
        assert [x["id"] for x in found["items"]] == [item["id"]]
        # A label is an address for live work only: archived, it no longer answers by source.
        tasks.archive(item["id"])
        with pytest.raises(DomainError) as error:
            tasks.show(source=SOURCE)
        assert error.value.code == "not_found"
        assert tasks.show(item["id"])["entity"]["archived"]


def test_an_id_always_wins_over_a_source_of_the_same_text():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Buy sample milk", "bare", source=SOURCE)
        tasks.add("A task whose ID looks like a source", id=SOURCE)
        assert tasks.show(SOURCE)["entity"]["title"] == "A task whose ID looks like a source"
        assert tasks.brief(SOURCE)["id"] == SOURCE
        # Asked for explicitly as a source, the capture answers.
        assert tasks.show(source=SOURCE)["entity"]["id"] == capture["id"]


def test_more_than_one_match_is_refused_with_the_ids():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        first = tasks.intake("Buy sample milk", "bare", source=SOURCE, op="a1")
        second = tasks.intake("Buy sample bread", "bare", source=SOURCE, op="a2")
        ids = sorted([first["id"], second["id"]])
        for read in (lambda: tasks.show(source=SOURCE), lambda: tasks.show(SOURCE), lambda: tasks.brief(source=SOURCE),
                     lambda: tasks.changes_since(SOURCE, version=1)):
            with pytest.raises(DomainError) as error:
                read()
            assert error.value.code == "conflict" and str(error.value) == "2 items match this source"
            assert error.value.details[0] == "Matching IDs: " + ", ".join(ids)
        # The filtered search keeps its contract of at most one exact match, so it refuses too.
        with pytest.raises(DomainError) as error:
            tasks.search(source=SOURCE)
        assert error.value.code == "conflict" and error.value.details[0] == "Matching IDs: " + ", ".join(ids)
        # Both stay findable by text, and the triage list prints the source beside each ID.
        assert sorted(x["id"] for x in tasks.find("sample")) == ids
        assert [(x["id"], x["source"]) for x in tasks.triage_queue()] == [(first["id"], SOURCE), (second["id"], SOURCE)]
        # A dismissed capture stops matching, so the remaining one answers.
        tasks.triage(second["id"], dismiss=True)
        assert tasks.show(source=SOURCE)["entity"]["id"] == first["id"]


def test_a_kernel_source_reference_wins_outright_over_any_label():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.add("Sample ticket", source="gh:issue:1", id="tick")
        tasks.add("Sample other", project="widget", id="oth")
        tasks.edit("oth", values={"source": "gh:issue:1"})
        tasks.intake("Captured from the same ticket", "bare", source="gh:issue:1")
        for read in (lambda: tasks.show(source="gh:issue:1")["entity"]["id"], lambda: tasks.show("gh:issue:1")["entity"]["id"],
                     lambda: tasks.brief(source="gh:issue:1")["id"],
                     lambda: tasks.search(source="gh:issue:1")["items"][0]["id"]):
            assert read() == "tick"
        tasks.archive("oth")
        assert tasks.show(source="gh:issue:1")["entity"]["id"] == "tick"
        # The reference keeps answering for an archived owner, as it always has.
        tasks.archive("tick")
        assert tasks.show(source="gh:issue:1")["entity"]["id"] == "tick"


def test_a_capture_from_an_earlier_release_resolves_through_its_project_field():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        store.execute("default", "old", "create", {
            "kind": "task", "id": "old", "title": "Sample zoom bug", "project_id": "widget", "stage": "triage",
            "values": {"source": "chat:70:6"},
        }, expected_version=0)
        assert tasks.show("old")["entity"]["metadata"] == {}
        assert tasks.show(source="chat:70:6")["entity"]["id"] == "old"
        assert tasks.show("chat:70:6")["entity"]["id"] == "old"


def test_what_does_not_resolve_says_so():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.intake("Heard in a sample call", "bare", source="support call")
        for missing in ("chat:70:404", "plain-id", "a::b"):
            with pytest.raises(DomainError) as error:
                tasks.show(missing)
            assert (error.value.code, str(error.value)) == ("not_found", "Entity not found")
        with pytest.raises(DomainError) as error:
            tasks.show(source="chat:70:404")
        assert (error.value.code, str(error.value)) == ("not_found", "No entity owns this source")
        # Free text is a label. Only SYSTEM:KIND:ID is an address; find still reaches the item by title.
        with pytest.raises(DomainError) as error:
            tasks.show(source="support call")
        assert error.value.code == "invalid"
        assert [x["title"] for x in tasks.find("sample call")] == ["Heard in a sample call"]


def test_cli_show_and_find(tmp_path, capsys):
    db = str(tmp_path / "source.sqlite3")
    assert run(db, "project", "add", "Bare", "--id", "bare", capsys=capsys)[0] == 0
    item = json.loads(run(db, "intake", "Buy sample milk", "--project", "bare", "--op", "a1",
                          "--source", SOURCE, "--json", capsys=capsys)[1])
    for argv in (("show", SOURCE), ("show", "--source", SOURCE)):
        status, out, _ = run(db, *argv, "--json", capsys=capsys)
        assert status == 0 and json.loads(out)["entity"]["id"] == item["id"]
    assert item["id"] in run(db, "show", SOURCE, "--brief", capsys=capsys)[1]
    assert f"captured from {SOURCE}" in run(db, "show", SOURCE, capsys=capsys)[1]
    assert item["id"] in run(db, "find", "--source", SOURCE, capsys=capsys)[1]
    assert SOURCE in run(db, "roadmap", "bare", capsys=capsys)[1]
    assert SOURCE in run(db, "triage", capsys=capsys)[1]
    assert run(db, "intake", "Buy sample bread", "--project", "bare", "--op", "a2", "--source", SOURCE, capsys=capsys)[0] == 0
    status, _, err = run(db, "show", SOURCE, capsys=capsys)
    assert status == 4 and "2 items match this source" in err and item["id"] in err


def test_mcp_and_http_resolve_it_too():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        made = call(tasks, "daymark_act", action="intake", text="Buy sample milk", project="bare", source=SOURCE, op="m1")
        assert not made.get("isError")
        (item,) = tasks.triage_queue()
        assert item["source"] == SOURCE
        for selector in ({"source": SOURCE}, {"id": SOURCE}):
            shown = call(tasks, "daymark_view", view="show", json=True, **selector)
            assert shown["structuredContent"]["entity"]["id"] == item["id"]
        found = call(tasks, "daymark_view", view="find", source=SOURCE, json=True)["structuredContent"]
        assert [x["id"] for x in found["items"]] == [item["id"]]
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http:
            headers = {"Authorization": "Bearer token"}
            reply = http.get("/v1/source", params={"system": "chat", "kind": "70", "ref_id": "5"}, headers=headers)
            assert reply.status_code == 200 and reply.json()["entity"]["id"] == item["id"]
            with Client("http://testserver", "token", transport=http._transport, read_only=True) as client:
                remote = Tasks(client, "default")
                assert remote.show(source=SOURCE)["entity"]["id"] == item["id"]
                assert remote.show(SOURCE)["entity"]["id"] == item["id"]
                assert remote.brief(SOURCE)["id"] == item["id"]
                other = tasks.intake("Buy sample bread", "bare", source=SOURCE)
                # The HTTP boundary redacts every error detail, so the service answers 409 without
                # the IDs. The triage list, which prints each source, is how to tell them apart there.
                reply = http.get("/v1/source", params={"system": "chat", "kind": "70", "ref_id": "5"}, headers=headers)
                assert reply.status_code == 409 and reply.json() == {"detail": "Operation conflict"}
                with pytest.raises(ClientError) as refused:
                    remote.show(SOURCE)
                assert refused.value.status_code == 409
                assert [x["id"] for x in remote.triage_queue()] == [item["id"], other["id"]]
