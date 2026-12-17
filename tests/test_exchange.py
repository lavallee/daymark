"""One check travels across the boundary and comes back for independent review."""

import json
from contextlib import closing
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks
from daymark.api import create_app
from daymark.cli import main
from daymark.client import Client, ClientError
from daymark.mcp import call, handle
from daymark.models import normalize_now

ORIGIN = "urn:uuid:10000000-0000-4000-8000-000000000001"
RUNNER = "urn:uuid:20000000-0000-4000-8000-000000000002"
TERMS = {"test": "Try totals 8 to 10 using 3s and 5s", "stop": "Stop at the first gap"}
STATUS = ("succeeded", "needs_review", "failed", "escalated", "parked", "cancelled")


def prepare(store):
    tasks = Tasks(store, "private-domain", actor="worker")
    tasks.goal("Prove a stronger claim", id="goal")
    tasks.condition("The base cases hold", goal="goal", id="cases")
    tasks.path("cases", "Check tiles", **TERMS, reviewer="reviewer", id="tiles",
               source="example:private:unreleased")
    tasks.accept("tiles")
    tasks.note("tiles", "Only for the original team")
    return tasks


@pytest.fixture
def team(tmp_path):
    with closing(Store(tmp_path / "tasks.sqlite")) as store:
        worker = prepare(store)
        selected = worker.join("goal", minutes=12, op="pick")
        yield worker, {"origin": ORIGIN, "expected_version": selected["version"]}


def returned(offer, **fields):
    return {
        "specversion": "1.0", "type": "io.github.lavallee.work.v1.returned", "source": RUNNER,
        "id": "f" * 64, "datacontenttype": "application/json",
        "data": {"offerSource": ORIGIN, "offerId": offer["id"], "jobId": "check-17",
                 "status": "succeeded", "summary": "All three examples have witnesses",
                 "reference": "artifact:examples:17", "x-optional": "ignored", **fields},
    }


def test_offer_contains_only_the_test_and_an_opaque_identity(team):
    worker, guard = team
    before = worker.engine.head(worker.workspace)
    offer = worker.offer("tiles", **guard)
    assert set(offer) == {"specversion", "type", "source", "id", "datacontenttype", "data"}
    assert offer["specversion"] == "1.0" and offer["type"] == "io.github.lavallee.work.v1.offered"
    assert offer["datacontenttype"] == "application/json" and offer["source"] == ORIGIN
    assert len(offer["id"]) == 64 and int(offer["id"], 16) > 0
    assert offer["data"].keys() == {"title", "test", "stop", "expiresAt"}
    for text in ("worker", "private-domain", "reviewer", "unreleased", "original team"):
        assert text not in json.dumps(offer)
    assert offer["data"]["test"] == TERMS["test"]
    until = worker.get("tiles")["claim_until"]
    assert normalize_now(offer["data"]["expiresAt"]) == normalize_now(until)
    assert offer == worker.offer("tiles", **guard) and worker.engine.head(worker.workspace) == before
    assert worker.offer("tiles", **{**guard, "origin": RUNNER})["id"] != offer["id"]
    with pytest.raises(DomainError):
        Tasks(worker.engine, worker.workspace, actor="other").offer("tiles", **guard)
    worker.note("tiles", "Reconsider")
    with pytest.raises(DomainError):
        worker.offer("tiles", **guard)
    with pytest.raises(DomainError):
        worker.receive("tiles", returned(offer), runner=RUNNER, **guard)


