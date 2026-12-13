"""Project handoff/steering view and handoff-first strategy. Synthetic records only."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks, strategies
from daymark.api import create_app
from daymark.cli import main
from daymark.client import Client
from daymark.mcp import call, handle

NOW = datetime(2030, 5, 10, 14, 0, tzinfo=UTC)


@pytest.fixture
def store():
    db = Store(":memory:")
    try:
        yield db
    finally:
        db.close()


def actor_tasks(store, actor, workspace="studio", *, now=None):
    return Tasks(store, workspace, actor=actor, timezone="UTC", now=now)


def register_team(lead):
    lead.actor_add("Pat Lead", id="pat", type="person")
    lead.actor_add("Worker Alpha", id="worker-a", type="agent", aliases=["alpha"])


def _by_id(view: dict) -> dict[str, dict]:
    return {item["id"]: item for item in view["items"]}


def test_handoff_surfaces_changed_instructions_before_routine_and_distinguishes_seen_from_answered(store):
    lead = actor_tasks(store, "pat")
    worker = actor_tasks(store, "worker-a")

    lead.actor_add("Pat Lead", id="pat", type="person")
    lead.actor_add("Worker Alpha", id="worker-a", type="agent", aliases=["alpha"])
    lead.project("Sample Rollout", id="rollout", assignee="pat")

    # Routine agent task with no steering guidance or priority change.
    worker.add("Tidy build cache", id="routine-1", project="rollout", move="agent")
    # Steered task: P1 + guidance note + delegate.
    lead.add(
        "Verify invoice totals",
        id="steer-1",
        project="rollout",
        priority=1,
        assignee="pat",
        delegate="worker-a",
        note="Focus on Q4 renewals first.",
        op="op-steer-create",
    )
    # Pending proposal for lead.
    worker.propose("Draft post-launch checklist", id="prop-1", project="rollout")

    # 1. Worker sees steered task ahead of routine work, unseen and not picked up.
    w_view = worker.handoff("rollout")
    assert w_view["project"]["id"] == "rollout"
    assert w_view["project"]["lead"] == "pat"
    assert w_view["action_required"] == ["steer-1"]
    assert w_view["routine"] == ["routine-1"]
    assert w_view["unanswered"]["instructions"] == ["steer-1"]
    assert w_view["unanswered"]["proposals"] == ["prop-1"]

    steered = _by_id(w_view)["steer-1"]
    assert steered["priority"] == 1
    assert steered["accountable"] == "pat"
    assert steered["accountable_source"] == "assignee"
    assert steered["delegate"] == "worker-a"
    assert steered["receiver"] == "worker-a"
    assert steered["latest_guidance_note"]["text"] == "Focus on Q4 renewals first."
    assert steered["latest_guidance_note"]["author"] == "pat"
    assert steered["latest_guidance_note"]["operation_id"] == "op-steer-create"
    assert steered["pickup"]["ack_state"] == "unseen"
    assert steered["pickup"]["picked_up"] is False
    assert steered["pickup"]["seen"] is False
    assert steered["pickup"]["answered"] is False
    assert steered["pickup"]["changed_after_ack"] is False
    assert steered["write_guards"]["expected_version"] == 1
    assert steered["write_guards"]["review_token"]

    # 2. Marking the cursor seen does NOT count as pickup or answering!
    worker.mark_seen(through=w_view["cursor"])
    w_seen = worker.handoff("rollout")
    assert w_seen["action_required"] == ["steer-1"]
    assert w_seen["counts"]["seen_not_acted"] == 1
    steered_seen = _by_id(w_seen)["steer-1"]
    assert steered_seen["pickup"]["seen"] is True
    assert steered_seen["pickup"]["seen_by_receiver"] is True
    assert steered_seen["pickup"]["picked_up"] is False
    assert steered_seen["pickup"]["answered"] is False
    assert steered_seen["pickup"]["ack_state"] == "seen_only"

    # 3. Lead (person) sees what is unanswered (both the seen-only instruction and the proposal).
    p_view = lead.handoff("rollout")
    assert p_view["unanswered"]["instructions"] == ["steer-1"]
    assert p_view["unanswered"]["proposals"] == ["prop-1"]
    assert "prop-1" in p_view["action_required"]
    assert "steer-1" not in p_view["action_required"]
    assert _by_id(p_view)["steer-1"]["pickup"]["seen_by_receiver"] is True
    assert _by_id(p_view)["steer-1"]["pickup"]["picked_up"] is False

    # 4. Worker picks up via existing guarded claim + note verbs (with operation IDs).
    claimed = worker.claim("steer-1", expected_version=1, op="op-claim-1")
    noted = worker.note("steer-1", "Picked up: checking Q4 renewals now.", expected_version=claimed["version"], op="op-ack-1")
    assert noted["version"] == 3

    # Replay of the exact write returns the original result and adds no events or duplicate notes.
    head_before_replay = store.head("studio")
    assert worker.note("steer-1", "Picked up: checking Q4 renewals now.", expected_version=claimed["version"], op="op-ack-1") == noted
    assert store.head("studio") == head_before_replay
    assert len(worker.get("steer-1")["notes"]) == 2

    # Handoff now shows pickup/progress evidence and clears unanswered instructions.
    w_picked = worker.handoff("rollout")
    assert w_picked["action_required"] == []
    assert w_picked["in_progress"] == ["steer-1"]
    assert w_picked["unanswered"]["instructions"] == []
    picked = _by_id(w_picked)["steer-1"]
    assert picked["pickup"]["ack_state"] == "in_progress"
    assert picked["pickup"]["picked_up"] is True
    assert picked["pickup"]["answered"] is True
    assert picked["pickup"]["active_claim"]["owner"] == "worker-a"
    assert picked["pickup"]["latest_receiver_event"]["operation_id"] == "op-ack-1"
    assert picked["pickup"]["latest_receiver_note"]["text"] == "Picked up: checking Q4 renewals now."
    # Latest steering guidance stays preserved alongside the receiver's reply!
    assert picked["latest_guidance_note"]["text"] == "Focus on Q4 renewals first."


def test_changes_after_acknowledgement_retrigger_action_and_reject_stale_writes(store):
    lead = actor_tasks(store, "pat")
    worker = actor_tasks(store, "worker-a")
    register_team(lead)

    lead.project("Billing Audit", id="audit", assignee="pat")
    lead.add("Reconcile ledger", id="ledger", project="audit", delegate="worker-a", priority=2, note="Start with May.")
    worker.claim("ledger", expected_version=1, op="pick-ledger")
    acked = worker.note("ledger", "Started May reconciliation.", expected_version=2, op="ack-ledger")
    assert acked["version"] == 3
    assert worker.handoff("audit")["action_required"] == []

    # Lead changes steering AFTER worker acknowledged (new note + priority raise).
    lead.edit("ledger", priority=1, op="prio-bump")
    revised = lead.note("ledger", "Stop May — reconcile April adjustments first.", op="steer-rev-2")
    assert revised["version"] == 5

    # Stale guarded writes from worker's earlier version MUST fail with conflict.
    for stale_call in (
        lambda: worker.note("ledger", "May done.", expected_version=3, op="late-note"),
        lambda: worker.claim("ledger", expected_version=3, op="late-claim"),
        lambda: worker.edit("ledger", waiting_on="export", expected_version=3, op="late-edit"),
    ):
        with pytest.raises(DomainError) as exc:
            stale_call()
        assert exc.value.code == "conflict"

    # Replaying the earlier acknowledged op STILL replays safely without mutating version 5!
    assert worker.note("ledger", "Started May reconciliation.", expected_version=2, op="ack-ledger") == acked
    assert worker.get("ledger")["version"] == 5

    # Even if worker marks the new cursor seen, changed_after_ack stays true and urgent!
    before_seen = worker.handoff("audit")
    worker.mark_seen(through=before_seen["cursor"])
    after_seen = worker.handoff("audit")

    assert after_seen["action_required"] == ["ledger"]
    assert after_seen["counts"]["changed_after_ack"] == 1
    assert after_seen["unanswered"]["instructions"] == ["ledger"]
    item = _by_id(after_seen)["ledger"]
    assert item["version"] == 5
    assert item["priority"] == 1
    assert item["pickup"]["ack_state"] == "changed_after_ack"
    assert item["pickup"]["changed_after_ack"] is True
    assert item["pickup"]["picked_up"] is False
    assert item["pickup"]["seen"] is True
    assert item["pickup"]["answered"] is False
    assert item["pickup"]["active_claim"]["owner"] == "worker-a"
    assert item["pickup"]["latest_receiver_event"]["operation_id"] == "ack-ledger"
    assert item["steering"]["operation_id"] == "steer-rev-2"
    assert item["latest_guidance_note"]["text"] == "Stop May — reconcile April adjustments first."

    # Worker acknowledges at the new version -> cleared again!
    worker.note("ledger", "Switched to April adjustments.", expected_version=5, op="ack-rev-2")
    resolved = worker.handoff("audit")
    assert resolved["action_required"] == []
    assert resolved["counts"]["changed_after_ack"] == 0
    assert _by_id(resolved)["ledger"]["pickup"]["ack_state"] == "in_progress"


def test_questions_seen_vs_answered_and_answer_pickup_cycle(store):
    lead = actor_tasks(store, "pat")
    worker = actor_tasks(store, "worker-a")
    register_team(lead)

    lead.project("Vendor Review", id="vendor", assignee="pat")
    lead.add("Compare terms", id="terms", project="vendor", delegate="worker-a", move="agent")
    worker.claim("terms")
    worker.ask(
        "terms",
        "Include renewal cap?",
        to="pat",
        options=["Yes, include cap", "No, standard terms"],
        recommend=1,
        kind="decide",
        op="ask-cap",
    )

    # Lead marks seen without answering: question MUST remain unanswered!
    p_before = lead.handoff("vendor")
    lead.mark_seen(through=p_before["cursor"])
    p_after_seen = lead.handoff("vendor")
    assert p_after_seen["action_required"] == ["terms"]
    assert p_after_seen["unanswered"]["questions"] == ["terms"]
    q = _by_id(p_after_seen)["terms"]["question"]
    assert q["status"] == "open"
    assert q["answered"] is False
    assert q["seen_by_recipient"] is True
    assert q["key"].startswith("q:studio:terms:")
    assert _by_id(p_after_seen)["terms"]["pickup"]["answered"] is False

    # Worker sees it in unanswered.questions (waiting on pat), not in worker's action_required.
    w_waiting = worker.handoff("vendor")
    assert w_waiting["action_required"] == []
    assert w_waiting["unanswered"]["questions"] == ["terms"]

    # Lead answers using the guarded question_key.
    lead.answer("terms", choice=1, question_key=q["key"], op="ans-cap")
    assert lead.handoff("vendor")["unanswered"]["questions"] == []
    assert lead.handoff("vendor")["unanswered"]["instructions"] == ["terms"]

    # Worker sees the answer in action_required (question_answered), not changed_after_ack.
    w_answered = worker.handoff("vendor")
    assert w_answered["action_required"] == ["terms"]
    w_item = _by_id(w_answered)["terms"]
    assert w_item["question"]["status"] == "answered_unacted"
    assert w_item["question"]["answered"] is True
    assert "question_answered" in w_item["attention_reasons"]
    assert w_item["pickup"]["changed_after_ack"] is False

    # Worker acts on the answer -> moves to in_progress/acknowledged.
    worker.note("terms", "Applied renewal cap per answer.", expected_version=w_item["version"], op="act-cap")
    w_done_ack = worker.handoff("vendor")
    assert w_done_ack["action_required"] == []
    assert _by_id(w_done_ack)["terms"]["question"]["status"] == "answered_acted"
    assert _by_id(w_done_ack)["terms"]["pickup"]["picked_up"] is True


def test_priority_only_steering_and_handoff_first_strategy_promote_steered_work(store):
    lead = actor_tasks(store, "pat", now=NOW)
    worker = actor_tasks(store, "worker-a", now=NOW)
    register_team(lead)

    lead.project("Ops", id="ops", assignee="pat")
    # Routine task planned today (would normally lead ready/advise!).
    worker.add("Daily cleanup", id="daily", project="ops", plan="2030-05-10", move="agent")
    # Undated task whose priority is raised by lead (no note needed, e.g. priority steering).
    worker.add("Audit permissions", id="perms", project="ops", move="agent")
    lead.edit("perms", priority=1, op="prio-only")

    # Plain ready puts daily (planned today) before perms (no date).
    assert [t["id"] for t in worker.ready(project="ops")] == ["daily", "perms"]

    # Handoff read detects priority-only steering.
    view = worker.handoff("ops")
    assert view["action_required"] == ["perms"]
    assert _by_id(view)["perms"]["steering"]["priority_change"] == {"from": 0, "to": 1}
    assert "priority_change" in _by_id(view)["perms"]["steering"]["signals"]

    # Strategy handoff-first promotes steered work ahead of routine work and writes nothing.
    events_before = store.events("studio", limit=1000)
    advice = worker.advise(profile="plain", settings=["handoff-first"])
    assert [p["id"] for p in advice.picks] == ["perms", "daily"]
    assert any(n.strategy == "handoff-first" and "perms" in n.ids for n in advice.notes)
    assert store.events("studio", limit=1000) == events_before

    # Strategy metadata states evidence honestly.
    meta = strategies.describe("handoff-first")
    assert meta["kind"] == "rank" and meta["evidence"] == "practitioner" and meta.get("evidence_note")


def test_actor_aliases_banked_exclusion_since_cursor_and_sparse_sync_fallback(store):
    lead = actor_tasks(store, "pat")
    lead.actor_add("Pat Lead", id="pat", type="person")
    lead.actor_add("Builder Bot", id="builder", type="agent", aliases=["worker-alias"])
    lead.project("Release", id="rel", assignee="pat")
    lead.add("Ship notes", id="notes-task", project="rel", delegate="builder", priority=1, note="Include checksums.")
    lead.add("Low priority idea", id="banked-task", project="rel")
    lead.bank("banked-task")

    alias_worker = actor_tasks(store, "worker-alias")
    first = alias_worker.handoff("rel")
    assert first["viewer"] == "builder"
    assert first["counts"]["banked"] == 1
    assert "banked-task" not in _by_id(first)
    assert first["action_required"] == ["notes-task"]

    cursor = first["cursor"]
    alias_worker.note("notes-task", "Added checksums.", op="alias-ack")
    after = alias_worker.handoff("rel", since=cursor)
    assert after["action_required"] == []
    assert _by_id(after)["notes-task"]["changed_since_cursor"] is True
    assert _by_id(after)["notes-task"]["pickup"]["picked_up"] is True

    # Sparse synced record with no local events degrades honestly.
    replica = Store(":memory:")
    try:
        r_lead = actor_tasks(replica, "pat")
        r_lead.actor_add("Pat Lead", id="pat", type="person")
        r_lead.actor_add("Builder Bot", id="builder", type="agent", aliases=["worker-alias"])
        r_lead.project("Release", id="rel", assignee="pat")
        bundle = lead.sync_pull(since=0)
        # Keep only the task entity in the sync push so no local task events exist on replica.
        task_only = {**bundle, "entities": [e for e in bundle["entities"] if e["id"] == "notes-task"]}
        r_lead.sync_push(task_only)
        r_worker = actor_tasks(replica, "builder")
        r_view = r_worker.handoff("rel")
        item = _by_id(r_view)["notes-task"]
        assert item["pickup"]["event_history_missing"] is True
        assert item["latest_guidance_note"]["text"] == "Include checksums."
        assert item["pickup"]["latest_receiver_note"]["text"] == "Added checksums."
        assert item["pickup"]["picked_up"] is True
    finally:
        replica.close()


def test_cli_mcp_read_only_and_http_parity(tmp_path, capsys):
    db = tmp_path / "handoff.sqlite3"
    base = ["--db", str(db), "--workspace", "studio", "--tz", "UTC"]

    def cli(*args, actor="pat"):
        code = main([*base, "--as", actor, *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    assert cli("init")[0] == 0
    assert cli("actor", "add", "Pat Lead", "--id", "pat", "--type", "person")[0] == 0
    assert cli("actor", "add", "Worker Alpha", "--id", "worker-a", "--type", "agent")[0] == 0
    assert cli("project", "add", "Migration", "--id", "mig", "--lead", "pat")[0] == 0
    assert cli("add", "Check schema", "--id", "chk", "--project", "mig", "--delegate", "worker-a", "-p", "1", "--note", "Verify indexes first.")[0] == 0
    assert cli("add", "Cleanup temp", "--id", "tmp", "--project", "mig", "--move", "agent")[0] == 0

    # CLI JSON and text output.
    code, raw_json, _ = cli("handoff", "mig", "--json", actor="worker-a")
    assert code == 0
    data = json.loads(raw_json)
    assert data["project"]["id"] == "mig"
    assert data["action_required"] == ["chk"]
    assert data["routine"] == ["tmp"]
    assert _by_id(data)["chk"]["write_guards"]["expected_version"] == 1

    code, text_out, _ = cli("handoff", "mig", actor="worker-a")
    assert code == 0
    assert "Action required (1):" in text_out
    assert "Verify indexes first." in text_out
    assert "--if-version 1" in text_out

    # CLI guarded note succeeds at v1 and rejects stale v1 after moving to v2.
    assert cli("note", "chk", "Checking indexes.", "--if-version", "1", "--op", "cli-ack", actor="worker-a")[0] == 0
    assert cli("note", "chk", "Stale write.", "--if-version", "1", "--op", "cli-stale", actor="worker-a")[0] == 4

    # MCP view (including --read-only) and guarded act parity.
    with closing(Store(db)) as store:
        lead = actor_tasks(store, "pat")
        worker = actor_tasks(store, "worker-a")
        lead.note("chk", "Also check foreign keys.", op="steer-fk")

        ro_reply = handle(
            worker,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "daymark_view", "arguments": {"view": "handoff", "project": "mig", "json": True}}},
            read_only=True,
        )["result"]
        assert not ro_reply.get("isError")
        mcp_data = ro_reply["structuredContent"]
        assert mcp_data["action_required"] == ["chk"]
        assert _by_id(mcp_data)["chk"]["pickup"]["changed_after_ack"] is True
        assert "changed_after_ack" in call(worker, "daymark_view", {"view": "handoff", "id": "mig"}, read_only=True)

        # MCP guarded note rejects stale expected_version and accepts current version.
        stale = handle(
            worker,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "daymark_act", "arguments": {"action": "note", "id": "chk", "text": "Old", "expected_version": 2, "op": "mcp-stale"}}},
        )["result"]
        assert stale["isError"] and stale["structuredContent"]["error"]["code"] == "conflict"

        fresh = handle(
            worker,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "daymark_act", "arguments": {"action": "note", "id": "chk", "text": "Checking FKs too.", "expected_version": 3, "op": "mcp-ack"}}},
        )["result"]
        assert not fresh.get("isError") and fresh["structuredContent"]["version"] == 4

        # HTTP client handoff + /v1/advice with handoff-first.
        lead.note("chk", "One more check: triggers.", op="steer-trig")
        app = create_app(store, {"worker-tok": {"workspace": "studio", "principal": "worker-a"}})
        with (
            TestClient(app) as http,
            Client("http://testserver", "worker-tok", transport=http._transport) as client,
        ):
            remote = Tasks(client, "studio")
            r_handoff = remote.handoff("mig")
            assert r_handoff["action_required"] == ["chk"]
            assert _by_id(r_handoff)["chk"]["pickup"]["changed_after_ack"] is True
            r_advise = remote.advise(profile="plain", settings=["handoff-first"], brief=True)
            assert r_advise.picks[0]["id"] == "chk"
            assert any(n.strategy == "handoff-first" for n in r_advise.notes)


def test_shared_queue_handoff_agent_to_agent_release_and_scope_context_isolation(store):
    lead = actor_tasks(store, "pat")
    worker_a = actor_tasks(store, "worker-a")
    worker_b = actor_tasks(store, "worker-b")
    lead.actor_add("Pat Lead", id="pat", type="person")
    lead.actor_add("Worker A", id="worker-a", type="agent")
    lead.actor_add("Worker B", id="worker-b", type="agent")
    lead.project("Shared Ops", id="shared", assignee="pat")
    lead.add("Desk", id="desk", kind="context")
    lead.add("Phone", id="phone", kind="context")

    lead.add(
        "Check TLS renewal",
        id="tls",
        project="shared",
        move="agent",
        priority=1,
        scope="infra",
        contexts=["desk"],
        note="Verify staging cert first.",
    )
    lead.add(
        "Call courier",
        id="courier",
        project="shared",
        move="agent",
        priority=1,
        scope="office",
        contexts=["phone"],
        note="Confirm pickup slot.",
    )

    # Worker B picks up shared task -> clears unanswered for lead and action_required for worker A.
    worker_b.claim("tls", op="b-claim")
    worker_b.note("tls", "Checking staging cert.", op="b-note")
    assert lead.handoff("shared", scope="infra")["unanswered"]["instructions"] == []
    assert worker_a.handoff("shared", scope="infra")["action_required"] == []
    assert worker_a.handoff("shared", scope="infra")["in_progress"] == ["tls"]

    # Worker B releases with a handoff note -> surfaces for Worker A to pick up next!
    worker_b.release("tls", note="Staging verified; production check remains.", op="b-rel")
    w_a = worker_a.handoff("shared", scope="infra")
    assert w_a["action_required"] == ["tls"]
    assert _by_id(w_a)["tls"]["latest_guidance_note"]["text"] == "Staging verified; production check remains."

    # Context-filtered handoff-first advice must not leak tasks from another context or scope.
    adv = worker_a.advise(profile="plain", settings=["handoff-first"], scope="infra", context="desk")
    assert [p["id"] for p in adv.picks] == ["tls"]
    assert all("courier" not in n.ids for n in adv.notes)


def test_handoff_closed_empty_and_validation_edges(store, tmp_path):
    lead = actor_tasks(store, "pat")
    lead.project("Empty", id="empty")
    empty = lead.handoff("empty")
    assert empty["items"] == [] and empty["counts"]["total"] == 0

    lead.add("Done task", id="done-1", project="empty", priority=1, note="Finished.")
    lead.done("done-1")
    assert lead.handoff("empty")["items"] == []
    with_closed = lead.handoff("empty", include_closed=True)
    assert [it["id"] for it in with_closed["items"]] == ["done-1"]
    assert with_closed["items"][0]["bucket"] == "closed"
    assert with_closed["action_required"] == [] and with_closed["unanswered"]["instructions"] == []

    # Invalid project ID / non-project ID / invalid cursor.
    with pytest.raises(DomainError) as missing:
        lead.handoff("no-such-project")
    assert missing.value.code == "not_found"
    with pytest.raises(DomainError) as wrong_kind:
        lead.handoff("done-1")
    assert wrong_kind.value.code == "not_found"
    with pytest.raises(DomainError) as bad_cursor:
        lead.handoff("empty", since=-1)
    assert bad_cursor.value.code == "invalid"

    # MCP validation rejects conflicting id/project, extra args, and expected_version=0 on note/claim.
    for tool_name, arguments in (
        ("daymark_view", {"view": "handoff", "id": "empty", "project": "other"}),
        ("daymark_view", {"view": "handoff", "days": 3}),
        ("daymark_act", {"action": "note", "id": "done-1", "text": "x", "expected_version": 0}),
        ("daymark_act", {"action": "claim", "id": "done-1", "expected_version": 0}),
    ):
        res = handle(lead, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}})["result"]
        assert res["isError"] and res["structuredContent"]["error"]["code"] == "invalid"

    # CLI handoff never creates a missing database.
    missing_db = tmp_path / "does-not-exist.sqlite3"
    assert main(["--db", str(missing_db), "handoff"]) == 6
    assert not missing_db.exists()


def test_tail_event_scan_captures_latest_priority_steer_and_pickup_across_old_history(store, monkeypatch):
    from daymark import handoff as handoff_mod

    lead = actor_tasks(store, "pat")
    worker = actor_tasks(store, "worker-a")
    register_team(lead)
    lead.project("Active Ops", id="ops", assignee="pat")

    # Old history before the tail window.
    lead.add("Old acked", id="old-acked", project="ops", delegate="worker-a", priority=2, note="Old rule.")
    worker.note("old-acked", "Old ack.", op="old-ack")
    lead.add("Old unacked", id="old-unacked", project="ops", delegate="worker-a", priority=2, note="Unpicked old.")
    lead.add("Recent target", id="recent", project="ops", delegate="worker-a", note="Initial scope.")
    worker.note("recent", "Initial pickup.", op="recent-ack-1")
    for idx in range(5):
        worker.add(f"Filler {idx}", id=f"fill-{idx}", project="ops", move="agent")

    # Priority-only steer at the tail of a workspace whose head >> EVENT_SCAN_LIMIT.
    lead.edit("recent", priority=1, op="tail-prio-steer")
    monkeypatch.setattr(handoff_mod, "EVENT_SCAN_LIMIT", 4)

    app = create_app(store, {"worker-tok": {"workspace": "studio", "principal": "worker-a"}})
    with (
        TestClient(app) as http,
        Client("http://testserver", "worker-tok", transport=http._transport, read_only=True) as client,
    ):
        for reader in (worker, Tasks(client, "studio")):
            view = reader.handoff("ops")
            assert view["history_truncated"] is True
            assert "recent" in view["action_required"]
            recent = _by_id(view)["recent"]
            assert recent["steering"]["priority_change"] == {"from": 0, "to": 1}
            assert recent["steering"]["operation_id"] == "tail-prio-steer"
            assert recent["pickup"]["changed_after_ack"] is True
            assert recent["pickup"]["ack_state"] == "changed_after_ack"
            assert recent["pickup"]["event_history_missing"] is True

            old_acked = _by_id(view)["old-acked"]
            assert old_acked["pickup"]["event_history_missing"] is True
            assert old_acked["pickup"]["picked_up"] is True

            old_unacked = _by_id(view)["old-unacked"]
            assert old_unacked["pickup"]["event_history_missing"] is True
            assert old_unacked["pickup"]["picked_up"] is False
            assert old_unacked["pickup"]["seen"] is None

        # Receiver picks up the tail priority-only steer -> visible immediately inside tail window.
        worker.claim("recent", expected_version=3, op="tail-claim")
        worker.note("recent", "Picked up P1 priority bump.", expected_version=4, op="tail-pickup")

        for reader in (worker, Tasks(client, "studio")):
            after = reader.handoff("ops")
            assert after["history_truncated"] is True
            assert "recent" not in after["action_required"]
            assert "recent" in after["in_progress"]
            recent_after = _by_id(after)["recent"]
            assert recent_after["pickup"]["picked_up"] is True
            assert recent_after["pickup"]["changed_after_ack"] is False
            assert recent_after["pickup"]["latest_receiver_event"]["operation_id"] == "tail-pickup"
            assert recent_after["pickup"]["event_history_missing"] is True


def test_handoff_read_only_performs_zero_writes_on_locked_database_and_http(tmp_path, capsys):
    import os
    import sqlite3

    db = tmp_path / "readonly.sqlite3"
    with closing(Store(db)) as store:
        lead = actor_tasks(store, "pat")
        register_team(lead)
        lead.project("Locked", id="locked", assignee="pat")
        lead.add("Check audit", id="aud", project="locked", delegate="worker-a", priority=1, note="Inspect logs.")
        store.db.execute("PRAGMA journal_mode=DELETE").fetchall()

    before_bytes = db.read_bytes()
    os.chmod(db, 0o444)
    os.chmod(tmp_path, 0o555)
    try:
        code = main(["--db", str(db), "--workspace", "studio", "--as", "worker-a", "handoff", "locked", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["action_required"] == ["aud"]
        assert db.read_bytes() == before_bytes
        assert not (tmp_path / "readonly.sqlite3-wal").exists()
        assert not (tmp_path / "readonly.sqlite3-shm").exists()

        with closing(Store(db, read_only=True, require_existing=True)) as ro_store:
            ro_view = actor_tasks(ro_store, "worker-a").handoff("locked")
            assert ro_view["action_required"] == ["aud"]
            # Sanity check: SQLite really refuses writes on this connection.
            with pytest.raises(sqlite3.OperationalError):
                ro_store.db.execute("CREATE TABLE should_fail(x INT)")
    finally:
        os.chmod(tmp_path, 0o755)
        os.chmod(db, 0o644)
