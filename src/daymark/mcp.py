"""A dependency-free Model Context Protocol server over stdio.

Six tools cover the everyday surface, so an agent harness spends few context
tokens on tool definitions. Run with `daymark mcp`.
"""

from __future__ import annotations

import json
import sys
import uuid

from . import __version__, render
from .client import Client, ClientError
from .cursors import cursor_number
from .exchange import unique_fields
from .mcp_views import StructuredView, read_view
from .models import DomainError

# Only advertise dated revisions for which we implement the tools/stdio surface.
_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
_OP = {"type": "string", "minLength": 1}

_FIELDS = {
    **{key: {"type": "string"} for key in ("due", "plan", "start", "target")},
    "every": {"type": "string"},
    "after_completion": {"type": "boolean"},
    "priority": {"type": "integer", "minimum": 0, "maximum": 4},
    "description": {"type": "string"},
    "after": {"type": "array", "items": {"type": "string"}},
    "parent": {"type": "string"},
    "assignee": {"type": "string"},
    "delegate": {"type": "string"},
    "contexts": {"type": "array", "items": {"type": "string"}},
    "project": {"type": "string"},
    "waiting_on": {"type": "string"},
    "move": {"type": "string", "enum": ["person", "answer", "agent"]},
    "minutes": {"type": "integer"},
    "scope": {"type": "string"},
    "advances": {"type": "array", "items": {"type": "string"}},
    "stage": {"type": "string"},
    "milestone": {"type": ["string", "boolean"]},
    "is_milestone": {"type": "boolean"},
    "type": {"type": "string"},
    "values": {"type": "object"},
}
_DATES = "due=hard,plan=intended,start=earliest,target=soft. "
_DATE_FORMS = "YYYY-MM-DD[THH:MM], today/tomorrow/fri/+Nd/+Nw/+Nm."
_ACTIONS = [
    "done", "skip", "cancel", "reopen", "archive", "unarchive", "undo", "accept", "dismiss", "claim",
    "release", "take", "join", "receive", "note", "wait", "resume", "defer", "block", "unblock", "forget",
    "focus", "unfocus", "move", "condition", "link", "path", "report", "assess", "use_profile", "restore_profile", "remind",
    "ask", "answer", "followup", "seen", "park", "intake", "triage", "bank", "bank_keep", "obviate", "register",
]  # fmt: skip

