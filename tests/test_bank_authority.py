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


def test_http_import_of_a_new_obviated_record_needs_the_grant_and_a_live_link():
    auth = {"l": {"workspace": WS, "principal": "lead"}, "c": {"workspace": WS, "principal": "courier"}}
    snapshot = _obviated_snapshot()
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        _store, lead, _courier = team(store)
        body = {"operation_id": "imp-1", "snapshot": snapshot, "expected_version": 0}
        refused = server.post("/v1/import", json=body, headers={"Authorization": "Bearer l"})
        assert refused.status_code == 403, refused.text  # a person, but no bank.obviate grant
        with pytest.raises(DomainError):
            store.get(WS, "old")
        lead.grant_add("bank.obviate", grantee="courier")
        dangling = {**snapshot, "entities": [{**e, "obviated": {**e["obviated"], "by": "no-such-record"}}
                                             for e in snapshot["entities"]]}
        broken = server.post("/v1/import", headers={"Authorization": "Bearer c"},
                             json={**body, "operation_id": "imp-2", "snapshot": dangling})
        assert broken.status_code == 422, broken.text
        with pytest.raises(DomainError):
            store.get(WS, "old")
        accepted = server.post("/v1/import", json={**body, "operation_id": "imp-3"},
                               headers={"Authorization": "Bearer c"})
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


# -- Round 3 (daymark#16): bootstrap, acceptance and recheck edges


def _post(server, token, action, payload, expected_version=0, op=None):
    body = {"operation_id": op or f"{token}-{action}-{payload.get('id')}", "action": action,
            "payload": payload, "expected_version": expected_version}
    return server.post("/v1/operations", json=body, headers={"Authorization": f"Bearer {token}"})


