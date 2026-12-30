"""Token-lean text and JSON renderings, and the orientation text agents read first."""

from __future__ import annotations

import re
from pathlib import Path
from shlex import join
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .coordination import inbox_question_key, open_question
from .models import DomainError, Entity, Temporal, day_offset, normalize_now
from .outbox import DETAIL_FIELDS
from .views import LIST_FIELDS, claim_holder, intake_record, why

_DEFAULTS = Entity(id="x", workspace="x", kind="task").model_dump(mode="json")
_ALWAYS = ("id", "kind", "title", "status", "version")
EMPTY_JOIN = "No task claimed. Check swarm for this goal's live work and reviews."
EMPTY_TAKE = "No unclaimed agent task is ready for this selection."
_BOOKKEEPING = {"workspace", "created_at", "updated_at"}
_ROW_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _single_line(text: str) -> str:
    """Show control characters as escapes while preserving printable text."""
    return _ROW_CONTROLS.sub(lambda match: ascii(match[0])[1:-1], text)


def list_record(entity, now, *, line_fields=False, context=None):
    """List fields as data. Keep detail bodies off queue reads and compact service transfers."""
    keys = LIST_FIELDS + (("advances", "depends_on", "recurrence") if line_fields else ())
    row = {
        key: entity[key] for key in keys
        if key in entity and (key in _ALWAYS or entity[key] != _DEFAULTS.get(key))
    }
    contexts = entity.get("context_ids") or []
    if contexts:
        shown = contexts[:3]
        if context is not None and context not in shown and context in contexts:
            shown[-1] = context
        row["context_ids"] = shown
        remaining = entity.get("more_contexts", len(contexts) - 3)
        if remaining > 0:
            row["more_contexts"] = remaining
    if entity.get("claimed_by") and (holder := claim_holder(entity, now)):
        row.update(claimed_by=holder, claim_until=entity["claim_until"])
    return row


def reminder_fields(item):
    """The reminder lifecycle is independent of its task's open or completed state."""
    return {
        key: item[key]
        for key in DETAIL_FIELDS
        if key in item
    }


def compact(item: dict) -> dict:
    """An entity without defaults, nulls or bookkeeping. Roughly a fifth of the full size."""
    out = {key: item[key] for key in _ALWAYS if key in item}
    if item.get("kind") == "reminder":
        out.update(reminder_fields(item))
    for key, value in item.items():
        if key in out or key in _BOOKKEEPING or value == _DEFAULTS.get(key):
            continue
        if key in {"deadline", "planned", "earliest_start", "latest_target"}:
            value = when(value)
        elif key == "recurrence":
            key, value = "repeats", f"{value['rule']} ({value['mode']})"
        elif key in {"series_id", "occurrence_key"}:
            continue
        elif key == "notes":
            value = [f"{note['at'][:10]} {note['text']}" for note in value]
        out[key] = value
    return out


def detail_data(context, *, attributed_notes=False):
    """Keep display strings and expose exact date evidence on a full detail read."""
    item = context["entity"]
    entity = compact(item)
    if attributed_notes and item.get("notes"):
        entity["notes"] = item["notes"]
    exact = {
        field: {k: v for k, v in item[field].items() if v is not None}
        for field in ("deadline", "planned", "earliest_start", "latest_target") if item.get(field)
    }
    return {**context, "entity": entity, **({"temporal": exact} if exact else {})}


def when(temporal) -> str:
    """A civil date as YYYY-MM-DD; an instant as local wall time with its zone."""
    value = Temporal.model_validate(temporal)
    if value.date:
        return value.date.isoformat()
    local = value.local()
    precision = "microseconds" if local.microsecond else "seconds" if local.second else "minutes"
    # During a repeated hour the zone name alone identifies two instants.
    if local.utcoffset() == local.replace(fold=1 - local.fold).utcoffset():
        local = local.replace(tzinfo=None)
    return local.isoformat(sep=" ", timespec=precision) + " " + value.timezone


def line(item: dict, now=None, reason=True, *, timezone="UTC", multiline=False) -> str:
    """One task on one line: id, priority, title, then only what is set."""
    # Historical write receipts keep the entity shape of the release that made
    # them. Apply today's display defaults without rewriting their evidence.
    item = _DEFAULTS | item
    now = normalize_now(now)
    parts = [item["id"]]
    if item["priority"]:
        parts.append(f"P{item['priority']}")
    parts.append(item["title"] or f"({item['kind']})")
    tags = ["archived"] if item["archived"] else []
    if item["kind"] == "reminder":
        scheduled = when({"at": item["scheduled_at"], "timezone": timezone})
        tags.extend([item["reminder_state"], scheduled, f"to {item['recipient_id']}", f"channel {item['channel']}"])
        if item["task_id"]:
            tags.append("task " + item["task_id"])
    if item["kind"] == "task" and item["status"] in {"open", "waiting"} and reason:
        pressing = why(item, now)
        # The dates below already say when; add words only when it presses now.
        if pressing.startswith("overdue") or pressing.endswith(("today", "ago")):
            tags.append(pressing)
    if item["status"] not in {"open"}:
        tags.append(item["status"])
    if item.get("banked") or (item["status"] == "parked" and item.get("bank")):
        tags.append("banked")
    if asked := open_question(item):
        tags.append(f"question for {asked['to']}")
    if item["deadline"]:
        tags.append("due " + when(item["deadline"]))
    if item["planned"]:
        tags.append("plan " + when(item["planned"]))
    if item["latest_target"]:
        tags.append("target " + when(item["latest_target"]))
    if item["earliest_start"]:
        tags.append("from " + when(item["earliest_start"]))
    if item["waiting_on"]:
        tags.append("waiting on " + item["waiting_on"])
    if item["recurrence"]:
        tags.append("repeats")
    if item["kind"] == "condition" and item["status"] != "cancelled":
        tags.append(item["condition"].replace("_", " "))
    if item["advances"]:
        tags.append("advances " + ",".join(item["advances"]))
    if item["focus"]:
        tags.insert(0, f"focus {item['focus']}")
    if item["scope"]:
        tags.append("scope:" + item["scope"])
    if item.get("stage"):
        tags.append("stage:" + item["stage"])
    if item.get("milestone"):
        tags.append("milestone")
    if item["next_move"]:
        tags.append("move:" + item["next_move"])
    if item["estimate_minutes"]:
        tags.append(f"{item['estimate_minutes']}m")
    holder = claim_holder(item, now)
    if holder:
        tags.append("claimed by " + holder)
    if item["depends_on"]:
        tags.append("after " + ",".join(item["depends_on"]))
    row = "  ".join(parts) + ("  [" + "; ".join(dict.fromkeys(tags)) + "]" if tags else "")
    return row if multiline else _single_line(row)


def ready_previews(rows):
    return "\n".join(_single_line(f"{item['id']}  {item['title']}  [{item['why']}]") for item in rows)


def ready_explanation(view):
    ready, held = view["ready_count"], view["held_count"]
    if not ready and not held:
        return "No live tasks match this view."
    out = [f"{ready} ready, {held} held"]
    out.extend("  " + row for row in ready_previews(view["ready"]).splitlines())
    if len(view["ready"]) < ready:
        out.append(f"  Showing {len(view['ready'])} of {ready}. Use --limit for more.")
    labels = {
        "active_children": "Have unfinished child tasks", "future_start": "Start later",
        "future_round": "Waiting for the next round's planned day",
        "claimed_elsewhere": "Claimed by another worker", "dependencies": "Waiting for prerequisites",
        "proposed": "Awaiting a decision", "waiting": "Waiting on someone or something",
    }
    for code, group in sorted(view["reasons"].items()):
        out.append(_single_line(f"{labels[code]} ({group['count']}): " + ", ".join(group["examples"])))
    if held:
        out.append("Read a task with daymark show ID for its details.")
    return "\n".join(out)


def search_text(page, *, mcp=False):
    lines = []
    for item in page["items"]:
        row = f"{item['id']}  {item['title']}  [{item['status']}]"
        if item.get("archived"):
            row += "  [archived]"
        if item.get("banked"):
            row += "  [banked]"
        if mcp and item.get("claimed_by"):
            row += f"  claimed by {item['claimed_by']} until {item['claim_until']}"
        elif not mcp and "claim_until" in item:
            row += f" until {item['claim_until']}"
        lines.append(_single_line(row))
    if (cursor := page["next"]) is not None:
        if _single_line(cursor) != cursor:
            structured = "json: true" if mcp else "--json"
            lines.append(f"More matches. Read the exact next cursor with {structured}.")
        elif mcp:
            lines.append("next: " + cursor)
        else:
            lines.append("More matches. Repeat this search with " + join([f"--after={cursor}"]))
    return "\n".join(lines) or "No matches."


def listing(items, now=None, empty="Nothing here.") -> str:
    return "\n".join(line(item, now) for item in items) if items else empty


def bank_text(items, now=None) -> str:
    """Banked tasks, one per line, with why each is due for another look when it is."""
    lines = []
    for item in items:
        lines.append(line(item, now, reason=False))
        lines.extend(f"    due: {why}" for why in item.get("due_because") or ())
    return "\n".join(lines) if lines else "Nothing banked here."


def _path_lines(path, *, receipt_verified=False):
    """The proposal terms and most recent exchange. Do not dereference a reported source."""
    out = [
        f"Test: {path['test']}", f"Change course if: {path['stop']}",
        f"Reviewer: {path['reviewer']}",
    ]
    if report := path.get("report"):
        out.append(f"{report['signal']} · {report['by']}: {report['evidence']} [{report['ref']}]")
        if receipt := report.get("receipt"):
            if not receipt_verified:
                out.append("Unverified return · check the original assignment and receipt.")
            out.append(f"Runner receipt: {receipt['source']} {receipt['id']}")
            out.append(f"Original offer: {receipt['offerSource']} {receipt['offerId']}")
        if answer := report.get("answer"):
            out.append(f"Review by {answer['by']}: {answer['text']}")
        if withdrawn := report.get("withdrawn_by"):
            out.append(f"Withdrawn by {withdrawn} without a review")
    return [_single_line(line) for line in out]


def swarm_text(view: dict) -> str:
    """Each section is a preview. Preserve the count when not all rows fit."""
    goal = view["goal"]
    out = [
        f"{goal['id']}  {goal['title']}  ·  {view['actor']}  ·  heuristic",
        f"{view['active_count']}/{view['max_active']} active  ·  {view['state']}  ·  {view['reason']}",
    ]
    pick = view["pick"]
    for key, count, title in (("reviews", "review_count", "To review"),
                              ("active", "active_count", "In progress"),
                              ("available", "available_count", "Eligible")):
        if not view[count]:
            continue
        out.append(f"{title} ({view[count]})")
        for task in view[key]:
            parts = [task["condition_id"], task["actor"], task.get("signal"), task.get("disposition")]
            if task.get("dissent"):
                parts.append("compare reports")
            marker = "Next" if pick and task["id"] == pick["id"] else "    "
            out.append(f"{marker}  {task['id']}  {task['title']}  ·  " + " · ".join(filter(None, parts)))
        if len(view[key]) < view[count]:
            out.append(f"  {view[count] - len(view[key])} more in the goal guide")
    return "\n".join(_single_line(line) for line in out)


