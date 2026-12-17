"""The swarm is advice over one guide read. It neither claims work nor votes."""

import copy
import json
from contextlib import closing

import pytest

from daymark import DomainError, Store, Tasks
from daymark.strategies.swarm import swarm


@pytest.fixture
def team():
    with closing(Store(":memory:")) as db:
        worker = Tasks(db, actor="runner")
        worker.goal("Check a catalogue", id="g")
        for key in ("a", "b", "c"):
            worker.condition("An observable result", goal="g", id=key)
        yield worker


def work(team, key, *conditions, **kwargs):
    return team.add("Check sample", id=key, advances=list(conditions), move="agent", **kwargs)


def report(team, key, signal="against", *, reviewer="critic"):
    team.path("a", "Inspect entry", test="Private test", stop="Private stop",
              reviewer=reviewer, id=key)
    version = team.accept(key)["version"]
    return team.report(key, signal, evidence="Private evidence", ref="private:1", expected_version=version)


def board(team, *, viewer="runner", names=(), eligible=None, limit=3):
    view = team.guide("g", for_actor=viewer)
    ids = {t["id"] for t in view["paths"]} if eligible is None else eligible
    return swarm(view, max_active=limit, names={viewer, *names}, eligible_ids=ids)


def ids(rows):
    return [row["id"] for row in rows]


def test_a_guide_yields_a_bounded_read_only_pick_for_linked_agent_work(team):
    work(team, "ordinary", "b", "c")
    team.add("Private unlinked task", id="unlinked", goal="g", move="agent")
    view = team.guide("g")
    before = copy.deepcopy(view)
    result = swarm(view, max_active=3, names={"runner"}, eligible_ids={"ordinary", "unlinked"})
    assert result["state"] == "available" and result["evidence_level"] == "heuristic"
    assert result["workspace"] == "default" and result["actor"] == "runner"
    assert result["cursor"] == view["cursor"] and result["goal"] == view["goal"]
    assert result["max_active"] == 3 and result["active_count"] == result["review_count"] == 0
    assert result["available_count"] == 1 and result["available"] == [result["pick"]]
    assert result["pick"] == {"id": "ordinary", "title": "Check sample", "condition_id": "b",
                              "version": 1, "actor": None}
    assert view == before and team.guide("g") == before
    assert board(team, eligible=set())["state"] == "idle"


def test_does_not_guess_work_from_links_or_from_directory_eligibility(team):
    team.assess("a", "met")
    team.condition("Requires c", goal="g", requires=["c"], id="later")
    team.propose("Offer", id="proposal", advances=["b"], move="agent")
    team.add("Manual", id="manual", advances=["b"], move="person")
    team.add("Unspecified", id="unspecified", advances=["b"])
    work(team, "later-task", "later")
    work(team, "met", "a")
    work(team, "blocked", "b", after="manual")
    work(team, "future", "b", start="2999-04-01")
    work(team, "waiting", "b")
    team.wait("waiting", on="desk")
    work(team, "ask", "b")
    team.ask("ask", "Check?", to="runner")
    work(team, "invalid", "b", metadata={"daymark.path": ["malformed"]})
    work(team, "stale", "b")
    view = team.guide("g")
    for task in view["paths"]:
        if task["id"] == "stale":
            task["review_blocked"] = True
        if task["id"] == "ask":
            task["next_move"] = "agent"  # An unresolved question still blocks ordinary work.
    result = swarm(view, max_active=4, names={"runner"}, eligible_ids=set(ids(view["paths"])))
    assert result["state"] == "idle" and result["pick"] is None and not result["available"]
    assert not result["reviews"]


def test_uncovered_conditions_first_then_named_delegates_pins_priority_and_stable_ties(team):
    team.actor_add("Worker", id="worker", aliases=["runner"], type="agent")
    team.actor_add("Elsewhere", id="other", type="agent")
    team.set_bottleneck("g", "a", reason="Private reason")
    work(team, "held", "a")
    Tasks(team.engine, actor="elsewhere").claim("held")
    work(team, "pinned", "a", priority=1)
    work(team, "mine", "b", priority=4, delegate="worker")
    work(team, "foreign", "c", delegate="other")
    work(team, "second", "b", priority=1)
    for key in ("z", "y"):
        work(team, key, "c", priority=2)
    work(team, "x", "c", priority=3)
    result = board(team, names={"worker"})
    assert ids(result["active"]) == ["held"] and result["active"][0]["actor"] == "elsewhere"
    assert ids(result["available"])[:2] == ["mine", "y"]
    assert result["pick"]["actor"] == "worker" and "foreign" not in ids(result["available"])
    assert ids(result["available"]).index("z") < ids(result["available"]).index("x")
    assert "Private" not in result["reason"]
    Tasks(team.engine, actor="elsewhere").release("held")
    assert board(team, names={"worker"}, eligible={"pinned", "second"})["pick"]["id"] == "pinned"


def test_shared_claim_uses_one_slot_but_covers_both_conditions_and_aliases_are_busy(team):
    work(team, "held", "a", "b")
    Tasks(team.engine, actor="worker").claim("held")
    work(team, "again", "a", priority=1)
    work(team, "another", "b", priority=1)
    work(team, "new", "c", priority=4)
    busy = board(team, names={"worker"}, limit=1)
    assert busy["state"] == "busy" and busy["pick"] is None
    assert busy["active_count"] == 1 and busy["available_count"] == 3
    full = board(team, viewer="peer", limit=1)
    assert full["state"] == "full" and full["pick"] is None
    assert board(team, viewer="peer")["pick"]["id"] == "new"
    team.assess("a", "met")
    team.assess("b", "met")
    assert board(team, names={"worker"})["state"] == "busy"


