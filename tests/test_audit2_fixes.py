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


# -- an operation ID recorded by another kind of write is a conflict, never a crash or a false success

def cli_run(db, capsys, *argv):
    from daymark import cli

    status = cli.main(["--db", db, "--as", "sam", *argv])
    captured = capsys.readouterr()
    return status, captured.out + captured.err


FIRST_WRITES = {
    "edit": lambda tasks, id, op: tasks.edit(id, title="Sample renamed", op=op),
    "park": lambda tasks, id, op: tasks.park(id, op=op),
    "note": lambda tasks, id, op: tasks.note(id, "Sample note", op=op),
    "triage accept": lambda tasks, id, op: tasks.triage(id, accept=True, op=op),
    "triage accept, noted": lambda tasks, id, op: tasks.triage(id, accept=True, note="Sample note", op=op),
}
BANKING = {
    "bank": lambda tasks, id, op: tasks.bank(id, op=op),
    "bank, noted": lambda tasks, id, op: tasks.bank(id, note="Sample note", op=op),
    "bank with a date": lambda tasks, id, op: tasks.bank(id, recheck_after="2031-01-01", op=op),
    "triage bank": lambda tasks, id, op: tasks.triage(id, bank=True, op=op),
    "triage bank, noted": lambda tasks, id, op: tasks.triage(id, bank=True, note="Sample note", op=op),
}


@pytest.mark.parametrize("project", ["bare", "widget"])
@pytest.mark.parametrize("first", sorted(FIRST_WRITES))
@pytest.mark.parametrize("second", sorted(BANKING))
def test_banking_under_an_operation_that_recorded_another_write_is_a_conflict(project, first, second):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project)
        if first == "park":
            tasks.resume(capture["id"])
        FIRST_WRITES[first](tasks, capture["id"], "shared")
        head, before = store.head("default"), tasks.show(capture["id"])["entity"]
        with pytest.raises(DomainError) as error:
            BANKING[second](tasks, capture["id"], "shared")
        assert error.value.code == "conflict"
        assert store.head("default") == head and tasks.show(capture["id"])["entity"] == before


def test_the_same_reuse_is_exit_4_from_the_command_line_and_over_http(tmp_path, capsys):
    from fastapi.testclient import TestClient

    from daymark import Client
    from daymark.api import create_app
    from daymark.errors import ClientError

    db = str(tmp_path / "reuse.sqlite3")
    assert cli_run(db, capsys, "project", "add", "Bare", "--id", "bare")[0] == 0
    for index, (first, second) in enumerate((
        (["edit", "ID", "--title", "Sample renamed"], ["bank", "ID"]),
        (["park", "ID"], ["bank", "ID"]),
        (["park", "ID"], ["bank", "ID", "--note", "Sample note"]),
        (["triage", "ID", "--accept"], ["triage", "ID", "--bank", "--note", "Sample note"]),
        (["triage", "ID", "--accept"], ["triage", "ID", "--bank"]),
    )):
        id = f"t{index}"
        assert cli_run(db, capsys, "add", "Sample work", "--project", "bare", "--id", id)[0] == 0
        if first[0] == "triage":
            assert cli_run(db, capsys, "park", id)[0] == 0
        assert cli_run(db, capsys, *[id if x == "ID" else x for x in first], "--op", f"y{index}")[0] == 0
        status, said = cli_run(db, capsys, *[id if x == "ID" else x for x in second], "--op", f"y{index}")
        assert status == 4 and "conflict" in said and "Traceback" not in said, (first, second, said)

    with closing(Store(":memory:")) as store:
        local = workspace(store)
        local.add("Sample work", project="bare", id="remote")
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            remote = Tasks(client, "default")
            remote.edit("remote", title="Sample renamed", op="y1")
            for banking in BANKING.values():
                with pytest.raises((DomainError, ClientError)) as error:
                    banking(remote, "remote", "y1")
                assert getattr(error.value, "code", None) == "conflict" or getattr(error.value, "status_code", None) == 409
        assert local.show("remote")["entity"]["bank"] is None


# -- the roadmap text prints work that has no horizon