def guide_text(view: dict) -> str:
    """Put the recommended contribution first. Keep the other paths and arguments inspectable."""
    if "goals" in view:
        out = [f"Open goals for {view['actor']} · heuristic · cursor {view['cursor']}"]
        for row in view["goals"]:
            goal, move = row["goal"], row["next"]
            who = move["actor"] or "unassigned"
            record = move["task_id"] or move["condition_id"]
            details = f" · {record}  {move['summary']}" if record else ""
            comparison = "  [compare reports]" if row["needs_comparison"] else ""
            out.append(f"{goal['id']}  {goal['title']}{comparison}")
            out.append(f"  {move['kind']} · {who}{details}")
            out.append(f"  {move['reason']}")
        out.append("Name a goal for its paths and evidence." if view["goals"] else "No open goals.")
        return "\n".join(_single_line(line) for line in out)
    goal = view["goal"]
    out = [f"{goal['id']}  {goal['title']}  [{goal['status']}, v{goal['version']}]"]
    if goal.get("measure"):
        out.append("Measure · " + _measure_text(goal["measure"]))
    if not view["moves"]:
        out.append("No move suggested for an inactive goal.")
    for n, move in enumerate(view["moves"]):
        audience = move["actor"] or "unassigned"
        label = "Next" if n == 0 else "Also"
        record = move["task_id"] or move["condition_id"] or goal["id"]
        out.append(f"{label} · {move['kind']} · {audience} · {record}  {move['summary']}")
        out.append(f"  {move['reason']}")
    tasks = {t["id"]: t for t in view["paths"]}
    shown = set()
    for c in view["conditions"]:
        what = f"{c['id']}  {c['title']}  [{c['state']}, v{c['version']}]"
        if c["pinned"]:
            what += "  bottleneck" + (" · " + c["pin_reason"] if c.get("pin_reason") else "")
        if c["waiting_on"]:
            what += "  needs " + ", ".join(c["waiting_on"])
        out.append(what)
        if c.get("evidence_token"):
            out.append(f"  Assess with --if-version {c['version']} --if-evidence {c['evidence_token']}")
        for evidence in c["evidence"] + c.get("evidence_refs", []):
            out.append("  Evidence · " + evidence)
        for key in c["paths"]:
            row = tasks[key]
            if key in shown:
                out.append("  Also advanced by " + key)
                continue
            shown.add(key)
            details = [row["status"], "v" + str(row["version"])]
            if row.get("shelved"):
                details.append("shelved")
            if row["owner"]:
                details.append(row["owner"])
            if row["blockers"]:
                details.append("needs " + ", ".join(row["blockers"]))
            out.append(f"  {key}  {row['title']}  [{', '.join(details)}]")
            if row.get("source"):
                out.append("    source " + row["source"])
            if row["path"]:
                out.extend("    " + line for line in _path_lines(row["path"], receipt_verified=row.get("receipt_verified")))
            q = row["question"]
            report = (row["path"] or {}).get("report")
            if q and (not report or report["question_id"] != q.get("id")):
                out.append(f"    For {q.get('to', '?')} · {q.get('text', '')}")
    if view["unlinked"]:
        out.append("Existing work without a condition here")
        for row in view["unlinked"]:
            manager = " · managed by " + row["managed_by"] if row["managed_by"] else ""
            out.append(f"  {row['id']}  {row['title']}  [{row['status']}, v{row['version']}]{manager}")
    out.append(f"Suggestions for {view['actor']} · heuristic · cursor {view['cursor']}")
    return "\n".join(_single_line(line) for line in out)


def explore_text(view: dict) -> str:
    """Conditions in the order they were written, each with its state and what moves it."""
    out = []
    if view["goal"]:
        out.append(f"{view['goal']['id']}  {view['goal']['title']}")
    marks = {"met": "x", "partly_met": "~", "unmet": " ", "unknown": "?", "dropped": "-"}
    for item in view["conditions"]:
        tags = []
        if item["frontier"]:
            tags.append(
                "next"
                if item["id"] not in view["gaps"]
                else "next; nothing moving it"
            )
        if item["waiting_on"]:
            tags.append("needs " + ",".join(item["waiting_on"]))
        if done := item.get("finished_since_assessed"):
            tags.append("reassess: " + ",".join(done) + " finished since")
        outside = item.get("outside_scope", {})
        if outside.get("waiting_on"):
            tags.append(f"waiting on {outside['waiting_on']} outside this scope")
        if outside.get("advancing"):
            counts = ", ".join(f"{n} {status}" for status, n in sorted(outside["advancing"].items()))
            tags.append(f"linked work outside this scope: {counts}")
        out.append(
            f"  [{marks[item['state']]}] {item['id']}  {item['title']}"
            + (f"  [{'; '.join(tags)}]" if tags else "")
        )
        for task in item["advancing"]:
            out.append(_single_line(f"        {task['id']}  {task['title']}  [{task['status']}]"))
        for evidence in item["evidence"][-1:]:
            out.append(f"        evidence: {evidence}")
    if not view["conditions"]:
        if "scope" in view:
            out.append("No conditions recorded in this scope.")
        else:
            out.append('No conditions recorded. Add one with `daymark condition "..." --goal ID`.')
    if view["unassessed"]:
        out.append(
            f"{len(view['unassessed'])} not yet assessed: {', '.join(view['unassessed'][:8])}"
        )
    if again := view.get("to_reassess"):  # An older service does not report this.
        out.append(
            f"{len(again)} to reassess after finished work: {', '.join(again[:8])}. "
            "Use assess ID STATE --evidence TEXT."
        )
    return "\n".join(out)


def _read_hint(view, options, session, mcp):
    if mcp:
        import json

        return "daymark_view " + json.dumps({"view": view, **options}, separators=(",", ":"))
    # A service URL can contain a private mount path or credentials. A show
    # suffix can be reused with the caller's original global service options.
    remote_show = view == "show" and session and "endpoint" in session
    command = [] if remote_show else ["daymark"]
    if session and "database" in session and session["database"] != ":memory:":
        command += [f"--db={session['database']}", f"--workspace={session['workspace']}",
                    f"--as={session['actor']}", f"--tz={session['timezone']}"]
    command.append(view)
    for key, value in options.items():
        if view == "show" and key == "id":
            continue
        flag = "--" + key.replace("_", "-")
        if key == "scope" and value == "":
            command.append("--unscoped")
        elif str(value).startswith("-"):
            command.append(f"{flag}={value}")
        else:
            command.extend([flag, str(value)])
    if view == "show" and "id" in options:
        if options["id"].startswith("-"):
            command.append("--")
        command.append(options["id"])
    return join(command)


def advice_text(advice, now=None, *, session=None, mcp=False) -> str:
    """Picks, then what the profile's strategies noticed."""
    now = advice.as_of or now
    plain = advice.tone != "neutral"
    out = []
    source = advice.profile_source
    if source:
        label = f"{source['kind']} profile {source['name']}"
        if "version" in source:
            label += f" v{source['version']}"
        changes = " with temporary adjustments" if source["adjusted"] else ""
        execution = source.get("execution")
        if execution == "service":
            out.append(f"Service workspace {source['workspace']} uses {label}{changes} for this call.")
        elif execution == "legacy-client" and source["kind"] == "default":
            out.append(f"This service cannot report its workspace profile. Using plain{changes} on this client.")
        elif execution == "client-preview":
            out.append(f"This client is previewing {label}{changes}, including the requested extension.")
        elif source["kind"] in {"built-in", "saved"} or source["adjusted"]:
            out.append(f"Using {label}{changes} for this call.")
    for item in advice.picks:
        # In the neutral tone the dates still show; the words "overdue" and "ago" do not.
        out.append(line(item, now, reason=plain))
        if item["id"] in advice.steps:
            out.append(f"    next: {advice.steps[item['id']]}")
    if not advice.picks:
        if advice.held_back:
            out.append("No picks for this view.")
        elif advice.context is not None:
            out.append(f"No ready tasks tagged with context {advice.context}.")
        else:
            out.append("Nothing is ready." if advice.scope is None else "Nothing is ready in this scope.")
    if advice.held_back:
        hint = _read_hint("ready", advice.ready_query(), session, mcp)
        qualifier = " with the same service and credential" if session and "endpoint" in session else ""
        out.append(f"({advice.held_back} more ready; see `{hint}`{qualifier}.)")
    for note in advice.notes:
        ids = (
            f"  [{', '.join(note.ids[:8])}{', …' if len(note.ids) > 8 else ''}]" if note.ids else ""
        )
        out.append(f"- {note.text}{ids}")
    return "\n".join(out)


