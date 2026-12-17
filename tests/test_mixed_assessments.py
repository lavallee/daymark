"""An older client can assess a condition that already has a newer client's marker."""

from contextlib import closing

import pytest

from daymark import DomainError, Store, Tasks


@pytest.fixture
def team():
    with closing(Store(":memory:")) as store:
        t = Tasks(store, actor="reader")
        t.goal("Verify the index", id="g")
        t.condition("Editions agree", goal="g", id="c")
        yield t


def legacy(t, state, *, op, evidence=None, evidence_refs=None):
    """0.14.1 used the caller's key for the update and copied existing metadata."""
    current = t.get("c")
    payload = {"id": "c", "condition": state}
    if evidence_refs is not None:
        refs = [r.strip() for r in evidence_refs if isinstance(r, str) and r.strip()]
        payload["metadata"] = {**current["metadata"], "daymark.evidence_refs": refs}
    steps = [{"operation_id": op, "action": "update", "payload": payload,
              "expected_version": current["version"]}]
    if evidence:
        steps.append({"operation_id": op + ":evidence", "action": "note",
                      "payload": {"id": "c", "text": evidence, "author": t.actor},
                      "expected_version": current["version"] + 1})
    batch = t.engine.batch("default", steps, atomic=True, actor=t.actor)
    assert batch["committed"]
    return batch["results"][-1]["result"]


@pytest.mark.parametrize("refs", [["second"], ["first"], None])
@pytest.mark.parametrize("note", ["second", None])
def test_same_verdict_after_a_marked_assessment_uses_its_own_evidence(team, refs, note):
    team.assess("c", "unmet", evidence="first", evidence_refs=["first"])
    args = {"evidence": note, "evidence_refs": refs, "op": "old"}
    saved = legacy(team, "unmet", **args)
    team.note("c", "Discuss tomorrow")
    team.edit("c", title="Editions agree")
    head = team.engine.head("default")
    row, = team.guide("g")["conditions"]
    assert row["assessment_version"] == saved["version"] - bool(note)
    assert row["evidence"] == ([note] if note else [])
    assert row.get("evidence_refs") == refs
    assert team.assess("c", "unmet", **args) == saved
    assert team.engine.head("default") == head


@pytest.mark.parametrize("refs", [["ref:ok", " "], ["x", False], "abc"])
@pytest.mark.parametrize("note", ["second", None])
def test_only_legacy_replays_accept_the_legacy_normalization(team, refs, note):
    team.assess("c", "unknown", evidence_refs=["initial"])
    args = {"op": "old", "evidence": note, "evidence_refs": refs}
    saved = legacy(team, "unmet", **args)
    team.assess("c", "met", evidence=note, evidence_refs=["new"], op="modern")
    head = team.engine.head("default")
    assert team.assess("c", "unmet", **args) == saved
    for op in ("fresh", "modern"):
        with pytest.raises(DomainError, match="references"):
            team.assess("c", "met", evidence=note, evidence_refs=refs, op=op)
    with pytest.raises(DomainError) as conflict:
        team.assess("c", "unmet", evidence=note, evidence_refs=["different"], op="old")
    assert conflict.value.code == "conflict"
    assert team.engine.head("default") == head


def test_legacy_change_of_verdict_does_not_inherit_references(team):
    legacy(team, "unmet", evidence_refs=["first"], op="one")
    legacy(team, "partly_met", evidence="More pages arrived", op="two")
    row, = team.guide("g")["conditions"]
    assert not row.get("evidence_refs")
    assert row["evidence"] == ["More pages arrived"]


def test_reopening_met_and_returning_to_an_earlier_verdict_do_not_restore_evidence(team):
    team.assess("c", "met", evidence="Pages match", evidence_refs=["page:2"])
    team.reopen("c")
    row, = team.guide("g")["conditions"]
    assert not row.get("evidence_refs") and not row["evidence"]
    legacy(team, "met", op="again")
    row, = team.guide("g")["conditions"]
    assert not row.get("evidence_refs") and not row["evidence"]


def test_verdict_time_uses_receipts_even_when_an_old_verdict_is_unchanged(team):
    team.assess("c", "unmet", evidence_refs=["first"])
    team.add("Read edition", id="work", advances=["c"])
    team.done("work")
    team.edit("c", title="Editions agree")
    assert team.explore("g")["to_reassess"] == ["c"]
    legacy(team, "unmet", evidence_refs=["first"], op="checked")
    assert team.explore("g")["to_reassess"] == []


