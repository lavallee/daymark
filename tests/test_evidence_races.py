"""Evidence, pinned conditions and bank reviews retain concurrent edits and replay exactly."""

from contextlib import closing
from uuid import NAMESPACE_URL, uuid5

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks
from daymark.api import create_app

NOW = "2030-02-10T15:20:00.123456+00:00"
LATER = "2030-03-20T10:00:00+00:00"


@pytest.fixture
def team():
    with closing(Store(":memory:")) as store:
        tasks = Tasks(store, actor="worker", timezone="UTC", now=NOW)
        tasks.goal("Check the samples", id="g")
        tasks.condition("Labels match", goal="g", id="c")
        tasks.add("Compare the colours", id="idle")
        tasks.bank("idle", about=["c"])
        yield tasks, Tasks(store, actor="reviewer", timezone="UTC", now=LATER)


def after_read(monkeypatch, tasks, target, write):
    """Let the other actor commit just after a read, before the first writer acts."""
    get = tasks.engine.get

    def read(workspace, id):
        record = get(workspace, id)
        if id == target:
            monkeypatch.setattr(tasks.engine, "get", get)
            write(record)
        return record

    monkeypatch.setattr(tasks.engine, "get", read)


def conflict(verb, *args, **kwargs):
    with pytest.raises(DomainError) as error:
        verb(*args, **kwargs)
    assert error.value.code == "conflict"


@pytest.mark.parametrize("verb", ["assess", "assess-note", "pin", "clear", "keep-note"])
@pytest.mark.parametrize("guarded", [False, True])
def test_concurrent_edit_is_kept_or_the_reviewed_version_is_refused(team, monkeypatch, verb, guarded):
    tasks, peer = team
    if verb == "clear":
        tasks.set_bottleneck("g", "c")
    target = "c" if verb.startswith("assess") else ("idle" if verb == "keep-note" else "g")
    initial = tasks.get(target)

    def write(record):
        if target == "idle":
            peer.bank_keep(target, recheck_after="2031-01-01")
        else:
            peer.edit(target, metadata={**record["metadata"], "sample.review": "confirmed"})

    def act(**options):
        if target == "idle":
            return tasks.bank_keep(target, note="Keep for later", **options)
        if target == "g":
            return tasks.set_bottleneck(target, "c" if verb == "pin" else None, **options)
        note = "Sample checked" if verb == "assess-note" else None
        return tasks.assess(target, "partly_met", evidence=note, evidence_refs=["sample:1"], **options)

    after_read(monkeypatch, tasks, target, write)
    if guarded:
        conflict(act, expected_version=initial["version"])
    else:
        act()
    result = tasks.get(target)
    assert len(result["notes"]) == int(not guarded and verb.endswith("-note"))
    if target == "idle":
        assert result["bank"]["recheck_after"]["date"] == "2031-01-01"
    else:
        assert result["metadata"].pop("sample.review") == "confirmed"
        if guarded:
            assert result["metadata"] == initial["metadata"]
            assert result["condition"] == initial["condition"]
        elif target == "c":
            assert result["metadata"]["daymark.evidence_refs"] == ["sample:1"]
            assert result["condition"] == "partly_met"
        elif verb == "pin":
            assert result["metadata"]["daymark.bottleneck"]["condition_id"] == "c"
        else:
            assert "daymark.bottleneck" not in result["metadata"]


def test_keep_cannot_append_its_note_to_a_task_that_has_left_the_bank(team, monkeypatch):
    tasks, peer = team
    after_read(monkeypatch, tasks, "idle", lambda _: peer.resume("idle"))
    conflict(tasks.bank_keep, "idle", note="No action due", op="review")
    assert tasks.get("idle")["status"] == "open"
    assert tasks.get("idle")["notes"] == []


