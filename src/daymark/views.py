"""Derived, read-only views: what is ready, what the days ahead hold, and why.

Every rule here is deterministic and stated once, so an item cannot be ready in
one view and missing from another. Nothing in this module writes.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import sqlite3
from collections import deque
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import cursors, plans
from .models import DomainError, Temporal, day_offset, normalize_now, start_has_arrived
from .store import STALE, canonical

LIVE = ("proposed", "open", "waiting")
DONE = ("completed", "cancelled")


LIST_FIELDS = (
    "id",
    "kind",
    "title",
    "status",
    "version",
    "priority",
    "scope",
    "next_move",
    "planned",
    "deadline",
    "earliest_start",
    "latest_target",
    "waiting_on",
    "waiting_detail",
    "focus",
    "estimate_minutes",
    "actual_duration_minutes",
    "project_id",
    "parent_id",
    "milestone_id",
    "milestone",
    "type",
    "stage",
    "assignee_id",
    "delegate_id",
)
# Scheduling and checklist facts for a task card. Detail bodies stay with show.
CARD_FIELDS = LIST_FIELDS + (
    "created_at", "updated_at", "checklist", "advances", "depends_on", "recurrence", "context_ids",
    "claimed_by", "claim_until",
)


def task_card(item):
    return {key: item.get(key) for key in CARD_FIELDS}


def _is_past(temporal, now):
    value = Temporal.model_validate(temporal)
    return value.is_before(now)


def claim_holder(item, now) -> str | None:
    """The live claim owner, or None when unclaimed or the claim has lapsed."""
    if item["claimed_by"] and normalize_now(item["claim_until"]) > now:
        return item["claimed_by"]
    return None


def whose_move(item, *, project=None, now=None) -> dict | None:
    """Derive whose move a live task is: actor, role and reason.

    Precedence: open question, proposal decision, explicit wait, live claim,
    explicit next_move (person/answer/agent), delegate (doer), then assignee
    (accountable). Returns None for non-tasks, archived or finished work.
    """
    if item.get("kind") != "task" or item.get("archived") or item.get("status") in (*DONE, "parked"):
        return None
    from . import coordination

    question = coordination.open_question(item)
    if question:
        return {"actor": question.get("to"), "role": "answer", "reason": "question"}
    lead = project.get("assignee_id") if isinstance(project, dict) else None
    assignee = item.get("assignee_id")
    delegate = item.get("delegate_id")
    owner = assignee or lead
    if item.get("status") == "proposed":
        return {"actor": owner, "role": "decide", "reason": "proposal"}
    if item.get("status") == "waiting":
        return {"actor": item.get("waiting_on"), "role": "wait", "reason": "waiting"}
    holder = claim_holder(item, normalize_now(now))
    if holder:
        return {"actor": holder, "role": "claim", "reason": "claimed"}
    move = item.get("next_move")
    if move == "person":
        return {"actor": owner, "role": "person", "reason": "next_move"}
    if move == "answer":
        return {"actor": owner, "role": "answer", "reason": "next_move"}
    if move == "agent":
        return {"actor": delegate or assignee, "role": "agent", "reason": "next_move"}
    if delegate:
        return {"actor": delegate, "role": "delegate", "reason": "delegate"}
    if assignee:
        return {"actor": assignee, "role": "assignee", "reason": "assignee"}
    return None


def _usable(store):
    """False when there is nothing stored yet; refuse a schema this code cannot read."""
    if not store._has_schema():
        return False
    if not store._current():
        raise DomainError("conflict", STALE)
    return True


def _id_pages(store, ids):
    # Each query binds the workspace once, then one variable for each ID.
    available = store.db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - 1
    size = max(1, min(500, available))
    for start in range(0, len(ids), size):
        yield ids[start : start + size]


def _statuses(store, workspace, ids):
    """Status per ID. An archived entity reads as cancelled: shelved work blocks nothing."""
    found, ids = {}, sorted(set(ids))
    for chunk in _id_pages(store, ids):
        rows = store.db.execute(
            "SELECT id,CASE WHEN archived THEN 'cancelled' ELSE status END FROM daymark_entities WHERE workspace=? AND id IN ({})".format(
                ",".join("?" * len(chunk))
            ),
            (workspace, *chunk),
        )
        found.update(dict(rows))
    return found


def _parents_with_live_children(store, workspace):
    return {
        row[0]
        for row in store.db.execute(
            "SELECT DISTINCT r.target_id FROM daymark_refs r JOIN daymark_entities e "
            "ON e.workspace=r.workspace AND e.id=r.source_id WHERE r.workspace=? "
            "AND r.field='parent_id' AND e.kind='task' AND e.archived=0 "
            "AND e.status IN ('open','waiting')",
            (workspace,),
        )
    }


def urgency(item, now) -> tuple:
    """Sort key and a short human reason. Hard deadlines outrank intentions."""
    deadline = day_offset(item["deadline"], now) if item["deadline"] else None
    planned = day_offset(item["planned"], now) if item["planned"] else None
    target = day_offset(item["latest_target"], now) if item["latest_target"] else None
    if item["deadline"] and _is_past(item["deadline"], now):
        late = max(1, -deadline)
        bucket, when, why = 0, deadline, f"overdue {late}d" if deadline < 0 else "overdue"
    elif deadline == 0:
        bucket, when, why = 1, 0, "due today"
    elif planned is not None and planned <= 0:
        bucket, when = 2, planned
        why = "planned today" if planned == 0 else f"planned {-planned}d ago"
    elif deadline is not None and deadline <= 7:
        bucket, when, why = 3, deadline, f"due in {deadline}d"
    elif target is not None and target <= 7:
        bucket, when = 4, target
        why = f"target in {target}d" if target >= 0 else f"target passed {-target}d ago"
    else:
        soonest = min((x for x in (deadline, planned, target) if x is not None), default=None)
        bucket, when = 5, soonest if soonest is not None else 10**6
        if soonest is None:
            why = "no date"
        elif soonest == deadline:
            why = f"due in {deadline}d"
        elif soonest == planned:
            why = f"planned in {planned}d"
        else:
            why = f"target in {target}d"
    # The person's own ordering outranks every computed one.
    focus = item["focus"]
    key = (0 if focus else 1, focus or 0, bucket, when, item["priority"] or 5)
    return (*key, item["created_at"], item["id"]), why


def why(item, now=None) -> str:
    return urgency(item, normalize_now(now))[1]


def blockers(store, workspace, item) -> list[str]:
    """Dependencies that are not yet completed or cancelled."""
    statuses = _statuses(store, workspace, item["depends_on"])
    return [ref for ref in item["depends_on"] if statuses.get(ref) not in DONE]


def in_scope(item, scope) -> bool:
    """``None`` matches everything, ``""`` only unscoped items, a name only that scope."""
    return scope is None or (item["scope"] or "") == scope


def ready(store, workspace, *, now=None, limit=50, owner=None, next_move=None, scope=None, context=None, project=None, brief=False, projection=None, claimant=None):
    """Open tasks that can be acted on now, most pressing first.

    A task is ready when it is open and unarchived, its earliest start has
    arrived (for a repeating task, also its planned day), every dependency is completed, cancelled or archived, it has no open
    or waiting child task (work the leaves, not the container), and nobody else holds a live
    claim. ``owner`` keeps that owner's own claims in the result. ``next_move``
    narrows to "person", "answer" or "agent"; unset moves match none of them.
    ``scope`` narrows to one scope, or with ``""`` to items that have none.
    Tasks the person has put in focus come first, in their order.
    """
    check_task_projection(projection, brief)
    _check_ready_query(limit, next_move, scope, project)
    now = normalize_now(now)
    return _read_ready(store, workspace, now, owner, next_move, scope, context=context, project=project,
                       limit=limit, brief=brief, projection=projection, claimant=claimant)


def check_task_projection(projection, brief):
    if projection not in (None, "entity", "card") or (brief and projection is not None):
        raise DomainError("invalid", "Choose full entities, task cards, or brief summaries")


def _check_ready_query(limit, next_move, scope, project):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise DomainError("invalid", "Limit must be between 1 and 1000")
    if next_move not in (None, "person", "answer", "agent"):
        raise DomainError("invalid", "next_move must be person, answer or agent")
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    if project is not None and (not isinstance(project, str) or not 1 <= len(project) <= 128):
        raise DomainError("invalid", "Project must be a nonempty entity ID of at most 128 characters")


def _readiness_reasons(item, now, owner, *, blocked, has_children):
    """Facts that keep a task out of an unfiltered ready list for this actor."""
    if item["archived"]:
        yield "archived"
    if item["status"] != "open":
        yield item["status"]
    if has_children:
        yield "active_children"
    if not start_has_arrived(item["earliest_start"], now):
        yield "future_start"
    if item["recurrence"] and item["planned"] and day_offset(item["planned"], now) > 0:
        yield "future_round"
    if blocked:
        yield "dependencies"
    holder = claim_holder(item, now)
    if holder is not None and holder != owner:
        yield "claimed_elsewhere"


# Only these fields affect eligibility or order. Reading a queue of ten
# thousand tasks should not materialize ten thousand descriptions and note
# trails. The full records for the selected page are fetched at the end.
_READY_FIELDS = (
    "earliest_start",
    "planned",
    "recurrence",
    "claimed_by",
    "claim_until",
    "deadline",
    "latest_target",
    "priority",
    "focus",
    "created_at",
    "next_move",
    "scope",
)


def _task_fields(store, workspace, statuses, fields, *, next_move=None, scope=None, context=None, project=None, deadlines=False):
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    marks = ",".join("?" * len(statuses))
    base = (
        " FROM daymark_entities WHERE workspace=? AND kind='task' AND archived=0 "
        f"AND status IN ({marks})"
    )
    args = [workspace, *statuses]
    for kind, field, target in (("context", "context_ids", context), ("project", "project_id", project)):
        if target is None:
            continue
        if not isinstance(target, str) or not 1 <= len(target) <= 128:
            raise DomainError("invalid", f"{kind.capitalize()} must be a nonempty entity ID")
        found = store.db.execute("SELECT kind FROM daymark_entities WHERE workspace=? AND id=?",
                                 (workspace, target)).fetchone()
        if not found or found[0] != kind:
            raise DomainError("not_found", f"{kind.capitalize()} not found in this workspace",
                              [f"List available {kind}s with daymark find --kind {kind}."])
        base += (" AND id IN (SELECT source_id FROM daymark_refs "
                 "WHERE workspace=? AND field=? AND target_id=?)")
        args.extend((workspace, field, target))
    base_args = tuple(args)
    paths = ",".join(f"'$.{field}'" for field in fields)
    query = f"SELECT id,status,json_extract(data,{paths})" + base
    if next_move is not None:
        query += " AND json_extract(data,'$.next_move')=?"
        args.append(next_move)
    if scope is not None:
        query += " AND coalesce(json_extract(data,'$.scope'),'')=?"
        args.append(scope)
    if deadlines:
        query += " AND json_extract(data,'$.deadline') IS NOT NULL"
    try:
        rows = store.db.execute(query, args)
    except sqlite3.OperationalError as exc:
        # JSON functions were optional on older SQLite builds. The ordinary
        # entity representation remains a supported source for embedded users.
        if "no such function: json_extract" not in str(exc):
            raise
        for (data,) in store.db.execute("SELECT data" + base, base_args):
            item = json.loads(data)
            if deadlines and not item.get("deadline"):
                continue
            if (next_move is None or item["next_move"] == next_move) and in_scope(item, scope):
                yield {key: item[key] for key in ("id", "status", "archived", *fields)}
        return
    for id, status, values in rows:
        yield {
            "id": id,
            "status": status,
            "archived": False,
            **dict(zip(fields, json.loads(values))),
        }


def ready_record(item, now):
    """Project one eligible task for a bounded read, including its ordering reason."""
    fields = (
        "id",
        "scope",
        "next_move",
        "deadline",
        "planned",
        "latest_target",
        "earliest_start",
        "priority",
        "claimed_by",
        "claim_until",
    )
    record = {key: item[key] for key in fields}
    if item.get("estimate_minutes") is not None:
        record["estimate_minutes"] = item["estimate_minutes"]
    contexts = item.get("context_ids") or []
    if contexts:
        record["context_ids"] = contexts[:3]
        if len(contexts) > 3:
            record["more_contexts"] = len(contexts) - 3
    title = item["title"]
    record.update(kind="task", status="open", version=item["version"],
                  title=title[:160] + ("…" if len(title) > 160 else ""), why=why(item, now))
    if not claim_holder(item, now):
        record.update(claimed_by=None, claim_until=None)
    return record


def _entity_previews(store, workspace, ids):
    """Fetch bounded titles and small indexed facts, preserving note trails inside SQLite."""
    found = {}
    encoding = store._text_encoding()
    for chunk in _id_pages(store, ids):
        marks = ",".join("?" * len(chunk))
        table = f" FROM daymark_entities WHERE workspace=? AND id IN ({marks})"
        try:
            rows = store.db.execute(
                "SELECT id,status,version,substr(CAST(json_extract(data,'$.title') AS BLOB),1,644),"
                "json_extract(data,'$.context_ids'),json_extract(data,'$.estimate_minutes')" + table,
                (workspace, *chunk),
            )
            for id, status, version, title, contexts, estimate in rows:
                found[id] = {"title": title.decode(encoding, errors="ignore")[:161], "status": status,
                             "version": version, "context_ids": json.loads(contexts or "[]"),
                             "estimate_minutes": estimate}
        except sqlite3.OperationalError as exc:
            if "no such function: json_extract" not in str(exc):
                raise
            for id, status, version, raw in store.db.execute("SELECT id,status,version,data" + table, (workspace, *chunk)):
                item = json.loads(raw)
                found[id] = {"title": item["title"][:161], "status": status, "version": version,
                             "context_ids": item.get("context_ids", []),
                             "estimate_minutes": item.get("estimate_minutes")}
    return found


def _ready_summaries(store, workspace, top, now, project=None):
    details = _entity_previews(store, workspace, [item["id"] for item in top])
    records = [ready_record({**item, **details[item["id"]]}, now) for item in top]
    if project is not None:
        for row in records:
            row["project_id"] = project
    return records


def blocker_previews(store, workspace, blocked):
    """Name the first five unresolved prerequisites in the task's own dependency order."""
    selected = blocked[:5]
    found = _entity_previews(store, workspace, selected)
    rows = []
    for id in selected:
        if id not in found:
            rows.append({"id": id, "status": "missing"})
            continue
        task = found[id]
        rows.append({"id": id, "title": task["title"][:160], "status": task["status"],
                     **({"truncated": True} if len(task["title"]) > 160 else {})})
    return rows