TOOLS = [
    {
        "name": "daymark_prime",
        "description": "Orient.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {"brief": {"type": "boolean"}, "scope": {"type": "string"}}},
    },
    {
        "name": "daymark_view",
        "annotations": {"readOnlyHint": True},
        "description": 'json=data. scope ""=unscoped. show id/source. ready explain. '
        "guide [id]. swarm id. offer id/source/expected_version.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {
                    "type": "string",
                    "enum": [
                        "ready",
                        "advise",
                        "profiles",
                        "guide",
                        "swarm",
                        "offer",
                        "explore",
                        "agenda",
                        "activity",
                        "watch",
                        "inbox",
                        "digest",
                        "show",
                        "find",
                        "projects",
                        "plan",
                        "roadmap",
                        "handoff",
                        "bank",
                        "triage",
                        "goals",
                        "goal",
                        "actors",
                    ],
                },
                "mode": {"type": "string", "enum": ["list", "due", "pick"]},
                "fit": {"type": "integer", "minimum": 1, "maximum": 1440},
                "max_active": {"type": "integer", "minimum": 1, "maximum": 64},
                "id": {"type": "string"},
                "text": {"type": "string"},
                "brief": {"type": "boolean"},
                "forecast": {"type": "string", "enum": ["skip", "done"]},
                "note": {"type": "string"},
                "source": {"type": "string"},
                "explain": {"type": "boolean"},
                "claimed": {"type": "boolean"},
                "archived": {"type": "boolean"},
                "context": {"type": "string"},
                "project": {"type": "string"},
                "before_note": {"type": "string"},
                "expected_version": {"type": "integer", "minimum": 1},
                "since_version": {"type": "integer", "minimum": 1},
                "after": {"type": ["integer", "string"]},
                "json": {"type": "boolean"},
                "kind": {"type": "string"},
                "status": {"type": "string"},
                "days": {"type": "integer", "minimum": 0, "maximum": 366},
                "deadlines": {"type": "boolean"},
                "local_day": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                "move": {"type": "string", "enum": ["person", "answer", "agent"]},
                "scope": {"type": "string"},
                "by": {"type": "string"},
                "profile": {"type": "string"},
                "strategy": {"type": "string"},
                "set": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "drop": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["view"],
        },
    },
    {
        "name": "daymark_add",
        "description": "proposed:idea. assignee/delegate:actor. after:prereqs. source:sys:kind:id. " + _DATES + _DATE_FORMS + " every:day/week/month/year/weekdays.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "proposed": {"type": "boolean"},
                "note": {"type": "string"},
                "source": {"type": "string"},
                "kind": {
                    "type": "string",
                },
                "op": _OP,
                **_FIELDS,
            },
            "required": ["title"],
        },
    },
    {
        "name": "daymark_edit",
        "description": 'As add. Clear date="". Guard:review_token.',
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "expected_version": {"type": "integer", "minimum": 1},
                "review_token": {"type": "string"},
                "title": {"type": "string"},
                "op": _OP,
                **_FIELDS,
                "after": {"type": "array", "items": {"type": "string"}},
                "every": {"type": "string"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "daymark_act",
        "description": "ask(text,recipient) answer(question_key,text/choice,to) join(id=goal) "
        "receive(id,source,by,text,expected_version).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": _ACTIONS},
                "set": {"type": "array", "items": {"type": "string"}},
                "drop": {"type": "array", "items": {"type": "string"}},
                "id": {"type": "string"},
                "expected_version": {"type": "integer", "minimum": 0},
                "condition_version": {"type": "integer", "minimum": 1},
                "question_key": {"type": "string", "minLength": 1},
                "review_token": {"type": "string"},
                "text": {"type": "string"},
                "on": {"type": "string"},
                "until": {"type": "string"},
                "when": {"type": "string"},
                "recipient": {"type": "string"},
                "to": {"type": "string"},
                "choice": {"type": "integer"},
                "context": {"type": "string"},
                "project": {"type": "string"},
                "source": {"type": "string"},
                "scope": {"type": "string"},
                "minutes": {"type": "integer"},
                "max_active": {"type": "integer", "minimum": 1, "maximum": 64},
                "state": {
                    "type": "string",
                    "enum": ["met", "partly_met", "unmet", "unknown"],
                },
                "stage": {"type": "string"},
                "place": {"type": "string"},
                "by": {"type": "string"},
                **{k: {"type": "string"} for k in ("test", "stop", "delegate", "signal", "ref")},
                "evidence": {"type": "string"},
                "about": {"type": "array", "items": {"type": "string"}},
                "recheck_after": {"type": "string"},
                "disposition": {"type": "string", "enum": ["accept", "icebox", "dismiss", "bank"]},
                "op": _OP,
            },
            "required": ["action"],
        },
    },
    {
        "name": "daymark_remember",
        "description": "Save fact.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "scope": {"type": "string"},
                "source": {"type": "string"},
                "op": _OP,
            },
            "required": ["text"],
        },
    },
]


for tool in TOOLS:
    tool["inputSchema"]["additionalProperties"] = False
_TOOLS = {tool["name"]: tool for tool in TOOLS}
_READ_NAMES = frozenset({"daymark_prime", "daymark_view"})
_SCOPE_GUIDE = (
    "For scoped goal conditions, use explore with scope. Its outside_scope counts include linked work elsewhere. "
    "Use find with scope and source for scoped source checks. Show includes related records across scopes; "
    "use it only when full detail is within the request."
)
_READ_GUIDE = (
    "Read-only Daymark session. Given a named scope, pass it to daymark_prime. " + _SCOPE_GUIDE
    + " For a known ID or source when full detail is requested, use daymark_view show. "
    "Use brief=true for attributed note previews. A claim identifies the holder. Look for progress in the notes. "
    "Use ready for eligible tasks, find for records, and activity for workspace changes. "
    "For a previous field value, use show with since_version. Quote original wording only from an attributed source."
)
_SHORT_CHECK_IN = (
    " For a short check-in, start with advise using the requested settings. Give its picks, the count held back, and any hard deadline warning. "
    "Read or name other held tasks only when asked which were left out. "
    "For hard cutoffs on the person's calendar day use agenda with local_day=true and days=0. A date alone has no recorded hour."
)
_TYPES = {"string": str, "boolean": bool, "integer": int, "array": list, "object": dict}