@pytest.mark.parametrize("note", [None, "Reviewed"])
def test_keep_replays_0_14_1_receipts_after_changes(team, note):
    tasks, peer = team
    # The old client sent checked_at with +00:00, but the stored result has Z.
    before = tasks.get("idle")
    version = before["version"]
    steps = []
    if note:
        steps.append({
            "action": "note", "expected_version": version,
            "operation_id": str(uuid5(NAMESPACE_URL, "daymark:note:keep")),
            "payload": {"id": "idle", "author": tasks.actor, "text": note},
        })
    steps.append({
        "action": "update", "expected_version": version + len(steps), "operation_id": "keep",
        "payload": {"id": "idle", "bank": {**before["bank"], "checked_at": NOW}},
    })
    batch = tasks.engine.batch("default", steps, atomic=True, actor=tasks.actor)
    assert batch["committed"]
    first = batch["results"][-1]["result"]
    peer.assess("c", "met")
    peer.resume("idle")
    tasks._now = LATER
    head = tasks.engine.head("default")
    assert tasks.bank_keep("idle", op="keep", note=note, expected_version=version) == first
    conflict(tasks.bank_keep, "idle", op="keep", note="Changed")
    conflict(tasks.bank_keep, "idle", op="keep", note=note, recheck_after="2032-02-02")
    if note:
        conflict(tasks.bank_keep, "idle", op="keep")
        # The old client ignored this argument on a noted keep.
        assert tasks.bank_keep("idle", op="keep", note=note, review_token="0" * 32) == first
    assert tasks.engine.head("default") == head


def test_pin_and_clear_replay_without_reapplying_to_a_new_revision(team):
    tasks, peer = team
    first = tasks.set_bottleneck("g", "c", reason="Reference missing", op="pin", expected_version=1)
    peer.edit("g", metadata={**first["metadata"], "sample.review": True})
    cleared = tasks.set_bottleneck("g", None, op="clear", expected_version=3)
    assert cleared["metadata"] == {"sample.review": True}
    peer.cancel("c")
    peer.edit("g", metadata={"sample.review": False})
    head = tasks.engine.head("default")
    assert tasks.set_bottleneck("g", "c", reason="Reference missing", op="pin") == first
    assert tasks.set_bottleneck("g", None, op="clear") == cleared
    conflict(tasks.set_bottleneck, "g", "c", reason="Different", op="pin")
    conflict(tasks.set_bottleneck, "g", None, op="pin")
    conflict(tasks.set_bottleneck, "g", "c", reason="Reference missing", op="pin", expected_version=3)
    assert tasks.engine.head("default") == head


@pytest.mark.parametrize("invalid", [True, 0, "1"])
def test_version_checks_precede_atomic_evidence_updates(team, invalid):
    tasks, _ = team
    head = tasks.engine.head("default")
    for call in (
        lambda: tasks.assess("c", "met", evidence="Checked", expected_version=invalid),
        lambda: tasks.set_bottleneck("g", "c", expected_version=invalid),
    ):
        with pytest.raises(DomainError) as error:
            call()
        assert error.value.code == "invalid"
    assert tasks.engine.head("default") == head


def test_review_replay_over_http(team):
    tasks, peer = team
    app = create_app(tasks.engine, {"token": {"workspace": "default", "principal": tasks.actor}})
    with TestClient(app) as http, Client("http://testserver", "token", transport=http._transport) as client:
        remote = Tasks(client, timezone="UTC", now=NOW)
        review = {"op": "keep", "note": "Keep for later", "recheck_after": "tomorrow"}
        assessment = {"op": "check", "evidence": "One sample", "evidence_refs": ["sample:1"]}
        kept = remote.bank_keep("idle", **review)
        assessed = remote.assess("c", "partly_met", **assessment)
        peer.resume("idle")
        peer.assess("c", "met")
        remote._now = LATER
        assert remote.bank_keep("idle", **review) == kept
        assert remote.assess("c", "partly_met", **assessment) == assessed
        assert tasks.get("c")["condition"] == "met"


def test_keep_retry_uses_the_original_date_across_a_clock_change(team):
    tasks, _ = team
    tasks.timezone = "America/New_York"
    tasks._now = "2030-03-08T15:00:00+00:00"
    request = {"recheck_after": "tomorrow 02:30", "op": "keep"}
    first = tasks.bank_keep("idle", **request)
    tasks._now = "2030-03-09T15:00:00+00:00"
    assert tasks.bank_keep("idle", **request) == first
    with pytest.raises(DomainError):  # Tomorrow's new 02:30 does not exist.
        tasks.bank_keep("idle", recheck_after="tomorrow 02:30")