def test_reviewer_sees_their_question_first_and_dissent_survives_without_disclosing_evidence(team):
    report(team, "first", "supports", reviewer="critic")
    report(team, "second", "against", reviewer="reader")
    work(team, "alternative", "a")
    result = board(team, viewer="alias", names={"reader"}, eligible={"alternative"})
    assert result["state"] == "review" and result["pick"] is None and result["reason"]
    assert result["review_count"] == 2 and ids(result["reviews"]) == ["second", "first"]
    assert [r["signal"] for r in result["reviews"]] == ["against", "supports"]
    assert all(r["dissent"] for r in result["reviews"])
    assert result["reviews"][0]["actor"] == "reader"
    other = board(team, viewer="peer")
    assert other["pick"]["id"] == "alternative" and other["pick"]["dissent"]
    assert "private" not in json.dumps(result).lower()
    assert board(team, viewer="peer", eligible=set())["state"] == "review"
    team.cancel("second")
    team.reopen("second")
    other = board(team, viewer="peer")
    assert ids(other["reviews"]) == ["first"] and ids(other["available"]) == ["alternative"]
    assert not other["pick"].get("dissent")


@pytest.mark.parametrize("choice", [None, 1, 2, 3])
def test_review_disposition_requires_continue_or_positive_resume_evidence(team, choice):
    report(team, "test")
    reviewer = Tasks(team.engine, actor="critic")
    key = reviewer.inbox()["to_answer"][0]["key"]
    reviewer.answer("test", "Private answer", choice=choice, question_key=key)
    result = board(team)
    if choice == 1:
        assert result["pick"]["disposition"] == "continue"
        return
    assert result["pick"] is None and not result["available"] and result["reason"]
    team.resume("test")
    view = team.guide("g")
    view["paths"][0].pop("review_resumed", None)
    assert swarm(view, max_active=2, names={"runner"}, eligible_ids={"test"})["pick"] is None
    view["paths"][0]["review_resumed"] = True
    resumed = swarm(view, max_active=2, names={"runner"}, eligible_ids={"test"})
    assert resumed["pick"]["disposition"] == "resumed"


def test_orphaned_observation_is_neither_open_work_nor_a_review(team):
    report(team, "test")
    view = team.guide("g")
    view["paths"][0].update(question=None, next_move="agent")
    result = swarm(view, max_active=2, names={"runner"}, eligible_ids={"test"})
    assert not result["available"] and not result["reviews"] and result["pick"] is None


def test_lists_are_bounded_but_clipped_claims_and_reviews_still_set_state(team):
    for n in range(10):
        work(team, f"open{n}", "b")
        work(team, f"held{n}", "b", "c")
        Tasks(team.engine, actor=f"actor{n}").claim(f"held{n}")
        report(team, f"case{n}", reviewer=f"reviewer{n}")
    result = board(team, names={"actor9", "reviewer9"}, limit=10)
    assert result["state"] == "busy" and result["pick"] is None
    assert result["active_count"] == result["available_count"] == result["review_count"] == 10
    assert len(result["active"]) == len(result["available"]) == len(result["reviews"]) == 8
    assert result["active"][0]["id"] == "held9" and result["reviews"][0]["id"] == "case9"
    assert board(team, names={"reviewer9"}, limit=10)["state"] == "review"
    view = team.guide("g")
    view["conditions"].reverse()
    view["paths"].reverse()
    assert swarm(view, max_active=10, names={"runner", "actor9", "reviewer9"},
                 eligible_ids=set(ids(view["paths"]))) == result


@pytest.mark.parametrize("action", ["done", "archive"])
def test_closed_and_archived_goals_never_offer_work(team, action):
    work(team, "sample", "a")
    getattr(team, action)("g")
    result = board(team)
    assert result["state"] == "closed" and result["pick"] is None and not result["available"]


@pytest.mark.parametrize("invalid", [True, 0, -1, 1.5, None])
def test_invalid_capacity_is_not_a_hint_to_claim(team, invalid):
    with pytest.raises(DomainError):
        board(team, limit=invalid)


def test_a_lapsed_claim_stops_consuming_capacity_on_the_next_guide_read(team):
    work(team, "sample", "a")
    team.claim("sample")
    assert board(team, viewer="peer", limit=1)["state"] == "full"
    later = Tasks(team.engine, actor="peer", now="2999-05-01T12:00:00Z")
    result = board(later, viewer="peer", limit=1)
    assert result["active_count"] == 0 and result["pick"]["id"] == "sample"


def test_a_withdrawn_closed_report_does_not_send_someone_back_to_a_review(team):
    report(team, "old")
    team.cancel("old")
    result = board(team)
    assert result["state"] == "idle" and not result["reviews"]
    assert "report" not in result["reason"].lower()


def test_proposed_then_accepted_path_is_available_only_to_a_distinct_worker(team):
    team.path("c", "Inspect entry", test="Private test", stop="Private stop",
              reviewer="critic", id="path")
    assert board(team)["state"] == "idle"
    team.accept("path")
    result = board(team)
    assert result["pick"]["id"] == "path" and "signal" not in result["pick"]
    assert board(team, viewer="peer", names={"critic"})["state"] == "idle"
    assert "private" not in json.dumps(result).lower()
