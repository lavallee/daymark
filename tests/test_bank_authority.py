"""Regressions from the second review of the bank (daymark#16): who is a person, restore paths, synced recheck."""

from __future__ import annotations

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks
from daymark.api import create_app

NOW = "2030-04-03T15:00:00+00:00"
LATER = "2030-04-10T15:00:00+00:00"
WS = "home"


def at(store, actor, now=NOW, workspace=WS):
    return Tasks(store, workspace, actor=actor, timezone="UTC", now=now)


def team(store=None):
    """``lead`` is a registered person and ``courier`` a registered agent."""
    store = store or Store(":memory:")
    lead = at(store, "lead")
    lead.actor_add("lead", type="person", id="lead")
    lead.actor_add("courier", type="agent", id="courier")
    return store, lead, at(store, "courier")


def version(t, id):
    return t.show(id)["entity"]["version"]


# -- 1: an agent cannot make itself a person


def test_an_agent_cannot_turn_its_own_record_into_a_person_and_then_obviate():
    store, lead, courier = team()
    lead.add("Old", id="old")
    for change in ({"actor_type": "person"}, {"title": "lead"}, {"aliases": ["lead"]},
                   {"messaging_principal": "lead"}):
        with pytest.raises(DomainError):
            store.execute(WS, "self-promote", "update", {"id": "courier", **change},
                          expected_version=version(lead, "courier"), actor="courier")
    with pytest.raises(DomainError) as refused:
        courier.actor_identify("courier", type="person")
    assert refused.value.code == "forbidden"
    assert lead.show("courier")["entity"]["actor_type"] == "agent"
    with pytest.raises(DomainError):
        courier.grant_add("bank.obviate", grantee="courier")
    assert "proposal" in courier.obviate("old", by="https://example.test/x", evidence="x")
    assert lead.show("old")["entity"]["status"] == "open"


