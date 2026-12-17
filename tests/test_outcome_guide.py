"""A returning participant needs a useful move, including when nobody has a task."""

import json
import random
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks
from daymark.api import create_app
from daymark.cli import main
from daymark.mcp import handle
from daymark.render import guide_text


@pytest.fixture
def team():
    with closing(Store(":memory:")) as store:
        t = Tasks(store, actor="editor")
        t.goal("Every claim in the catalogue can be checked", id="catalogue")
        yield t


def moves(view):
    return [(m["kind"], m["condition_id"], m["task_id"], m["actor"]) for m in view["moves"]]


def test_from_a_blank_goal_to_review_and_explicit_acceptance(team):
    t = team
    assert moves(t.guide("catalogue")) == [("define", None, None, None)]
    t.condition("Sources agree", id="a", goal="catalogue")
    t.condition("Reader can reproduce", id="b", goal="catalogue", requires=["a"])
    g = t.guide("catalogue")
    assert g["next"]["kind"] == "propose"
    assert g["conditions"][1]["waiting_on"] == ["a"]
    assert not any(m["kind"] == "propose" and m["condition_id"] == "b" for m in g["moves"])
    t.propose("Read the index", advances=["a"], id="idea")
    assert t.guide("catalogue")["next"]["kind"] == "decide"
    t.accept("idea")
    assert t.guide("catalogue")["next"]["kind"] == "assign"
    t.claim("idea")
    assert moves(t.guide("catalogue"))[0] == ("work", "a", "idea", "editor")
    assert t.guide("catalogue", for_actor="peer")["next"]["kind"] == "wait"
    later = Tasks(t.engine, actor="editor")
    later.done("idea")
    assert later.guide("catalogue")["next"]["kind"] == "assess"
    assert t.get("a")["condition"] == "unknown"
    later.assess("a", "met", evidence="Two concordant editions", evidence_refs=["index:1"])
    guide = later.guide("catalogue")
    assert guide["conditions"][0]["evidence_refs"] == ["index:1"]
    assert guide["next"]["condition_id"] == "b"
    later.assess("b", "met", evidence="Replayed")
    assert moves(later.guide("catalogue")) == [("confirm", None, None, None)]
    assert later.get("catalogue")["status"] == "open"
    later.done("catalogue")
    assert later.guide("catalogue")["moves"] == []


def test_an_agent_cannot_turn_a_person_question_or_unready_work_into_a_pick(team):
    t = team
    t.condition("Copies available", goal="catalogue", id="copies")
    t.add("Review edition", id="proof", move="person", advances=["copies"])
    t.add("Count copies", id="child", advances=["copies"], parent="proof", start="2999-05-01")
    t.add("Bind", id="bind", after="proof", advances=["copies"])
    t.add("Check the seal", id="seal", advances=["copies"])
    t.ask("seal", "Which stamp?", to="desk")
    t.add("Check the number", id="number", advances=["copies"])
    t.wait("number", on="archive")
    guide = t.guide("catalogue", for_actor="desk")
    assert guide["next"]["kind"] == "answer" and guide["next"]["mine"]
    assert guide["next"]["actor"] == "desk"
    assert not any(m["kind"] in {"work", "assign"} for m in guide["moves"])
    paths = {row["id"]: row for row in guide["paths"]}
    assert paths["bind"]["blockers"] == ["proof"]
    assert "active_children" in paths["proof"]["held_by"]
    assert "future_start" in paths["child"]["held_by"]
    assert "archive" in guide_text(guide)
    assert "Which stamp?" in guide_text(guide)


def test_person_steps_precede_no_implicit_agent_work(team):
    team.condition("Approval", id="c", goal="catalogue")
    team.add("Approve", advances=["c"], move="person", id="approve")
    assert team.guide("catalogue")["next"]["kind"] == "person"


def test_pinned_bottleneck_and_role_do_not_bury_each_other(team):
    t = team
    t.condition("Cover", id="cover", goal="catalogue")
    t.condition("Spine", id="spine", goal="catalogue")
    t.set_bottleneck("catalogue", "spine", reason="First press run")
    t.add("Read spine", advances=["spine"], id="read")
    t.add("View cover", advances=["cover"], id="view")
    assert t.guide("catalogue")["next"]["condition_id"] == "spine"
    t.claim("view")
    assert t.guide("catalogue")["next"]["task_id"] == "view"
    assert t.guide("catalogue", for_actor="reader")["next"]["task_id"] == "read"
    t.park("read")
    assert t.guide("catalogue", for_actor="reader")["next"]["kind"] == "propose"
    assert "First press run" in guide_text(t.guide("catalogue"))