# The multiplexed tools have one schema each. Refuse arguments intended for a
# different verb so a filter or write instruction can never silently disappear.
_VIEW_ARGS = {
    "ready": {"limit", "move", "scope", "explain", "context", "project"},
    "advise": {"context", "scope", "profile", "set", "drop"},
    "profiles": {"profile", "strategy"},
    "guide": {"id", "by"},
    "swarm": {"id", "by", "max_active"},
    "offer": {"id", "source", "expected_version"},
    "explore": {"id", "scope"},
    "agenda": {"days", "scope", "context", "deadlines", "local_day"},
    "activity": {"after", "limit"},
    "watch": {"id", "after", "by"},
    "inbox": {"by", "after"},
    "digest": {"by"},
    "show": {"id", "source", "brief", "note", "before_note", "since_version", "forecast"},
    "find": {"source", "text", "limit", "after", "kind", "status", "scope", "claimed", "archived", "project"},
    "plan": {"id", "by"},
    "roadmap": {"id"},
    "handoff": {"id", "project", "by", "after", "scope"},
    "bank": {"mode", "fit", "scope", "project", "move", "limit"},
    "triage": {"project", "scope"},
    "projects": {"scope"},
    "goal": {"id"},
    "actors": {"kind", "archived"},
}
_ACT_ARGS = {
    "accept": {"expected_version", "review_token"},
    "dismiss": {"expected_version", "review_token"},
    "forget": {"expected_version", "review_token"},
    "unarchive": {"expected_version", "review_token"},
    "undo": {"expected_version", "review_token"},
    "use_profile": {"id", "set", "drop", "expected_version"},
    "restore_profile": {"expected_version"},
    "take": {"scope", "context", "project", "minutes"},
    "join": {"minutes", "max_active", "on", "expected_version"},
    "receive": {"source", "by", "text", "expected_version"},
    "note": {"text", "expected_version"},
    "done": {"text", "expected_version"},
    "release": {"text", "expected_version"},
    "wait": {"on", "until", "expected_version", "review_token"},
    "resume": {"expected_version", "review_token"},
    "defer": {"until"},
    "remind": {"when", "recipient"},
    "ask": {"text", "recipient", "set", "choice"},
    "answer": {"text", "choice", "recipient", "to", "question_key", "expected_version"},
    "followup": {"text", "when", "recipient"},
    "seen": {"recipient", "expected_version"},
    "block": {"on"},
    "unblock": {"on"},
    "link": {"on", "expected_version", "condition_version"},
    "condition": {"text", "set"},
    "path": {"text", "test", "stop", "recipient", "delegate", "project", "minutes", "source", "condition_version"},
    "report": {"signal", "evidence", "ref", "expected_version"},
    "assess": {"state", "text", "expected_version", "review_token", "set"},
    "claim": {"minutes", "expected_version"},
    "move": {"stage", "place"},
    "park": {"text", "expected_version", "review_token"},
    "intake": {"text", "project", "disposition", "recheck_after", "source", "set"},
    "triage": {"disposition", "stage", "recheck_after", "text"},
    "bank": {"recheck_after", "about", "text", "expected_version"},
    "bank_keep": {"recheck_after", "text", "expected_version"},
    "obviate": {"by", "evidence"},
    "register": {"id", "text", "set", "by"},
}


def _validate_value(key, value, schema):
    kind = schema["type"]
    kinds = [kind] if isinstance(kind, str) else kind
    if not any(type(value) is _TYPES[t] for t in kinds):
        raise DomainError("invalid", f"{key} must be a JSON {' or '.join(kinds)}")
    if "enum" in schema and value not in schema["enum"]:
        raise DomainError("invalid", f"{key} must be one of " + ", ".join(schema["enum"]))
    if kind == "array":
        for child in value:
            _validate_value(f"{key} item", child, schema["items"])
    if "minLength" in schema and len(value) < schema["minLength"]:
        raise DomainError(
            "invalid", f"{key} must contain at least {schema['minLength']} character(s)"
        )
    if "minimum" in schema and value < schema["minimum"]:
        raise DomainError("invalid", f"{key} must be at least {schema['minimum']}")
    if "maximum" in schema and value > schema["maximum"]:
        raise DomainError("invalid", f"{key} must be at most {schema['maximum']}")


