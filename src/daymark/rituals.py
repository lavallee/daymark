"""System-generated rituals (S1): daily opening, daily close, and periodic maintenance.

Rituals read only public views through ``Tasks``; they never touch SQLite directly
and never auto-commit decisions without explicit caller intent.
"""

from __future__ import annotations

from datetime import datetime

from .coordination import open_question
from .models import day_offset, normalize_now


def daily_opening(tasks, date=None, *, for_actor=None, limit=8) -> dict:
    """Today's accepted actions, capacity check, decision batch, and due nudges."""
    now = tasks.now()
    day = tasks.day_show(date)
    # An answer is the next action on a report. Do not also present that task
    # to the worker with a one-click completion action in the daily opening.
    ready_items = [
        t for t in tasks.ready(limit=max(limit * 4, 40))
        if not (open_question(t) or {}).get("path_report")
    ]

    today_actions = []
    for item in ready_items:
        due = item.get("deadline")
        plan = item.get("planned")
        is_focus = item.get("focus") is not None
        is_due_or_overdue = bool(due and day_offset(due, now) <= 0)
        is_planned_today = bool(plan and day_offset(plan, now) <= 0)
        if is_focus or is_due_or_overdue or is_planned_today:
            today_actions.append(item)
    if not today_actions:
        today_actions = ready_items[:limit]
    else:
        today_actions = today_actions[:limit]

    inbox = tasks.inbox(for_actor)
    proposed = tasks.find(status="proposed", limit=20)
    waiting_all = tasks.find(status="waiting", limit=200)
    due_nudges = []
    for item in waiting_all:
        wd = item.get("waiting_detail") or {}
        if wd.get("next_nudge") and day_offset(wd["next_nudge"], now) <= 0:
            due_nudges.append({
                "id": item["id"],
                "title": item["title"],
                "waiting_on": item.get("waiting_on"),
                "nudge_count": wd.get("nudge_count", 0),
                "next_nudge": wd["next_nudge"],
            })

    return {
        "ritual": "opening",
        "date": day["date"],
        "day": day,
        "today_actions": today_actions,
        "decisions": inbox["to_answer"],
        "to_do": inbox["to_do"],
        "proposals": [{"id": p["id"], "title": p["title"]} for p in proposed],
        "due_nudges": due_nudges,
    }


def daily_close(tasks, date=None, *, record_note=False, op=None) -> dict:
    """Summarize what closed, moved, or stayed blocked on a day; optionally record to day-YYYY-MM-DD."""
    day = tasks.day_show(date)
    target_date = day["date"]
    all_tasks = tasks.engine.list(*tasks._ws, kind="task")
    completed_today = []
    actual_logged = 0
    for item in all_tasks:
        comp = item.get("completed_at")
        if item["status"] == "completed" and comp and comp[:10] == target_date:
            completed_today.append({
                "id": item["id"],
                "title": item["title"],
                "actual_duration_minutes": item.get("actual_duration_minutes"),
                "estimate_minutes": item.get("estimate_minutes"),
            })
            actual_logged += item.get("actual_duration_minutes") or 0

    still_waiting = [
        {"id": x["id"], "title": x["title"], "waiting_on": x.get("waiting_on")}
        for x in all_tasks
        if not x["archived"] and x["status"] == "waiting"
    ]
    still_open_planned = [t for t in day["tasks"] if t["status"] in ("open", "waiting")]

    receipt = (
        f"Daily close {target_date}: {len(completed_today)} completed "
        f"({actual_logged}m logged), {len(still_open_planned)} planned remaining, "
        f"{len(still_waiting)} waiting."
    )
    recorded_day = None
    if record_note:
        recorded_day = tasks.day_set(target_date, note=receipt, op=op)

    return {
        "ritual": "close",
        "date": target_date,
        "completed": completed_today,
        "actual_minutes_logged": actual_logged,
        "planned_remaining": still_open_planned,
        "waiting": still_waiting,
        "receipt": receipt,
        "recorded_day_id": recorded_day["id"] if recorded_day else None,
    }


def maintenance(tasks, *, stale_days=14) -> dict:
    """Periodic maintenance: stale commitments, due nudges, projects without a next action, and reassessments."""
    now = normalize_now(tasks.now())
    all_tasks = [t for t in tasks.engine.list(*tasks._ws, kind="task") if not t["archived"]]
    stale = []
    due_nudges = []
    for item in all_tasks:
        if item["status"] not in ("open", "waiting"):
            continue
        age_days = (now - datetime.fromisoformat(item["updated_at"])).days
        if age_days >= stale_days:
            stale.append({
                "id": item["id"],
                "title": item["title"],
                "status": item["status"],
                "age_days": age_days,
            })
        wd = item.get("waiting_detail") or {}
        if item["status"] == "waiting" and wd.get("next_nudge") and day_offset(wd["next_nudge"], now) <= 0:
            due_nudges.append({
                "id": item["id"],
                "title": item["title"],
                "waiting_on": item.get("waiting_on"),
                "nudge_count": wd.get("nudge_count", 0),
            })

    ready_ids = {r["id"] for r in tasks.ready(limit=1000)}
    projects_without_next = []
    for proj in tasks.engine.list(*tasks._ws, kind="project"):
        if proj["archived"] or proj["status"] not in ("open", "waiting"):
            continue
        members = [t for t in all_tasks if t.get("project_id") == proj["id"] and t["status"] in ("open", "waiting")]
        if members and not any(t["id"] in ready_ids for t in members):
            projects_without_next.append({"id": proj["id"], "title": proj["title"], "open_count": len(members)})

    # ``explore`` names conditions at its top level, one list across every goal.
    exploration = tasks.explore()
    flagged = set(exploration.get("to_reassess", []))
    to_reassess = [
        {"goal_id": cond["goal_id"], "id": cond["id"], "title": cond["title"],
         "finished_since_assessed": cond.get("finished_since_assessed", [])}
        for cond in exploration.get("conditions", [])
        if cond["id"] in flagged
    ]

    return {
        "ritual": "maintenance",
        "stale_days": stale_days,
        "stale": stale,
        "due_nudges": due_nudges,
        "projects_without_next_action": projects_without_next,
        "to_reassess": to_reassess,
    }