def parameter_text(value):
    """Use the same boolean spellings that a copied --set argument accepts."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def profile_text(profile: dict, *, database=None) -> str:
    out = [f"profile: {profile['name']}"]
    if profile.get("execution") == "legacy-client":
        out.append("This service cannot report its workspace profile. The client falls back to plain.")
    for stage in profile["strategies"]:
        settings = ", ".join(f"{k}={parameter_text(v)}" for k, v in stage["with"].items())
        out.append(f"  {stage['use']}" + (f"  ({settings})" if settings else ""))
        for key, value in stage.get("unavailable_parameters", {}).items():
            field = f"{stage['use']}.{key}"
            out.append(f"    ! {field}={value!r} is saved but unavailable here. To remove it, use --drop {field}.")
    if not profile["strategies"]:
        out.append("  no strategies: `daymark ready` order, nothing held back, no notes")
    for name in profile.get("skipped") or []:
        cause = ("unavailable in service built-in advice"
                 if profile.get("execution") == "service" else "unavailable in this installation")
        out.append(f"  ! {name}: {cause}. The saved entry is retained.")
    if "workspace" in profile:
        out.append(f"Workspace {profile['workspace']}, active version {profile['version']}")
    if undo := profile.get("undo"):
        command = ["daymark"]
        if database and database != ":memory:":
            command.append(f"--db={Path(database).absolute()}")
        command.extend([f"--workspace={profile['workspace']}", "profile",
                        f"--undo={undo['operation_id']}", "--if-version", str(undo["expected_version"])])
        if database == ":memory:":
            out.append("This profile lasts for the current in-memory database session.")
        else:
            out.append(f"Restore the previous settings in this database with {join(command)}")
    return "\n".join(out)


def strategy_detail(data):
    if data.get("installed_plugin"):
        return f"{data['name']}  {data['summary']} Use `advise --set {data['name']}` to preview it."
    lines = [f"{data['name']} [{data['kind']}]  {data['summary']}", f"Practice evidence: {data['evidence']}"]
    if data.get("evidence_note"):
        lines.append(data["evidence_note"])
    for key, param in data["parameters"].items():
        bounds = []
        if "minimum" in param:
            bounds.append(f"minimum {param['minimum']}")
        if "maximum" in param:
            bounds.append(f"maximum {param['maximum']}")
        extra = f" ({', '.join(bounds)})" if bounds else ""
        lines.append(f"  {data['name']}.{key}={parameter_text(param['default'])}  {param['help']}{extra}")
    return "\n".join(lines)


def strategies_text(listed, profiles: dict, *, plugins=()) -> str:
    out = ["Strategies (kind, evidence for the underlying practice):"]
    for s in listed:
        settings = ", ".join(f"{k}={parameter_text(p.default)}" for k, p in s.params.items())
        out.append(f"  {s.name}  [{s.kind}; {s.evidence}]  {s.summary}"
                   + (f"  ({settings})" if settings else ""))  # fmt: skip
    if plugins:
        out.append("Installed plugin names: " + ", ".join(plugins))
    out.append("Profiles (adopt with `daymark profile NAME`):")
    for name, profile in profiles.items():
        uses = ", ".join(x["use"] for x in profile["strategies"]) or "none"
        out.append(f"  {name}: {uses}")
    return "\n".join(out)


def saved_profiles_text(entries) -> str:
    if isinstance(entries, dict):
        return profile_text(entries["profile"]) + f"\nsaved version {entries['version']}"
    return "\n".join(
        f"{entry['name']}  version {entry['version']}" for entry in entries
    ) or "No saved profiles. Create one with `daymark profile --save-as NAME`."


def agenda_data(view, now=None, *, brief=False):
    window = view.get("window")

    def row(item):
        data = compact(list_record(item, now) if brief or window else item)
        if window:
            deadline = item["deadline"]
            data["deadline_exact"] = {key: deadline[key] for key in ("date", "at", "timezone") if deadline.get(key)}
            if deadline.get("at"):
                data["viewer_deadline"] = when({"at": deadline["at"], "timezone": window["timezone"]})
        return data

    result = {}
    for key, value in view.items():
        if key in {"upcoming", "civil_dates"}:
            result[key] = {day: [row(item) for item in items] for day, items in value.items()}
        elif isinstance(value, list):
            result[key] = [row(item) for item in value]
        else:
            result[key] = value
    return result


def _local_agenda_text(view, now):
    data = agenda_data(view, now)
    window = data["window"]
    out = [f"Hard deadlines in {window['timezone']}, {window['from']} through {window['through']}."]
    sections = [
        ("OVERDUE", data["overdue"]), ("TODAY", data["today"]), *data["upcoming"].items(),
        *[(f"DATE ONLY · {day}", items) for day, items in data["civil_dates"].items()],
    ]
    for heading, items in sections:
        if items:
            out.append(f"{heading} ({len(items)})")
        for item in items:
            zone = item["deadline_exact"]["timezone"]
            if "viewer_deadline" in item:
                timing = item["viewer_deadline"]
                if zone != window["timezone"]:
                    timing += " (recorded " + item["deadline"] + ")"
            else:
                timing = item["deadline"] + " " + zone + " (date only)"
            status = f" [{item['status']}]" if item["status"] != "open" else ""
            title = item["title"] or f"({item['kind']})"
            out.append(_single_line(f"  {item['id']}  {title}  {timing}{status}"))
    if len(out) == 1:
        out.append("No hard deadlines in this window.")
    return "\n".join(out)


def untriaged_line(count: int) -> str:
    """The one line a working view says about captures nobody has decided on."""
    return f"{count} awaiting triage (captured, undecided; daymark triage lists them)"


def triage_queue_text(rows, *, mcp=False) -> str:
    """Captures awaiting triage, oldest first, one per line: id, title, project, type, source and age."""
    if not rows:
        return "Nothing is awaiting triage."
    lines = []
    for row in rows:
        facts = [x for x in (row["project_id"], row.get("type"), row.get("source")) if x]
        age = "today" if not row["age_days"] else f"{row['age_days']}d"
        lines.append(_single_line(f"{row['id']}  {row['title']}  [{', '.join(facts)}]  {age}"))
    decide = "daymark_act triage id=ID disposition=accept|icebox|dismiss|bank" if mcp else \
        "daymark triage ID --accept | --icebox | --dismiss | --bank"
    lines.append(f"{len(rows)} awaiting triage, oldest first. Decide each: {decide}")
    return "\n".join(lines)


def agenda_text(view: dict, now=None) -> str:
    if "window" in view:
        return _local_agenda_text(view, now)
    now = normalize_now(now)
    today, earlier = [], []
    for item in view["today"]:
        due_today = item["deadline"] and day_offset(item["deadline"], now) == 0
        planned_before = item["planned"] and day_offset(item["planned"], now) < 0
        group = earlier if planned_before and not due_today else today
        group.append(item)
    out = []
    for items, label in ((view["overdue"], "OVERDUE"), (today, "TODAY"), (earlier, "PLANNED EARLIER")):
        if items:
            out.append(f"{label} ({len(items)})")
            out.extend("  " + line(item, now) for item in items)
    for day, items in view["upcoming"].items():
        out.append(day)
        out.extend("  " + line(item, now, reason=False) for item in items)
    for key, label in (("waiting", "WAITING"), ("proposed", "PROPOSED, awaiting a decision")):
        if items := view.get(key):
            out.append(f"{label} ({len(items)})")
            out.extend("  " + line(item, now, reason=False) for item in items)
    if view.get("later_or_undated"):
        out.append(f"{view['later_or_undated']} more later or undated; see `daymark ready`.")
    if view.get("untriaged"):
        out.append(untriaged_line(view["untriaged"]))
    empty = "No hard deadlines in this window." if "waiting" not in view else "Nothing scheduled, waiting or proposed."
    return "\n".join(out) if out else empty


def activity_text(view: dict, *, session=None, mcp=False, limit=20) -> str:
    """One line per change; full note text remains available in JSON and show."""
    out = []
    for event in view["events"]:
        who = f" by {event['actor']}" if event["actor"] else ""
        title = " ".join(event["title"].split())
        row = f"{event['seq']}  {event['at'][:16]}  {event['action']}{who}  {event['id']}  {title}"
        if note := event.get("note"):
            text = " ".join(note["text"].split())
            row += " — " + (text if len(text) <= 240 else text[:239] + "…")
        elif event["action"] == "update" and event.get("changed"):
            row += "  [" + ", ".join(event["changed"]) + "]"
        out.append(_single_line(row))
    if not out:
        out.append("No activity.")
    out.append(f"cursor {view['cursor']}")
    if "checkpoint" in view:
        out.append(f"checkpoint {view['checkpoint']}")
    if view["cursor"] < view["head"]:
        options = {"after": view.get("checkpoint", view["cursor"])}
        if limit != 20:
            options["limit"] = limit
        hint = _read_hint("activity", options, session, mcp)
        out.append(f"More changes: {hint}")
        if not mcp and session and "endpoint" in session:
            out.append("Use the same service URL and credential for this read.")
    return "\n".join(out)


def watch_text(result: dict, *, ids=(), mcp=False) -> str:
    """The change that ended a watch, or a timeout, with how to keep watching."""
    if result["status"] == "event":
        page = {"events": [result["event"]], "cursor": result["cursor"], "head": result["cursor"]}
        out = activity_text(page, mcp=mcp).split("\n")[:1]
    else:
        out = ["timeout: nothing matched. This is not an answer."]
    if mcp:
        out.append(f"Keep watching: daymark_view view=watch after={result['cursor']}")
    else:
        out.append("Keep watching: " + " ".join(["daymark watch", *ids, "--after", str(result["cursor"])]))
    return "\n".join(out)


def inbox_text(view: dict, *, mcp=False) -> str:
    """What is addressed to one actor, then how to read on."""
    out = [f"inbox for {view['for']}: {view['waking']} waiting"]
    for item in view["to_answer"]:
        out.append(_single_line(f"  answer  {item['id']}  {item['question']}  (from {item['from']})"))
    for item in view["to_do"]:
        out.append(_single_line(f"  to do  {item['id']}  {item['title']}"))
    for item in view["answered"]:
        out.append(_single_line(f"  answered  {item['id']}  {item['title']} — {item['answer']['by']}: {item['answer']['text']}"))
    for item in view["followups"]:
        out.append(_single_line(f"  follow up  {item['id']}  {item['title']}"))
    for item in view["mentions"]:
        out.append(_single_line(f"  mention  {item['id']}  by {item['by']}: {item['text']}"))
    out.append(f"cursor {view['cursor']}" + ("  (more after it)" if view["more"] else ""))
    hint = (f"daymark_view view=inbox for={view['for']} after={view['cursor']}" if mcp
            else f"daymark inbox --for {view['for']} --after {view['cursor']}")
    out.append("Next read: " + hint)
    return "\n".join(out)


def digest_text(view: dict, *, mcp=False) -> str:
    """For a person: what needs them, then what changed since they last marked it seen."""
    who = view["for"]
    out = [f"digest for {who}: {view['unseen']} changes by others since your mark ({view['since']})"]
    if view["to_answer"]:
        out.append(f"Waiting on your answer ({len(view['to_answer'])}):")
        for item in view["to_answer"]:
            out.append(_single_line(f"  {item['id']}  {item['question']}  (from {item['from']})"))
    if view["to_do"]:
        out.append(f"Ready for you ({len(view['to_do'])}):")
        for item in view["to_do"]:
            out.append(_single_line(f"  {item['id']}  {item['title']}"))
    if view["to_reassess"]:
        out.append("Conditions to reassess: " + ", ".join(view["to_reassess"][:8]))
    if view["changes"]:
        out.append("Changed:")
        for group in view["changes"]:
            out.append(_single_line(
                f"  {group['id']}  {group['title']} · {group['count']} by {', '.join(group['by'])}"
                + (f" · {group['latest']}" if group["latest"] else "")
            ))
        if view["changes_not_shown"]:
            out.append(f"  and {view['changes_not_shown']} more tasks")
    if not (view["to_answer"] or view["to_do"] or view["to_reassess"] or view["changes"]):
        out.append("Nothing new.")
    if view["through"] > view["since"]:
        mark = (f"daymark_act action=seen recipient={who} expected_version={view['through']}" if mcp
                else f"daymark seen --for {who} --through {view['through']}")
        out.append(("More changes follow. " if view["more"] else "") + "When read, mark it: " + mark)
    return "\n".join(out)


def note_text(note: dict) -> str:
    who = f" by {note['author']}" if note.get("author") else ""
    end = "…" if note.get("truncated") else ""
    return f"note {note['id']}  {note['at']}{who}  {note['text']}{end}"


def comparison_text(view: dict) -> str:
    import json

    out = [f"{view['id']}  version {view['from_version']} → {view['to_version']}"]
    if not view["available"]:
        reason = "The recorded snapshots disagree." if view["reason"] == "ambiguous_history" else "The reviewed version is missing from this history."
        return "\n".join([*out, reason, "Review the current record with the person before deciding."])
    for change in view["fields"]:
        if change.get("values_hidden"):
            out.append(f"  {change['field']} changed (opaque value)")
            continue
        sides = []
        for key in ("before", "after"):
            side = json.dumps(change[key], ensure_ascii=False, separators=(",", ":"))
            if info := change.get("previews", {}).get(key):
                side = f"{side} [excerpt at {info['offset']} of {info['length']} characters]"
            sides.append(side)
        out.append(f"  {change['field']}  {sides[0]} → {sides[1]}")
    if notes := view.get("notes"):
        out.append(f"  notes: {notes['added']} added, {notes['removed']} removed, {notes['edited']} edited"
                   + (", order changed" if notes["reordered"] else ""))
        for kind in ("added", "removed", "edited"):
            for note in notes.get(kind + "_notes", []):
                out.append(f"    {kind} {note_text(note)}")
    if not view["fields"] and not view.get("notes"):
        out.append("No net field changes between these versions.")
    return "\n".join(out)


def source_text(ref: dict) -> str:
    return f"source {ref['system']}:{ref['kind']}:{ref['id']}"


def _blocker_labels(view):
    named = {row["id"]: row for row in view.get("blockers", [])}
    labels = []
    for id in view["blocked_by"]:
        row = named.get(id)
        if row and "title" in row:
            title = row["title"] + ("…" if row.get("truncated") else "")
            labels.append(f"{id}  {title} [{row['status']}]")
        else:
            labels.append(id)
    return ", ".join(labels)


def _decision_line(data):
    access = data.get("decision_access") or {}
    allowed = access.get("policy_allows")
    if allowed is None:
        line = "Workspace policy permission for this actor is unknown."
    elif allowed:
        if access.get("rule") == "named_deciders":
            line = f"Workspace policy names {access['actor']} as a proposal decider."
        elif access.get("rule") == "any_writer":
            line = f"Workspace policy permits any writer, including {access['actor']}, to accept or dismiss."
        else:
            line = f"Workspace policy permits {access['actor']} to accept or dismiss."
        line += " The person's decision is still required."
    else:
        line = f"Workspace policy does not permit {access['actor']} to accept or dismiss."
    return line + (" This MCP session is read-only." if access.get("session_read_only") else "")


def _cycle_line(id, cycle):
    chain = id + "".join(f" → {step['relation']} {step['id']}" for step in cycle)
    return f"Circular wait. {chain}. Review the prerequisite or parent link."


def _resume_line(view):
    if view["if_resumed_now"]["earliest_start"] == "clear":
        return "Resuming now clears the future start and cancels all active reminders. The deadline stays in place."
    return "Resuming now keeps the existing schedule, including any active reminders and deadline."


def brief_text(view: dict, *, timezone="UTC", session=None, mcp=False, source=None) -> str:
    clipped = view.get("truncated", [])
    title = view["title"] + ("…" if "title" in clipped else "")
    archived = "archived, " if view.get("archived") else ""
    out = [f"{view['id']}  {title}  [{archived}{view['status']}, version {view['version']}]"]
    if view.get("status") == "proposed":
        out.append(_decision_line(view))
    if view.get("review_token"):
        out.append(f"Review token: {view['review_token']}")
    if view.get("scheduled_at") and view["kind"] == "reminder":
        schedule = when({"at": view["scheduled_at"], "timezone": timezone})
        out.append(f"{view['reminder_state']} at {schedule} for {view['recipient_id']} via {view['channel']}")
        if view.get("task_id"):
            out.append(f"Task: {view['task_id']}")
        if view.get("held_for_decision"):
            out.append("Delivery waits for the linked proposal to be accepted.")
        if view.get("retry_at"):
            out.append("Retry from " + when({"at": view["retry_at"], "timezone": timezone}))
        if view["reminder_state"] == "delivered" and view["channel"] == "recording":
            out.append("Recorded locally.")
    if "readiness" in view:
        state = view["readiness"]
        out.append("Ready now" if state["ready"] else "Not ready: " + ", ".join(state["reasons"]))
        if state.get("cycle"):
            out.append(_cycle_line(view["id"], state["cycle"]))
    if "if_resumed_now" in view:
        out.append(_resume_line(view))
    if "next_move" in view:
        out.append("Next move: " + view["next_move"])
    if rule := view.get("recurrence"):
        pace = "from completion" if rule["mode"] == "after_completion" else "on a fixed schedule"
        date = "deadline" if rule["advances"] == "deadline" else "planned day"
        series = f" in series {view['series_id']}" if view.get("series_id") else ""
        out.append(f"Round {rule['occurrence_index'] + 1}{series}. {rule['rule']} {pace} "
                   f"({rule['timezone']}). Generated rounds advance the {date}.")
    if "claim" in view:
        out.append(f"Claim: {view['claim']['owner']} until {view['claim']['until']}")
    if "waiting_on" in view:
        out.append("Waiting on: " + view["waiting_on"] + ("…" if "waiting_on" in clipped else ""))
    out.extend(source_text(ref) for ref in view.get("source_refs", []))
    if extra := view["omitted"].get("source_refs"):
        out.append(f"{extra} more sources in full detail")
    if "description" in view:
        out.append(view["description"] + ("…" if "description" in clipped else ""))
    for key, label in (("deadline", "Due"), ("planned", "Plan"), ("earliest_start", "Start"),
                       ("latest_target", "Target")):
        if key in view:
            out.append(f"{label}: {when(view[key])}")
    for key in ("blocked_by", "active_children"):
        if view[key]:
            extra = view["omitted"][key]
            out.append(key.replace("_", " ") + ": " + (_blocker_labels(view) if key == "blocked_by" else ", ".join(view[key]))
                       + (f" (+{extra} more)" if extra else ""))
    omitted_notes = view["omitted"]["notes"]
    selector = {"source": source} if source is not None else {"id": view["id"]}
    more_tags = False
    for key, label in (("label_ids", "Labels"), ("context_ids", "Contexts")):
        if values := view.get(key):
            remaining = view["omitted"].get(key, 0)
            more_tags = more_tags or bool(remaining)
            out.append(_single_line(f"{label}: " + ", ".join(values) + (f" (+{remaining} more)" if remaining else "")))
    if not mcp and session and "endpoint" in session and (more_tags or omitted_notes or any(n.get("truncated") for n in view["notes"])):
        out.append("For the following reads, append the show arguments to your original daymark --url and --token-env options.")
    if more_tags:
        out.append("Read all labels and contexts: " + _read_hint("show", selector, session, mcp))
    if omitted_notes:
        hint = _read_hint("show", {**selector, "before_note": view["next_before_note"]}, session, mcp)
        out.append(f"{omitted_notes} earlier notes. Read older notes: {hint}")
    if view["omitted"]["newer_notes"]:
        out.append(f"{view['omitted']['newer_notes']} newer notes outside this page")
    for note in view["notes"]:
        out.append(note_text(note))
        if note.get("truncated"):
            hint = _read_hint("show", {**selector, "note": note["id"]}, session, mcp)
            out.append(f"Read full note: {hint}")
    return "\n".join(out)


def recurrence_forecast_text(view: dict) -> str:
    lines = [
        f"Calendar forecast for {view['id']} v{view['version']} at {view['evaluated_at']}",
        f"If {view['action']} took effect at that instant, this round would be {view['status']}.",
    ]
    successor = view["successor"]
    if successor:
        lines.append(f"Would create {successor['id']} (round {successor['occurrence_index'] + 1}).")
        for field, label in (("planned", "Plan"), ("deadline", "Deadline")):
            if successor[field]:
                lines.append(f"{label} {when(successor[field])}")
    else:
        lines.append({
            "recurrence_ended": "No new round under this rule at that instant.",
            "next_round_previously_created": "No new round. This slot has already been recorded, even if later deleted.",
            "successor_id_reserved": "No new round. The fallback ID is already reserved.",
        }[view["outcome"]])
    lines.append("Refresh before deciding. This snapshot covers recurrence only.")
    return "\n".join(lines)


def show_text(ctx: dict, now=None, *, workspace=None, mcp=False) -> str:
    item = ctx["entity"]
    out = [line(item, now, multiline=True)]
    from .paths import path_brief

    if path := path_brief(item):
        out.extend(_path_lines(path, receipt_verified=ctx.get("receipt_verified")))
    if item.get("status") == "proposed":
        out.append(_decision_line(ctx))
    if ctx.get("review_token"):
        out.append(f"Review token: {ctx['review_token']}")
    if claim_holder(item, normalize_now(now)):
        out.append(f"claim expires: {item['claim_until']}")
    if asked := open_question(item):
        key = inbox_question_key(workspace or item["workspace"], item["id"], asked)
        if mcp:
            hint = f"daymark_act action=answer id={item['id']} question_key={key}"
        else:
            hint = join(["daymark", "answer", "--if-question", key, item["id"]])
        out.append(_single_line(f"open question for {asked['to']} from {asked['by']}: answer with {hint}"))
    if "readiness" in ctx:
        state = ctx["readiness"]
        reasons = {
            "active_children": "finish child work " + ", ".join(state["active_children"]),
            "future_start": "start has not arrived",
            "future_round": "this round starts on its planned day",
            "claimed_elsewhere": "claimed by another actor",
            "dependencies": "waiting for " + ", ".join(ctx["blocked_by"]),
            "proposed": "awaiting a decision",
        }
        why = ", ".join(reasons.get(code, code) for code in state["reasons"])
        out.append("Ready now" if state["ready"] else "Not ready: " + why)
        if state.get("cycle"):
            out.append(_cycle_line(item["id"], state["cycle"]))
    out.extend(source_text(ref) for ref in item["source_refs"])
    intake = intake_record(item)
    if isinstance(intake.get("source"), str) and intake["source"]:
        out.append(_single_line(f"captured from {intake['source']}"))
    if isinstance(intake.get("meta"), dict) and intake["meta"]:
        out.append(_single_line("capture: " + ", ".join(f"{k}={v}" for k, v in intake["meta"].items())))
    if item["description"]:
        out.append(item["description"])
    for key, label in (
        ("deadline", "deadline (hard)"),
        ("planned", "planned (intention)"),
        ("earliest_start", "not before"),
        ("latest_target", "target (soft)"),
    ):
        if item[key]:
            said = item[key].get("expression")
            out.append(f"{label}: {when(item[key])}" + (f'  (said: "{said}")' if said else ""))
    if item["recurrence"]:
        rule = item["recurrence"]
        out.append(f"repeats: {rule['rule']} ({rule['mode']}, {rule['timezone']})")
    for key in ("project_id", "parent_id", "goal_id", "assignee_id", "delegate_id"):
        if item.get(key):
            out.append(f"{key.removesuffix('_id')}: {item[key]}")
    if item["kind"] == "actor":
        if item.get("actor_type"):
            out.append(f"actor_type: {item['actor_type']}")
        if item.get("aliases"):
            out.append("aliases: " + ", ".join(item["aliases"]))
        if item.get("messaging_principal"):
            out.append(f"principal: {item['messaging_principal']}")
    if item.get("actual_duration_minutes") is not None:
        out.append(f"actual duration: {item['actual_duration_minutes']} min")
    if item.get("bank"):
        bk = item["bank"]
        parts = ["since " + str(bk["since"])[:10]]
        if bk.get("recheck_after"):
            parts.append("recheck after " + when(bk["recheck_after"]))
        if bk.get("about"):
            parts.append("about " + ", ".join(bk["about"]))
        if bk.get("checked_at"):
            parts.append("kept " + str(bk["checked_at"])[:10])
        out.append("banked: " + ", ".join(parts))
    if item.get("obviated"):
        ob = item["obviated"]
        who = ob.get("by_actor") or "unknown"
        proposed = f", proposed by {ob['proposed_by']}" if ob.get("proposed_by") else ""
        out.append(_single_line(f"obviated by {ob['by']} ({who}{proposed}, {str(ob['at'])[:10]}): {ob['evidence']}"))
    if item.get("waiting_detail"):
        wd = item["waiting_detail"]
        parts = [f"nudges {wd.get('nudge_count', 0)}"]
        if wd.get("asked_on"):
            parts.append("asked " + when(wd["asked_on"]))
        if wd.get("next_nudge"):
            parts.append("next nudge " + when(wd["next_nudge"]))
        out.append("waiting detail: " + ", ".join(parts))
    if item["kind"] == "day":
        if item.get("day_date"):
            out.append(f"day: {item['day_date']}")
        if item.get("capacity_minutes") is not None:
            out.append(f"capacity: {item['capacity_minutes']} min")
        if item.get("planned_task_ids"):
            out.append("planned tasks: " + ", ".join(item["planned_task_ids"]))
    if ctx.get("whose_move"):
        wm = ctx["whose_move"]
        who = wm["actor"] or "unassigned"
        out.append(f"whose move: {who} ({wm['role']}, {wm['reason']})")
    for key, label in (("label_ids", "labels"), ("context_ids", "contexts")):
        if item.get(key):
            out.append(_single_line(label + ": " + ", ".join(item[key])))
    for check in item["checklist"]:
        out.append(f"  [{'x' if check['completed'] else ' '}] {check['text']}")
    if ctx["blocked_by"]:
        out.append("blocked by: " + _blocker_labels(ctx))
    if ctx["dependents"]:
        out.append("unblocks: " + ", ".join(ctx["dependents"]))
    for child in ctx["children"]:
        out.append(f"  child {child['id']}  {child['title']}  [{child['status']}]")
    if "if_resumed_now" in ctx:
        out.append(_resume_line(ctx))
    for reminder in ctx["reminders"]:
        out.append(
            f"  reminder {reminder['id']} at {reminder['scheduled_at']} [{reminder['state']}]"
        )
    for note in item["notes"]:
        author = f" {note['author']}" if note["author"] else ""
        out.append(f"note {note['at'][:16]}{author}: {note['text']}")
    if ctx["history"]:
        trail = ", ".join(
            f"{e['action']} {e['at'][:10]}" + (f" by {e['actor']}" if e.get("actor") else "")
            for e in reversed(ctx["history"])
        )
        out.append(f"history: {trail}")
    out.append(f"version {item['version']}")
    return "\n".join(out)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def actors_text(items) -> str:
    if not items:
        return "No actors."
    lines = []
    for item in items:
        bits = [item.get("actor_type") or "actor"]
        if item.get("aliases"):
            bits.append("aliases: " + ", ".join(item["aliases"]))
        if item.get("messaging_principal"):
            bits.append("principal: " + item["messaging_principal"])
        lines.append(f"{item['id']}  {item['title']}  [{'; '.join(bits)}]")
    return "\n".join(lines)


def unified_inbox_text(view) -> str:
    if not view["items"]:
        return f"Inbox for {view['for']} (0 items across {len(view['workspaces'])} workspaces)."
    lines = [
        (
            f"Inbox for {view['for']} ({len(view['items'])} items, "
            f"push={view['push_count']}, digest={view['digest_count']}, mode={view['push_mode']}):"
        )
    ]
    for item in view["items"]:
        label = item.get("question") or item.get("title") or item["id"]
        lines.append(
            f"  [{item['workspace']}] {item['id']}  ({item['reason']}, {item['delivery']})  {label}"
        )
    return "\n".join(lines)


def ritual_text(view) -> str:
    kind = view["ritual"]
    if kind == "opening":
        lines = [f"Daily opening — {view['date']}"]
        lines.append(day_text(view["day"]))
        lines.append(f"Today actions ({len(view['today_actions'])}):")
        for item in view["today_actions"]:
            lines.append(f"  {item['id']}  {item['title']}")
        if view["decisions"]:
            lines.append(f"Decisions ({len(view['decisions'])}):")
            for q in view["decisions"]:
                lines.append(f"  {q['id']}  {q['question']}")
        if view["due_nudges"]:
            lines.append(f"Due nudges ({len(view['due_nudges'])}):")
            for n in view["due_nudges"]:
                lines.append(f"  {n['id']}  {n['title']} (waiting on {n['waiting_on']})")
        return "\n".join(lines)
    if kind == "close":
        lines = [view["receipt"]]
        for item in view["completed"]:
            dur = f" ({item['actual_duration_minutes']}m)" if item.get("actual_duration_minutes") else ""
            lines.append(f"  done  {item['id']}  {item['title']}{dur}")
        return "\n".join(lines)
    lines = [
        (
            f"Maintenance (stale >= {view['stale_days']}d): "
            f"{len(view['stale'])} stale, {len(view['due_nudges'])} due nudges, "
            f"{len(view['projects_without_next_action'])} projects without next action, "
            f"{len(view['to_reassess'])} conditions to reassess"
        )
    ]
    for item in view["stale"]:
        lines.append(f"  stale {item['age_days']}d  {item['id']}  {item['title']}")
    for proj in view["projects_without_next_action"]:
        lines.append(f"  no next action  {proj['id']}  {proj['title']}")
    return "\n".join(lines)


def grants_text(items) -> str:
    if not items:
        return "No standing grants."
    lines = []
    for g in items:
        state = "active" if g.get("active") and not g.get("expired") else ("expired" if g.get("expired") else "revoked")
        kind = f" kind={g['response_kind']}" if g.get("response_kind") else ""
        lines.append(
            f"{g['id']}  {g['scope']}  for={g['grantee']}{kind}  by={g['granted_by']}  [{state}]"
        )
    return "\n".join(lines)


def day_text(view) -> str:
    head = [f"Day {view['date']}"]
    if view["capacity_minutes"] is not None:
        head.append(f"capacity {view['capacity_minutes']}m")
    head.append(f"planned {view['planned_minutes']}m")
    if view["actual_minutes"]:
        head.append(f"actual {view['actual_minutes']}m")
    if view["remaining_capacity_minutes"] is not None:
        head.append(f"remaining {view['remaining_capacity_minutes']}m")
    lines = ["  ".join(head)]
    for task in view["tasks"]:
        est = f" ({task['estimate_minutes']}m)" if task.get("estimate_minutes") else ""
        lines.append(f"  {task['id']}  {task['title']}  [{task['status']}]{est}")
    if not view["tasks"]:
        lines.append("  No planned tasks.")
    return "\n".join(lines)


def _rollup_text(rollup: dict, health: dict | None = None) -> str:
    parts = [f"{rollup['done']}/{rollup['total']} done ({rollup['percent_done']}%)"]
    if rollup["overdue"]:
        parts.append(f"{rollup['overdue']} overdue")
    if health:
        for key, word in (
            ("blocked", "blocked"),
            ("past_milestone", "past their milestone"),
            ("dependency_conflicts", "date conflicts"),
            ("warnings", "warnings"),
        ):
            if health[key]:
                parts.append(f"{health[key]} {word}")
    if rollup["earliest_start"] or rollup["latest_end"]:
        parts.append(f"{rollup['earliest_start'] or '?'} to {rollup['latest_end'] or '?'}")
    if rollup["milestones"]:
        parts.append(_plural(rollup["milestones"], "milestone"))
    for key, total in sorted(rollup.get("sums", {}).items()):
        parts.append(f"{key} {total:g}")
    if rollup["proposed"]:
        parts.append(f"{rollup['proposed']} proposed")
    return ", ".join(parts)


def _card(card: dict, view: dict, now, *, skip=()) -> str:
    names = {p["id"]: p["title"] or p["id"] for p in view["people"]}
    tags = []
    if card.get("type") and "type" not in skip:
        tags.append(card["type"])
    dates = card["plan"]
    if dates["start"] or dates["end"]:
        tags.append(f"{dates['start'] or '?'}..{dates['end'] or '?'}")
    if card["assignee_id"] and "assignee" not in skip:
        tags.append("owner " + names.get(card["assignee_id"], card["assignee_id"]))
    if card["milestone_id"] and "milestone" not in skip:
        tags.append("for " + card["milestone_id"])
    if card["parent_id"] and "parent" not in skip:
        tags.append("in " + card["parent_id"])
    for key, value in sorted(card["values"].items()):
        if key not in skip:
            shown = ",".join(value) if isinstance(value, list) else value
            tags.append(f"{key}={shown}")
    base = line({**card, "stage": None}, now)
    return base + ("  " + _single_line("  ".join(tags)) if tags else "")


def plan_groups(view: dict, by: str) -> list[tuple[str, list]]:
    cards = view["tasks"]
    if by == "stage":
        return [
            (
                f"{s['label'].upper()} ({{n}})  [{s['id']}: {s['status']}]",
                [c for c in cards if c["plan"]["stage"] == s["id"]],
            )
            for s in view["stages"]
        ]
    if by == "milestone":
        groups = [
            (
                f"MILESTONE {m['id']} {m['title']} ({{n}})  [{m['date'] or 'undated'}; "
                f"{m['done']}/{m['total']} done" + ("; reached" if m["reached"] else "") + "]",
                [c for c in cards if c["milestone_id"] == m["id"]],
            )
            for m in view["milestones"]
        ]
        known = {m["id"] for m in view["milestones"]}
        rest = [c for c in cards if c["milestone_id"] not in known and not c["milestone"]]
        return [*groups, ("NO MILESTONE ({n})", rest)]
    if by in {"type", "parent", "assignee"}:
        key = {"type": "type", "parent": "parent_id", "assignee": "assignee_id"}[by]
        titles = {c["id"]: c["title"] for c in cards}
        titles.update({p["id"]: p["title"] for p in view["people"]})
        titles.update({t["id"]: t["label"] for t in view["types"]})
        order = list(dict.fromkeys(c[key] for c in cards))
        return [
            (
                (f"{titles.get(v, v)} [{v}]" if v else f"NO {by.upper()}") + " ({n})",
                [c for c in cards if c[key] == v],
            )
            for v in sorted(order, key=lambda v: (v is None, str(v)))
        ]
    field = next((f for f in view["fields"] if f["id"] == by), None)
    if field is None:
        raise DomainError(
            "invalid",
            "Group by stage, milestone, type, parent, assignee or a field",
            [f["id"] for f in view["fields"]],
        )
    labels = {o["id"]: o["label"] for o in field["options"]}
    found = []
    for card in cards:
        value = card["values"].get(by)
        for item in value if isinstance(value, list) else [value]:
            if item not in found:
                found.append(item)
    return [
        (
            (f"{field['label']}: {labels.get(v, v)}" if v is not None else f"NO {field['label']}")
            + " ({n})",
            [
                c
                for c in cards
                if v == c["values"].get(by)
                or (isinstance(c["values"].get(by), list) and v in c["values"][by])
            ],
        )
        for v in sorted(found, key=lambda v: (v is None, str(v)))
    ]


def plan_text(view: dict, now=None, by: str = "stage") -> str:
    """A project grouped (by stage unless asked), tasks in its manual order."""
    project = view["project"]
    head = _rollup_text(view["rollup"], view["health"])
    out = [f"{project['id']}  {project['title'] or '(project)'}  [{head}]"]
    facts = view["facts"]
    known = [f"{k} {facts[k]}" for k in ("start", "end", "deadline") if facts[k]]
    if facts["lead"]:
        lead = {p["id"]: p["title"] for p in view["people"]}.get(facts["lead"], facts["lead"])
        known.append("lead " + lead)
    if facts["goal"]:
        known.append(f"goal {facts['goal']['id']}")
    if known:
        out.append("  ".join(known))
    if project.get("managed_by"):
        out.append(
            f"managed by {project['managed_by']}: read-only for applications that edit plans"
        )
    skip = {
        "stage": (),
        "milestone": ("milestone",),
        "type": ("type",),
        "parent": ("parent",),
        "assignee": ("assignee",),
    }.get(by, (by,))
    for title, cards in plan_groups(view, by):
        if not cards and by not in {"stage", "milestone"}:
            continue
        out.append(_single_line(title.replace("{n}", str(len(cards)))))
        out.extend("  " + _card(card, view, now, skip=skip) for card in cards)
    if view["proposed"]:
        out.append(f"PROPOSED, awaiting a decision ({len(view['proposed'])})")
        out.extend("  " + line(item, now, reason=False) for item in view["proposed"])
    on_board = {card["id"] for card in view["tasks"]}
    if untriaged := [item for item in view.get("untriaged", ()) if item["id"] not in on_board]:
        out.append(f"AWAITING TRIAGE, captured and undecided ({len(untriaged)})")
        out.extend("  " + line(item, now, reason=False) for item in untriaged)
    if unstaged := view.get("unstaged"):
        out.append(f"ON NO STAGE, this board has none for their status ({len(unstaged)})")
        out.extend("  " + line(item, now, reason=False) for item in unstaged)
    for ref in view["external_dependencies"]:
        row = (
            f"outside this project: {ref['id']} {ref['title']} [{ref['status']}] "
            f"blocks {', '.join(ref['dependents'])}"
        )
        out.append(_single_line(row))
    for fact in view["dependency_conflicts"]:
        out.append(
            f"date conflict: {fact['item']} starts {fact['start']} before "
            f"{fact['blocker']} ends {fact['blocker_end']}"
        )
    for warning in view["warnings"]:
        out.append(f"warning: {warning['item']} {warning['code']} {warning['detail']}")
    out.append(f"cursor {view['cursor']}")
    return "\n".join(out)


def projects_text(view: dict) -> str:
    out = [
        f"{p['id']}  {p['title'] or '(project)'}  [{_rollup_text(p['rollup'], p['health'])}"
        + (f"; {p['status']}" if p["status"] != "open" else "")
        + (f"; managed by {p['managed_by']}" if p["managed_by"] else "")
        + "]"
        for p in view["projects"]
    ]
    if "scope" in view:
        label = view["scope"] or "(unscoped)"
        if not out:
            return f"No projects in {label}."
        out.insert(0, f"Projects in {label}. Counts include all members of each project.")
    return "\n".join(out) if out else "No projects. Create one with `daymark project add TITLE`."


def tree_text(node: dict, depth: int = 0) -> str:
    tag = f" {node['type']}" if node.get("type") else ""
    text = (
        "  " * depth
        + f"{node['id']}  {node['title'] or '(' + node['kind'] + ')'}  [{node['status']}{tag}]"
    )
    lines = [_single_line(text) + (f"  (+{node['more']} below)" if node.get("more") else "")]
    lines.extend(tree_text(child, depth + 1) for child in node.get("children", []))
    return "\n".join(lines)


def _measure_text(measure: dict | None) -> str | None:
    if not measure:
        return None
    unit = f" {measure['unit']}" if measure.get("unit") else ""
    current = "?" if measure.get("current") is None else f"{measure['current']:g}"
    percent = f" ({measure['percent']}%)" if measure.get("percent") is not None else ""
    return f"{measure['label']} {current}/{measure['target']:g}{unit}{percent}"


def goal_text(view: dict) -> str:
    goal, rollup = view["goal"], view["rollup"]
    parts = [f"{rollup['done']}/{rollup['total']} done ({rollup['percent_done']}%)"]
    if rollup["at_risk"]:
        parts.append(f"{rollup['at_risk']} at risk")
    if view["target"]["end"]:
        parts.append("target " + view["target"]["end"])
    out = [f"{goal['id']}  {goal['title'] or '(goal)'}  [{'; '.join(parts)}; {view['status']}]"]
    measure = _measure_text(view["measure"])
    if measure:
        out.append("measure: " + measure)
    for project in view["projects"]:
        out.append(
            f"  project {project['id']}  {project['title']}  "
            f"[{project['done']}/{project['total']} done ({project['percent_done']}%)]"
        )
    if view["tasks"]:
        out.append("  tasks: " + ", ".join(view["tasks"]))
    if view["at_risk"]:
        out.append("  at risk: " + ", ".join(view["at_risk"]))
    return "\n".join(out)


def goals_text(view: dict) -> str:
    out = []
    for goal in view["goals"]:
        rollup = goal["rollup"]
        bits = [f"{rollup['done']}/{rollup['total']} done ({rollup['percent_done']}%)"]
        if rollup["at_risk"]:
            bits.append(f"{rollup['at_risk']} at risk")
        if goal["target"]["end"]:
            bits.append("target " + goal["target"]["end"])
        measure = _measure_text(goal["measure"])
        if measure:
            bits.append(measure)
        out.append(f"{goal['id']}  {goal['title'] or '(goal)'}  [{'; '.join(bits)}]")
    return "\n".join(out) if out else "No goals."


NO_HORIZON_LIMIT = 50


def roadmap_text(data: dict, *, mcp: bool = False) -> str:
    """Concise text rendering of a product roadmap: health, triage queue, releases, initiatives, horizons."""
    proj = data["project"]
    h = data["health"]
    lines = [
        f"{proj['id']}  {proj['title']}  (product roadmap · {h['percent_done']}% done)",
        (
            f"  triage: {h['triage_count']}  now: {h['now_count']}  next: {h['next_count']}  "
            f"later: {h['later_count']}  no horizon: {len(data['horizons'].get('unassigned') or ())}  "
            f"icebox: {h['icebox_count']}  shipped: {h['shipped_count']}  "
            f"bugs: {h['open_bugs']}  perf: {h['perf_items']}"
        ),
    ]
    if data["releases"]:
        lines.append("Releases:")
        for rel in data["releases"]:
            when = f" ({rel['date']})" if rel.get("date") else ""
            lines.append(f"  {rel['id']}  {rel['title']}{when}  {rel['done']}/{rel['total']} done")
    if data["initiatives"]:
        lines.append("Initiatives:")
        for init in data["initiatives"]:
            tag = f"[{init['horizon']}] " if init.get("horizon") else ""
            lines.append(f"  {init['id']}  {tag}{init['title']}  ({init['done']}/{init['total']} done)")
    # Work with no horizon is listed too: a parked task that is not awaiting triage has no other
    # place in this view, and a task must not drop out of the view a person reads (decision A36).
    for lane, label in (("now", "Now"), ("next", "Next"), ("later", "Later"), ("unassigned", "No horizon")):
        items = data["horizons"].get(lane) or ()
        if items:
            lines.append(f"{label} ({len(items)}):")
            # Unplanned work has no bound, and this is a summary: the plan lists it all.
            shown = items[:NO_HORIZON_LIMIT] if lane == "unassigned" else items
            for c in shown:
                # A parked task with no stage of its own reads as the board's Triage lane; in a
                # horizon it is not awaiting triage, so say what it is.
                stage = "parked" if c.get("stage") in (None, "triage") and c.get("status") == "parked" else c.get("stage")
                meta = [x for x in (c.get("type"), c.get("impact"), c.get("appetite"), stage) if x]
                suffix = f"  [{', '.join(meta)}]" if meta else ""
                lines.append(f"  {c['id']}  {c['title']}{suffix}")
            if len(shown) < len(items):
                rest = f'daymark_view {{"view":"plan","id":"{proj["id"]}"}}' if mcp else f"daymark plan {proj['id']}"
                lines.append(f"  and {len(items) - len(shown)} more: {rest}")
    if data["triage"]:
        lines.append(f"Triage ({len(data['triage'])}):")
        for c in data["triage"]:
            meta = [x for x in (c.get("type"), c.get("impact"), c.get("area"), c.get("source")) if x]
            suffix = f"  [{', '.join(meta)}]" if meta else ""
            lines.append(f"  {c['id']}  {c['title']}{suffix}")
    if data.get("proposed"):  # Not in the triage queue: a person accepts or dismisses a proposal.
        lines.append(f"Proposed ({len(data['proposed'])}):")
        lines.extend(f"  {c['id']}  {c['title']}" for c in data["proposed"])
    return "\n".join(lines)


def handoff_text(data: dict, *, mcp: bool = False) -> str:
    """Lean handoff/steering summary: changed instructions before routine work, and what is unanswered."""
    proj = data.get("project")
    header = (
        f"Handoff · {proj['title']} ({proj['id']})"
        if proj
        else f"Handoff · workspace {data['workspace']}"
    )
    if data.get("scope") is not None:
        header += f"  [scope:{data['scope'] or '(unscoped)'}]"
    seen_part = f"seen {data['seen_cursor']}" if data.get("seen_cursor") is not None else "seen local-only"
    counts = data["counts"]
    lines = [
        _single_line(header),
        f"viewer: {data['viewer']}  cursor: {data['cursor']}  {seen_part}",
        (
            f"action required: {counts['action_required']}  "
            f"changed after ack: {counts['changed_after_ack']}  "
            f"unanswered questions: {counts['unanswered_questions']}  "
            f"unanswered instructions: {counts['unanswered_instructions']}  "
            f"in progress: {counts['in_progress']}  "
            f"routine: {counts['routine']}"
            + (f"  banked: {counts['banked']}" if counts.get("banked") else "")
        ),
    ]
    by_id = {item["id"]: item for item in data["items"]}

    def item_tags(item: dict) -> str:
        pickup = item["pickup"]
        tags = [item["status"], f"v{item['version']}", pickup["ack_state"]]
        if pickup.get("seen") is True and not pickup["answered"]:
            tags.append("seen!=answered")
        if item.get("accountable"):
            tags.append("accountable:" + item["accountable"])
        if item.get("delegate"):
            tags.append("delegate:" + item["delegate"])
        if claim := pickup.get("active_claim"):
            tags.append("claimed by " + claim["owner"])
        if item.get("attention_reasons"):
            tags.append(",".join(item["attention_reasons"]))
        return "; ".join(tags)

    def item_line(item: dict) -> str:
        prio = f"P{item['priority']}  " if item.get("priority") else ""
        return _single_line(f"  {item['id']}  {prio}{item['title']}  [{item_tags(item)}]")

    def detail_lines(item: dict, *, show_hints: bool) -> list[str]:
        out = []
        note = item.get("latest_guidance_note")
        if note:
            seq = f" seq {note['seq']}" if note.get("seq") is not None else ""
            out.append(_single_line(f"    guidance ({note.get('author') or 'unknown'}{seq}): {note['text']}"))
        q = item.get("question") or {}
        if q.get("status") == "open":
            seen_lbl = "yes" if q.get("seen_by_recipient") is True else "no" if q.get("seen_by_recipient") is False else "unknown"
            out.append(_single_line(f"    question for {q['to']} (from {q.get('by')}; seen={seen_lbl}, answered=no): {q['text']}"))
            if show_hints and q.get("key"):
                hint = (
                    f'daymark_act {{"action":"answer","id":"{item["id"]}","question_key":"{q["key"]}"}}'
                    if mcp
                    else f"daymark answer {item['id']} --if-question {q['key']}"
                )
                out.append(f"    answer: {hint}")
        elif q.get("status") == "answered_unacted":
            ans = q.get("answer") or {}
            out.append(_single_line(f"    answered by {ans.get('by')}: {ans.get('text')}"))
        rev = item["pickup"].get("latest_receiver_event")
        if rev:
            out.append(_single_line(f"    last receiver {rev['action']} by {rev['actor']} (seq {rev['seq']})"))
        if show_hints and q.get("status") != "open":
            v = item["write_guards"]["expected_version"]
            hint = (
                f'daymark_act {{"action":"note","id":"{item["id"]}","text":"...","expected_version":{v}}}'
                if mcp
                else f'daymark note {item["id"]} "..." --if-version {v}'
            )
            out.append(f"    ack/progress: {hint}")
        return out

    shown_in_action = set(data["action_required"])
    if data["action_required"]:
        lines.append(f"Action required ({len(data['action_required'])}):")
        for tid in data["action_required"]:
            item = by_id[tid]
            lines.append(item_line(item))
            lines.extend(detail_lines(item, show_hints=True))

    unanswered = data["unanswered"]
    extra_q = [tid for tid in unanswered["questions"] if tid not in shown_in_action]
    extra_i = [tid for tid in unanswered["instructions"] if tid not in shown_in_action and tid not in extra_q]
    extra_p = [tid for tid in unanswered["proposals"] if tid not in shown_in_action and tid not in extra_q and tid not in extra_i]
    if extra_q or extra_i or extra_p:
        lines.append("Unanswered:")
        for tid in [*extra_q, *extra_i, *extra_p]:
            item = by_id[tid]
            lines.append(item_line(item))
            lines.extend(detail_lines(item, show_hints=False))

    if data["in_progress"]:
        lines.append(f"In progress ({len(data['in_progress'])}):")
        for tid in data["in_progress"]:
            item = by_id[tid]
            lines.append(item_line(item))
            rev = item["pickup"].get("latest_receiver_event")
            if rev:
                lines.append(_single_line(f"    pickup: {rev['action']} by {rev['actor']} (seq {rev['seq']})"))

    if data["routine"]:
        lines.append(f"Routine ({len(data['routine'])}):")
        for tid in data["routine"]:
            item = by_id[tid]
            prio = f"P{item['priority']}  " if item.get("priority") else ""
            lines.append(_single_line(f"  {item['id']}  {prio}{item['title']}  [{item['status']}; v{item['version']}]"))

    if not data["items"]:
        lines.append("No tasks in this handoff view.")
    if data.get("history_truncated"):
        lines.append("Note: event scan reached its cap; check older records with show ID.")
    if mcp:
        target = f',"project":"{proj["id"]}"' if proj else ""
        lines.append(f'Next check: daymark_view {{"view":"handoff"{target},"after":{data["cursor"]}}}')
    else:
        target = f" {proj['id']}" if proj else ""
        lines.append(f"Next check: daymark handoff{target} --since {data['cursor']}")
    return "\n".join(lines)


def presets_text(presets: dict) -> str:
    out = []
    for name, preset in presets.items():
        stages = ", ".join(s["label"] for s in preset["stages"]) or "To do, Waiting, Done"
        out.append(f"{name}: {preset['description']}")
        out.append(f"  stages: {stages}")
        if preset["types"]:
            out.append("  types: " + ", ".join(t["label"] for t in preset["types"]))
        if preset["fields"]:
            out.append(
                "  fields: " + ", ".join(f"{f['label']} ({f['type']})" for f in preset["fields"])
            )
    return "\n".join(out)


MCP_GUIDE = (
    "daymark_view swarm id=GOAL [max_active=3] shows eligible work. daymark_act join id=GOAL with the team's limit claims one. "
    "Guard join with on=TASK expected_version=N. Recheck the lease. "
    "daymark_view offer id=TASK source=coordinatorURN expected_version=N produces a check. Authorize delivery separately. "
    "daymark_act receive uses those fields plus by=runnerURN text=returnJSON, no op. Review every result. "
    "daymark_view guide [by=ACTOR] shows a next move per open goal. Add id=GOAL to compare paths. "
    "With daymark_act, condition takes id=GOAL text and optional set of prerequisites. "
    "Link existing work with link id=TASK on=CONDITION expected_version=N. "
    "path takes id=CONDITION text=title test stop recipient=reviewer and optional delegate, project, minutes, source. "
    "It proposes a task. Check show before deciding. report takes id=TASK signal=supports|against|inconclusive "
    "evidence ref expected_version. Guard link/path with condition_version. The reviewer answers with question_key "
    "and optional expected_version. Only choice 1 continues. Others pause. "
    "assess takes id=CONDITION state text and optional set of evidence references. "
    "Use expected_version and review_token=the condition's evidence_token from guide.\n"
    "Use Daymark for the person's request\n"
    '• Keep a named scope on the first read. Use find with source and scope for an exact match. '
    'daymark_prime takes scope. For studio '
    'decisions, daymark_view with view=ready, scope=studio and move=answer lists the relevant '
    'items. Keep the answer within the requested scope.\n'
    '• Read agenda with deadlines=true for hard cutoffs, including waiting work. For the person’s '
    'day use local_day=true and days=0. Use show with '
    'id or source for details, brief=true for recent notes and review_token. For a prior '
    'activity checkpoint, read activity after that checkpoint.\n'
    '• For a short check-in, present the advice picks and count held back. '
    'Use advise with scope, profile or set for a one-time change. Read profiles for available '
    'choices. Memories and settings are shared. A host can resend a personal preference through '
    'its agreed end date. Save it here only if the person wants to share it. Use daymark_remember for a fact the '
    'person wants to share across sessions.\n'
    '• Use daymark_add for agreed work or proposed=true for a suggestion awaiting a decision. '
    'Proposals are tasks with status=proposed. Set move=agent for expressly delegated work. Use '
    'daymark_edit on the existing ID for changes. Pass an assignee name as supplied so both '
    'people and principals are checked.\n'
    '• plan is an intended work day, due is a hard cutoff, start is the earliest start, target '
    'is a hoped-for finish. Leave unstated dates and priority unset. Ask when the distinction '
    'matters.\n'
    '• daymark_act supports wait with on, remind with when and recipient (default local '
    'recording), take or claim for shared work, release with a handoff note, and done after '
    'completion. Give each intent a fresh op except receive, which reuses its return. '
    'An identical retry returns the original result. '
    'Use show for the current holder or status. Guard reviewed edits and '
    'decisions with the review_token returned by show. For done or release from an earlier '
    'claim, pass its reviewed version as expected_version.\n'
    '• Use daymark_view with view=handoff (project/by/after/scope) or advise with set=["handoff-first"] to surface '
    'changed steering instructions ahead of routine work and inspect unanswered questions/instructions. '
    'Marking seen moves the digest cursor only; pick up or reply with guarded claim/note/answer/edit.\n'
    '• Low-priority work that holds nothing up goes in the bank (daymark_act bank). It is out of every '
    'working view. With spare time, daymark_view bank mode=pick fit=MINUTES lists candidates; claim one to take it. '
    'obviate with by and evidence closes work something else made unnecessary (reopen restores it).\n'
).rstrip()

GUIDE = """\
For a provisioned conversation service, run daymark --url URL message --help.

