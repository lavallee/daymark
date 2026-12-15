"""The roadmap's Triage is the triage queue: the same items, the same count (decision A36).

Observed on 0.13.0 and 0.14.0: on a product project the queue held one capture while
`roadmap P` listed four under Triage, because a parked task with no stage of its own reads
as the board's first parked lane, which on that board is Triage.
"""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, Store, Tasks, cli
from daymark.api import create_app

PROJECTS = ("bare", "widget")


def workspace(store):
    tasks = Tasks(store, actor="sam")
    tasks.project("Bare", id="bare")
    tasks.project("Widget", id="widget", preset="product")
    return tasks


def queue(tasks, project):
    return sorted(x["id"] for x in tasks.triage_queue(project=project))


def listed(roadmap):
    return sorted(x["id"] for x in roadmap["triage"])


def agree(tasks, project):
    roadmap = tasks.roadmap(project)
    assert listed(roadmap) == queue(tasks, project)
    assert roadmap["health"]["triage_count"] == len(roadmap["triage"])
    return roadmap


def everywhere(roadmap):
    lanes = [x["id"] for lane in roadmap["horizons"].values() for x in lane]
    return sorted([*lanes, *(x["id"] for x in roadmap["triage"]), *(x["id"] for x in roadmap["proposed"])])


def test_the_report_one_capture_awaits_and_three_parked_tasks_do_not():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        waiting = tasks.intake("Sample undecided capture", "widget")
        tasks.add("Sample shelved work", project="widget", id="shelved")
        tasks.park("shelved")
        tasks.add("Sample backlog work", project="widget", stage="backlog", id="backlog")
        tasks.resume("backlog")
        tasks.park("backlog")
        decided = tasks.intake("Sample decided capture", "widget")
        tasks.triage(decided["id"], accept=True)
        tasks.resume(decided["id"])
        tasks.park(decided["id"])

        roadmap = agree(tasks, "widget")
        assert listed(roadmap) == [waiting["id"]] and roadmap["health"]["triage_count"] == 1
        assert tasks.agenda()["untriaged"] == 1
        # Nothing is lost: the parked work is on the roadmap, in no horizon until it is given one.
        assert sorted(x["id"] for x in roadmap["horizons"]["unassigned"]) == sorted(["shelved", "backlog", decided["id"]])
        assert everywhere(roadmap) == sorted([waiting["id"], "shelved", "backlog", decided["id"]])
        tasks.edit("shelved", values={"horizon": "later"})
        assert [x["id"] for x in agree(tasks, "widget")["horizons"]["later"]] == ["shelved"]


@pytest.mark.parametrize("project", PROJECTS)
def test_roadmap_and_queue_agree_through_every_step_of_a_capture(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        assert agree(tasks, project)["triage"] == []
        kept = tasks.intake("Sample capture that waits", project)
        moving = tasks.intake("Sample capture that moves", project, type="bug", source="chat:70:5")
        both = sorted([kept["id"], moving["id"]])
        assert listed(agree(tasks, project)) == both
        steps = (
            (lambda: tasks.note(moving["id"], "Sample note"), True),  # a note is not a decision
            (lambda: tasks.resume(moving["id"]), False),
            (lambda: tasks.park(moving["id"]), True),  # resumed and parked again: nobody decided (A32)
            (lambda: tasks.bank(moving["id"]), False),
            (lambda: tasks.resume(moving["id"]), False),
            (lambda: tasks.park(moving["id"]), False),  # banking it was the decision
            (lambda: tasks.archive(moving["id"]), False),
            (lambda: tasks.unarchive(moving["id"]), False),
            (lambda: tasks.cancel(moving["id"]), False),
        )
        for index, (step, waits) in enumerate(steps):
            step()
            assert listed(agree(tasks, project)) == (both if waits else [kept["id"]]), index


@pytest.mark.parametrize("project", PROJECTS)
def test_every_disposition_leaves_both_at_once(project):
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        for chosen in ({"accept": True}, {"icebox": True}, {"dismiss": True}, {"bank": True}):
            capture = tasks.intake("Sample idea", project)
            assert listed(agree(tasks, project)) == [capture["id"]]
            tasks.triage(capture["id"], **chosen)
            assert agree(tasks, project)["triage"] == []
            if tasks.show(capture["id"])["entity"]["status"] == "parked":
                tasks.resume(capture["id"])
            if tasks.show(capture["id"])["entity"]["status"] == "open":
                tasks.park(capture["id"])
            assert agree(tasks, project)["triage"] == [], chosen


def test_a_proposal_is_listed_apart_and_not_counted_as_triage():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        for project in PROJECTS:
            capture = tasks.intake("Sample idea", project)
            proposal = tasks.propose("Sample proposal", project=project)
            roadmap = agree(tasks, project)
            assert listed(roadmap) == [capture["id"]]
            assert [(x["id"], x["stage"]) for x in roadmap["proposed"]] == [(proposal["id"], "proposed")]
            assert roadmap["health"]["triage_count"] == 1 and roadmap["health"]["proposed_count"] == 1
            tasks.accept(proposal["id"])
            assert agree(tasks, project)["proposed"] == []


def test_captures_from_an_earlier_release_and_tasks_put_in_the_stage_are_in_both():
    with closing(Store(":memory:")) as store:
        tasks = workspace(store)
        old = store.execute("default", "c1", "create", {
            "kind": "task", "title": "Earlier sample", "project_id": "widget", "priority": 0, "stage": "triage",
        }, expected_version=0, actor="sam")
        moved = store.execute("default", "c2", "create", {
            "kind": "task", "title": "Earlier sample, resumed", "project_id": "widget", "priority": 0, "stage": "triage",
        }, expected_version=0, actor="sam")
        tasks.resume(moved["id"])
        tasks.park(moved["id"])  # undecided, and now on no stage of its own
        tasks.add("Sample put in triage", project="widget", stage="triage", id="put")
        tasks.add("Sample moved to triage", project="widget", id="sent")
        tasks.edit("sent", stage="triage")
        assert listed(agree(tasks, "widget")) == sorted([old["id"], moved["id"], "put", "sent"])
        tasks.edit("sent", stage="backlog")
        tasks.triage("put", stage="shaping")
        assert listed(agree(tasks, "widget")) == sorted([old["id"], moved["id"]])


def test_the_text_the_http_view_and_the_command_line_say_the_same(tmp_path, capsys):
    db = str(tmp_path / "roadmap.sqlite3")
    with closing(Store(db)) as store:
        tasks = workspace(store)
        waiting = tasks.intake("Sample undecided capture", "widget")
        tasks.add("Sample shelved work", project="widget", id="shelved")
        tasks.park("shelved")
        tasks.propose("Sample proposal", project="widget")
        app = create_app(store, {"token": {"workspace": "default", "principal": "sam"}})
        with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
            assert listed(agree(Tasks(client, "default"), "widget")) == [waiting["id"]]

    def run(*argv):
        status = cli.main(["--db", db, "--as", "sam", *argv])
        return status, capsys.readouterr().out

    text = run("roadmap", "widget")[1]
    assert "triage: 1 " in text and "Triage (1):" in text and "Proposed (1):" in text
    # The shelved task is not under Triage, and it has not left the text: it is under No horizon.
    assert "Sample proposal" in text and "No horizon (1):" in text
    assert text.index("Sample shelved work") < text.index("Triage (1):")
    data = json.loads(run("roadmap", "widget", "--json")[1])
    assert data["health"]["triage_count"] == 1 == len(json.loads(run("triage", "--project", "widget", "--json")[1]))