def blocker_cycle(store, workspace, item, *, held):
    """Return one short, verified circular wait leading back to this live task.

    This is a bounded detail-view diagnostic. The queue's readiness rule does
    not depend on whether this search finds a witness.
    """
    if not held or item["kind"] != "task" or item["archived"] or item["status"] not in ("open", "waiting"):
        return None
    start = item["id"]
    seen = {start}
    queue = deque([(start, [])])
    # Bound candidate index entries before joining entity state, including
    # inbound references of other kinds. No entity JSON crosses this query.
    sql = """
        SELECT 'prerequisite', e.id FROM (
            SELECT target_id FROM daymark_refs
            WHERE workspace=? AND source_id=? AND field='depends_on' ORDER BY target_id LIMIT 8
        ) r JOIN daymark_entities e ON e.workspace=? AND e.id=r.target_id
        WHERE e.kind='task' AND e.archived=0 AND e.status IN ('open','waiting')
        UNION ALL
        SELECT 'child', e.id FROM (
            SELECT source_id,field FROM daymark_refs
            WHERE workspace=? AND target_id=? ORDER BY source_id,field LIMIT 8
        ) r JOIN daymark_entities e ON e.workspace=? AND e.id=r.source_id
        WHERE r.field='parent_id' AND e.kind='task' AND e.archived=0 AND e.status IN ('open','waiting')
    """
    while queue:
        node, path = queue.popleft()
        for relation, other in store.db.execute(sql, (workspace, node, workspace) * 2):
            step = {"relation": relation, "id": other}
            if other == start:
                return [*path, step]
            if len(path) < 5 and len(seen) < 20 and other not in seen:
                seen.add(other)
                queue.append((other, [*path, step]))
    return None


def _readiness_links(store, workspace):
    # An unfinished (or missing) target blocks its source. Select only the
    # affected source IDs; a dense graph need not materialize every edge.
    rows = store.db.execute(
        "SELECT DISTINCT r.source_id FROM daymark_entities source JOIN daymark_refs r "
        "ON r.workspace=source.workspace AND r.source_id=source.id AND r.field='depends_on' "
        "LEFT JOIN daymark_entities target ON target.workspace=r.workspace AND target.id=r.target_id "
        "WHERE source.workspace=? AND source.kind='task' AND source.status='open' AND source.archived=0 "
        "AND coalesce(target.archived,0)=0 AND coalesce(target.status,'') NOT IN (?,?)",
        (workspace, *DONE),
    )
    blocked = {id for (id,) in rows}
    return blocked, _parents_with_live_children(store, workspace)


def _is_ready(item, now, owner, blocked, containers):
    return not any(
        _readiness_reasons(
            item, now, owner, blocked=item["id"] in blocked, has_children=item["id"] in containers
        )
    )


def inbox_ready(candidates, tasks, lookup, now, owner):
    """Apply readiness to inbox candidates from the local or HTTP entity view."""
    containers = {task["parent_id"] for task in tasks
                  if task["status"] in ("open", "waiting") and not task["archived"]}
    statuses = {}

    def finished(id):
        if id not in statuses:
            target = lookup(id)
            # Same rule as ready: only a finished status unblocks; a missing or archived dependency still blocks.
            statuses[id] = target is not None and target["status"] in DONE
        return statuses[id]

    def order(item):
        deadline = item["deadline"]
        due = Temporal.model_validate(deadline).local().astimezone(UTC) if deadline else None
        return item["priority"] or 5, due is None, due, item["id"]

    return sorted(
        (item for item in candidates if not any(_readiness_reasons(
            item, now, owner, blocked=any(not finished(id) for id in item["depends_on"]),
            has_children=item["id"] in containers,
        ))),
        key=order,
    )


def _worker_candidates(store, workspace, claimant, items):
    """Keep the ordinary queue intact. A test needs a worker distinct from its reviewer."""
    from . import paths
    from .participants import Directory

    directory = Directory(store, workspace)
    worker = None
    projects = {}
    for item in items:
        if paths.PATH not in item["metadata"]:
            yield item
            continue
        if project_id := item["project_id"]:
            if project_id not in projects:
                projects[project_id] = store.get(workspace, project_id)
            project = projects[project_id]
            if project["managed_by"] or project["archived"] or project["status"] not in ("open", "waiting"):
                continue
        brief = paths.path_brief(item)
        worker = worker or directory.names(claimant)
        if brief and paths.can_work(directory, worker, brief, item["delegate_id"]):
            report = brief.get("report")
            if not report or (report.get("answer") or {}).get("choice") == 1 or paths.resumed(item, brief):
                yield item


def _read_ready(store, workspace, now, owner, next_move, scope, *, limit, brief=False, context=None, project=None, projection=None, claimant=None):
    """Rank projected fields and hydrate the selected page inside the same read snapshot."""
    with store._lock:
        if not _usable(store):
            if project is not None:
                raise DomainError("not_found", "Project not found in this workspace")
            return []
        with store._transaction(write=False):
            blocked, containers = _readiness_links(store, workspace)
            fields = _READY_FIELDS + (("metadata", "delegate_id", "project_id") if claimant is not None else ())
            items = _task_fields(
                store, workspace, ("open",), fields, next_move=next_move, scope=scope, context=context, project=project
            )
            eligible = (item for item in items if _is_ready(item, now, owner, blocked, containers))
            if claimant is not None:
                eligible = _worker_candidates(store, workspace, claimant, eligible)
            top = heapq.nsmallest(limit, eligible, key=lambda item: urgency(item, now)[0])
            if brief:
                return _ready_summaries(store, workspace, top, now, project)
            fields = {"fields": CARD_FIELDS} if projection == "card" else {}
            full = _fetch(store, workspace, (item["id"] for item in top), **fields)
            return [full[item["id"]] for item in top]


def explain_ready(store, workspace, *, now=None, limit=20, owner=None, next_move=None, scope=None, context=None, project=None):
    """The ready page and a census of live tasks held back within the selected filters."""
    _check_ready_query(limit, next_move, scope, project)
    now = normalize_now(now)
    result = {"ready": [], "ready_count": 0, "held_count": 0, "reasons": {},
              "filters": {"move": next_move, "scope": scope, **({"context": context} if context is not None else {})}}
    if project is not None:
        result["filters"]["project"] = project

    def eligible(items, blocked, containers):
        for item in items:
            if item["status"] != "open":
                # The person must decide or resume before other gates matter.
                reasons = [item["status"]]
            else:
                reasons = list(_readiness_reasons(
                    item, now, owner, blocked=item["id"] in blocked,
                    has_children=item["id"] in containers,
                ))
            if not reasons:
                result["ready_count"] += 1
                yield item
                continue
            result["held_count"] += 1
            for code in reasons:
                group = result["reasons"].setdefault(code, {"count": 0, "examples": []})
                group["count"] += 1
                examples = group["examples"]
                if len(examples) < 3 or item["id"] < examples[-1]:
                    examples.append(item["id"])
                    examples.sort()
                    del examples[3:]

    with store._lock:
        if not _usable(store):
            if project is not None:
                raise DomainError("not_found", "Project not found in this workspace")
            return result
        with store._transaction(write=False):
            blocked, containers = _readiness_links(store, workspace)
            items = _task_fields(store, workspace, LIVE, _READY_FIELDS,
                                 next_move=next_move, scope=scope, context=context, project=project)
            top = heapq.nsmallest(limit, eligible(items, blocked, containers),
                                  key=lambda item: urgency(item, now)[0])
            result["ready"] = _ready_summaries(store, workspace, top, now, project)
    return result


def _agenda_bucket(item, now, days, *, deadlines=False):
    if item["status"] == "proposed":
        return "proposed", None
    deadline = day_offset(item["deadline"], now) if item["deadline"] else None
    planned = day_offset(item["planned"], now) if not deadlines and item["planned"] else None
    if item["deadline"] and _is_past(item["deadline"], now):
        return "overdue", None
    if not deadlines and item["status"] == "waiting":
        return "waiting", None
    if deadline == 0 or (planned is not None and planned <= 0):
        return "today", None
    ahead = [x for x in (deadline, planned) if x is not None and 0 < x <= days]
    if ahead:
        source = item["deadline"] if deadline == min(ahead) else item["planned"]
        return "upcoming", Temporal.model_validate(source).local().date().isoformat()
    return None, None


def _end_of_day(day, zone):
    """Last instant on or before the civil day, including a repeated or skipped midnight."""
    wall = datetime.combine(day, time.max, zone)
    early, late = sorted(wall.replace(fold=fold).astimezone(UTC) for fold in (0, 1))
    if late.astimezone(zone).date() <= day:
        return late
    # The wall day ended in a forward clock jump. Its two possible offsets
    # bracket the transition even when a whole civil day was skipped.
    while late - early > timedelta.resolution:
        middle = early + (late - early) // 2
        if middle.astimezone(zone).date() <= day:
            early = middle
        else:
            late = middle
    return early


def _local_deadline_bucket(item, now, zone, first, through, last_instant):
    deadline = Temporal.model_validate(item["deadline"])
    if deadline.date:
        # A civil deadline represents its entire originating day. Keep
        # overlapping dates visible without manufacturing a cutoff hour.
        key = deadline.date.isoformat()
        if deadline.is_before(now):
            bucket = "overdue"
        else:
            origin = ZoneInfo(deadline.timezone)
            last_date = last_instant.astimezone(origin).date()
            overlaps = deadline.date <= last_date
            if overlaps and deadline.date < last_date:
                # A date-line move can skip a whole originating calendar date.
                overlaps = _end_of_day(deadline.date, origin).astimezone(origin).date() == deadline.date
            bucket = "civil_dates" if overlaps else None
        return bucket, key, (1, key, deadline.timezone, item["id"])
    instant = deadline.at.astimezone(UTC)
    if instant > last_instant:
        return None, None, (0, instant, item["id"])
    day = instant.astimezone(zone).date()
    if instant < now:
        bucket = "overdue"
    elif day == first:
        bucket = "today"
    elif day <= through:
        bucket = "upcoming"
    else:
        bucket = None
    return bucket, day.isoformat(), (0, instant, item["id"])


def watch_state(item) -> str:
    """What a banked task watches in a linked record: its status, or a condition's assessment."""
    if item is None:
        return "missing"
    if item.get("archived"):
        return "cancelled"
    if item.get("kind") == "condition" and item.get("status") != "cancelled":
        return f"condition:{item.get('condition')}"
    return item["status"]


def bank_links(item) -> list[str]:
    """The records a banked task is tied to: what it depends on, advances, or was banked about."""
    bank = item.get("bank") or {}
    return sorted({*item["depends_on"], *item["advances"], *bank.get("about", [])})


def _banked_sql(project=None):
    return (
        "FROM daymark_entities WHERE workspace=? AND kind='task' AND archived=0 "
        "AND status='parked' AND json_extract(data,'$.bank') IS NOT NULL"
    )


def banked_count(store, workspace, scope=None) -> int:
    """How many tasks are banked. The only thing the working views say about the bank."""
    if scope is None:
        try:
            return store.db.execute("SELECT count(*) " + _banked_sql(), (workspace,)).fetchone()[0]
        except sqlite3.OperationalError as exc:
            if "no such function: json_extract" not in str(exc):
                raise
    return sum(1 for x in _banked_rows(store, workspace) if in_scope(x, scope))


def _banked_rows(store, workspace):
    try:
        rows = store.db.execute("SELECT data " + _banked_sql(), (workspace,)).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such function: json_extract" not in str(exc):
            raise
        rows = store.db.execute(
            "SELECT data FROM daymark_entities WHERE workspace=? AND kind='task' AND archived=0 AND status='parked'",
            (workspace,),
        ).fetchall()
    found = (json.loads(data) for (data,) in rows)
    return [x for x in found if x.get("bank")]


# -- awaiting triage: captured work nobody has decided on yet (decision A32)

INTAKE = "daymark.intake"


