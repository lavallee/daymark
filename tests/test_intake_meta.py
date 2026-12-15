"""`intake` carries structured provenance: kept with the capture, replay-safe, on every surface (A34)."""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks, cli, mcp, views
from daymark.api import create_app

META = {
    "channel": "chat",
    "received_at": "2030-05-01T09:30:00Z",
    "original_path": "/inbox/sample-0005.txt",
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "attachment.1.sha256": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
}
PAIRS = [f"{key}={value}" for key, value in META.items()]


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


def bare(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    return tasks


def test_python_api_round_trips_and_survives_later_writes():
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        item = tasks.intake("Buy sample milk", "bare", source="chat:70:5", description="Two litres",
                            meta={**META, "size": 2048, "forwarded": False, "ratio": 0.5}, op="a1")
        record = tasks.show(item["id"])["entity"]["metadata"][views.INTAKE]
        assert record == {
            "untriaged": True, "source": "chat:70:5",
            "meta": {**META, "size": 2048, "forwarded": False, "ratio": 0.5},
        }
        # The description is the person's words only: provenance no longer needs a footer in it.
        assert tasks.show(item["id"])["entity"]["description"] == "Two litres"
        # A note, an edit and a triage decision all leave the provenance in place.
        tasks.note(item["id"], "Asked for oat")
        tasks.edit(item["id"], title="Buy sample oat milk")
        tasks.triage(item["id"], accept=True)
        after = tasks.show("chat:70:5")["entity"]
        assert after["status"] == "open"
        assert after["metadata"][views.INTAKE] == {"untriaged": False, "source": "chat:70:5", "meta": record["meta"]}
        # No provenance, no key.
        plain = tasks.intake("Buy sample bread", "bare")
        assert plain["metadata"][views.INTAKE] == {"untriaged": True}


def test_replay_with_the_same_operation_is_idempotent():
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        first = tasks.intake("Buy sample milk", "bare", source="chat:70:5", meta=META, op="a1")
        head = store.head("default")
        # The same request again, keys in another order and as text pairs: one capture, no new event.
        again = tasks.intake("Buy sample milk", "bare", source="chat:70:5", meta=dict(reversed(META.items())), op="a1")
        pairs = tasks.intake("Buy sample milk", "bare", source="chat:70:5", meta=list(reversed(PAIRS)), op="a1")
        assert again == first == pairs and store.head("default") == head
        assert [x["id"] for x in tasks.triage_queue()] == [first["id"]]
        # The same operation with different provenance is a different request, and is refused.
        with pytest.raises(DomainError) as error:
            tasks.intake("Buy sample milk", "bare", source="chat:70:5", meta={**META, "channel": "mail"}, op="a1")
        assert error.value.code == "conflict"
        assert tasks.show(first["id"])["entity"]["metadata"][views.INTAKE]["meta"] == META


@pytest.mark.parametrize("meta", [
    ["channel"],                      # no value separator
    ["=chat"],                        # no key
    ["channel=chat", "channel=mail"],  # a repeated key is not overwritten
    {"bad key": "x"},
    {"": "x"},
    {"k" * 65: "x"},
    {"channel": ""},
    {"channel": "x" * 2001},
    {"channel": None},
    {"channel": ["a", "b"]},
    {"channel": {"nested": 1}},
    {"channel": float("nan")},
    {f"k{n}": "x" for n in range(51)},
    "channel=chat",
])
def test_malformed_provenance_is_refused_and_nothing_is_written(meta):
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        head = store.head("default")
        with pytest.raises(DomainError) as error:
            tasks.intake("Buy sample milk", "bare", meta=meta)
        assert error.value.code == "invalid"
        assert store.head("default") == head and tasks.triage_queue() == []


def test_cli_round_trip_show_json_and_replay(tmp_path, capsys):
    db = str(tmp_path / "meta.sqlite3")
    assert run(db, "project", "add", "Bare", "--id", "bare", capsys=capsys)[0] == 0
    argv = ["intake", "Buy sample milk", "--project", "bare", "--op", "a1", "--source", "chat:70:5"]
    for pair in PAIRS:
        argv += ["--meta", pair]
    status, out, _ = run(db, *argv, "--json", capsys=capsys)
    created = json.loads(out)
    assert status == 0 and created["metadata"][views.INTAKE]["meta"] == META
    status, out, _ = run(db, *argv, "--json", capsys=capsys)
    assert status == 0 and json.loads(out) == created
    shown = json.loads(run(db, "show", created["id"], "--json", capsys=capsys)[1])["entity"]
    assert shown["metadata"][views.INTAKE] == {"untriaged": True, "source": "chat:70:5", "meta": META}
    text = run(db, "show", "chat:70:5", capsys=capsys)[1]
    assert "captured from chat:70:5" in text and "channel=chat" in text and f"sha256={META['sha256']}" in text
    assert len(json.loads(run(db, "triage", "--json", capsys=capsys)[1])) == 1
    status, _, err = run(db, "intake", "Buy sample milk", "--project", "bare", "--op", "a1", "--meta", "channel=mail", capsys=capsys)
    assert status == 4 and "conflict" in err
    status, _, err = run(db, "intake", "Sample", "--project", "bare", "--meta", "channel", capsys=capsys)
    assert status == 5 and "KEY=VALUE" in err
    status, _, err = run(db, "intake", "Sample", "--project", "bare", "--meta", "a=1", "--meta", "a=2", capsys=capsys)
    assert status == 5 and "given once" in err
    # A value may contain "=": only the first one separates.
    made = json.loads(run(db, "intake", "Sample link", "--project", "bare", "--meta", "url=https://example.test/?a=1", "--json", capsys=capsys)[1])
    assert made["metadata"][views.INTAKE]["meta"] == {"url": "https://example.test/?a=1"}


def test_mcp_and_http_carry_the_same_record():
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        arguments = {"action": "intake", "text": "Buy sample milk", "project": "bare", "source": "chat:70:5",
                     "set": PAIRS, "op": "m1"}
        made = call(tasks, "daymark_act", **arguments)
        assert not made.get("isError")
        again = call(tasks, "daymark_act", **arguments)
        assert not again.get("isError")
        (row,) = tasks.triage_queue()
        shown = call(tasks, "daymark_view", view="show", source="chat:70:5", json=True)["structuredContent"]["entity"]
        assert shown["id"] == row["id"] and shown["metadata"][views.INTAKE]["meta"] == META
        refused = call(tasks, "daymark_act", action="intake", text="Sample", project="bare", set=["channel"])
        assert refused.get("isError") and "KEY=VALUE" in refused["content"][0]["text"]
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            remote = Tasks(client, "default")
            item = remote.intake("Buy sample bread", "bare", source="chat:70:6", meta=META, op="r1")
            assert remote.intake("Buy sample bread", "bare", source="chat:70:6", meta=META, op="r1")["id"] == item["id"]
            assert remote.show("chat:70:6")["entity"]["metadata"][views.INTAKE]["meta"] == META
            assert len(tasks.triage_queue()) == 2
