"""Tests for cross-workspace unified inbox with reasons and velocity/selective push policy."""

from __future__ import annotations

from datetime import UTC, datetime

from daymark import Store, Tasks
from daymark.cli import main

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_unified_inbox_across_workspaces_and_push_modes():
    store = Store(":memory:")
    ws1 = Tasks(store, "studio", actor="courier", now=NOW)
    ws2 = Tasks(store, "ops", actor="courier", now=NOW)

    ws1.actor_add("Sam", type="person", id="sam")
    ws1.add("Review release", id="rel", assignee="sam", move="person")

    ws2.actor_add("Sam", type="person", id="sam")
    ws2.add("Rotate key", id="key")
    ws2.ask("key", "Rotate API key?", to="sam", kind="credential")

    # Velocity mode (default): everything pushes immediately.
    uni_vel = ws1.unified_inbox("sam")
    assert uni_vel["push_mode"] == "velocity"
    assert set(uni_vel["workspaces"]) == {"ops", "studio"}
    assert len(uni_vel["items"]) == 2
    assert uni_vel["push_count"] == 2
    assert uni_vel["digest_count"] == 0
    by_id = {x["id"]: x for x in uni_vel["items"]}
    assert by_id["rel"]["workspace"] == "studio" and by_id["rel"]["reason"] == "assigned"
    assert by_id["key"]["workspace"] == "ops" and by_id["key"]["reason"] == "asked"

    # Selective mode: credential ask pushes, routine assigned task digests.
    uni_sel = ws1.unified_inbox("sam", push_mode="selective")
    assert uni_sel["push_count"] == 1
    assert uni_sel["digest_count"] == 1
    store.close()


def test_cli_unified_inbox(tmp_path, monkeypatch, capsys):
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
    assert run("--workspace", "alpha", "actor", "add", "Sam", "--id", "sam")[0] == 0
    assert run("--workspace", "alpha", "add", "Alpha task", "--id", "a1", "--assignee", "sam", "--move", "person")[0] == 0
    assert run("--workspace", "beta", "add", "Beta task", "--id", "b1")[0] == 0
    assert run("--workspace", "beta", "ask", "b1", "Proceed?", "--to", "sam")[0] == 0

    st, out, _ = run("inbox", "--all-workspaces", "--for", "sam")
    assert st == 0
    assert "[alpha] a1" in out and "[beta] b1" in out and "mode=velocity" in out
