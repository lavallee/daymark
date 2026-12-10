"""Regressions from the independent review of the bank (daymark#16): authority, restore, recheck, plan."""

from __future__ import annotations

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks
from daymark.api import create_app
from daymark.client import Client

NOW = "2030-04-03T15:00:00+00:00"
LATER = "2030-04-10T15:00:00+00:00"
WS = "home"


def at(store, actor, now=NOW, workspace=WS):
    return Tasks(store, workspace, actor=actor, timezone="UTC", now=now)


def team():
    """A store where ``lead`` is a registered person and ``courier`` a registered agent."""
    store = Store(":memory:")
    lead = at(store, "lead")
    lead.actor_add("lead", type="person", id="lead")
    lead.actor_add("courier", type="agent", id="courier")
    return store, lead, at(store, "courier")


def execute(store, actor, action, payload, version, op="op-1"):
    return store.execute(WS, op, action, payload, expected_version=version, actor=actor)


# -- 1: generic writes cannot obviate


def test_generic_edit_cannot_set_an_obviation_even_for_an_ungranted_actor():
    store, lead, courier = team()
    lead.add("Old", id="old")
    with pytest.raises(DomainError):
        courier.edit("old", status="cancelled", obviated={"by": "nothing-here", "evidence": "x"})
    with pytest.raises(DomainError):
        execute(store, "courier", "update", {"id": "old", "status": "cancelled", "obviated": {"by": "x:y", "evidence": "z"}}, 1)
    with pytest.raises(DomainError):
        execute(store, "courier", "create", {"id": "born", "title": "Born", "status": "cancelled",
                                              "obviated": {"by": "x:y", "evidence": "z"}}, 0)
    assert lead.show("old")["entity"]["status"] == "open"


def test_generic_edit_cannot_obviate_even_with_a_grant():
    _store, lead, courier = team()
    lead.add("Old", id="old")
    lead.grant_add("bank.obviate", grantee="courier")
    with pytest.raises(DomainError):
        courier.edit("old", status="cancelled", obviated={"by": "x:y", "evidence": "z"})


def test_the_obviate_action_needs_the_grant_a_real_link_and_evidence():
    store, lead, _courier = team()
    lead.add("Old", id="old")
    lead.add("New", id="new")
    body = {"id": "old", "by": "https://example.test/c/1", "evidence": "Superseded"}
    with pytest.raises(DomainError) as refused:
        execute(store, "courier", "obviate", body, 1)
    assert refused.value.code == "forbidden"
    lead.grant_add("bank.obviate", grantee="courier")
    for bad in ({"by": "nothing-here"}, {"by": "no scheme here"}, {"evidence": "   "}, {"by": "old"}):
        with pytest.raises(DomainError):
            execute(store, "courier", "obviate", {**body, **bad}, 1, op="bad")
    done = execute(store, "courier", "obviate", {**body, "by": "new"}, 1)
    assert done["status"] == "cancelled" and done["obviated"]["by_actor"] == "courier"


