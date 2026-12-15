"""Edges of capture input and of the workspace boundary for the triage and source reads."""

from __future__ import annotations

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks, cli, render, views
from daymark.api import create_app


def bare(store, workspace="default"):
    tasks = Tasks(store, workspace, actor="sam")
    tasks.project("Bare", id="bare")
    return tasks


@pytest.mark.parametrize("value", [10**400, -(10**400), 2**53, float("inf"), float("-inf")])
def test_a_number_that_cannot_be_stored_exactly_is_an_ordinary_refusal(value):
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        with pytest.raises(DomainError) as error:
            tasks.intake("Sample", "bare", meta={"size": value})
        assert error.value.code == "invalid" and tasks.triage_queue() == []


def test_the_largest_exact_integer_is_kept():
    with closing(Store(":memory:")) as store:
        made = bare(store).intake("Sample", "bare", meta={"size": 2**53 - 1, "ok": True})
        assert made["metadata"][views.INTAKE]["meta"] == {"ok": True, "size": 2**53 - 1}


def test_a_source_is_trimmed_and_a_blank_one_is_taken_as_none():
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        made = tasks.intake("Sample", "bare", source="  chat:70:5\n")
        assert made["metadata"][views.INTAKE]["source"] == "chat:70:5"
        assert tasks.show("chat:70:5")["entity"]["id"] == made["id"]
        label = tasks.intake("Sample call", "bare", source="  support call ")
        assert label["metadata"][views.INTAKE]["source"] == "support call"
        for blank in ("", "   ", "\t\n"):  # nothing to say is not a reason to lose the capture
            kept = tasks.intake("Sample", "bare", source=blank)
            assert "source" not in kept["metadata"][views.INTAKE]
        with pytest.raises(DomainError) as error:
            tasks.intake("Sample", "bare", source=7)
        assert error.value.code == "invalid"
        assert len(tasks.triage_queue()) == 5


DEEP_LINK = (
    "https://chat.example.test/workspace/aaaaaaaaaaaaaaaa/thread/bbbbbbbbbbbbbbbbbbbb"
    "/message/cccccccccccccccccccc?received=2030-05-01T09:30:00Z"
)


@pytest.mark.parametrize("source", [
    DEEP_LINK,
    "a:b:" + "x" * 600,          # ID over 500
    "s" * 101 + ":kind:1",       # system over 100
    "sys:" + "k" * 101 + ":1",   # kind over 100
    "sys::1",                    # a missing part
    ":kind:1",
    "sys:kind:",
    "y" * 10_000,
])
@pytest.mark.parametrize("preset", [None, "product"])
def test_a_source_that_is_not_an_address_is_kept_as_a_label_never_refused(source, preset):
    # 0.13.0 took every one of these; refusing them lost the capture.
    with closing(Store(":memory:")) as store:
        tasks = Tasks(store, actor="sam")
        tasks.project("P", id="p", **({"preset": preset} if preset else {}))
        made = tasks.intake("Sample from a deep link", "p", source=source, op="u1")
        assert made["metadata"][views.INTAKE]["source"] == source
        assert [x["id"] for x in tasks.triage_queue()] == [made["id"]]
        assert ("captured from " + source in render.show_text(tasks.show(made["id"]))) or len(source) > 200
        with pytest.raises(DomainError) as error:
            tasks.show(source)
        assert error.value.code == "not_found"
        again = tasks.intake("Sample from a deep link", "p", source=source, op="u1")
        assert (again["id"], again["version"]) == (made["id"], 1)


def test_only_a_source_over_the_text_value_limit_is_too_long():
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        with pytest.raises(DomainError) as error:
            tasks.intake("Sample", "bare", source="y" * 10_001)
        assert error.value.code == "invalid" and tasks.triage_queue() == []