Use Daymark to pick up a person's commitments across sessions.

Choose fields from the person's words
  intended day ("I intend to", "I'd like to")    --plan
  hard cutoff ("must be submitted by")          --due
  first possible day ("cannot start until")     --start
  hoped-for finish ("aim to finish by")         --target
  idea awaiting a decision                      propose
  existing task waiting on a reply              wait ID --on WHO_OR_WHAT
  maximum items to show this time               ready --limit N
Leave dates and priority unset unless supplied. Record completion only when it happened.
Use distinct actors for concurrent workers and claim before starting shared work.

Commands (add --json to any for structured output)
  daymark where                     explain database selection without opening it
  daymark prime --brief             current session without the command guide
  daymark onboard --skill           full agent skill for the installed CLI
  daymark onboard --mcp-config claude|codex  print a read-only editor configuration
  daymark ready [--project ID] [--scope NAME] [--context ID] [--brief | --explain]   actionable work and holding reasons
  daymark agenda [--days N]         overdue, today, the days ahead, waiting, proposed
      --local-day --days 0          timed hard cutoffs in the session timezone and overlapping civil dates
    --deadlines                     hard deadlines only, including waiting and blocked tasks
  daymark show ID [--since-version N]   current detail or changes since a reviewed version
    A circular wait names the child and prerequisite links to review.
  daymark show ID --forecast skip|done   calendar effect for one round (MCP show: forecast=skip|done)
  Use an exact source (SYSTEM:KIND:ID, an intake --source too) in place of ID when given one. Refresh before a decision.
  daymark activity [--after CURSOR]  recent changes, or changes after a saved checkpoint
  daymark add "Title" [--due D] [--plan D] [--start D] [--every R] [-p 1-4]
              [--after ID] [--parent ID] [--project ID] [--assignee WHO] [--delegate WHO]
              [--waiting-on WHO] [--move person|answer|agent] [--minutes N] [--scope NAME] [--note TEXT]
  daymark register [NAME] [--type agent|service] [--id ID] [--alias A] [--principal P]  idempotent agent registration (defaults to --as)
  daymark actor add "Name" [--type person|agent|service] [--alias A] [--principal P] / actor list
    actor identify ID [--type T] [--name N] [--alias A] [--principal P]; persons: a person only
  daymark park ID [--note TEXT] / nudge ID [--next D] / day [DATE] [--capacity N] [--task ID]
  daymark propose "Title" [...]     suggest; a person runs accept/dismiss ID [--if-review TOKEN]
  daymark policy --versioned       review local proposal deciders and their version
    policy --deciders NAME,NAME --if-version N --operation-id ID replaces the list.
    Use --clear in place of --deciders NAME,NAME to allow any writer.
    Repeat the same write to recover a lost result. Read again to see the current list.
  daymark focus ID / unfocus ID     the person's own short list; it leads `ready`
  daymark swarm GOAL [--for WHO] [--max-active 3]  live claims, reviews and eligible work
  daymark --as WORKER join GOAL [--max-active 3] [--minutes 60]  claim one contribution under the agreed limit
    Guard join with --if-task TASK --if-version N. Recheck the lease, even on a retry.
  daymark --as WORKER offer TASK --origin URN --if-version N  export a check. Authorize delivery separately.
  daymark --as WORKER receive TASK --origin URN --runner URN --if-version N --file RETURN.json
    Match the exact assignment. Replay the event without --op. Every result needs independent review.
  daymark guide [GOAL] [--for WHO]  one move per open goal, or compare paths and evidence for one goal
  daymark link TASK CONDITION --if-version N   add a link without replacing any others
  daymark path CONDITION TITLE --test T --stop S --reviewer WHO [--delegate ACTOR] [--source system:kind:id]
      Propose a test. Review the terms in show before accepting. Report against the task version.
  daymark report TASK supports|against|inconclusive --evidence TEXT --ref REF --if-version N
      Guard path and link with --if-condition-version N. The reviewer answers with the inbox key and
      optional --if-version N. Only choice 1 continues. Other replies hold work. The reporter can cancel to withdraw.
  daymark explore [GOAL] [--scope NAME]   what must be true for a goal, what is next, what is stuck
  daymark condition "..." --goal G  record such a condition. Add --requires ID for a prerequisite.
  daymark assess ID STATE [--evidence T] [--ref REF] [--if-version N] [--if-evidence TOKEN]
    Judge separately. Use version and evidence_token together from guide GOAL --json.
      Plan backward: conditions are states of the world; give each next one a task with
      --advances ID; after that work finishes, reassess what explore lists to reassess.
  daymark advise [--context ID] [--set shortlist.size=3]   show picks and the count held back
      On a truncated review, ready_coverage reports how many ready tasks were reviewed and available.
  daymark strategies [NAME]   discover methods and inspect a parameter range
  daymark profile --saved           inspect named choices locally or on a current service
      advise runs service built-ins for the authenticated workspace. Save preferences locally.
      MCP use_profile receipts include restore_call for a version-checked reversal.
  daymark --as WORKER take [--project ID] [--scope NAME] [--context ID]   claim a delegated ready task
  daymark claim ID [--if-version N] / release ID [--note TEXT] [--if-version N]   take work or hand it back
  daymark note ID "text" [--if-version N]   progress or context for the next session
  daymark handoff [PROJECT] [--for WHO] [--since CURSOR] [--scope NAME]   steering/handoff read: changed instructions before routine work, unanswered items, seen vs answered (strategy: handoff-first)
  daymark ask ID "question" --to WHO [--kind decide|approve|do|credential|review|set|session|fyi] [--grant-scope S]
  daymark grant add --scope S [--for WHO] [--op KEY] / grant list / grant revoke ID [--op KEY]
    Retry the same change with its original key. Read grant list for current authority.
  daymark prepare ANCHOR_ID --step "Title:Nd"   backward-dated preparation proposals
  daymark overlay set ID [--plan D] [--focus N] / overlay list / overlay clear ID
  daymark project share P --actor WHO --role owner|editor|viewer / sync pull|push
                                    hand a decision to someone; it joins their `ready --move answer`
  daymark answer ID ["text"] [--choice N] [--to ACTOR] [--heard-from WHO] [--if-question KEY]
                                    answer it; by default returns move and assignment to the asker,
                                    or hands off to --to ACTOR. The asker may only relay an answer.
  daymark watch [ID ...] [--after CURSOR] [--timeout 30min]
                                    block until someone else changes it; exit 8 on timeout
  daymark followup ID "text" --in 10min|2h|1d [--for WHO]   ready work for an agent after that long
  daymark inbox [--for WHO] [--after CURSOR] [--count]   actor messages and ready person-move tasks;
    for an agent, also ready tasks delegated to it or assigned to it with no delegate
    Person tasks use ID or exact name ignoring case, with the project lead as fallback for unassigned tasks.
  daymark digest --for PERSON       what needs a person and what changed since they marked it seen
  daymark seen --for PERSON [--through CURSOR]   mark the digest read; it never moves back
  Retry receive with the same return and pins, without --op.
  For other uncertain remote writes, repeat the same command and flags with the returned --op.
  daymark done ID [--note TEXT] [--if-version N]   complete (a repeating task spawns its next)
  daymark skip ID                   pass over one live recurring round (cancel ID for one-off work)
  daymark wait ID --on WHO [--until D] / resume ID   review reminders with show; pass --if-review TOKEN for a delayed reply
  daymark edit ID --assignee NAME   MCP edit: assignee. Pass the name as given to check
      both people and principals for a match. Use an ID the person supplied or confirmed.
  daymark remind ID WHEN --to PERSON   schedule a reminder; show REMINDER --brief checks the local recording
  daymark defer ID D                hide until a date; the deadline does not move
  daymark edit ID [--if-version N] [--due D] ...   (--due "" clears)
  daymark edit ID --waiting-on WHO  park open work; resume ID when the wait ends
  daymark block ID --on OTHER / unblock ID --on OTHER
  daymark find TEXT [--kind memory] [--page]   match titles and descriptions; --page gives compact hits
  daymark find --source SYSTEM:KIND:ID --scope NAME   check a source inside a scope
  daymark import accepts native Daymark workspace JSON. Verify original IDs before CSV capture.
  daymark find --status proposed    list tasks awaiting acceptance
  daymark find [TEXT] --project ID   one project's tasks, including proposed and cancelled
  daymark find TEXT --archived [--kind memory]   search archived records only
  daymark --as WORKER find --claimed   recover this worker’s active claims, including held work
  daymark remember "fact" [--scope NAME] [--source SYSTEM:KIND:ID]   keep an explicit workspace fact
  daymark unarchive ID [--if-review TOKEN]   restore visibility and keep the recorded status
  daymark forget MEMORY_ID [--if-review TOKEN]   retire a remembered fact from pickup
  daymark undo ID --if-version N --if-review TOKEN   reverse the reviewed latest change
