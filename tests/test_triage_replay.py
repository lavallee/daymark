"""`triage ID` replays, guards its metadata write, and leaves never-captured tasks unmarked."""

from __future__ import annotations

from contextlib import closing

import pytest

from daymark import DomainError, Store, Tasks, views

DISPOSITIONS = {
    "accept": {"accept": True},
    "dismiss": {"dismiss": True},
    "stage": {"stage": "shaping"},
    "bank": {"bank": True},
    "icebox": {"icebox": True},
}


def project(store, preset):
    tasks = Tasks(store, actor="sam")
    tasks.project("Sample", id="p", **({"preset": preset} if preset else {}))
    return tasks


@pytest.mark.parametrize("preset", ["product", None])
@pytest.mark.parametrize("name", sorted(DISPOSITIONS))
def test_a_disposition_replayed_with_the_same_operation_returns_the_first_result(preset, name):
    arguments = dict(DISPOSITIONS[name])
    if name == "stage" and preset is None:
        arguments = {"stage": "todo"}
    with closing(Store(":memory:")) as store:
        tasks = project(store, preset)
        item = tasks.intake("Sample idea", "p", op="cap-1")
        first = tasks.triage(item["id"], op="tri-1", **arguments)
        head = store.head("default")
        again = tasks.triage(item["id"], op="tri-1", **arguments)
        assert (again["id"], again["version"]) == (first["id"], first["version"]) == (item["id"], 2)
        assert again == first and store.head("default") == head
        assert tasks.triage_queue() == []
        # The same operation ID with another disposition is a different request.
        other = {"dismiss": True} if name != "dismiss" else {"accept": True}
        with pytest.raises(DomainError) as error:
            tasks.triage(item["id"], op="tri-1", **other)
        assert error.value.code == "conflict"


def test_bank_with_a_recheck_date_replays():
    with closing(Store(":memory:")) as store:
        tasks = project(store, None)
        item = tasks.intake("Sample idea", "p")
        first = tasks.triage(item["id"], bank=True, recheck_after="2099-01-01", op="tri-1")
        assert tasks.triage(item["id"], bank=True, recheck_after="2099-01-01", op="tri-1") == first


def test_a_concurrent_metadata_write_is_not_overwritten():
    """Another writer adds a metadata key between triage's read and its write."""
    with closing(Store(":memory:")) as store:
        tasks, other = project(store, None), Tasks(store, actor="pat")
        item = tasks.intake("Sample idea", "p", source="chat:70:5")
        real, fired = store.get, []

        def get(workspace, id):
            found = real(workspace, id)
            if id == item["id"] and not fired:
                fired.append(True)  # After triage has read the record, and before it writes.
                other.edit(id, metadata={**found["metadata"], "sample.plugin": {"kept": True}})
            return found

        store.get = get
        try:
            decided = tasks.triage(item["id"], icebox=True)
        finally:
            store.get = real
        assert fired and decided["version"] == 3
        stored = tasks.show(item["id"])["entity"]["metadata"]
        assert stored == {"sample.plugin": {"kept": True}, views.INTAKE: {"untriaged": False, "source": "chat:70:5"}}


def test_a_task_that_was_never_captured_is_not_marked():
    with closing(Store(":memory:")) as store:
        tasks = project(store, None)
        tasks.add("Plain sample", project="p", id="plain")
        # As in 0.13.0: nothing to accept on an open task with no stage to move to.
        with pytest.raises(DomainError) as error:
            tasks.triage("plain", accept=True)
        assert (error.value.code, str(error.value)) == ("invalid", "Nothing to update in triage")
        assert tasks.show("plain")["entity"]["version"] == 1
        # A task a person shelved keeps the 0.13.0 results, with no intake record written.
        tasks.park("plain")
        iced = tasks.triage("plain", icebox=True)
        assert iced["status"] == "parked" and iced["metadata"] == {}
        accepted = tasks.triage("plain", accept=True)
        assert accepted["status"] == "open" and accepted["metadata"] == {}
        assert tasks.triage_queue() == [] and tasks.agenda()["untriaged"] == 0


def test_icebox_on_a_stage_less_project_decides_a_capture():
    """0.13.0 already accepted this write; what is new is that it takes the capture out of the queue."""
    with closing(Store(":memory:")) as store:
        tasks = project(store, None)
        new = tasks.intake("Sample idea", "p")
        iced = tasks.triage(new["id"], icebox=True)
        assert (iced["status"], iced["version"], iced["metadata"]) == ("parked", 2, {views.INTAKE: {"untriaged": False}})
        # A capture from an earlier release has no record; the decision writes one.
        store.execute("default", "c1", "create", {
            "kind": "task", "id": "old", "title": "Earlier sample", "project_id": "p", "status": "parked",
        }, expected_version=0)
        assert [x["id"] for x in tasks.triage_queue()] == ["old"]
        first = tasks.triage("old", icebox=True, op="tri-old")
        assert first["metadata"] == {views.INTAKE: {"untriaged": False}} and tasks.triage_queue() == []
        assert tasks.triage("old", icebox=True, op="tri-old") == first
