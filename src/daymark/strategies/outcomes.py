"""A read-only heuristic for finding a contribution to a shared outcome.

The evidence is a design analogy to research teams, not a validated measure
of impact. Use only the public outcome snapshot. Never run work, grant
authority, infer agreement or change a condition here.
"""

from __future__ import annotations

# First distinguish work one can do from work held elsewhere. Within each
# group, favour an addressed request, then the chosen bottleneck and priority.
_ORDER = {
    "review": 0, "answer": 1, "reconcile": 2, "revisit": 3, "assess": 4,
    "decide": 5, "work": 6, "person": 7, "assign": 8, "propose": 9,
    "connect": 9, "define": 10, "confirm": 11, "unblock": 12, "wait": 13,
}


def _path_action(task, viewer, deciders):
    """Return a verb, audience and reason. None means there is no live action."""
    owner = task["owner"]
    path = task["path"] or {}
    report = path.get("report") or {}
    question = task["question"]
    if task["status"] not in ("open", "waiting", "proposed"):
        return None
    if task.get("review_blocked"):
        return "revisit", owner, "The named review is no longer independent or active. Restore it or cancel to withdraw."
    if task["invalid_path"]:
        return "revisit", None, "Inspect the incomplete path record before acting."
    if question is not None:
        if report and report.get("question_id") == question.get("id"):
            return "review", owner, "Check the result against the test and stop rule. Answer in the inbox."
        return "answer", owner, "An unanswered question holds the next move. Use its current inbox key."
    if task.get("project_closed"):
        return "revisit", owner, "The project has closed. Check whether this task still belongs here."
    if task["status"] == "proposed":
        # A proposal has no worker until accepted. A lead is not permission.
        decider = viewer if viewer in deciders else deciders[0] if len(deciders) == 1 else None
        return "decide", decider, "Check the terms, then accept or dismiss the proposal."
    if task["status"] == "waiting":
        if report.get("answer") and owner == report["by"]:
            return "revisit", owner, "Read the review before explicitly resuming, finishing or cancelling this path."
        return "wait", owner, "Check the named wait before resuming."
    if task["blockers"]:
        return "unblock", None, "Resolve the open dependencies first."
    if "active_children" in task["held_by"]:
        return "unblock", None, "Start with the unfinished child tasks."
    if "claimed_elsewhere" in task["held_by"]:
        return "wait", task["holder"], "Another participant holds a live claim."
    if not task["ready"]:
        return "wait", owner, "The start or next occurrence has not arrived."
    if report:
        if report.get("withdrawn_by"):
            return "revisit", owner, "The prior report was withdrawn. Review the test before starting another round."
        answer = report.get("answer")
        if not answer:
            return "revisit", None, "The report has no matching review. Check its thread."
        if task.get("review_resumed"):
            return "work", owner, "This round was resumed after review. Check the terms and record a fresh result."
        if answer.get("choice") == 3:
            return "revisit", owner, "The reviewer advised stopping. Record the disposition before more work."
        if answer.get("choice") == 2:
            return "revisit", owner, "The reviewer advised changing course. Compare a different test."
        return "revisit", owner, "Read the review, then record what changes or what to test next."
    if task["next_move"] in ("person", "answer"):
        return "person", owner, "The next move calls for a person or an answer."
    if not owner:
        return "assign", None, "Name a worker or claim the ready task before starting."
    if path:
        return "work", owner, "Run the agreed test, then report the result to the reviewer."
    return "work", owner, "The task is ready. Record the result against this condition."


def guide(snapshot, actor, names, *, overview=False):
    """Summarise across goals without returning evidence bodies for every goal."""
    common = {"workspace": snapshot["workspace"], "cursor": snapshot["cursor"],
              "actor": actor, "evidence_level": "heuristic"}
    rows = []
    for facts in snapshot["outcomes"]:
        ranked = _moves(facts, actor, names, snapshot["deciders"])
        moves = [move for _, move in ranked]
        first = moves[0] if moves else None
        if not overview:
            return {**common, **facts, "moves": moves, "next": first}
        if first:
            key = (*ranked[0][0], facts["goal"]["id"])
            rows.append((key, {
                "goal": facts["goal"], "next": first, "other_moves": len(moves) - 1,
                "unlinked_count": len(facts["unlinked"]),
                "conditions_count": len(facts["conditions"]),
                "needs_comparison": any(move["kind"] == "reconcile" for move in moves),
            }))
    return {**common, "goals": [row for _, row in sorted(rows, key=lambda pair: pair[0])]}