def awaiting_triage(item, created_parked=False) -> bool:
    """Whether a task is a capture still waiting for a decision. The one definition.

    A live, unbanked, parked task in a project awaits triage when it sits in the
    project's ``triage`` stage, or sits on no stage and ``intake`` captured it and no
    ``triage`` disposition has been recorded since. ``created_parked`` stands in for
    the intake record on a capture written before that record existed: it says the
    task's create event wrote it parked, on no stage or in ``triage``. That is what
    ``intake`` wrote; ``add`` creates open work or work on a named stage, and ``park``
    is always a later update. A generic ``create`` of a parked, stage-less task looks
    the same and is counted too. A parked task a person shelved with ``park`` was
    never a capture and is not here.
    """
    if item["kind"] != "task" or item["archived"] or item["status"] != "parked":
        return False
    if item.get("bank") or not item.get("project_id"):
        return False
    if item.get("stage"):
        return item["stage"] == "triage"
    flag = triage_flag(item)
    return bool(created_parked) if flag is None else flag


def intake_record(item) -> dict:
    """The capture record ``intake`` wrote, or an empty one.

    The record is ordinary metadata that any writer can replace, so every reader takes it
    through here: anything that is not an object says nothing, and must not break a view.
    """
    metadata = item.get("metadata")
    record = metadata.get(INTAKE) if isinstance(metadata, dict) else None
    return record if isinstance(record, dict) else {}


def triage_flag(item):
    """What the intake record says: True while undecided, False once decided or never queued, None when it says nothing."""
    flag = intake_record(item).get("untriaged")
    return flag if isinstance(flag, bool) else None


def _captured_at_create(after) -> bool:
    """Whether a create event wrote what ``intake`` writes: parked, on no stage or in triage."""
    return after.get("status") == "parked" and after.get("stage") in (None, "triage")


_PARKED_TASKS = " FROM daymark_entities e WHERE e.workspace=? AND e.kind='task' AND e.archived=0 AND e.status='parked'"
# One pass over the parked tasks answers both questions the working views ask about them
# (how many are banked, which await triage). SQLite hands back only the five facts the
# definition reads, so no task record is parsed in Python on the way to a count.
# {scope} adds the scope only when the caller filters by it.
_PARKED_FACTS = (
    "SELECT e.id, e.version, "
    "json_extract(e.data,'$.bank','$.stage','$.project_id','$.metadata.\"daymark.intake\".untriaged'{scope})"
    + _PARKED_TASKS
)
# The create events of every unmarked candidate, in one statement however many there are.
_CAPTURED_AT_CREATE = (
    "SELECT ev.entity_id FROM daymark_events ev WHERE ev.workspace=? AND ev.action='create' "
    "AND ev.entity_id IN (SELECT value FROM json_each(?)) "
    "AND json_extract(ev.after_data,'$.status','$.stage') IN ('[\"parked\",null]','[\"parked\",\"triage\"]')"
)


def _has_json(store) -> bool:
    """Whether this SQLite has its JSON functions. A build without them takes the slower path."""
    try:
        store.db.execute("SELECT json_extract('{}','$.a') FROM json_each('[]')").fetchall()
    except sqlite3.OperationalError as exc:
        if "json" not in str(exc):
            raise
        return False
    return True


def _parked_facts(store, workspace, scope=None, project=None):
    """``(banked, ids)``: how many parked tasks are banked, and which await triage. In a read transaction.

    ``project`` narrows the triage answer only. The event log is read once, for the stage-less
    tasks whose intake record says nothing and that have changed since they were created.
    """
    if not _has_json(store):
        banked = sum(1 for x in _banked_rows(store, workspace) if in_scope(x, scope))
        return banked, _untriaged_without_json(store, workspace, scope, project, records=False)
    rows = store.db.execute(_PARKED_FACTS.format(scope="" if scope is None else ",'$.scope'"), (workspace,)).fetchall()
    banked, waiting, unmarked = 0, [], []
    verdicts = {}  # Many tasks share the same few facts; the definition is asked once for each.
    for id, version, text in rows:
        verdict = verdicts.get(text)
        if verdict is None:
            verdict = verdicts[text] = _parked_verdict(json.loads(text), scope, project)
        if verdict == "banked":
            banked += 1
        elif verdict == "waiting":
            waiting.append(id)
        elif verdict == "unmarked":
            # The record says nothing: a capture only if it was created as one. A task still at
            # version 1 is what its create wrote, so it answers without the event log.
            (waiting if version == 1 else unmarked).append(id)
    if unmarked:
        created = {id for (id,) in store.db.execute(_CAPTURED_AT_CREATE, (workspace, json.dumps(unmarked)))}
        waiting.extend(id for id in unmarked if id in created)
    return banked, waiting


def _parked_verdict(facts, scope, project) -> str:
    """Where one parked task's facts put it: ``banked``, ``waiting``, ``unmarked`` (ask its create event) or ``no``."""
    bank, stage, project_id, flag, *item_scope = facts
    if item_scope and (item_scope[0] or "") != scope:
        return "no"
    if bank:
        return "banked"
    if project is not None and project_id != project:
        return "no"
    item = {
        "kind": "task", "archived": False, "status": "parked", "bank": bank, "project_id": project_id,
        "stage": stage, "metadata": {INTAKE: {"untriaged": flag}},
    }
    if awaiting_triage(item):
        return "waiting"
    return "unmarked" if awaiting_triage(item, created_parked=True) else "no"


def parked_counts(store, workspace, scope=None) -> tuple[int, int]:
    """``(banked, untriaged)``: all the working views say about parked work, from one pass."""
    banked, waiting = _parked_facts(store, workspace, scope)
    return banked, len(waiting)


def _untriaged(store, workspace, scope=None, project=None, *, records=False):
    """IDs of the tasks awaiting triage, or the records oldest capture first. In a read transaction."""
    if records and not _has_json(store):
        return _untriaged_without_json(store, workspace, scope, project, records=True)
    ids = _parked_facts(store, workspace, scope, project)[1]
    if not records or not ids:
        return ids
    rows = store.db.execute(
        "SELECT data FROM daymark_entities WHERE workspace=? AND id IN (SELECT value FROM json_each(?))",
        (workspace, json.dumps(ids)),
    )
    return sorted((json.loads(data) for (data,) in rows), key=lambda x: (x["created_at"], x["id"]))


def _untriaged_without_json(store, workspace, scope, project, *, records):
    """The same answer on an SQLite built without its JSON functions: parse in Python, one event query per batch."""
    items = [json.loads(data) for (data,) in store.db.execute("SELECT e.data" + _PARKED_TASKS, (workspace,))]
    items = [x for x in items if (project is None or x.get("project_id") == project) and in_scope(x, scope)]
    untouched = {x["id"] for x in items if x["version"] == 1 and _captured_at_create(x)}
    legacy = [
        x["id"] for x in items
        if not x.get("stage") and triage_flag(x) is None and x["id"] not in untouched
    ]
    created = set()
    for start in range(0, len(legacy), 500):
        batch = legacy[start:start + 500]
        rows = store.db.execute(
            "SELECT entity_id, after_data FROM daymark_events WHERE workspace=? AND action='create' "
            f"AND entity_id IN ({','.join('?' * len(batch))})",
            (workspace, *batch),
        )
        created.update(id for id, after in rows if after and _captured_at_create(json.loads(after)))
    found = [x for x in items if awaiting_triage(x, x["id"] in created or x["id"] in untouched)]
    return sorted(found, key=lambda x: (x["created_at"], x["id"])) if records else [x["id"] for x in found]


def capture_source(item):
    """Where a capture came from, as ``intake --source`` recorded it, or None.

    ``intake`` keeps the text in its record. A capture from 0.13.0 or earlier has it
    only as the project's ``source`` field value, when the project declared one.
    """
    for found in (intake_record(item).get("source"), (item.get("values") or {}).get("source")):
        if isinstance(found, str) and found:
            return found
    return None


