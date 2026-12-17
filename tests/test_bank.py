"""The bank: low-priority work that waits invisibly, and obviation that closes it with evidence."""

from __future__ import annotations

import json
import re

import pytest

from daymark import DomainError, Store, Tasks
from daymark.render import prime_text
from daymark.rituals import maintenance

NOW = "2030-04-03T15:00:00+00:00"
LATER = "2030-04-10T15:00:00+00:00"


def make(store=None, actor="sam", now=NOW, workspace="home"):
    return Tasks(store or Store(":memory:"), workspace, actor=actor, timezone="UTC", now=now)


def at(store, actor, now, workspace="home"):
    return make(store, actor, now, workspace)


# -- banking and resuming


def test_bank_parks_with_a_distinct_disposition_and_resume_unbanks():
    t = make()
    t.add("Round the corners like tldraw does", id="round", minutes=20)
    banked = t.bank("round")
    assert banked["status"] == "parked"
    assert banked["bank"]["since"] and banked["bank"]["recheck_after"] is None
    assert banked["bank"]["checked_at"] is None
    resumed = t.resume("round")
    assert resumed["status"] == "open" and resumed["bank"] is None


def test_plain_park_is_not_banked():
    t = make()
    t.add("Shelved", id="shelf")
    assert t.park("shelf")["bank"] is None
    assert t.bank_list() == []
    assert t.agenda()["banked"] == 0


def test_bank_refuses_what_is_not_a_live_task_and_bad_dates():
    t = make()
    t.add("Done already", id="done")
    t.done("done")
    with pytest.raises(DomainError):
        t.bank("done")
    t.add("Real", id="real")
    with pytest.raises(DomainError) as refused:
        t.bank("real", recheck_after="whenever")
    assert "YYYY-MM-DD" in " ".join(refused.value.details)  # An unrecognised date lists the accepted forms.
    with pytest.raises(DomainError):
        t.bank("real", about=["missing-id"])


def test_other_changes_to_status_clear_the_bank_record():
    t = make()
    t.add("Idle", id="idle")
    t.bank("idle")
    assert t.cancel("idle")["bank"] is None
    t.add("Idle two", id="idle2")
    t.bank("idle2")
    assert t.done("idle2")["bank"] is None


def test_intake_bank_and_triage_bank_in_a_product_project():
    t = make()
    t.project("Widget", id="widget", preset="product")
    first = t.intake("Corner radius differs", "widget", bank=True)
    assert first["status"] == "parked" and first["bank"]["since"]
    second = t.intake("Fresh idea", "widget")
    assert second["bank"] is None
    triaged = t.triage(second["id"], bank=True)
    assert triaged["bank"]["since"] and triaged["status"] == "parked"
    with pytest.raises(DomainError):
        t.triage(second["id"], bank=True, icebox=True)
    roadmap = t.roadmap("widget")
    assert roadmap["triage"] == [] and roadmap["horizons"]["icebox"] == []
    assert roadmap["health"]["triage_count"] == 0
    t.resume(first["id"])
    assert t.show(first["id"])["entity"]["bank"] is None


# -- invisible by default


def _workspace(banked):
    store = Store(":memory:")
    t = make(store)
    t.actor_add("Sam", id="sam", type="person")
    t.project("Widget", id="widget", preset="product")
    t.add("Move the sample office", kind="goal", id="move")
    t.condition("The sample lease is agreed", goal="move", id="lease")
    t.add("Ship the thing", id="ship", priority=1, due="2030-04-04", minutes=30)
    t.add("Ask someone", id="asked", move="person", assignee="sam")
    t.add("Triage me", id="plain", project="widget")
    t.intake("Real triage item", "widget")
    for n in range(banked):
        t.add(f"Banked {n:03}", id=f"b{n:03}", project="widget", minutes=10 + n % 7, priority=4)
        t.bank(f"b{n:03}", about=["lease"] if n == 0 else None)
    if banked:
        t.add("Banked advances", id="adv", advances=["lease"])
        t.bank("adv")
    return store, t


def _bytes(value):
    # The kernel stamps its own wall clock on creation; that is not what is under test.
    # Also not under test: generated IDs and the event cursor, which counts the banking writes.
    text = re.sub(r'"(created_at|updated_at)": "[^"]*"', r'"\1": "-"', json.dumps(value, sort_keys=True))
    return re.sub(r'"cursor": \d+|[0-9a-f]{32}', "-", text)


def _snapshot(t):
    agenda = t.agenda()
    banked = agenda.pop("banked")
    return {
        "ready": _bytes(t.ready(limit=500)),
        "agenda": _bytes(agenda),
        "agenda_deadlines": _bytes(t.agenda(deadlines=True)),
        "inbox": _bytes(t.inbox("sam")),
        "explore": _bytes(t.explore()),
        "roadmap": _bytes(t.roadmap("widget")),
        "prime": "\n".join(
            x for x in prime_text(t).splitlines() if "banked" not in x.lower() and "Changes after" not in x
        ),
    }, banked