def _moves(snapshot, actor, names, deciders):
    """Suggest moves for a participant while keeping other people's waits visible."""
    goal = snapshot["goal"]
    tasks = {t["id"]: t for t in snapshot["paths"]}
    ranked = []

    def offer(kind, reason, condition=None, task=None, who=None):
        mine = who in names
        # A pending decision with a restricted audience never becomes a
        # general invitation by virtue of sharing a name with a decider.
        if kind == "decide":
            mine = actor in deciders
        held = kind in {"wait", "unblock"} or (
            kind == "decide" and bool(deciders) and not mine
        )
        audience = 0 if mine else 1 if not who else 2
        rank = (held, audience, not (condition or {}).get("pinned"), _ORDER[kind],
                (task or {}).get("priority") or 5, (task or {}).get("id", ""))
        ranked.append((rank, {
            "kind": kind, "condition_id": (condition or {}).get("id"),
            "task_id": (task or {}).get("id"), "actor": who, "mine": mine,
            "summary": (task or condition or goal)["title"], "reason": reason,
        }))

    if not goal["archived"] and goal["status"] == "open":
        required = [c for c in snapshot["conditions"] if c["state"] != "dropped"]
        unlinked = snapshot["unlinked"]
        if not required:
            context = f"Consider the {len(unlinked)} existing tasks. " if unlinked else ""
            offer("define", context + "Name one observable condition that would convince an independent reviewer.")
        outstanding = {c["id"] for c in required if c["state"] != "met"}
        for c in required:
            paths = [tasks[i] for i in c["paths"]]
            new_reports = set(c.get("reports_since_assessed", []))
            finished = set(c.get("finished_since_assessed", []))
            fresh = finished | {t["id"] for t in paths if t["id"] in new_reports
                                and t["status"] in ("completed", "cancelled")}
            active = [t for t in paths if t["status"] in ("open", "waiting", "proposed")]
            signals = {
                ((t["path"] or {}).get("report") or {}).get("signal")
                for t in paths
                if not ((t["path"] or {}).get("report") or {}).get("withdrawn_by")
            }
            if {"supports", "against"} <= signals and (active or fresh):
                offer("reconcile", "Reports disagree. Compare the references and choose a test that distinguishes them.", c)
            elif fresh:
                reason = ("New reports need assessment. Check supporting and contrary evidence." if new_reports
                          else "Work finished. Check the evidence before changing this condition.")
                offer("assess", reason, c)
            if c["waiting_on"] and c["state"] != "met" and not outstanding.issuperset(c["waiting_on"]):
                offer("unblock", "Resolve the prerequisites outside this goal first.", c)
            for task in active:
                action = _path_action(task, actor, deciders)
                kind, who, reason = action
                if not c["frontier"] and kind not in ("review", "answer", "revisit"):
                    if c["state"] == "met":
                        offer("revisit", "Already assessed as met. Check whether this work still belongs here.", c, task)
                    continue
                offer(kind, reason, c, task, who)
            if c["frontier"] and not active and not fresh:
                if any(not t["managed_by"] for t in unlinked):
                    offer("connect", "Check the unlinked work below. Link an existing task if it fits, or propose a test.", c)
                else:
                    offer("propose", "Propose a small test, a reason to stop and someone to check the result.", c)
        if outstanding and not ranked:
            offer("unblock", "Review the dependencies. None of the remaining conditions can advance.")
        elif required and not ranked:
            offer("confirm", "Check the outcome with its stakeholders before explicitly closing this goal.")

    return sorted(ranked, key=lambda pair: pair[0])