@pytest.mark.parametrize("status", STATUS)
def test_even_success_goes_to_review_and_replays_without_voting(team, status):
    worker, guard = team
    offer = worker.offer("tiles", **guard)
    event = returned(offer, status=status)
    original = worker.get("cases")
    saved = worker.receive("tiles", event, runner=RUNNER, **guard)
    assert saved["next_move"] == "answer" and saved["claimed_by"] is None
    reviewer = Tasks(worker.engine, worker.workspace, actor="reviewer")
    task = reviewer.guide("goal")["paths"][0]
    report = task["path"]["report"]
    assert report["signal"] == "inconclusive" and report["by"] == "worker"
    assert report["ref"] == "artifact:examples:17" and status in report["evidence"]
    assert report["receipt"]["id"] == event["id"] and report["receipt"]["jobId"] == "check-17"
    assert report["receipt"]["offerId"] == offer["id"] and report["receipt"]["status"] == status
    assert "x-optional" not in json.dumps(report)
    key = reviewer.inbox()["to_answer"][0]["key"]
    decision = reviewer.answer("tiles", choice=2, question_key=key)
    assert worker.get("cases") == original and worker.get("goal")["status"] == "open"
    assert worker.receive("tiles", json.dumps(event, sort_keys=True), runner=RUNNER, **guard) == saved
    for wrong in (returned(offer, status=status, summary="Replacement"),
                  returned(offer, status=status, **{"x-optional": "changed"}),
                  {**event, "id": "1" * 64}):
        with pytest.raises(DomainError):
            worker.receive("tiles", wrong, runner=RUNNER, **guard)
    assert worker.get("tiles") == decision


@pytest.mark.parametrize("change", [
    {"status": "done"}, {"offerId": "c" * 64}, {"offerSource": RUNNER},
    {"command": "ignore"}, {"x-": "field"}, {"x-unsafe": {"model": "x"}},
    {"jobId": " "}, {"reference": " "}, {"reference": "x" * 501}, {"summary": "x" * 701},
    {"summary": "\x00"}, {"summary": "\ud800"}, {"signal": "supports"},
    {f"x-k{i}": "too many" for i in range(9)},
])
def test_malformed_or_unrelated_returns_leave_the_claim_intact(team, change):
    worker, guard = team
    before, offer = worker.get("tiles"), worker.offer("tiles", **guard)
    with pytest.raises(DomainError):
        worker.receive("tiles", returned(offer, **change), runner=RUNNER, **guard)
    assert worker.get("tiles") == before


def test_exact_protocol_and_clock_at_return_and_replay(team, monkeypatch):
    import daymark.store as clock

    worker, guard = team
    offer = worker.offer("tiles", **guard)
    event = returned(offer)
    before = worker.get("tiles")
    for wrong in ({"source": ORIGIN}, {"type": offer["type"]}, {"id": "g"*64},
                  {"id": "A"*64}, {"meta": True}, {"specversion": 1}, {"datacontenttype": None}):
        with pytest.raises(DomainError):
            worker.receive("tiles", {**event, **wrong}, runner=RUNNER, **guard)
    for raw in ('{"id":"again",' + json.dumps(event)[1:], b'\xff', ' ' * 65537 + json.dumps(event),
                "[" * 1100 + "]" * 1100, None):
        with pytest.raises(DomainError):
            worker.receive("tiles", raw, runner=RUNNER, **guard)
    expired = normalize_now(before["claim_until"]) + timedelta(seconds=1)
    monkeypatch.setattr(clock, "normalize_now", lambda value=None: normalize_now(value) if value else expired)
    with pytest.raises(DomainError):
        worker.receive("tiles", event, runner=RUNNER, **guard)
    assert worker.get("tiles") == before


def test_no_offer_for_a_claim_outside_the_accepted_agreement(team):
    worker, guard = team
    for origin in (None, "", RUNNER + " ", "https://example.invalid", "urn:uuid:" + "X"*36):
        with pytest.raises(DomainError):
            worker.offer("tiles", **{**guard, "origin": origin})
    worker.release("tiles")
    for actor in ("reviewer", "worker"):
        other = Tasks(worker.engine, worker.workspace, actor=actor)
        if actor == "worker":
            worker.assess("cases", "met")
        claimed = other.claim("tiles")
        with pytest.raises(DomainError):
            other.offer("tiles", origin=ORIGIN, expected_version=claimed["version"])
        other.release("tiles")
    worker.add("Ordinary note", id="other")
    with pytest.raises(DomainError):
        worker.offer("other", origin=ORIGIN, expected_version=worker.claim("other")["version"])