def test_two_hundred_banked_items_change_nothing_but_the_count():
    _, bare = _workspace(0)
    _, banked = _workspace(200)
    without, count_without = _snapshot(bare)
    with_bank, count_with = _snapshot(banked)
    assert count_without == 0 and count_with == 201
    assert with_bank == without
    assert "banked" in prime_text(banked).lower() and "banked" not in prime_text(bare).lower()
    assert banked.show("b001")["whose_move"] is None


# -- pick


def test_pick_ranks_by_priority_and_fits_the_window_without_writing():
    t = make()
    t.project("Widget", id="widget")
    t.add("Small low", id="a", minutes=10, priority=4)
    t.add("Small high", id="b", minutes=15, priority=2, project="widget")
    t.add("Long", id="c", minutes=120, priority=1)
    t.add("Unknown", id="d", priority=1)
    t.add("Person only", id="e", minutes=5, priority=1, move="person")
    t.add("Agent only", id="f", minutes=5, priority=3, move="agent", project="widget")
    t.add("Live", id="live", minutes=5, priority=1)
    for id in "abcdef":
        t.bank(id)
    before = {id: t.show(id)["entity"]["version"] for id in "abcdef"}
    everything = [x["id"] for x in t.bank_pick(limit=10)]
    assert everything == ["c", "d", "e", "b", "f", "a"]
    assert "live" not in everything
    fit = [x["id"] for x in t.bank_pick(fit=30, limit=10)]
    assert fit == ["e", "b", "f", "a"] and "c" not in fit and "d" not in fit
    assert [x["id"] for x in t.bank_pick(fit=30, project="widget")] == ["b", "f"]
    assert [x["id"] for x in t.bank_pick(fit=30, move="agent")] == ["f"]
    assert [x["id"] for x in t.bank_pick(fit=30, move="person")] == ["e"]
    assert [x["id"] for x in t.bank_pick(fit=30, limit=1)] == ["e"]
    assert {id: t.show(id)["entity"]["version"] for id in "abcdef"} == before
    with pytest.raises(DomainError):
        t.bank_pick(move="robot")


def test_pick_respects_scope():
    t = make()
    t.add("Home chore", id="h", scope="home", minutes=5)
    t.add("Studio chore", id="s", scope="studio", minutes=5)
    t.bank("h")
    t.bank("s")
    assert [x["id"] for x in t.bank_pick(scope="studio")] == ["s"]


# -- obviate


def test_obviate_directly_under_a_standing_grant_records_who_why_and_link():
    store = Store(":memory:")
    lead = at(store, "lead", NOW)
    lead.actor_add("lead", type="person", id="lead")
    lead.add("Match the rounded rectangles", id="round")
    lead.bank("round")
    lead.grant_add("bank.obviate", grantee="courier")
    courier = at(store, "courier", NOW)
    done = courier.obviate("round", by="https://example.test/commit/abc123", evidence="Switched to tldraw's shape code")
    assert done["status"] == "cancelled" and done["bank"] is None
    assert done["obviated"]["reason"] == "obviated"
    assert done["obviated"]["by"] == "https://example.test/commit/abc123"
    assert done["obviated"]["evidence"] == "Switched to tldraw's shape code"
    assert done["obviated"]["by_actor"] == "courier"
    shown = courier.show("round")
    assert shown["entity"]["obviated"]["by"] == "https://example.test/commit/abc123"


def test_obviate_by_a_daymark_id_must_exist():
    t = make()
    t.actor_add("sam", type="person", id="sam")
    t.add("Old", id="old")
    t.add("Replacement", id="new")
    t.grant_add("bank.obviate", grantee="sam")
    with pytest.raises(DomainError):
        t.obviate("old", by="nothing-here", evidence="x")
    ok = t.obviate("old", by="new", evidence="Covered by new")
    assert ok["obviated"]["by"] == "new"


def test_obviate_without_a_grant_proposes_and_a_decider_accepts():
    store = Store(":memory:")
    lead = at(store, "lead", NOW)
    lead.actor_add("lead", type="person", id="lead")  # accepting an obviation needs a person (A30)
    lead.add("Match the rounded rectangles", id="round")
    lead.bank("round")
    agent = at(store, "courier", NOW)
    result = agent.obviate("round", by="msg:thread-9", evidence="The owner dropped the requirement")
    proposal = result["proposal"]
    assert proposal["status"] == "proposed" and proposal["title"] == "Obviate Match the rounded rectangles"
    assert lead.show("round")["entity"]["status"] == "parked"  # nothing changed yet
    accepted = lead.accept(proposal["id"])
    target = lead.show("round")["entity"]
    assert target["status"] == "cancelled" and target["obviated"]["by"] == "msg:thread-9"
    assert target["obviated"]["by_actor"] == "lead" and target["obviated"]["proposed_by"] == "courier"
    assert accepted["status"] in {"completed", "open"}
    assert lead.show(proposal["id"])["entity"]["status"] == "completed"