def test_shared_tasks_caps_history_and_refuses_invalid_inputs(team):
    t = team
    for id in ("one", "two"):
        t.condition(id, goal="catalogue", id=id)
    t.add("Read both", id="read", advances=["one", "two"], description="private draft" * 100,
          note="private draft", metadata={"daymark.path": ["invalid"], "draft": "private draft"})
    g = t.guide("catalogue")
    assert len(g["paths"]) == 1
    assert [c["paths"] for c in g["conditions"]] == [["read"], ["read"]]
    assert g["paths"][0]["path"] is None and g["paths"][0]["invalid_path"]
    assert "private draft" not in json.dumps(g)
    assert not any(m["kind"] == "work" for m in g["moves"])
    for actor in ("", " ", False, [], "x" * 201):
        with pytest.raises(DomainError):
            t.guide("catalogue", for_actor=actor)
    for goal in ("", False, ["catalogue"], "read", "missing"):
        with pytest.raises(DomainError):
            t.guide(goal)


def test_lead_is_never_a_grant_to_decide_a_proposal(team):
    t = team
    t.condition("One sample", goal="catalogue", id="c")
    t.propose("Pick a sample", advances=["c"])
    t.engine.set_policy("default", deciders=["desk"])
    guide = t.guide("catalogue")
    assert guide["next"]["actor"] == "desk"
    assert guide["next"]["mine"] is False
    assert t.guide("catalogue", for_actor="desk")["next"]["mine"] is True


def test_random_walk_never_hides_work_or_duplicates_task_records(team):
    t = team
    rng = random.Random(107)
    t.condition("Index complete", id="a", goal="catalogue")
    t.condition("Entries checked", id="b", goal="catalogue", requires=["a"])
    for n in range(80):
        key = f"x{n}"
        t.add("A check", id=key, advances=rng.choice([["a"], ["b"], ["a", "b"]]))
        target = f"x{rng.randrange(n + 1)}"
        try:
            rng.choice([t.park, t.resume, t.done, t.cancel, t.archive, t.bank, t.claim])(target)
        except DomainError:
            pass
        g = t.guide("catalogue")
        rows = t.engine.list("default", kind="task")
        expected = {x["id"] for x in rows if not x.get("bank") and not x["archived"]}
        assert len(g["paths"]) == len(expected)
        assert {x["id"] for x in g["paths"]} == expected
        assert {i for c in g["conditions"] for i in c["paths"]} == expected
        assert {x["id"] for x in g["paths"] if x["ready"]} == {
            x["id"] for x in t.ready(limit=1000)
        } & expected
        assert g["cursor"] == t.engine.head("default")