Projects (as plain or as structured as the work needs)
  daymark projects [--scope NAME] / plan P [--by milestone|type|parent|FIELD]
  daymark add "T" --project P [--stage S] [--assignee NAME] [--milestone M]
  daymark move ID [--stage S] [--after X|--before X|--first|--last]
      a stage sets the status; done, cancel and reopen move the card too
  daymark project add|set|stages|types|fields|config|presets   shape a project (presets: simple, kanban, milestones, epics, event, product)
  daymark intake "T" --project P [--type feature|bug|perf|pitch|research] [--impact low|medium|high|critical] [--area A] [--source S] [--meta KEY=VALUE]   park in triage out of Today
  daymark triage [--project P]   list captures awaiting triage, oldest first; changes nothing
  daymark triage ID --accept [--stage S] [--horizon now|next|later] [--appetite small|medium|big] | --icebox | --dismiss | --duplicate-of OTHER
  daymark bank ID [--recheck-after D] [--about REF]   park low-priority work out of every view; resume ID un-banks (no timer)
  daymark bank pick [--fit MIN] [--project P] [--move agent|person]   spare-capacity candidates, read-only; claim ID takes one
  daymark bank list [--due] / bank keep ID   due = date passed or a linked record changed since banking
  daymark obviate ID --by REF --evidence TEXT   close work made unnecessary; a person-issued bank.obviate grant acts, else it proposes (a person or grant holder accepts); reopen restores
  daymark roadmap P   product roadmap: triage queue, Now/Next/Later horizons, initiatives and releases
  Add stages, types, fields or milestones only when the person asks for them.