def test_over_http_a_token_bound_agent_cannot_promote_itself():
    auth = {"c": {"workspace": WS, "principal": "courier"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        _store, lead, _courier = team(store)
        for action, payload in (("update", {"id": "courier", "actor_type": "person"}),
                                ("identify", {"id": "courier", "actor_type": "person"}),
                                ("create", {"id": "c2", "kind": "actor", "title": "C2", "actor_type": "person"})):
            body = {"operation_id": f"promote-{action}", "action": action, "payload": payload,
                    "expected_version": 0 if action == "create" else version(lead, "courier")}
            response = server.post("/v1/operations", json=body, headers={"Authorization": "Bearer c"})
            assert response.status_code in {403, 422}, response.text
        assert lead.show("courier")["entity"]["actor_type"] == "agent"
        assert [a["id"] for a in lead.actors(type="person")] == ["lead"]


def test_only_a_person_registers_a_person_after_the_first_one():
    store = Store(":memory:")
    courier = at(store, "courier")
    courier.actor_add("courier", type="agent", id="courier")
    courier.actor_add("Sam", type="person", id="sam")  # bootstrap: no person yet
    with pytest.raises(DomainError) as refused:
        courier.actor_add("Mallory", type="person", id="mallory")
    assert refused.value.code == "forbidden"
    courier.actor_add("helper", type="agent", id="helper")  # agents stay open
    courier.actor_add("hook", type="service", id="hook")
    with pytest.raises(DomainError):
        courier.actor_add("Alias thief", type="agent", id="thief", aliases=["sam"])
    sam = at(store, "sam")
    sam.actor_add("Robin", type="person", id="robin")
    assert {a["id"] for a in sam.actors(type="person")} == {"sam", "robin"}


def test_a_person_changes_identity_through_identify_and_others_cannot_touch_a_person():
    _store, lead, courier = team()
    with pytest.raises(DomainError):
        lead.edit("courier", title="Courier Two")
    renamed = lead.actor_identify("courier", name="Courier Two", aliases=["c2"])
    assert renamed["title"] == "Courier Two" and renamed["aliases"] == ["c2"]
    courier.actor_identify("courier", principal="courier-bot")  # an agent may re-identify an agent
    for attempt in (lambda: courier.actor_identify("lead", name="Someone else"),
                    lambda: courier.edit("lead", description="Changed by an agent"),
                    lambda: courier.archive("lead")):
        with pytest.raises(DomainError):
            attempt()
    assert lead.show("lead")["entity"]["title"] == "lead"
    lead.actor_identify("courier", type="person")
    assert lead.show("courier")["entity"]["actor_type"] == "person"


def test_undo_cannot_bring_back_a_person_record_for_an_agent():
    _store, lead, courier = team()
    lead.actor_identify("courier", type="person")
    lead.actor_identify("courier", type="agent")
    with pytest.raises(DomainError):
        courier.undo("courier")
    assert lead.show("courier")["entity"]["actor_type"] == "agent"


# -- 2: restore paths


def test_undo_cannot_reinstate_an_obviation_without_the_grant():
    _store, lead, courier = team()
    lead.add("Old", id="old")
    grant = lead.grant_add("bank.obviate", grantee="courier")
    courier.obviate("old", by="https://example.test/x", evidence="Gone")
    lead.reopen("old")
    lead.grant_revoke(grant["id"])
    with pytest.raises(DomainError) as refused:
        courier.undo("old")
    assert refused.value.code == "forbidden"
    assert lead.show("old")["entity"]["status"] == "open"
    lead.grant_add("bank.obviate", grantee="courier")
    back = courier.undo("old")
    assert back["status"] == "cancelled" and back["obviated"]["by"] == "https://example.test/x"


def _obviated_snapshot():
    source, lead, courier = team()
    lead.add("Old", id="old")
    lead.grant_add("bank.obviate", grantee="courier")
    courier.obviate("old", by="https://example.test/x", evidence="Gone")
    snapshot = source.export(WS)
    snapshot["entities"] = [e for e in snapshot["entities"] if e["id"] == "old"]
    snapshot["events"] = [e for e in snapshot["events"] if e["entity_id"] == "old"]
    snapshot["operations"] = []
    return snapshot


def test_http_import_of_an_obviated_record_needs_a_person():
    auth = {"c": {"workspace": WS, "principal": "courier"}, "l": {"workspace": WS, "principal": "lead"}}
    snapshot = _obviated_snapshot()
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        team(store)
        body = {"operation_id": "imp-1", "snapshot": snapshot, "expected_version": 0}
        refused = server.post("/v1/import", json=body, headers={"Authorization": "Bearer c"})
        assert refused.status_code == 403, refused.text
        with pytest.raises(DomainError):
            store.get(WS, "old")
        accepted = server.post("/v1/import", json={**body, "operation_id": "imp-2"},
                               headers={"Authorization": "Bearer l"})
        assert accepted.status_code == 200, accepted.text
        assert store.get(WS, "old")["obviated"]["by"] == "https://example.test/x"


def test_local_import_and_sync_keep_their_local_trust():
    snapshot = _obviated_snapshot()
    target = Store(":memory:")
    target.import_snapshot(WS, snapshot, operation_id="local-import", expected_version=0)
    assert target.get(WS, "old")["obviated"]["by"] == "https://example.test/x"
    source = Store(":memory:")
    source.import_snapshot(WS, snapshot, operation_id="seed", expected_version=0)
    synced = Store(":memory:")
    assert synced.sync_push(WS, source.sync_pull(WS))["applied"] == ["old"]


# -- 3: synced changes reach recheck


def test_recheck_sees_an_event_driven_change_and_a_synced_one():
    primary = Store(":memory:")
    t = at(primary, "sam")
    t.add("Blocker", id="blocker")
    t.add("Waits", id="dep", depends_on=["blocker"])
    t.bank("dep")
    replica = Store(":memory:")
    replica.sync_push(WS, primary.sync_pull(WS))
    assert at(replica, "sam", LATER).bank_list(due=True) == []

    later = at(primary, "sam", LATER)
    later.done("blocker")  # recorded with an event on the primary
    assert [x["id"] for x in later.bank_list(due=True)] == ["dep"]

    replica.sync_push(WS, primary.sync_pull(WS))  # arrives with no local event
    due = at(replica, "sam", LATER).bank_list(due=True)
    assert [x["id"] for x in due] == ["dep"]
    assert "blocker" in due[0]["due_because"][0]
