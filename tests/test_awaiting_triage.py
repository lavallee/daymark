"""A capture is never invisible: work awaiting triage is counted and listed whatever the project's stages (A32)."""

from __future__ import annotations

import json
from contextlib import closing

from fastapi.testclient import TestClient

from daymark import Store, Tasks, cli, views
from daymark.api import create_app


def run(db, *argv, capsys):
    status = cli.main(["--db", db, "--as", "sam", *argv])
    return status, capsys.readouterr().out


def bare(tmp_path, name="capture.sqlite3"):
    tasks = Tasks(Store(tmp_path / name), actor="sam")
    tasks.project("Bare", id="bare")
    return tasks


def test_capture_on_a_project_without_a_triage_stage_is_counted_and_listed(tmp_path):
    tasks = bare(tmp_path)
    item = tasks.intake("Buy sample milk", "bare", source="chat:70:5", op="a1")
    assert item["status"] == "parked" and item["stage"] is None

    # Counted where the bank is counted, and never offered as ready work.
    assert tasks.agenda()["untriaged"] == 1
    assert tasks.orientation()["untriaged"] == 1
    assert tasks.ready() == []
    # Listed by the roadmap under Triage, and apart from the lanes in the plan.
    roadmap = tasks.roadmap("bare")
    assert [x["id"] for x in roadmap["triage"]] == [item["id"]]
    assert roadmap["health"]["triage_count"] == 1
    plan = tasks.plan("bare")
    assert [x["id"] for x in plan["untriaged"]] == [item["id"]]
    assert plan["tasks"] == [] and plan["rollup"]["total"] == 0


def test_text_views_say_one_line(tmp_path, capsys):
    db = str(tmp_path / "text.sqlite3")
    assert run(db, "project", "add", "Bare", "--id", "bare", capsys=capsys)[0] == 0
    assert "awaiting triage" not in run(db, "agenda", capsys=capsys)[1]
    assert run(db, "intake", "Buy sample milk", "--project", "bare", "--op", "a1", capsys=capsys)[0] == 0
    assert "1 awaiting triage" in run(db, "agenda", capsys=capsys)[1]
    assert "1 awaiting triage" in run(db, "prime", "--brief", capsys=capsys)[1]
    assert json.loads(run(db, "agenda", "--json", capsys=capsys)[1])["untriaged"] == 1
    roadmap = run(db, "roadmap", "bare", capsys=capsys)[1]
    assert "triage: 1" in roadmap and "Triage (1):" in roadmap and "Buy sample milk" in roadmap
    plan = run(db, "plan", "bare", capsys=capsys)[1]
    assert "AWAITING TRIAGE, captured and undecided (1)" in plan and "Buy sample milk" in plan
    assert "Buy sample milk" not in run(db, "ready", capsys=capsys)[1]


def test_a_task_a_person_parked_is_not_a_capture(tmp_path):
    tasks = bare(tmp_path)
    tasks.add("Paint the sample fence", project="bare", id="fence")
    tasks.park("fence")
    assert tasks.agenda()["untriaged"] == 0
    assert tasks.roadmap("bare")["triage"] == [] and tasks.plan("bare")["untriaged"] == []


def test_banked_and_active_captures_stay_out(tmp_path):
    tasks = bare(tmp_path)
    banked = tasks.intake("Round the sample corners", "bare", bank=True)
    tasks.intake("Fix the sample crash", "bare", active=True)
    later = tasks.intake("Tidy the sample docs", "bare")
    tasks.triage(later["id"], bank=True)
    assert tasks.agenda()["untriaged"] == 0 and tasks.agenda()["banked"] == 2
    assert tasks.roadmap("bare")["triage"] == []
    # Un-banking and shelving a banked capture does not turn it into triage work.
    tasks.resume(banked["id"])
    tasks.park(banked["id"])
    assert tasks.agenda()["untriaged"] == 0


def test_every_disposition_leaves_the_queue(tmp_path):
    tasks = bare(tmp_path)
    ids = [tasks.intake(f"Sample idea {n}", "bare")["id"] for n in range(4)]
    assert tasks.agenda()["untriaged"] == 4
    accepted = tasks.triage(ids[0], accept=True)
    assert accepted["status"] == "open"
    assert tasks.triage(ids[1], dismiss=True)["status"] == "cancelled"
    # No icebox stage here: the item stays parked, and the decision is still recorded.
    iced = tasks.triage(ids[2], icebox=True)
    assert iced["status"] == "parked" and iced["metadata"][views.INTAKE] == {"untriaged": False}
    assert [x["id"] for x in tasks.roadmap("bare")["triage"]] == [ids[3]]
    assert tasks.agenda()["untriaged"] == 1
    # A note is not a decision.
    tasks.triage(ids[3], note="Needs a second look")
    tasks.park(ids[3])
    assert tasks.agenda()["untriaged"] == 1