@pytest.mark.parametrize("record", ["junk", 7, ["a"], None, {"source": {"a": 1}, "meta": "junk", "untriaged": "yes"}])
def test_a_capture_record_that_is_not_what_intake_wrote_breaks_no_view(record):
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        made = tasks.intake("Sample idea", "bare", source="chat:70:5", meta={"channel": "chat"})
        other = tasks.intake("Sample other", "bare")
        tasks.edit(made["id"], metadata={views.INTAKE: record})
        # Created parked on no stage, so it still reads as a capture by its create event.
        assert {x["id"] for x in tasks.triage_queue()} == {made["id"], other["id"]}
        assert render.roadmap_text(tasks.roadmap("bare")) and tasks.plan("bare")
        assert "Sample idea" in render.triage_queue_text(tasks.triage_queue())
        assert tasks.agenda()["untriaged"] == 2
        assert "Sample idea" in render.show_text(tasks.show(made["id"]))
        done = tasks.triage(made["id"], dismiss=True)
        assert done["status"] == "cancelled"
        assert [x["id"] for x in tasks.triage_queue()] == [other["id"]]


def test_an_address_at_the_limits_is_stored_and_resolves():
    with closing(Store(":memory:")) as store:
        tasks = bare(store)
        source = "s" * 100 + ":" + "k" * 100 + ":" + "i" * 498
        made = tasks.intake("Sample", "bare", source=source)
        assert tasks.show(source=source)["entity"]["id"] == made["id"]


@pytest.mark.parametrize("priority", ["0", "2"])
def test_a_priority_without_an_id_is_refused_not_listed(tmp_path, capsys, priority):
    db = str(tmp_path / "priority.sqlite3")
    assert cli.main(["--db", db, "project", "add", "Bare", "--id", "bare"]) == 0
    capsys.readouterr()
    assert cli.main(["--db", db, "triage", "--priority", priority]) == 5
    captured = capsys.readouterr()
    assert captured.out == "" and "needs the ID" in captured.err


def test_triage_and_source_reads_stay_inside_the_callers_workspace():
    with closing(Store(":memory:")) as store:
        one, two = bare(store, "one"), bare(store, "two")
        first = one.intake("Sample milk", "bare", source="chat:70:5")
        one.intake("Sample bread", "bare", source="chat:70:5")  # Ambiguous in workspace one only.
        one.intake("Sample oats", "bare", source="chat:70:8")
        assert two.triage_queue() == [] and two.agenda()["untriaged"] == 0
        with pytest.raises(DomainError) as error:
            two.show(source="chat:70:5")
        assert error.value.code == "not_found"
        mine = two.intake("Sample tea", "bare", source="chat:70:5")
        assert two.show("chat:70:5")["entity"]["id"] == mine["id"]
        app = create_app(store, {
            "one-token": {"workspace": "one", "principal": "sam"},
            "two-token": {"workspace": "two", "principal": "pat"},
            "three-token": {"workspace": "three", "principal": "lee"},
        })
        with TestClient(app) as http:
            def get(path, token, **params):
                return http.get(path, params=params, headers={"Authorization": f"Bearer {token}"})

            source = {"system": "chat", "kind": "70", "ref_id": "5"}
            assert len(get("/v1/triage", "one-token").json()) == 3
            assert [x["id"] for x in get("/v1/triage", "two-token").json()] == [mine["id"]]
            assert get("/v1/triage", "three-token").json() == []
            assert get("/v1/triage", "three-token", project="bare").status_code == 404
            # Ambiguous where the two captures are; one answer next door; nothing in a third workspace.
            assert get("/v1/source", "one-token", **source).status_code == 409
            reply = get("/v1/source", "two-token", **source)
            assert reply.status_code == 200 and reply.json()["entity"]["id"] == mine["id"]
            assert get("/v1/source", "three-token", **source).status_code == 404
            other = get("/v1/source", "two-token", system="chat", kind="70", ref_id="8")
            assert other.status_code == 404 and first["id"] not in other.text
            assert get("/v1/context", "two-token", entity_id="chat:70:8").status_code == 404
