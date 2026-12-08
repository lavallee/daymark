"""Tests for Daymark's Product Management preset, intake, triage, and roadmap views."""

from __future__ import annotations

import json

import pytest

from daymark import Store, Tasks, cli, mcp
from daymark.models import DomainError


def _make_product(tmp_path):
    store = Store(tmp_path / "pm.sqlite3")
    tasks = Tasks(store, actor="pm-agent")
    proj = tasks.project("Widget", id="widget", preset="product")
    return store, tasks, proj


def test_product_preset_stages_types_and_fields(tmp_path):
    _, tasks, proj = _make_product(tmp_path)
    stage_ids = [s["id"] for s in proj["stages"]]
    assert stage_ids == [
        "triage", "backlog", "shaping", "ready", "building", "review", "shipped", "icebox", "dropped",
    ]
    by_id = {s["id"]: s["status"] for s in proj["stages"]}
    # Triage, backlog, and icebox are parked so they never pollute Today / ready.
    assert by_id["triage"] == "parked"
    assert by_id["backlog"] == "parked"
    assert by_id["icebox"] == "parked"
    assert by_id["ready"] == "open"
    assert by_id["shipped"] == "completed"
    assert {t["id"] for t in proj["types"]} == {"initiative", "feature", "bug", "perf", "pitch", "research"}
    assert {f["id"] for f in proj["fields"]} == {"horizon", "appetite", "impact", "area", "source"}
    assert "product" in tasks.presets()


def test_intake_lands_parked_in_triage_and_stays_out_of_ready(tmp_path):
    _, tasks, _ = _make_product(tmp_path)
    bug = tasks.intake(
        "Zoom lag with 400 shapes",
        "widget",
        type="bug",
        impact="high",
        area="canvas",
        source="perf-audit",
        priority=1,
    )
    assert bug["status"] == "parked"
    assert bug["stage"] == "triage"
    assert bug["type"] == "bug"
    assert bug["values"] == {"impact": "high", "area": "canvas", "source": "perf-audit"}

    # Crucially, untriaged intake does NOT clutter daymark ready!
    assert [t["id"] for t in tasks.ready()] == []

    # Active intake bypasses triage directly into ready/open.
    urgent = tasks.intake("Hotfix crash on boot", "widget", type="bug", impact="critical", active=True)
    assert urgent["status"] == "open"
    assert urgent["stage"] == "ready"
    assert [t["id"] for t in tasks.ready()] == [urgent["id"]]


def test_triage_dispositions_and_roadmap_view(tmp_path):
    _, tasks, _ = _make_product(tmp_path)
    rel = tasks.add("v1.0 Performance", project="widget", is_milestone=True, due="2030-05-01")
    init = tasks.add(
        "60 FPS Canvas",
        project="widget",
        type="initiative",
        values={"horizon": "now", "impact": "high"},
    )
    a = tasks.intake("Viewport culling", "widget", type="perf", impact="high", area="canvas")
    b = tasks.intake("Dark mode tweak", "widget", type="feature", impact="low")
    c = tasks.intake("Duplicate zoom bug", "widget", type="bug")
    d = tasks.intake("Unprocessed idea", "widget", type="research", source="user")

    # Accept a into ready + Now horizon + release + initiative
    a2 = tasks.triage(
        a["id"],
        stage="ready",
        horizon="now",
        appetite="medium",
        milestone=rel["id"],
        parent=init["id"],
        note="Prioritized for v1.0",
    )
    assert a2["status"] == "open"
    assert a2["stage"] == "ready"
    assert a2["values"]["horizon"] == "now"
    assert a2["values"]["appetite"] == "medium"
    assert a2["milestone_id"] == rel["id"]
    assert a2["parent_id"] == init["id"]
    assert any("Prioritized for v1.0" in n["text"] for n in a2["notes"])

    # Park b in icebox
    b2 = tasks.triage(b["id"], icebox=True, note="Revisit after v1.0")
    assert b2["status"] == "parked"
    assert b2["stage"] == "icebox"
    assert b2["values"]["horizon"] == "icebox"

    # Mark c duplicate of a
    c2 = tasks.triage(c["id"], duplicate_of=a["id"])
    assert c2["status"] == "cancelled"
    assert c2["stage"] == "dropped"
    assert any(a["id"] in n["text"] for n in c2["notes"])

    # Conflict if mutually exclusive dispositions are passed
    with pytest.raises(DomainError, match="Choose one disposition"):
        tasks.triage(d["id"], accept=True, dismiss=True)

    # Roadmap view reflects triage, horizons, initiatives, releases, and health
    rm = tasks.roadmap("widget")
    assert rm["health"]["triage_count"] == 1
    assert [x["id"] for x in rm["triage"]] == [d["id"]]
    assert [x["id"] for x in rm["horizons"]["now"]] == [a["id"]]
    assert [x["id"] for x in rm["horizons"]["icebox"]] == [b["id"]]
    assert rm["health"]["perf_items"] == 1
    assert len(rm["initiatives"]) == 1
    assert rm["initiatives"][0]["id"] == init["id"]
    assert len(rm["releases"]) == 1
    assert rm["releases"][0]["id"] == rel["id"]


def test_cli_and_mcp_product_management(tmp_path, capsys):
    db = str(tmp_path / "cli.sqlite3")
    assert cli.main(["--db", db, "project", "add", "Toucan", "--id", "toucan", "--preset", "product"]) == 0
    capsys.readouterr()

    assert cli.main([
        "--db", db, "intake", "Split 4MB bundle", "--project", "toucan",
        "--type", "perf", "--impact", "high", "--area", "bundle", "--json",
    ]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["stage"] == "triage"
    assert created["status"] == "parked"

    assert cli.main([
        "--db", db, "triage", created["id"], "--accept", "--stage", "shaping",
        "--horizon", "now", "--appetite", "small", "--json",
    ]) == 0
    triaged = json.loads(capsys.readouterr().out)
    assert triaged["stage"] == "shaping"
    assert triaged["status"] == "open"

    assert cli.main(["--db", db, "roadmap", "toucan", "--json"]) == 0
    rm = json.loads(capsys.readouterr().out)
    assert rm["health"]["now_count"] == 1
    assert rm["health"]["triage_count"] == 0

    # MCP view: roadmap
    store = Store(db)
    tasks = Tasks(store, actor="agent")
    reply = mcp.handle(
        tasks,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "daymark_view", "arguments": {"view": "roadmap", "id": "toucan", "json": True}},
        },
    )
    assert not reply["result"].get("isError")
    assert reply["result"]["structuredContent"]["health"]["now_count"] == 1
