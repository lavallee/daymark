"""Read one goal guide and suggest a contribution. No claim, vote or grant."""

from collections import Counter, defaultdict

from ..errors import DomainError

_LIMIT = 8


def _options(candidates, coverage, row):
    """Spread the short list across open conditions. Only real claims use slots."""
    available = []
    while candidates and len(available) < _LIMIT:
        _, key, condition = min(
            (
                (coverage[c["id"]], not task["delegate_id"], not c["pinned"],
                 task["priority"] or 5, key, c["id"]),
                key, c,
            )
            for key, (task, conditions) in candidates.items()
            for c in conditions
        )
        task, conditions = candidates.pop(key)
        option = row(task, condition, task["delegate_id"])
        if "signal" in option:
            answer = task["path"]["report"]["answer"]
            option["disposition"] = "continue" if answer["choice"] == 1 else "resumed"
        available.append(option)
        # A single task can cover several conditions. Count all of them for diversity.
        coverage.update(c["id"] for c in conditions)
    return available


def swarm(view, *, max_active, names, eligible_ids):
    """Rank ready linked work for the viewer, after the caller resolves identities.

    A live claim consumes one slot even when another task has higher priority or
    the claimed condition has left the frontier. A review consumes no worker slot.
    """
    if type(max_active) is not int or max_active < 1:
        raise DomainError("invalid", "max_active must be a positive integer")
    goal = view["goal"]
    closed = goal["archived"] or goal["status"] != "open"
    names = {*names, view["actor"]}
    links = defaultdict(list)
    for condition in view["conditions"]:
        for key in condition["paths"]:
            links[key].append(condition)
    # Reuse the guide's comparison of non-withdrawn claims. No majority decision.
    disputed = {m["condition_id"] for m in view["moves"] if m["kind"] == "reconcile"}

    def row(task, condition, actor):
        result = {k: task[k] for k in ("id", "title", "version")}
        result.update(condition_id=condition["id"], actor=actor)
        report = (task["path"] or {}).get("report")
        if report and not report.get("withdrawn_by"):
            result["signal"] = report["signal"]
        if condition["id"] in disputed:
            result["dissent"] = True
        return result

    tasks = {t["id"]: t for t in view["paths"] if t["id"] in links}
    active, reviews, candidates = [], [], {}
    coverage = Counter()
    held_for_review = False
    for key, task in tasks.items():
        conditions = links[key]
        anchor = min(conditions, key=lambda c: (not c["frontier"], not c["pinned"], c["id"]))
        if task["holder"]:
            active.append(row(task, anchor, task["holder"]))
            coverage.update(c["id"] for c in conditions)
            continue
        if task["status"] not in ("open", "waiting"):
            continue
        if task["invalid_path"] or task.get("review_blocked"):
            held_for_review = True
            continue
        path = task["path"] or {}
        report = path.get("report")
        question = task["question"]
        if report:
            answer = report.get("answer")
            if (task["status"] == "open" and task["next_move"] == "answer" and question
                    and not answer and not report.get("withdrawn_by")
                    and question.get("id") == report["question_id"]
                    and question.get("to") == path["reviewer"] and question.get("by") == report["by"]):
                reviews.append(row(task, anchor, path["reviewer"]))
            # An open status alone cannot prove an explicit resume after Stop or Change.
            if (report.get("withdrawn_by") or not answer
                    or (answer["choice"] != 1 and task.get("review_resumed") is not True)):
                held_for_review = True
                continue
        if (closed or key not in eligible_ids or task["status"] != "open" or not task["ready"]
                or task["next_move"] != "agent" or question is not None or task["blockers"]
                or task["held_by"] or path.get("reviewer") in names
                or (task["delegate_id"] and task["delegate_id"] not in names)):
            continue
        frontier = [c for c in conditions if c["frontier"] and not c["waiting_on"]
                    and c["state"] in ("unknown", "unmet", "partly_met")]
        if frontier:
            candidates[key] = task, frontier

    def addressed(item):
        return item["actor"] not in names, tasks[item["id"]]["priority"] or 5, item["id"]

    active.sort(key=addressed)
    reviews.sort(key=addressed)
    count = len(candidates)
    available = _options(candidates, coverage, row)
    if closed:
        state, reason = "closed", "Revisit the goal before starting more work."
    elif active and active[0]["actor"] in names:
        state, reason = "busy", "Finish or release your current claim before joining another task."
    elif reviews and reviews[0]["actor"] in names:
        state, reason = "review", "Check the evidence and answer the review in your inbox first."
    elif len(active) >= max_active:
        state, reason = "full", "Wait for a participant to finish or release a claim."
    elif available:
        state, reason = "available", "Claim the suggested task before starting work."
        if available[0].get("dissent"):
            reason = "Compare the conflicting reports before claiming an independent test."
    elif reviews:
        state, reason = "review", "The named reviewer needs to check the evidence and answer in their inbox."
    elif held_for_review:
        state, reason = "idle", "Check the report and decide whether to resume, revise or stop."
    else:
        state, reason = "idle", "Check the goal guide for blockers or propose a test for an unmet condition."

    return {
        "workspace": view["workspace"], "actor": view["actor"], "cursor": view["cursor"],
        "goal": goal, "evidence_level": "heuristic", "max_active": max_active,
        "active_count": len(active), "available_count": count, "review_count": len(reviews),
        "active": active[:_LIMIT], "available": available, "reviews": reviews[:_LIMIT],
        "pick": available[0] if state == "available" else None, "reason": reason, "state": state,
    }
