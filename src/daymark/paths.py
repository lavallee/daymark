"""A small, optional convention on ordinary tasks and their question threads.

These are participants' statements. A signal or a review is neither an
independent verification of the reference nor an assessment of a condition.
"""

from .errors import DomainError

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


def terms(test, stop, reviewer):
    return {
        "test": text(test, "Test", 1000),
        "stop": text(stop, "Stop rule", 1000),
        "reviewer": text(reviewer, "Reviewer", 200),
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
            "by": text(result.get("by"), "Reporter", 200),
            "question_id": text(result.get("question_id"), "Question ID", 128),
        }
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
                "by": text(answer.get("by"), "Respondent", 200),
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