Dates D: 2030-04-03, 2030-04-03T09:00, today, tomorrow, fri, +3d, +2w, +1m ("fri 09:00").
  Repeated local time: ask which UTC offset. Skipped local time: ask for another time.
Repeats R: day, week, month, year, "2 weeks", weekdays, "mon,thu"; --after-completion
  counts from when it was actually done.
Priority: 1 is most important, 4 least."""


ONBOARD = """\
<!-- daymark:begin -->
## Tasks: Daymark

Use Daymark for commitments assigned to it by this project.

- Run `daymark prime` at the start of a session for the workflow and current state.
- Use `daymark ready`, `daymark show ID`, `daymark claim ID`, `daymark note ID "..."`
  and `daymark done ID`. Add `--json` for structured output.
- Capture new work with `daymark add "Title" --due DATE` (hard deadline) or
  `--plan DATE` (intention). Never invent dates.
- Suggest work the person did not ask for with `daymark propose`; they decide.
- Keep each commitment in its owning tracker. Use a Daymark source reference for related work elsewhere.
<!-- daymark:end -->
"""


def endpoint_origin(url):
    """An HTTP origin suitable for display, without user info, path or query."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"


def session_context(tasks, *, database=None, url=None) -> dict:
    """Describe the active session without exposing credentials or guessing HTTP identity."""
    context = {"timezone": tasks.timezone}
    if url:
        context["endpoint"] = endpoint_origin(url)
        context["identity_source"] = "server credential"
    else:
        context.update(workspace=tasks.workspace, actor=tasks.actor)
        if database:
            context["database"] = str(Path(database).absolute()) if database != ":memory:" else database
    return context