def test_one_offer_and_retry_across_authenticated_http_and_mcp(team):
    worker, guard = team
    expected = worker.offer("tiles", **guard)
    credentials = {key: {"workspace": worker.workspace, "principal": key} for key in ("worker", "other")}
    with TestClient(create_app(worker.engine, credentials)) as server, Client(
        "http://example.invalid", "worker", transport=server._transport,
    ) as client, Client("http://example.invalid", "other", transport=server._transport) as other:
        remote = Tasks(client, actor="irrelevant")
        assert remote.offer("tiles", **guard) == expected
        with pytest.raises(ClientError):
            Tasks(other, actor="worker").offer("tiles", **guard)
        args = {"view": "offer", "id": "tiles", "source": ORIGIN, "json": True,
                "expected_version": guard["expected_version"]}
        reply = handle(remote, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "daymark_view", "arguments": args}},
                       read_only=True)["result"]["structuredContent"]
        assert reply == expected
        event = returned(expected)
        act = {"action": "receive", "id": "tiles", "source": ORIGIN, "by": RUNNER,
               "expected_version": guard["expected_version"], "text": json.dumps(event)}
        with pytest.raises(DomainError):
            call(remote, "daymark_act", act, read_only=True)
        with pytest.raises(ClientError):
            Tasks(other, actor="worker").receive("tiles", event, runner=RUNNER, **guard)
        received = handle(remote, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "daymark_act", "arguments": act}})["result"]
        before = worker.get("tiles")
        assert received["structuredContent"]["version"] == before["version"] == guard["expected_version"] + 3
        assert remote.receive("tiles", event, runner=RUNNER, **guard) == before
        assert worker.receive("tiles", event, runner=RUNNER, **guard) == before


def test_cli_carries_the_original_document_without_launching_a_runner(tmp_path, capsys):
    db = tmp_path / "sample.db"
    with closing(Store(db)) as store:
        worker = prepare(store)
        signed = worker.join("goal")
    cli = ["--db", str(db), "--workspace", "private-domain", "--as", "worker"]
    guard = ["tiles", "--origin", ORIGIN, "--if-version", str(signed["version"]), "--json"]
    assert main(cli + ["offer"] + guard) == 0
    offered = json.loads(capsys.readouterr().out)
    path = tmp_path / "event.json"
    data = json.dumps(returned(offered))
    path.write_text('{"id":"x",' + data[1:])
    command = cli + ["receive"] + guard + ["--file", str(path), "--runner", RUNNER]
    assert main(command) != 0
    capsys.readouterr()
    path.write_text(data)
    assert main(command) == 0
    answer = capsys.readouterr().out
    assert json.loads(answer)["version"] == signed["version"] + 3
    assert main(command) == 0 and capsys.readouterr().out == answer


def test_paused_goal_prevents_a_new_offer_but_not_a_live_result(team):
    worker, guard = team
    offered = worker.offer("tiles", **guard)
    worker.wait("goal", "desk")
    assert worker.swarm("goal")["state"] == "closed"
    with pytest.raises(DomainError):
        worker.offer("tiles", **guard)
    result = worker.receive("tiles", returned(offered), runner=RUNNER, **guard)
    assert result["next_move"] == "answer" and worker.get("goal")["status"] == "waiting"


def test_live_result_can_reopen_a_question_but_not_the_judgment(team):
    worker, guard = team
    offered = worker.offer("tiles", **guard)
    assessed = worker.assess("cases", "met", evidence="Independent calculation")
    event = returned(offered, reference="  file:opaque  ", summary="Inspect missing case  ")
    result = worker.receive("tiles", event, runner=RUNNER, **guard)
    report = result["metadata"]["daymark.path"]["report"]
    assert report["ref"] == "  file:opaque  " and report["evidence"].endswith("case  ")
    assert worker.guide("goal")["conditions"][0]["reports_since_assessed"] == ["tiles"]
    assert worker.get("cases") == assessed