@pytest.mark.parametrize("method", ["bank_keep", "bank"])
def test_reviewed_bank_note_checks_the_token_in_the_same_transaction(team, method):
    tasks, peer = team
    write = getattr(tasks, method)
    request = {"review_token": tasks.show("idle")["review_token"], "op": "review", "note": "Keep"}
    peer.edit("idle", title="A different sample")
    conflict(write, "idle", **request)
    assert tasks.get("idle")["notes"] == []
    request["review_token"] = tasks.show("idle")["review_token"]
    first = write("idle", **request)
    assert first["notes"][-1]["text"] == "Keep"
    peer.resume("idle")
    assert write("idle", **request) == first
    conflict(write, "idle", **{**request, "note": None})
    conflict(write, "idle", **{**request, "review_token": None})


@pytest.mark.parametrize("evidence", [None, "One sample"])
def test_a_version_that_arrives_after_the_read_cannot_overwrite_the_intervening_edit(
    team, monkeypatch, evidence
):
    tasks, peer = team
    after_read(monkeypatch, tasks, "c", lambda _: peer.edit("c", metadata={"sample.review": True}))
    conflict(tasks.assess, "c", "met", expected_version=2, evidence=evidence, evidence_refs=["sample:1"])
    stored = tasks.get("c")
    assert stored["metadata"] == {"sample.review": True}
    assert stored["condition"] == "unknown" and not stored["notes"]


def test_assess_replays_a_0_14_1_two_step_assessment(team):
    tasks, peer = team
    batch = tasks.engine.batch("default", [
        {"operation_id": "old", "action": "update", "expected_version": 1,
         "payload": {"id": "c", "condition": "met", "metadata": {"daymark.evidence_refs": ["sample:1"]}}},
        {"operation_id": "old:evidence", "action": "note", "expected_version": 2,
         "payload": {"id": "c", "text": "Checked", "author": tasks.actor}}
    ], atomic=True, actor=tasks.actor)
    assert batch["committed"]
    peer.assess("c", "unmet")
    first = batch["results"][-1]["result"]
    assert tasks.assess("c", "met", op="old", evidence_refs=["sample:1"], evidence="Checked") == first
    conflict(tasks.assess, "c", "met", op="old", evidence_refs=["sample:1"])
    assert tasks.get("c")["condition"] == "unmet"


@pytest.mark.parametrize("verb", ["assess", "keep", "reviewed-keep"])
@pytest.mark.parametrize("with_note", [False, True])
def test_one_id_cannot_lend_an_update_to_a_different_concurrent_request(team, monkeypatch, verb, with_note):
    tasks, _ = team
    store = tasks.engine
    token = tasks.show("idle")["review_token"] if verb == "reviewed-keep" else None
    target = "c" if verb == "assess" else "idle"

    def write(noted):
        message = "Reviewed" if noted else None
        if verb == "assess":
            return tasks.assess(target, "met", op="decision", evidence=message)
        return tasks.bank_keep(target, op="decision", note=message, review_token=token)

    hook = "batch" if with_note else "execute"
    real = getattr(store, hook)

    def commit_before(*args, **kwargs):
        monkeypatch.setattr(store, hook, real)
        write(not with_note)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, hook, commit_before)
    conflict(write, with_note)
    assert len(tasks.get(target)["notes"]) == int(not with_note)
    assert write(not with_note) == tasks.get(target)


@pytest.mark.parametrize("method", ["assess", "bank_keep"])
def test_the_public_receipt_is_the_final_entity_but_not_a_standalone_note(team, method):
    tasks, _ = team
    op = "k" * 200
    if method == "assess":
        final = tasks.assess("c", "met", evidence="Checked", op=op)
    else:
        token = tasks.show("idle")["review_token"]
        final = tasks.bank_keep("idle", review_token=token, note="Checked", op=op)
    assert tasks.engine.receipt("default", op) == final
    conflict(tasks.note, final["id"], "Checked", op=op)
    assert tasks.get(final["id"]) == final


def test_cli_bank_keep_retry_after_resume(tmp_path, capsys):
    from daymark.cli import main

    def run(*args):
        code = main(["--db", str(tmp_path / "sample.sqlite3"), *args, "--json"])
        return code, capsys.readouterr().out

    assert run("add", "Compare colours", "--id", "idle")[0] == 0
    assert run("bank", "idle")[0] == 0
    for i, note in enumerate([[], ["--note", "Wait for samples"]]):
        args = ["bank", "keep", "idle", "--op", f"keep-{i}", *note]
        first = run(*args)
        assert first[0] == 0 and run(*args) == first
        assert run("resume", "idle")[0] == 0
        assert run(*args) == first
        assert run("bank", "idle")[0] == 0