def _validate_arguments(name, args):
    if name not in _TOOLS:
        raise DomainError("not_found", "Unknown tool")
    schema = _TOOLS[name]["inputSchema"]
    for key in schema.get("required", ()):
        if key not in args:
            raise DomainError("invalid", f"missing argument {key}")
    for key, value in args.items():
        if key not in schema["properties"]:
            raise DomainError("invalid", "Unknown argument", [key])
        _validate_value(key, value, schema["properties"][key])
    if name == "daymark_view":
        verb = args["view"]
        required = ("id",) if verb in {"plan", "roadmap", "goal", "swarm"} else ()
        if verb == "offer":
            required = ("id", "source", "expected_version")
        allowed = _VIEW_ARGS.get(verb, set()) | {"view", "json"}
        if verb in {"activity", "watch", "inbox", "handoff"} and "after" in args:
            cursor_number(args["after"])
        if verb == "find" and "after" in args:
            _validate_value("after", args["after"], {"type": "string"})
    elif name == "daymark_act":
        verb = args["action"]
        required = {
            "note": ("text",), "wait": ("on",), "remind": ("when", "recipient"),
            "link": ("on", "expected_version"), "condition": ("text",), "path": ("text", "test", "stop", "recipient"),
            "report": ("signal", "evidence", "ref", "expected_version"),
            "receive": ("source", "by", "text", "expected_version"),
            "ask": ("text", "recipient"), "followup": ("text", "when"),
            "restore_profile": ("expected_version",),
            "defer": ("until",), "block": ("on",), "unblock": ("on",), "assess": ("state",),
            "intake": ("text", "project"), "obviate": ("by", "evidence"),
        }.get(verb, ())
        allowed = _ACT_ARGS.get(verb, set()) | {"action", "op"}
        if verb == "receive":
            allowed.remove("op")
        if verb in {"accept", "dismiss", "forget", "undo", "wait", "resume", "restore_profile", "note", "claim", "assess", "report", "link", "answer"} and "expected_version" in args:
            _validate_value(
                "expected_version", args["expected_version"], {"type": "integer", "minimum": 1}
            )
        if verb == "use_profile":
            if not any(args.get(key) for key in ("id", "set", "drop")):
                raise DomainError("invalid", "use_profile requires a name in id, set or drop")
        elif verb not in {"take", "seen", "intake", "register"}:
            if "id" not in args:
                raise DomainError("invalid", "missing argument id")
            allowed.add("id")
    else:
        return
    for key in required:
        if key not in args:
            raise DomainError("invalid", f"missing argument {key}")
    if extra := args.keys() - allowed:
        raise DomainError("invalid", f"{verb} does not take: {', '.join(sorted(extra))}")


def _place(text):
    if not text:
        return {}
    if text in {"first", "last"}:
        return {text: True}
    side, _, ref = text.partition(":")
    if side not in {"after", "before"} or not ref:
        raise DomainError("invalid", "place is after:ID, before:ID, first or last")
    return {side: ref}


def call(tasks, name, args, *, context=None, read_only=False):
    """Run one tool and return the same lean text as the command line."""
    result = _invoke(tasks, name, args, context=context, read_only=read_only)
    if isinstance(result, StructuredView):
        return result.text or json.dumps(result.data, separators=(",", ":"), ensure_ascii=False)
    return render.line(result, tasks.now(), timezone=tasks.timezone) if isinstance(result, dict) else result


