"""Regressions for the second audit of the triage and bank changes."""

from __future__ import annotations

from contextlib import closing

import pytest

from daymark import DomainError, Store, Tasks, views


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def interleave(store, id, write, *, times=1):
    """Run ``write`` just after each of the next ``times`` reads of ``id`` by a verb: another writer
    getting in between the verb's read and its write, placed there instead of waited for.

    The kernel reads the record again inside its own write; a writer placed there would be inside
    that transaction, which no other process can be, so those reads are left alone.
    """
    real = {name: getattr(store, name) for name in ("get", "execute", "batch")}
    fired, busy = [], []

    def get(workspace_id, wanted):
        found = real["get"](workspace_id, wanted)
        if wanted == id and len(fired) < times and not busy:
            fired.append(True)
            busy.append(True)
            try:
                write(found)
            finally:
                busy.pop()
        return found

    def writing(name):
        def call(*args, **kwargs):
            busy.append(True)
            try:
                return real[name](*args, **kwargs)
            finally:
                busy.pop()
        return call

    store.get, store.execute, store.batch = get, writing("execute"), writing("batch")

    def restore():
        for name, original in real.items():
            setattr(store, name, original)

    return fired, restore


# -- a concurrent metadata write is never overwritten by `bank ID --note`

@pytest.mark.parametrize("project", ["bare", "widget"])
@pytest.mark.parametrize("note", [None, "Sample reason"])
@pytest.mark.parametrize("times", [1, 2])
def test_bank_keeps_a_question_asked_between_its_read_and_its_write(project, note, times):
    with closing(Store(":memory:")) as store:
        tasks, other = workspace(store), Tasks(store, actor="pat")
        capture = tasks.intake("Sample idea", project, source="chat:70:5")
        tasks.resume(capture["id"])  # still undecided, so banking it writes the intake record

        written = []

        def ask(found):
            written.append(f"sample.plugin.{len(written)}")
            other.edit(found["id"], metadata={**found["metadata"], written[-1]: {"kept": True}})

        fired, restore = interleave(store, capture["id"], ask, times=times)
        try:
            banked = tasks.bank(capture["id"], **({"note": note} if note else {}))
        finally:
            restore()
        stored = tasks.show(capture["id"])["entity"]
        assert len(fired) == times and banked["bank"] and stored["status"] == "parked"
        assert sorted(key for key in stored["metadata"] if key != views.INTAKE) == written and len(written) == times
        assert stored["metadata"][views.INTAKE] == {"untriaged": False, "source": "chat:70:5"}
        assert len(stored["notes"]) == (1 if note else 0)


def test_bank_with_a_note_keeps_an_answer_given_between_its_read_and_its_write():
    """The audit's case: a question is answered while `bank ID --note` is between read and write."""
    with closing(Store(":memory:")) as store:
        tasks, pat = workspace(store), Tasks(store, actor="pat")
        capture = tasks.intake("Sample idea", "bare")
        tasks.resume(capture["id"])
        tasks.ask(capture["id"], "Which sample colour?", to="pat")
        fired, restore = interleave(store, capture["id"], lambda found: pat.answer(found["id"], "blue"))
        try:
            tasks.bank(capture["id"], note="Sample reason")
        finally:
            restore()
        stored = tasks.show(capture["id"])["entity"]
        assert fired and stored["bank"] and stored["metadata"]["daymark.question"]["answer"]
        assert stored["metadata"][views.INTAKE] == {"untriaged": False}


def test_bank_with_a_note_and_an_explicit_version_conflicts_instead_of_rebuilding():
    with closing(Store(":memory:")) as store:
        tasks, other = workspace(store), Tasks(store, actor="pat")
        capture = tasks.intake("Sample idea", "bare")
        fired, restore = interleave(
            store, capture["id"], lambda found: other.edit(found["id"], metadata={**found["metadata"], "sample.plugin": 1}))
        try:
            with pytest.raises(DomainError) as error:
                tasks.bank(capture["id"], note="Sample reason", expected_version=1)
        finally:
            restore()
        stored = tasks.show(capture["id"])["entity"]
        assert error.value.code == "conflict" and fired
        assert stored["bank"] is None and stored["notes"] == [] and stored["metadata"]["sample.plugin"] == 1