def test_obviate_refuses_without_evidence_or_link_and_leaves_the_task_alone():
    t = make()
    t.actor_add("sam", type="person", id="sam")
    t.add("Keep", id="keep")
    t.grant_add("bank.obviate", grantee="sam")
    for kwargs in ({"by": "x", "evidence": ""}, {"by": "x", "evidence": "   "}, {"by": "", "evidence": "why"}):
        with pytest.raises(DomainError):
            t.obviate("keep", **kwargs)
    assert t.show("keep")["entity"]["status"] == "open"
    with pytest.raises(DomainError):
        t.obviate("keep", by="keep", evidence="itself")


def test_reopen_restores_an_obviated_task():
    t = make()
    t.actor_add("sam", type="person", id="sam")
    t.add("Was needed", id="n")
    t.grant_add("bank.obviate", grantee="sam")
    t.obviate("n", by="https://example.test/m/1", evidence="Gone")
    back = t.reopen("n")
    assert back["status"] == "open" and back["obviated"] is None


def test_a_plain_cancel_has_no_obviation():
    t = make()
    t.add("Cancelled", id="c")
    assert t.cancel("c")["obviated"] is None


# -- recheck by event


def test_nothing_is_due_by_default_and_a_passed_date_makes_it_due():
    store = Store(":memory:")
    t = at(store, "sam", NOW)
    t.add("No timer", id="plain")
    t.add("Dated", id="dated")
    t.bank("plain")
    t.bank("dated", recheck_after="2030-04-05")
    assert at(store, "sam", LATER).bank_list(due=True)[0]["id"] == "dated"
    assert [x["id"] for x in at(store, "sam", LATER).bank_list(due=True)] == ["dated"]
    assert {x["id"] for x in t.bank_list()} == {"plain", "dated"}
    assert t.bank_list(due=True) == []
    assert t.agenda()["banked"] == 2


def test_a_change_in_something_linked_makes_a_banked_item_due_until_kept():
    store = Store(":memory:")
    t = at(store, "sam", NOW)
    t.add("Blocker", id="blocker")
    t.add("Condition-bearing goal", kind="goal", id="g")
    t.condition("Lease agreed", goal="g", id="cond")
    t.add("Other", id="other")
    t.add("Waits on blocker", id="dep", depends_on=["blocker"])
    t.add("Advances the condition", id="adv", advances=["cond"])
    t.add("About other", id="abt")
    t.add("Unrelated", id="unrelated")
    for id in ("dep", "adv", "unrelated"):
        t.bank(id)
    t.bank("abt", about=["other"])
    assert t.bank_list(due=True) == []
    later = at(store, "sam", LATER)
    later.done("blocker")
    later.assess("cond", "met", evidence="Signed")
    later.done("other")
    due = {x["id"]: x for x in later.bank_list(due=True)}
    assert set(due) == {"dep", "adv", "abt"}
    assert due["dep"]["due_because"] and due["abt"]["due_because"]
    kept = later.bank_keep("dep", note="Still not worth it")
    assert kept["bank"]["checked_at"]
    assert {x["id"] for x in later.bank_list(due=True)} == {"adv", "abt"}


def test_keep_also_pushes_a_passed_date_forward_only_when_given():
    store = Store(":memory:")
    t = at(store, "sam", NOW)
    t.add("Dated", id="d")
    t.bank("d", recheck_after="2030-04-05")
    later = at(store, "sam", LATER)
    assert [x["id"] for x in later.bank_list(due=True)] == ["d"]
    later.bank_keep("d", recheck_after="2030-05-01")
    assert later.bank_list(due=True) == []
    with pytest.raises(DomainError):
        later.bank_keep("d", recheck_after="soon")
    t.add("Live", id="live")
    with pytest.raises(DomainError):
        t.bank_keep("live")


# -- the maintenance ritual regression


def test_maintenance_names_conditions_to_reassess():
    store = Store(":memory:")
    lead = at(store, "lead", "2026-03-02T09:00:00+00:00")
    lead.add("Move the sample office", kind="goal", id="move")
    lead.condition("The sample lease is agreed", goal="move", id="lease")
    lead.add("Draft the sample lease", id="draft", advances=["lease"], move="agent")
    at(store, "worker", "2026-03-02T10:00:00+00:00").done("draft", note="Draft sent")
    result = maintenance(at(store, "lead", "2026-03-02T10:00:00+00:00"))
    assert [x["id"] for x in result["to_reassess"]] == ["lease"]
    assert result["to_reassess"][0]["goal_id"] == "move"