def _invoke(tasks, name, args, *, context=None, read_only=False):
    """Run one validated tool. Keep entity receipts intact for versioned replies."""
    if read_only and name not in _READ_NAMES:
        raise DomainError(
            "forbidden", "This read-only session exposes only daymark_prime and daymark_view"
        )
    _validate_arguments(name, args)
    if name == "daymark_prime" and read_only:
        state = render.prime_text(tasks, context=context, brief=True, mcp=True, scope=args.get("scope"))
        return (
            "Read-only Daymark session.\n" + state
            if args.get("brief") or "scope" in args
            else _READ_GUIDE + "\n" + state
        )
    if name == "daymark_prime":
        return render.prime_text(tasks, context=context, brief=args.get("brief", False), mcp=True, scope=args.get("scope"))
    if name == "daymark_view":
        return read_view(tasks, args, read_only=read_only)
    if name in {"daymark_add", "daymark_edit"}:
        args = dict(args)
        if name == "daymark_add":
            return tasks.add(args.pop("title"), **args)
        return tasks.edit(args.pop("id"), **args)
    if name == "daymark_remember":
        return tasks.remember(**args)
    if name == "daymark_act":
        if args["action"] in {"use_profile", "restore_profile"}:
            selection = (
                {"undo": args["id"]} if args["action"] == "restore_profile" else
                {"name": args.get("id"), "settings": args.get("set", ()), "drops": args.get("drop", ())}
            )
            data = tasks.profile(**selection, op=args.get("op"), expected_version=args.get("expected_version"))
            restore = {
                "action": "restore_profile",
                "id": data["undo"]["operation_id"],
                "expected_version": data["undo"]["expected_version"],
                "op": tasks._part_id(data["operation_id"], "restore-profile"),
            }
            result = {**data, "restore_call": {"name": "daymark_act", "arguments": restore}}
            text = render.profile_text(data, database=(context or {}).get("database"))
            text += "\nRestore this preference in MCP with daymark_act " + json.dumps(restore)
            return StructuredView(result, text=text)
        if args["action"] == "seen":
            mark = tasks.mark_seen(args.get("recipient"), through=args.get("expected_version"))
            return f"{mark['reader']} has seen through {mark['seq']} of {mark['head']}"
        if args["action"] == "receive":
            return tasks.receive(args["id"], args["text"], origin=args["source"], runner=args["by"],
                                 expected_version=args["expected_version"])
        if args["action"] == "join":
            return tasks.join(args["id"], minutes=args.get("minutes", 60),
                              max_active=args.get("max_active", 3), op=args.get("op"),
                              expected_task=args.get("on"), expected_version=args.get("expected_version")) or render.EMPTY_JOIN
        if args["action"] == "take":
            return (
                tasks.take(
                    scope=args.get("scope"),
                    context=args.get("context"),
                    project=args.get("project"),
                    minutes=args.get("minutes", 60),
                    op=args.get("op"),
                )
                or render.EMPTY_TAKE
            )
        action, id, op = args.get("action"), args.get("id"), args.get("op")
        if action == "register":
            return tasks.register(
                args.get("text"),
                id=args.get("id"),
                aliases=args.get("set"),
                principal=args.get("by"),
                op=op,
            )
        if action == "intake":
            return tasks.intake(
                args["text"], args["project"], bank=args.get("disposition") == "bank",
                recheck_after=args.get("recheck_after"), source=args.get("source"), meta=args.get("set"), op=op,
            )
        if action == "note":
            item = tasks.note(id, args["text"], op=op, expected_version=args.get("expected_version"))
        elif action in {"accept", "dismiss", "forget", "undo", "unarchive", "resume"}:
            item = getattr(tasks, action)(
                id,
                expected_version=args.get("expected_version"),
                review_token=args.get("review_token"),
                op=op,
            )
        elif action in {"done", "release"}:
            item = getattr(tasks, action)(id, note=args.get("text"), op=op, expected_version=args.get("expected_version"))
        elif action == "wait":
            item = tasks.wait(id, args["on"], until=args.get("until"), op=op,
                              expected_version=args.get("expected_version"), review_token=args.get("review_token"))
        elif action == "remind":
            item = tasks.remind(id, args["when"], recipient=args["recipient"], op=op)
        elif action == "ask":
            item = tasks.ask(id, args["text"], to=args["recipient"], options=args.get("set", ()),
                             recommend=args.get("choice"), op=op)
        elif action == "answer":
            item = tasks.answer(id, args.get("text"), choice=args.get("choice"), heard_from=args.get("recipient"),
                                to=args.get("to"), question_key=args.get("question_key"),
                                expected_version=args.get("expected_version"), op=op)
        elif action == "followup":
            item = tasks.followup(id, args["text"], after=args["when"], for_=args.get("recipient"), op=op)
        elif action == "defer":
            item = tasks.defer(id, args["until"], op=op)
        elif action in {"block", "unblock"}:
            item = getattr(tasks, action)(id, args["on"], op=op)
        elif action == "condition":
            item = tasks.condition(args["text"], goal=id, requires=args.get("set"), op=op)
        elif action == "link":
            item = tasks.link(id, args["on"], expected_version=args["expected_version"],
                              condition_version=args.get("condition_version"), op=op)
        elif action == "path":
            item = tasks.path(id, args["text"], test=args["test"], stop=args["stop"],
                              reviewer=args["recipient"], delegate=args.get("delegate"),
                              project=args.get("project"), minutes=args.get("minutes"),
                              source=args.get("source"), condition_version=args.get("condition_version"), op=op)
        elif action == "report":
            item = tasks.report(id, args["signal"], evidence=args["evidence"], ref=args["ref"],
                                expected_version=args["expected_version"], op=op)
        elif action == "assess":
            item = tasks.assess(id, args["state"], evidence=args.get("text"),
                                evidence_refs=args.get("set"), expected_version=args.get("expected_version"),
                                evidence_token=args.get("review_token"), op=op)
        elif action == "claim":
            item = tasks.claim(id, minutes=args.get("minutes", 60), op=op, expected_version=args.get("expected_version"))
        elif action == "move":
            item = tasks.move(id, stage=args.get("stage"), op=op, **_place(args.get("place")))
        elif action == "park":
            item = tasks.park(id, note=args.get("text"), op=op, expected_version=args.get("expected_version"),
                              review_token=args.get("review_token"))
        elif action == "triage":
            choice = args.get("disposition")
            item = tasks.triage(
                id, accept=choice == "accept", icebox=choice == "icebox", dismiss=choice == "dismiss",
                bank=choice == "bank", stage=args.get("stage"), recheck_after=args.get("recheck_after"),
                note=args.get("text"), op=op,
            )
        elif action == "bank":
            item = tasks.bank(id, recheck_after=args.get("recheck_after"), about=args.get("about"),
                              note=args.get("text"), op=op, expected_version=args.get("expected_version"))
        elif action == "bank_keep":
            item = tasks.bank_keep(id, recheck_after=args.get("recheck_after"), note=args.get("text"), op=op,
                                   expected_version=args.get("expected_version"))
        elif action == "obviate":
            item = tasks.obviate(id, by=args["by"], evidence=args["evidence"], op=op)
            if "proposal" in item:
                return StructuredView(
                    {"proposal": render.compact(item["proposal"]), "target": item["target"]},
                    text=f"Proposed {item['proposal']['id']}: {item['proposal']['title']}. "
                    "No standing bank.obviate grant, so a decider must accept it.",
                )
        else:
            item = getattr(tasks, action)(id, op=op)
        return item
    raise DomainError("not_found", "Unknown tool")