def test_identical_guide_on_all_read_surfaces_without_a_write(tmp_path, capsys):
    db = tmp_path / "guide.sqlite"
    with closing(Store(db)) as store:
        t = Tasks(store, "examples", actor="reader")
        t.goal("First collection", id="goal")
        t.condition("A numbered edition", id="edition", goal="goal")
        Tasks(store, "other").goal("Invisible", id="goal")
        expected = t.guide("goal")
        assert expected["cursor"] == 2 and expected["actor"] == "reader"
        assert expected["evidence_level"] == "heuristic"
        with TestClient(create_app(store, {"demo": {"workspace": "examples", "principal": "reader"}})) as service, Client(
            "http://example.invalid", "demo", transport=service._transport,
        ) as remote:
            assert Tasks(remote, actor="ignore").guide("goal") == expected
            assert remote.guide("goal", for_actor="staff")["actor"] == "staff"
            assert remote.guide() == t.guide()
            assert remote.guide()["workspace"] == "examples"
        for structured in (True, False):
            args = {"view": "guide", "id": "goal", "json": structured}
            result = handle(t, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                "params": {"name": "daymark_view", "arguments": args}},
                            read_only=True)["result"]
            assert not result["isError"]
            if structured:
                assert result["structuredContent"] == expected
            else:
                assert "A numbered edition" in result["content"][0]["text"]
        assert store.head("examples") == 2
    before = db.read_bytes()
    args = ["--db", str(db), "--workspace", "examples", "--as", "reader", "guide", "goal"]
    assert main(args + ["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert main(args) == 0
    assert capsys.readouterr().out.strip() == guide_text(expected)
    assert db.read_bytes() == before


def test_existing_work_can_be_connected_without_replacing_links_or_creating_copies(team):
    t = team
    t.goal("Another collection", id="other")
    t.condition("Other review", id="before", goal="other")
    t.project("Edition", id="edition", goal="catalogue")
    t.project("Separate", id="different")
    t.add("One direct", id="direct", goal="catalogue", priority=2, advances=["before"])
    t.add("One inherited", id="via", project="edition", priority=1)
    t.add("Twice", id="both", goal="catalogue", project="edition")
    t.add("Different project", id="unrelated", project="different")
    t.add("Out of sight", id="parked", goal="catalogue")
    t.park("parked")
    t.propose("Undecided", id="proposal", goal="catalogue")
    t.add("Finished", id="done", project="edition")
    t.done("done")
    guide = t.guide("catalogue")
    assert [x["id"] for x in guide["unlinked"]] == ["via", "direct", "both"]
    assert "3" in guide["next"]["reason"] and "via" in guide_text(guide)
    t.condition("Page numbers agree", id="pages", goal="catalogue")
    assert t.guide("catalogue")["next"]["kind"] == "connect"
    t.note("direct", "Changed after review")
    with pytest.raises(DomainError, match="(?i)version"):
        t.link("direct", "pages", expected_version=1)
    result = t.link("direct", "pages", expected_version=2, op="join")
    assert result["advances"] == ["before", "pages"]
    assert result["status"] == "open" and result["depends_on"] == []
    t.assess("pages", "met")
    assert t.link("direct", "pages", expected_version=2, op="join") == result
    assert [x["id"] for x in t.guide("catalogue")["unlinked"]] == ["via", "both"]
    for item in ("via", "proposal", "parked", "done"):
        with pytest.raises(DomainError):
            t.link(item, "pages", expected_version=t.get(item)["version"])
    with pytest.raises(DomainError):
        t.link("direct", "before", expected_version=2, op="join")


def test_link_rejects_implicit_versions_and_externally_managed_or_finished_tasks(team):
    t = team
    t.condition("Page numbers", id="pages", goal="catalogue")
    t.add("Check", id="test")
    for version in (0, True, None, "1"):
        with pytest.raises(DomainError):
            t.link("test", "pages", expected_version=version)
    t.project("External", id="imported", managed_by="sync", goal="catalogue")
    t.add("External task", id="extern", project="imported")
    assert t.guide("catalogue")["unlinked"][0]["managed_by"] == "sync"
    with pytest.raises(DomainError):
        t.link("extern", "pages", expected_version=1)
    t.done("test")
    with pytest.raises(DomainError):
        t.link("test", "pages", expected_version=t.get("test")["version"])


def test_open_goals_have_one_move_each_without_repeating_the_evidence(team, capsys):
    t = team
    assert Tasks(t.engine, "empty").guide()["goals"] == []
    t.goal("Check this before publication", id="proof")
    t.goal("Finished", id="retired")
    t.done("retired")
    t.goal("Archived", id="archived")
    t.archive("archived")
    t.condition("Cases agree", id="cases", goal="proof")
    t.path("cases", "Count cases", test="Compare the cases", stop="An exception",
           reviewer="reader", id="count")
    item = t.accept("count")
    t.report("count", "inconclusive", evidence="Unpublished case", ref="capture:case:1",
             expected_version=item["version"])
    before = t.engine.head("default")
    view = t.guide(for_actor="reader")
    assert [x["goal"]["id"] for x in view["goals"]] == ["proof", "catalogue"]
    first, second = view["goals"]
    assert first["next"] == t.guide("proof", for_actor="reader")["next"]
    assert first["next"]["kind"] == "review" and first["next"]["mine"]
    assert second["next"]["kind"] == "define" and not second["conditions_count"]
    assert "Unpublished case" not in json.dumps(view)
    assert "review · reader" in guide_text(view)
    response = handle(t, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "daymark_view", "arguments": {"view": "guide", "by": "reader", "json": True},
    }}, read_only=True)
    assert response["result"]["structuredContent"] == view
    assert not t.daily_opening()["today_actions"]
    opening = Tasks(t.engine, actor="reader").daily_opening()
    assert opening["decisions"][0]["id"] == "count" and not opening["today_actions"]
    assert t.engine.head("default") == before


def test_unrelated_edits_do_not_consume_reassessment_or_become_evidence(team):
    t = team
    t.condition("Figures agree", goal="catalogue", id="agree")
    t.add("Read the drafts", id="drafts", advances=["agree"])
    t.done("drafts")
    t.note("agree", "Call after lunch")
    t.edit("agree", title="Published figures agree")
    assert t.explore("catalogue")["to_reassess"] == ["agree"]
    assert t.guide("catalogue")["conditions"][0]["evidence"] == []
    fields = {"evidence": "Still waiting for an original", "evidence_refs": ["run:case:1"], "op": "assess"}
    result = t.assess("agree", "unknown", **fields)
    t.note("agree", "Meet on the third floor")
    assert t.assess("agree", "unknown", **fields) == result
    assert t.explore("catalogue")["to_reassess"] == []
    row, = t.guide("catalogue")["conditions"]
    assert row["assessment_version"] == result["version"] - 1
    assert row["evidence"] == [fields["evidence"]]
    assert row["evidence_refs"] == fields["evidence_refs"]
    t.assess("agree", "partly_met")
    row, = t.guide("catalogue")["conditions"]
    assert not row["evidence"] and not row.get("evidence_refs")
    assert "Meet on the third floor" in str(t.show("agree"))


@pytest.mark.parametrize("bad", ["paper:1", True, [False], [" "], {"ref": "ok"}, [1]])
def test_refuse_malformed_reference_lists(team, bad):
    team.condition("Checked", goal="catalogue", id="c")
    with pytest.raises(DomainError, match="references"):
        team.assess("c", "met", evidence_refs=bad)
    assert team.get("c")["version"] == 1


def test_path_must_belong_to_an_active_locally_managed_project(team):
    t = team
    t.condition("A check", goal="catalogue", id="c")
    t.project("Other tool", id="external", managed_by="another-tool")
    with pytest.raises(DomainError, match="managed here"):
        t.path("c", "A test", test="Count", stop="Mismatch", reviewer="reader", project="external")
