"""The simple surface: plain verbs over the typed engine.

``Tasks`` wraps a Store (or the HTTP Client) for callers that want to say
"add this, due Friday" and "what is ready?" without composing payloads. It
reads the current version itself, mints short IDs and operation IDs, and
resolves a small, explicit date grammar. It never guesses: an unrecognised
date or recurrence is an error that states the accepted forms.

Pass ``op`` to make a write safe to retry. A repeated ``op`` returns the first
result without writing again.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import time
import uuid
from contextlib import contextmanager, nullcontext
from copy import copy
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta
from dateutil.tz import datetime_ambiguous, datetime_exists, resolve_imaginary
from pydantic import ValidationError

from . import coordination, exchange, paths, plans, views
from .client import Client
from .cursors import cursor_number
from .models import (
    MAX_EXACT,
    OBVIATE_METADATA,
    DomainError,
    Recurrence,
    SourceRef,
    Temporal,
    first_occurrence,
    normalize_now,
    require_active_round,
    require_visible_proposal,
    start_has_arrived,
)
from .participants import Directory

OBVIATE = OBVIATE_METADATA  # Metadata key on a proposal to close a task as no longer needed.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"  # No 0/o, 1/l/i.
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_BYDAY = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
_UNITS = {"d": "days", "w": "weeks", "m": "months", "y": "years"}
_FREQ = {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}

WHEN_FORMS = (
    "Accepted dates: YYYY-MM-DD, YYYY-MM-DDTHH:MM (local to the timezone) or with a "
    "UTC offset, today, tomorrow, a weekday name (the next one), +Nd, +Nw, +Nm, +Ny; "
    "any of the relative forms may be followed by HH:MM."
)
EVERY_FORMS = (
    "Accepted recurrences: day, week, month, year, 'N days|weeks|months|years', "
    "weekdays, a weekday list such as 'mon,thu', or an RRULE body such as "
    "'FREQ=MONTHLY;BYMONTHDAY=1'."
)


def _explicit_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        raise DomainError(
            "invalid", "Unrecognized Daymark timezone",
            ["Use an IANA name such as America/New_York, Europe/London or UTC with --tz or DAYMARK_TZ."],
        ) from None
    return name


def local_timezone(explicit: str | None = None) -> str:
    """Honor the call's zone, then the configured zone, then the host's IANA zone."""
    if explicit is not None:
        return _explicit_timezone(explicit)
    if configured := os.environ.get("DAYMARK_TZ"):
        return _explicit_timezone(configured)
    if host_zone := os.environ.get("TZ"):
        try:
            ZoneInfo(host_zone)
            return host_zone
        except (KeyError, ValueError, OSError):
            pass  # The host may be using a POSIX TZ expression instead of an IANA key.
    try:
        target = os.path.realpath("/etc/localtime")
        if "/zoneinfo/" in target:
            name = target.split("/zoneinfo/", 1)[1]
            ZoneInfo(name)
            return name
    except (KeyError, ValueError, OSError):
        return "UTC"
    return "UTC"


def _weekday(word):
    matches = [i for i, name in enumerate(_WEEKDAYS) if len(word) >= 3 and name.startswith(word)]
    return matches[0] if len(matches) == 1 else None


def _check_wall_time(at):
    if not datetime_exists(at):
        valid = resolve_imaginary(at).isoformat()
        raise DomainError("invalid", f"This local time does not exist in {at.tzinfo}",
                          [f"Choose an existing local time, for example {valid}."])
    if datetime_ambiguous(at):
        choices = [at.replace(fold=fold).isoformat() for fold in (0, 1)]
        raise DomainError("invalid", f"This local time occurs twice in {at.tzinfo}",
                          ["Specify the intended offset: " + " or ".join(choices)])


def parse_when(text, timezone="UTC", now=None, *, _replay=False) -> dict:
    """Resolve the documented date grammar to a Temporal dict, or raise."""
    if isinstance(text, dict):
        return Temporal.model_validate(text).model_dump(mode="json")
    if not isinstance(text, str) or not text.strip():
        raise DomainError("invalid", "Unrecognized date", [WHEN_FORMS])
    zone, raw = ZoneInfo(timezone), text.strip()
    today = normalize_now(now).astimezone(zone).date()
    lowered = raw.lower()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return Temporal(date=raw, timezone=timezone).model_dump(mode="json")
        if re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
            at = datetime.fromisoformat(raw)
            if at.tzinfo is None:
                at = at.replace(tzinfo=zone)
                if not _replay:
                    _check_wall_time(at)
            return Temporal(at=at, timezone=timezone).model_dump(mode="json")
        match = re.fullmatch(r"(\S+)(?:\s+(\d{1,2}):(\d{2}))?", lowered)
        if not match:
            raise ValueError
        word, hour, minute = match.groups()
        relative = re.fullmatch(r"\+(\d{1,4})([dwmy])", word)
        if word == "today":
            day = today
        elif word == "tomorrow":
            day = today + timedelta(days=1)
        elif relative:
            day = today + relativedelta(**{_UNITS[relative[2]]: int(relative[1])})
        elif _weekday(word) is not None:
            day = today + timedelta(days=(_weekday(word) - today.weekday() - 1) % 7 + 1)
        else:
            raise ValueError
        if hour is None:
            value = Temporal(date=day, timezone=timezone, expression=raw)
        else:
            at = datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=zone)
            if _replay:
                # Match the original result on receipts from earlier versions.
                at = resolve_imaginary(at)
            else:
                _check_wall_time(at)
            value = Temporal(at=at, timezone=timezone, expression=raw)
        return value.model_dump(mode="json")
    except DomainError:
        raise
    except (ValueError, OverflowError):
        raise DomainError("invalid", "Unrecognized date", [WHEN_FORMS]) from None


def parse_every(text) -> str:
    """Resolve the documented recurrence shorthand to an RRULE body, or raise."""
    if not isinstance(text, str) or not text.strip():
        raise DomainError("invalid", "Unrecognized recurrence", [EVERY_FORMS])
    raw = text.strip()
    if raw.upper().startswith(("FREQ=", "RRULE:")):
        return raw.upper().removeprefix("RRULE:")
    lowered = raw.lower().removeprefix("every ").strip()
    if lowered in _FREQ:
        return f"FREQ={_FREQ[lowered]}"
    if lowered == "weekdays":
        return "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    match = re.fullmatch(r"(\d{1,4})\s*(day|week|month|year)s?", lowered)
    if match and int(match[1]) >= 1:
        return f"FREQ={_FREQ[match[2]]};INTERVAL={int(match[1])}"
    days = [_weekday(part.strip()) for part in lowered.split(",")]
    if days and all(day is not None for day in days):
        return "FREQ=WEEKLY;BYDAY=" + ",".join(_BYDAY[day] for day in sorted(set(days)))
    raise DomainError("invalid", "Unrecognized recurrence", [EVERY_FORMS])


STAGE_FORMS = (
    "Stages: comma-separated id:label:status:color, for example "
    "'todo:To do:open:grey,doing:Doing:open:blue,done:Done:completed:green'. "
    "Status is open, waiting, completed or cancelled (default open); label and colour "
    'are optional. Include at least one open and one completed stage; "" restores '
    "the defaults."
)


def parse_stages(spec) -> list[dict]:
    """A stage list from a list of dicts or the documented text form, or raise."""
    if isinstance(spec, list):
        return spec
    if not isinstance(spec, str):
        raise DomainError("invalid", "Unrecognized stages", [STAGE_FORMS])
    out = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) > 4 or not bits[0]:
            raise DomainError("invalid", "Unrecognized stages", [STAGE_FORMS])
        stage = {"id": bits[0], "label": bits[1] if len(bits) > 1 and bits[1] else bits[0]}
        stage["status"] = bits[2] if len(bits) > 2 and bits[2] else "open"
        if len(bits) > 3 and bits[3]:
            stage["color"] = bits[3]
        out.append(stage)
    return out


TYPE_FORMS = (
    "Types: comma-separated id:label[:color][:container], for example "
    "'epic:Epic:violet:container,story:Story:blue,bug:Bug:red'. \"\" removes them."
)
FIELD_FORMS = (
    "Fields: comma-separated id:label:type[:options or unit], for example "
    "'points:Points:number,risk:Risk:option:low|medium|high,spec:Spec:url'. Types are "
    "text, number, option, options, date, bool, person and url; options are separated "
    'by |; a number may name its unit. "" removes them.'
)


def parse_types(spec) -> list[dict]:
    if isinstance(spec, list):
        return spec
    if not isinstance(spec, str):
        raise DomainError("invalid", "Unrecognized types", [TYPE_FORMS])
    out = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        bits = [b.strip() for b in part.split(":")]
        if not bits[0] or len(bits) > 4:
            raise DomainError("invalid", "Unrecognized types", [TYPE_FORMS])
        item = {"id": bits[0], "label": bits[1] if len(bits) > 1 and bits[1] else bits[0]}
        for extra in bits[2:]:
            if extra == "container":
                item["container"] = True
            elif extra:
                item["color"] = extra
        out.append(item)
    return out


def parse_fields(spec) -> list[dict]:
    if isinstance(spec, list):
        return spec
    if not isinstance(spec, str):
        raise DomainError("invalid", "Unrecognized fields", [FIELD_FORMS])
    out = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) < 3 or len(bits) > 4 or not bits[0]:
            raise DomainError("invalid", "Unrecognized fields", [FIELD_FORMS])
        item = {"id": bits[0], "label": bits[1] or bits[0], "type": bits[2]}
        if len(bits) == 4 and bits[3]:
            if bits[2] in {"option", "options"}:
                item["options"] = [
                    {"id": o.strip(), "label": o.strip()} for o in bits[3].split("|") if o.strip()
                ]
            else:
                item["unit"] = bits[3]
        out.append(item)
    return out


def parse_config(*, preset=None, stages=None, types=None, fields=None) -> dict:
    """A configuration from a preset name and/or parts; parts override the preset."""

    config = {}
    if preset is not None:
        if preset not in plans.PRESETS:
            raise DomainError("invalid", "Unknown preset", sorted(plans.PRESETS))
        config.update(plans.PRESETS[preset]["config"])
    for key, value, parse in (
        ("stages", stages, parse_stages),
        ("types", types, parse_types),
        ("fields", fields, parse_fields),
    ):
        if value is not None:
            config[key] = parse(value)
    return config


def _number(key, text):
    """A custom number from text: a whole number kept exact within ±(2**53 - 1), else
    a finite decimal. Anything else is refused, never rounded or guessed."""
    from .models import MAX_EXACT, plain_number

    hint = f"Field {key} takes {plans.FIELD_HINTS['number']}"
    if re.fullmatch(r"[+-]?\d+", text):
        value = int(text)
    else:
        try:
            value = float(text)
        except ValueError:
            raise DomainError("invalid", hint) from None
        if (
            value.is_integer()
            and abs(value) <= MAX_EXACT
            and "." not in text
            and "e" not in text.lower()
        ):
            value = int(value)
    if not plain_number(value):
        raise DomainError("invalid", hint)
    return value


def parse_measure(spec):
    if isinstance(spec, dict) or spec is None:
        return spec
    bits = [b.strip() for b in str(spec).split(":")]
    if len(bits) < 2 or len(bits) > 4 or not bits[0]:
        raise DomainError("invalid", "A measure is Label:target[:current[:unit]]")
    try:
        numbers = [float(b) for b in bits[1:3] if b != ""]
    except ValueError:
        raise DomainError("invalid", "A measure is Label:target[:current[:unit]]") from None
    out = {"label": bits[0], "target": numbers[0]}
    if len(numbers) > 1:
        out["current"] = numbers[1]
    if len(bits) == 4 and bits[3]:
        out["unit"] = bits[3]
    return out


_DATE_FIELDS = {
    "due": "deadline",
    "plan": "planned",
    "start": "earliest_start",
    "target": "latest_target",
}


class Tasks:
    """Plain verbs for one workspace. ``actor`` names who is acting, for claims and notes."""

    def __init__(self, engine, workspace="default", *, actor=None, timezone=None, now=None):
        self.engine = engine
        self.workspace = workspace
        # The HTTP client is already bound to a workspace by its credential.
        remote = isinstance(engine, Client)
        self._ws = () if remote else (workspace,)
        # Over HTTP the server records its authenticated principal instead.
        self._take_identity = remote or actor is not None
        self.actor = "agent" if actor is None else actor
        self._who = {} if remote else {"actor": self.actor}
        self.timezone = local_timezone(timezone)
        self._now = now

    # -- plumbing

    def now(self):
        return normalize_now(self._now)

    @staticmethod
    def _op_id(op):
        if op is None:
            return uuid.uuid4().hex
        if not isinstance(op, str) or not 1 <= len(op) <= 200:
            raise DomainError("invalid", "Operation ID must be 1 to 200 characters")
        return op

    @staticmethod
    def _part_id(base, part):
        key = f"{base}:{part}"
        return key if len(key) <= 200 else str(uuid.uuid5(uuid.NAMESPACE_URL, "daymark:" + key))

    @staticmethod
    def _pair_first_id(base, action):
        """The first step's sibling key when the caller's ID names the final step."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"daymark:{action}:{base}"))

    def _retry_context(self, op, action, id=None):
        """Look up the original read, never trust an arbitrary result under the same ID."""
        lookup = getattr(self.engine, "receipt_context", None)
        if op is None or not lookup:
            return None
        return lookup(*self._ws, self._op_id(op), action=action, entity_id=id, **self._who)

    def _read_for_write(self, id, op, action):
        """Use the original input if a duplicate committed while we read the record."""
        retry = self._retry_context(op, action, id)
        if retry:
            return retry["before"], retry
        current = self.engine.get(*self._ws, id)
        # GET may already include the other caller's change. Check before
        # testing a version or building fields from that newer record.
        retry = self._retry_context(op, action, id)
        return (retry["before"] if retry else current), retry

    @staticmethod
    def _retry_dates(fields, result, date_keys):
        # Keep the first absolute value when the caller retries the same relative
        # expression in the same timezone. The kernel still compares the entire
        # original request, including which fields were supplied.
        out = dict(fields)
        for key in date_keys:
            value, saved = fields.get(key), result.get(key)
            if (
                isinstance(value, dict) and isinstance(saved, dict)
                and value.get("expression") and value["expression"] == saved.get("expression")
                and value["timezone"] == saved["timezone"]
            ):
                out[key] = saved
        return out

    def _new_id(self):
        for attempt in range(40):
            size = 4 + attempt // 4
            candidate = "dm-" + "".join(secrets.choice(_ALPHABET) for _ in range(size))
            try:
                self.engine.get(*self._ws, candidate)
            except Exception as exc:  # client and store raise different types
                if getattr(exc, "code", None) == "not_found" or (
                    getattr(exc, "status_code", None) == 404
                ):
                    return candidate
                raise
        return "dm-" + uuid.uuid4().hex

    @staticmethod
    def _check_expected_version(expected_version):
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise DomainError("invalid", "expected_version must be a positive integer")

    def _act(self, id, action, fields=None, *, op=None, build=None, expected_version=None, date_keys=(), review_token=None):
        """Apply the caller's intent or verify it against the original kernel receipt."""
        self._check_expected_version(expected_version)
        key = self._op_id(op)
        for attempt in range(4):
            current, retry = self._read_for_write(id, op, action)
            if not retry and not self._ws and action in ("skip", "complete") and current["status"] != "proposed":
                require_active_round(current, action)  # Older services lack this guard.
            if build and expected_version is not None and expected_version != current["version"]:
                # Never send fields derived from an older read at a caller's future version.
                raise DomainError("conflict", "Version mismatch")
            changes = build(current, retry) if build else (fields or {})
            if review_token is not None:
                changes = {**changes, "review_token": review_token}
            if retry:
                changes = self._retry_dates(changes, retry["result"], date_keys)
            version = expected_version if expected_version is not None else current["version"]
            try:
                return self.engine.execute(
                    *self._ws, key, action, {"id": id, **changes}, expected_version=version,
                    **self._who,
                )
            except Exception as exc:
                if getattr(exc, "code", None) != "conflict" or retry or attempt == 3:
                    raise
                if op and self._retry_context(op, action, id):
                    continue  # A simultaneous request recorded its result after our first read.
                if action == "undo" or review_token is not None or expected_version is not None or self.engine.get(*self._ws, id)["version"] == version:
                    raise  # Stale explicit precondition or a domain refusal such as a live claim.

    _missing = staticmethod(Directory._missing)

    def _person(self, value, *, inbox=False):
        return Directory(self.engine, *self._ws).person(value, inbox=inbox)

    def _actor_names(self, name):
        return Directory(self.engine, *self._ws).names(name)

    def _resolve(self, fields, *, retry=None):
        if "lead" in fields:  # A project's lead is its assignee.
            fields = {
                **{k: v for k, v in fields.items() if k != "lead"},
                "assignee": fields["lead"],
            }
        for field, target in (("assignee", "assignee_id"), ("delegate", "delegate_id")):
            if requested := fields.get(field):
                saved = retry["result"].get(target) if retry else None
                if requested == saved:
                    continue
                try:
                    resolved = self._person(requested)
                except DomainError as exc:
                    if not saved or exc.code != "invalid":
                        raise
                    resolved = None
                if saved and resolved != saved:
                    raise DomainError(
                        "conflict", f"The {field} does not resolve to the actor on this receipt",
                        [f"The recorded {field} ID is {saved}. Use that ID to retry the original assignment."],
                    )
                fields = {**fields, field: resolved}
        return fields

    def parse_values(self, project, pairs):
        """Custom field values from ``id=value`` text, typed by the project's fields:
        numbers, yes/no, comma lists for multi-option fields, a person's name or ID.
        An empty value clears the field. Unknown fields are left for the engine to
        refuse with the list of declared ones."""
        declared = {}
        if hasattr(self.engine, "workspace_fields"):
            declared.update({f["id"]: f for f in self.engine.workspace_fields(*self._ws)})
        if project:
            declared.update({f["id"]: f for f in self.engine.get(*self._ws, project)["fields"]})
        out = {}
        for pair in pairs or []:
            key, sep, text = pair.partition("=")
            key = key.strip()
            if not sep or not key:
                raise DomainError("invalid", "Set a field as id=value", sorted(declared))
            kind = declared.get(key, {}).get("type")
            text = text.strip()
            if text == "":
                out[key] = None
            elif kind == "number":
                out[key] = _number(key, text)
            elif kind == "bool":
                lowered = text.lower()
                if lowered not in {"yes", "no", "true", "false"}:
                    raise DomainError("invalid", f"Field {key} takes yes or no")
                out[key] = lowered in {"yes", "true"}
            elif kind == "options":
                out[key] = [part.strip() for part in text.split(",") if part.strip()]
            elif kind == "person":
                out[key] = self._person(text)
            else:
                out[key] = text
        return out

    def _fields(self, values, *, replay=False):
        """Translate friendly keyword names into entity fields."""
        out = {}
        for key, value in values.items():
            if value is None:
                continue
            if key in _DATE_FIELDS:
                out[_DATE_FIELDS[key]] = (
                    None if value == "" else parse_when(value, self.timezone, self._now, _replay=replay)
                )
            elif key == "after":
                out["depends_on"] = [value] if isinstance(value, str) else list(value)
            elif key == "project":
                out["project_id"] = value or None
            elif key == "parent":
                out["parent_id"] = value or None
            elif key == "goal":
                out["goal_id"] = value or None
            elif key == "assignee":
                out["assignee_id"] = value or None
            elif key == "delegate":
                out["delegate_id"] = value or None
            elif key == "principal":
                out["messaging_principal"] = value or None
            elif key == "labels":
                out["label_ids"] = list(value)
            elif key == "contexts":
                out["context_ids"] = list(value)
            elif key == "minutes":
                out["estimate_minutes"] = None if value == "" else value
            elif key == "actual_minutes":
                out["actual_duration_minutes"] = None if value == "" else value
            elif key == "capacity":
                out["capacity_minutes"] = value
            elif key == "planned_tasks":
                out["planned_task_ids"] = list(value)
            elif key == "move":
                out["next_move"] = value or None
            elif key in {"scope", "stage", "managed_by", "type"}:
                out[key] = value or None
            elif key == "advances":
                names = [value] if isinstance(value, str) else list(value)
                out["advances"] = [x for x in names if x]  # "" clears
            elif key == "milestone" and not isinstance(value, bool):
                out["milestone_id"] = value or None  # Membership: the milestone it counts toward.
            elif key in {"milestone", "is_milestone"}:
                out["milestone"] = bool(value)  # The marker: this task is a milestone.
            elif key == "values":
                out["values"] = dict(value)
            else:
                out[key] = value
        return out

    def _recurrence(self, every, fields, after_completion, index=0, fallback=None):
        supplied = fields.get("planned") or fields.get("deadline") or fallback
        anchor = {**(supplied or parse_when("today", self.timezone, self._now)), "expression": None}
        result = {
            "rule": parse_every(every),
            "mode": "after_completion" if after_completion else "fixed",
            "timezone": anchor["timezone"],
            "anchor": anchor,
            # Changing the rule mid-series keeps this round's place in it.
            "occurrence_index": index,
        }
        if not supplied:
            try:
                schedule = Recurrence.model_validate(result)
            except ValidationError as exc:
                raise DomainError("invalid", "Invalid recurrence rule", [EVERY_FORMS]) from exc
            first = first_occurrence(schedule)
            if first is None:
                raise DomainError("invalid", "This recurrence has no starting date on or after today",
                                  ["Review the rule ending or provide an explicit first plan date."])
            result["anchor"] = first.model_dump(mode="json")
        return result

    # -- capture

    def add(
        self,
        title,
        *,
        kind="task",
        every=None,
        after_completion=False,
        note=None,
        proposed=False,
        source=None,
        id=None,
        op=None,
        **fields,
    ):
        """Create an entity. Dates: due, plan, start, target. Links: project, parent,
        goal, after (dependencies). Also priority, description, minutes, move,
        waiting_on, labels, contexts, metadata. ``source`` is "system:kind:id"; a
        second add with the same source is refused, so captures are not duplicated.
        """
        retry = self._retry_context(op, "create", id)
        payload = {"kind": kind, "title": title, **self._fields(self._resolve(fields, retry=retry), replay=bool(retry))}
        if retry:
            date_keys = [_DATE_FIELDS[k] for k, v in fields.items() if k in _DATE_FIELDS and isinstance(v, str)]
            payload = self._retry_dates(payload, retry["result"], date_keys)
        if every:
            original = (retry["result"].get("recurrence") or {}) if retry else {}
            payload["recurrence"] = self._recurrence(
                every, payload, after_completion, fallback=original.get("anchor"),
            )
            if not payload.get("planned") and not payload.get("deadline"):
                payload["planned"] = payload["recurrence"]["anchor"]
        if proposed:
            payload["status"] = "proposed"
        elif payload.get("waiting_on"):
            payload["status"] = "waiting"
        if source is not None:
            payload["source_refs"] = [SourceRef.parse_ref(source).model_dump()]
        capture_options = {}
        if note:
            # Part of the same write, so a retry can never lose or repeat it.
            saved = next(iter(retry["result"]["notes"]), {}) if retry else {}
            author = self.actor
            if not self._ws:
                # An old receipt can contain a historical supplied author.
                # Fresh capture on a current service is stamped inside the write.
                # A 0.5 service has no trustworthy way to name its principal here.
                author = saved.get("author")
                if not retry and self.engine.identity() is not None:
                    capture_options["attribute_capture_note"] = True
            payload["notes"] = [
                {
                    "id": saved.get("id") or uuid.uuid4().hex[:12],
                    "at": normalize_now(saved.get("at")).isoformat(),
                    "author": author,
                    "text": note,
                }
            ]
        payload["id"] = id or (retry["result"]["id"] if retry else self._new_id())
        try:
            return self.engine.execute(
                *self._ws, self._op_id(op), "create", payload, expected_version=0, **self._who, **capture_options
            )
        except Exception as exc:
            if retry or not op or getattr(exc, "code", None) != "conflict":
                raise
            if not self._retry_context(op, "create", id):
                raise
            return self.add(
                title, kind=kind, every=every, after_completion=after_completion, note=note,
                proposed=proposed, source=source, id=id, op=op, **fields,
            )

    def propose(self, title, **fields):
        """Suggest a task for a person to accept or dismiss. It is not ready work."""
        return self.add(title, proposed=True, **fields)

    def remember(self, text, *, scope=None, source=None, op=None):
        """Keep an explicitly supplied fact for later sessions in this workspace."""
        if not isinstance(text, str) or not text.strip():
            raise DomainError("invalid", "A remembered fact needs text")
        return self.add(text, kind="memory", scope=scope, source=source, op=op)

    def memories(self):
        return self.engine.list(*self._ws, kind="memory")

    def actor_add(
        self,
        name,
        *,
        type="person",
        id=None,
        aliases=None,
        principal=None,
        description=None,
        op=None,
    ):
        """Register an actor (person, agent or service) in this workspace's directory."""
        if not isinstance(name, str) or not name.strip():
            raise DomainError("invalid", "An actor needs a display name")
        return self.add(
            name.strip(),
            kind="actor",
            id=id,
            actor_type=type,
            aliases=list(aliases) if aliases else [],
            principal=principal,
            description=description,
            op=op,
        )

    @staticmethod
    def _actor_slug(name):
        slug = re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower()).strip("-_")
        return slug[:64] or None

    def _find_actor_for_register(self, target_id, name):
        if target_id:
            try:
                return self.engine.get(*self._ws, target_id)
            except Exception as exc:
                if getattr(exc, "code", None) != "not_found" and getattr(exc, "status_code", None) != 404:
                    raise
        from .search import fold_text

        wanted = fold_text(name.strip())
        matches = [
            item
            for item in self.engine.list(*self._ws, kind="actor", include_archived=True)
            if fold_text(item["id"]) == wanted
            or fold_text(item["title"].strip()) == wanted
            or any(fold_text(a.strip()) == wanted for a in (item.get("aliases") or ()))
            or (item.get("messaging_principal") and fold_text(item["messaging_principal"].strip()) == wanted)
        ]
        return matches[0] if len(matches) == 1 else None

    def _reconcile_registered_actor(self, existing, *, type, aliases, explicit_principal, op):
        if existing["kind"] != "actor":
            raise DomainError(
                "conflict",
                f"ID '{existing['id']}' is already used by a {existing['kind']}",
                ["Pass --id to choose a different actor ID."],
            )
        if existing.get("actor_type") == "person":
            raise DomainError(
                "forbidden",
                "Only a registered person may create or change a person, or give an actor a person's name",
                ['Choose a different name or ID for this agent, or use daymark actor add "Name" --type person as a registered person.'],
            )
        if existing.get("archived"):
            raise DomainError(
                "conflict",
                f"Actor '{existing['id']}' is archived",
                [f"Restore it with: daymark unarchive {existing['id']}"],
            )
        if existing.get("actor_type") != type:
            raise DomainError(
                "conflict",
                f"Actor '{existing['id']}' is already registered as {existing.get('actor_type')}",
                [f"Change its type with: daymark actor identify {existing['id']} --type {type}"],
            )
        current_aliases = list(existing.get("aliases") or ())
        seen = {a.casefold() for a in current_aliases}
        extra = [a for a in aliases if a.casefold() not in seen]
        need_principal = explicit_principal is not None and explicit_principal != existing.get("messaging_principal")
        if not extra and not need_principal:
            return existing
        return self.actor_identify(
            existing["id"],
            aliases=(current_aliases + extra) if extra else None,
            principal=explicit_principal if need_principal else None,
            op=op,
        )

    def register(
        self,
        name=None,
        *,
        type="agent",
        id=None,
        aliases=None,
        principal=None,
        description=None,
        op=None,
    ):
        """Idempotently register an agent or service actor in this workspace.

        Defaults ``type`` to ``agent``, derives a slug ``id`` and ``principal`` from
        ``name`` (or the caller's ``--as`` / ``DAYMARK_ACTOR`` identity), and returns
        the existing actor if already registered.
        """
        if type not in {"agent", "service"}:
            raise DomainError(
                "invalid",
                "register is for agents and services; register people with actor add",
                ['Register an agent: daymark register "NAME" (or a person: daymark actor add "NAME" --type person).'],
            )
        explicit_id = None
        if id is not None:
            if not isinstance(id, str) or not id.strip():
                raise DomainError("invalid", "Actor ID must not be blank")
            explicit_id = id.strip()
        if name is None:
            me = self._me()
            if explicit_id:
                resolved_name = explicit_id
            elif me and me != "agent":
                resolved_name = me
            else:
                raise DomainError(
                    "invalid",
                    "Name the agent to register",
                    ['Run: daymark register "NAME" (or pass --as NAME / set DAYMARK_ACTOR).'],
                )
        else:
            if not isinstance(name, str) or not name.strip():
                raise DomainError("invalid", "An actor needs a display name")
            resolved_name = name.strip()

        target_id = explicit_id or self._actor_slug(resolved_name)
        explicit_principal = None
        if principal is not None:
            if not isinstance(principal, str) or not principal.strip():
                raise DomainError("invalid", "Messaging principal must not be blank")
            explicit_principal = principal.strip()
        resolved_principal = explicit_principal or target_id

        clean_aliases = []
        if aliases:
            seen = set()
            for raw in aliases:
                if not isinstance(raw, str) or not raw.strip():
                    raise DomainError("invalid", "each alias is 1 to 100 non-blank characters")
                cleaned = raw.strip()
                key = cleaned.casefold()
                if key not in seen:
                    seen.add(key)
                    clean_aliases.append(cleaned)

        if op is not None:
            try:
                return self.actor_add(
                    resolved_name,
                    type=type,
                    id=target_id,
                    aliases=clean_aliases,
                    principal=resolved_principal,
                    description=description,
                    op=op,
                )
            except Exception as exc:
                if getattr(exc, "code", None) != "conflict" or "Entity exists" not in str(exc):
                    raise
                existing = self._find_actor_for_register(target_id, resolved_name)
                if existing is None:
                    raise
                return self._reconcile_registered_actor(
                    existing,
                    type=type,
                    aliases=clean_aliases,
                    explicit_principal=explicit_principal,
                    op=op,
                )

        existing = self._find_actor_for_register(target_id, resolved_name)
        if existing is not None:
            return self._reconcile_registered_actor(
                existing,
                type=type,
                aliases=clean_aliases,
                explicit_principal=explicit_principal,
                op=None,
            )
        return self.actor_add(
            resolved_name,
            type=type,
            id=target_id,
            aliases=clean_aliases,
            principal=resolved_principal,
            description=description,
        )

    def actor_identify(
        self, id, *, type=None, name=None, aliases=None, principal=None, op=None, expected_version=None
    ):
        """Change who an actor is: its type, display name, aliases or messaging principal.

        These are the fields a person is recognised by, so they change only here, never by a
        plain edit. Anyone may re-identify an agent or service; a person record, making an
        actor a person, or taking a person's name needs a registered person (decision A30).
        """
        fields = {}
        if type is not None:
            if type not in {"person", "agent", "service"}:
                raise DomainError("invalid", "Actor type must be person, agent or service")
            fields["actor_type"] = type
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise DomainError("invalid", "An actor needs a display name")
            fields["title"] = name.strip()
        if aliases is not None:
            fields["aliases"] = list(aliases)
        if principal is not None:
            fields["messaging_principal"] = principal or None
        if not fields:
            raise DomainError("invalid", "Name what changes: type, name, aliases or principal")
        return self._act(id, "identify", fields, op=op, expected_version=expected_version)

    def workspace_fields(self):
        """List workspace-level typed field declarations (K3)."""
        return self.engine.workspace_fields(*self._ws)

    def set_workspace_fields(self, fields):
        """Set workspace-level typed field declarations (list of dicts or CLI spec string)."""
        parsed = parse_fields(fields) if isinstance(fields, str) else list(fields)
        return self.engine.set_workspace_fields(*self._ws, parsed)

    def actors(self, *, type=None, archived=False):
        """List registered actors in this workspace, optionally filtered by actor_type."""
        if type is not None and type not in {"person", "agent", "service"}:
            raise DomainError("invalid", "Actor type must be person, agent or service")
        items = self.engine.list(*self._ws, kind="actor", include_archived=archived)
        if type is not None:
            items = [item for item in items if item.get("actor_type") == type]
        return items

    def forget(self, id, *, op=None, expected_version=None, review_token=None):
        """Retire a remembered fact while retaining its archived record and history."""
        return self._act(id, "forget", op=op, expected_version=expected_version, review_token=review_token)

    # -- change

    def edit(self, id, *, every=None, after_completion=False, op=None, expected_version=None, review_token=None, **fields):
        """Edit fields, optionally refusing if the version observed by the caller is stale."""
        resolved = None

        def build(current, retry):
            nonlocal resolved
            if resolved is None:
                resolved = self._resolve(fields, retry=retry)
            changes = self._fields(resolved, replay=bool(retry))
            date_keys = [_DATE_FIELDS[k] for k, v in fields.items() if k in _DATE_FIELDS and isinstance(v, str)]
            out = self._retry_dates(changes, retry["result"], date_keys) if retry else dict(changes)
            if every == "":
                out["recurrence"] = None
            elif every:
                merged = {**current, **out}
                index = (current["recurrence"] or {}).get("occurrence_index", 0)
                fallback = ((retry["result"].get("recurrence") or {}).get("anchor") if retry else None)
                out["recurrence"] = self._recurrence(every, merged, after_completion, index, fallback)
                if (not current["recurrence"] and not merged.get("planned") and not merged.get("deadline")
                        and "plan" not in fields and "due" not in fields
                        and (not retry or retry["result"]["planned"])):
                    # Enrolling an undated task uses the same first round as a
                    # fresh capture. Earlier receipts had no inferred plan.
                    out["planned"] = out["recurrence"]["anchor"]
            return out

        return self._act(id, "update", op=op, build=build, expected_version=expected_version, review_token=review_token)

    def note(self, id, text, *, op=None, expected_version=None):
        """Append a progress note: what was done, learned, or left for the next session."""
        def build(current, retry):
            if retry and self._retry_context(self._pair_first_id(op, "update"), "update", id):
                raise DomainError("conflict", "Operation ID belongs to an update with a note")
            return {"text": text, "author": self.actor}

        return self._act(id, "note", build=build, op=op, expected_version=expected_version)

    def _with_note(self, id, action, fields, note, op, expected_version):
        self._check_expected_version(expected_version)
        base = self._op_id(op)
        note_op = self._pair_first_id(base, "note")
        # 0.5.0 appended the closing note before completing. Validate its own
        # receipt before finishing an interrupted legacy operation.
        legacy_op = base + ":note"
        old_note = (
            op and action == "complete" and len(legacy_op) <= 200
            and self._retry_context(legacy_op, "note", id)
        )
        if not note:
            if old_note or (op and self._retry_context(note_op, "note", id)):
                raise DomainError("conflict", "Operation ID belongs to a request with a note")
            return self._act(id, action, fields, op=op, expected_version=expected_version)
        if old_note:
            if expected_version is not None and old_note["before"]["version"] != expected_version:
                raise DomainError("conflict", "Version mismatch")
            self.note(id, note, op=legacy_op)
            completion_version = None if expected_version is None else expected_version + 1
            return self._act(id, action, fields, op=op, expected_version=completion_version)
        return self._paired_actions(
            id, (note_op, "note", {"text": note, "author": self.actor}), (base, action, fields),
            retryable=op is not None, expected_version=expected_version,
        )

    def done(self, id, *, note=None, actual_minutes=None, op=None, expected_version=None):
        fields = {"actual_duration_minutes": actual_minutes} if actual_minutes is not None else {}
        return self._with_note(id, "complete", fields, note, op, expected_version)

    def park(self, id, *, note=None, op=None, expected_version=None, review_token=None):
        """Shelve an open or waiting task without cancelling it. Resume to make it active again."""
        def build(current, retry):
            self._check_wait_state(current, retry)
            if current["kind"] != "task":
                raise DomainError("invalid", "Only tasks can be parked")
            if current["status"] == "proposed":
                raise DomainError("invalid", "Accept or dismiss a proposal first")
            return {"status": "parked"}

        if note:
            base = self._op_id(op)
            current = self.engine.get(*self._ws, id)
            self._check_wait_state(current, None)
            if current["kind"] != "task":
                raise DomainError("invalid", "Only tasks can be parked")
            if current["status"] == "proposed":
                raise DomainError("invalid", "Accept or dismiss a proposal first")
            return self._with_note(id, "update", {"status": "parked"}, note, base, expected_version)
        return self._act(
            id, "update", build=build, op=op, expected_version=expected_version, review_token=review_token
        )

    # -- the bank: low-priority work that waits invisibly

    def _linked_states(self, refs):
        states = {}
        for ref in sorted(set(refs)):
            try:
                states[ref] = views.watch_state(self.engine.get(*self._ws, ref))
            except Exception as exc:  # client and store raise different types
                if not self._missing(exc):
                    raise
                states[ref] = "missing"
        return states

    def _bank_record(self, current, retry, *, recheck_after=None, about=None, keep=False):
        """The bank record for ``current``: what it watches now, plus an optional recheck date."""
        prev = current.get("bank") or {}
        if retry:
            # The first request is rebuilt from its result. The kernel stamps ``since`` on a request
            # that carries none, and only a keep of a record that had one carries it; sending the
            # stamp back would be another request. Asking for something else is one too.
            stored = retry["result"].get("bank")
            if not isinstance(stored, dict):
                # The operation is recorded, and it banked nothing: an edit, a park, another disposition.
                raise DomainError("conflict", "Operation ID reused with a different request")
            when = prev.get("recheck_after")
            if recheck_after is not None:
                when = parse_when(recheck_after, self.timezone, self._now, _replay=True)
                if when and stored.get("recheck_after") and when["expression"] and (
                    when["expression"], when["timezone"]
                ) == (stored["recheck_after"].get("expression"), stored["recheck_after"].get("timezone")):
                    when = stored["recheck_after"]  # The same relative date resolves as it first did.
            kept = list(prev.get("about", [])) if about is None else list(dict.fromkeys(about))
            if when != stored.get("recheck_after") or kept != stored.get("about"):
                raise DomainError("conflict", "Operation ID reused with a different request")
            carried = keep and prev.get("since")
            record = {k: v for k, v in stored.items() if carried or k != "since"}
            if keep and record.get("checked_at"):
                # The kernel serializes UTC as Z. Rebuild the original +00:00 request.
                record["checked_at"] = normalize_now(record["checked_at"]).isoformat()
            return record
        kept = list(prev.get("about", [])) if about is None else list(dict.fromkeys(about))
        for ref in kept:
            if ref == current["id"]:
                raise DomainError("invalid", "A task cannot be banked about itself")
            self.engine.get(*self._ws, ref)  # Refused as not found when it is not a record here.
        record = {
            "recheck_after": parse_when(recheck_after, self.timezone, self._now) if recheck_after is not None
            else prev.get("recheck_after"),
            "about": kept,
            "watching": self._linked_states([*current["depends_on"], *current["advances"], *kept]),
            "checked_at": self.now().isoformat() if keep else None,
        }
        if keep and prev.get("since"):
            record["since"] = prev["since"]
        return record

    def bank(self, id, *, recheck_after=None, about=None, note=None, op=None, expected_version=None, review_token=None):
        """Bank a task: park it where no working view shows it, to pick up when there is spare capacity.

        Nothing rechecks it on a timer. ``recheck_after`` and ``about`` (records whose change should
        make it worth a look) are the only reasons it comes back; see ``bank_list(due=True)``.
        """
        def check(current):
            self._check_wait_state(current, None)
            if current["kind"] != "task" or current["archived"] or current["status"] not in ("open", "waiting", "parked"):
                raise DomainError("invalid", "Only a live task can be banked", ["Accept or dismiss a proposal first; finished work needs no bank."])

        def build(current, retry):
            if not retry:
                check(current)
            # Banking a capture decides it, as ``triage ID --bank`` does (decision A36).
            return {"status": "parked", "bank": self._bank_record(current, retry, recheck_after=recheck_after, about=about),
                    **self._capture_decided(current, retry)}

        return self._bank_update(id, build, note, op, expected_version, review_token)

    def bank_keep(self, id, *, recheck_after=None, note=None, op=None, expected_version=None, review_token=None):
        """Record that a banked task was looked at and stays banked, so it is due again only on a new change."""
        def build(current, retry):
            if not retry and (current["kind"] != "task" or not current.get("bank")):
                raise DomainError("conflict", "This task is not banked")
            return {"bank": self._bank_record(current, retry, recheck_after=recheck_after, keep=True)}

        return self._bank_update(id, build, note, op, expected_version, review_token)

    def _bank_update(self, id, build, note, op, expected_version, review_token):
        if note and review_token is not None:
            # Only an update can check the token, and a note would already invalidate it.
            # Earlier clients ignored the token and wrote the note first. Replay their pair
            # in its original order, with no new write.
            base = self._op_id(op)
            note_op = self._pair_first_id(base, "note")
            saved_note = self._retry_context(note_op, "note", id) if op else None
            if not saved_note:
                def reviewed(current, retry):
                    return {**build(current, retry), "review_token": review_token}

                return self._paired_actions(
                    id, (self._pair_first_id(base, "update"), "update", reviewed),
                    (base, "note", {"text": note, "author": self.actor}),
                    retryable=op is not None, expected_version=expected_version,
                )
        if note:
            return self._with_note(id, "update", build, note, op, expected_version)

        def plain(current, retry):
            if op and self._retry_context(self._pair_first_id(op, "note"), "note", id):
                raise DomainError("conflict", "Operation ID belongs to a request with a note")
            return build(current, retry)

        return self._act(id, "update", build=plain, op=op, expected_version=expected_version,
                         review_token=review_token)

    def bank_list(self, *, due=False, scope=None, project=None):
        """Banked tasks, oldest first. With ``due``, only those worth another look, each with why."""
        extra = {k: v for k, v in (("scope", scope), ("project", project)) if v is not None}
        return self.engine.bank(*self._ws, now=self._now, due=bool(due), **extra)

    def bank_pick(self, *, fit=None, scope=None, project=None, move=None, limit=5):
        """The best banked candidates for spare capacity: by priority, within ``fit`` minutes.

        Read-only: the time-fit strategy keeps tasks whose own estimate fits, and priority orders
        them. ``move`` is agent or person, matched exactly. Claiming is a separate ``claim``.
        """
        extra = {k: v for k, v in (("fit", fit), ("scope", scope), ("project", project), ("move", move)) if v is not None}
        return self.engine.bank_pick(*self._ws, now=self._now, limit=limit, **extra)

    def obviate(self, id, *, by, evidence, op=None):
        """Close a task because something else made it unnecessary, recording what and why.

        ``by`` is a Daymark ID or a URI (a commit, a message). An actor holding a standing grant
        with scope ``bank.obviate`` closes it directly; anyone else files a proposal for a decider.
        Either way the link, the evidence and the actor are kept as fields. ``reopen`` restores it.
        """
        if not isinstance(by, str) or not by.strip() or not isinstance(evidence, str) or not evidence.strip():
            raise DomainError("invalid", "Obviating needs --by (what made it unnecessary) and --evidence",
                              ["Name a Daymark ID or a URI, and say in a sentence how it does."])
        by, evidence = by.strip(), evidence.strip()
        asker = self._me() or self.actor
        # Choose the original route before checking present-day state or authority.
        # Both _act and propose still verify the action, actor and exact request.
        saved = self.engine.receipt(*self._ws, self._op_id(op)) if op is not None else None
        if saved is None:
            current = self.engine.get(*self._ws, id)
            if op is not None:
                saved = self.engine.receipt(*self._ws, op)
        if saved is not None:
            direct = bool(saved.get("obviated")) or not (saved.get("metadata") or {}).get(OBVIATE)
            title = saved.get("title")
        else:
            if current["kind"] != "task" or current["archived"] or current["status"] not in ("open", "waiting", "parked"):
                raise DomainError("invalid", "Only a live task can be obviated")
            if by == id:
                raise DomainError("invalid", "A task cannot be obviated by itself")
            if not re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", by):
                self.engine.get(*self._ws, by)  # A local record must exist.
            direct = hasattr(self.engine, "matching_grant") and self.engine.matching_grant(
                *self._ws, scope="bank.obviate", grantee=asker, now=self.now()
            )
            title = f"Obviate {current['title']}"
        if direct:
            return self._act(id, "obviate", {"by": by, "evidence": evidence}, op=op)
        proposal = self.propose(
            title,
            description=f"{asker} proposes closing {id}: {evidence}\nMade unnecessary by: {by}",
            metadata={OBVIATE: {"target": id, "by": by, "evidence": evidence, "proposed_by": asker}},
            op=op,
        )
        return {"proposal": proposal, "target": id, "applies": "when a decider accepts the proposal"}

    def skip(self, id, *, op=None):
        """Pass over one occurrence of a recurring task without recording completion."""
        return self._act(id, "skip", op=op)

    def cancel(self, id, *, op=None):
        return self._act(id, "cancel", op=op)

    def reopen(self, id, *, op=None):
        return self._act(id, "reopen", op=op)

    def archive(self, id, *, op=None):
        return self._act(id, "archive", op=op)

    def unarchive(self, id, *, op=None, expected_version=None, review_token=None):
        """Restore an archived record's visibility, retaining its current status."""
        def restore(current, retry):
            if not current["archived"]:
                raise DomainError("conflict", "This record is already visible")
            return {"archived": False}

        return self._act(id, "update", build=restore, op=op,
                         expected_version=expected_version, review_token=review_token)

    def undo(self, id, *, op=None, expected_version=None, review_token=None):
        """Reverse the latest change only if the observed revision still matches."""
        return self._act(id, "undo", op=op, expected_version=expected_version, review_token=review_token)

    def accept(self, id, *, op=None, expected_version=None, review_token=None):
        """Accept the reviewed proposal, retaining a recorded wait.

        An obviation proposal also closes its target, inside the same write on every surface;
        the result then names it as ``obviated_target``.
        """
        def check(current, retry):
            # Older services permit a hidden acceptance. A versioned write
            # ensures a concurrent archive forces a new read before accepting.
            if not retry and not self._ws:
                require_visible_proposal(current)
            return {}

        accepted = self._act(id, "accept", build=check, op=op,
                             expected_version=expected_version, review_token=review_token)
        request = (accepted.get("metadata") or {}).get(OBVIATE)
        return {**accepted, "obviated_target": request["target"]} if isinstance(request, dict) else accepted

    def dismiss(self, id, *, op=None, expected_version=None, review_token=None):
        return self._act(id, "dismiss", op=op, expected_version=expected_version, review_token=review_token)

    def claim(self, id, *, minutes=60, op=None, expected_version=None):
        """Take a task so parallel workers do not collide. Fails if another holds it."""
        return self._act(
            id,
            "claim",
            {"owner": self.actor, "lease_seconds": int(minutes) * 60},
            op=op,
            expected_version=expected_version,
        )

    def take(self, *, scope=None, context=None, project=None, minutes=60, op=None):
        """Claim the first unclaimed ready task explicitly delegated to an agent.

        Selection and claim share one transaction. Returns None for an empty
        queue. Repeating an operation returns its original selection or None.
        """
        if not self._take_identity:
            raise DomainError("invalid", "Choose a distinct worker with --as NAME or DAYMARK_ACTOR")
        if type(minutes) is not int or not 1 <= minutes <= 10080:
            raise DomainError("invalid", "Claim minutes must be between 1 and 10080")
        selection = {"owner": self.actor, "scope": scope, "lease_seconds": minutes * 60}
        if context is not None:
            selection["context"] = context
        if project is not None:
            selection["project"] = project
        result = self.engine.execute(
            *self._ws, self._op_id(op), "take", selection,
            expected_version=0, **self._who,
        )
        return result["task"]

    @staticmethod
    def _swarm_options(goal, max_active):
        paths.text(goal, "Goal ID", 128)
        if type(max_active) is not int or not 1 <= max_active <= 64:
            raise DomainError("invalid", "Choose a maximum of 1 to 64 active claims")

    def swarm(self, goal, *, for_actor=None, max_active=3):
        """A bounded work and review queue for one participant in a shared goal."""
        from .strategies.swarm import swarm

        self._swarm_options(goal, max_active)
        if not self._ws:
            return self.engine.swarm(goal, for_actor=for_actor, max_active=max_active, now=self._now)
        with self.engine.read_snapshot():
            view = self._guide(goal, for_actor=for_actor, commitments=True)
            directory = Directory(self.engine, self.workspace)
            worker = directory.names(view["actor"])
            eligible = {
                t["id"] for t in view["paths"]
                if t["ready"] and t["next_move"] == "agent" and not t["managed_by"] and not t["project_closed"]
                and paths.can_work(directory, worker, t["path"], t["delegate_id"])
            }
            # Exact IDs take precedence over an alias. Resolve actual holders and
            # recipients in the snapshot before counting the viewer's work.
            names = {view["actor"], worker[0]}
            for task in view["paths"]:
                for label in (task["holder"], (task["question"] or {}).get("to")):
                    if label and label not in names and directory.names(label)[0] == worker[0]:
                        names.add(label)
            return swarm(view, max_active=max_active, names=names, eligible_ids=eligible)

    def join(self, goal, *, minutes=60, max_active=3, op=None, expected_task=None, expected_version=None):
        """Claim one eligible contribution under the team's agreed concurrency limit.

        Both a selection and an empty result replay by request ID. Use a new ID
        for the next attempt and check the live lease before starting any work.
        """
        self._swarm_options(goal, max_active)
        if not self._take_identity:
            raise DomainError("invalid", "Choose a distinct worker with --as NAME or DAYMARK_ACTOR")
        if type(minutes) is not int or not 1 <= minutes <= 10080:
            raise DomainError("invalid", "Claim minutes must be between 1 and 10080")
        self._check_expected_version(expected_version)
        if (expected_task is None) != (expected_version is None):
            raise DomainError("invalid", "Guard a join with both the task ID and its displayed version")
        guard = {}
        if expected_task is not None:
            paths.text(expected_task, "Task ID", 128)
            guard = {"expected_task": expected_task, "expected_version": expected_version}
        operation = self._op_id(op)
        if not self._ws:
            return self.engine.join(goal, operation_id=operation, minutes=minutes, max_active=max_active, **guard)
        paths.identity(self.actor, "Worker")

        def select(now):
            # Always use the Store's clock, even for a client previewing a future day.
            live = Tasks(self.engine, self.workspace, actor=self.actor, timezone="UTC", now=now)
            candidate = live.swarm(goal, max_active=max_active)["pick"]
            if guard and (not candidate or candidate["id"] != expected_task or candidate["version"] != expected_version):
                raise DomainError("conflict", "The suggested task changed. Read the goal again.")
            return candidate

        intent = {"owner": self.actor, "goal": goal, "max_active": max_active, "lease_seconds": minutes * 60}
        return self.engine._reserve(self.workspace, operation, {**intent, **guard}, select)["task"]

    def _work_request(self, id, origin, expected_version):
        paths.text(id, "Task ID", 128)
        exchange.source(origin)
        self._check_expected_version(expected_version)
        if expected_version is None:
            raise DomainError("invalid", "Use the displayed version of the claim")
        if not self._take_identity:
            raise DomainError("invalid", "Choose a distinct worker with --as NAME or DAYMARK_ACTOR")
        if self._ws:
            paths.identity(self.actor, "Worker")

    def _assignment(self, item, version, *, replay=False):
        if version != item["version"]:
            raise DomainError("conflict", "The assignment changed. Check the original reservation.")
        brief = paths.path_brief(item)
        if (item["kind"] != "task" or item["status"] != "open" or item["archived"]
                or not brief or not item["advances"] or item["next_move"] != "agent"
                or coordination.open_question(item) or paths.review_holds(item, brief)):
            raise DomainError("conflict", "Use an accepted path ready for another test")
        if self.actor != item["claimed_by"]:
            raise DomainError("forbidden", "Only the worker holding this reservation can exchange work")
        if not replay:
            if normalize_now(item["claim_until"]) <= normalize_now():
                raise DomainError("conflict", "This reservation expired")
            if not views.accepted_check(self.engine, self.workspace, item, brief):
                raise DomainError("conflict", "Propose the current check and have its terms accepted first")
            directory = Directory(self.engine, self.workspace)
            if not paths.can_work(directory, directory.names(self.actor), brief, item["delegate_id"]):
                raise DomainError("forbidden", "Check the assigned worker and independent reviewer")
            if item["project_id"]:
                project = self.get(item["project_id"])
                if project["managed_by"] or project["archived"] or project["status"] not in ("open", "waiting"):
                    raise DomainError("conflict", "Check the project before exchanging work")
        return brief

    def offer(self, id, *, origin, expected_version):
        """Render a current reservation as one portable check. Delivery is separate."""
        self._work_request(id, origin, expected_version)
        if not self._ws:
            return self.engine.offer(id, origin=origin, expected_version=expected_version)
        with self.engine.read_snapshot():
            now = normalize_now()
            context = views.context(self.engine, self.workspace, id, now=now, owner=self.actor)
            item = context["entity"]
            brief = self._assignment(item, expected_version)
            # A goal can be paused after the worker claimed the task. Existing
            # results can still be reviewed, but do not offer another check.
            linked = set(item["advances"])
            view = views.explore(self.engine, self.workspace, now=now)
            eligible = any(
                c["id"] in linked and c["frontier"] and self.get(c["goal_id"])["status"] == "open"
                for c in view["conditions"]
            )
            if not context["readiness"]["ready"] or not eligible:
                raise DomainError("conflict", "Check readiness and the unmet condition before offering work")
            return exchange.offered(item, brief, origin)

    def receive(self, id, event, *, origin, runner, expected_version):
        """Return one live reservation for independent review. The event is its retry key."""
        self._work_request(id, origin, expected_version)
        document, receipt, base = exchange.returned(event, origin=origin, runner=runner)
        if not self._ws:
            return self.engine.receive(id, exchange.encode(document), origin=origin, runner=runner,
                                       expected_version=expected_version)
        data = document["data"]
        result = {
            "signal": "inconclusive", "receipt": receipt, "ref": data["reference"],
            "evidence": f"Runner job {data['jobId']} ({data['status']}). {data['summary']}",
        }
        request = {"id": id, "event": document, "by": self.actor, "expected_version": expected_version}

        def build(current, retry):
            # A result can challenge a condition assessed while the worker was busy.
            # Verify the original assignment, without requiring a new open frontier.
            brief = self._assignment(current, expected_version, replay=bool(retry))
            if exchange.offered(current, brief, origin)["id"] != receipt["offerId"]:
                raise DomainError("conflict", "This return belongs to another reservation")
            return self._question_steps(
                current, base, self.actor, paths.review_fields(brief, result), report=result,
            )

        # A replacement task can reuse the same ID and version. Keep the
        # original reservation, actor and project checks within the write.
        with self.engine.write_snapshot():
            saved = self.engine.receipt(self.workspace, base)
            if saved is not None:
                intact = views.recorded_return(self.engine, self.workspace, id, base, saved)
            else:
                # Only the batch digest binds the complete event, including
                # ignored extension fields. Never recreate it from fragments.
                parts = [f"{base}:{i}:{action}" for i, action in enumerate(("note", "release", "update"))]
                intact = not self.engine.has_operation_traces(self.workspace, [base, *parts])
            if not intact:
                raise DomainError("conflict", "Incomplete return history. Reconcile the original receipt.")
            return self._sequence(id, base, request, build, replay=True)

    def release(self, id, *, note=None, op=None, expected_version=None, require_live=False):
        """Give back a claim, optionally recording a handoff note in the same transaction."""
        if type(require_live) is not bool:
            raise DomainError("invalid", "require_live must be a boolean")
        fields = {"owner": self.actor, **({"require_live": True} if require_live else {})}
        return self._with_note(id, "release", fields, note, op, expected_version)

    # -- shared work: ask and answer, follow up, watch

    def _me(self):
        """The name this session's writes are recorded under, or None when an
        older service cannot say which principal its credential belongs to."""
        if self._ws:
            return self.actor
        if not hasattr(self, "_service_actor"):
            found = self.engine.identity()
            self._service_actor = found["actor"] if found else None
            self._service_workspace = found.get("workspace", self.workspace) if found else self.workspace
        return self._service_actor

    def _sequence(self, id, request_id, request, build, *, replay):
        """Several ordered changes to one record, all or nothing.

        ``build`` receives the current record and any retry receipt and returns (action, fields)
        steps. The batch is recorded under ``request_id`` with the caller's own
        ``request``, so a retry returns the first result even though the steps
        were derived from a record that has since changed.
        """
        for attempt in range(4):
            # Every sequence opens with a note. Its receipt holds the record as
            # the first attempt read it, so a retry rebuilds the same steps.
            key = self._part_id(request_id, "0:note") if replay else None
            current, retry = self._read_for_write(id, key, "note")
            steps = build(current, retry)
            operations = [
                {
                    "operation_id": self._part_id(request_id, f"{index}:{action}"),
                    "action": action,
                    "payload": {"id": id, **fields},
                    "expected_version": current["version"] + index,
                }
                for index, (action, fields) in enumerate(steps)
            ]
            result = self.engine.batch(
                *self._ws, operations, atomic=True, request_id=request_id, request=request,
                **self._who,
            )
            if result["committed"]:
                return result["results"][-1]["result"]
            error = next(r["error"] for r in result["results"] if r["error"]["code"] != "aborted")
            changed = self.engine.get(*self._ws, id)["version"] != current["version"]
            if retry or error["code"] != "conflict" or attempt == 3 or not changed:
                raise DomainError(error["code"], error["message"], error["details"])

    def path(
        self, condition, title, *, test, stop, reviewer, delegate=None,
        project=None, minutes=None, source=None, id=None, op=None, condition_version=None,
        source_version=None,
    ):
        """Propose one testable way forward. Copy prerequisites and scope at proposal time."""
        paths.text(condition, "Condition ID", 128)
        title = paths.text(title, "Title", 2000)
        for field, name in ((id, "Task ID"), (project, "Project ID")):
            if field is not None:
                paths.text(field, name, 128)
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 525_600):
            raise DomainError("invalid", "Minutes must be a whole number from 1 to 525,600")
        brief = paths.terms(test, stop, reviewer)
        self._check_expected_version(condition_version)
        self._check_expected_version(source_version)
        if source_version is not None and source is None:
            raise DomainError("invalid", "Name the source of this version")
        if delegate is not None:
            delegate = paths.identity(delegate, "Delegate")
        if source is not None and not all(s.strip() for s in SourceRef.parse_ref(source).model_dump().values()):
            raise DomainError("invalid", "Source needs a nonblank system, kind and ID")
        # The guard is included in the request digest. The original spellings
        # are separate from the resolved directory IDs stored on the task.
        guard = {
            "id": condition, "version": condition_version, "source_version": source_version,
            "reviewer": brief["reviewer"], "delegate": delegate,
        }
        retry = self._retry_context(op, "create", id)
        if retry:
            # Reuse resolved identities even if an alias now names somebody else.
            basis = retry["result"]
            original = paths.path_brief(basis)
            if not original:
                raise DomainError("conflict", "Operation ID belongs to a different request")
            brief["reviewer"] = original["reviewer"]
            delegate = basis["delegate_id"]
        else:
            basis = self.get(condition)
            if basis["kind"] != "condition" or basis["archived"] or basis["status"] != "open":
                raise DomainError("invalid", "Propose a path for a live, open condition")
            goal = self.get(basis["goal_id"])
            if goal["archived"] or goal["status"] != "open":
                raise DomainError("invalid", "Propose a path for an open goal")
            if project is not None:
                team = self.get(project)
                if (team["kind"] != "project" or team["archived"] or team["managed_by"]
                        or team["status"] not in views.LIVE_WORK):
                    raise DomainError("invalid", "Choose an active project managed here")
            reviewer_id, names, actor = self._actor_names(brief["reviewer"])
            if actor and actor["archived"]:
                raise DomainError("invalid", "Choose a current reviewer")
            brief["reviewer"] = reviewer_id
            if delegate is not None:
                delegate = self._person(delegate)
                target = self.get(delegate)
                if target["archived"] or target["kind"] not in ("person", "actor"):
                    raise DomainError("invalid", "Choose a current delegate with an inbox")
                if delegate in names:
                    raise DomainError("invalid", "Choose a reviewer other than the delegate")
        return self.propose(
            title, advances=[condition], after=basis["depends_on"], scope=basis["scope"],
            move="agent", delegate=delegate, project=project, minutes=minutes,
            metadata={paths.PATH: brief}, source=source, id=id, op=op, condition_guard=guard,
        )

    def report(self, id, signal, *, evidence, ref, expected_version, op=None):
        """Record a signal and ask for an independent review in one versioned write."""
        paths.text(id, "Task ID", 128)
        self._check_expected_version(expected_version)
        if expected_version is None:
            raise DomainError("invalid", "Use the displayed path version")
        result = paths.observation(signal, evidence, ref)
        base, me = self._op_id(op), self._me()
        if not me or not paths.identity(me, "Reporter"):
            raise DomainError("forbidden", "A path report needs a known principal")
        # Two actors can both start before either first receipt is visible.
        request = {"id": id, "report": result, "by": me, "expected_version": expected_version}

        def build(current, retry):
            # Check on every attempt, including retries built from the original receipt.
            if current["version"] != expected_version:
                raise DomainError("conflict", "The path changed. Read it before reporting.")
            brief = paths.path_brief(current)
            if not brief or not current["advances"]:
                raise DomainError("invalid", "Choose a path linked to a condition")
            if not retry:
                reviewer, names, person = self._actor_names(brief["reviewer"])
                if person and person["archived"]:
                    raise DomainError("invalid", "Choose a current reviewer")
                if me in names or self._actor_names(me)[0] == reviewer:
                    raise DomainError("forbidden", "A reviewer cannot report their own result")
            return self._question_steps(
                current, base, me, paths.review_fields(brief, result), report=result,
            )

        return self._sequence(id, base, request, build, replay=op is not None)

    def _question_steps(self, current, base, me, fields, *, report=None):
        """One handoff protocol for ordinary questions and path reviews."""
        if current["kind"] != "task" or current["archived"] or current["status"] != "open":
            raise DomainError("conflict", "Ask about an open task. Reopen or unarchive it first.")
        if coordination.open_question(current):
            raise DomainError(
                "conflict", "This task already has an unanswered question",
                ["Read it with show ID. One question at a time keeps the answer unambiguous."],
            )
        holder = current["claimed_by"]
        if report is not None:
            # Let the Store check the holder and expiry in the same transaction.
            # A fast client clock must not skip a still-live lease.
            release = holder is not None
        else:
            release = holder is not None and normalize_now(current["claim_until"]) > self.now()
            if release and me is not None and holder != me:
                raise DomainError("conflict", "Task is claimed by another owner")
        record = {
            "id": uuid.uuid5(uuid.NAMESPACE_URL, "daymark:question:" + base).hex[:12],
            "by": me or self.actor, "resume": {"next_move": current["next_move"]},
            **fields,
        }
        metadata = {**current["metadata"], coordination.QUESTION: record}
        if report is not None:
            metadata[paths.PATH] = {
                **{k: v for k, v in metadata[paths.PATH].items() if k != "resumed_review"},
                "report": {**report, "by": me, "question_id": record["id"]},
                "report_note": len(current["notes"]) + 1,
            }
        steps = [("note", {"text": paths.review_note(record, report), "author": self.actor})]
        if release:
            live = {"require_live": True} if report and "receipt" in report else {}
            steps.append(("release", {"owner": self.actor, **live}))
        steps.append(("update", {"next_move": "answer", "metadata": metadata}))
        return steps

    def ask(
        self,
        id,
        question,
        *,
        to,
        options=(),
        recommend=None,
        kind=None,
        intent=None,
        end_state=None,
        grant_scope=None,
        op=None,
    ):
        """Put a question to a person or another actor and hand the task to them.

        The question joins the notes, the task becomes theirs to answer
        (``next_move`` answer) and the asker's claim is given back, so the task
        shows in the decision queue instead of hiding behind a lease. When
        ``grant_scope`` matches an active standing grant, the ask is auto-approved
        with an audit note instead of blocking.
        """
        text, to, options = coordination.clean_question(
            question,
            to,
            options,
            recommend,
            response_kind=kind,
            intent=intent,
            end_state=end_state,
            grant_scope=grant_scope,
        )
        # Absorb registered actor aliases (e.g. coordination-lead -> coordination) while
        # keeping free-text names working when no directory entry exists.
        requested_to = to
        canonical_to, _names, actor_entity = self._actor_names(to)
        if actor_entity and actor_entity["kind"] == "actor":
            to = canonical_to
        base, me = self._op_id(op), self._me()
        asker = me or self.actor
        request = {
            "ask": text, "to": to, "options": options, "recommend": recommend, "id": id,
            **({"kind": kind} if kind else {}),
            **({"intent": intent} if intent else {}),
            **({"end_state": end_state} if end_state else {}),
            **({"grant_scope": grant_scope} if grant_scope else {}),
        }

        def build(current, retry):
            return self._question_steps(current, base, me, {
                "text": text, "to": to, "options": options, "recommend": recommend,
                **({"response_kind": kind} if kind else {}),
                **({"intent": intent.strip()} if intent else {}),
                **({"end_state": end_state.strip()} if end_state else {}),
                **({"grant_scope": grant_scope.strip()} if grant_scope else {}),
            })

        def route():
            # A restored question can have an entity receipt without a
            # local grant decision. Keep its original request and route.
            if op is not None and grant_scope:
                prior = self.engine.receipt(*self._ws, base)
                if prior and prior.get("committed"):
                    return self._sequence(id, base, request, build, replay=True)
            if grant_scope and hasattr(self.engine, "matching_grant"):
                grant = self.engine.matching_grant(
                    *self._ws, scope=grant_scope, grantee=asker, response_kind=kind, now=self.now()
                )
                if grant:
                    updated = self.note(
                        id,
                        f"Auto-approved under standing grant {grant['id']} (scope={grant['scope']}, granted_by={grant['granted_by']}): {text}",
                        op=base,
                    )
                    return {**updated, "auto_approved_by": grant["id"]}
            return self._sequence(id, base, request, build, replay=op is not None)

        if self._ws and grant_scope:
            # Only local grants can be committed with the decision. An exact
            # retry recovers the original answer, never today's authority.
            if op is not None:
                return self.engine._grant_operation(
                    self.workspace, "grant-ask:", base, {**request, "actor": asker, "to": requested_to}, route,
                )
            with self.engine.write_snapshot():
                return route()
        return route()

    @staticmethod
    def _is_person_actor(entity) -> bool:
        return isinstance(entity, dict) and (
            entity.get("kind") == "person"
            or (entity.get("kind") == "actor" and entity.get("actor_type") == "person")
        )

    def _entity_or_none(self, entity_id):
        if not entity_id:
            return None
        try:
            return self.engine.get(*self._ws, entity_id)
        except Exception as exc:
            if self._missing(exc):
                return None
            raise

    def answer(
        self,
        id,
        text=None,
        *,
        choice=None,
        heard_from=None,
        to=None,
        question_key=None,
        make_standing=False,
        grant_scope=None,
        grant_rationale=None,
        op=None,
        expected_version=None,
    ):
        """Answer the open question on a task and hand it back to the asker (or ``to``).

        By default, an ordinary answer returns ``whose_move`` (and assignment when
        unassigned or held by a person/responder) to the asker so answered tasks
        do not strand on the responder. Pass ``to`` to hand off to another actor.

        The actor who asked may only relay an answer it was given elsewhere,
        naming who gave it (``heard_from``). The record then says it was relayed.
        With ``make_standing=True`` the local Store commits one revocable grant
        with the answer. Replaying returns that receipt, even after revocation.
        Path reports require a keyed reply from the reviewer and never grant
        authority. Only an explicit Continue choice returns the path to work.
        """
        if type(make_standing) is not bool:
            raise DomainError("invalid", "make_standing must be a boolean")
        if make_standing and (not self._ws or not hasattr(self.engine, "answer_with_grant")):
            raise DomainError("invalid", "Standing grants require a local Daymark store")
        if heard_from is not None and (not isinstance(heard_from, str) or not 1 <= len(heard_from.strip()) <= 200):
            raise DomainError("invalid", "Name who gave the answer, in 1 to 200 characters")
        if to is not None and (not isinstance(to, str) or not 1 <= len(to.strip()) <= 200):
            raise DomainError("invalid", "Name who should receive the task, in 1 to 200 characters")
        self._check_expected_version(expected_version)
        request = {"answer": text, "choice": choice, "id": id, "heard_from": heard_from}
        if expected_version is not None:
            request["expected_version"] = expected_version
        if question_key is not None:
            if not isinstance(question_key, str) or not question_key:
                raise DomainError("invalid", "Use the question key from the inbox")
            request["question_key"] = question_key
        if to is not None:
            request["to"] = to
        base, me = self._op_id(op), self._me()
        grant_fields = {}
        if make_standing:
            # Leave ordinary and legacy answer receipt digests unchanged.
            request["standing_grant"] = {"actor": me, "scope": grant_scope, "rationale": grant_rationale}

        def build(current, retry):
            if expected_version is not None and expected_version != current["version"]:
                raise DomainError("conflict", "The task changed. Read the current question before answering.")
            question = coordination.open_question(current)
            if not question:
                raise DomainError("conflict", "This task has no unanswered question")
            if (question_key is not None and not retry
                    and question_key != coordination.inbox_question_key(current["workspace"], id, question)):
                raise DomainError("conflict", "The open question changed. Read the current question before answering.")
            review = question.get("path_report") is True
            if review:
                request["review_by"] = me
                if not paths.reviewable(current):
                    raise DomainError("conflict", "The report no longer matches this review")
                brief = paths.path_brief(current)
                report = brief["report"]
                if question_key is None:
                    raise DomainError("invalid", "Use the review question key from the inbox")
                if heard_from or make_standing or grant_scope is not None or grant_rationale is not None or to is not None:
                    raise DomainError("forbidden", "Path reviews cannot be relayed, reassigned, or grant authority")
                if not retry:
                    paths.require_reviewer(Directory(self.engine, *self._ws), brief, me)
            if me is not None and question.get("by") == me and not heard_from:
                raise DomainError(
                    "forbidden", "The actor who asked cannot answer its own question",
                    [
                        "Leave it for whoever it was addressed to.",
                        "If they answered somewhere else, relay it and name them: answer ID --heard-from WHO.",
                    ],
                )
            said, picked = coordination.resolve_answer(question, text, choice)
            source = heard_from.strip() if heard_from else me or self.actor
            if make_standing:
                scope = question.get("grant_scope") if grant_scope is None else grant_scope
                grantee = question.get("by")
                if not isinstance(scope, str) or not scope.strip() or len(scope) > 200:
                    raise DomainError("invalid", "Making a standing grant requires a grant_scope of 1 to 200 characters")
                if not isinstance(grantee, str) or grantee != grantee.strip() or grantee in ("", "*"):
                    raise DomainError("invalid", "A standing grant needs a named asker")
                if grant_rationale is not None and (
                    not isinstance(grant_rationale, str) or len(grant_rationale) > 1000
                ):
                    raise DomainError("invalid", "Grant rationale must be at most 1,000 characters")
                if retry and self.engine.receipt(*self._ws, base) is None:
                    raise DomainError("conflict", "An incomplete answer receipt cannot issue a grant")
                grant_fields.update(
                    scope=scope, grantee=grantee, response_kind=question.get("response_kind"),
                    granted_by=source, rationale=grant_rationale or f"Standing grant from answer on {id}",
                    now=self.now(), actor=me,
                )
            given = {"text": said, "choice": picked, "by": source}
            if heard_from:
                given["relayed_by"] = me or self.actor
            note = coordination.answer_note(source, said, question, picked)
            if heard_from:
                note += f" (relayed by {me or self.actor})"
            metadata = {**current["metadata"], coordination.QUESTION: {**question, "answer": given}}
            resume_move = (question.get("resume") or {}).get("next_move")
            changes = {
                "next_move": resume_move,
                "metadata": metadata,
            }
            if review:
                path = metadata[paths.PATH]
                metadata[paths.PATH] = {**path, "report": {**path["report"], "answer": given}}
                changes["review_key"] = question_key
                if picked != 1:  # Change course, Stop and free text require a new decision.
                    changes.update(status="waiting", waiting_on=report["by"])
            elif to is not None:
                target_id = self._person(to.strip())
                target_entity = self._entity_or_none(target_id)
                if self._is_person_actor(target_entity):
                    changes["next_move"] = "person"
                    changes["assignee_id"] = target_id
                else:
                    changes["next_move"] = "agent"
                    changes["assignee_id"] = target_id
                    if current.get("delegate_id") not in (None, target_id):
                        changes["delegate_id"] = None
            else:
                asker = question.get("by")
                asker_id, _asker_names, asker_entity = (
                    self._actor_names(asker) if isinstance(asker, str) and asker.strip() else (None, set(), None)
                )
                _resp_id, responder_names, _resp_entity = (
                    self._actor_names(source) if isinstance(source, str) and source.strip() else (None, set(), None)
                )
                cur_assignee = current.get("assignee_id")
                cur_delegate = current.get("delegate_id")
                assignee_entity = self._entity_or_none(cur_assignee)
                delegate_entity = self._entity_or_none(cur_delegate)
                assignee_reassignable = (
                    cur_assignee is None
                    or self._is_person_actor(assignee_entity)
                    or cur_assignee in responder_names
                )
                delegate_is_person_or_responder = (
                    cur_delegate is not None
                    and (self._is_person_actor(delegate_entity) or cur_delegate in responder_names)
                )
                if asker_entity is not None:
                    if self._is_person_actor(asker_entity):
                        changes["next_move"] = "person"
                        if assignee_reassignable:
                            changes["assignee_id"] = asker_id
                    else:
                        changes["next_move"] = "agent"
                        if assignee_reassignable:
                            changes["assignee_id"] = asker_id
                        if delegate_is_person_or_responder:
                            changes["delegate_id"] = None
                elif resume_move == "person":
                    changes["next_move"] = "agent"
                    if cur_assignee is not None and (
                        self._is_person_actor(assignee_entity) or cur_assignee in responder_names
                    ):
                        changes["assignee_id"] = None
                    if delegate_is_person_or_responder:
                        changes["delegate_id"] = None
            return [
                ("note", {"text": note, "author": self.actor}),
                ("update", changes),
            ]

        def submit():
            result = self._sequence(id, base, request, build, replay=op is not None)
            return result, grant_fields

        if make_standing:
            return self.engine.answer_with_grant(*self._ws, base, request, submit)
        return submit()[0]

    def grant_add(self, scope, *, grantee="*", kind=None, rationale=None, expires_at=None, id=None, op=None):
        """Create a visible standing grant. Replay never reactivates revoked authority."""
        if not self._ws:
            raise DomainError("invalid", "Standing grants require a local Daymark store")
        fields = {
            "scope": scope, "grantee": grantee, "response_kind": kind,
            "granted_by": self.actor, "rationale": rationale, "id": id, "actor": self.actor,
        }
        if expires_at is None:
            return self.engine.create_grant(self.workspace, **fields, now=self.now(), op=self._op_id(op))

        def issue():
            parsed = parse_when(expires_at, self.timezone, self._now)
            exp = parsed.get("at") or f"{parsed['date']}T23:59:59+00:00"
            return self.engine.create_grant(self.workspace, **fields, expires_at=exp, now=self.now())

        # Resolve "tomorrow" only after receipt lookup, including retries
        # across a change of date or a daylight-saving transition.
        request = {**fields, "expression": expires_at, "timezone": self.timezone}
        return self.engine._grant_operation(self.workspace, "grant-add-date:", self._op_id(op), request, issue)

    def grant_revoke(self, grant_id, *, op=None):
        """Revoke a standing grant while retaining its audit record."""
        if not self._ws:
            raise DomainError("invalid", "Standing grants require a local Daymark store")
        return self.engine.revoke_grant(
            self.workspace, grant_id, revoked_by=self.actor, now=self.now(), op=self._op_id(op)
        )

    def grants(self, *, include_revoked=False):
        """List standing grants in this workspace."""
        if not self._ws:
            raise DomainError("invalid", "Standing grants require a local Daymark store")
        return self.engine.list_grants(*self._ws, include_revoked=include_revoked, now=self.now())

    def propose_only(self):
        """List actors restricted to creating proposed tasks in this workspace."""
        return self.engine.propose_only_actors(*self._ws)

    def set_propose_only(self, actors):
        """Restrict named actors to proposing tasks rather than creating open tasks directly."""
        return self.engine.set_propose_only(*self._ws, list(actors))

    def overlay_set(self, task_id, *, plan=None, focus=None, note=None):
        """Set this actor's private planning overlay over a shared task (C14)."""
        parsed_plan = parse_when(plan, self.timezone, self._now) if isinstance(plan, str) and plan else plan
        return self.engine.set_overlay(
            *self._ws, self._me() or self.actor, task_id,
            planned=parsed_plan, focus=focus, note=note, now=self.now(),
        )

    def overlay_clear(self, task_id):
        """Clear this actor's private planning overlay on a task."""
        return self.engine.clear_overlay(*self._ws, self._me() or self.actor, task_id)

    def overlays(self, actor=None):
        """Read private planning overlays for this actor (or named actor) in this workspace."""
        return self.engine.overlays(*self._ws, actor or self._me() or self.actor)

    def project_share(self, project_id, actor, role="editor"):
        """Grant a project role (owner, editor, viewer) to an actor (C01)."""
        return self.engine.set_project_member(*self._ws, project_id, actor, role)

    def project_unshare(self, project_id, actor):
        """Remove an actor's explicit role from a project."""
        return self.engine.set_project_member(*self._ws, project_id, actor, None)

    def project_members(self, project_id):
        """Read a project's explicit member role map."""
        return self.engine.project_members(*self._ws, project_id)

    def project_access(self, project_id, actor=None, action="read"):
        """Check whether an actor can read, write, or admin a project."""
        return self.engine.project_access(*self._ws, project_id, actor or self._me() or self.actor, action)

    def sync_pull(self, *, since=0):
        """Export an incremental multi-machine sync bundle (C10)."""
        return self.engine.sync_pull(*self._ws, since=since)

    def sync_push(self, bundle):
        """Apply an incremental multi-machine sync bundle with explicit conflict reporting (C10)."""
        return self.engine.sync_push(*self._ws, bundle)

    def prepare(self, anchor_id, steps, *, op=None, expected_version=None):
        """Propose preparation steps in one batch against a dated anchor's version.

        Each step is either ``"Title:Nd"`` (e.g. ``"Book van:21d"``) or a dict with
        ``title``, ``lead_days`` (non-negative int), and optional ``minutes``, ``assignee``.
        """
        from datetime import date

        self._check_expected_version(expected_version)
        base = self._op_id(op)
        paths.text(anchor_id, "Anchor ID", 128)
        if not isinstance(steps, (list, tuple)) or not 1 <= len(steps) <= 100:
            raise DomainError("invalid", "Provide 1 to 100 preparation steps")
        request = {
            "prepare": anchor_id, "steps": steps, "actor": self._me(),
            "expected_version": expected_version, "timezone": self.timezone,
        }
        keys = [self._part_id(base, index) for index in range(1, len(steps) + 1)]
        # An old prepare has only numbered create receipts. Never add a missing
        # child, drop a suffix, or infer its original anchor from today's state.
        prior = self._retry_context(keys[0], "create") if op is not None else None
        if prior is None:
            anchor = self.engine.get(*self._ws, anchor_id)
            if op is not None:
                prior = self._retry_context(keys[0], "create")
        legacy = prior is not None and self.engine.receipt(*self._ws, base) is None
        if legacy and expected_version is not None:
            raise DomainError("conflict", "An older preparation has no version precondition")
        if op is not None and (prior is None or legacy):
            tail = self.engine.receipt(*self._ws, self._part_id(base, len(keys) + 1))
            if tail and any(
                ref["system"] == "daymark" and ref["kind"] == "prepare"
                for ref in tail.get("source_refs", ())
            ):
                raise DomainError("conflict", "The recorded preparation has more steps")
        if prior is None:
            if expected_version is not None and expected_version != anchor["version"]:
                raise DomainError("conflict", "The preparation anchor changed")
            temporal = anchor.get("deadline") or anchor.get("planned") or anchor.get("latest_target")
            if not temporal:
                raise DomainError("invalid", "Anchor needs a deadline, planned date, or target date")
            anchor_date = date.fromisoformat(temporal.get("date") or temporal["at"][:10])

        operations = []
        for idx, (key, raw) in enumerate(zip(keys, steps), start=1):
            if isinstance(raw, str):
                title, sep, lead = raw.rpartition(":")
                if not sep or not title.strip() or not lead.strip().lower().endswith("d"):
                    raise DomainError("invalid", 'Step format is "Title:Nd", such as "Book van:21d"')
                try:
                    lead_days = int(lead.strip()[:-1])
                except ValueError:
                    raise DomainError("invalid", "Lead days must be a whole number followed by d") from None
                extra = {}
            elif isinstance(raw, dict):
                title = raw.get("title")
                lead_days = raw.get("lead_days")
                extra = {k: v for k, v in raw.items() if k in {"minutes", "assignee", "delegate", "scope", "priority"}}
            else:
                raise DomainError("invalid", "Each step must be 'Title:Nd' or a dict")
            if not isinstance(title, str) or not title.strip() or type(lead_days) is not int or not 0 <= lead_days <= 3650:
                raise DomainError("invalid", "Each step needs a title and lead_days between 0 and 3650")
            for name in ("assignee", "delegate"):
                if extra.get(name) is not None:
                    paths.identity(extra[name], name)
            prefix = f"Preparation ({lead_days}d before {anchor_id}: "
            if prior:
                retry = prior if idx == 1 else self._retry_context(key, "create")
                if not retry or not (retry["result"].get("description") or "").startswith(prefix):
                    raise DomainError("conflict", "The recorded preparation steps differ")
                saved = retry["result"]
                fields = {
                    "project": saved["project_id"], "milestone": saved["milestone_id"],
                    "plan": saved["planned"], "description": saved["description"],
                    # The batch digest verifies the original input, even if a
                    # directory alias has changed. Older children need each digest.
                    **(self._resolve(extra, retry=retry) if legacy else {}),
                }
                entity_id = saved["id"]
            else:
                try:
                    planned = (anchor_date - timedelta(days=lead_days)).isoformat()
                except OverflowError:
                    raise DomainError("invalid", "Preparation date is out of range") from None
                fields = {
                    "project": anchor.get("project_id"),
                    "milestone": anchor_id if anchor.get("milestone") else anchor.get("milestone_id"),
                    "plan": planned, "description": f"{prefix}{anchor['title']})",
                    "anchor_guard": {"id": anchor_id, "version": anchor["version"]},
                    **self._resolve(extra),
                }
                entity_id = self._new_id()
            source = SourceRef.parse_ref(f"daymark:prepare:{anchor_id}:{idx}")
            operations.append({
                "operation_id": key, "action": "create", "expected_version": 0,
                "payload": {
                    "id": entity_id, "kind": "task", "title": title.strip(), "status": "proposed",
                    "source_refs": [source.model_dump()], **self._fields(fields),
                },
            })
        result = self.engine.batch(
            *self._ws, operations, atomic=True, request_id=None if legacy else base,
            request=request, **self._who,
        )
        if not result["committed"]:
            error = next(r["error"] for r in result["results"] if r["error"]["code"] != "aborted")
            raise DomainError(error["code"], error["message"], error["details"])
        return [item["result"] for item in result["results"]]

    def followup(self, id, text, *, after, for_=None, op=None):
        """Leave a task for an agent to pick up after an interval, about ``id``.

        It is an ordinary task that becomes ready when the interval has passed,
        so a later session finds it in ``ready`` whether or not this one is
        still running.
        """
        delay = coordination.interval(after)
        if for_ is not None and (not isinstance(for_, str) or not 1 <= len(for_.strip()) <= 200):
            raise DomainError("invalid", "Name who the follow-up is for, in 1 to 200 characters")
        me = self._me() or self.actor
        subject = self.engine.get(*self._ws, id)
        retry = self._retry_context(op, "create")
        start = (retry["result"]["earliest_start"] or {}).get("at") if retry else None
        if not start:
            start = (self.now() + delay).astimezone(UTC).isoformat(timespec="seconds")
        return self.add(
            text, start=start, move="agent", op=op,
            description=f"Follow-up on {subject['id']}: {subject['title']}",
            metadata={coordination.FOLLOWUP: {
                "of": subject["id"], "by": me, "for": for_.strip() if for_ else me, "after": after.strip().lower(),
            }},
        )

    def _addressed(self, name):
        found = getattr(self.engine, "addressed", None)
        if found:
            return found(*self._ws, name)
        from .store import _names  # An HTTP service lists tasks; filter the same way.

        return [x for x in self.engine.list(*self._ws, "task") if x["status"] in {"open", "waiting"} and _names(x, name)]

    def _scan(self, after):
        """Events after a cursor, at most ``SCAN_LIMIT``. Returns (events, cursor, head, more)."""
        events, cursor = [], after
        while len(events) < coordination.SCAN_LIMIT:
            page = self.activity(after=cursor, limit=100)
            events.extend(page["events"])
            cursor, head = page["cursor"], page["head"]
            if cursor >= head or not page["events"]:
                return events, cursor, head, False
        return events, cursor, head, cursor < head

    def _inbox_to_do(self, name, now, questions, *, actor_entity=None, followups=()):
        assignee = actor_entity["id"] if actor_entity else self._person(name, inbox=True)
        if assignee is None:
            return []

        tasks = {task["id"]: task for task in self.engine.list(*self._ws, kind="task")}

        def lookup(id):
            if id in tasks:
                return tasks[id]
            try:
                return self.engine.get(*self._ws, id)
            except Exception as exc:
                if not self._missing(exc):
                    raise
                return None

        leads = {}
        doer = bool(actor_entity) and actor_entity.get("actor_type") == "agent"

        def for_person(task):
            if task["assignee_id"] is not None:
                return task["assignee_id"] == assignee
            project_id = task["project_id"]
            if project_id is None:
                return False
            if project_id not in leads:
                project = lookup(project_id)
                leads[project_id] = project["assignee_id"] if project else None
            return leads[project_id] == assignee

        def for_actor_todo(task):
            if task["id"] in questions:
                return False
            if task["next_move"] == "person" and for_person(task):
                return True
            if task["next_move"] == "answer" and not coordination.open_question(task):
                if for_person(task):
                    return True
                # Rev-projected answer commitments live in workspace "rev" with metadata.rev
                if self.workspace == "rev" and (task.get("metadata") or {}).get("rev"):
                    return True
            if task["next_move"] not in (None, "agent"):
                return False
            if task.get("delegate_id") is not None:
                return task["delegate_id"] == assignee
            # A35: with no delegate, an agent that is the assignee is also the doer.
            return (doer and task["assignee_id"] == assignee and task["id"] not in followups
                    and not coordination.open_question(task))

        candidates = (task for task in tasks.values() if for_actor_todo(task))
        return views.inbox_ready(candidates, tasks.values(), lookup, now, name)

    def inbox(self, name=None, *, after=None):
        """What needs one actor now. Coordination messages match their exact name or
        any alias of their registered actor record.

        Standing items need no cursor: questions put to ``name``, answers to
        questions ``name`` asked that nobody has acted on, and follow-ups for
        ``name`` that are ready, plus ready person-move tasks assigned to them
        or inherited from projects they lead, tasks delegated to them, and, for
        an agent, tasks assigned to it that have no delegate (A35).
        Mentions of ``@name`` in notes are read from the event log after ``after``;
        without it they are not scanned and the returned cursor is the newest event,
        to save for the next read.
        """
        principal = self._me()
        workspace = getattr(self, "_service_workspace", self.workspace)
        name = name or principal or self.actor
        canonical, names, actor_entity = self._actor_names(name)
        now = self.now()
        to_answer, answered, followups = [], [], []
        directory = Directory(self.engine, *self._ws)
        for item in self._addressed(names if len(names) > 1 else name):
            meta = item.get("metadata") or {}
            question, follow = meta.get(coordination.QUESTION) or {}, meta.get(coordination.FOLLOWUP) or {}
            if (coordination.open_question(item) and question.get("to") in names
                    and (question.get("path_report") is not True or (
                        paths.reviewable(item) and paths.independent(directory, paths.path_brief(item))
                    ))):
                to_answer.append(item)
            elif any(coordination.answered_waiting(item, alias) for alias in names):
                answered.append(item)
            if (follow.get("for") or follow.get("by")) in names and item["status"] == "open" and not item["claimed_by"] \
                    and start_has_arrived(item["earliest_start"], now):
                followups.append(item)
        mentioned, more = [], False
        if after is None:
            cursor = self.activity(limit=1)["head"]
        else:
            events, cursor, _head, more = self._scan(after)
            mentioned = [e for e in events if e.get("note") and e.get("actor") not in names
                         and any(coordination.mentions(e["note"]["text"], alias) for alias in names)]

        def lean(items):
            return [{k: x[k] for k in ("id", "title", "status", "version")} for x in items]

        def asked(item):
            return item["metadata"][coordination.QUESTION]

        # A key names one thing to act on and stays the same while it waits, so a
        # consumer that records handled keys delivers each item once, even after
        # the task's version moves on.
        result = {
            "for": canonical if actor_entity and actor_entity["kind"] == "actor" else name,
            "to_answer": [{**{k: x[k] for k in ("id", "title", "version")},
                           "key": coordination.inbox_question_key(workspace, x["id"], asked(x)),
                           "question": asked(x)["text"], "options": asked(x).get("options", []),
                           "from": asked(x).get("by"),
                           **({"response_kind": asked(x)["response_kind"]} if asked(x).get("response_kind") else {}),
                           **({"intent": asked(x)["intent"]} if asked(x).get("intent") else {}),
                           **({"end_state": asked(x)["end_state"]} if asked(x).get("end_state") else {}),
                           **({"grant_scope": asked(x)["grant_scope"]} if asked(x).get("grant_scope") else {})}
                          for x in to_answer],
            "to_do": [{**task, "key": f"t:{workspace}:{task['id']}"}
                      for task in lean(self._inbox_to_do(name, now, {x["id"] for x in to_answer}, actor_entity=actor_entity,
                                                         followups={x["id"] for x in followups}))],
            "answered": [{**{k: x[k] for k in ("id", "title", "version")},
                          "key": f"a:{workspace}:{x['id']}:{asked(x).get('id', '')}",
                          "question": asked(x)["text"], "answer": asked(x)["answer"]} for x in answered],
            "followups": [{**f, "key": f"f:{workspace}:{f['id']}"} for f in lean(followups)],
            "mentions": [{"seq": e["seq"], "id": e["id"], "title": e["title"], "by": e["actor"],
                          "key": f"m:{workspace}:{e['seq']}",
                          "text": coordination.preview(e["note"]["text"])} for e in mentioned],
            "cursor": cursor,
            "more": more,
        }
        result["waking"] = sum(len(result[k]) for k in coordination.INBOX_SECTIONS)
        return result

    def seen(self, reader=None):
        """The cursor ``reader`` last marked as seen here; 0 if never."""
        if not self._ws:
            raise DomainError("invalid", "Seen marks need local database access")
        return self.engine.seen_mark(self.workspace, reader or self._me() or self.actor)

    def mark_seen(self, reader=None, *, through=None):
        """Move a reader's mark to ``through`` (default: the newest event). It only moves forward."""
        if not self._ws:
            raise DomainError("invalid", "Seen marks need local database access")
        reader = reader or self.actor
        through = self.activity(limit=1)["head"] if through is None else cursor_number(through)
        return self.engine.mark_seen(self.workspace, reader, through)

    def unified_inbox(self, name=None, *, workspaces=None, push_mode="velocity"):
        """Aggregate inbox items across workspaces with explicit reasons and push classification.

        ``push_mode="velocity"`` (default) marks every waking item for immediate push
        to maximize throughput; ``push_mode="selective"`` pushes only credential asks,
        P1 items, and asks, batching the rest into a digest.
        """
        if push_mode not in {"velocity", "selective"}:
            raise DomainError("invalid", "push_mode must be velocity or selective")
        if workspaces is None:
            if not hasattr(self.engine, "workspaces"):
                ws_list = [self.workspace]
            else:
                ws_list = [w["workspace"] for w in self.engine.workspaces()]
        else:
            ws_list = list(workspaces)
        target = name or self._me() or self.actor
        items = []
        per_workspace = {}
        for ws in ws_list:
            view = Tasks(self.engine, ws, actor=self.actor, timezone=self.timezone, now=self._now).inbox(target)
            per_workspace[ws] = {"waking": view["waking"], "cursor": view["cursor"]}
            for section, reason in (
                ("to_answer", "asked"),
                ("to_do", "assigned"),
                ("answered", "answered"),
                ("followups", "followup"),
                ("mentions", "mentioned"),
            ):
                for entry in view[section]:
                    if push_mode == "velocity":
                        delivery = "push"
                    else:
                        urgent = (
                            entry.get("response_kind") == "credential"
                            or entry.get("priority") == 1
                            or reason == "asked"
                        )
                        delivery = "push" if urgent else "digest"
                    items.append({
                        **entry,
                        "workspace": ws,
                        "section": section,
                        "reason": reason,
                        "delivery": delivery,
                    })
        return {
            "for": target,
            "push_mode": push_mode,
            "workspaces": ws_list,
            "items": items,
            "push_count": sum(1 for i in items if i["delivery"] == "push"),
            "digest_count": sum(1 for i in items if i["delivery"] == "digest"),
            "per_workspace": per_workspace,
        }

    def digest(self, reader=None):
        """What a person should know, without marking anything seen.

        Questions waiting on them, conditions to reassess, and changes by
        others since their mark, one capped line per task.
        """
        reader = reader or self.actor
        mark = self.seen(reader) if self._ws else 0
        events, cursor, head, more = self._scan(mark)
        changes, held = coordination.summarise(events, reader)
        asked = self.inbox(reader)
        explored = self.explore()
        return {
            "for": reader,
            "since": mark,
            "through": cursor,
            "head": head,
            "more": more,
            "to_answer": asked["to_answer"],
            "to_do": asked["to_do"],
            "answered": asked["answered"],
            "to_reassess": explored.get("to_reassess", []),
            "changes": changes,
            "changes_not_shown": held,
            "unseen": sum(1 for e in events if e.get("actor") != reader),
        }

    def watch(self, ids=(), *, after=None, by=None, include_own=False, timeout=1800.0,
              poll=1.0, sleep=time.sleep, clock=time.monotonic):
        """Block until the next matching change after a cursor, or until the timeout.

        Starts at the newest event unless ``after`` is given. The returned
        cursor is the last event examined, matched or not, so passing it back
        never rescans and never skips. A timeout is not an answer.
        """
        if type(timeout) not in (int, float) or not 0 <= timeout <= 86400:
            raise DomainError("invalid", "Watch for at most 24 hours (86400 seconds)")
        if type(poll) not in (int, float) or not 0.05 <= poll <= 300:
            raise DomainError("invalid", "Poll interval must be between 0.05 and 300 seconds")
        ids, me = set(ids), self._me() or self.actor
        cursor = self.activity(limit=1)["head"] if after is None else after
        deadline = clock() + timeout
        while True:
            page = self.activity(after=cursor, limit=100)
            for event in page["events"]:
                if coordination.matches(event, ids=ids, actor=me, by=by, include_own=include_own):
                    return {"status": "event", "event": event, "cursor": event["seq"], "head": page["head"]}
            cursor = page["cursor"]
            if cursor < page["head"]:
                continue
            remaining = deadline - clock()
            if remaining <= 0:
                return {"status": "timeout", "cursor": cursor, "head": page["head"]}
            sleep(min(poll, remaining))

    @staticmethod
    def _check_wait_state(current, retry):
        # A legacy operation may have restarted closed work. Its committed
        # receipt still replays, without applying that transition again.
        if retry:
            return
        if current["archived"]:
            raise DomainError("conflict", "This record is archived. Unarchive it before changing its wait.")
        if current["status"] in {"completed", "cancelled"}:
            raise DomainError("conflict", f"This record is {current['status']}. Reopen it to restart work.")

    def wait(
        self,
        id,
        on,
        *,
        until=None,
        asked_on=None,
        next_nudge=None,
        op=None,
        expected_version=None,
        review_token=None,
    ):
        """Park a task on someone or something else; optionally hide it until a date or track nudges."""
        def build(current, retry):
            self._check_wait_state(current, retry)
            changes = {"status": "waiting", "waiting_on": on}
            if until:
                changes["earliest_start"] = parse_when(until, self.timezone, self._now, _replay=bool(retry))
            if asked_on is not None or next_nudge is not None:
                prev = current.get("waiting_detail") or {}
                detail = {
                    "asked_on": parse_when(asked_on, self.timezone, self._now, _replay=bool(retry))
                    if asked_on
                    else prev.get("asked_on") or parse_when("today", self.timezone, self._now, _replay=bool(retry)),
                    "next_nudge": parse_when(next_nudge, self.timezone, self._now, _replay=bool(retry))
                    if next_nudge
                    else prev.get("next_nudge"),
                    "nudge_count": prev.get("nudge_count", 0),
                }
                changes["waiting_detail"] = detail
            return changes

        return self._act(
            id, "update", build=build, op=op, expected_version=expected_version,
            review_token=review_token, date_keys=("earliest_start",) if isinstance(until, str) else (),
        )

    def nudge(self, id, *, next_nudge=None, note=None, op=None, expected_version=None, review_token=None):
        """Record a follow-up nudge on a waiting task and optionally schedule the next nudge."""
        def build(current, retry):
            self._check_wait_state(current, retry)
            if current["kind"] != "task" or current["status"] != "waiting":
                raise DomainError("conflict", "Nudge requires a waiting task")
            prev = current.get("waiting_detail") or {}
            detail = {
                "asked_on": prev.get("asked_on") or parse_when("today", self.timezone, self._now, _replay=bool(retry)),
                "next_nudge": (
                    None
                    if next_nudge == ""
                    else parse_when(next_nudge, self.timezone, self._now, _replay=bool(retry))
                    if next_nudge is not None
                    else prev.get("next_nudge")
                ),
                "nudge_count": prev.get("nudge_count", 0) + 1,
            }
            return {"waiting_detail": detail}

        if note:
            base = self._op_id(op)
            current = self.engine.get(*self._ws, id)
            changes = build(current, None)
            return self._with_note(id, "update", changes, note, base, expected_version)
        return self._act(
            id, "update", build=build, op=op, expected_version=expected_version, review_token=review_token
        )

    def resume(self, id, *, op=None, expected_version=None, review_token=None):
        """Stop waiting or unpark a task and make it actionable now, lifting a future start date."""

        def build(current, retry):
            self._check_wait_state(current, retry)
            out = {"status": "open", "waiting_on": None}
            report = (paths.path_brief(current) or {}).get("report")
            if report and "answer" in report and report["answer"]["choice"] != 1:
                meta = current["metadata"]
                out["metadata"] = {
                    **meta, paths.PATH: {**meta[paths.PATH], "resumed_review": report["question_id"]}
                }
            if current.get("waiting_detail") is not None:
                out["waiting_detail"] = None
            if retry:
                if current["earliest_start"] and not retry["result"]["earliest_start"]:
                    out["earliest_start"] = None
                return out
            if not start_has_arrived(current["earliest_start"], self.now()):
                out["earliest_start"] = None
            return out

        return self._act(id, "update", op=op, build=build, expected_version=expected_version, review_token=review_token)

    def _day_key(self, date=None):
        parsed = parse_when(date or "today", self.timezone, self._now)
        iso = parsed.get("date") or parsed["at"][:10]
        return iso, f"day-{iso}"

    def day_set(
        self,
        date=None,
        *,
        capacity=None,
        tasks=None,
        title=None,
        description=None,
        note=None,
        op=None,
    ):
        """Create or update a day record (capacity, planned task IDs, and daily note)."""
        iso, day_id = self._day_key(date)
        existing = None
        try:
            existing = self.engine.get(*self._ws, day_id)
        except Exception as exc:
            if not self._missing(exc):
                raise
        if existing is None:
            fields = {"day_date": iso}
            if capacity is not None:
                fields["capacity"] = capacity
            if tasks is not None:
                fields["planned_tasks"] = list(tasks)
            if description is not None:
                fields["description"] = description
            return self.add(title or f"Day {iso}", kind="day", id=day_id, note=note, op=op, **fields)
        changes = {}
        if capacity is not None:
            changes["capacity"] = capacity
        if tasks is not None:
            changes["planned_tasks"] = list(tasks)
        if title is not None:
            changes["title"] = title
        if description is not None:
            changes["description"] = description
        if note and not changes:
            return self.note(day_id, note, op=op)
        if note:
            base = self._op_id(op)
            self.note(day_id, note, op=f"{base}:note")
            return self.edit(day_id, op=f"{base}:edit", **changes)
        if not changes:
            return existing
        return self.edit(day_id, op=op, **changes)

    def day_show(self, date=None):
        """Read one day's capacity, planned tasks, and computed planned/actual minutes."""
        iso, day_id = self._day_key(date)
        record = None
        try:
            record = self.engine.get(*self._ws, day_id)
        except Exception as exc:
            if not self._missing(exc):
                raise
        planned_ids = list(record["planned_task_ids"]) if record else []
        planned_tasks = []
        planned_minutes = 0
        actual_minutes = 0
        for tid in planned_ids:
            try:
                task = self.engine.get(*self._ws, tid)
            except Exception as exc:
                if not self._missing(exc):
                    raise
                continue
            planned_minutes += task.get("estimate_minutes") or 0
            actual_minutes += task.get("actual_duration_minutes") or 0
            planned_tasks.append({
                "id": task["id"],
                "title": task["title"],
                "status": task["status"],
                "estimate_minutes": task.get("estimate_minutes"),
                "actual_duration_minutes": task.get("actual_duration_minutes"),
            })
        capacity = record.get("capacity_minutes") if record else None
        remaining = (capacity - planned_minutes) if capacity is not None else None
        return {
            "date": iso,
            "id": day_id,
            "record": record,
            "capacity_minutes": capacity,
            "planned_minutes": planned_minutes,
            "actual_minutes": actual_minutes,
            "remaining_capacity_minutes": remaining,
            "tasks": planned_tasks,
        }

    def defer(self, id, until, *, op=None):
        """Hide a task from ready work until a date. Its deadline does not move."""
        return self._act(
            id, "update", op=op, build=lambda _current, retry: {
                "earliest_start": parse_when(until, self.timezone, self._now, _replay=bool(retry))
            },
            date_keys=("earliest_start",) if isinstance(until, str) else ()
        )

    def block(self, id, on, *, op=None):
        """Record that ``id`` cannot start until ``on`` is completed or cancelled."""
        return self._act(
            id,
            "update",
            op=op,
            build=lambda current, retry: {"depends_on": sorted({*current["depends_on"], on})},
        )

    def unblock(self, id, on, *, op=None):
        return self._act(
            id,
            "update",
            op=op,
            build=lambda current, retry: {"depends_on": [x for x in current["depends_on"] if x != on]},
        )

    def _reminder_schedule(self, when, retry):
        """Resolve a new request or recover the civil-time intent in its creation receipt."""
        saved = retry["result"] if retry else {}
        expression = when.strip() if isinstance(when, str) else None
        intent = {"expression": expression, "timezone": self.timezone}
        metadata = {"daymark.remind": intent}
        previous = saved.get("metadata", {}).get("daymark.remind")
        if expression and previous == intent:
            return normalize_now(saved["scheduled_at"]), metadata

        value = Temporal.model_validate(parse_when(when, self.timezone, self._now, _replay=bool(retry)))
        if value.at is None:
            raise DomainError("invalid", "A reminder needs a time", [WHEN_FORMS])
        if not expression or not value.expression:
            return value.at, None
        if not retry or previous is not None:
            return value.at, metadata

        # Pre-upgrade receipts kept only the UTC instant. Recover it when the
        # original creation day corroborates the relative expression.
        original = parse_when(when, self.timezone, saved["created_at"], _replay=True)
        if original.get("at") and saved.get("scheduled_at"):
            scheduled = normalize_now(saved["scheduled_at"])
            if normalize_now(original["at"]) == scheduled:
                return scheduled, None
        return value.at, None

    def remind(self, id, when, *, recipient, channel="recording", op=None):
        """Schedule a reminder about a task for a person or principal entity."""
        retry = self._retry_context(op, "create")
        instant, metadata = self._reminder_schedule(when, retry)
        try:
            return self.add(
                "", kind="reminder", task_id=id, scheduled_at=instant.astimezone(UTC).isoformat(),
                recipient_id=recipient, channel=channel, op=op, metadata=metadata,
            )
        except Exception as exc:
            if retry or not op or getattr(exc, "code", None) != "conflict":
                raise
            if self._retry_context(op, "create") is None:
                raise
            # Another session may have resolved this request across a day boundary.
            return self.remind(id, when, recipient=recipient, channel=channel, op=op)

    # -- read

    def get(self, id):
        return self.engine.get(*self._ws, id)

    def activity(self, *, after=None, limit=20):
        """Recent workspace changes, or the next page after a saved cursor."""
        return self.engine.activity(*self._ws, after=after, limit=limit)

    def show(self, id=None, history=10, *, source=None):
        return self.engine.context(
            *self._ws, id, history=history, now=self._now, **self._read_owner(), **self._who,
            **({"source": source} if source is not None else {}),
        )

    def recurrence_forecast(self, id=None, *, action, source=None):
        """Read the calendar effect of skipping or finishing one recurring round."""
        return self.engine.recurrence_forecast(
            *self._ws, id, action=action, source=source, now=self._now
        )

    def brief(self, id=None, *, before_note=None, source=None):
        """A bounded task handoff, including the latest attributed note previews."""
        return self.engine.brief(
            *self._ws, id, now=self._now, before_note=before_note, **self._read_owner(), **self._who,
            **({"source": source} if source is not None else {}),
        )

    def changes_since(self, id=None, *, version, source=None):
        """Read net changes since the exact version a person reviewed."""
        return self.engine.changes_since(*self._ws, id, version=version, source=source)

    def read_note(self, id, note_id, *, source=None):
        """Read one complete note using the ID from a brief."""
        return self.engine.read_note(*self._ws, id, note_id, **({"source": source} if source is not None else {}))

    def _read_owner(self, mine=True):
        if not mine:
            return {}
        return {"owner": self.actor} if self._ws else {"mine": True, "owner": self.actor}

    def ready(self, *, limit=20, move=None, mine=True, context=None, scope=None, project=None, brief=False, projection=None):
        """Select eligible tasks. A card projection retains planning and checklist fields."""
        return self.engine.ready(
            *self._ws,
            now=self._now,
            limit=limit,
            **self._read_owner(mine),
            **({"context": context} if context is not None else {}),
            **({"project": project} if project is not None else {}),
            next_move=move,
            **({"brief": True} if brief else {}),
            **({"projection": projection} if projection is not None else {}),
            **({} if scope is None else {"scope": scope}),
        )

    def explain_ready(self, *, limit=20, move=None, mine=True, context=None, scope=None, project=None):
        """Count actionable and held work and name examples of each holding reason."""
        return self.engine.explain_ready(
            *self._ws, now=self._now, limit=limit, next_move=move, scope=scope, context=context,
            **({"project": project} if project is not None else {}),
            **self._read_owner(mine),
        )

    def ready_summary(self, *, limit=20, move=None, mine=True, context=None, scope=None, project=None):
        """Orientation-sized records, in precisely the same order as ready."""
        return self.ready(limit=limit, move=move, mine=mine, scope=scope, context=context, project=project, brief=True)

    def agenda(self, days=7, *, context=None, scope=None, deadlines=False, local_day=False):
        if type(local_day) is not bool:
            raise DomainError("invalid", "local_day must be a boolean; set the viewer timezone on Tasks")
        extra = {} if scope is None else {"scope": scope}
        if context is not None:
            extra["context"] = context
        if deadlines:
            extra["deadlines"] = True
        if local_day:
            extra["day_zone"] = self.timezone
        return self.engine.agenda(*self._ws, now=self._now, days=days, **extra)

    @contextmanager
    def read_snapshot(self):
        """Group reads at one instant; local Store readers share a SQLite snapshot."""
        reader = copy(self)
        reader._now = self.now()
        snapshot = getattr(self.engine, "read_snapshot", nullcontext)
        with snapshot():
            yield reader

    @property
    def supports_consistent_reads(self):
        """Whether multiple factual reads can share a single engine snapshot."""
        return callable(getattr(self.engine, "read_snapshot", None))

    def advise(self, *, profile=None, settings=(), drops=(), scope=None, context=None, brief=False):
        """Run the chosen profile with one-call adjustments, without saving them."""
        from .store import Store
        from .strategies import selected_advice
        from .strategies.remote import advice as service_advice

        if type(brief) is not bool:
            raise DomainError("invalid", "Brief advice must be true or false")
        options = {"settings": settings, "drops": drops, "scope": scope, "context": context}
        if isinstance(self.engine, Client):
            result = service_advice(self, profile, brief=brief, **options)
        else:
            result = selected_advice(self, profile, brief=brief and isinstance(self.engine, Store), **options)
        if brief:
            from .render import list_record

            now = result.as_of or self.now()
            result.picks = [list_record(item, now, line_fields=True, context=context) for item in result.picks]
        return result

    def profile(self, name=None, *, settings=(), drops=(), op=None, expected_version=None, undo=None):
        """Read or adjust the active workspace profile."""
        from .strategies import has_adjustments
        from .strategies.preferences import active_profile

        if (isinstance(self.engine, Client) and name is None and undo is None
                and op is None and expected_version is None and not has_adjustments(settings, drops)):
            current = self.engine.profile_read("active")
            if current is not None:
                return current
            return {"name": "plain", "strategies": [], "execution": "legacy-client"}

        return active_profile(
            self, name, settings=settings, drops=drops, op=op, expected_version=expected_version, undo=undo,
        )

    def saved_profiles(self, name=None):
        """List named profiles, or inspect one saved configuration and version."""
        from .strategies.preferences import saved_profiles

        if isinstance(self.engine, Client):
            result = self.engine.profile_read("saved", name)
            if result is not None:
                return result
            raise DomainError("invalid", "Upgrade the service to read saved profiles")
        entries = saved_profiles(self)
        if name is None:
            return entries
        for entry in entries:
            if entry["name"] == name:
                return entry
        raise DomainError("not_found", "No saved profile with that name", [name])

    def profile_catalog(self, *, strategy=None):
        """Discover profiles and adjustment defaults, or inspect one strategy's parameters."""
        from .strategies import available, describe, installed_plugins
        from .strategies.profiles import PROFILES

        if isinstance(self.engine, Client):
            from .strategies.builtin import BUILTINS

            if strategy is None or (isinstance(strategy, str) and strategy in BUILTINS):
                data = self.engine.profile_read("catalog" if strategy is None else "strategy", strategy)
                if data is not None:
                    if strategy is None and (plugins := installed_plugins()):
                        data["client_plugins"] = plugins
                    return data
        if strategy is not None:
            return describe(strategy)
        saved = self.saved_profiles() if hasattr(self.engine, "setting") else None
        plugins = installed_plugins()
        return {
            **({"installed_plugins": plugins} if plugins else {}),
            "active": self.profile(),
            "builtins": list(PROFILES),
            "saved": [{k: entry[k] for k in ("name", "version")} for entry in saved]
            if saved is not None else None,
            "adjustments": {s.name: {key: p.default for key, p in s.params.items()} for s in available()},
        }

    def save_profile(self, name, *, profile=None, settings=(), drops=(), expected_version=0, op=None):
        """Save a reusable copy. Replacing a copy requires its current version."""
        from .strategies.preferences import save_profile

        return save_profile(
            self, name, profile=profile, settings=settings, drops=drops,
            expected_version=expected_version, op=op,
        )

    def remove_profile(self, name, *, expected_version, op=None):
        """Remove a named copy at the version the caller observed."""
        from .strategies.preferences import remove_profile

        return remove_profile(self, name, expected_version=expected_version, op=op)

    def orientation(self, *, scope=None):
        """Read the facts for a returning worker, using one clock and one database snapshot."""
        return self.engine.orientation(*self._ws, now=self._now, owner=self.actor,
                                       **({"scope": scope} if scope is not None else {}))

    def summary(self, *, context=None, scope=None):
        extra = {} if scope is None else {"scope": scope}
        if context is not None:
            extra["context"] = context
        return self.engine.summary(*self._ws, now=self._now, **self._read_owner(), **extra)

    def condition(self, statement, *, goal, requires=None, state="unknown", id=None, op=None):
        """Record something that must be true for a goal to be reached."""
        return self.add(
            statement,
            kind="condition",
            goal=goal,
            after=list(requires or []) or None,
            condition=state,
            id=id,
            op=op,
        )

    def assess(self, id, state, *, evidence=None, evidence_refs=None, op=None, expected_version=None,
               evidence_token=None):
        """Say how a condition stands, with the evidence and optional citable source refs."""
        base = self._op_id(op)
        evidence_op = self._part_id(base, "evidence")
        if evidence_token is not None and (
            expected_version is None or not isinstance(evidence_token, str)
            or not re.fullmatch(r"[0-9a-f]{32}", evidence_token)
        ):
            raise DomainError("invalid", "Use the displayed condition version and evidence token together")

        def old_pair(result):
            # A suffix is legal as another caller's operation ID. It identifies
            # an older pair only when that note follows this exact update.
            if not result or result.get("id") != id or result.get("kind") != "condition":
                return False
            note = self.engine.receipt(*self._ws, evidence_op)
            if not note or note.get("id") != id or note.get("version") != result["version"] + 1:
                return False
            return self._retry_context(evidence_op, "note", id)["before"] == result

        def build(current, retry):
            if current["kind"] != "condition":
                raise DomainError("invalid", "Only a condition can be assessed")
            # An older writer copied any existing marker unchanged. Rebuild that
            # exact request (including its reference filtering) only on replay.
            legacy = retry and (
                retry["result"]["metadata"].get("daymark.assessment")
                == current["metadata"].get("daymark.assessment")
            )
            if legacy and not evidence and old_pair(retry["result"]):
                raise DomainError("conflict", "Operation ID belongs to an assessment with evidence")
            if not retry and state not in ("unknown", "met", "partly_met", "unmet"):
                raise DomainError("invalid", "Choose unknown, met, partly_met or unmet")
            if not legacy and evidence is not None and not isinstance(evidence, str):
                raise DomainError("invalid", "Evidence must be text")
            refs = None
            if evidence_refs is not None:
                if legacy:
                    try:
                        refs = [r.strip() for r in evidence_refs if isinstance(r, str) and r.strip()]
                    except TypeError:
                        raise DomainError("invalid", "Evidence references must be iterable") from None
                elif isinstance(evidence_refs, (list, tuple)) and all(
                    isinstance(r, str) and r.strip() for r in evidence_refs
                ):
                    refs = [r.strip() for r in evidence_refs]
                else:
                    raise DomainError("invalid", "Evidence references must be a list of nonblank strings")
            fields = {"condition": state}
            if evidence_token is not None:
                fields["evidence_token"] = evidence_token
            if not legacy:
                marker = {
                    "version": current["version"] + 1, "state": state,
                    "note": len(current["notes"]) + 1 if evidence else None,
                    "references": refs is not None,
                }
                if evidence_token is not None:
                    marker["evidence_token"] = evidence_token
                fields["metadata"] = {**current["metadata"], "daymark.assessment": marker}
            if refs is not None:
                fields.setdefault("metadata", dict(current["metadata"]))["daymark.evidence_refs"] = refs
            return fields

        if evidence:
            # Put the caller's ID on the final note. Its action then differs from
            # the plain update even if concurrent requests miss both receipt reads.
            # Earlier clients put the ID on the first step. Replay their exact pair.
            modern = self._pair_first_id(base, "update")
            legacy = (op and not self.engine.receipt(*self._ws, modern)
                      and old_pair(self.engine.receipt(*self._ws, base)))
            update_key, note_key = (base, evidence_op) if legacy else (modern, base)
            return self._paired_actions(
                id, (update_key, "update", build),
                (note_key, "note", {"text": evidence, "author": self.actor}),
                retryable=op is not None, expected_version=expected_version,
            )
        return self._act(id, "update", build=build, op=op, expected_version=expected_version)

    def set_bottleneck(self, goal_id, condition_id, *, reason=None, op=None, expected_version=None):
        """Pin a live condition of this goal, or clear the pin with condition_id=None."""
        def build(goal, retry):
            if goal["kind"] != "goal":
                raise DomainError("invalid", "Bottleneck can only be set on a goal")
            metadata = dict(goal["metadata"])
            if condition_id is None:
                metadata.pop("daymark.bottleneck", None)
            else:
                if not retry:
                    cond = self.get(condition_id)
                    if (cond["kind"] != "condition" or cond.get("goal_id") != goal_id
                            or cond["archived"] or cond["status"] == "cancelled"):
                        raise DomainError("invalid", "Bottleneck must name a live condition of this goal")
                metadata["daymark.bottleneck"] = {
                    "condition_id": condition_id,
                    "reason": reason.strip() if isinstance(reason, str) and reason.strip() else None,
                }
            return {"metadata": metadata}

        return self._act(goal_id, "update", build=build, op=op, expected_version=expected_version)

    def daily_opening(self, date=None, *, for_actor=None, limit=8):
        """System-generated daily opening ritual (S1)."""
        from . import rituals

        return rituals.daily_opening(self, date=date, for_actor=for_actor, limit=limit)

    def daily_close(self, date=None, *, record_note=False, op=None):
        """System-generated daily close ritual (S1)."""
        from . import rituals

        return rituals.daily_close(self, date=date, record_note=record_note, op=op)

    def maintenance(self, *, stale_days=14):
        """System-generated periodic maintenance ritual (S1)."""
        from . import rituals

        return rituals.maintenance(self, stale_days=stale_days)

    def propose_suggestions(self, advice, *, op=None):
        """Turn Advice.suggestions into proposed tasks with idempotent source references (S1)."""
        suggestions = advice.suggestions if hasattr(advice, "suggestions") else advice.get("suggestions", [])
        created = []
        base = self._op_id(op) if op else None
        for idx, item in enumerate(suggestions, start=1):
            title = item.title if hasattr(item, "title") else item["title"]
            strategy = item.strategy if hasattr(item, "strategy") else item.get("strategy", "strategy")
            reason = item.reason if hasattr(item, "reason") else item.get("reason", "")
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or str(idx)
            created.append(
                self.propose(
                    title,
                    description=reason or None,
                    source=f"daymark:suggestion:{strategy}:{slug}",
                    op=f"{base}:{idx}" if base else None,
                )
            )
        return created

    def link(self, id, condition, *, expected_version, op=None, condition_version=None):
        """Add one condition to existing work, preserving its other links and schedule."""
        self._check_expected_version(expected_version)
        self._check_expected_version(condition_version)
        if expected_version is None:
            raise DomainError("invalid", "Use the displayed task version")
        if any(not isinstance(x, str) or not x.strip() or len(x) > 128 for x in (id, condition)):
            raise DomainError("invalid", "Name a task and a condition")

        def build(task, retry):
            if task["version"] != expected_version:
                raise DomainError("conflict", "Task version changed. Read it again before linking.")
            if task["kind"] != "task" or task["status"] not in views.LIVE_WORK or task["archived"]:
                raise DomainError("invalid", "Choose an open or waiting task")
            if condition in task["advances"]:
                raise DomainError("conflict", "This task already advances that condition")
            if not retry:
                if task["project_id"] and self.get(task["project_id"])["managed_by"]:
                    raise DomainError("conflict", "Link this task through its managing application")
                target = self.get(condition)
                if target["kind"] != "condition" or target["archived"] or target["status"] != "open":
                    raise DomainError("invalid", "Choose an open condition")
                goal = self.get(target["goal_id"])
                if goal["archived"] or goal["status"] != "open":
                    raise DomainError("invalid", "Choose an open goal")
            return {"advances": [*task["advances"], condition],
                    "condition_guard": {"id": condition, "version": condition_version}}

        return self._act(id, "update", build=build, op=op, expected_version=expected_version)

    def guide(self, goal=None, *, for_actor=None):
        """A participant's next contribution and the evidence behind each path."""
        return self._guide(goal, for_actor=for_actor, commitments=False)

    def _guide(self, goal, *, for_actor, commitments):
        from .strategies.outcomes import guide

        if goal is not None and (not isinstance(goal, str) or not goal.strip() or len(goal) > 128):
            raise DomainError("invalid", "Name a goal or omit it for all open goals")
        actor = self.actor if for_actor is None else for_actor
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 200:
            raise DomainError("invalid", "Name a participant in 1 to 200 characters")
        if not self._ws:
            return self.engine.guide(goal, for_actor=for_actor, now=self._now)
        with self.engine.read_snapshot():
            _, names, _ = self._actor_names(actor)
            facts = views.outcomes(self.engine, self.workspace, goal, owner=actor, now=self.now(),
                                   commitments=commitments)
        return guide(facts, actor, names, overview=goal is None)

    def explore(self, goal=None, *, scope=None):
        """Conditions behind a goal, which are next, and where nothing is moving."""
        extra = {} if scope is None else {"scope": scope}
        return self.engine.explore(*self._ws, goal, now=self._now, **extra)

    def focus(self, id, rank=None, *, op=None):
        """Put a task on the person's short list. Without a rank it goes last."""
        retry = self._retry_context(op, "update", id) if rank is None else None
        if retry:
            rank = retry["result"]["focus"]
            if rank is None:
                raise DomainError("conflict", "Operation ID belongs to a different request")
        elif rank is None:
            placed = [x["focus"] for x in self.find(status="open", limit=10**6) if x["focus"]]
            rank = max(placed, default=0) + 1
        return self._act(id, "update", {"focus": rank}, op=op)

    def unfocus(self, id, *, op=None):
        return self._act(id, "update", {"focus": None}, op=op)

    # -- projects

    def project(
        self, title, *, preset=None, stages=None, types=None, fields=None, op=None, **attrs
    ):
        """Create a project. A bare project is a list on To do, Waiting and Done.

        ``preset`` (see ``presets``) writes a starting configuration and nothing
        else; ``stages``, ``types`` and ``fields`` (lists or text specs) override
        it. ``lead``, ``start``, ``target``, ``due`` and ``goal`` set its facts.
        ``managed_by`` names a system that owns and rewrites it.
        """
        config = parse_config(preset=preset, stages=stages, types=types, fields=fields)
        return self.add(title, kind="project", op=op, **attrs, **config)

    @staticmethod
    def presets():
        return {
            name: {"description": p["description"], **p["config"]}
            for name, p in plans.PRESETS.items()
        }

    def config(self, project):
        """A project's stages, types and fields as one copyable document."""
        return plans.config(self.engine.get(*self._ws, project))

    def configure(self, project, *, preset=None, stages=None, types=None, fields=None, op=None):
        """Replace parts of a project's configuration in one write: the parts given
        (or a preset's) replace what is there; the rest stays. Tasks keep their data:
        a stage that is gone sends its tasks to their status's first stage, and a type
        or field that is gone is reported by the plan as a warning, never dropped."""
        config = parse_config(preset=preset, stages=stages, types=types, fields=fields)
        if not config:
            raise DomainError("invalid", "Give a preset, stages, types or fields")
        return self._act(project, "update", config, op=op)

    def set_stages(self, project, stages, *, op=None):
        """Replace a project's stages; an empty list or "" restores the defaults."""
        return self.configure(project, stages=stages, op=op)

    def goal(self, title, *, target=None, measure=None, op=None, **attrs):
        """Create a goal. ``target`` is its date; ``measure`` an optional single number
        it is judged by ("Label:target[:current[:unit]]" or a dict)."""
        if measure is not None:
            attrs["measure"] = parse_measure(measure)
        return self.add(title, kind="goal", target=target, op=op, **attrs)

    def goal_plan(self, goal):
        return self.engine.goal_plan(*self._ws, goal, now=self._now)

    def goals(self):
        return self.engine.goals(*self._ws, now=self._now)

    def tree(self, id, depth=3):
        return self.engine.tree(*self._ws, id, depth=depth)

    def schedule(self, id, *, op=None, **dates):
        """Move a task's plan dates: ``start``, ``end``, ``deadline`` as YYYY-MM-DD
        (None clears). Writes planned and latest_target for start and end, keeps a
        timed value's clock time, and moves a deadline only when given one."""

        def build(current, retry):
            return plans.schedule(current, timezone=self.timezone, **dates)

        return self._act(id, "update", op=op, build=build)

    def move(self, id, *, stage=None, after=None, before=None, first=False, last=False, op=None):
        """Put a task in a stage of its project's board, and/or at a place in its order.

        A stage sets the task's status to the stage's status, as the matching verb
        would. ``after``/``before`` name a neighbour; ``first``/``last`` the ends. Both
        parts are one transaction.
        """
        places = [
            ({"after": after} if after else None),
            ({"before": before} if before else None),
            ({"after": None} if first else None),
            ({"before": None} if last else None),
        ]
        places = [p for p in places if p is not None]
        if len(places) > 1:
            raise DomainError("invalid", "Give at most one of after, before, first or last")
        if stage is None and not places:
            raise DomainError("invalid", "Give a stage, a place, or both")
        place = places[0] if places else None
        if stage is None:
            return self._act(id, "place", place, op=op)
        if place is None:
            if op and self._retry_context(self._part_id(op, "place"), "place", id):
                raise DomainError("conflict", "Operation ID belongs to a move with a position")
            return self._act(id, "update", {"stage": stage}, op=op)
        base = self._op_id(op)
        return self._paired_actions(
            id, (base, "update", {"stage": stage}), (self._part_id(base, "place"), "place", place),
            retryable=op is not None,
        )

    def _paired_actions(self, id, first, second, *, retryable, expected_version=None):
        """Two ordered changes, checked against both original receipts on replay.

        Derived fields are built from the read guarded by the batch's first version.
        A conflict rebuilds them. A retry uses that same read and each step's own receipt.
        """
        self._check_expected_version(expected_version)
        for attempt in range(4):
            current, retry = self._read_for_write(id, first[0] if retryable else None, first[1])
            next_retry = self._retry_context(second[0], second[1], id) if retryable else None
            if next_retry and not retry:
                # A simultaneous atomic batch may have committed between our reads.
                retry = self._retry_context(first[0], first[1], id)
                if retry:
                    current = retry["before"]
            if bool(retry) != bool(next_retry):
                raise DomainError("conflict", "Operation ID belongs to a different request")
            version = current["version"] if expected_version is None else expected_version
            if not retry and not self._ws and second[1] == "complete" and current["status"] != "proposed":
                require_active_round(current, "complete")
            next_version = next_retry["before"]["version"] if next_retry and expected_version is None else version + 1
            if version != current["version"]:
                raise DomainError("conflict", "Version mismatch")
            operations = []
            for (key, action, fields), saved, expected in (
                (first, retry, version), (second, next_retry, next_version)
            ):
                if callable(fields):
                    fields = fields(current, saved)
                operations.append({
                    "operation_id": key,
                    "action": action,
                    "payload": {"id": id, **fields},
                    "expected_version": expected,
                })
            result = self.engine.batch(*self._ws, operations, atomic=True, **self._who)
            if result["committed"]:
                return result["results"][-1]["result"]
            error = next(r["error"] for r in result["results"] if r["error"]["code"] != "aborted")
            if retry or error["code"] != "conflict" or attempt == 3:
                raise DomainError(error["code"], error["message"], error["details"])
            if retryable and self._retry_context(first[0], first[1], id):
                continue
            if expected_version is not None or self.engine.get(*self._ws, id)["version"] == version:
                raise DomainError(error["code"], error["message"], error["details"])

    def plan(self, project):
        return self.engine.plan(*self._ws, project, now=self._now)

    def projects(self, *, scope=None):
        """Projects in the selected scope, with rollups across all of each project's members."""
        return self.engine.projects(*self._ws, now=self._now, **({"scope": scope} if scope is not None else {}))

    def changes(self, project, after):
        return self.engine.changes(*self._ws, project, after)

    def search(self, text=None, *, kind="task", status=None, scope=None, after=None, limit=50,
               claimed=False, archived=False, source=None):
        """Lean search hits for live records, archived records, or the actor's live claims."""
        if type(claimed) is not bool:
            raise DomainError("invalid", "claimed must be true or false")
        filters = {}
        if claimed:
            filters = {"claimed_by": self.actor} if self._ws else {"claimed": True}
            filters["now"] = self._now
        if source is not None:
            filters["source"] = source
        if archived is not False:
            filters["archived"] = archived
        return self.engine.search(
            *self._ws, text, kind=kind, status=status, scope=scope, after=after, limit=limit, **filters
        )

    def find(self, text=None, *, kind="task", status=None, limit=50, scope=None, context=None, brief=False, projection=None, project=None):
        """Find full records by title or description. A brief retains the fields for a listing.

        With ``project``, return full records of that project's members only.
        """
        from .search import entity_filters, fold_text, line_record, matches_text
        from .store import Store
        from .views import check_task_projection, task_card

        check_task_projection(projection, brief)
        if project is not None:
            if brief or projection is not None:
                raise DomainError("invalid", "A project search returns full records")
            if self.get(project)["kind"] != "project":
                raise DomainError("invalid", f"{project} is not a project")
            # Every match is read before the limit, so an older service answers this too.
            items = self.find(text, kind=kind, status=status, limit=None, scope=scope, context=context)
            return [item for item in items if item.get("project_id") == project][:limit]
        filters = entity_filters(kind, status, scope=scope, context=context)
        # Keep Python slice semantics for unbounded reads (also used by caller
        # strategies). A service with only the original query API still gets
        # all scope and context predicates before it returns any records.
        searchable = text is None or len(text) <= 2000
        bounded = type(limit) is int and 1 <= limit <= 1000 and searchable
        if projection == "card":
            if kind != "task":
                raise DomainError("invalid", "A task card requires kind=task")
            if isinstance(self.engine, Store) and searchable and (bounded or limit is None):
                found, after = [], None
                with self.engine.read_snapshot():
                    while True:
                        page = self.engine.search(*self._ws, text, kind=kind, status=status, scope=scope,
                                                  context=context, projection="card", limit=limit or 1000, after=after)
                        found.extend(page["items"])
                        after = page["next"]
                        if limit is not None or after is None:
                            return found
            rows = self.find(text, kind=kind, status=status, limit=limit, scope=scope, context=context)
            return [task_card(item) for item in rows]
        if bounded and isinstance(self.engine, (Store, Client)):
            options = {"projection": "line" if brief else "entity"}
            if context is not None:
                options["context"] = context
            if self._ws or self.engine.supports_search_options(*options):
                return self.engine.search(*self._ws, text, kind=kind, status=status, scope=scope,
                                          limit=limit, **options)["items"]
        items = self.engine.query(*self._ws, filters)
        items = [{**x, "banked": True} if x.get("bank") else x for x in items]
        if scope is not None:
            items = [item for item in items if (item["scope"] or "") == scope]
        if context is not None:
            items = [item for item in items if context in item["context_ids"]]
        if text:
            needle = fold_text(text)
            items = [x for x in items if matches_text(needle, x["title"], x["description"])]
        if brief:
            return [line_record(item) for item in items[:limit]]
        return items[:limit]

    # -- product management: triage intake, disposition and roadmap

    @staticmethod
    def capture_source_text(source):
        """An intake source as it is stored: trimmed, up to 10,000 characters; None when not given or blank.

        A capture must not be lost over the shape of its source, so the text is never refused for
        looking like an address: text that parses as ``SYSTEM:KIND:ID`` is one a read resolves
        (decision A33), and any other text, a URL included, is a label kept as written. The length
        limit is the one a text field value has always had.
        """
        if source is None:
            return None
        if not isinstance(source, str):
            raise DomainError("invalid", "An intake source is text")
        text = source.strip()
        if not text:
            return None  # an adapter with nothing to say: take the capture, record no source
        if len(text) > 10_000:
            raise DomainError("invalid", "An intake source is at most 10,000 characters of text")
        return text

    @staticmethod
    def capture_meta(meta):
        """Check provenance for a capture: a small flat record of named scalars.

        ``meta`` is a mapping, or ``KEY=VALUE`` text pairs as the command line gives them
        (the value is then kept as text). Keys are 1 to 64 letters, digits, ``_``, ``.`` or
        ``-``, starting with a letter or digit. Values are text of 1 to 2,000 characters,
        numbers or booleans. At most 50 keys. A repeated key is refused, not overwritten.
        """
        if meta is None:
            return {}
        pairs = []
        if isinstance(meta, dict):
            pairs = list(meta.items())
        elif isinstance(meta, (list, tuple)):
            for pair in meta:
                key, sep, text = pair.partition("=") if isinstance(pair, str) else ("", "", "")
                if not sep:
                    raise DomainError("invalid", "Capture metadata is written KEY=VALUE")
                pairs.append((key.strip(), text))
        else:
            raise DomainError("invalid", "Capture metadata is a mapping or KEY=VALUE pairs")
        out = {}
        for key, value in pairs:
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", key):
                raise DomainError("invalid", "A capture metadata key is 1 to 64 letters, digits, _ . or -")
            if key in out:
                raise DomainError("invalid", "A capture metadata key is given once", [f"repeated key: {key}"])
            text = isinstance(value, str) and 1 <= len(value) <= 2000
            if isinstance(value, int):  # bool included; a float cannot hold a larger integer exactly
                number = -MAX_EXACT <= value <= MAX_EXACT
            else:
                number = isinstance(value, float) and math.isfinite(value)
            if not (text or number):  # bool is an int
                raise DomainError(
                    "invalid", "A capture metadata value is text of 1 to 2,000 characters, a finite number "
                    "(an integer within 2**53 - 1) or a boolean",
                    [f"key: {key}"],
                )
            out[key] = value
        if len(out) > 50:
            raise DomainError("invalid", "A capture carries at most 50 metadata keys")
        return dict(sorted(out.items()))

    def intake(
        self,
        title,
        project,
        *,
        type="feature",
        impact=None,
        area=None,
        source=None,
        horizon=None,
        appetite=None,
        priority=0,
        description=None,
        labels=None,
        active=False,
        bank=False,
        recheck_after=None,
        meta=None,
        op=None,
    ):
        """Capture a feature, bug, performance idea, pitch or research item into a product's triage queue.

        ``meta`` is structured provenance from the capturing adapter (channel, received_at,
        original path, hashes): a flat mapping of named scalars, kept with the capture and
        returned by ``show``. See ``capture_meta`` for the limits. It is not searched.

        By default, items land parked in the project's ``triage`` stage (or parked when the project
        has no triage stage) so collecting ideas and bugs never clutters Today or ``ready``. Pass
        ``active=True`` to place directly into ``ready``/open work, or ``bank=True`` to bank it: parked
        out of every working view, including triage and the roadmap, until picked or rechecked.
        """
        if bank and active:
            raise DomainError("invalid", "Choose one: active work or the bank")
        given_source, source = source, self.capture_source_text(source)
        proj = self.engine.get(*self._ws, project)
        if proj["kind"] != "project":
            raise DomainError("invalid", f"{project!r} is not a project")
        stage_ids = {s["id"] for s in plans.stages(proj)}
        type_ids = {t["id"] for t in proj.get("types") or []}
        field_ids = {f["id"] for f in proj.get("fields") or []}

        chosen_stage = None
        chosen_status = "open" if active else "parked"
        if active:
            if "ready" in stage_ids:
                chosen_stage = "ready"
        elif "triage" in stage_ids:
            chosen_stage = "triage"

        values = {}
        for key, val in (
            ("impact", impact),
            ("area", area),
            ("source", source),
            ("horizon", horizon),
            ("appetite", appetite),
        ):
            if val is not None and key in field_ids:
                values[key] = val

        payload = {
            "kind": "task",
            "title": title,
            "project_id": project,
            "priority": priority,
        }
        if chosen_stage is not None:
            payload["stage"] = chosen_stage
        else:
            payload["status"] = chosen_status
        if type and type in type_ids:
            payload["type"] = type
        if values:
            payload["values"] = values
        if description is not None:
            payload["description"] = description
        if labels:
            payload["label_ids"] = list(labels)
        if bank:
            payload["bank"] = {
                "recheck_after": parse_when(recheck_after, self.timezone, self._now) if recheck_after else None,
                "about": [], "watching": {}, "checked_at": None,
            }
        # The fact that makes this a capture rather than a task someone shelved: every
        # view that counts or lists work awaiting triage reads it (decision A32).
        record = {"untriaged": not (active or bank)}
        if source is not None:
            # Kept whatever fields the project declares, so the capture can be found by it:
            # a SYSTEM:KIND:ID source reads in place of the ID (decision A33).
            record["source"] = source
        provenance = self.capture_meta(meta)
        if provenance:
            record["meta"] = provenance
        payload["metadata"] = {views.INTAKE: record}
        key = self._op_id(op)
        try:
            return self.engine.execute(*self._ws, key, "create", payload, expected_version=0, **self._who)
        except Exception as exc:
            reused = getattr(exc, "code", None) == "conflict" or getattr(exc, "status_code", None) == 409
            if not reused or op is None or provenance or self.engine.receipt(*self._ws, key) is None:
                raise
            # The operation is already recorded, so this can only replay it, never write. A capture
            # recorded by 0.13.0 or earlier was requested without the intake record, and with the
            # source exactly as given; an adapter retrying it must get its first capture back.
            earlier = {k: v for k, v in payload.items() if k != "metadata"}
            if given_source is not None and "source" in field_ids:
                # as given, untrimmed and blank included: that is the request 0.13.0 recorded
                earlier["values"] = {**(earlier.get("values") or {}), "source": given_source}
            from .errors import ClientError

            try:
                return self.engine.execute(*self._ws, key, "create", earlier, expected_version=0, **self._who)
            except (DomainError, ClientError):
                raise exc from None  # A different request under this operation ID: the first refusal stands.

    def triage(
        self,
        id,
        *,
        accept=False,
        stage=None,
        icebox=False,
        dismiss=False,
        duplicate_of=None,
        horizon=None,
        appetite=None,
        impact=None,
        area=None,
        milestone=None,
        parent=None,
        priority=None,
        note=None,
        bank=False,
        recheck_after=None,
        op=None,
    ):
        """Disposition a triaged product item: accept into roadmap/stage, park in icebox, bank, or dismiss."""
        modes = sum(bool(x) for x in (dismiss or duplicate_of, icebox, accept or stage, bank))
        if modes > 1:
            raise DomainError("invalid", "Choose one disposition: accept/stage, icebox, bank, or dismiss/duplicate_of")
        reason_note = note
        if duplicate_of:
            dup_msg = f"Duplicate of {duplicate_of}"
            reason_note = f"{dup_msg}. {note}" if note else dup_msg

        def changes(current, retry):
            """The fields this disposition writes, from the one read the write is versioned against.

            On a replay ``current`` is the record as the first attempt read it, so the request
            is rebuilt exactly; otherwise it is the read ``_act`` guards with its version, so a
            concurrent change is a conflict and is never overwritten.
            """
            if current["kind"] != "task":
                raise DomainError("invalid", "Only tasks can be triaged")
            proj = self.engine.get(*self._ws, current["project_id"]) if current.get("project_id") else None
            stage_ids = {s["id"] for s in plans.stages(proj)} if proj else set()
            field_ids = {f["id"] for f in (proj.get("fields") or [])} if proj else set()

            fields = {}
            values = dict(current.get("values") or {})
            for key, val in (
                ("horizon", horizon),
                ("appetite", appetite),
                ("impact", impact),
                ("area", area),
            ):
                if val is not None and key in field_ids:
                    values[key] = val

            if dismiss or duplicate_of:
                if "dropped" in stage_ids:
                    fields["stage"] = "dropped"
                else:
                    fields["status"] = "cancelled"
            elif bank:
                if current["kind"] != "task" or current["archived"] or current["status"] not in ("open", "waiting", "parked"):
                    raise DomainError("invalid", "Only a live task can be banked")
                fields["status"] = "parked"
                fields["bank"] = self._bank_record(current, retry, recheck_after=recheck_after)
            elif icebox:
                if "icebox" in stage_ids:
                    fields["stage"] = "icebox"
                else:
                    fields["status"] = "parked"
                if "horizon" in field_ids and horizon is None:
                    values["horizon"] = "icebox"
            else:
                target_stage = stage
                if target_stage is None and accept:
                    target_stage = "backlog" if "backlog" in stage_ids else None
                if target_stage is not None:
                    fields["stage"] = target_stage
                elif accept and current["status"] in ("parked", "proposed"):
                    fields["status"] = "open"

            if modes:
                # A disposition is the decision. Record it on a capture, so one that stays parked on
                # a project with no icebox stage leaves the triage queue (decision A32). A task that
                # was never captured is left as it is.
                fields.update(self._capture_decided(current, retry))
            if values != (current.get("values") or {}):
                fields["values"] = values
            if milestone is not None:
                fields["milestone_id"] = milestone
            if parent is not None:
                fields["parent_id"] = parent
            if priority is not None:
                fields["priority"] = priority
            if not fields and not reason_note:
                raise DomainError("invalid", "Nothing to update in triage")
            return fields

        if not reason_note:
            return self._act(id, "update", build=changes, op=op)
        retry = self._triage_retry(op, id)
        if retry and retry.get("noted"):
            # The operation recorded a note and nothing else. That is this request only if the
            # disposition had nothing to write on the record the note was added to; otherwise
            # replaying the note would report a disposition that was never made.
            try:
                nothing_else = not changes(retry["before"], None)
            except DomainError:
                nothing_else = False  # A disposition that record would have refused wrote no note either.
            if not nothing_else:
                raise DomainError("conflict", "Operation ID reused with a different request")
            return self.note(id, reason_note, op=op)
        if retry:
            # A replay rebuilds the request from the record the first attempt read, as the
            # disposition without a note does; the task as it is now would give another request.
            return self._with_note(id, "update", changes(retry["before"], retry), reason_note, self._op_id(op), None)
        current = self.engine.get(*self._ws, id)
        fields = changes(current, None)
        if fields:
            # The note and the update are a pair guarded by the version just read.
            return self._with_note(id, "update", fields, reason_note, self._op_id(op), current["version"])
        return self.note(id, reason_note, op=op)

    def _triage_retry(self, op, id):
        """The receipt of a noted disposition already recorded under ``op``: its update, or the
        note's own receipt marked ``noted`` when a note is all the operation wrote. None when new."""
        if op is None:
            return None
        try:
            return self._retry_context(op, "update", id)
        except Exception as exc:
            if getattr(exc, "code", None) != "conflict" and getattr(exc, "status_code", None) != 409:
                raise
            from .errors import ClientError

            try:
                noted = self._retry_context(op, "note", id)
            except (DomainError, ClientError):
                raise exc from None
            if not noted:
                raise
            return {**noted, "noted": True}

    def _capture_decided(self, current, retry):
        """The metadata change that records a decision on a capture awaiting one, or nothing.

        Every verb that decides a capture writes this (``triage`` in each disposition, ``bank``),
        so the capture stays out of the triage queue whatever happens to it next (decisions A32,
        A36). A replay writes what the first attempt wrote, which its receipt shows: an operation
        recorded before the verb kept this record is repeated without it.
        """
        flag = views.triage_flag(current)
        if flag is False:
            return {}
        if retry:
            decided = views.triage_flag(retry["result"]) is False
        else:
            decided = flag or self._legacy_capture(current)
        if not decided:
            return {}
        metadata = current.get("metadata") or {}
        record = metadata.get(views.INTAKE)
        return {"metadata": {**metadata, views.INTAKE: {**(record if isinstance(record, dict) else {}), "untriaged": False}}}

    def _legacy_capture(self, current):
        """Whether an unmarked task is a capture from an earlier release that still awaits triage.

        Such a capture has no intake record, so the view that defines awaiting triage is asked.
        """
        if current.get("stage"):
            # In the project's triage stage it awaits triage whoever put it there, and it keeps
            # no record of that once it leaves the stage, so the decision has to write one.
            return views.awaiting_triage(current)
        if current["status"] != "parked" or current.get("bank") or not current.get("project_id"):
            return False
        try:
            rows = self.engine.triage_queue(*self._ws, now=self._now, project=current["project_id"])
        except Exception as exc:  # A service too old to list the queue has no such captures to mark.
            if getattr(exc, "code", None) == "invalid" or getattr(exc, "status_code", None) in {404, 405}:
                return False
            raise
        return any(row["id"] == current["id"] for row in rows)

    def triage_queue(self, *, project=None, scope=None):
        """The captures awaiting triage, oldest first, each with its project, type, source and age. A read."""
        extra = {k: v for k, v in (("scope", scope), ("project", project)) if v is not None}
        return self.engine.triage_queue(*self._ws, now=self._now, **extra)

    def roadmap(self, project):
        """Structured product roadmap for a project: triage queue, Now/Next/Later horizons, initiatives and releases."""
        return views.roadmap_from_plan(self.plan(project))

    def handoff(self, project=None, *, for_actor=None, since=None, scope=None, include_closed=False):
        """Project or workspace handoff and steering read over priority, notes, ownership, questions and pickup evidence."""
        from . import handoff
        from .errors import ClientError

        if isinstance(self.engine, Client):
            try:
                return self.engine.handoff(
                    project,
                    for_actor=for_actor,
                    since=since,
                    scope=scope,
                    include_closed=include_closed,
                    now=self._now,
                )
            except ClientError as exc:
                if exc.status_code not in {404, 405} or "get" in self.engine._paths().get("/v1/handoff", {}):
                    raise
        return handoff.read(
            self,
            project,
            for_actor=for_actor,
            since=since,
            scope=scope,
            include_closed=include_closed,
        )