def _tool_error(code, message, details, protocol, name, arguments, *, retry_op=None, read_only=False, recovery=None):
    recovery = recovery or {
        "conflict": "Read current state and compare it with the original request before retrying.",
        "unauthenticated": "Check the bearer credential configured for this Daymark endpoint.",
        "forbidden": "Ask the authorized person to decide.",
        "not_found": "Check the workspace and look up the record again.",
        "remote": "Check the service connection.",
    }.get(code)
    if read_only and code == "forbidden" and name not in _READ_NAMES:
        recovery = "Use daymark_view to inspect the current record in this session."
    if (
        code == "invalid" and name == "daymark_view" and arguments.get("view") == "advise"
        and (message == "Unknown argument" or message.startswith("advise does not take"))
    ):
        recovery = (
            "Use scope or context to narrow advice. For temporary ranking or time limits, "
            'use set, for example ["time-fit.minutes=15","decisions-first","shortlist.size=1"]. '
            "Read view=profiles for available adjustments."
        )
    if code == "invalid" and name == "daymark_view" and arguments.get("view") == "show" and {"scope", "source"} <= arguments.keys():
        recovery = "Use daymark_view find with both source and scope to check for an exact match."
    if code == "invalid" and name == "daymark_view" and arguments.get("view") == "activity" and ({"id", "source"} & arguments.keys()):
        recovery = (
            "For one task, use daymark_view show with its id or source. Start with brief=true for "
            "attributed notes, then use note with a note ID for the full text. Full show includes "
            "recent history. Use since_version if you know the version previously reviewed."
        )
    if code == "invalid" and name == "daymark_view" and arguments.get("view") in {"goal", "goals"} and "scope" in arguments:
        recovery = ("For goal conditions, blockers and gaps, use daymark_view explore with the same scope. "
                    "To list goal records, use daymark_view find with kind=goal and the same scope.")
    if code == "invalid" and name == "daymark_prime" and "scope" in arguments:
        recovery = "Keep the same scope on daymark_view ready and find (kind=memory)."
    if code == "conflict" and name == "daymark_act":
        if arguments.get("action") in {"accept", "dismiss"}:
            recovery = "Read the current proposal; ask the person to review any changed terms."
            if "expected_version" in arguments:
                recovery += " Use daymark_view show with since_version set to the reviewed version."
        elif arguments.get("action") in {"wait", "resume"}:
            recovery = "Read the current wait with daymark_view show. Check whether this reply applies to the current party."
        elif arguments.get("action") == "undo":
            recovery = "Inspect the latest event with daymark_view show before deciding what to restore."
        elif arguments.get("action") in {"done", "release"} and "expected_version" in arguments:
            recovery = (
                "Use daymark_view show with since_version set to the reviewed version. "
                "Check the current holder and handoff before deciding whether this still applies."
            )
        elif arguments.get("action") in {"use_profile", "restore_profile"}:
            recovery = "Read daymark_view profiles and compare the current workspace settings."
    error = {"code": code, "message": message}
    if retry_op is not None:
        error["operation_id"] = retry_op
        recovery = (
            "The service may have committed the write. To retry that same request, "
            f"keep its arguments and use op={json.dumps(retry_op, ensure_ascii=False)}."
        )
    if details:
        error["details"] = details
    if recovery:
        error["recovery"] = recovery
    text = "\n".join([f"error: {code}: {message}", *details, *([recovery] if recovery else [])])
    result = {"content": [{"type": "text", "text": text}], "isError": True}
    if protocol >= "2025-06-18":
        result["structuredContent"] = {"error": error}
    return result