def brief_session(tasks, context, *, scope=None):
    """Bound the amount of task history and remembered text sent at session pickup."""
    state = tasks.orientation(scope=scope) if scope is not None else tasks.orientation()
    identity = state.get("identity", {})
    result = {key: value for key, value in state.items() if key != "identity"}
    result.update(context={**context, **identity}, ready=[compact(item) for item in state["ready"]])
    if getattr(tasks.engine, "legacy_search", False):
        result["summary_note"] = "The service reports its own ready count. Older servers exclude claimed work and count up to 1,000."
    return result


def prime_text(tasks, where: str | None = None, *, context=None, brief=False, mcp=False, scope=None) -> str:
    """Show the live session first. The brief form omits the command reference."""
    context = context or session_context(tasks)
    state = brief_session(tasks, context, scope=scope)
    now = normalize_now(state["as_of"]) if state.get("as_of") else tasks.now()
    context = state["context"]
    out = []
    if where:
        out.append(f"Database: {where}")
    elif "endpoint" in context:
        if "workspace" in context and "actor" in context:
            out.append(f"Endpoint: {context['endpoint']}, workspace {context['workspace']}, actor {context['actor']} (server credential)")
        else:
            out.append(f"Endpoint: {context['endpoint']} (workspace and actor set by server credential)")
    else:
        location = f"{context['database']}, " if "database" in context else ""
        out.append(f"Daymark: {location}workspace {context['workspace']}, actor {context['actor']}")
    out.append(now.astimezone(ZoneInfo(tasks.timezone)).strftime("%Y-%m-%d %a") + ", " + tasks.timezone)
    if scope is not None:
        out.append("Scope: " + (scope or "(unscoped)"))
    counts = state["summary"]
    labels = {"today": "today or planned earlier"}
    out.append("  " + ", ".join(f"{v} {labels.get(k, k.replace('_', ' '))}" for k, v in counts.items()))
    if state.get("summary_note"):
        out.append("  " + state["summary_note"])
    if state.get("banked"):
        out.append(f"  {state['banked']} banked (out of sight; daymark bank pick when there is spare time)")
    if state.get("untriaged"):
        out.append("  " + untriaged_line(state["untriaged"]))
    if state["ready"]:
        out.append("Most pressing")
        for item in state["ready"]:
            facts = [
                f"{label} {item[key]}" for key, label in (
                    ("deadline", "due"), ("planned", "plan"), ("next_move", "move"),
                    ("claimed_by", "claimed by"),
                ) if item.get(key)
            ]
            details = "  [" + "; ".join(facts) + "]" if facts else ""
            out.append(_single_line(f"  {item['id']}  {item['title']}{details}"))
    if state["memories"]:
        out.append("Remembered")
        for fact in state["memories"]:
            fact_scope = f"  [scope:{fact['scope']}]" if fact.get("scope") else ""
            out.append(_single_line(f"  - {fact['title']}{fact_scope}  ({fact['id']})"))
        if state["next_memory"]:
            options = {"kind": "memory", "after": state["next_memory"]}
            if scope is not None:
                options["scope"] = scope
            hint = _read_hint("find", options, context, mcp)
            out.append(f"  More facts: {hint}")
    if scope is None and "activity_cursor" in state:
        cursor = state.get("activity_checkpoint", state["activity_cursor"])
        hint = _read_hint("activity", {"after": cursor}, context, mcp)
        out.append(f"Changes after this snapshot: {hint}")
    if not mcp and "endpoint" in context and (state["next_memory"] or "activity_cursor" in state):
        out.append("Use the same service URL and credential for these reads.")
    if not brief and scope is None:
        out.extend(["", MCP_GUIDE if mcp else GUIDE])
    return "\n".join(out)