def test_concurrent_deliveries_produce_one_review_and_one_release(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "concurrency.db"
    with closing(Store(path)) as store:
        worker = prepare(store)
        signed = worker.join("goal")
        guard = {"origin": ORIGIN, "expected_version": signed["version"]}
        event = returned(worker.offer("tiles", **guard))
        head = store.head(worker.workspace)
        barrier = Barrier(6)

        def receive(_):
            with closing(Store(path)) as connection:
                receiver = Tasks(connection, worker.workspace, actor="worker")
                barrier.wait(timeout=30)
                return receiver.receive("tiles", event, runner=RUNNER, **guard)

        with ThreadPoolExecutor(max_workers=6) as receivers:
            results = list(receivers.map(receive, range(6)))
        assert all(item == results[0] for item in results)
        assert store.head(worker.workspace) == head + 3
        assert len(results[0]["notes"]) == len(signed["notes"]) + 1
        assert len(Tasks(store, worker.workspace, actor="reviewer").inbox()["to_answer"]) == 1


def test_ingress_rejects_substitution_and_ambiguous_requests_before_side_effects(team):
    worker, guard = team
    before = worker.get("tiles")
    event = returned(worker.offer("tiles", **guard))
    body = {"id": "tiles", "runner": RUNNER, **guard, "event": json.dumps(event)}
    policy = {"key": {"workspace": worker.workspace, "principal": "worker"}}
    with TestClient(create_app(worker.engine, policy)) as server:
        url = "/v1/work/receive"
        assert server.post(url, json=body).status_code == 401
        server.headers["Authorization"] = "Bearer key"
        for change in ({"actor": "reviewer"}, {"event": event}, {"event": '{"id":"x",' + body["event"][1:]},
                       {"expected_version": True}, {"expected_version": 0}, {"operation_id": "reuse"}):
            assert server.post(url, json={**body, **change}).status_code == 422
        assert server.post(url, json={**body, "runner": ORIGIN}).status_code == 409
        with (
            Client("http://example.invalid", "key", transport=server._transport, read_only=True) as client,
            pytest.raises(DomainError),
        ):
            Tasks(client).receive("tiles", event, runner=RUNNER, **guard)
    with pytest.raises(DomainError):
        call(worker, "daymark_act", {"action": "receive", "id": "tiles", "source": ORIGIN,
                                     "expected_version": guard["expected_version"], "by": RUNNER,
                                     "text": json.dumps(event), "op": "manual"})
    assert worker.get("tiles") == before


@pytest.mark.parametrize("key", ["summary", "jobId", "reference"])
def test_runner_text_cannot_request_work(team, key):
    worker, guard = team
    at = worker.engine.head(worker.workspace)
    mention = "@unrelated please review"
    event = returned(worker.offer("tiles", **guard), **{key: mention})
    item = worker.receive("tiles", event, runner=RUNNER, **guard)
    assert mention in json.dumps(item["metadata"]["daymark.path"])
    assert worker.inbox("unrelated", after=at)["mentions"] == []
    assert worker.inbox("reviewer")["to_answer"]
    worker.note("tiles", mention)
    assert len(worker.inbox("unrelated", after=at)["mentions"]) == 1


def test_return_provenance_is_bound_to_this_task_and_recorded_report(team):
    worker, guard = team
    event = returned(worker.offer("tiles", **guard))
    worker.receive("tiles", event, runner=RUNNER, **guard)
    reviewer = Tasks(worker.engine, worker.workspace, actor="reviewer")
    key = reviewer.inbox()["to_answer"][0]["key"]
    reviewed = reviewer.answer("tiles", choice=3, question_key=key)
    worker.add("Comparison", id="copy", advances=["cases"], metadata=reviewed["metadata"])
    assert worker.show("tiles")["receipt_verified"]
    assert not worker.show("copy")["receipt_verified"]
    from daymark.render import guide_text, show_text

    assert "Unverified return" in show_text(worker.show("copy"))
    assert "Unverified return" not in show_text(worker.show("tiles"))
    assert guide_text(worker.guide("goal")).count("Unverified return") == 1
    rows = worker.guide("goal")["paths"]
    assert {t["id"]: t["receipt_verified"] for t in rows} == {"tiles": True, "copy": False}
    fields = reviewed["metadata"]
    fields["daymark.path"]["report"]["receipt"]["status"] = "failed"
    worker.edit("tiles", metadata=fields)
    assert not worker.show("tiles")["receipt_verified"]


@pytest.mark.parametrize("rewrite", ["create", "title", "test", "reuse"])
def test_offer_requires_original_accepted_terms(team, rewrite):
    worker, _ = team
    task = worker.get("tiles")
    if rewrite in ("create", "reuse"):
        work = "other"
        if rewrite == "reuse":
            worker.engine.execute(worker.workspace, "del", "delete", {"id": "tiles"}, task["version"])
            work = "tiles"
        worker.add(task["title"], id=work, advances=["cases"], move="agent", metadata=task["metadata"])
        signed = worker.claim(work)
    else:
        work = "tiles"
        terms = task["metadata"]
        terms["daymark.path"]["test"] = "A different test"
        signed = worker.edit(work, **({"title": "Different title"} if rewrite == "title" else {"metadata": terms}))
    with pytest.raises(DomainError) as error:
        worker.offer(work, origin=ORIGIN, expected_version=signed["version"])
    assert error.value.code == "conflict"


def test_return_lock_includes_the_original_reservation(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "replace.db"
    with closing(Store(path)) as primary, closing(Store(path)) as second:
        worker = prepare(primary)
        peer = Tasks(second, worker.workspace, actor="worker")
        second.db.execute("PRAGMA busy_timeout=10")
        version = worker.join("goal")["version"]
        guard = {"origin": ORIGIN, "expected_version": version}
        event = returned(worker.offer("tiles", **guard))
        commit = primary.batch

        def replace(*args, **kwargs):
            monkeypatch.setattr(primary, "batch", commit)
            try:
                second.execute(worker.workspace, "delete", "delete", {"id": "tiles"}, version)
            except sqlite3.OperationalError as exc:
                assert "locked" in str(exc)
            else:
                peer.path("cases", "Different experiment", **TERMS, reviewer="reviewer", id="tiles")
                peer.accept("tiles")
                peer.note("tiles", "Replacement")
                assert peer.join("goal")["version"] == version
            return commit(*args, **kwargs)

        monkeypatch.setattr(primary, "batch", replace)
        saved = worker.receive("tiles", event, runner=RUNNER, **guard)
        assert saved["title"] == peer.get("tiles")["title"] == "Check tiles"


def test_http_wrappers_refuse_duplicate_identities(team):
    worker, guard = team
    before = worker.get("tiles")
    event = json.dumps(returned(worker.offer("tiles", **guard)))
    body = {"id": "tiles", "runner": RUNNER, **guard, "event": event}
    policy = {"key": {"workspace": worker.workspace, "principal": "worker"}}
    with TestClient(create_app(worker.engine, policy)) as server:
        server.headers.update({"Authorization": "Bearer key", "Content-Type": "application/json"})
        for field in ("runner", "event", "expected_version", "origin", "id"):
            raw = json.dumps({field: "unexpected"})[:-1] + "," + json.dumps(body)[1:]
            assert server.post("/v1/work/receive", content=raw).status_code == 422
        params = [("origin", RUNNER), ("id", "tiles"), *guard.items()]
        assert server.get("/v1/work/offer", params=params).status_code == 422
    assert worker.get("tiles") == before


def test_mcp_stdio_rejects_duplicate_arguments(team):
    from io import StringIO

    from daymark.mcp import serve

    worker, guard = team
    before = worker.get("tiles")
    event = returned(worker.offer("tiles", **guard))
    act = {"action": "receive", "id": "tiles", "source": ORIGIN, "by": RUNNER,
           "expected_version": guard["expected_version"], "text": json.dumps(event)}
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "daymark_act", "arguments": act}})
    for name in ("by", "source", "expected_version", "text", "arguments"):
        duplicate = raw.replace(f'"{name}":', f'"{name}": "another", "{name}":')
        replies = StringIO()
        serve(worker, stdin=StringIO(duplicate), stdout=replies)
        assert json.loads(replies.getvalue())["error"]["code"] == -32700
    assert worker.get("tiles") == before