def _rpc_error(id, code, message):
    return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}


def handle(tasks, message, *, context=None, protocol=_PROTOCOLS[-1], read_only=False):
    """Answer a request or a batch negotiated by a March 2025 client."""
    if isinstance(message, list) and message and protocol == "2025-03-26":
        replies = []
        for item in message:
            if isinstance(item, list):
                response = _rpc_error(None, -32600, "Nested batches are invalid")
            elif isinstance(item, dict) and item.get("method") == "initialize":
                request_id = item.get("id")
                response = _rpc_error(request_id if type(request_id) in (str, int) else None,
                                      -32600, "Initialize outside the batch")
            else:
                response = handle(tasks, item, context=context, protocol=protocol, read_only=read_only)
            if response is not None:
                replies.append(response)
        return replies or None
    if not isinstance(message, dict):
        return _rpc_error(None, -32600, "Invalid request")
    id = message.get("id")
    if "id" in message and type(id) not in (str, int):
        return _rpc_error(None, -32600, "Invalid request id")
    method = message.get("method")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return _rpc_error(id, -32600, "Invalid request")
    if "id" not in message:
        return None
    params = message.get("params", {})
    if not isinstance(params, dict):
        return _rpc_error(id, -32602, "params must be an object")

    def reply(result):
        return {"jsonrpc": "2.0", "id": id, "result": result}

    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str) or not version:
            return _rpc_error(id, -32602, "initialize requires protocolVersion")
        return reply(
            {
                "protocolVersion": version if version in _PROTOCOLS else _PROTOCOLS[-1],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "daymark", "version": __version__},
                "instructions": (
                    _READ_GUIDE if read_only else
                    "For a workspace preference change, start with daymark_view profiles. Confirm the saved rule and who it applies to. Give examples only if requested. For general orientation use daymark_prime. If the request names a scope, pass scope on the first read. "
                    + _SCOPE_GUIDE + " Settings and memories are shared across this workspace. "
                    "Apply personal or time-limited choices per call unless the person asks to share them. "
                    "Repeat receive with the same return and no op. For other writes, choose a fresh op. An identical retry with that op returns its original result. "
                    "Use show for current state. Never invent dates or completions."
                ) + _SHORT_CHECK_IN + (
                    " For agreed hard deadlines alone, start with daymark_view agenda with deadlines=true, json=true, the requested horizon "
                    "and scope, and local_day=true for calendar-day cutoffs. When that answers the question, report the matching "
                    "IDs, cutoffs and recorded waits and discuss exclusions only if asked."
                ),
            }
        )
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply(
            {"tools": [t for t in TOOLS if t["name"] in _READ_NAMES] if read_only else TOOLS}
        )
    if method != "tools/call":
        return _rpc_error(id, -32601, "Method not found")
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return _rpc_error(id, -32602, "tools/call requires a name and an arguments object")
    if name not in _TOOLS:
        return _rpc_error(id, -32602, "Unknown tool. Use tools/list for the available names.")
    if (not read_only and name not in _READ_NAMES and "op" not in arguments and isinstance(tasks.engine, Client)
            and not (name == "daymark_act" and arguments.get("action") == "receive")):
        # Keep the receipt key here in case the HTTP service commits the write
        # but its reply fails before Tasks can return a result.
        arguments = {**arguments, "op": uuid.uuid4().hex}
    try:
        value = _invoke(tasks, name, arguments, context=context, read_only=read_only)
        result = {"isError": False}
        if isinstance(value, StructuredView):
            if protocol >= "2025-06-18":
                result["structuredContent"] = value.data
                text = value.text or "Read structuredContent or omit json for text."
            else:
                text = json.dumps(value.data, separators=(",", ":"), ensure_ascii=False)
        elif isinstance(value, dict):
            text = render.line(value, tasks.now(), timezone=tasks.timezone)
            reports_assignee = name in {"daymark_add", "daymark_edit"} and "assignee" in arguments
            if reports_assignee:
                text += f"\nAssigned to {value['assignee_id']}." if value.get("assignee_id") else "\nAssignee cleared."
            if protocol >= "2025-06-18":
                result["structuredContent"] = {
                    key: value[key] for key in ("id", "kind", "title", "status", "version")
                }
                if value["kind"] == "reminder":
                    result["structuredContent"].update(render.reminder_fields(value))
                if reports_assignee:
                    result["structuredContent"]["assignee_id"] = value.get("assignee_id")
                if name == "daymark_act" and arguments["action"] in {"link", "path"}:
                    result["structuredContent"]["advances"] = value["advances"]
                if value.get("archived"):
                    result["structuredContent"]["archived"] = True
                if name == "daymark_act" and arguments["action"] in {"take", "join", "claim", "release"}:
                    result["structuredContent"].update(
                        claimed_by=value.get("claimed_by"), claim_until=value.get("claim_until")
                    )
                    if arguments["action"] == "take" and "project" in arguments:
                        result["structuredContent"]["project_id"] = value["project_id"]
        else:
            text = value
            if name == "daymark_act" and arguments["action"] in {"take", "join"} and protocol >= "2025-06-18":
                result["structuredContent"] = {"task": None}
        result["content"] = [{"type": "text", "text": text}]
    except DomainError as exc:
        error = _tool_error(exc.code, str(exc), exc.details, protocol, name, arguments, read_only=read_only)
    except ClientError as exc:
        error = _tool_error(
            exc.code, str(exc), [], protocol, name, arguments, recovery=exc.recovery,
            retry_op=arguments.get("op") if exc.uncertain and name not in _READ_NAMES else None,
        )
    except Exception:  # noqa: BLE001 - never leak stored content through errors
        return _rpc_error(id, -32603, "The request failed")
    else:
        return reply(result)
    return reply(error)


def serve(tasks, stdin=None, stdout=None, *, context=None, read_only=False):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    protocol = _PROTOCOLS[0]
    for raw in stdin:
        if not raw.strip():
            continue
        try:
            message = json.loads(raw, object_pairs_hook=unique_fields)
        except (ValueError, RecursionError):
            response = _rpc_error(None, -32700, "Parse error")
        else:
            response = handle(
                tasks, message, context=context, protocol=protocol, read_only=read_only
            )
            if isinstance(response, dict) and "protocolVersion" in response.get("result", {}):
                protocol = response["result"]["protocolVersion"]
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