def test_metadata_alone_cannot_turn_a_comment_into_an_assessment(team):
    team.note("c", "Meet on Tuesday")
    team.edit("c", metadata={
        "daymark.assessment": {"version": 3, "state": "unknown", "note": 1, "references": True},
        "daymark.evidence_refs": ["other"],
    })
    row, = team.guide("g")["conditions"]
    assert row["assessment_version"] is None
    assert not row["evidence"] and not row.get("evidence_refs")


def test_trim_before_taking_the_excerpt_and_ignore_later_comments(team):
    text = " " * 300 + "first " + "x" * 300
    team.assess("c", "partly_met", evidence=text, evidence_refs=["first"])
    team.note("c", "Later comment")
    team.edit("c", title="All editions agree")
    row, = team.guide("g")["conditions"]
    assert row["evidence"] == [text.strip()[:240]]
    assert row["evidence_refs"] == ["first"]


def test_partial_restore_cannot_revive_an_earlier_verdict_as_current_evidence(team):
    team.assess("c", "unmet", evidence="first", evidence_refs=["first"])
    team.add("Read edition", id="work", advances=["c"])
    team.done("work")
    legacy(team, "unmet", evidence="second", evidence_refs=["second"], op="old")
    snapshot = team.engine.export("default")
    snapshot["operations"] = [o for o in snapshot["operations"] if o["operation_id"] != "old"]
    with closing(Store(":memory:")) as target:
        target.import_snapshot("default", snapshot, operation_id="restore", expected_version=0)
        restored = Tasks(target, actor="reader")
        row, = restored.guide("g")["conditions"]
        assert row["assessment_version"] is None
        assert not row["evidence"] and not row.get("evidence_refs")
        assert restored.explore("g")["to_reassess"] == ["c"]


@pytest.mark.parametrize("verdict", ["met", "unmet"])
def test_incremental_sync_cannot_reuse_the_previous_local_assessment(team, verdict):
    team.assess("c", "unmet", evidence="Original negative", evidence_refs=["old"])
    team.edit("c", title="New edition available")
    source = team.engine
    with closing(Store(":memory:")) as target:
        target.import_snapshot("default", source.export("default"), operation_id="restore", expected_version=0)
        cursor = source.head("default")
        team.assess("c", verdict, evidence="New edition checked", evidence_refs=["new"])
        synced = target.sync_push("default", source.sync_pull("default", since=cursor))
        assert synced["applied"] == ["c"]
        restored = Tasks(target, actor="reader")
        for step in ("sync", "note", "edit"):
            if step == "note":
                restored.note("c", "Schedule discussion")
            if step == "edit":
                restored.edit("c", title="Compare the two editions")
            row, = restored.guide("g")["conditions"]
            assert row["state"] == verdict
            assert row["assessment_version"] is None
            assert not row["evidence"] and not row.get("evidence_refs")
        restored.assess("c", verdict, evidence="Local review", evidence_refs=["review"])
        row, = restored.guide("g")["conditions"]
        assert row["evidence"] == ["Local review"] and row["evidence_refs"] == ["review"]


@pytest.mark.parametrize("missing", ["tail", "metadata", "notes", "intermediate"])
def test_partial_snapshot_requires_a_continuous_history_from_the_live_record(team, missing):
    team.assess("c", "unmet", evidence="Original verdict", evidence_refs=["old"])
    team.edit("c", title="Compare the two editions")
    if missing == "tail":
        team.assess("c", "met", evidence="Revised verdict", evidence_refs=["new"])
    snapshot = team.engine.export("default")
    current = next(e for e in snapshot["entities"] if e["id"] == "c")
    if missing == "tail":
        snapshot["events"] = snapshot["events"][:-2]
    elif missing in {"metadata", "notes"}:
        current[missing].clear()
    else:
        snapshot["events"][-2]["after_data"]["metadata"].clear()
    with closing(Store(":memory:")) as target:
        target.import_snapshot("default", snapshot, operation_id="restore", expected_version=0)
        row, = Tasks(target, actor="reader").guide("g")["conditions"]
        assert row["assessment_version"] is None
        assert not row["evidence"] and not row.get("evidence_refs")


@pytest.mark.parametrize("bad", [False, 0, [], {}])
def test_invalid_evidence_never_writes_a_new_verdict_but_old_receipts_replay(team, bad):
    saved = legacy(team, "unmet", op="old", evidence=bad)
    head = team.engine.head("default")
    assert team.assess("c", "unmet", op="old", evidence=bad) == saved
    with pytest.raises(DomainError) as error:
        team.assess("c", "met", op="new", evidence=bad)
    assert error.value.code == "invalid"
    assert team.get("c") == saved and team.engine.head("default") == head