def capture_owners(store, workspace, text) -> list[str]:
    """IDs of the live tasks captured from exactly this source text. Call inside a read transaction.

    An intake source is a label, not a kernel source reference: nothing makes it unique,
    so this can return several. The caller decides what more than one means. Archived and
    cancelled tasks are left out: a label on finished work must not shadow the live one.
    """
    base = "SELECT data FROM daymark_entities WHERE workspace=? AND kind='task' AND archived=0 AND status<>'cancelled'"
    args = [workspace]
    if text.isascii() and text.isprintable() and '"' not in text and "\\" not in text:
        # Stored JSON holds such text verbatim, so a substring test spares parsing every other task.
        base += " AND instr(data, ?)>0"
        args.append(text)
    try:
        rows = store.db.execute(
            base + " AND (json_extract(data,'$.metadata.\"daymark.intake\".source')=? "
            "OR json_extract(data,'$.values.source')=?)",
            (*args, text, text),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such function: json" not in str(exc):
            raise
        rows = store.db.execute(base, args).fetchall()
    return sorted(item["id"] for item in (json.loads(data) for (data,) in rows) if capture_source(item) == text)


def triage_queue(store, workspace, *, now=None, scope=None, project=None):
    """The captures awaiting triage, oldest first: what to decide on, and how long each has waited.

    A read. Each row is the identity of one capture (``id``, ``title``, ``project_id``,
    ``type``, ``source``, ``stage``, ``version``, ``created_at``) and ``age_days``, the whole days since capture.
    """
    now = normalize_now(now)
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    if project is not None and not isinstance(project, str):
        raise DomainError("invalid", "Project must be an ID")
    with store._lock:
        if not _usable(store):
            return []
        with store._transaction(write=False):
            if project is not None and store._project(workspace, project) is None:
                raise DomainError("not_found", "Project not found")
            rows = _untriaged(store, workspace, scope, project, records=True)
    return [
        {
            "id": item["id"],
            "title": item["title"],
            "project_id": item["project_id"],
            "type": item.get("type"),
            "source": capture_source(item),
            "stage": item.get("stage"),
            "version": item["version"],
            "created_at": item["created_at"],
            "age_days": max(0, (now - normalize_now(item["created_at"])).days),
        }
        for item in rows
    ]


def untriaged_count(store, workspace, scope=None) -> int:
    """How many captures await triage. The working views say this and nothing more about them."""
    return parked_counts(store, workspace, scope)[1]


def _instant(value):
    """An event or record timestamp as an aware instant, or None when it does not parse."""
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _bank_baseline(store, workspace, item):
    """Where the task's current bank record starts: ``(seq, None)`` for the event of its
    latest bank or keep, or ``(0, instant)`` when no local event wrote that record.

    A record that arrived by sync has no local event, so the record's own time (when it
    was kept, else when it was banked) is the baseline: only local events after it count.
    Without that fallback every older local event, creation included, would look like a
    change since banking.
    """
    rows = store.db.execute(
        "SELECT seq, after_data FROM daymark_events WHERE workspace=? AND entity_id=? ORDER BY seq DESC",
        (workspace, item["id"]),
    ).fetchall()
    baseline = 0
    for seq, after in rows:
        data = json.loads(after) if after else None
        if not data or data.get("bank") != item["bank"]:
            break
        baseline = seq
    if baseline:
        return baseline, None
    record = item["bank"]
    return 0, _instant(record.get("checked_at") or record["since"])


def _state_changes(store, workspace, ref, baseline) -> list[str]:
    """The watched states a linked record moved through after ``baseline``, in order. Empty if none.

    Every state-changing event counts, so a task done and then reopened is still a change.
    """
    seq, mark = baseline
    moved = []
    rows = store.db.execute(
        "SELECT before_data, after_data, created_at FROM daymark_events "
        "WHERE workspace=? AND entity_id=? AND seq>? ORDER BY seq",
        (workspace, ref, seq),
    ).fetchall()
    for before, after, created_at in rows:
        if mark is not None:
            at = _instant(created_at)
            if at is None or at <= mark:
                continue
        was = watch_state(json.loads(before)) if before else "missing"
        now_state = watch_state(json.loads(after)) if after else "missing"
        if was != now_state:
            moved += [was, now_state] if not moved else [now_state]
    return moved


def bank(store, workspace, *, now=None, due=False, scope=None, project=None):
    """Banked tasks, oldest first, each with why it is due for another look (if it is).

    Due is by event, never by a default timer: the recheck date has come, or something
    the task is tied to has changed state since it was banked or last kept.
    """
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    now = normalize_now(now)
    with store.read_snapshot():
        if not _usable(store):
            return []
        out = []
        states = {}

        def state(ref):
            if ref not in states:
                try:
                    states[ref] = watch_state(store.get(workspace, ref))
                except DomainError:
                    states[ref] = "missing"
            return states[ref]

        for item in sorted(_banked_rows(store, workspace), key=lambda x: (x["bank"]["since"], x["id"])):
            if not in_scope(item, scope) or (project is not None and item["project_id"] != project):
                continue
            bank_state = item["bank"]
            reasons = []
            after = bank_state.get("recheck_after")
            # A date is a day, so it is due from the start of that day; a time is due at that instant.
            if after and start_has_arrived(after, now):
                reasons.append("recheck date has passed")
            seen = bank_state.get("watching") or {}
            baseline = None
            for ref in bank_links(item):
                if ref not in seen:
                    reasons.append(f"{ref} was linked after banking ({state(ref)})")
                    continue
                if baseline is None:
                    baseline = _bank_baseline(store, workspace, item)
                moved = _state_changes(store, workspace, ref, baseline)
                if not moved and seen[ref] != state(ref):
                    # Sync push writes records without events: fall back to the saved state.
                    moved = [seen[ref], state(ref)]
                if moved:
                    reasons.append(f"{ref} changed since the last look ({moved[0]} to {moved[-1]}; now {state(ref)})")
            if due and not reasons:
                continue
            out.append({**item, "due_because": reasons})
        return out


def bank_pick(store, workspace, *, now=None, fit=None, scope=None, project=None, move=None, limit=5):
    """The best banked candidates for spare capacity. Reads only; claiming is a separate act.

    The ``time-fit`` strategy keeps tasks whose own estimate fits ``fit`` minutes (a task with
    no estimate does not fit), and priority orders them: most important first, oldest first.
    """
    if move not in (None, "agent", "person"):
        raise DomainError("invalid", "Move must be agent or person")
    if fit is not None and (type(fit) is not int or not 1 <= fit <= 1440):
        raise DomainError("invalid", "Fit must be minutes between 1 and 1440")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise DomainError("invalid", "Limit must be between 1 and 200")
    now = normalize_now(now)
    items = [x for x in bank(store, workspace, now=now, scope=scope, project=project)
             if move is None or x.get("next_move") == move]
    if fit is not None:
        from .strategies import Advice, Snapshot
        from .strategies import get as strategy

        view = Snapshot(now=now, timezone="UTC", ready=tuple(items), open=(), waiting=(), proposed=())
        advice = Advice(picks=items)
        strategy("time-fit").apply(view, advice, {"minutes": fit})
        items = advice.picks
    items.sort(key=lambda x: (x.get("priority") or 9, x["created_at"], x["id"]))
    return items[:limit]


def agenda(store, workspace, *, now=None, days=7, scope=None, context=None, deadlines=False, day_zone=None):
    """The shape of the days ahead: what is late, due, planned, waiting or proposed.

    Each task appears at most once. With deadlines=True, only open and waiting
    tasks with hard deadlines qualify for overdue, today or upcoming (keyed by
    the deadline's local date), independently of readiness.
    """
    if type(days) is not int or not 0 <= days <= 366:
        raise DomainError("invalid", "Days must be between 0 and 366")
    now = normalize_now(now)
    out = {"overdue": [], "today": [], "upcoming": {}}
    zone = None
    if day_zone is not None:
        try:
            zone = ZoneInfo(day_zone)
            first = now.astimezone(zone).date()
            through = first + timedelta(days=days)
            last_instant = _end_of_day(through, zone)
        except (OSError, ZoneInfoNotFoundError, TypeError, ValueError, OverflowError):
            raise DomainError("invalid", "Choose an IANA timezone and a representable agenda date window") from None
        deadlines = True
        out.update(civil_dates={}, window={
            "timezone": day_zone, "from": first.isoformat(), "through": through.isoformat(),
            "as_of": now.isoformat(),
        })
        if scope is not None:
            out["window"]["scope"] = scope
        if context is not None:
            out["window"]["context"] = context
    if not deadlines:
        out.update(waiting=[], proposed=[], later_or_undated=0, banked=0, untriaged=0)
    statuses = ("open", "waiting") if deadlines else LIVE
    fields = ("deadline", "created_at") if deadlines else _READY_FIELDS
    with store._lock:
        if not _usable(store):
            return out
        with store._transaction(write=False):
            if not deadlines:
                out["banked"], out["untriaged"] = parked_counts(store, workspace, scope)
            shown = []
            for item in _task_fields(
                store, workspace, statuses, fields, scope=scope, context=context, deadlines=deadlines
            ):
                if zone is not None:
                    bucket, day, order = _local_deadline_bucket(item, now, zone, first, through, last_instant)
                else:
                    bucket, day = _agenda_bucket(item, now, days, deadlines=deadlines)
                if bucket is None:
                    if not deadlines:
                        out["later_or_undated"] += 1
                    continue
                if zone is None:
                    order = (day_offset(item["deadline"], now), item["created_at"], item["id"]) if deadlines else urgency(item, now)[0]
                shown.append((order, item["id"], bucket, day))
            projection = {"fields": LIST_FIELDS + ("context_ids",)} if zone is not None else {}
            full = _fetch(store, workspace, (id for _, id, _, _ in shown), **projection)
            for _, id, bucket, day in sorted(shown):
                if bucket in {"upcoming", "civil_dates"}:
                    out[bucket].setdefault(day, []).append(full[id])
                else:
                    out[bucket].append(full[id])
    out["upcoming"] = dict(sorted(out["upcoming"].items()))
    return out


def activity(store, workspace, *, after=None, limit=20):
    """Return a bounded page of workspace changes in chronological order.

    Without a cursor, start at the most recent page. With a cursor, return only
    later events. The page and its head share one SQLite read transaction.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise DomainError("invalid", "Activity limit must be between 1 and 100")
    saved = after if isinstance(after, str) else None
    if after is not None:
        after = cursors.cursor_number(after)
    with store._lock:
        if not _usable(store):
            if saved:
                if after or saved != cursors.checkpoint(store, workspace, 0):
                    raise cursors.mismatch()
                return {"events": [], "cursor": 0, "head": 0, "checkpoint": saved}
            if after:
                raise DomainError("conflict", "Cursor is ahead of this empty workspace")
            return {"events": [], "cursor": 0, "head": 0}
    with store._transaction(write=False):
        head = store.head(workspace)
        if saved and saved != cursors.checkpoint(store, workspace, after):
            raise cursors.mismatch()
        if after is not None and after > head:
            raise DomainError(
                "conflict",
                "Cursor is ahead of this workspace. Read activity again without a cursor.",
            )
        if after is None:
            # Imported histories may have gaps, so counting backwards from the
            # head cursor is not equivalent to selecting the last N events.
            previous = store.db.execute(
                "SELECT seq FROM daymark_event_cursors WHERE workspace=? "
                "ORDER BY seq DESC LIMIT 1 OFFSET ?",
                (workspace, limit),
            ).fetchone()
            after = previous[0] if previous else 0
        items = _activity_items(store, workspace, after, limit)
        cursor = items[-1]["seq"] if items else after
        page = {"events": items, "cursor": cursor, "head": head}
        if saved:
            page["checkpoint"] = cursors.checkpoint(store, workspace, cursor) if items else saved
        return page


def _activity_items(store, workspace, after, limit):
    # Compare inside SQLite. A page of small edits on a task with several
    # megabytes of notes must not send every pair of full snapshots to Python.
    try:
        rows = store.db.execute(
            """SELECT c.seq,e.created_at,e.action,e.entity_id,e.actor,
                    json_extract(coalesce(e.after_data,e.before_data),'$.kind','$.title'),
                    CASE WHEN e.action='note' AND json_array_length(e.after_data,'$.notes')>0
                         THEN json_extract(e.after_data,
                             '$.notes['||(json_array_length(e.after_data,'$.notes')-1)||']') END,
                    CASE WHEN e.before_data IS NOT NULL AND e.after_data IS NOT NULL
                          AND (e.action!='note' OR coalesce(json_array_length(e.after_data,'$.notes'),0)=0)
                         THEN (SELECT json_group_array(k.key) FROM json_each(e.after_data) k
                               WHERE k.key NOT IN ('version','updated_at')
                               AND k.value IS NOT json_extract(e.before_data,'$.'||k.key)) END
               FROM daymark_event_cursors c JOIN daymark_events e ON e.seq=c.event_seq
               WHERE c.workspace=? AND c.seq>? ORDER BY c.seq LIMIT ?""",
            (workspace, after, limit),
        )
    except sqlite3.OperationalError as exc:
        if "no such function" not in str(exc) and "no such table: json_each" not in str(exc):
            raise
        return _activity_without_json(store, workspace, after, limit)
    result = []
    for seq, at, action, id, actor, entity, note, changed in rows:
        kind, title = json.loads(entity)
        item = {
            "seq": seq,
            "at": at,
            "action": action,
            "id": id,
            "kind": kind,
            "title": title or "",
            "actor": actor,
        }
        if note is not None:
            item["note"] = json.loads(note)
        if changed is not None:
            item["changed"] = sorted(json.loads(changed))
        result.append(item)
    return result


def _activity_without_json(store, workspace, after, limit):
    # Older SQLite builds can still read the identical page. Decode a single
    # before/after pair at a time to keep memory independent of page length.
    items = []
    for _ in range(limit):
        page = store.events(workspace, after=after, limit=1)
        if not page:
            break
        event = page[0]
        before, end = event["before_data"], event["after_data"]
        entity = end or before
        after = event["seq"]
        item = {
            "seq": after,
            "at": event["created_at"],
            "action": event["action"],
            "id": event["entity_id"],
            "kind": entity["kind"],
            "title": entity.get("title", ""),
            "actor": event["actor"],
        }
        if event["action"] == "note" and end and end.get("notes"):
            item["note"] = end["notes"][-1]
        elif before and end:
            item["changed"] = sorted(
                key
                for key in end
                if key not in {"version", "updated_at"} and before.get(key) != end[key]
            )
        items.append(item)
    return items


def _context_links(store, workspace, id, field, *json_fields):
    """Read only the fields used in a related record's context summary."""
    base = (
        " FROM daymark_refs r JOIN daymark_entities e ON "
        "e.workspace=r.workspace AND e.id=r.source_id WHERE r.workspace=? AND "
        "r.target_id=? AND r.field=? ORDER BY e.id"
    )
    base_fields = ("id", "kind", "status", "archived")
    columns = ",".join("e." + name for name in base_fields)
    if json_fields:
        columns += "," + ",".join(f"json_extract(e.data,'$.{name}')" for name in json_fields)
    args = (workspace, id, field)
    fields = (*base_fields, *json_fields)
    try:
        rows = store.db.execute("SELECT " + columns + base, args)
    except sqlite3.OperationalError as exc:
        if "no such function: json_extract" not in str(exc):
            raise
        for (raw,) in store.db.execute("SELECT e.data" + base, args):
            item = json.loads(raw)
            yield {name: item[name] for name in fields}
        return
    for row in rows:
        yield dict(zip(fields, row))


def resume_effects(item, now):
    """Calendar consequences of resuming this visible waiting task at the read instant."""
    if item["kind"] != "task" or item["status"] != "waiting" or item["archived"]:
        return {}
    lifts_start = not start_has_arrived(item["earliest_start"], now)
    return {"if_resumed_now": {
        "earliest_start": "clear" if lifts_start else "preserve",
        "active_reminders": "cancel" if lifts_start else "preserve",
        "deadline": "preserve",
    }}


def _task_trail(store, workspace, item, *, start=None):
    """Walk one generation backwards from the live task or a particular receipt."""
    expected = canonical(item)
    for action, op, actor, before, after in store._entity_history(
        workspace, item["id"], "e.action,e.operation_id,e.actor,e.before_data,e.after_data", -1
    ):
        if start is not None and op != start:
            continue
        start = None
        if not before or not store._same_materialized_state(after, expected):
            break
        yield action, op, actor, before, after
        expected = before


def accepted_check(store, workspace, item, brief, *, trail=None):
    """An open task with imported metadata alone cannot authorize a runner handoff."""
    from .paths import path_brief

    if trail is None:
        trail = _task_trail(store, workspace, item)
    for action, _, _, before, after in trail:
        if action == "accept":
            original = json.loads(after)
            terms = path_brief(original)
            return (json.loads(before)["status"] == "proposed" and original["status"] == "open"
                    and all(original.get(k) == item[k] for k in (
                        "title", "project_id", "advances", "delegate_id",
                    )) and bool(terms)
                    and all(terms[k] == brief[k] for k in ("test", "stop", "reviewer")))
    return False


def _recorded_return(store, workspace, key, base, saved, current):
    """Check the actual actions, member receipts and original reservation."""
    from . import exchange, paths

    rows = saved.get("results")
    if saved.get("committed") is not True or not isinstance(rows, list) or len(rows) != 3:
        return False
    for i, action in enumerate(("note", "release", "update")):
        row = rows[i]
        if (not isinstance(row, dict) or row.get("ok") is not True
                or row.get("operation_id") != f"{base}:{i}:{action}"
                or not isinstance(row.get("result"), dict) or row["result"].get("id") != key):
            return False
    original = rows[-1]["result"]
    brief = paths.path_brief(original)
    report = (brief or {}).get("report", {})
    record = report.get("receipt")
    if (not record or exchange.return_key(record) != base or not paths.reviewable(original)
            or original.get("claimed_by") is not None):
        return False
    if current is not None:
        visible = paths.path_brief(current)
        latest = (visible or {}).get("report", {})
        expected = {k: v for k, v in latest.items() if k not in ("answer", "withdrawn_by")}
        if (brief != {**visible, "report": expected} or original["title"] != current["title"]
                or current.get("created_at") != original["created_at"]):
            return False
    last = rows[-1]["operation_id"]
    trail = _task_trail(store, workspace, current or original, start=None if current else last)
    update = next((row for row in trail if row[1] == last), None)
    events = (update, next(trail, None), next(trail, None))
    if not all(events):
        return False
    worker = report["by"]
    question = original["metadata"]["daymark.question"]
    steps = (
        ("update", {"next_move": "answer", "metadata": original["metadata"]}),
        ("release", {"owner": worker, "require_live": True}),
        ("note", {"author": worker, "text": paths.review_note(question, report)}),
    )
    for row, event, (verb, fields) in zip(reversed(rows), events, steps):
        action, op, actor, before, after = event
        if (action != verb or actor != worker or op != row["operation_id"]
                or after != canonical(row["result"])):
            return False
        prior = json.loads(before)
        _, member = store._receipt(workspace, op, verb, {"id": key, **fields}, prior["version"])
        if canonical(member) != after:
            return False
    # The last iteration read the assignment immediately before the note.
    terms = paths.path_brief(prior)
    return bool(terms and prior["claimed_by"] == worker and prior["status"] == "open"
                and prior["next_move"] == "agent" and not prior["archived"]
                and all(terms[k] == brief[k] for k in ("test", "stop", "reviewer"))
                and exchange.offered(prior, terms, record["offerSource"])["id"] == record["offerId"]
                and accepted_check(store, workspace, prior, terms, trail=trail))


def recorded_return(store, workspace, key, base, saved, *, current=None):
    """Sparse restores may be readable while missing evidence of the handoff."""
    try:
        return _recorded_return(store, workspace, key, base, saved, current)
    except (KeyError, TypeError, AttributeError, ValueError):
        return False


def _receipt_check(store, workspace, item):
    """Verify the local record only. Authentication and the artifact are separate checks."""
    from . import exchange, paths

    report = (paths.path_brief(item) or {}).get("report", {})
    if "receipt" not in report:
        return {}
    base = exchange.return_key(report["receipt"])
    saved = store.receipt(workspace, base) or {}
    return {"receipt_verified": recorded_return(store, workspace, item["id"], base, saved, current=item)}


def context(store, workspace, id, *, history=10, now=None, owner=None, actor=None):
    """One entity with what surrounds it: blockers, dependents, children, reminders, history."""
    now = normalize_now(now)
    with store._lock:
        if not _usable(store):
            raise DomainError("not_found", "Entity not found")
    with store._transaction(write=False):
        item = store.get(workspace, id)

        statuses = _statuses(store, workspace, item["depends_on"])
        events = store._entity_history(
            workspace, id, "e.action,e.created_at,e.operation_id,e.actor", history
        ).fetchall()
        blocked = [ref for ref in item["depends_on"] if statuses.get(ref) not in DONE]
        children = list(_context_links(store, workspace, id, "parent_id", "title"))
        readiness = {}
        move_info = {}
        if item["kind"] == "task":
            active = [x["id"] for x in children if x["kind"] == "task"
                      and not x["archived"] and x["status"] in ("open", "waiting")]
            reasons = list(_readiness_reasons(item, now, owner, blocked=blocked, has_children=active))
            readiness = {"readiness": {"ready": not reasons, "reasons": reasons, "active_children": active}}
            if cycle := blocker_cycle(store, workspace, item, held=blocked or active):
                readiness["readiness"]["cycle"] = cycle
            project = store.get(workspace, item["project_id"]) if item.get("project_id") else None
            move_info = {"whose_move": whose_move(item, project=project, now=now)}
        return {
            **({"decision_access": store.decision_access(workspace, actor)}
               if actor is not None and item["status"] == "proposed" else {}),
            "entity": item,
            "review_token": store._review_token(workspace, id),
            **(_receipt_check(store, workspace, item) if item["kind"] == "task" else {}),
            **readiness,
            **move_info,
            **resume_effects(item, now),
            "blocked_by": blocked,
            **({"blockers": blocker_previews(store, workspace, blocked)} if blocked else {}),
            "dependents": [x["id"] for x in _context_links(store, workspace, id, "depends_on") if x["status"] in LIVE],
            "children": [
                {"id": x["id"], "title": x["title"], "status": x["status"]}
                for x in children
            ],
            "reminders": [
                {"id": x["id"], "scheduled_at": x["scheduled_at"], "state": x["reminder_state"]}
                for x in _context_links(store, workspace, id, "task_id", "scheduled_at", "reminder_state")
            ],
            "history": [
                {"action": row[0], "at": row[1], "operation_id": row[2], "actor": row[3]}
                for row in events
            ],
        }


_COUNT_FIELDS = ("ready", "overdue", "today", "next_7_days", "waiting", "proposed")


def _count_for_summary(item, counts, now, owner, links):
    """Count this task's agenda bucket and return its canonical readiness."""
    bucket, _ = _agenda_bucket(item, now, 7)
    if bucket:
        counts["next_7_days" if bucket == "upcoming" else bucket] += 1
    ready = _is_ready(item, now, owner, *links)
    if ready:
        counts["ready"] += 1
    return ready


def summary(store, workspace, *, now=None, scope=None, owner=None, context=None):
    """Counts for a one-glance orientation."""
    now = normalize_now(now)
    counts = dict.fromkeys(_COUNT_FIELDS, 0)
    fields = ("earliest_start", "planned", "recurrence", "claimed_by", "claim_until", "deadline")
    with store._lock:
        if not _usable(store):
            return counts
        with store._transaction(write=False):
            links = _readiness_links(store, workspace)
            for item in _task_fields(store, workspace, LIVE, fields, scope=scope, context=context):
                _count_for_summary(item, counts, now, owner, links)
    return counts


def memory_preview(id, title, scope):
    fact = {"id": id, "title": title[:160] + ("…" if len(title) > 160 else "")}
    if scope:
        fact["scope"] = scope
    return fact


def _orientation_memories(store, workspace, scope=None):
    # Apply the same exact scope and ID order as find before taking the page.
    base = " FROM daymark_entities WHERE workspace=? AND kind='memory' AND archived=0"
    where = " AND coalesce(json_extract(data,'$.scope'),'')=?" if scope is not None else ""
    args = (workspace, scope) if scope is not None else (workspace,)
    try:
        rows = store.db.execute(
            "SELECT id,substr(CAST(json_extract(data,'$.title') AS BLOB),1,644),"
            "json_extract(data,'$.scope')" + base + where + " ORDER BY id LIMIT 6", args,
        )
        encoding = store._text_encoding()
        facts = [memory_preview(id, title.decode(encoding, errors="ignore"), saved_scope)
                 for id, title, saved_scope in rows]
    except sqlite3.OperationalError as exc:
        if "no such function: json_extract" not in str(exc):
            raise
        facts = []
        for (raw,) in store.db.execute("SELECT data" + base + " ORDER BY id", (workspace,)):
            item = json.loads(raw)
            if in_scope(item, scope):
                facts.append(memory_preview(item["id"], item["title"], item["scope"]))
                if len(facts) == 6:
                    break
    return facts[:5], facts[4]["id"] if len(facts) > 5 else None


def orientation(store, workspace, *, now=None, owner=None, scope=None):
    """Five ready records, five fact previews and exact counts from a single snapshot."""
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    now = normalize_now(now)
    counts = dict.fromkeys(_COUNT_FIELDS, 0)
    result = {"summary": counts, "ready": [], "memories": [], "next_memory": None,
              "as_of": now.isoformat(), "banked": 0, "untriaged": 0}
    if scope is None:
        result.update(activity_cursor=0, activity_checkpoint=cursors.checkpoint(store, workspace, 0))
    else:
        result["scope"] = scope
    with store._lock:
        if not _usable(store):
            return result
        with store._transaction(write=False):
            result["banked"], result["untriaged"] = parked_counts(store, workspace, scope)
            links = _readiness_links(store, workspace)
            items = _task_fields(store, workspace, LIVE, _READY_FIELDS, scope=scope)
            eligible = (item for item in items if _count_for_summary(item, counts, now, owner, links))
            top = heapq.nsmallest(5, eligible, key=lambda item: urgency(item, now)[0])
            result["ready"] = _ready_summaries(store, workspace, top, now)
            result["memories"], result["next_memory"] = _orientation_memories(store, workspace, scope)
            if scope is None:
                result["activity_cursor"] = store.head(workspace)
                result["activity_checkpoint"] = cursors.checkpoint(store, workspace, result["activity_cursor"])
    return result


# -- projects and goals: one pass over preloaded records, then pure roll-ups

LIVE_WORK = ("open", "waiting")


def _status(item) -> str | None:
    """A dependency's effective status; archived reads as cancelled."""
    if item is None:
        return None
    return "cancelled" if item["archived"] else item["status"]


def _fetch(store, workspace, ids, *, fields=()) -> dict:
    found, ids = {}, sorted(set(ids))
    for chunk in _id_pages(store, ids):
        marks = ",".join("?" * len(chunk))
        table = f" FROM daymark_entities WHERE workspace=? AND id IN ({marks})"
        args = (workspace, *chunk)
        if fields:
            paths = ",".join(f"'$.{key}'" for key in fields)
            try:
                rows = store.db.execute(f"SELECT id,json_extract(data,{paths})" + table, args)
                found.update((id, dict(zip(fields, json.loads(raw), strict=True))) for id, raw in rows)
                continue
            except sqlite3.OperationalError as error:
                if "no such function: json_extract" not in str(error):
                    raise
        for id, raw in store.db.execute("SELECT id,data" + table, args):
            item = json.loads(raw)
            found[id] = {key: item.get(key) for key in fields} if fields else item
    return found


def _summary(items, decls) -> dict:
    """Counts, progress, effort, span and number-field sums for a set of items."""
    counted = [x for x in items if x["status"] != "cancelled"]
    done = sum(1 for x in counted if x["status"] == "completed")
    dates = [x.get("plan") or plans.plan_dates(x) for x in items]
    starts = [d["start"] for d in dates if d["start"]]
    ends = [d["end"] for d in dates if d["end"]]
    by_status = {}
    for item in items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    sums = {}
    for field in decls.values():
        if field["type"] == "number":
            numbers = [
                x["values"][field["id"]]
                for x in counted
                if isinstance(x["values"].get(field["id"]), (int, float))
                and not isinstance(x["values"][field["id"]], bool)
            ]
            if numbers:
                sums[field["id"]] = sum(numbers)
    estimates = [x["estimate_minutes"] for x in counted if x["estimate_minutes"]]
    return {
        "total": len(items),
        "by_status": by_status,
        "done": done,
        "percent_done": (100 * done) // len(counted) if counted else 0,
        "estimate_minutes": sum(estimates) if estimates else None,
        "start": min(starts, default=None),
        "end": max(ends, default=None),
        "sums": sums,
    }


def _value_warning(field, value, people):
    if field["type"] in {"option", "options"}:
        allowed = {o["id"] for o in field["options"]}
        chosen = value if isinstance(value, list) else [value]
        if not all(isinstance(x, str) and x in allowed for x in chosen):
            return "option_removed"
        if (field["type"] == "options") != isinstance(value, list):
            return "value_mismatch"
        return None
    expected = {
        "text": lambda v: isinstance(v, str),
        "url": lambda v: isinstance(v, str),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "bool": lambda v: isinstance(v, bool),
        "date": plans.is_civil_date,
        "person": lambda v: isinstance(v, str),
    }[field["type"]]
    if not expected(value):
        return "value_mismatch"
    if field["type"] == "person" and value not in people:
        return "person_missing"
    return None


def _warnings(task, types, decls, members, in_project, by_id, people):
    """Guard rails reported as facts, never enforced: structure that no longer fits."""
    out = []

    def warn(code, detail):
        out.append({"item": task["id"], "code": code, "detail": detail})

    if task["type"] and task["type"] not in types:
        warn("type_undeclared", task["type"])
    for key, value in sorted(task["values"].items()):
        if key not in decls:
            warn("value_undeclared", key)
        else:
            problem = _value_warning(decls[key], value, people)
            if problem:
                warn(problem, key)
    if task["milestone_id"]:
        target = members.get(task["milestone_id"])
        if target is None or not target["milestone"]:
            warn("milestone_invalid", task["milestone_id"])
    parent = by_id.get(task["parent_id"]) if task["parent_id"] else None
    if parent is not None and parent["kind"] == "task":
        if parent["id"] not in in_project:
            warn("parent_elsewhere", parent["id"])
        elif any(t["container"] for t in types.values()):
            kind = types.get(parent["type"]) if parent["type"] else None
            if kind is not None and not kind["container"]:
                warn("parent_not_container", parent["id"])
    return out


def _build(project, tasks, by_id, people, labels, goals, now):
    """A project as a plan from records already read. Pure: no database access."""
    board = plans.stages(project)
    types = {t["id"]: t for t in project["types"]}
    decls = {f["id"]: f for f in project["fields"]}
    # Archived tasks in the project are not on the plan, but they still answer for
    # what refers to them: an archived dependency releases its dependents (A02).
    in_project = {t["id"]: t for t in tasks}
    tasks = sorted((t for t in tasks if not t["archived"]), key=plans.order_key)
    # The bank is out of every working view: no card, lane, roll-up or count of work. The plan
    # says only how many are banked; a banked item still answers for what refers to it.
    banked = sum(1 for t in tasks if t.get("bank") and t["status"] == "parked")
    tasks = [t for t in tasks if not (t.get("bank") and t["status"] == "parked")]
    members = {t["id"]: t for t in tasks}
    person_ids = {p["id"] for p in people}
    cards, proposed, unstaged, off_board = [], [], [], 0
    for task in tasks:
        if task["status"] == "proposed":
            proposed.append(task)
            continue
        stage = plans.resolve_stage(task, board)
        if stage is None:
            off_board += 1  # Its status has no stage on this board.
            if task["status"] in (*LIVE_WORK, "parked"):
                unstaged.append(task)  # Still work, so it is listed apart rather than lost (A36).
            continue
        live = task["status"] in LIVE_WORK
        cards.append(
            {
                **task,
                "plan": {
                    "stage": stage["id"],
                    **plans.plan_dates(task),
                    "done": task["status"] == "completed",
                    "overdue": bool(live and task["deadline"] and _is_past(task["deadline"], now)),
                    "blocked_by": [
                        r for r in task["depends_on"] if _status(by_id.get(r)) not in DONE
                    ],
                },
            }
        )
    edges, external_dependents = [], {}
    for task in tasks:
        for ref in task["depends_on"]:
            if ref in members:
                edges.append({"from": task["id"], "to": ref})
            elif ref not in in_project:
                dependents = external_dependents.setdefault(ref, [])
                if not dependents or dependents[-1] != task["id"]:
                    dependents.append(task["id"])
    external = [
        {
            "id": ref,
            "title": (by_id.get(ref) or {}).get("title"),
            "project_id": (by_id.get(ref) or {}).get("project_id"),
            "status": _status(by_id.get(ref)),
            "dependents": external_dependents[ref],
        }
        for ref in sorted(external_dependents)
    ]
    conflicts = []
    for card in (c for c in cards if c["status"] in LIVE_WORK):  # Finished work has none.
        for ref in card["depends_on"]:
            blocker = by_id.get(ref)
            if blocker is None or _status(blocker) == "cancelled":
                continue
            ends = plans.plan_dates(blocker)["end"]
            if card["plan"]["start"] and ends and card["plan"]["start"] < ends:
                conflicts.append(
                    {
                        "item": card["id"],
                        "blocker": ref,
                        "start": card["plan"]["start"],
                        "blocker_end": ends,
                    }
                )
    warnings = [
        w
        for t in tasks
        for w in _warnings(t, types, decls, members, in_project, by_id, person_ids)
    ]
    milestones = []
    # Every unarchived milestone is listed with its status, including a proposed or
    # cancelled one that is not on the board, so its members are never orphaned.
    milestone_members = {}
    for card in cards:
        if card["milestone_id"]:
            milestone_members.setdefault(card["milestone_id"], []).append(card)
    for marker in (t for t in tasks if t["milestone"]):
        belongs = milestone_members.get(marker["id"], [])
        dated = plans.plan_dates(marker)
        when = dated["end"] or dated["start"]
        late = [
            c["id"]
            for c in belongs
            if c["status"] in LIVE_WORK and when and c["plan"]["end"] and c["plan"]["end"] > when
        ]
        counted = [c for c in belongs if c["status"] != "cancelled"]
        milestones.append(
            {
                "id": marker["id"],
                "title": marker["title"],
                "status": marker["status"],
                "date": when,
                "reached": marker["status"] == "completed",
                "items_done": bool(counted) and all(c["status"] == "completed" for c in counted),
                "late": late,
                **_summary(belongs, decls),
            }
        )
    children = {}
    for card in cards:
        if card["parent_id"] in members:
            children.setdefault(card["parent_id"], []).append(card)
    # Every parent in the project rolls up its children, whatever its own status: a
    # cancelled epic's children are still work. The parent's status says which it is.
    parents = {
        pid: {
            "status": members[pid]["status"],
            "children": [c["id"] for c in kids],
            **_summary(kids, decls),
        }
        for pid, kids in children.items()
    }
    summary = _summary(cards, decls)
    live = [c for c in cards if c["status"] in LIVE_WORK]
    late_for_milestone = {i for m in milestones for i in m["late"]}
    target = plans.plan_dates(project)
    rollup = {
        "stages": {s["id"]: 0 for s in board},
        "total": summary["total"],
        "done": summary["done"],
        "percent_done": summary["percent_done"],
        "earliest_start": summary["start"],
        "latest_end": summary["end"],
        "overdue": sum(1 for c in cards if c["plan"]["overdue"]),
        "milestones": len(milestones),
        "proposed": len(proposed),
        "banked": banked,
        "off_board": off_board,
        "estimate_minutes": summary["estimate_minutes"],
        "sums": summary["sums"],
    }
    for card in cards:
        rollup["stages"][card["plan"]["stage"]] += 1
    health = {
        "percent_done": summary["percent_done"],
        "overdue": rollup["overdue"],
        "blocked": sum(1 for c in live if c["plan"]["blocked_by"]),
        "unowned": sum(1 for c in live if not c["assignee_id"]),
        "past_milestone": len(late_for_milestone),
        "dependency_conflicts": len(conflicts),
        "warnings": len(warnings),
        "span": {"start": summary["start"], "end": summary["end"]},
        "beyond_target": sum(
            1
            for c in live
            if target["end"] and c["plan"]["end"] and c["plan"]["end"] > target["end"]
        ),
    }
    goal = by_id.get(project["goal_id"]) if project["goal_id"] else None
    return {
        "project": project,
        "facts": {
            **target,
            "lead": project["assignee_id"],
            "status": project["status"],
            "goal": {"id": goal["id"], "title": goal["title"]} if goal else None,
        },
        "stages": board,
        "default_stages": not project["stages"],
        "types": project["types"],
        "fields": project["fields"],
        "tasks": cards,
        "proposed": proposed,
        "unstaged": unstaged,
        "dependencies": edges,
        "external_dependencies": external,
        "dependency_conflicts": conflicts,
        "milestones": milestones,
        "parents": parents,
        "warnings": warnings,
        "people": people,
        "labels": labels,
        "goals": goals,
        "rollup": rollup,
        "health": health,
    }


def _named(store, workspace, preloaded=None):
    rows = (
        preloaded
        if preloaded is not None
        else [
            x
            for kind in ("person", "principal", "label", "goal")
            for x in store._rows(workspace, kind=kind)
        ]
    )
    rows = [x for x in rows if not x["archived"]]
    people = [
        {"id": p["id"], "kind": p["kind"], "title": p["title"]}
        for kind in ("person", "principal")
        for p in rows
        if p["kind"] == kind
    ]
    labels = [{"id": x["id"], "title": x["title"]} for x in rows if x["kind"] == "label"]
    goals = [{"id": x["id"], "title": x["title"]} for x in rows if x["kind"] == "goal"]
    return people, labels, goals


def _read(store):
    """Refuse a schema this code cannot read rather than upgrading during a read."""
    if store._has_schema() and not store._current():
        raise DomainError("conflict", STALE)


def plan(store, workspace, project_id, *, now=None):
    """A project as a plan, read in one transaction.

    Its stages (the defaults when it defines none), types and field declarations;
    its tasks in manual order, each with ``plan``: the resolved stage, start, end
    and deadline as dates, done, overdue and open blockers. Proposed tasks are
    listed apart: they are not work yet. A cancelled task appears only when the
    board has a cancelled stage. Milestones and parents carry roll-ups; ``health``
    and ``facts`` are counts and dates, never a score. ``dependency_conflicts`` are
    items that start before a blocker ends; ``warnings`` are structure that no
    longer fits the project's declarations. ``cursor`` is the head event cursor at
    the moment of the read, so a reader can follow ``changes`` with no gap.
    """
    now = normalize_now(now)
    with store._transaction(write=False):
        _read(store)
        project = store._project(workspace, project_id) if isinstance(project_id, str) else None
        if project is None:
            raise DomainError("not_found", "Project not found")
        tasks = store._project_tasks(workspace, project_id)
        members = {t["id"] for t in tasks}
        wanted = {r for t in tasks for r in [*t["depends_on"], t["parent_id"], t["milestone_id"]]}
        wanted = {r for r in wanted if r and r not in members}
        if project["goal_id"]:
            wanted.add(project["goal_id"])
        by_id = _fetch(store, workspace, wanted)
        by_id.update((task["id"], task) for task in tasks)
        people, labels, goals = _named(store, workspace)
        result = _build(project, tasks, by_id, people, labels, goals, now)
        # Captures awaiting triage that sit on no stage have no lane. They are listed
        # apart, like proposals: not work yet, and never lost (decision A32).
        waiting = set(_untriaged(store, workspace, project=project_id))
        result["untriaged"] = [
            t for t in sorted(tasks, key=lambda x: (x["created_at"], x["id"]))
            if not t.get("stage") and t["id"] in waiting
        ]
        result["unstaged"] = [t for t in result["unstaged"] if t["id"] not in waiting]
        result["cursor"] = store.head(workspace)
    return result


# Portfolio summaries need project declarations and a task's planning fields.
# Notes, descriptions and recurrence histories can dwarf the summaries they produce.
_PORTFOLIO_FIELDS = (
    "title", "scope", "project_id", "created_at", "rank", "goal_id", "assignee_id", "parent_id",
    "milestone_id", "milestone", "type", "stage", "values", "depends_on", "estimate_minutes",
    "earliest_start", "planned", "latest_target", "deadline",
)


def _portfolio_rows(store, workspace, scope):
    paths = ",".join(f"'$.{key}'" for key in _PORTFOLIO_FIELDS)
    query = (
        "SELECT id,kind,status,archived,CASE WHEN kind='project' THEN data "
        f"ELSE json_extract(data,{paths}) END FROM daymark_entities WHERE workspace=:workspace"
    )
    if scope is not None:
        # A project's members and their prerequisites may live in other scopes.
        # Person-valued custom fields also need the workspace's live person IDs.
        query = """
            WITH selected(id) AS (
                SELECT id FROM daymark_entities WHERE workspace=:workspace
                  AND kind='project' AND archived=0 AND coalesce(json_extract(data,'$.scope'),'')=:scope
            ), members(id) AS (
                SELECT source_id FROM daymark_refs WHERE workspace=:workspace AND field='project_id'
                  AND target_id IN (SELECT id FROM selected)
            ), records(id) AS (
                SELECT id FROM selected UNION ALL SELECT id FROM members
            ), related(id) AS (
                SELECT target_id FROM daymark_refs WHERE workspace=:workspace
                  AND source_id IN (SELECT id FROM records)
                  AND field IN ('depends_on','parent_id','assignee_id','goal_id')
            )
        """ + query + """
            AND (id IN (SELECT id FROM records) OR id IN (SELECT id FROM related)
                 OR (kind IN ('person','principal') AND archived=0))
        """
    try:
        records = store.db.execute(
            query + " ORDER BY id", {"workspace": workspace, "scope": scope}
        )
    except sqlite3.OperationalError as exc:
        if "no such function: json_extract" not in str(exc):
            raise
        return store._rows(workspace, include_archived=True)
    rows = []
    for id, kind, status, archived, value in records:
        fields = json.loads(value)
        if kind == "project":
            rows.append(fields)
        else:
            rows.append({"id": id, "kind": kind, "status": status, "archived": bool(archived),
                         **dict(zip(_PORTFOLIO_FIELDS, fields))})
    return rows


def _everything(store, workspace, *, portfolio=False, scope=None):
    rows = _portfolio_rows(store, workspace, scope) if portfolio else store._rows(workspace, include_archived=True)
    by_id = {x["id"]: x for x in rows}
    tasks = {}
    for item in rows:
        if item["kind"] == "task" and item["project_id"]:
            tasks.setdefault(item["project_id"], []).append(item)
    return rows, by_id, tasks


def projects(store, workspace, *, now=None, scope=None):
    """Unarchived projects with their facts, stages, roll-up and health in one snapshot."""
    now = normalize_now(now)
    if scope is not None and (not isinstance(scope, str) or len(scope) > 100):
        raise DomainError("invalid", "Scope must be text of at most 100 characters")
    with store._transaction(write=False):
        _read(store)
        rows, by_id, tasks = _everything(store, workspace, portfolio=True, scope=scope)
        people, labels, goals = _named(store, workspace, rows)
        out = []
        for project in (x for x in rows if x["kind"] == "project" and not x["archived"] and in_scope(x, scope)):
            view = _build(project, tasks.get(project["id"], []), by_id, people, labels, goals, now)
            facts = view["facts"]
            scoped = {}
            if scope is not None:
                scoped["scope"] = project["scope"]
                outside = []
                for key, ref in (("goal", project["goal_id"]), ("lead", project["assignee_id"])):
                    if ref and (ref not in by_id or not in_scope(by_id[ref], scope)):
                        facts[key] = None
                        outside.append(key)
                if outside:
                    scoped["outside_scope"] = outside
            out.append(
                {
                    "id": project["id"],
                    "title": project["title"],
                    "description": project["description"],
                    "status": project["status"],
                    "managed_by": project["managed_by"],
                    "facts": facts,
                    "stages": view["stages"],
                    "rollup": view["rollup"],
                    "health": view["health"],
                    **scoped,
                }
            )
        if scope is not None:
            return {"projects": out, "scope": scope, "member_scope": "whole_project"}
        return {"projects": out, "cursor": store.head(workspace)}


def _goal_view(goal, rows, by_id, tasks_by_project, now):
    linked = [
        x
        for x in rows
        if x["kind"] == "project" and x["goal_id"] == goal["id"] and not x["archived"]
    ]
    seen, items = set(), []
    for task in [t for p in linked for t in tasks_by_project.get(p["id"], [])] + [
        x for x in rows if x["kind"] == "task" and x["goal_id"] == goal["id"]
    ]:
        if task["id"] in seen or task["archived"] or task["status"] == "proposed":
            continue
        seen.add(task["id"])
        items.append(task)
    target = plans.plan_dates(goal)
    at_risk = []
    for task in items:
        if task["status"] not in LIVE_WORK:
            continue
        end = plans.plan_dates(task)["end"]
        overdue = bool(task["deadline"] and _is_past(task["deadline"], now))
        if overdue or (target["end"] and end and end > target["end"]):
            at_risk.append(task["id"])
    measure = goal["measure"]
    if measure:
        progress = (
            round(100 * measure["current"] / measure["target"])
            if measure["current"] is not None and measure["target"]
            else None
        )
        measure = {**measure, "percent": progress}
    return {
        "goal": goal,
        "target": target,
        "status": goal["status"],
        "measure": measure,
        "projects": [
            {
                "id": p["id"],
                "title": p["title"],
                **_summary(
                    [
                        t
                        for t in tasks_by_project.get(p["id"], [])
                        if not t["archived"] and t["status"] != "proposed"
                    ],
                    {},
                ),
            }
            for p in linked
        ],
        "tasks": [t["id"] for t in items if t["goal_id"] == goal["id"]],
        "rollup": {**_summary(items, {}), "at_risk": len(at_risk)},
        "at_risk": at_risk,
    }


def goal_plan(store, workspace, goal_id, *, now=None):
    """A goal with its target date, status, optional measure, and a roll-up across
    the projects and tasks linked to it: progress, counts and the live items at
    risk (overdue, or ending after the goal's target). Read in one transaction."""
    now = normalize_now(now)
    with store._transaction(write=False):
        _read(store)
        rows, by_id, tasks = _everything(store, workspace)
        goal = by_id.get(goal_id) if isinstance(goal_id, str) else None
        if goal is None or goal["kind"] != "goal":
            raise DomainError("not_found", "Goal not found")
        return {**_goal_view(goal, rows, by_id, tasks, now), "cursor": store.head(workspace)}


def goals(store, workspace, *, now=None):
    """Every unarchived goal with its roll-up."""
    now = normalize_now(now)
    with store._transaction(write=False):
        _read(store)
        rows, by_id, tasks = _everything(store, workspace)
        out = []
        for goal in (x for x in rows if x["kind"] == "goal" and not x["archived"]):
            view = _goal_view(goal, rows, by_id, tasks, now)
            out.append(
                {
                    "id": goal["id"],
                    "title": goal["title"],
                    "status": goal["status"],
                    "target": view["target"],
                    "measure": view["measure"],
                    "projects": [p["id"] for p in view["projects"]],
                    "rollup": view["rollup"],
                }
            )
        return {"goals": out, "cursor": store.head(workspace)}


def tree(store, workspace, root_id, *, depth=3):
    """An entity and its unarchived child tasks, in manual order, to ``depth`` levels.
    A node cut off by the depth says how many children it has in ``more``."""
    if type(depth) is not int or not 1 <= depth <= 10:
        raise DomainError("invalid", "Depth must be between 1 and 10")
    with store._transaction(write=False):
        _read(store)
        root = store.get(workspace, root_id)

        def kids(id):
            if id == root["id"] and root["kind"] == "project":
                # A project's top level: its tasks whose parent is not one of them.
                tasks = [t for t in store._project_tasks(workspace, id) if not t["archived"]]
                inside = {t["id"] for t in tasks}
                tops = [t for t in tasks if t["parent_id"] not in inside]
                return sorted(tops, key=plans.order_key)
            rows = store.db.execute(
                "SELECT e.data FROM daymark_refs r JOIN daymark_entities e ON "
                "e.workspace=r.workspace AND e.id=r.source_id WHERE r.workspace=? AND "
                "r.target_id=? AND r.field='parent_id' AND e.kind='task' AND e.archived=0",
                (workspace, id),
            ).fetchall()
            return sorted((json.loads(row[0]) for row in rows), key=plans.order_key)

        def node(item, level):
            out = {
                "id": item["id"],
                "title": item["title"],
                "kind": item["kind"],
                "status": item["status"],
                "type": item.get("type"),
            }
            below = kids(item["id"])
            if level >= depth:
                out["more"] = len(below)
            else:
                out["children"] = [node(child, level + 1) for child in below]
            return out

        return node(root, 0)


def _explore_refs(store, workspace, ids, scope):
    """Retain global eligibility facts while limiting which link IDs may be shown."""
    statuses = _statuses(store, workspace, ids)
    if scope is None:
        return statuses, set(ids)
    visible = set()
    for chunk in _id_pages(store, sorted(statuses)):
        where = " FROM daymark_entities WHERE workspace=? AND id IN ({})".format(",".join("?" * len(chunk)))
        args = (workspace, *chunk)
        try:
            rows = store.db.execute("SELECT id,json_extract(data,'$.scope')" + where, args)
            visible.update(id for id, name in rows if (name or "") == scope)
        except sqlite3.OperationalError as exc:
            if "no such function: json_extract" not in str(exc):
                raise
            rows = store.db.execute("SELECT id,data" + where, args)
            visible.update(id for id, data in rows if in_scope(json.loads(data), scope))
    return statuses, visible


def _assessments(store, workspace, conditions, finished, for_guide):
    """Read current rows and ordered event keys in batches. Load snapshots as needed."""
    selected = [c for c in conditions if for_guide or finished[c["id"]]]
    ids = [c["id"] for c in selected if c["version"] > 1 and c["status"] != "cancelled"]
    history, live = {}, {}
    for chunk in _id_pages(store, ids):
        marks = ",".join("?" * len(chunk))
        args = (workspace, *chunk)
        # Compare canonical bytes directly, without serializing every condition.
        live.update(store.db.execute(
            f"SELECT id,data FROM daymark_entities WHERE workspace=? AND id IN ({marks})", args
        ))
        rows = store.db.execute(
            "SELECT e.entity_id,e.seq,e.action,e.operation_id,e.actor,o.payload_hash "
            "FROM daymark_events e JOIN daymark_event_cursors c ON c.event_seq=e.seq "
            "LEFT JOIN daymark_operations o ON e.action='update' AND o.workspace=e.workspace "
            f"AND o.operation_id=e.operation_id WHERE e.workspace=? AND e.entity_id IN ({marks}) "
            "ORDER BY c.seq DESC", args,
        )
        for id, *row in rows:
            history.setdefault(id, []).append(row)
    return {
        c["id"]: _assessment(store, c, history.get(c["id"], ()), live.get(c["id"]))
        for c in selected
    }


def _assessment(store, item, events, live):
    """Match the last verdict to its receipt, including same-state 0.14 writes.

    Older clients copied prior markers and references. Even an unchanged
    verdict with identical references can be distinguished from a title edit
    by the fields in the original request.
    """
    from .tasks import Tasks

    empty = {"assessment_version": None, "evidence": []}
    if not events:
        return item["created_at"], empty
    uncertain = False
    note = None
    expected = live
    for seq, action, op, actor, digest in events:
        if action == "create":
            break
        # Sync can advance the live record without writing any local events.
        # A partial restore can leave the same gap anywhere in the chain,
        # including between an assessment and its accompanying note.
        before_json, after_json = store.db.execute(
            "SELECT before_data,after_data FROM daymark_events WHERE seq=?", (seq,)
        ).fetchone()
        if not before_json or not store._same_materialized_state(after_json, expected):
            break
        expected = before_json
        if action == "note":
            note = op, actor, after_json
            continue
        before, after = json.loads(before_json), json.loads(after_json)
        metadata = after.get("metadata", {})
        marker = metadata.get("daymark.assessment")
        version = after["version"]
        at = after["updated_at"]

        def matches(*, state=after["condition"], prior=before["version"], receipt=digest, **fields):
            payload = {"id": item["id"], "condition": state, **fields}
            request = canonical(["update", payload, prior])
            return hashlib.sha256(request.encode()).hexdigest() == receipt

        supplied = digest and matches(metadata=metadata)
        if (not supplied and digest and isinstance(marker, dict) and "evidence_token" in marker
                and marker.get("version") == version):
            supplied = matches(metadata=metadata, evidence_token=marker["evidence_token"])
        if not supplied and not (digest and matches()):
            if before["condition"] != after["condition"] or (
                action == "undo" and before.get("metadata") != metadata
            ):
                return at, empty
            if action == "update" and not digest:
                # Keep the last provable time. An unverified update might
                # have superseded its evidence.
                uncertain = True
            note = None
            continue
        if uncertain or version != before["version"] + 1 or after["condition"] != item["condition"]:
            return at, empty
        result = {"assessment_version": version, "evidence": []}
        refs = metadata.get("daymark.evidence_refs")
        index = len(after.get("notes", []))
        if (supplied and isinstance(marker, dict) and type(marker.get("version")) is int
                and marker["version"] == version and marker.get("state") == after["condition"]):
            supplied = marker.get("references") is True
            paired = (note and type(marker.get("note")) is int and marker["note"] == index + 1
                      and Tasks._pair_first_id(note[0], "update") == op)
        else:
            supplied = supplied and metadata == {**before.get("metadata", {}), "daymark.evidence_refs": refs}
            paired = note and Tasks._part_id(op, "evidence") == note[0]
        if supplied and isinstance(refs, list):
            result["evidence_refs"] = [r for r in refs if isinstance(r, str) and r.strip()]
        if paired and note[1] == actor and index < len(item["notes"]):
            recorded = item["notes"] if note[2] == live else json.loads(note[2]).get("notes", [])
            if len(recorded) == index + 1 and recorded[index] == item["notes"][index]:
                excerpt = recorded[index]["text"].strip()[:240]
                if excerpt:
                    result["evidence"] = [excerpt]
        return at, result
    return item["created_at"], empty


def explore(store, workspace, goal_id=None, *, now=None, scope=None, _for_guide=False, _commitments=False):
    """Conditions and the work moving them, for one goal or the whole workspace.

    A condition is on the **frontier** when it is not met and everything it
    requires is met: it is where progress is possible now. A frontier condition
    with no open, waiting or proposed task advancing it is a **gap**. Conditions
    of a finished or shelved goal are on no frontier. Which frontier
    condition is the real bottleneck is a judgement; this only states the facts.
    """
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    selected_scope = {"scope": scope} if scope is not None else {}
    with store.read_snapshot():
        if not _usable(store):
            return {"goal": None, "conditions": [], "frontier": [], "gaps": [], "unassessed": [], "to_reassess": [], **selected_scope}
        goal = None
        if goal_id is not None:
            goal = store.get(workspace, goal_id)
            if goal["kind"] != "goal":
                raise DomainError("invalid", "Explore starts from a goal")
        conditions = [
            c
            for c in store._rows(workspace, kind="condition", include_archived=_commitments)
            if (goal_id is None or c["goal_id"] == goal_id) and in_scope(c, scope)
        ]
        requires = {c["id"]: list(c["depends_on"]) for c in conditions}
        links = {id for refs in requires.values() for id in refs} | {c["goal_id"] for c in conditions}
        statuses, visible = _explore_refs(store, workspace, links, scope)
        advancing = {c["id"]: [] for c in conditions}
        from .paths import PATH, pending_review, report_time

        finished = {c["id"]: [] for c in conditions}
        reported = {c["id"]: [] for c in conditions}
        outside_advancing = {c["id"]: {} for c in conditions}
        for chunk in _id_pages(store, sorted(advancing)):
            rows = store.db.execute(
                "SELECT r.target_id,e.data FROM daymark_refs r JOIN daymark_entities e ON "
                "e.workspace=r.workspace AND e.id=r.source_id WHERE r.workspace=? AND "
                "r.field='advances' AND {}r.target_id IN ({}) ORDER BY e.id".format(
                    "" if _for_guide else "e.archived=0 AND ", ",".join("?" * len(chunk))
                ), (workspace, *chunk),
            )
            for target, data in rows:
                task = json.loads(data)
                if task.get("bank") or task["archived"]:
                    # Shelving a path never retracts evidence or frees a live
                    # reservation. Leave ordinary exploration unchanged.
                    signal = _for_guide and PATH in task["metadata"] and report_time(task)
                    held = _commitments and (claim_holder(task, now) or pending_review(task))
                    if not (signal or held):
                        continue
                if in_scope(task, scope):
                    advancing[target].append({key: task[key] for key in ("id", "title", "status")})
                    if task["status"] == "completed" and task["completed_at"]:
                        finished[target].append((normalize_now(task["completed_at"]), task["id"]))
                    if _for_guide and PATH in task["metadata"] and (at := report_time(task)):
                        reported[target].append((normalize_now(at), task["id"]))
                else:
                    counts = outside_advancing[target]
                    counts[task["status"]] = counts.get(task["status"], 0) + 1
        assessments = _assessments(store, workspace, conditions, finished, _for_guide)
    out, frontier, gaps, unassessed, to_reassess = [], [], [], [], []
    for item in sorted(conditions, key=lambda c: (c["created_at"], c["id"])):
        live = not item["archived"] and item["status"] == "open" and statuses.get(item["goal_id"]) not in DONE
        waiting_on = [r for r in requires[item["id"]] if statuses.get(r) not in DONE]
        on_frontier = live and not waiting_on
        # A proposed move counts: someone has already suggested what to do here.
        other = outside_advancing[item["id"]]
        moving = any(t["status"] in LIVE for t in advancing[item["id"]]) or any(status in LIVE for status in other)
        dependencies = requires[item["id"]]
        outside = {
            key: value for key, value in {
                "goal": item["goal_id"] not in visible,
                "requires": sum(id not in visible for id in dependencies),
                "waiting_on": sum(id not in visible for id in waiting_on),
                "advancing": other,
            }.items() if value
        }
        if on_frontier:
            frontier.append(item["id"])
            if not moving:
                gaps.append(item["id"])
        if live and item["condition"] == "unknown":
            unassessed.append(item["id"])
        since, signals = [], []
        if _for_guide or (live and finished[item["id"]]):
            assessed, evidence = assessments[item["id"]]
            if _for_guide and reported[item["id"]]:
                signals = [id for at, id in sorted(reported[item["id"]]) if at > normalize_now(assessed)]
            if live and finished[item["id"]]:
                assessed = normalize_now(assessed)
                since = [id for at, id in sorted(finished[item["id"]]) if at > assessed]
        if since:
            to_reassess.append(item["id"])
        out.append(
            {
                "id": item["id"],
                "title": item["title"],
                "state": "dropped" if item["archived"] or item["status"] == "cancelled" else item["condition"],
                "goal_id": item["goal_id"] if item["goal_id"] in visible else None,
                "requires": [id for id in dependencies if id in visible],
                "waiting_on": [id for id in waiting_on if id in visible],
                **({"outside_scope": outside} if outside else {}),
                "frontier": on_frontier,
                "advancing": advancing[item["id"]],
                **({"finished_since_assessed": since} if since else {}),
                **({"reports_since_assessed": signals} if signals else {}),
                **({"version": item["version"], **evidence} if _for_guide else
                   {"evidence": [n["text"] for n in item["notes"][-3:]]}),
            }
        )
    lean = {k: goal[k] for k in ("id", "title", "status")} if goal and in_scope(goal, scope) else None
    return {
        **selected_scope,
        "goal": lean,
        "conditions": out,
        "frontier": frontier,
        "gaps": gaps,
        "unassessed": unassessed,
        "to_reassess": to_reassess,
    }


_IMPACT_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _roadmap_card(task: dict, parent_titles: dict[str, str], milestone_titles: dict[str, str]) -> dict:
    values = task.get("values") or {}
    return {
        "id": task["id"],
        "title": task["title"],
        "version": task["version"],
        "status": task["status"],
        "stage": (task.get("plan") or {}).get("stage") or task.get("stage"),
        "type": task.get("type"),
        "priority": task.get("priority", 0),
        "horizon": values.get("horizon"),
        "appetite": values.get("appetite"),
        "impact": values.get("impact"),
        "area": values.get("area"),
        "source": capture_source(task),
        "parent_id": task.get("parent_id"),
        "parent_title": parent_titles.get(task["parent_id"]) if task.get("parent_id") else None,
        "milestone_id": task.get("milestone_id"),
        "milestone_title": milestone_titles.get(task["milestone_id"]) if task.get("milestone_id") else None,
        "description": task.get("description"),
        "created_at": task.get("created_at"),
    }


def roadmap_from_plan(p: dict) -> dict:
    """Shape a project plan into a Linear/Basecamp-style product roadmap view."""
    project = p["project"]
    container_types = {t["id"] for t in p.get("types", []) if t.get("container")}
    tasks_list = [t for t in p.get("tasks", []) if not t.get("bank")]  # The bank is not a roadmap lane.
    proposed_list = p.get("proposed", [])
    all_by_id = {t["id"]: t for t in [*tasks_list, *proposed_list, *p.get("untriaged", ()), *p.get("unstaged", ())]}
    raw_parents = p.get("parents") or {}
    if isinstance(raw_parents, dict):
        parents_iter = [
            {"id": pid, "title": (all_by_id.get(pid) or {}).get("title", pid), **val}
            for pid, val in raw_parents.items()
        ]
    else:
        parents_iter = list(raw_parents)
    parent_titles = {par["id"]: par["title"] for par in parents_iter}
    milestone_titles = {m["id"]: m["title"] for m in p.get("milestones", [])}

    triage_items: list[dict] = []
    horizons: dict[str, list[dict]] = {
        "now": [],
        "next": [],
        "later": [],
        "icebox": [],
        "shipped": [],
        "unassigned": [],
    }
    open_bugs = 0
    perf_items = 0
    active_by_parent: dict[str, int] = {}

    # Triage is the triage queue and nothing else (decisions A32, A36). A proposal waits for a
    # person's accept or dismiss, which is another decision, so it is listed apart.
    proposed_items: list[dict] = []
    for t in proposed_list:
        card = _roadmap_card(t, parent_titles, milestone_titles)
        card["stage"] = "proposed"
        proposed_items.append(card)

    untriaged = {t["id"] for t in p.get("untriaged", [])}
    for t in p.get("untriaged", []):  # Captured and undecided, on no stage of its own.
        triage_items.append(_roadmap_card(t, parent_titles, milestone_titles))

    # Work whose status has no stage on this board (parked, on a board with no parked stage) has no
    # card on the plan. It is still the project's work. An older server does not send the list.
    for t in [*tasks_list, *(x for x in p.get("unstaged", ()) if not x.get("bank"))]:
        if t["id"] in untriaged:
            continue  # Parked on a lane only because the board has one; still undecided.
        if awaiting_triage(t):
            # Put in the triage stage and still there, whatever its type. A parked task with no
            # stage of its own only reads as the board's first parked lane, which on a product
            # board is Triage: work a person shelved, or a capture already decided, is not
            # waiting for a decision.
            triage_items.append(_roadmap_card(t, parent_titles, milestone_titles))
            open_bugs += t.get("type") == "bug"
            perf_items += t.get("type") == "perf"
            continue
        if t["id"] in milestone_titles or t.get("milestone"):
            continue  # Listed under releases.
        if t.get("type") in container_types and (t["id"] in parent_titles or t["status"] == "completed"):
            continue  # Listed under initiatives; one with nothing in it yet is listed as work.
        if t["status"] == "cancelled":
            continue
        card = _roadmap_card(t, parent_titles, milestone_titles)
        stage = card["stage"]
        if t["status"] not in ("completed", "cancelled"):
            if card["type"] == "bug":
                open_bugs += 1
            elif card["type"] == "perf":
                perf_items += 1
        if t["status"] == "open" and t.get("parent_id"):
            active_by_parent[t["parent_id"]] = active_by_parent.get(t["parent_id"], 0) + 1
        if t["status"] == "completed" or stage == "shipped":
            horizons["shipped"].append(card)
        else:
            h = card["horizon"]
            if h in ("now", "next", "later", "icebox"):
                horizons[h].append(card)
            elif stage == "icebox":
                horizons["icebox"].append(card)
            elif stage in ("shaping", "ready", "building", "review"):
                horizons["now"].append(card)
            else:
                horizons["unassigned"].append(card)

    def _sort_key(c: dict):
        return (
            _IMPACT_RANK.get(c.get("impact") or "", 9),
            c["priority"] if c.get("priority") else 9,
            c.get("created_at") or "",
            c["id"],
        )

    triage_items.sort(key=_sort_key)
    for key in ("now", "next", "later", "icebox", "unassigned"):
        horizons[key].sort(key=_sort_key)

    initiatives = []
    for par in parents_iter:
        raw = all_by_id.get(par["id"], {})
        vals = raw.get("values") or {}
        initiatives.append({
            **par,
            "horizon": vals.get("horizon"),
            "appetite": vals.get("appetite"),
            "impact": vals.get("impact"),
            "area": vals.get("area"),
            "stage": (raw.get("plan") or {}).get("stage") or raw.get("stage"),
            "active_children": active_by_parent.get(par["id"], 0),
        })

    initiatives_without_active = sum(
        1 for init in initiatives if init.get("done", 0) < init.get("total", 0) and init["active_children"] == 0
    )

    return {
        "project": {
            "id": project["id"],
            "title": project["title"],
            "status": project["status"],
            "description": project.get("description"),
        },
        "triage": triage_items,
        "proposed": proposed_items,
        "horizons": horizons,
        "initiatives": initiatives,
        "releases": p.get("milestones", []),
        "stages": p.get("stages", []),
        "types": p.get("types", []),
        "fields": p.get("fields", []),
        "health": {
            "triage_count": len(triage_items),
            "proposed_count": len(proposed_items),
            "now_count": len(horizons["now"]),
            "next_count": len(horizons["next"]),
            "later_count": len(horizons["later"]),
            "icebox_count": len(horizons["icebox"]),
            "shipped_count": len(horizons["shipped"]),
            "open_bugs": open_bugs,
            "perf_items": perf_items,
            "initiatives_without_active": initiatives_without_active,
            "percent_done": p["rollup"]["percent_done"],
        },
    }


def roadmap(store, workspace, project_id, *, now=None) -> dict:
    """Read a project's product roadmap (triage queue, Now/Next/Later horizons, initiatives, releases)."""
    return roadmap_from_plan(plan(store, workspace, project_id, now=now))


def _unlinked_work(store, workspace, goal_id, linked):
    """Direct and project work, deduplicated even if it reaches the goal both ways."""
    targets = store.db.execute(
        "SELECT e.id, e.kind FROM daymark_refs r JOIN daymark_entities e "
        "ON e.workspace=r.workspace AND e.id=r.source_id WHERE r.workspace=? "
        "AND r.target_id=? AND r.field='goal_id' AND e.archived=0 "
        "AND (e.kind='project' OR (e.kind='task' AND e.status IN ('open','waiting')))",
        (workspace, goal_id),
    )
    projects, candidates = set(), set()
    for key, kind in targets:
        (projects if kind == "project" else candidates).add(key)
    for chunk in _id_pages(store, sorted(projects)):
        rows = store.db.execute(
            "SELECT e.id FROM daymark_refs r JOIN daymark_entities e ON "
            "e.workspace=r.workspace AND e.id=r.source_id WHERE r.workspace=? "
            "AND r.field='project_id' AND e.kind='task' AND e.archived=0 "
            "AND e.status IN ('open','waiting') AND r.target_id IN ({})".format(
                ",".join("?" * len(chunk))
            ), (workspace, *chunk),
        )
        candidates.update(key for (key,) in rows)
    tasks = _fetch(store, workspace, candidates.difference(linked),
                   fields=("id", "title", "status", "version", "project_id", "priority"))
    owners = _fetch(store, workspace, (t["project_id"] for t in tasks.values() if t["project_id"]),
                    fields=("id", "managed_by"))
    for t in tasks.values():
        t["managed_by"] = owners.get(t["project_id"], {}).get("managed_by")
    return sorted(tasks.values(), key=lambda t: (t["priority"] or 5, t["id"]))


def outcomes(store, workspace, goal_id=None, *, owner, now=None, commitments=False):
    """One snapshot and one clock for one goal or all open goals.

    Join exploration to the complete set of linked tasks. A ready page can
    omit a path, and an open status alone cannot establish readiness.
    """
    now = normalize_now(now)
    with store.read_snapshot():
        exp = explore(store, workspace, goal_id, now=now, _for_guide=True, _commitments=commitments)
        if goal_id is None:
            goals = store._rows(workspace, kind="goal", status=["open"]) if _usable(store) else []
        else:
            goals = [store.get(workspace, goal_id)]
        by_goal = {}
        for c in exp["conditions"]:
            by_goal.setdefault(c["goal_id"], []).append(c)
        parents = _parents_with_live_children(store, workspace) if goals else set()
        return {
            "workspace": workspace, "cursor": store.head(workspace),
            "deciders": store.policy(workspace)["deciders"] if goals else [],
            "outcomes": [
                _outcome(store, workspace, g, by_goal.get(g["id"], []), parents, owner, now)
                for g in goals
            ],
        }


def _outcome(store, workspace, raw, conditions, parents, owner, now):
    from .coordination import open_question
    from .participants import Directory
    from .paths import PATH, independent, path_brief, pending_review, resumed, reviewable

    directory = Directory(store, workspace)

    goal_id = raw["id"]
    goal = {k: raw[k] for k in ("id", "title", "version", "status", "archived", "measure")}
    pin = raw["metadata"].get("daymark.bottleneck")
    pin = pin if isinstance(pin, dict) else {}
    reason = pin.get("reason")
    for c in conditions:
        c["evidence_token"] = store._evidence_token(workspace, c["id"])
        c["pinned"] = pin.get("condition_id") == c["id"]
        if c["pinned"] and isinstance(reason, str):
            c["pin_reason"] = reason
        c["paths"] = [t["id"] for t in c.pop("advancing")]
    items = _fetch(store, workspace, (i for c in conditions for i in c["paths"]))
    projects = _fetch(store, workspace, (t["project_id"] for t in items.values()
                                        if t["project_id"]), fields=("id", "assignee_id", "managed_by", "status", "archived"))
    targets = _statuses(store, workspace, (i for t in items.values() for i in t["depends_on"]))
    paths = []
    for key in sorted(items):
        t = items[key]
        blockers = [i for i in t["depends_on"] if targets.get(i) not in DONE]
        held = list(_readiness_reasons(
            t, now, owner, blocked=bool(blockers), has_children=key in parents,
        ))
        question = open_question(t)
        stale_review = pending_review(t) and not reviewable(t)
        brief = path_brief(t)
        review_blocked = pending_review(t) and not stale_review and not independent(directory, brief)
        if stale_review or review_blocked:
            question = None
        # Ignore extensions and malformed content on ordinary tasks.
        if question is not None:
            question = {k: v for k in ("to", "by", "id", "text")
                        if isinstance(v := question.get(k), str)}
        project = projects.get(t["project_id"])
        who = whose_move(t, project=project, now=now) or {}
        actor = brief["report"]["by"] if review_blocked else who.get("actor")
        origin = t["source_refs"][0] if brief and t["source_refs"] else None
        paths.append({
            **{k: t[k] for k in ("id", "title", "status", "version", "priority", "next_move",
                                 "delegate_id", "assignee_id", "estimate_minutes", "waiting_on")},
            "owner": actor if isinstance(actor, str) else None, "holder": claim_holder(t, now),
            "ready": not held and not t.get("bank"), "held_by": held, "blockers": blockers, "question": question,
            **({"shelved": True} if t["archived"] or t.get("bank") else {}),
            "managed_by": (project or {}).get("managed_by"),
            "project_closed": bool(project and (project["archived"] or project["status"] not in ("open", "waiting"))),
            "review_blocked": review_blocked, "review_resumed": resumed(t, brief),
            "path": brief, "invalid_path": stale_review or (PATH in t["metadata"] and brief is None),
            **_receipt_check(store, workspace, t),
            "source": "{system}:{kind}:{id}".format(**origin) if origin else None,
        })
    return {
        "goal": goal, "conditions": conditions,
        "unlinked": _unlinked_work(store, workspace, goal_id, items),
        "paths": paths,
    }