def test_roadmap_text_lists_parked_work_that_is_not_awaiting_triage(tmp_path, capsys):
    from daymark import cli, render

    db = str(tmp_path / "roadmap.sqlite3")
    with closing(Store(db)) as store:
        tasks = workspace(store)
        waiting = tasks.intake("Sample undecided capture", "widget")
        tasks.add("Sample shelved work", project="widget", id="shelved")
        tasks.park("shelved")
        decided = tasks.intake("Sample decided capture", "widget")
        tasks.triage(decided["id"], accept=True)
        tasks.resume(decided["id"])
        tasks.park(decided["id"])
        tasks.add("Sample backlog work", project="widget", stage="backlog", id="backlog")
        tasks.add("Sample later work", project="widget", id="later", values={"horizon": "later"})
        tasks.park("later")
        roadmap = tasks.roadmap("widget")
        text = render.roadmap_text(roadmap)
        # Every task of the project is on a line of the text, once.
        for item in (waiting["id"], "shelved", decided["id"], "backlog", "later"):
            assert sum(line.split()[0] == item for line in text.splitlines()[2:]) == 1, item
        assert "triage: 1  now: 0  next: 0  later: 1  no horizon: 3  icebox: 0" in text
        section = text[text.index("No horizon (3):"):text.index("Triage (1):")]
        assert all(name in section for name in ("Sample shelved work", "Sample decided capture", "Sample backlog work"))
        assert "shelved  Sample shelved work  [parked]" in section and "[triage]" not in section
        assert text.index("Later (1):") < text.index("No horizon (3):")
        # The JSON keys are as they were.
        assert sorted(x["id"] for x in roadmap["horizons"]["unassigned"]) == sorted(["shelved", decided["id"], "backlog"])
        assert "unassigned_count" not in roadmap["health"]
        # Nothing to print, nothing printed; and a roadmap from an older service still renders.
        empty = tasks.roadmap("bare")
        assert "No horizon (" not in render.roadmap_text(empty) and "no horizon: 0" in render.roadmap_text(empty)
        older = {**empty, "horizons": {k: v for k, v in empty["horizons"].items() if k != "unassigned"}}
        older.pop("proposed")
        assert "no horizon: 0" in render.roadmap_text(older)
    assert cli.main(["--db", db, "roadmap", "widget"]) == 0
    assert "No horizon (3):" in capsys.readouterr().out


# -- a note recorded under the operation is not a disposition

@pytest.mark.parametrize("project", ["bare", "widget"])
@pytest.mark.parametrize("first", ["triage note", "note"])
@pytest.mark.parametrize("chosen", [{"accept": True}, {"icebox": True}, {"dismiss": True}, {"bank": True},
                                    {"priority": 2}], ids=lambda c: next(iter(c)))
def test_a_disposition_under_an_operation_that_recorded_only_a_note_is_a_conflict(project, first, chosen):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project)
        if first == "note":
            tasks.note(capture["id"], "Sample note", op="y5")
        else:
            tasks.triage(capture["id"], note="Sample note", op="y5")
        head, before = store.head("default"), tasks.show(capture["id"])["entity"]
        with pytest.raises(DomainError) as error:
            tasks.triage(capture["id"], note="Sample note", op="y5", **chosen)
        assert error.value.code == "conflict"
        assert store.head("default") == head and tasks.show(capture["id"])["entity"] == before
        assert capture["id"] in [x["id"] for x in tasks.triage_queue()]  # still undecided, and it says so


def test_a_disposition_that_had_only_its_note_to_write_still_replays():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        item = tasks.add("Sample open work", project="bare")  # open, never captured: accept writes nothing
        first = tasks.triage(item["id"], accept=True, note="Sample note", op="y5")
        tasks.park(item["id"])
        head = store.head("default")
        assert tasks.triage(item["id"], accept=True, note="Sample note", op="y5") == first
        assert tasks.triage(item["id"], note="Sample note", op="y5") == first  # the same single write
        assert store.head("default") == head
        with pytest.raises(DomainError):
            tasks.triage(item["id"], icebox=True, note="Sample note", op="y5")


# -- the same bank without its note is another request

@pytest.mark.parametrize("project", ["bare", "widget"])
def test_bank_retried_without_its_note_is_a_conflict(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        capture = tasks.intake("Sample idea", project)
        first = tasks.bank(capture["id"], note="Sample reason", op="x4")
        head = store.head("default")
        with pytest.raises(DomainError) as error:
            tasks.bank(capture["id"], op="x4")
        assert error.value.code == "conflict" and store.head("default") == head
        assert tasks.bank(capture["id"], note="Sample reason", op="x4") == first
        # And the other way round, as before.
        plain = tasks.bank(capture["id"], op="x5")
        with pytest.raises(DomainError):
            tasks.bank(capture["id"], note="Sample reason", op="x5")
        assert tasks.bank(capture["id"], op="x5") == plain
