"""A path is proposed work. Its result asks a reviewer, never judges the goal."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import DomainError, Store, Tasks
from daymark.api import create_app
from daymark.client import Client
from daymark.coordination import QUESTION

PATH = "daymark.path"
TERMS = {
    "test": "Check every case against the reference",
    "stop": "A counterexample survives review",
    "reviewer": "review",
}
RESULT = {"signal": "against", "evidence": "One case failed", "ref": "run:case:7"}


@pytest.fixture
def team():
    with closing(Store(":memory:")) as store:
        worker = Tasks(store, actor="runner")
        worker.actor_add("Run checks", type="agent", id="run", aliases=["runner"])
        worker.actor_add("Check results", type="person", id="review", aliases=["critic"],
                         principal="review-svc")
        worker.goal("Verify an argument", id="goal")
        worker.condition("No uncovered cases remain", goal="goal", id="covered")
        yield worker, Tasks(store, actor="review-svc")


def propose(worker, **kwargs):
    return worker.path("covered", "Inspect cases", **{"id": "try", **TERMS, **kwargs})


def start(worker):
    propose(worker)
    return worker.accept("try")["version"]


def test_proposal_preserves_the_reviewed_dependencies_scope_and_delegate(team):
    worker, reviewer = team
    worker.project("Workshop", id="work", preset="product")
    worker.condition("A list of cases exists", goal="goal", id="cases")
    worker.edit("covered", after=["cases"], scope="sample")
    settings = {"project": "work", "delegate": "runner", "reviewer": "critic", "minutes": 20, "op": "try-1"}
    proposed = propose(worker, **settings)
    assert proposed["status"] == "proposed" and worker.ready() == []
    assert proposed["advances"] == ["covered"] and proposed["depends_on"] == ["cases"]
    assert proposed["metadata"][PATH] == TERMS and proposed["scope"] == "sample"
    assert proposed["project_id"] == "work" and proposed["estimate_minutes"] == 20
    assert proposed["delegate_id"] == "run" and proposed["next_move"] == "agent"
    reviewer.accept("try")
    assert worker.take() is None and not worker.inbox()["to_do"]
    worker.assess("cases", "met")
    assert [item["id"] for item in worker.inbox()["to_do"]] == ["try"]
    worker.edit("covered", after=[], scope="elsewhere")
    worker.assess("covered", "met")
    assert propose(worker, **settings) == proposed
    with pytest.raises(DomainError) as exc:
        propose(worker, test="Replace the test", **settings)
    assert exc.value.code == "conflict"
    with pytest.raises(DomainError):
        propose(worker, id="too-late")


def test_review_moves_between_inboxes_without_assessing_the_condition(team):
    worker, reviewer = team
    start(worker)
    version = worker.claim("try")["version"]
    before = worker.get("covered")
    result = worker.report("try", **RESULT, expected_version=version, op="report-1")
    assert result["version"] == version + 3 and result["claimed_by"] is None
    assert result["next_move"] == "answer" and worker.take() is None
    question, = reviewer.inbox()["to_answer"]
    assert question["response_kind"] == "review" and question["from"] == "runner"
    assert question["intent"] == TERMS["test"] and question["end_state"] == TERMS["stop"]
    assert all(value in question["question"] for value in RESULT.values())
    assert question["options"] == ["Continue", "Change course", "Stop"]
    assert result["metadata"][PATH]["report"] == {
        **RESULT, "by": "runner", "question_id": result["metadata"][QUESTION]["id"],
    }
    review = {"question_key": question["key"], "choice": 2, "op": "review-1"}
    answered = reviewer.answer("try", "Split the cases", **review)
    answer = {"choice": 2, "text": "Split the cases", "by": "review-svc"}
    assert answered["metadata"][PATH]["report"]["answer"] == answer
    assert worker.inbox()["answered"][0]["answer"] == answer
    assert answered["status"] == "waiting" and answered["waiting_on"] == "runner"
    assert not reviewer.inbox()["to_answer"] and worker.take() is None
    worker.resume("try", expected_version=answered["version"])
    worker.ask("try", "Which partition?", to="critic")
    later = worker.get("try")
    assert later["metadata"][PATH]["report"]["answer"] == answer
    assert worker.report("try", **RESULT, expected_version=version, op="report-1") == result
    assert reviewer.answer("try", "Split the cases", **review) == answered
    assert worker.get("try") == later
    reviewer.answer("try", "Use the smaller set")  # Ordinary question remains ordinary.
    version2 = worker.get("try")["version"]
    second = worker.report("try", "inconclusive", evidence="Not enough cases", ref="run:case:8",
                           expected_version=version2)
    assert second["metadata"][PATH]["report"]["signal"] == "inconclusive"
    assert "answer" not in second["metadata"][PATH]["report"]
    assert "run:case:7" in second["notes"][0]["text"]
    assert "Split the cases" in second["notes"][1]["text"]
    with pytest.raises(DomainError, match="question changed"):
        reviewer.answer("try", choice=3, question_key=question["key"])
    assert worker.get("covered") == before


def test_only_named_reviewer_with_current_key_can_reply(team):
    worker, reviewer = team
    version = start(worker)
    submitted = worker.report("try", **RESULT, expected_version=version)
    key = reviewer.inbox()["to_answer"][0]["key"]
    outsider = Tasks(worker.engine, actor="outsider")
    for actor, args in [
        (reviewer, {"question_key": None}),
        (reviewer, {"make_standing": True, "grant_scope": "any"}),
        (outsider, {}),
        (outsider, {"heard_from": "critic"}),
        (worker, {"heard_from": "review"}),
        (reviewer, {"heard_from": "review"}),
    ]:
        with pytest.raises(DomainError):
            actor.answer("try", choice=1, **{"question_key": key, **args})
        assert worker.get("try") == submitted
    assert not worker.grants()
    assert reviewer.answer("try", "Need a new test", question_key=key)["status"] == "waiting"


def test_report_conflicts_do_not_clobber_other_metadata_or_write_a_partial_note(team, monkeypatch):
    worker, reviewer = team
    version = start(worker)
    original = worker.engine.batch

    def race(*args, **kwargs):
        monkeypatch.setattr(worker.engine, "batch", original)
        reviewer.edit("try", metadata={**worker.get("try")["metadata"], "plugin": 3})
        return original(*args, **kwargs)

    monkeypatch.setattr(worker.engine, "batch", race)
    with pytest.raises(DomainError) as exc:
        worker.report("try", **RESULT, expected_version=version, op="one")
    assert exc.value.code == "conflict"
    changed = worker.get("try")
    assert changed["metadata"]["plugin"] == 3 and changed["notes"] == []
    version = changed["version"]
    saved = worker.report("try", **RESULT, expected_version=version, op="one")
    assert saved["metadata"]["plugin"] == 3 and len(saved["notes"]) == 1
    for change in ({"signal": "supports"}, {"expected_version": version + 1}, {"ref": "other"}):
        args = {**RESULT, "expected_version": version, "op": "one", **change}
        with pytest.raises(DomainError) as exc:
            worker.report("try", **args)
        assert exc.value.code == "conflict"
    assert worker.get("try") == saved


def test_refused_final_update_rolls_back_note_and_lease_release(team):
    worker, _ = team
    start(worker)
    # Occupy the final step's operation ID so the preceding note and release must roll back.
    worker.note("try", "Prior note", op="submit:2:update")
    held = worker.claim("try")
    with pytest.raises(DomainError):
        worker.report("try", **RESULT, expected_version=held["version"], op="submit")
    assert worker.get("try") == held


def test_report_requires_an_open_path_without_a_foreign_claim_or_pending_question(team):
    worker, reviewer = team
    ordinary = worker.add("An ordinary task", id="plain")
    with pytest.raises(DomainError):
        worker.report("plain", **RESULT, expected_version=ordinary["version"])
    def refuses(item):
        with pytest.raises(DomainError):
            worker.report("try", **RESULT, expected_version=item["version"])
        assert worker.get("try") == item

    refuses(propose(worker))
    reviewer.accept("try")
    refuses(reviewer.claim("try"))
    reviewer.release("try")
    refuses(worker.ask("try", "Which set?", to="review"))
    reviewer.answer("try", "The first")
    refuses(worker.park("try"))
    worker.resume("try")
    refuses(worker.archive("try"))
    worker.unarchive("try")
    refuses(worker.done("try"))


@pytest.mark.parametrize("change", [
    {"test": " "}, {"test": ["x"]}, {"stop": "x" * 1001}, {"reviewer": 3},
    {"minutes": True}, {"minutes": 0}, {"delegate": {}}, {"delegate": "missing"},
    {"project": "missing"}, {"id": []}, {"delegate": "critic"},
])
def test_malformed_paths_do_not_create_work(team, change):
    worker, _ = team
    with pytest.raises(DomainError):
        propose(worker, **change)
    assert not worker.engine.list("default", kind="task")


@pytest.mark.parametrize("change", [
    {"expected_version": True}, {"expected_version": 0}, {"expected_version": None},
    {"signal": []}, {"signal": "met"}, {"evidence": " "}, {"ref": "x" * 501}, {"ref": 1},
])
def test_bad_report_inputs_do_not_write(team, change):
    worker, _ = team
    version = start(worker)
    with pytest.raises(DomainError):
        worker.report("try", **{**RESULT, "expected_version": version, **change})
    assert worker.get("try")["version"] == version


def test_self_review_cannot_use_an_alias(team):
    worker, reviewer = team
    version = start(worker)
    with pytest.raises(DomainError) as error:
        reviewer.report("try", **RESULT, expected_version=version)
    assert error.value.code == "forbidden" and worker.get("try")["version"] == version


def test_authenticated_actor_wins_over_local_labels_and_workspace_isolation_holds(team):
    worker, _ = team
    auth = {
        "runner": {"workspace": "default", "principal": "runner"},
        "critic": {"workspace": "default", "principal": "critic"},
    }
    with TestClient(create_app(worker.engine, auth)) as http, (
        Client("http://testserver", "runner", transport=http._transport)
    ) as running, Client("http://testserver", "critic", transport=http._transport) as reviewing:
        remote = Tasks(running, actor="critic")
        checker = Tasks(reviewing, actor="runner")
        version = start(remote)
        asked = remote.report("try", **RESULT, expected_version=version, op="result")
        assert asked["metadata"][PATH]["report"]["by"] == "runner"
        assert asked["notes"][-1]["author"] == "runner"
        key = checker.inbox()["to_answer"][0]["key"]
        with pytest.raises(DomainError):
            remote.answer("try", choice=3, question_key=key)
        checked = checker.answer("try", choice=1, question_key=key)
        assert checked["metadata"][PATH]["report"]["answer"]["by"] == "critic"
        assert remote.report("try", **RESULT, expected_version=version, op="result") == asked
    assert not worker.engine.list("other")


def test_path_brief_never_exposes_non_path_data_or_crashes_on_untrusted_metadata(team):
    from daymark.paths import path_brief

    worker, _ = team
    assert path_brief(propose(worker)) == TERMS
    for bad in ([], True, "x", {}, {**TERMS, "report": {}}, {**TERMS, "reviewer": []}):
        assert path_brief({"metadata": {PATH: bad}}) is None
    for bad in (None, [], {"metadata": 2}, {"metadata": {"unrelated": {}}}):
        assert path_brief(bad) is None


def test_reviewer_receives_exact_labels_and_old_keys_cannot_approve_edited_terms(team):
    worker, _ = team
    inbox_label = "review:queue/7"
    reviewer = Tasks(worker.engine, actor=inbox_label)
    propose(worker, reviewer=inbox_label)
    version = worker.accept("try")["version"]
    saved = worker.report("try", "supports", evidence="Matched", ref="https://example.invalid/#a",
                          expected_version=version)
    question, = reviewer.inbox()["to_answer"]
    assert "https://example.invalid/#a" in question["question"]
    edits = {
        **saved["metadata"], PATH: {**saved["metadata"][PATH], "stop": "Something different"},
    }
    with pytest.raises(DomainError, match="review"):
        worker.edit("try", metadata=edits)
    assert worker.get("try") == saved
    # A record imported from an older writer can predate the transition guard.
    changed = {**saved, "metadata": edits}
    worker.engine._put(changed)
    assert not reviewer.inbox()["to_answer"]
    assert reviewer.guide("goal")["next"]["kind"] != "review"
    with pytest.raises(DomainError) as exc:
        reviewer.answer("try", choice=1, question_key=question["key"])
    assert exc.value.code == "conflict" and worker.get("try") == changed


def test_simultaneous_same_operation_id_from_different_reporters_cannot_merge(team, monkeypatch):
    worker, _ = team
    version = start(worker)
    other = Tasks(worker.engine, actor="other-runner")
    submit = {**RESULT, "expected_version": version, "op": "result"}
    original = worker.engine.batch

    def race(*args, **kwargs):
        monkeypatch.setattr(worker.engine, "batch", original)
        other.report("try", **submit)
        return original(*args, **kwargs)

    monkeypatch.setattr(worker.engine, "batch", race)
    with pytest.raises(DomainError) as exc:
        worker.report("try", **submit)
    assert exc.value.code == "conflict"
    task = worker.get("try")
    assert len(task["notes"]) == 1 and task["metadata"][PATH]["report"]["by"] == "other-runner"


def test_blank_reporter_is_refused_before_it_can_strand_a_review(team):
    worker, _ = team
    version = start(worker)
    with pytest.raises(DomainError):
        Tasks(worker.engine, actor=" ").report("try", **RESULT, expected_version=version)
    assert worker.get("try")["version"] == version


def test_unavailable_delegate_is_not_an_inbox(team):
    worker, _ = team
    worker.archive("run")
    with pytest.raises(DomainError):
        propose(worker, delegate="run")
    assert not worker.engine.list("default", kind="task")


def test_reporting_does_not_trust_a_fast_client_clock_for_a_live_lease(team):
    from datetime import timedelta

    worker, _ = team
    start(worker)
    held = worker.claim("try")
    fast_clock = Tasks(worker.engine, actor="another", now=worker.now() + timedelta(days=1))
    with pytest.raises(DomainError) as exc:
        fast_clock.report("try", **RESULT, expected_version=held["version"])
    assert exc.value.code == "conflict" and worker.get("try") == held


@pytest.mark.parametrize("choice", [1, 2, 3, None])
def test_only_explicit_continue_returns_a_reviewed_path_to_the_queue(team, choice):
    worker, admin = team
    worker.project("Workshop", id="work", preset="product")
    propose(worker, project="work", delegate="runner")
    admin.accept("try")
    worker.move("try", stage="building")
    held = worker.take(project="work")
    assert held["id"] == "try"
    worker.report("try", **RESULT, expected_version=held["version"])
    key = admin.inbox()["to_answer"][0]["key"]
    # Free text that looks like a choice still requires an explicit decision.
    reply = {"text": "Continue" if choice is None else None, "choice": choice,
             "question_key": key, "op": "decision"}
    answer = admin.answer("try", **reply)
    assert worker.inbox()["answered"][0]["answer"]["choice"] == choice
    assert answer["metadata"][PATH]["report"]["answer"]["by"] == "review-svc"
    if choice == 1:
        assert answer["status"] == "open" and answer["waiting_on"] is None
    else:
        assert answer["status"] == "waiting" and answer["waiting_on"] == "runner"
        assert worker.inbox()["to_do"] == []
        assert worker.ready(project="work") == [] and worker.take(project="work") is None
        assert worker.show("try")["whose_move"]["actor"] == "runner"
        worker.resume("try", expected_version=answer["version"])
    assert [item["id"] for item in worker.ready(project="work")] == ["try"]
    taken = worker.take(project="work")
    assert taken["id"] == "try" and taken["claimed_by"] == "runner"
    assert admin.answer("try", **reply) == answer and worker.get("try") == taken


@pytest.mark.parametrize("verb", ["done", "cancel"])
def test_a_stopped_path_can_close_without_resuming_or_changing_a_condition(team, verb):
    worker, reviewer = team
    worker.report("try", **RESULT, expected_version=start(worker))
    key = reviewer.inbox()["to_answer"][0]["key"]
    reviewer.answer("try", choice=3, question_key=key)
    assert worker.get("try")["status"] == "waiting"
    assert getattr(worker, verb)("try")["status"] in {"completed", "cancelled"}
    assert worker.get("covered")["condition"] == "unknown"


@pytest.mark.parametrize("edits", [
    {"status": "completed"}, {"status": "cancelled"}, {"status": "parked"}, {"archived": True},
    {"status": "waiting", "waiting_on": "provider"}, {"advances": []}, {"next_move": "agent"},
])
def test_late_review_does_not_reopen_imported_closed_paths_or_replace_a_new_wait(team, edits):
    worker, reviewer = team
    worker.report("try", **RESULT, expected_version=start(worker))
    key = reviewer.inbox()["to_answer"][0]["key"]
    changed = {**worker.get("try"), **edits}
    worker.engine._put(changed)
    assert not reviewer.inbox()["to_answer"]
    assert not any(m["kind"] == "review" for m in reviewer.guide("goal")["moves"])
    with pytest.raises(DomainError) as exc:
        reviewer.answer("try", choice=3, question_key=key)
    assert exc.value.code == "conflict" and worker.get("try") == changed


def test_registered_person_is_one_reviewer_under_name_or_id(team):
    worker, _ = team
    worker.add("Evaluate the proof", kind="person", id="evaluator")
    with pytest.raises(DomainError, match="other than"):
        propose(worker, reviewer="Evaluate the proof", delegate="evaluator")
    propose(worker, reviewer="Evaluate the proof")
    version = worker.accept("try")["version"]
    with pytest.raises(DomainError, match="own result"):
        Tasks(worker.engine, actor="evaluator").report("try", **RESULT, expected_version=version)
    worker.report("try", **RESULT, expected_version=version)
    key = Tasks(worker.engine, actor="evaluator").inbox()["to_answer"][0]["key"]
    checked = Tasks(worker.engine, actor="Evaluate the proof").answer("try", choice=1, question_key=key)
    assert checked["metadata"][PATH]["report"]["answer"]["by"] == "Evaluate the proof"


def test_replay_receipts_survive_new_aliases_but_bind_original_intent(team):
    worker, _ = team
    args = {"reviewer": "outsider", "op": "proposal", "condition_version": 1, "source_version": 4,
            "source": "daymark:message:msg-1"}
    task = propose(worker, **args)
    version = worker.accept("try")["version"]
    reporter = Tasks(worker.engine, actor="unregistered")
    saved = reporter.report("try", **RESULT, expected_version=version, op="result")
    worker.actor_add("Other", id="other", type="agent", aliases=["outsider", "unregistered"])
    assert propose(worker, **args) == task
    for change in ({"reviewer": "other"}, {"condition_version": 2}, {"source_version": 5}):
        with pytest.raises(DomainError) as exc:
            propose(worker, **{**args, **change})
        assert exc.value.code == "conflict"
    assert reporter.report("try", **RESULT, expected_version=version, op="result") == saved
    with pytest.raises(DomainError) as exc:
        Tasks(worker.engine, actor="other").answer("try", choice=1, question_key=(
            "q:default:try:" + saved["metadata"][QUESTION]["id"]
        ))
    assert exc.value.code == "forbidden"


def test_named_reviewer_can_use_display_name_and_replay_after_rename(team):
    worker, _ = team
    worker.report("try", **RESULT, expected_version=start(worker))
    critic = Tasks(worker.engine, actor="Check results")
    key = critic.inbox()["to_answer"][0]["key"]
    reply = {"choice": 2, "question_key": key, "op": "review"}
    decision = critic.answer("try", **reply)
    worker.engine.execute("default", "rename", "identify", {"id": "review", "title": "Review desk"},
                          expected_version=1, actor="review")
    assert critic.answer("try", **reply) == decision
    with pytest.raises(DomainError):
        critic.answer("try", **{**reply, "choice": 1})


@pytest.mark.parametrize("kind", ["link", "propose"])
@pytest.mark.parametrize("what", ["condition", "goal", "scope"])
def test_guard_live_target_inside_the_write(team, monkeypatch, kind, what):
    worker, critic = team
    task = worker.add("Already underway", id="before")
    execute = worker.engine.execute

    def edit_first(*args, **kwargs):
        monkeypatch.setattr(worker.engine, "execute", execute)
        if what == "condition":
            critic.assess("covered", "met")
        elif what == "goal":
            critic.done("goal")
        else:
            critic.edit("covered", scope="another")
        return execute(*args, **kwargs)

    monkeypatch.setattr(worker.engine, "execute", edit_first)
    with pytest.raises(DomainError) as exc:
        if kind == "link":
            worker.link("before", "covered", expected_version=1, condition_version=1)
        else:
            propose(worker, condition_version=1)
    assert exc.value.code == "conflict"
    assert worker.engine.list("default", kind="task") == [task]


@pytest.mark.parametrize("kind", ["propose", "link"])
def test_default_target_guard_rechecks_open_condition_without_a_displayed_version(team, monkeypatch, kind):
    worker, critic = team
    task = worker.add("Already underway", id="before")
    execute = worker.engine.execute

    def edit_first(*args, **kwargs):
        monkeypatch.setattr(worker.engine, "execute", execute)
        critic.assess("covered", "met")
        return execute(*args, **kwargs)

    monkeypatch.setattr(worker.engine, "execute", edit_first)
    with pytest.raises(DomainError, match="condition"):
        if kind == "link":
            worker.link("before", "covered", expected_version=1)
        else:
            propose(worker)
    assert worker.engine.list("default", kind="task") == [task]


@pytest.mark.parametrize("attempt", ["wait", "done", "park", "archive", "delete", "undo", "claim",
                                     "unlink", "promote", "stage", "retitle", "discard", "cancel"])
def test_no_pending_review_can_be_lost_or_retargeted(team, attempt):
    worker, reviewer = team
    worker.project("Workshop", id="work", preset="product")
    propose(worker, project="work")
    held = worker.report("try", **RESULT, expected_version=worker.accept("try")["version"])
    other = Tasks(worker.engine, actor="peer")
    edit = {
        "wait": lambda: other.wait("try", "provider"),
        "unlink": lambda: other.edit("try", advances=[]),
        "promote": lambda: other.edit("try", move="agent"),
        "stage": lambda: other.move("try", stage="shipped"),
        "retitle": lambda: other.edit("try", title="Different problem"),
        "discard": lambda: other.edit("try", metadata={}),
        "delete": lambda: worker.engine.execute("default", "del", "delete", {"id": "try"},
                                              expected_version=held["version"], actor="peer"),
    }
    with pytest.raises(DomainError) as exc:
        edit.get(attempt, lambda: getattr(other, attempt)("try"))()
    assert exc.value.code in ("conflict", "forbidden")
    assert worker.get("try") == held
    question, = reviewer.inbox()["to_answer"]
    assert reviewer.guide("goal")["next"]["kind"] == "review"
    worker.note("try", "More context")
    with pytest.raises(DomainError, match="changed"):
        reviewer.answer("try", choice=1, question_key=question["key"], expected_version=held["version"])
    checked = reviewer.answer("try", choice=1, question_key=question["key"])
    assert checked["next_move"] == "agent"


def test_explicit_reporter_cancellation_withdraws_without_claiming_review(team):
    worker, reviewer = team
    saved = worker.report("try", **RESULT, expected_version=start(worker))
    key = reviewer.inbox()["to_answer"][0]["key"]
    closed = worker.cancel("try")
    assert closed["status"] == "cancelled" and closed["notes"] == saved["notes"]
    assert "answer" not in closed["metadata"][PATH]["report"]
    assert closed["metadata"][PATH]["report"]["withdrawn_by"] == "runner"
    assert not reviewer.inbox()["to_answer"]
    worker.reopen("try")
    assert not reviewer.inbox()["to_answer"]
    from daymark.render import guide_text

    assert "Withdrawn by runner" in guide_text(worker.guide("goal"))
    assert "withdrawn" in worker.guide("goal")["next"]["reason"]
    with pytest.raises(DomainError):
        reviewer.answer("try", choice=3, question_key=key)


@pytest.mark.parametrize("operation", ["archive", "merge"])
def test_no_inbox_request_when_directory_can_no_longer_supply_an_independent_review(team, operation):
    worker, reviewer = team
    if operation == "merge":
        reviewer = Tasks(worker.engine, actor="new-reviewer")
        worker = Tasks(worker.engine, actor="new-worker")
        propose(worker, reviewer="new-reviewer")
        version = worker.accept("try")["version"]
    else:
        version = start(worker)
    worker.report("try", **RESULT, expected_version=version)
    key = reviewer.inbox()["to_answer"][0]["key"]
    if operation == "merge":
        worker.actor_add("Two roles", id="both", aliases=["new-reviewer", "new-worker"], type="agent")
    else:
        reviewer.archive("review")
    assert reviewer.inbox()["to_answer"] == []
    task = reviewer.guide("goal")["paths"][0]
    assert task["review_blocked"] and not task["question"]
    move = worker.guide("goal")["next"]
    assert move["kind"] == "revisit" and move["actor"] == worker.actor
    with pytest.raises(DomainError):
        reviewer.answer("try", choice=1, question_key=key)
    assert worker.cancel("try")["status"] == "cancelled"


def test_short_registered_ids_with_long_titles_still_receive_questions(team):
    worker, _ = team
    worker.actor_add("x" * 201, id="helper", type="agent")
    propose(worker, reviewer="helper")
    worker.report("try", **RESULT, expected_version=worker.accept("try")["version"])
    helper = Tasks(worker.engine, actor="helper")
    key = helper.inbox()["to_answer"][0]["key"]
    assert helper.answer("try", choice=1, question_key=key)["next_move"] == "agent"


def test_exact_actor_ids_do_not_redirect_to_trimmed_lookalikes(team):
    worker, _ = team
    for name in ("r", " r ", "d", " d "):
        worker.actor_add("Actor " + repr(name), id=name, type="agent")
    original = propose(worker, reviewer=" r ", delegate=" d ", op="padded")
    assert original["delegate_id"] == " d " and original["metadata"][PATH]["reviewer"] == " r "
    version = worker.accept("try")["version"]
    Tasks(worker.engine, actor=" d ").report("try", **RESULT, expected_version=version)
    assert not Tasks(worker.engine, actor="r").inbox()["to_answer"]
    reviewer = Tasks(worker.engine, actor=" r ")
    key = reviewer.inbox()["to_answer"][0]["key"]
    reviewer.answer("try", choice=2, question_key=key)
    report = worker.guide("goal")["paths"][0]["path"]["report"]
    assert report["by"] == " d " and report["answer"]["by"] == " r "
    assert propose(worker, reviewer=" r ", delegate=" d ", op="padded") == original
    with pytest.raises(DomainError):
        propose(worker, reviewer="r", delegate="d", op="padded")


@pytest.mark.parametrize("source", [" : : ", "x: :y", "x:y:   ", {"system": " ", "kind": "y", "id": "a"}])
def test_a_path_source_requires_three_nonblank_parts(team, source):
    worker, _ = team
    with pytest.raises(DomainError):
        propose(worker, source=source)
    assert worker.engine.list("default", "task") == []


def test_worker_does_not_take_reviewers_work_or_a_named_peers_test(team):
    worker, reviewer = team
    propose(worker, delegate="run")
    worker.accept("try")
    worker.add("Unrelated agent work", id="free", move="agent")
    assert reviewer.take()["id"] == "free"
    assert Tasks(worker.engine, actor="peer").take() is None
    assert worker.take()["id"] == "try"


def test_cancelled_or_dismissed_proposal_cannot_turn_into_approved_work(team):
    worker, reviewer = team
    propose(worker)
    worker.engine.set_policy("default", deciders=[reviewer.actor])
    with pytest.raises(DomainError):
        worker.cancel("try")
    reviewer.dismiss("try")
    with pytest.raises(DomainError):
        worker.reopen("try")
    assert worker.take() is None


@pytest.mark.parametrize("disposition", ["cancel", "done"])
def test_later_counterexample_reopens_the_judgment_question_even_on_met_conditions(team, disposition):
    worker, reviewer = team
    version = start(worker)
    worker.assess("covered", "met", evidence="The short proof worked")
    worker.report("try", **RESULT, expected_version=version)
    reviewer.answer("try", choice=3, question_key=reviewer.inbox()["to_answer"][0]["key"])
    getattr(worker, disposition)("try")
    guide = reviewer.guide("goal")
    assert guide["next"]["kind"] == "assess"
    assert guide["conditions"][0]["reports_since_assessed"] == ["try"]
    assert reviewer.guide()["goals"][0]["next"]["kind"] == "assess"
    worker.assess("covered", "met", evidence="7 was outside the revised claim")
    worker.note("try", "Administrative note")
    assert reviewer.guide("goal")["next"]["kind"] == "confirm"


def test_cancel_after_stop_preserves_counterevidence_in_a_comparison(team):
    worker, reviewer = team
    worker.report("try", **RESULT, expected_version=start(worker))
    reviewer.answer("try", choice=3, question_key=reviewer.inbox()["to_answer"][0]["key"])
    worker.cancel("try")
    propose(worker, id="other")
    worker.report("other", "supports", evidence="A second approach", ref="trial:two",
                  expected_version=worker.accept("other")["version"])
    assert "reconcile" in {m["kind"] for m in reviewer.guide("goal")["moves"]}


def test_next_round_has_terms_but_no_duplicated_observation(team):
    worker, reviewer = team
    start(worker)
    version = worker.edit("try", every="FREQ=DAILY")["version"]
    worker.report("try", **RESULT, expected_version=version)
    reviewer.answer("try", choice=3, question_key=reviewer.inbox()["to_answer"][0]["key"])
    worker.done("try")
    child, = [t for t in worker.engine.list("default", kind="task") if t["id"] != "try"]
    assert child["metadata"][PATH] == TERMS
    assert QUESTION not in child["metadata"] and child["notes"] == []


def test_concurrent_condition_retirement_cannot_install_a_dropped_pin(team, monkeypatch):
    worker, peer = team
    execute = worker.engine.execute

    def cancel_first(*args, **kwargs):
        monkeypatch.setattr(worker.engine, "execute", execute)
        peer.cancel("covered")
        return execute(*args, **kwargs)

    monkeypatch.setattr(worker.engine, "execute", cancel_first)
    with pytest.raises(DomainError) as exc:
        worker.set_bottleneck("goal", "covered", expected_version=1)
    assert exc.value.code == "conflict" and worker.get("goal")["metadata"] == {}


def test_explicit_empty_duration_is_distinct_from_unspecified(team):
    worker, _ = team
    worker.add("A short activity", id="short", minutes=5, actual_minutes=3)
    assert worker.edit("short", minutes=None)["estimate_minutes"] == 5
    saved = worker.edit("short", minutes="", actual_minutes="", op="clear")
    assert saved["estimate_minutes"] is saved["actual_duration_minutes"] is None
    assert worker.edit("short", minutes="", actual_minutes="", op="clear") == saved