def test_obviate_over_http_operations_and_batch_is_enforced():
    auth = {"c": {"workspace": WS, "principal": "courier"}, "l": {"workspace": WS, "principal": "lead"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        lead = at(store, "lead")
        lead.add("Old", id="old")
        sneaky = {"id": "old", "status": "cancelled", "obviated": {"by": "ghost", "evidence": "x"}}
        head = {"Authorization": "Bearer c"}
        one = server.post("/v1/operations", headers=head, json={
            "operation_id": "h1", "action": "update", "payload": sneaky, "expected_version": 1})
        assert one.status_code >= 400
        many = server.post("/v1/operations/batch", headers=head, json={"operations": [{
            "operation_id": "h2", "action": "update", "payload": sneaky, "expected_version": 1}]}).json()
        assert many["results"][0]["ok"] is False
        direct = server.post("/v1/operations", headers=head, json={
            "operation_id": "h3", "action": "obviate",
            "payload": {"id": "old", "by": "msg:1", "evidence": "x"}, "expected_version": 1})
        assert direct.status_code == 403
        assert lead.show("old")["entity"]["status"] == "open"


# -- 2: only a person grants bank.obviate


def test_an_agent_cannot_issue_widen_or_renew_a_bank_obviate_grant():
    store, lead, courier = team()
    for who in (courier, at(store, "stranger")):
        with pytest.raises(DomainError) as refused:
            who.grant_add("bank.obviate", grantee=who.actor)
        assert refused.value.code == "forbidden"
    with pytest.raises(DomainError):
        courier.grant_add("bank.obviate", grantee="*")
    issued = lead.grant_add("bank.obviate", grantee="courier", id="gr-keep")
    with pytest.raises(DomainError):
        courier.grant_add("bank.obviate", grantee="*", id=issued["id"])  # widen
    with pytest.raises(DomainError):
        courier.grant_add("bank.obviate", grantee="courier", id=issued["id"], expires_at="2031-01-01")  # renew
    assert [g["grantee"] for g in lead.grants()] == ["courier"]
    # A person may do all three, and other scopes are unchanged for an agent.
    assert lead.grant_add("bank.obviate", grantee="*", id=issued["id"])["grantee"] == "*"
    assert courier.grant_add("repo.read", grantee="courier")["scope"] == "repo.read"


def test_an_agent_cannot_mint_the_grant_by_answering_a_question():
    _store, lead, courier = team()
    courier.add("Needs a ruling", id="q")
    courier.ask("q", "May couriers obviate?", to="lead", options=["yes", "no"])
    with pytest.raises(DomainError):
        courier.answer("q", "Yes, always", heard_from="lead", make_standing=True, grant_scope="bank.obviate")
    assert lead.grants() == []


# -- 3: reopen restores the prior state


def _grant(lead):
    lead.grant_add("bank.obviate", grantee="lead")


def test_reopen_restores_a_banked_task_with_its_recheck_data():
    _store, lead, _ = team()
    lead.add("Other", id="other")
    lead.add("Banked", id="b")
    lead.bank("b", recheck_after="2030-05-01", about=["other"])
    before = lead.show("b")["entity"]["bank"]
    _grant(lead)
    lead.obviate("b", by="msg:1", evidence="Gone")
    back = lead.reopen("b")
    assert back["status"] == "parked" and back["obviated"] is None
    assert back["bank"]["recheck_after"] == before["recheck_after"] and back["bank"]["about"] == ["other"]
    assert [x["id"] for x in lead.bank_list()] == ["b"]


def test_reopen_restores_parked_and_waiting_with_detail():
    _store, lead, _ = team()
    _grant(lead)
    lead.add("Shelved", id="p")
    lead.park("p")
    lead.obviate("p", by="msg:1", evidence="Gone")
    back = lead.reopen("p")
    assert back["status"] == "parked" and back["bank"] is None
    lead.add("Waits", id="w")
    lead.wait("w", "the vendor", asked_on="2030-04-01", next_nudge="2030-04-08")
    waiting = lead.show("w")["entity"]
    lead.obviate("w", by="msg:2", evidence="Gone")
    back = lead.reopen("w")
    assert back["status"] == "waiting" and back["waiting_on"] == waiting["waiting_on"]
    assert back["waiting_detail"] == waiting["waiting_detail"]


def test_reopen_of_other_cancellations_and_open_obviations_stays_plain_open():
    _store, lead, _ = team()
    _grant(lead)
    lead.add("Cancelled", id="c")
    lead.cancel("c")
    assert lead.reopen("c")["status"] == "open"
    lead.add("Was open", id="o")
    lead.obviate("o", by="msg:1", evidence="Gone")
    assert lead.reopen("o")["status"] == "open"


# -- 4: accepting applies the obviation server-side


def test_accept_applies_the_obviation_in_the_store_whatever_the_surface():
    store, lead, courier = team()
    lead.add("Old", id="old")
    proposal = courier.obviate("old", by="msg:9", evidence="Dropped")["proposal"]
    accepted = execute(store, "lead", "accept", {"id": proposal["id"]}, proposal["version"], op="acc")
    target = lead.show("old")["entity"]
    assert target["status"] == "cancelled" and target["obviated"]["by_actor"] == "lead"
    assert target["obviated"]["proposed_by"] == "courier"
    assert accepted["status"] == "completed"
    assert execute(store, "lead", "accept", {"id": proposal["id"]}, proposal["version"], op="acc")["status"] == "completed"  # replay


def test_http_accept_obviates_without_a_client_continuation():
    auth = {"c": {"workspace": WS, "principal": "courier"}, "l": {"workspace": WS, "principal": "lead"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        at(store, "lead").actor_add("lead", type="person", id="lead")  # registered locally
        at(store, "lead").add("Old", id="old")
        with Client("http://sample.invalid", "c", transport=server._transport) as cc, \
                Client("http://sample.invalid", "l", transport=server._transport) as lc:
            proposal = Tasks(cc, "x", actor="courier").obviate("old", by="msg:1", evidence="Dropped")["proposal"]
            raw = server.post("/v1/operations", headers={"Authorization": "Bearer l"}, json={
                "operation_id": "raw-accept", "action": "accept",
                "payload": {"id": proposal["id"]}, "expected_version": proposal["version"]})
            assert raw.status_code == 200
            assert Tasks(lc, "x", actor="lead").show("old")["entity"]["status"] == "cancelled"


# -- 5 and 6: recheck


def test_a_linked_change_that_returns_to_baseline_still_makes_it_due():
    store = Store(":memory:")
    t = at(store, "sam")
    t.add("Blocker", id="blocker")
    t.add("Waits", id="dep", depends_on=["blocker"])
    t.bank("dep")
    later = at(store, "sam", LATER)
    later.done("blocker")
    later.reopen("blocker")
    assert [x["id"] for x in later.bank_list(due=True)] == ["dep"]
    later.bank_keep("dep")
    assert later.bank_list(due=True) == []
    again = at(store, "sam", "2030-04-12T15:00:00+00:00")
    again.done("blocker")
    again.reopen("blocker")
    assert [x["id"] for x in again.bank_list(due=True)] == ["dep"]


def test_a_timestamp_recheck_is_not_due_before_its_time():
    store = Store(":memory:")
    t = at(store, "sam")
    t.add("Timed", id="timed")
    t.add("Dated", id="dated")
    t.bank("timed", recheck_after="2030-04-03T18:00:00+00:00")
    t.bank("dated", recheck_after="2030-04-03")
    assert [x["id"] for x in at(store, "sam", "2030-04-03T16:00:00+00:00").bank_list(due=True)] == ["dated"]
    assert {x["id"] for x in at(store, "sam", "2030-04-03T18:00:00+00:00").bank_list(due=True)} == {"timed", "dated"}


# -- 7: plan views exclude the bank


def test_project_plan_excludes_banked_items_and_counts_them():
    store = Store(":memory:")
    t = at(store, "sam")
    t.project("Widget", id="widget")
    t.add("Live", id="live", project="widget")
    t.add("Idle", id="idle", project="widget")
    t.bank("idle")
    plan = t.plan("widget")
    assert [c["id"] for c in plan["tasks"]] == ["live"]
    assert plan["rollup"]["banked"] == 1 and plan["rollup"]["total"] == 1
    assert "idle" not in str(plan["rollup"]["stages"]) and sum(plan["rollup"]["stages"].values()) == 1
    assert at(store, "sam").bank_list()[0]["id"] == "idle"


def test_project_plan_over_http_excludes_banked_items():
    auth = {"t": {"workspace": WS, "principal": "sam"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        t = at(store, "sam")
        t.project("Widget", id="widget")
        t.add("Live", id="live", project="widget")
        t.add("Idle", id="idle", project="widget")
        t.bank("idle")
        with Client("http://sample.invalid", "t", transport=server._transport) as c:
            plan = Tasks(c, "x", actor="sam").plan("widget")
        assert [x["id"] for x in plan["tasks"]] == ["live"] and plan["rollup"]["banked"] == 1


# -- 8: search labels the bank, mentions reach the inbox


def test_find_returns_banked_items_marked_banked():
    store = Store(":memory:")
    t = at(store, "sam")
    t.add("Round the corners", id="idle")
    t.add("Round the table", id="plain")
    t.park("plain")
    t.bank("idle")
    for kwargs in ({}, {"brief": True}, {"projection": "card"}):
        found = {x["id"]: x for x in t.find("round", **kwargs)}
        assert found["idle"].get("banked") is True, kwargs
        assert not found["plain"].get("banked"), kwargs
    hits = {x["id"]: x for x in t.search("round")["items"]}
    assert hits["idle"].get("banked") is True and not hits["plain"].get("banked")


def test_an_explicit_mention_on_a_banked_item_reaches_the_inbox():
    _store, lead, courier = team()
    lead.add("Banked", id="b")
    lead.bank("b")
    cursor = courier.inbox()["cursor"]
    lead.note("b", "@courier this may matter now")
    mentions = courier.inbox(after=cursor)["mentions"]
    assert [m["id"] for m in mentions] == ["b"]


def test_find_text_marks_banked_items(tmp_path, capsys):
    from daymark import cli

    db = str(tmp_path / "b.db")
    for argv in (("add", "Round corners", "--id", "r"), ("bank", "r")):
        assert cli.main(["--db", db, "--as", "sam", *argv]) == 0
    capsys.readouterr()
    assert cli.main(["--db", db, "--as", "sam", "find", "round"]) == 0
    assert "banked" in capsys.readouterr().out