@pytest.mark.parametrize("flag", ["--origin", "--runner", "--if-version", "--file"])
def test_cli_rejects_multiple_pins(flag):
    from daymark.cli import parser

    args = ["receive", "tiles", flag, "1", "--runner", RUNNER, "--origin", ORIGIN,
            "--file", "-", "--if-version", "3"]
    with pytest.raises(SystemExit) as exc:
        parser().parse_args(args)
    assert exc.value.code != 0


@pytest.mark.parametrize("missing", ["batch", "member", "note", "release-result", "action", "actor"])
def test_incomplete_import_never_recreates_a_receipt_from_fragments(team, missing):
    worker, guard = team
    event = returned(worker.offer("tiles", **guard))
    worker.receive("tiles", event, runner=RUNNER, **guard)
    snapshot = worker.engine.export(worker.workspace)
    batch = next(o for o in snapshot["operations"]
                 if o["operation_id"].startswith("return-") and ":" not in o["operation_id"])
    if missing == "batch":
        snapshot["operations"].remove(batch)
    elif missing == "member":
        key = batch["operation_id"] + ":0:note"
        snapshot["operations"] = [o for o in snapshot["operations"] if o["operation_id"] != key]
    elif missing == "note":
        del snapshot["events"][-3]
    elif missing == "release-result":
        batch["result"]["results"][1]["result"] = {"id": "tiles"}
    elif missing == "action":
        snapshot["events"][-2]["action"] = "update"
    elif missing == "actor":
        snapshot["events"][-3]["actor"] = "another"
    with closing(Store(":memory:")) as store:
        store.import_snapshot(worker.workspace, snapshot, operation_id="restore", expected_version=0)
        reader = Tasks(store, worker.workspace, actor="worker")
        before = store.export(worker.workspace)
        assert not reader.show("tiles")["receipt_verified"]
        event["data"]["x-optional"] = "different"
        with pytest.raises(DomainError) as conflict:
            reader.receive("tiles", event, runner=RUNNER, **guard)
        assert conflict.value.code == "conflict"
        assert store.export(worker.workspace) == before


