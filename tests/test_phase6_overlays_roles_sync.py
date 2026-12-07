"""Tests for Phase 6 (C14 personal overlays, C01 project roles, C10 incremental sync) and Rev inbox surfacing."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from daymark import Store, Tasks
from daymark.cli import main

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_c14_personal_planning_overlays_isolate_per_actor():
    store = Store(":memory:")
    alice = Tasks(store, "studio", actor="alice", timezone="Europe/London", now=NOW)
    bob = Tasks(store, "studio", actor="bob", timezone="Europe/London", now=NOW)
    alice.add("Shared obligation", id="shared")

    ov_a = alice.overlay_set("shared", plan="2030-04-04", focus=1, note="Morning slot")
    ov_b = bob.overlay_set("shared", plan="2030-04-08", focus=3, note="Next week")

    assert ov_a["planned"]["date"] == "2030-04-04" and ov_a["focus"] == 1
    assert ov_b["planned"]["date"] == "2030-04-08" and ov_b["focus"] == 3

    # Shared task record itself is untouched.
    shared = alice.get("shared")
    assert shared["planned"] is None and shared["focus"] is None

    assert set(alice.overlays().keys()) == {"shared"}
    assert alice.overlays()["shared"]["note"] == "Morning slot"
    assert bob.overlays()["shared"]["note"] == "Next week"

    alice.overlay_clear("shared")
    assert alice.overlays() == {}
    assert "shared" in bob.overlays()
    store.close()


def test_c01_project_roles_and_access():
    store = Store(":memory:")
    t = Tasks(store, "studio", actor="alice", now=NOW)
    t.project("Launch", id="launch")

    # Open by default when no explicit members are set.
    assert t.project_access("launch", "stranger", "write") == {"allowed": True, "role": None, "rule": "open"}

    # Once shared, roles enforce read/write/admin.
    t.project_share("launch", "alice", "owner")
    t.project_share("launch", "bob", "editor")
    t.project_share("launch", "carol", "viewer")

    assert t.project_access("launch", "alice", "admin")["allowed"] is True
    assert t.project_access("launch", "bob", "write")["allowed"] is True
    assert t.project_access("launch", "bob", "admin")["allowed"] is False
    assert t.project_access("launch", "carol", "read")["allowed"] is True
    assert t.project_access("launch", "carol", "write")["allowed"] is False
    assert t.project_access("launch", "stranger", "read")["allowed"] is False

    t.project_unshare("launch", "carol")
    assert t.project_access("launch", "carol", "read")["allowed"] is False
    store.close()


def test_c10_incremental_multi_machine_sync_and_conflict_detection():
    s1 = Store(":memory:")
    s2 = Store(":memory:")
    m1 = Tasks(s1, "studio", actor="alice", now=NOW)
    m2 = Tasks(s2, "studio", actor="bob", now=NOW)

    m1.add("Task one", id="t1")
    m1.add("Task two", id="t2")
    bundle1 = m1.sync_pull(since=0)
    res1 = m2.sync_push(bundle1)
    assert set(res1["applied"]) == {"t1", "t2"}
    assert res1["conflicts"] == []

    # Re-applying the exact same bundle is idempotent.
    res_repeat = m2.sync_push(bundle1)
    assert res_repeat["applied"] == []
    assert set(res_repeat["unchanged"]) == {"t1", "t2"}

    # Clean fast-forward on t1 from machine 1.
    cursor = bundle1["head"]
    m1.edit("t1", title="Task one v2")
    bundle2 = m1.sync_pull(since=cursor)
    assert [e["id"] for e in bundle2["entities"]] == ["t1"]
    res2 = m2.sync_push(bundle2)
    assert res2["applied"] == ["t1"] and res2["conflicts"] == []
    assert m2.get("t1")["title"] == "Task one v2"

    # Diverged concurrent edit on t2 (both machines at version 2 with different titles) -> explicit conflict!
    m1.edit("t2", title="Machine 1 edit")
    m2.edit("t2", title="Machine 2 edit")
    bundle3 = m1.sync_pull(since=bundle2["head"])
    res3 = m2.sync_push(bundle3)
    assert res3["applied"] == []
    assert len(res3["conflicts"]) == 1
    assert res3["conflicts"][0]["id"] == "t2"
    assert m2.get("t2")["title"] == "Machine 2 edit"  # Not silently overwritten!
    s1.close()
    s2.close()


def test_rev_projected_answer_commitments_surface_in_inbox():
    store = Store(":memory:")
    t = Tasks(store, "rev", actor="rev-sync", now=NOW)
    t.actor_add("Sam", type="person", id="sam")
    t.add(
        "Decide on Nagano framing",
        id="com_123",
        move="answer",
        metadata={"rev": {"kind": "commitment", "next_move": "answer"}},
    )
    inbox = t.inbox("sam")
    assert [x["id"] for x in inbox["to_do"]] == ["com_123"]
    store.close()


def test_cli_overlay_share_and_sync(tmp_path, monkeypatch, capsys):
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
    assert run("project", "add", "Alpha", "--id", "alpha")[0] == 0
    assert run("add", "Shared task", "--id", "st1", "--project", "alpha")[0] == 0
    st, out, _ = run("overlay", "set", "st1", "--plan", "2030-04-10", "--focus", "1")
    assert st == 0 and "overlay st1" in out
    st, out, _ = run("overlay", "list")
    assert st == 0 and "st1" in out
    assert run("overlay", "clear", "st1")[0] == 0

    st, out, _ = run("project", "share", "alpha", "--actor", "alice", "--role", "owner")
    assert st == 0 and "alice: owner" in out
    st, out, _ = run("project", "members", "alpha")
    assert st == 0 and "alice: owner" in out

    bundle_path = tmp_path / "sync.json"
    st, out, _ = run("sync", "pull", "--file", str(bundle_path))
    assert st == 0 and bundle_path.exists()
    assert json.loads(bundle_path.read_text())["sync_version"] == 1
    st, out, _ = run("sync", "push", str(bundle_path))
    assert st == 0 and "0 conflicts" in out