def test_over_http_no_token_bound_caller_bootstraps_the_first_person():
    auth = {"c": {"workspace": WS, "principal": "courier"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        local = at(store, "courier")
        local.actor_add("courier", type="agent", id="courier")
        created = _post(server, "c", "create", {"id": "boss", "kind": "actor", "title": "Boss", "actor_type": "person"})
        assert created.status_code == 403, created.text
        become = _post(server, "c", "identify", {"id": "courier", "actor_type": "person"},
                       expected_version=version(local, "courier"))
        assert become.status_code == 403, become.text
        batch = server.post("/v1/operations/batch", headers={"Authorization": "Bearer c"}, json={"operations": [
            {"operation_id": "b1", "action": "create", "expected_version": 0,
             "payload": {"id": "boss", "kind": "actor", "title": "Boss", "actor_type": "person"}}]})
        assert batch.status_code == 200 and not batch.json()["results"][0]["ok"], batch.text
        assert local.actors(type="person") == []
        # The same caller, acting locally, may register the first person.
        local.actor_add("Sam", type="person", id="sam")
        assert [a["id"] for a in local.actors(type="person")] == ["sam"]


def test_a_person_over_http_cannot_create_a_person_either():
    auth = {"l": {"workspace": WS, "principal": "lead"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        _store, lead, _courier = team(store)
        created = _post(server, "l", "create", {"id": "robin", "kind": "actor", "title": "Robin", "actor_type": "person"})
        assert created.status_code == 403, created.text
        promoted = _post(server, "l", "identify", {"id": "courier", "actor_type": "person"},
                         expected_version=version(lead, "courier"))
        assert promoted.status_code == 403, promoted.text
        assert [a["id"] for a in lead.actors(type="person")] == ["lead"]


def test_http_import_cannot_create_a_person():
    auth = {"l": {"workspace": WS, "principal": "lead"}}
    source, _lead, _courier = team()
    snapshot = source.export(WS)
    snapshot["entities"] = [e for e in snapshot["entities"] if e["id"] == "lead"]
    snapshot["events"] = [e for e in snapshot["events"] if e["entity_id"] == "lead"]
    snapshot["operations"] = []
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        body = {"operation_id": "imp-person", "snapshot": snapshot, "expected_version": 0}
        refused = server.post("/v1/import", json=body, headers={"Authorization": "Bearer l"})
        assert refused.status_code == 403, refused.text
        assert store.list(WS, kind="actor") == []


def test_archiving_the_sole_person_leaves_a_local_way_back():
    store, lead, courier = team()
    lead.archive("lead")
    assert lead.actors(type="person") == []
    restored = courier.unarchive("lead")  # local: restore the archived person
    assert restored["archived"] is False
    lead.actor_add("Robin", type="person", id="robin")  # and lead is a person again
    lead.archive("lead")
    at(store, "robin").archive("robin")
    courier.actor_add("Sam", type="person", id="sam")  # local bootstrap: no active person
    assert [a["id"] for a in courier.actors(type="person")] == ["sam"]
    # Archived names stay reserved for people.
    with pytest.raises(DomainError):
        courier.actor_add("Squatter", type="agent", id="squat", aliases=["robin"])


def test_over_http_an_archived_sole_person_is_not_a_bootstrap_door():
    auth = {"c": {"workspace": WS, "principal": "courier"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        _store, lead, _courier = team(store)
        lead.archive("lead")
        created = _post(server, "c", "create", {"id": "boss", "kind": "actor", "title": "Boss", "actor_type": "person"})
        assert created.status_code == 403, created.text
        restored = _post(server, "c", "update", {"id": "lead", "archived": False},
                         expected_version=store.get(WS, "lead")["version"])
        assert restored.status_code == 403, restored.text
        assert store.get(WS, "lead")["archived"] is True


def test_accepting_an_obviation_proposal_needs_a_person_or_the_grant():
    store, lead, courier = team()
    lead.actor_add("helper", type="agent", id="helper")
    helper = at(store, "helper")
    lead.add("Old", id="old")
    filed = courier.obviate("old", by="https://example.test/x", evidence="Gone")
    proposal = filed["proposal"]["id"]
    assert store.decision_access(WS, "courier")["policy_allows"]  # deciders: [] admits any writer
    for agent in (courier, helper):
        with pytest.raises(DomainError) as refused:
            agent.accept(proposal)
        assert refused.value.code == "forbidden"
    assert lead.show("old")["entity"]["status"] == "open"
    # An ordinary proposal is unaffected: the general decider policy still admits any writer.
    plain = courier.propose("Plain idea")
    assert helper.accept(plain["id"])["status"] == "open"
    lead.grant_add("bank.obviate", grantee="helper")
    helper.accept(proposal)
    assert lead.show("old")["entity"]["obviated"]["by"] == "https://example.test/x"


def test_a_person_accepts_an_obviation_proposal_without_a_grant():
    _store, lead, courier = team()
    lead.add("Old", id="old")
    filed = courier.obviate("old", by="https://example.test/x", evidence="Gone")
    lead.accept(filed["proposal"]["id"])
    assert lead.show("old")["entity"]["status"] == "cancelled"


def test_undo_refuses_an_obviation_whose_link_no_longer_resolves():
    store, lead, courier = team()
    lead.add("Old", id="old")
    lead.add("Replacement", id="replacement")
    lead.grant_add("bank.obviate", grantee="courier")
    courier.obviate("old", by="replacement", evidence="Replaced")
    lead.reopen("old")
    store.execute(WS, "drop-replacement", "delete", {"id": "replacement"},
                  expected_version=version(lead, "replacement"), actor="lead")
    with pytest.raises(DomainError) as refused:
        courier.undo("old")
    assert refused.value.code == "invalid"
    assert lead.show("old")["entity"]["status"] == "open"


def test_synced_banking_does_not_count_older_local_events_as_triggers():
    # Wall clock throughout: events are stamped when written, and so is the bank record here.
    replica = Store(":memory:")
    local = at(replica, "sam", None)
    local.add("Blocker", id="blocker")
    local.add("Waits", id="dep", depends_on=["blocker"])
    primary = Store(":memory:")
    primary.sync_push(WS, replica.sync_pull(WS))
    at(primary, "sam", None).bank("dep")  # banked on the primary, after the local events
    replica.sync_push(WS, primary.sync_pull(WS))  # arrives with no local bank event
    assert replica.get(WS, "dep")["bank"]
    assert local.bank_list(due=True) == []
    # A local change after the banking still counts, even one that returns to the baseline
    # (done, then reopened), which only the event history can show.
    local.done("blocker")
    local.reopen("blocker")
    due = local.bank_list(due=True)
    assert [x["id"] for x in due] == ["dep"]
    assert "blocker" in due[0]["due_because"][0]


# -- Round 4: three consistency fixes


def test_over_http_a_person_cannot_be_demoted_singly_or_in_a_batch():
    auth = {"l": {"workspace": WS, "principal": "lead"}}
    with closing(Store(":memory:")) as store, TestClient(create_app(store, auth)) as server:
        _store, lead, _courier = team(store)
        lead.actor_add("Robin", type="person", id="robin")
        for target, actor_type in (("robin", "agent"), ("lead", "service")):
            op = {"operation_id": f"demote-{target}", "action": "identify",
                  "payload": {"id": target, "actor_type": actor_type}, "expected_version": version(lead, target)}
            single = server.post("/v1/operations", json=op, headers={"Authorization": "Bearer l"})
            assert single.status_code == 403, single.text
            batch = server.post("/v1/operations/batch", headers={"Authorization": "Bearer l"},
                                json={"operations": [{**op, "operation_id": f"b-{target}"}], "atomic": True})
            assert batch.status_code == 200 and not batch.json()["results"][0]["ok"], batch.text
            assert batch.json()["results"][0]["error"]["code"] == "forbidden"
        assert {a["id"] for a in lead.actors(type="person")} == {"lead", "robin"}
        lead.actor_identify("robin", type="agent")  # locally a person still may


def test_generic_cli_writes_carry_the_acting_identity(tmp_path, monkeypatch):
    import json

    from daymark import cli

    db = str(tmp_path / "d.sqlite3")
    store, _lead, _courier = team(Store(db))
    store.close()
    payload = tmp_path / "robin.json"
    payload.write_text(json.dumps({"id": "robin", "kind": "actor", "title": "Robin", "actor_type": "person"}))
    argv = ["create", "--operation-id", "add-robin", "--file", str(payload)]
    assert cli.main(["--db", db, "--workspace", WS, "--as", "lead", *argv]) == 0
    monkeypatch.setenv("DAYMARK_ACTOR", "robin")
    payload.write_text(json.dumps({"id": "kit", "kind": "actor", "title": "Kit", "actor_type": "person"}))
    argv = ["create", "--operation-id", "add-kit", "--file", str(payload)]
    assert cli.main(["--db", db, "--workspace", WS, *argv]) == 0
    with closing(Store(db)) as store:
        assert {a["id"] for a in at(store, "lead").actors(type="person")} == {"lead", "robin", "kit"}