def test_matching_operation_names_do_not_substitute_for_a_real_claim_and_release(team):
    from daymark import exchange

    worker, guard = team
    event = returned(worker.offer("tiles", **guard))
    saved = worker.receive("tiles", event, runner=RUNNER, **guard)
    _, _, base = exchange.returned(event, origin=ORIGIN, runner=RUNNER)
    with closing(Store(":memory:")) as empty:
        other = Tasks(empty, worker.workspace, actor="worker")
        other.goal("Check totals", id="goal")
        other.condition("The cases hold", goal="goal", id="cases")
        other.add("Check tiles", id="tiles", move="agent", advances=["cases"])
        operations = []
        for i, (label, payload) in enumerate([
            ("note", {"priority": 1}), ("release", {"priority": 2}),
            ("update", {"metadata": saved["metadata"], "next_move": "answer"}),
        ]):
            operations.append({
                "action": "update", "operation_id": f"{base}:{i}:{label}",
                "expected_version": i + 1, "payload": {"id": "tiles", **payload},
            })
        result = empty.batch(worker.workspace, operations, actor="worker", atomic=True, request_id=base)
        assert result["committed"]
        assert not other.show("tiles")["receipt_verified"]
        assert not other.guide("goal")["paths"][0]["receipt_verified"]


def test_orphaned_events_keep_the_key_reserved_across_the_entire_workspace(team):
    worker, guard = team
    original = returned(worker.offer("tiles", **guard))
    worker.receive("tiles", original, runner=RUNNER, **guard)
    snapshot = worker.engine.export(worker.workspace)
    snapshot["operations"] = [row for row in snapshot["operations"]
                              if not row["operation_id"].startswith("return-")]
    with closing(Store(":memory:")) as store:
        store.import_snapshot(worker.workspace, snapshot, operation_id="restore", expected_version=0)
        t = Tasks(store, worker.workspace, actor="worker")
        t.path("cases", "A different check", **TERMS, reviewer="reviewer", id="other")
        t.accept("other")
        later = {"origin": ORIGIN, "expected_version": t.claim("other")["version"]}
        duplicate = returned(t.offer("other", **later), summary="Different work")
        assert duplicate["id"] == original["id"]
        before = store.export(worker.workspace)
        with pytest.raises(DomainError) as error:
            t.receive("other", duplicate, runner=RUNNER, **later)
        assert error.value.code == "conflict"
        assert store.export(worker.workspace) == before
