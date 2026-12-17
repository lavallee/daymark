"""A small, optional convention on ordinary tasks and their question threads.

These are participants' statements. A signal or a review is neither an
independent verification of the reference nor an assessment of a condition.
"""

import json

from . import coordination, exchange
from .errors import DomainError
from .participants import Directory

PATH = "daymark.path"
SIGNALS = ("supports", "against", "inconclusive")
OPTIONS = ("Continue", "Change course", "Stop")


def text(value, name, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise DomainError("invalid", f"{name} must be 1 to {limit:,} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise DomainError("invalid", f"{name} must be UTF-8 text") from None
    return value.strip()


def identity(value, name):
    """Actor IDs are exact, including whitespace. Validate without redirecting."""
    text(value, name, 200)
    return value


def terms(test, stop, reviewer):
    return {
        "test": text(test, "Test", 1000),
        "stop": text(stop, "Stop rule", 1000),
        "reviewer": identity(reviewer, "Reviewer"),
    }


def observation(signal, evidence, ref):
    if signal not in SIGNALS:
        raise DomainError("invalid", "Signal must be supports, against or inconclusive")
    return {
        "signal": signal,
        "evidence": text(evidence, "Evidence", 1000),
        "ref": text(ref, "Reference", 500),
    }


def path_brief(item):
    """Project only the known fields. Imported, unrelated or malformed data returns None."""
    metadata = item.get("metadata") if isinstance(item, dict) else None
    path = metadata.get(PATH) if isinstance(metadata, dict) else None
    if not isinstance(path, dict):
        return None
    try:
        brief = terms(path.get("test"), path.get("stop"), path.get("reviewer"))
        if "report" not in path:
            return brief
        result = path["report"]
        if not isinstance(result, dict):
            return None
        report = {
            **observation(result.get("signal"), result.get("evidence"), result.get("ref")),
            "by": identity(result.get("by"), "Reporter"),
            "question_id": text(result.get("question_id"), "Question ID", 128),
        }
        if "receipt" in result:
            if report["signal"] != "inconclusive":
                return None
            report["receipt"] = exchange.receipt(result["receipt"])
            # References in exchanged documents are opaque. Keep even exterior spaces.
            report["ref"] = result["ref"]
            report["evidence"] = result["evidence"]
        if "withdrawn_by" in result:
            if "answer" in result:
                return None
            report["withdrawn_by"] = identity(result["withdrawn_by"], "Reporter")
        if "answer" in result:
            answer = result["answer"]
            if not isinstance(answer, dict):
                return None
            choice = answer.get("choice")
            if choice is not None and (type(choice) is not int or not 1 <= choice <= len(OPTIONS)):
                return None
            report["answer"] = {
                "text": text(answer.get("text"), "Answer", 2000),
                "choice": choice,
                "by": identity(answer.get("by"), "Respondent"),
            }
        return {**brief, "report": report}
    except DomainError:
        return None


def review_fields(brief, result):
    """Use the existing question, intent and end state bounds for the complete brief."""
    return {
        "path_report": True,
        "response_kind": "review",
        "to": brief["reviewer"],
        "text": (
            f"How should this path proceed? Signal: {result['signal']}\n"
            f"Evidence: {result['evidence']}\nReference: {result['ref']}"
        ),
        "intent": brief["test"],
        "end_state": brief["stop"],
        "options": list(OPTIONS),
        "recommend": None,
    }


def review_note(fields, report):
    note = coordination.question_note(fields)
    # A runner has no authority to address people through note mentions.
    # Keep every original field in the report and the direct review request.
    return note.replace("@", "＠") if report and "receipt" in report else note


def pending_review(item):
    question = coordination.open_question(item) if item and item.get("kind") == "task" else None
    return bool(question and question.get("path_report") is True)


def reviewable(item):
    """Use the same eligibility on the write, in the guide and in the inbox."""
    if (not pending_review(item) or item["archived"] or item["status"] != "open"
            or item["next_move"] != "answer" or not item["advances"]):
        return False
    question = coordination.open_question(item)
    brief = path_brief(item)
    report = brief.get("report") if brief else None
    return bool(
        report and "answer" not in report and "withdrawn_by" not in report
        and report["question_id"] == question.get("id") and report["by"] == question.get("by")
        and all(question.get(k) == v for k, v in review_fields(brief, report).items())
    )


def independent(directory, brief):
    reviewer, _, person = directory.names(brief["reviewer"])
    return not (person and person["archived"]) and directory.names(brief["report"]["by"])[0] != reviewer


def can_work(directory, worker, brief, delegate):
    """Check the current directory, including reassigned aliases and retired actors."""
    canonical, _, person = worker
    if person and person["archived"]:
        return False
    if delegate and canonical != delegate:
        return False
    if brief:
        reviewer, _, person = directory.names(brief["reviewer"])
        if (person and person["archived"]) or canonical == reviewer:
            return False
    return True


def resumed(item, brief):
    report = (brief or {}).get("report")
    return bool(report and report.get("answer") and
                item["metadata"][PATH].get("resumed_review") == report["question_id"])


def review_holds(item, brief):
    report = brief.get("report")
    if not report:
        return False
    answer = report.get("answer")
    return bool(report.get("withdrawn_by") or not answer or (answer["choice"] != 1 and not resumed(item, brief)))


def report_time(item):
    """Find the immutable note written alongside the observation, never a later edit."""
    brief = path_brief(item)
    report = (brief or {}).get("report")
    if not report or report.get("withdrawn_by"):
        return None
    expected = review_note(review_fields(brief, report), report)
    number = item["metadata"][PATH].get("report_note")
    if type(number) is int and 1 <= number <= len(item["notes"]):
        note = item["notes"][number - 1]
        if note["text"] == expected:
            return note["at"]
    for note in reversed(item["notes"]):
        if note["text"] == expected:
            return note["at"]
    # An import can lack notes. Never silently discard an undated challenge.
    return item["updated_at"]


def require_reviewer(directory, brief, actor):
    reviewer, names, _ = directory.names(brief["reviewer"])
    if (not actor or actor not in names or directory.names(actor)[0] != reviewer
            or not independent(directory, brief)):
        raise DomainError("forbidden", "Only the named reviewer can answer this report")


def guard_condition(store, item, guard, *, proposal):
    """Check linked work against the condition at commit, after checking for replay."""
    keys = {"id", "version"}
    if proposal:
        keys.update(("reviewer", "delegate", "source_version"))
    if (item["kind"] != "task" or not isinstance(guard, dict) or set(guard) != keys
            or not isinstance(guard["id"], str) or guard["id"] not in item["advances"]):
        raise DomainError("invalid", "Use a condition guard on linked work")
    workspace = item["workspace"]
    condition = store.get(workspace, guard["id"])
    version = guard["version"]
    if version is not None and (type(version) is not int or version < 1):
        raise DomainError("invalid", "Use a positive condition version")
    if (condition["kind"] != "condition" or condition["archived"] or condition["status"] != "open"
            or (version is not None and version != condition["version"])):
        raise DomainError("conflict", "The condition changed. Review it again.")
    goal = store.get(workspace, condition["goal_id"])
    if goal["archived"] or goal["status"] != "open":
        raise DomainError("conflict", "The goal is no longer open")
    if item["project_id"]:
        team = store.get(workspace, item["project_id"])
        if team["managed_by"] or (proposal and (team["archived"] or team["status"] not in ("open", "waiting"))):
            raise DomainError("conflict", "The project changed. Review it again.")
    if proposal:
        if (item["status"] != "proposed" or condition["depends_on"] != item["depends_on"]
                or condition["scope"] != item["scope"]):
            raise DomainError("conflict", "The condition changed. Review it again.")
        brief = path_brief(item)
        if not brief:
            raise DomainError("invalid", "A path needs a test, a stop rule and a reviewer")
        directory = Directory(store, workspace)
        reviewer, _, person = directory.names(identity(guard["reviewer"], "Reviewer"))
        if reviewer != brief["reviewer"] or (person and person["archived"]):
            raise DomainError("conflict", "The reviewer changed. Check the directory.")
        if guard["delegate"] is not None:
            delegate = directory.person(identity(guard["delegate"], "Delegate"))
            target = store.get(workspace, delegate)
            if (delegate != item["delegate_id"] or delegate == reviewer or target["archived"]
                    or target["kind"] not in ("actor", "person")):
                raise DomainError("conflict", "The delegate changed. Check the directory.")


def guard_review(store, before, after, action, key, actor):
    """Keep the object under review stable across every task transition.

    Notes and ordering can change. Only the reviewer can disposition the
    submitted result. A reporter can explicitly cancel and withdraw it.
    """
    if before and before["kind"] == "task" and path_brief(before):
        if action == "cancel" and before["status"] == "proposed":
            raise DomainError("conflict", "Use dismiss to decline a proposed path")
        if before["status"] == "cancelled" and after["status"] != "cancelled" and action != "undo":
            # Follow the last transition, ignoring intervening notes and edits.
            for event, prior in store._entity_history(
                before["workspace"], before["id"], "e.action,e.before_data", -1
            ):
                if prior and json.loads(prior)["status"] != "cancelled":
                    if event == "dismiss" or json.loads(prior)["status"] == "proposed":
                        raise DomainError("conflict", "Undo the dismissal or propose a new path")
                    break
    if not pending_review(before):
        if key is not None:
            raise DomainError("conflict", "No pending review for this key")
        if pending_review(after):
            if not reviewable(after) or action != "update":
                raise DomainError("conflict", "A path review needs a new report")
            brief = path_brief(after)
            directory = Directory(store, after["workspace"])
            reviewer, _, person = directory.names(brief["reviewer"])
            if (actor != brief["report"]["by"] or directory.names(actor)[0] == reviewer
                    or (person and person["archived"])):
                raise DomainError("forbidden", "A report needs a different, active reviewer")
        return
    question = coordination.open_question(before)
    old = before["metadata"]
    if action == "cancel" and actor and actor == question.get("by") and reviewable(before):
        # Retain the observation and event history without inventing an answer.
        path = old[PATH]
        after["metadata"] = {k: v for k, v in old.items() if k != coordination.QUESTION}
        after["metadata"][PATH] = {**path, "report": {**path["report"], "withdrawn_by": actor}}
        after["next_move"] = (question.get("resume") or {}).get("next_move")
        return
    if key is None:
        mutable = {"notes", "updated_at", "version", "focus", "priority", "rank"}
        if action != "delete" and all(after.get(k) == v for k, v in before.items() if k not in mutable):
            return
        raise DomainError("conflict", "Await the named review. The reporter can cancel to withdraw it.")
    if (action != "update" or not reviewable(before)
            or key != coordination.inbox_question_key(before["workspace"], before["id"], question)):
        raise DomainError("conflict", "Read the current path review before answering")
    brief = path_brief(before)
    require_reviewer(Directory(store, before["workspace"]), brief, actor)
    updated = path_brief(after)
    answer = (updated or {}).get("report", {}).get("answer")
    if not answer or answer["by"] != actor:
        raise DomainError("invalid", "Record the named reviewer's answer")
    path = old[PATH]
    metadata = {**old, coordination.QUESTION: {**question, "answer": answer},
                PATH: {**path, "report": {**path["report"], "answer": answer}}}
    expected = {**before, "metadata": metadata, "next_move": (question.get("resume") or {}).get("next_move")}
    if answer["choice"] != 1:
        expected.update(status="waiting", waiting_on=brief["report"]["by"], stage=after["stage"])
    if any(after.get(k) != v for k, v in expected.items() if k not in {"version", "updated_at"}):
        raise DomainError("conflict", "A review can only record the answer and its disposition")
