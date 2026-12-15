"""Which unmarked tasks count as captures from an earlier release, and what the check costs."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from daymark import Store, Tasks, views


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def earlier(store, id, project="bare", **fields):
    payload = {"kind": "task", "id": id, "title": f"Earlier sample {id}", "project_id": project, **fields}
    return store.execute("default", f"op-{id}", "create", payload, expected_version=0)


def test_work_created_on_a_named_stage_is_never_a_capture():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        # Created parked, but on the backlog: that is `add --stage backlog`, not intake.
        tasks.add("Sample backlog item", project="widget", stage="backlog", id="bl")
        tasks.resume("bl")
        tasks.park("bl")
        entity = tasks.show("bl")["entity"]
        assert (entity["status"], entity["stage"], entity["metadata"]) == ("parked", None, {})
        assert tasks.triage_queue() == [] and tasks.agenda()["untriaged"] == 0
        assert tasks.orientation()["untriaged"] == 0 and tasks.plan("widget")["untriaged"] == []
        # Open work a person shelved is not one either.
        tasks.add("Sample fence", project="bare", id="fence")
        tasks.park("fence")
        assert tasks.triage_queue() == []


def test_the_create_event_must_be_parked_on_no_stage_or_in_triage():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        earlier(store, "bare-capture", status="parked")  # 0.13.0 intake on a stage-less project
        earlier(store, "was-triage", "widget", stage="triage")  # 0.13.0 intake on a product project
        earlier(store, "was-icebox", "widget", stage="icebox")
        earlier(store, "was-open")
        for id in ("was-triage", "was-icebox"):  # Later moved to an open stage, then shelved by a person.
            tasks.move(id, stage="shaping")
            tasks.resume(id) if tasks.show(id)["entity"]["status"] != "open" else None
        for id in ("was-triage", "was-icebox", "was-open"):
            tasks.edit(id, stage="")
            tasks.park(id)
            assert tasks.show(id)["entity"]["stage"] is None
        assert [x["id"] for x in tasks.triage_queue()] == ["bare-capture", "was-triage"]
        assert tasks.agenda()["untriaged"] == 2


def test_an_earlier_capture_accepted_then_parked_again_returns_to_the_queue():
    """Known and documented (A32): nothing recorded the 0.13.0 decision, so nobody is known to have decided."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        earlier(store, "old", status="parked")
        tasks.resume("old")  # How a 0.13.0 capture was accepted on a stage-less project.
        assert tasks.triage_queue() == []
        tasks.park("old")
        assert [x["id"] for x in tasks.triage_queue()] == ["old"]
        # Decided with this release, it stays out through the same sequence.
        tasks.triage("old", accept=True)
        tasks.park("old")
        assert tasks.triage_queue() == []


class _CountingConnection:
    """Counts statements, and can stand in for an SQLite built without its JSON functions."""

    def __init__(self, db, *, json=True):
        self._db, self._json, self.statements = db, json, []

    def execute(self, sql, *args):
        if not self._json and "json_" in sql:
            raise sqlite3.OperationalError("no such function: json_extract")
        self.statements.append(sql)
        return self._db.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._db, name)


def seeded(store, captures=40, shelved=60):
    tasks = workspace(store)
    for n in range(captures):
        earlier(store, f"cap-{n:03}", status="parked")
    for n in range(shelved):
        tasks.add(f"Shelved sample {n}", project="bare", id=f"shelf-{n:03}")
        tasks.park(f"shelf-{n:03}")
    tasks.intake("Marked sample", "bare")
    tasks.intake("Staged sample", "widget")
    tasks.intake("Banked sample", "bare", bank=True)
    return tasks


def test_the_event_log_is_read_once_per_view_call_not_once_per_task():
    with closing(Store(":memory:")) as store:
        tasks = seeded(store)
        real = store.db
        for read, expected in (
            (lambda: tasks.agenda()["untriaged"], 42),
            (lambda: tasks.orientation()["untriaged"], 42),
            (lambda: len(tasks.triage_queue()), 42),
            (lambda: len(tasks.plan("bare")["untriaged"]), 41),
        ):
            store.db = counter = _CountingConnection(real)
            try:
                assert read() == expected
            finally:
                store.db = real
            assert sum("daymark_events ev" in sql for sql in counter.statements) == 1


def test_an_sqlite_without_json_functions_gets_the_same_answer():
    with closing(Store(":memory:")) as store:
        tasks = seeded(store)
        expected = [x["id"] for x in tasks.triage_queue()]
        assert len(expected) == 42 and expected[0] == "cap-000"
        real = store.db
        store.db = counter = _CountingConnection(real, json=False)
        try:
            with store._transaction(write=False):
                ids = views._untriaged(store, "default")
                rows = views._untriaged(store, "default", project="bare", records=True)
        finally:
            store.db = real
        assert sorted(ids) == sorted(expected) and len(rows) == 41
        # 100 unmarked stage-less candidates: one batched event query per call, never one per task.
        assert sum("FROM daymark_events" in sql for sql in counter.statements) == 2


def test_a_record_without_events_counts_while_it_is_still_at_version_one():
    """A capture that arrived by sync or import has no create event; untouched, its record is its create."""
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        earlier(store, "synced", status="parked")
        earlier(store, "noted", status="parked")
        store.db.execute("DELETE FROM daymark_event_cursors WHERE event_seq IN "
                         "(SELECT seq FROM daymark_events WHERE entity_id IN ('synced','noted'))")
        store.db.execute("DELETE FROM daymark_events WHERE entity_id IN ('synced','noted')")
        store.db.commit()
        assert [x["id"] for x in tasks.triage_queue()] == ["synced", "noted"]
        # Known limit (A32): once touched, with no create event to read, it is no longer recognised.
        tasks.note("noted", "Read once")
        assert [x["id"] for x in tasks.triage_queue()] == ["synced"]
        assert [x["id"] for x in tasks.find("Earlier sample noted")] == ["noted"]
