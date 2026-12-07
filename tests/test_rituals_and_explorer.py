"""Tests for S1-S2: system-generated rituals, suggestion proposals, goal bottleneck, and evidence refs."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from daymark import DomainError, Store, Tasks
from daymark.cli import main
from daymark.strategies import Advice

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_daily_opening_close_and_maintenance():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    t.project("Garden", id="garden")
    t.add("Buy seeds", id="seeds", project="garden", plan="2030-04-03", minutes=30)
    t.add("Wait on quote", id="quote", project="garden")
    t.wait("quote", "supplier", asked_on="2030-03-20", next_nudge="2030-04-02")
    t.propose("Install drip line", id="drip", project="garden")
    t.day_set("2030-04-03", capacity=120, tasks=["seeds"])

    opening = t.daily_opening("2030-04-03", for_actor="alice")
    assert opening["date"] == "2030-04-03"
    assert [x["id"] for x in opening["today_actions"]] == ["seeds"]
    assert [x["id"] for x in opening["due_nudges"]] == ["quote"]
    assert [x["id"] for x in opening["proposals"]] == ["drip"]

    # Complete seeds (with timestamp matching 2030-04-03 via direct store complete or now)
    store.execute(
        "home", "op-done-seeds", "complete",
        {"id": "seeds", "completed_at": "2030-04-03T16:00:00+00:00", "actual_duration_minutes": 40},
        expected_version=t.get("seeds")["version"],
    )
    close = t.daily_close("2030-04-03", record_note=True)
    assert close["actual_minutes_logged"] == 40
    assert [x["id"] for x in close["completed"]] == ["seeds"]
    assert close["recorded_day_id"] == "day-2030-04-03"
    day_rec = t.get("day-2030-04-03")
    assert any("Daily close 2030-04-03" in n["text"] for n in day_rec["notes"])

    maint = t.maintenance(stale_days=0)
    assert any(x["id"] == "quote" for x in maint["due_nudges"])
    assert any(p["id"] == "garden" for p in maint["projects_without_next_action"])
    store.close()


def test_propose_suggestions_and_s2_bottleneck_and_evidence_refs():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    advice = Advice(
        picks=[],
        suggestions=[
            {"strategy": "first-step", "title": "Write opening paragraph", "reason": "Unblocks draft"},
        ],
    )
    created = t.propose_suggestions(advice)
    assert len(created) == 1
    assert created[0]["status"] == "proposed"
    assert created[0]["source_refs"][0]["system"] == "daymark"

    # S2: goal bottleneck + citable evidence refs
    t.goal("Move house", id="move")
    t.condition("Lease agreed", goal="move", id="lease")
    updated_goal = t.set_bottleneck("move", "lease", reason="Waiting on landlord counter-offer")
    assert updated_goal["metadata"]["daymark.bottleneck"] == {
        "condition_id": "lease",
        "reason": "Waiting on landlord counter-offer",
    }

    # Setting bottleneck to a non-condition or wrong goal is refused.
    t.add("Unrelated task", id="other")
    with pytest.raises(DomainError) as exc:
        t.set_bottleneck("move", "other")
    assert exc.value.code == "invalid"

    assessed = t.assess("lease", "partly_met", evidence="Draft received", evidence_refs=["mail:msg:42"])
    assert assessed["metadata"]["daymark.evidence_refs"] == ["mail:msg:42"]
    store.close()


def test_cli_rituals(tmp_path, monkeypatch, capsys):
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
    assert run("add", "Plan week", "--id", "pw", "--plan", "today")[0] == 0
    st, out, _ = run("ritual", "opening")
    assert st == 0 and "Daily opening" in out and "pw" in out
    st, out, _ = run("ritual", "close", "--record")
    assert st == 0 and "Daily close" in out
    st, out, _ = run("ritual", "maintenance")
    assert st == 0 and "Maintenance" in out
