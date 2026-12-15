"""No live task drops out of `roadmap P` or `plan P` (decision A36, second audit of 0.14.1)."""

from __future__ import annotations

import json
from contextlib import closing

import pytest

from daymark import DomainError, Store, Tasks, cli, render
from daymark.mcp_views import read_view


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def places(roadmap):
    lanes = [x["id"] for lane in roadmap["horizons"].values() for x in lane]
    parts = (roadmap["triage"], roadmap["proposed"], roadmap["initiatives"], roadmap["releases"])
    return sorted([*lanes, *(x["id"] for part in parts for x in part)])


@pytest.mark.parametrize("project", ["bare", "widget"])
def test_a_shelved_task_is_in_the_roadmap_and_the_plan(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.add("Sample shelved work", project=project, id="shelved")
        tasks.park("shelved")
        roadmap = tasks.roadmap(project)
        assert [x["id"] for x in roadmap["horizons"]["unassigned"]] == ["shelved"]
        text = render.roadmap_text(roadmap)
        assert "no horizon: 1" in text and "shelved  Sample shelved work  [parked]" in text
        assert "Sample shelved work" in render.plan_text(tasks.plan(project), tasks._now)


@pytest.mark.parametrize("project", ["bare", "widget"])
def test_a_capture_decided_by_bank_stays_visible_when_resumed_and_parked(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        item = tasks.intake("Sample capture", project)["id"]
        assert places(tasks.roadmap(project)) == [item]
        tasks.bank(item)
        assert places(tasks.roadmap(project)) == []  # The bank is out of every working view.
        tasks.resume(item)
        tasks.park(item)
        assert tasks.triage_queue(project=project) == []
        assert places(tasks.roadmap(project)) == [item]


def test_an_undecided_capture_is_not_also_listed_as_unstaged():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        item = tasks.intake("Sample capture", "bare")["id"]
        plan = tasks.plan("bare")
        assert [x["id"] for x in plan["untriaged"]] == [item] and plan["unstaged"] == []


def test_a_captured_initiative_awaits_triage_like_anything_else():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        item = tasks.intake("Sample initiative", "widget", type="initiative")["id"]
        roadmap = tasks.roadmap("widget")
        assert [x["id"] for x in roadmap["triage"]] == [x["id"] for x in tasks.triage_queue(project="widget")] == [item]


def test_an_initiative_with_nothing_in_it_is_listed_once_and_so_is_a_full_one():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.add("Sample empty initiative", project="widget", type="initiative", id="empty")
        tasks.add("Sample full initiative", project="widget", type="initiative", id="full")
        tasks.add("Sample child", project="widget", parent="full", id="child")
        assert places(tasks.roadmap("widget")) == ["child", "empty", "full"]


def test_a_long_no_horizon_list_is_cut_and_says_so():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        for n in range(render.NO_HORIZON_LIMIT + 3):
            tasks.add(f"Sample {n}", project="bare", id=f"s{n}")
        roadmap = tasks.roadmap("bare")
        lines = render.roadmap_text(roadmap).splitlines()
        assert "  and 3 more: daymark plan bare" in lines
        assert len(lines) == 2 + 1 + render.NO_HORIZON_LIMIT + 1
        assert len(roadmap["horizons"]["unassigned"]) == render.NO_HORIZON_LIMIT + 3  # JSON keeps all.


def test_a_plan_from_an_older_server_has_no_unstaged_list():
    from daymark.views import roadmap_from_plan

    with closing(Store(":memory:")) as store:
        plan = workspace(store).plan("bare")
        del plan["unstaged"]
        assert roadmap_from_plan(plan)["horizons"]["unassigned"] == []


def test_bank_refuses_an_operation_id_that_is_not_text():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.add("Sample", id="s")
        with pytest.raises(DomainError):
            tasks.bank("s", op=5)


def test_plan_lists_without_a_lane_are_shaped_like_its_other_rows(tmp_path, capsys):
    path = str(tmp_path / "t.sqlite3")
    with closing(Store(path)) as store:
        tasks = workspace(store)
        tasks.add("Sample shelved work", project="bare", id="shelved")
        tasks.park("shelved")
        capture = tasks.intake("Sample capture", "bare")["id"]
        for item in ("shelved", capture):
            tasks.note(item, "sample note body")
        data = read_view(tasks, {"view": "plan", "id": "bare", "json": True}).data
    assert cli.main(["--db", path, "plan", "bare", "--json"]) == 0
    for view in (data, json.loads(capsys.readouterr().out)):
        assert [x["id"] for x in view["unstaged"]] == ["shelved"]
        assert [x["id"] for x in view["untriaged"]] == [capture]
        for row in (*view["unstaged"], *view["untriaged"]):
            assert "created_at" not in row and "depends_on" not in row  # Compact, not the stored record.
    assert "sample note body" not in json.dumps(data)  # MCP summaries leave notes to `show`.


def test_a_parked_parent_keeps_its_title_under_initiatives():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        tasks.add("Sample epic", project="bare", id="ep")
        tasks.add("Sample child", project="bare", parent="ep")
        tasks.park("ep")
        assert [x["title"] for x in tasks.roadmap("bare")["initiatives"]] == ["Sample epic"]


def test_the_cut_line_over_mcp_names_the_mcp_view():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        for n in range(render.NO_HORIZON_LIMIT + 1):
            tasks.add(f"Sample {n}", project="bare")
        text = render.roadmap_text(tasks.roadmap("bare"), mcp=True)
        assert 'and 1 more: daymark_view {"view":"plan","id":"bare"}' in text
