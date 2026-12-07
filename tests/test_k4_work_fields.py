"""Tests for K4 core work fields: actual duration, parked status, waiting detail, and day records."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from daymark import DomainError, Store, Tasks
from daymark.cli import main
from daymark.views import whose_move

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_actual_duration_on_done_and_edit():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    task = t.add("Write report", id="rep", minutes=60)
    assert task["estimate_minutes"] == 60
    assert task["actual_duration_minutes"] is None

    finished = t.done("rep", actual_minutes=75, note="Took a bit longer")
    assert finished["status"] == "completed"
    assert finished["actual_duration_minutes"] == 75

    # Non-tasks refuse actual_duration_minutes.
    with pytest.raises(DomainError) as exc:
        store.execute(
            "home", "op-bad-dur", "create",
            {"id": "p1", "kind": "project", "title": "P", "actual_duration_minutes": 10},
            expected_version=0,
        )
    assert exc.value.code == "invalid"
    store.close()


def test_parked_status_and_resume():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    t.add("Someday idea", id="idea")
    assert [x["id"] for x in t.ready()] == ["idea"]

    parked = t.park("idea", note="Not this quarter")
    assert parked["status"] == "parked"
    assert t.ready() == []
    assert whose_move(parked, now=NOW) is None
    assert [x["id"] for x in t.find(status="parked")] == ["idea"]

    resumed = t.resume("idea")
    assert resumed["status"] == "open"
    assert [x["id"] for x in t.ready()] == ["idea"]
    store.close()


def test_waiting_detail_and_nudge():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    t.add("Get quote", id="quote")

    waiting = t.wait("quote", "contractor", asked_on="2030-04-01", next_nudge="2030-04-05")
    assert waiting["status"] == "waiting"
    assert waiting["waiting_detail"]["asked_on"]["date"] == "2030-04-01"
    assert waiting["waiting_detail"]["next_nudge"]["date"] == "2030-04-05"
    assert waiting["waiting_detail"]["nudge_count"] == 0

    nudged = t.nudge("quote", next_nudge="2030-04-08", note="Sent follow-up email")
    assert nudged["waiting_detail"]["nudge_count"] == 1
    assert nudged["waiting_detail"]["next_nudge"]["date"] == "2030-04-08"
    assert any("follow-up email" in n["text"] for n in nudged["notes"])

    # Resuming clears waiting_detail.
    resumed = t.resume("quote")
    assert resumed["waiting_on"] is None
    assert resumed["waiting_detail"] is None

    # Nudging an open task is a conflict.
    with pytest.raises(DomainError) as exc:
        t.nudge("quote")
    assert exc.value.code == "conflict"
    store.close()


def test_day_record_capacity_and_plan():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    t.add("Task A", id="a", minutes=45)
    t.add("Task B", id="b", minutes=90)
    t.done("a", actual_minutes=50)

    day = t.day_set("2030-04-03", capacity=240, tasks=["a", "b"], note="Focus morning")
    assert day["id"] == "day-2030-04-03"
    assert day["kind"] == "day"
    assert day["day_date"] == "2030-04-03"
    assert day["capacity_minutes"] == 240
    assert day["planned_task_ids"] == ["a", "b"]

    view = t.day_show("2030-04-03")
    assert view["capacity_minutes"] == 240
    assert view["planned_minutes"] == 135
    assert view["actual_minutes"] == 50
    assert view["remaining_capacity_minutes"] == 105
    assert [x["id"] for x in view["tasks"]] == ["a", "b"]

    # Updating the same day record keeps its identity and appends notes.
    updated = t.day_set("2030-04-03", capacity=180, note="Afternoon meeting added")
    assert updated["capacity_minutes"] == 180
    assert len(updated["notes"]) == 2
    store.close()


def test_cli_k4_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("DAYMARK_TZ", "Europe/London")
    for name in ("DAYMARK_DB", "DAYMARK_WORKSPACE", "DAYMARK_ACTOR"):
        monkeypatch.delenv(name, raising=False)

    def run(*argv):
        status = main(list(argv))
        captured = capsys.readouterr()
        return status, captured.out, captured.err

    assert run("init")[0] == 0
    assert run("add", "Build deck", "--id", "deck", "--minutes", "60")[0] == 0
    assert run("park", "deck", "--note", "Wait for spring")[0] == 0
    assert run("resume", "deck")[0] == 0
    assert run("wait", "deck", "--on", "lumber yard", "--asked-on", "2030-04-01", "--next-nudge", "2030-04-05")[0] == 0
    assert run("nudge", "deck", "--next", "2030-04-07", "--note", "Called")[0] == 0
    st, out, _ = run("show", "deck")
    assert st == 0 and "waiting detail: nudges 1" in out

    assert run("day", "2030-04-03", "--capacity", "180", "--task", "deck")[0] == 0
    st, out, _ = run("day", "2030-04-03")
    assert st == 0 and "capacity 180m" in out and "planned 60m" in out and "remaining 120m" in out

    assert run("done", "deck", "--actual-minutes", "70")[0] == 0
    st, out, _ = run("show", "deck")
    assert st == 0 and "actual duration: 70 min" in out