def test_triage_stage_items_are_counted_once(tmp_path):
    tasks = Tasks(Store(tmp_path / "product.sqlite3"), actor="sam")
    tasks.project("Widget", id="widget", preset="product")
    item = tasks.intake("Sample zoom bug", "widget", type="bug")
    assert item["stage"] == "triage"
    assert tasks.agenda()["untriaged"] == 1 and tasks.plan("widget")["untriaged"] == []
    assert [x["id"] for x in tasks.roadmap("widget")["triage"]] == [item["id"]]
    tasks.triage(item["id"], accept=True)
    assert tasks.agenda()["untriaged"] == 0 and tasks.roadmap("widget")["triage"] == []


def test_a_parked_lane_without_triage_does_not_hide_or_duplicate(tmp_path, capsys):
    db = str(tmp_path / "lane.sqlite3")
    assert run(db, "project", "add", "Shelf", "--id", "shelf",
               "--stages", "todo:To do:open,hold:On hold:parked,done:Done:completed", capsys=capsys)[0] == 0
    item = json.loads(run(db, "intake", "Sample shelf idea", "--project", "shelf", "--json", capsys=capsys)[1])
    roadmap = json.loads(run(db, "roadmap", "shelf", "--json", capsys=capsys)[1])
    assert [x["id"] for x in roadmap["triage"]] == [item["id"]]
    assert all(item["id"] not in [c["id"] for c in lane] for lane in roadmap["horizons"].values())
    text = run(db, "plan", "shelf", capsys=capsys)[1]
    assert text.count("Sample shelf idea") == 1 and "AWAITING TRIAGE" not in text


def test_a_capture_written_before_the_intake_record_is_still_found(tmp_path):
    """0.13 captures carry no intake record. Their create event says they were captured parked."""
    store = Store(tmp_path / "legacy.sqlite3")
    store.execute("default", "p1", "create", {"kind": "project", "id": "bare", "title": "Bare"}, expected_version=0)
    store.execute("default", "c1", "create", {
        "kind": "task", "id": "old", "title": "Buy sample milk", "project_id": "bare", "status": "parked",
    }, expected_version=0)
    tasks = Tasks(store, actor="sam")
    assert tasks.show("old")["entity"]["metadata"] == {}
    tasks.note("old", "Read once")  # Reading and noting is not a decision.
    assert tasks.agenda()["untriaged"] == 1
    assert [x["id"] for x in tasks.roadmap("bare")["triage"]] == ["old"]
    tasks.triage("old", icebox=True)
    assert tasks.agenda()["untriaged"] == 0 and tasks.roadmap("bare")["triage"] == []


def test_scope_and_http_agree(tmp_path):
    with closing(Store(tmp_path / "http.sqlite3")) as store:
        tasks = Tasks(store, actor="sam")
        tasks.project("Bare", id="bare")
        tasks.intake("Buy sample milk", "bare")
        assert tasks.agenda(scope="elsewhere")["untriaged"] == 0
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http:
            headers = {"Authorization": "Bearer token"}
            assert http.get("/v1/agenda", headers=headers).json()["untriaged"] == 1
            plan = http.get("/v1/projects/bare/plan", headers=headers).json()
            assert [x["title"] for x in plan["untriaged"]] == ["Buy sample milk"]


def test_the_definition_is_one_predicate():
    base = {"kind": "task", "archived": False, "status": "parked", "project_id": "p", "stage": None, "metadata": {}}
    assert not views.awaiting_triage(base)
    assert views.awaiting_triage(base, created_parked=True)
    assert views.awaiting_triage({**base, "stage": "triage"})
    assert not views.awaiting_triage({**base, "stage": "icebox"}, created_parked=True)
    assert views.awaiting_triage({**base, "metadata": {views.INTAKE: {"untriaged": True}}})
    assert not views.awaiting_triage({**base, "metadata": {views.INTAKE: {"untriaged": False}}}, created_parked=True)
    # A record that says nothing about triage, such as one a plugin rewrote, leaves it to the create event.
    assert views.awaiting_triage({**base, "metadata": {views.INTAKE: {"source": "chat:70:5"}}}, created_parked=True)
    assert not views.awaiting_triage({**base, "metadata": {views.INTAKE: {}}})
    assert not views.awaiting_triage({**base, "stage": "triage", "bank": {"since": "2026-01-01"}})
    assert not views.awaiting_triage({**base, "stage": "triage", "archived": True})
    assert not views.awaiting_triage({**base, "stage": "triage", "status": "open"})
