"""Typed, application-independent work semantics."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from datetime import date as Date
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr
from dateutil.tz import datetime_exists, resolve_imaginary
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from daymark.errors import DomainError


def require_active_round(record, action):
    """Do not turn a shelved or settled occurrence into new calendar work."""
    if action == "skip" and (record["kind"] != "task" or not record["recurrence"]):
        raise DomainError("invalid", "Skip requires a recurring task. Use cancel to retire a one-off task.")
    if not record["recurrence"]:
        return
    if record["archived"]:
        raise DomainError("conflict", "This occurrence is archived. Unarchive it before advancing the series.")
    if record["status"] in ("completed", "cancelled"):
        raise DomainError("conflict", f"This occurrence is {record['status']}. Reopen it before changing the recorded outcome.")


def require_visible_proposal(record):
    """Approval requires an explicit restoration of a shelved proposal."""
    if record["status"] == "proposed" and record["archived"]:
        raise DomainError("conflict", "Unarchive the proposal before accepting it")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("an instant requires an explicit UTC offset")
    return value


class Temporal(Model):
    date: Date | None = None
    at: datetime | None = None
    timezone: str = "UTC"
    # The phrase a person actually used ("after the holidays"). Kept as evidence
    # beside the resolved value; Daymark never interprets it.
    expression: str | None = Field(default=None, max_length=200)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError("unknown IANA timezone") from e
        return value

    @field_validator("at")
    @classmethod
    def valid_instant(cls, value):
        return aware(value) if value else None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.date is None) == (self.at is None):
            raise ValueError("provide exactly one of date or at")
        return self

    def local(self) -> datetime:
        zone = ZoneInfo(self.timezone)
        return (
            self.at.astimezone(zone)
            if self.at
            else datetime.combine(self.date, datetime.min.time(), zone)
        )

    def is_before(self, now: datetime) -> bool:
        now = aware(now)
        return (
            self.date < now.astimezone(ZoneInfo(self.timezone)).date()
            if self.date
            else (self.at.astimezone(UTC) < now.astimezone(UTC))
        )


def day_offset(temporal, now: datetime) -> int:
    """Whole local days from today, in the recorded temporal value's own zone."""
    value = Temporal.model_validate(temporal)
    return (value.local().date() - now.astimezone(ZoneInfo(value.timezone)).date()).days


def start_has_arrived(start, now: datetime) -> bool:
    """An unset start imposes no gate. A recorded civil date opens at local midnight."""
    if start is None:
        return True
    value = Temporal.model_validate(start)
    if value.date:
        return day_offset(value, now) <= 0
    return value.at.astimezone(UTC) <= now.astimezone(UTC)


_WEEKDAYS = {"MO", "TU", "WE", "TH", "FR", "SA", "SU"}
_SELECTOR_RANGES = {
    "BYMONTH": (1, 12),
    "BYMONTHDAY": (-31, 31),
    "BYYEARDAY": (-366, 366),
    "BYWEEKNO": (-53, 53),
    "BYSETPOS": (-366, 366),
}
_SEARCH_SPAN = timedelta(days=146097)  # One complete 400-year Gregorian cycle.


def _until(value: str) -> datetime:
    formats = {8: "%Y%m%d", 15: "%Y%m%dT%H%M%S", 16: "%Y%m%dT%H%M%SZ"}
    if not re.fullmatch(r"[0-9]{8}(?:T[0-9]{6}Z?)?", value):
        raise ValueError("UNTIL must be a local date/time or UTC date/time")
    result = datetime.strptime(value, formats[len(value)])
    return result.replace(tzinfo=UTC) if value.endswith("Z") else result


class Recurrence(Model):
    """A bounded calendar RRULE in its governing zone.

    V1 accepts daily through yearly frequencies and calendar BY selectors,
    excluding subday expansion. INTERVAL is 1..10,000; COUNT is 1..1,000,000.
    The materializer increments occurrence_index for each actual successor.
    """

    rule: str = Field(min_length=1, max_length=500)
    mode: Literal["fixed", "after_completion"] = "fixed"
    timezone: str = "UTC"
    anchor: Temporal
    # Store carries this actual occurrence budget across completion-based copies.
    # The original occurrence is zero; elapsed days never consume this budget.
    occurrence_index: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        return Temporal.valid_zone(value)

    @field_validator("rule")
    @classmethod
    def safe_rule(cls, value):
        # One bounded RFC 5545 recurrence rule; no injected DTSTART/RDATE sets.
        text = value.removeprefix("RRULE:")
        if any(c in text for c in "\r\n") or len(text.split(";")) > 16:
            raise ValueError("provide a single bounded RRULE")
        pairs = {}
        allowed = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST", *_SELECTOR_RANGES}
        for part in text.split(";"):
            if part.count("=") != 1:
                raise ValueError("each RRULE part requires one key and value")
            key, item = part.split("=")
            if key in pairs or key not in allowed:
                raise ValueError("duplicate or unsupported RRULE part")
            pairs[key] = item
        if pairs.get("FREQ") not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
            raise ValueError("v1 recurrence supports DAILY/WEEKLY/MONTHLY/YEARLY")
        if "COUNT" in pairs and "UNTIL" in pairs:
            raise ValueError("COUNT and UNTIL are mutually exclusive")
        for key, maximum in [("INTERVAL", 10_000), ("COUNT", 1_000_000)]:
            if key in pairs and (
                not re.fullmatch(r"[0-9]{1,7}", pairs[key]) or not 1 <= int(pairs[key]) <= maximum
            ):
                raise ValueError(f"{key} must be between 1 and {maximum}")
        for key, (minimum, maximum) in _SELECTOR_RANGES.items():
            if key in pairs:
                for item in pairs[key].split(","):
                    if (
                        not re.fullmatch(r"[+-]?[0-9]{1,3}", item)
                        or not minimum <= int(item) <= maximum
                        or int(item) == 0
                    ):
                        raise ValueError(f"invalid {key} selector")
        if "BYDAY" in pairs:
            for item in pairs["BYDAY"].split(","):
                match = re.fullmatch(r"([+-]?[0-9]{1,2})?(MO|TU|WE|TH|FR|SA|SU)", item)
                if not match or (
                    match[1]
                    and (
                        pairs["FREQ"] not in {"MONTHLY", "YEARLY"}
                        or not 1 <= abs(int(match[1])) <= 53
                    )
                ):
                    raise ValueError("invalid BYDAY selector")
        if "WKST" in pairs and pairs["WKST"] not in _WEEKDAYS:
            raise ValueError("invalid week start")
        if "BYSETPOS" in pairs:
            if not ({"BYDAY", "BYMONTH", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO"} & pairs.keys()):
                raise ValueError("BYSETPOS requires another BY selector")
            maximum = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 31, "YEARLY": 366}[pairs["FREQ"]]
            if any(abs(int(item)) > maximum for item in pairs["BYSETPOS"].split(",")):
                raise ValueError("BYSETPOS exceeds candidates per calendar period")
        if "UNTIL" in pairs:
            _until(pairs["UNTIL"])
        # Validate parser compatibility without mixing a UTC UNTIL and dummy naive DTSTART.
        body = ";".join(f"{key}={item}" for key, item in pairs.items() if key != "UNTIL")
        rrulestr(body, dtstart=datetime(2000, 1, 1))
        return text

    @model_validator(mode="after")
    def same_zone(self):
        if self.anchor.timezone != self.timezone:
            raise ValueError("anchor and recurrence timezone must match")
        return self


def recurrence_date_field(item):
    """The date advanced when a repeating task materializes its next occurrence."""
    return "deadline" if item["deadline"] and not item["planned"] else "planned"


def next_occurrence(recurrence: Recurrence, current: Temporal, completed_at: datetime):
    """Next local slot; gaps advance, overlaps use first fold, endings stay finite.

    Search is limited to 400 Gregorian years each of catch-up and lookahead.
    Reaching a search limit raises recurrence_limit; it does not end the series.
    Completion-based COUNT uses occurrence_index, persisted by the materializer.
    """
    return _calendar_slot(recurrence, current, completed_at, mode=recurrence.mode)


def first_occurrence(recurrence: Recurrence):
    """First matching slot on or after an implicit starting day, within the rule's limits."""
    return _calendar_slot(recurrence, recurrence.anchor, None, mode="initial")


def _calendar_slot(recurrence, current, completed_at, *, mode):
    zone = ZoneInfo(recurrence.timezone)
    anchor = recurrence.anchor.local().replace(tzinfo=None)
    cursor = current.local().astimezone(zone).replace(tzinfo=None)
    parts = dict(part.split("=", 1) for part in recurrence.rule.split(";"))
    count = int(parts.pop("COUNT")) if "COUNT" in parts else None
    ending = _until(parts.pop("UNTIL")) if "UNTIL" in parts else None
    if mode != "initial" and count == 1:
        return None  # The explicitly captured occurrence consumes the first place.
    if mode == "after_completion":
        if count is not None and recurrence.occurrence_index + 1 >= count:
            return None
        anchor = aware(completed_at).astimezone(zone).replace(tzinfo=None)
        cursor = anchor
    if abs(cursor - anchor) > _SEARCH_SPAN:
        raise DomainError("recurrence_limit", "recurrence catch-up exceeds 400 years")
    limit = cursor + min(_SEARCH_SPAN, datetime.max - cursor)
    artificial_limit = True
    if ending is not None:
        local_end = ending.astimezone(zone).replace(tzinfo=None) if ending.tzinfo else ending
        # UTC endings inside the second fold must retain an earlier first-fold slot.
        if ending.tzinfo:
            local_end += min(timedelta(days=1), datetime.max - local_end)
        if local_end <= limit:
            limit, artificial_limit = local_end, False
    body = ";".join(f"{key}={item}" for key, item in parts.items())
    rule = rrulestr(body, dtstart=anchor).replace(until=limit)
    following = None
    instant_cursor = completed_at if mode == "after_completion" else current.at
    for ordinal, candidate in enumerate(rule, start=1):
        if mode == "fixed" and count is not None and ordinal == 1 and candidate > anchor:
            # An explicit first day may fall outside a BY selector. Its stored
            # round already used one place before the first matching date.
            count -= 1
        if mode == "fixed" and count is not None and ordinal > count:
            return None
        if candidate > cursor or (mode == "initial" and candidate == cursor):
            local = candidate.replace(tzinfo=zone, fold=0)
            if not datetime_exists(local):
                local = resolve_imaginary(local)
            # A later wall time can still be an earlier instant in the second fold.
            if mode == "initial" or instant_cursor is None or local.astimezone(UTC) > aware(instant_cursor).astimezone(
                UTC
            ):
                following = local
                break
        if mode == "fixed" and count == ordinal:
            return None
    if following is None:
        if artificial_limit and limit < datetime.max:
            raise DomainError("recurrence_limit", "no recurrence found within 400-year lookahead")
        return None
    local = following
    if ending is not None:
        comparable = local.astimezone(UTC) if ending.tzinfo else local.replace(tzinfo=None)
        if comparable > ending:
            return None
    return (
        Temporal(date=local.date(), timezone=recurrence.timezone)
        if current.date
        else Temporal(at=local, timezone=recurrence.timezone)
    )


class SourceRef(Model):
    system: str = Field(min_length=1, max_length=100)
    kind: str = Field(min_length=1, max_length=100)
    id: str = Field(min_length=1, max_length=500)


    @classmethod
    def parse_ref(cls, value):
        """Accept an exact source triple, or its CLI system:kind:id spelling."""
        if isinstance(value, str):
            parts = value.split(":", 2)
            if len(parts) != 3:
                raise DomainError("invalid", "Source must be system:kind:id")
            value = dict(zip(("system", "kind", "id"), parts))
        try:
            return cls.model_validate(value)
        except ValueError:
            raise DomainError("invalid", "Source needs a system, kind and ID within their length limits") from None


class CheckItem(Model):
    id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=2000)
    completed: bool = False


class Note(Model):
    """One append-only progress or context entry; the working memory of a task."""

    id: str = Field(min_length=1, max_length=128)
    at: datetime
    author: str | None = Field(default=None, max_length=200)
    text: str = Field(min_length=1, max_length=10000)

    @field_validator("at")
    @classmethod
    def valid_instant(cls, value):
        return aware(value)


class WaitingDetail(Model):
    """Structured follow-through metadata for a waiting task (K4)."""

    asked_on: Temporal | None = None
    next_nudge: Temporal | None = None
    nudge_count: int = Field(default=0, ge=0, le=1000)


class BankState(Model):
    """A banked task: low-priority work that waits invisibly until spare capacity or a change.

    The record is the disposition. A banked task is parked, and the kernel drops
    this record the moment the task leaves ``parked``. ``watching`` is the state
    of each linked record (what it depends on, advances, or was banked about) when
    the task was banked or last kept; a difference from it is a reason to look
    again. There is no default timer.
    """

    since: datetime
    recheck_after: Temporal | None = None
    about: list[str] = Field(default_factory=list, max_length=20)
    watching: dict[str, str] = Field(default_factory=dict, max_length=100)
    checked_at: datetime | None = None

    @field_validator("since", "checked_at")
    @classmethod
    def valid_instant(cls, value):
        return aware(value) if value is not None else value


# Metadata key on a proposal asking to close a task as no longer needed.
OBVIATE_METADATA = "bank.obviate"
# The one grant scope only a person may issue (amends decision A30).
OBVIATE_SCOPE = "bank.obviate"
# What makes an actor who it is; changed only by the identify action (decision A30).
ACTOR_IDENTITY = ("actor_type", "title", "messaging_principal", "aliases")


class PriorState(Model):
    """What a task was before it was obviated, so reopening puts it back where it was."""

    status: Literal["open", "waiting", "parked"]
    bank: BankState | None = None
    waiting_on: str | None = Field(default=None, max_length=500)
    waiting_detail: WaitingDetail | None = None


class Obviation(Model):
    """Why a cancelled task was no longer needed: the structured reason and what made it so."""

    reason: Literal["obviated"] = "obviated"
    # A Daymark ID, or a URI such as a commit or message.
    by: str = Field(min_length=1, max_length=2000)
    evidence: str = Field(min_length=1, max_length=10000)
    # Who closed it, stamped by the kernel; and who proposed it when a decider accepted.
    by_actor: str | None = Field(default=None, max_length=200)
    proposed_by: str | None = Field(default=None, max_length=200)
    at: datetime
    # Absent on records written before 0.12.1; reopening those gives plain open work.
    prior: PriorState | None = None

    @field_validator("by", "evidence")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("an obviation needs a link and evidence")
        return value

    @field_validator("at")
    @classmethod
    def valid_instant(cls, value):
        return aware(value)


COLORS = (
    "black", "grey", "light-violet", "violet", "blue", "light-blue", "yellow", "orange",
    "green", "light-green", "light-red", "red", "white",
)  # fmt: skip
SLUG = r"^[a-z0-9][a-z0-9_-]*$"


class Stage(Model):
    """One column of a project's board. ``status`` is the lifecycle status a task takes there."""

    id: str = Field(min_length=1, max_length=64, pattern=SLUG)
    label: str = Field(min_length=1, max_length=200)
    status: Literal["open", "waiting", "parked", "completed", "cancelled"]
    color: Literal[COLORS] | None = None  # type: ignore[valid-type]


# Custom number values: integers are kept exact within this bound (the largest
# integer a double, and so JSON readers in most languages, hold exactly); other
# numbers must be finite floats.
MAX_EXACT = 2**53 - 1


def plain_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return -MAX_EXACT <= value <= MAX_EXACT
    return isinstance(value, float) and math.isfinite(value)


def _plain_value(value) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return plain_number(value)
    if isinstance(value, str):
        return len(value) <= 10_000
    if isinstance(value, list):
        return len(value) <= 100 and all(isinstance(x, str) and len(x) <= 200 for x in value)
    return False


class ItemType(Model):
    """A kind of item a project uses. A container (an epic) is expected to have children."""

    id: str = Field(min_length=1, max_length=64, pattern=SLUG)
    label: str = Field(min_length=1, max_length=200)
    color: Literal[COLORS] | None = None  # type: ignore[valid-type]
    container: bool = False


class Option(Model):
    id: str = Field(min_length=1, max_length=64, pattern=SLUG)
    label: str = Field(min_length=1, max_length=200)
    color: Literal[COLORS] | None = None  # type: ignore[valid-type]


FIELD_TYPES = ("text", "number", "option", "options", "date", "bool", "person", "url")


class FieldDef(Model):
    """A typed field a project declares for its tasks."""

    id: str = Field(min_length=1, max_length=64, pattern=SLUG)
    label: str = Field(min_length=1, max_length=200)
    type: Literal[FIELD_TYPES]  # type: ignore[valid-type]
    options: list[Option] = Field(default_factory=list, max_length=100)
    unit: str | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def coherent(self):
        if self.options and self.type not in {"option", "options"}:
            raise ValueError("only option fields have options")
        if len({o.id for o in self.options}) != len(self.options):
            raise ValueError("option ids must be unique")
        if self.unit and self.type != "number":
            raise ValueError("only number fields have a unit")
        return self


class Measure(Model):
    """One number a goal is judged by, kept by hand: no formula, no history."""

    label: str = Field(min_length=1, max_length=200)
    target: float
    current: float | None = None
    unit: str | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("target", "current")
    @classmethod
    def finite(cls, value):
        if value is not None and not math.isfinite(value):
            raise ValueError("a measure is a finite number")
        return value


class Entity(Model):
    id: str = Field(min_length=1, max_length=128)
    workspace: str = Field(min_length=1, max_length=128)
    kind: Literal[
        "task",
        "project",
        "goal",
        "person",
        "principal",
        "actor",
        "day",
        "label",
        "context",
        "filter",
        "reminder",
        "memory",
        "condition",
    ]
    version: int = Field(default=1, ge=1)
    title: str = Field(default="", max_length=2000)
    # "proposed" is a suggestion awaiting a person's accept or dismiss; it is
    # never ready work and never fires reminders. "parked" is intentionally shelved.
    status: Literal["proposed", "open", "waiting", "parked", "completed", "cancelled"] = "open"
    archived: bool = False
    # 0 is unset; 1 is most important and 4 least (the iCalendar convention).
    priority: int = Field(default=0, ge=0, le=4)
    description: str = Field(default="", max_length=100000)
    assignee_id: str | None = None
    # The actor doing the work when distinct from the accountable assignee. Tasks only.
    delegate_id: str | None = None
    beneficiary_ids: list[str] = Field(default_factory=list, max_length=100)
    # Actor directory fields (kind="actor" only): role, aliases and messaging principal.
    actor_type: Literal["person", "agent", "service"] | None = None
    aliases: list[str] = Field(default_factory=list, max_length=50)
    messaging_principal: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: str | None = None
    project_id: str | None = None
    goal_id: str | None = None
    label_ids: list[str] = Field(default_factory=list, max_length=100)
    context_ids: list[str] = Field(default_factory=list, max_length=100)
    depends_on: list[str] = Field(default_factory=list, max_length=100)
    checklist: list[CheckItem] = Field(default_factory=list, max_length=1000)
    notes: list[Note] = Field(default_factory=list, max_length=1000)
    # Who or what an open item is waiting on; free text, never a permission grant.
    waiting_on: str | None = Field(default=None, max_length=500)
    # Structured waiting-for detail (asked_on, next_nudge, nudge_count). Tasks only.
    waiting_detail: WaitingDetail | None = None
    # Parked and banked: low-priority work that is out of every view until picked,
    # rechecked or resumed. Tasks only; present only while parked.
    bank: BankState | None = None
    # Why a task was cancelled as no longer needed. Tasks only; present only while cancelled.
    obviated: Obviation | None = None
    estimate_minutes: int | None = Field(default=None, ge=1, le=525_600)
    # Recorded actual effort beside estimate_minutes. Tasks only.
    actual_duration_minutes: int | None = Field(default=None, ge=1, le=525_600)
    # Day record fields (kind="day" only): civil date, daily capacity, and planned tasks.
    day_date: Date | None = None
    capacity_minutes: int | None = Field(default=None, ge=0, le=1440)
    planned_task_ids: list[str] = Field(default_factory=list, max_length=200)
    # Whose move it is: the person does it, the person must answer or decide,
    # or an agent may carry it out. Unset means not yet decided; never inferred.
    next_move: Literal["person", "answer", "agent"] | None = None
    # A place on the person's own short list, lowest first. It is their ordering,
    # set by hand; it is not a date or a priority and is never inferred.
    focus: int | None = Field(default=None, ge=1, le=1_000_000_000)
    # Which part of a life this belongs to ("household", "studio"). A filter
    # within a workspace, not a boundary: only a workspace isolates.
    scope: str | None = Field(
        default=None, min_length=1, max_length=100, pattern=r"^[a-z0-9][a-z0-9._-]*$"
    )
    # A project's workflow, in board order. Empty means the defaults derived from
    # status (see plans.DEFAULT_STAGES). Projects only.
    stages: list[Stage] = Field(default_factory=list, max_length=30)
    # Where a task sits on its project's board. Unset means the project's first
    # stage for the task's status. Lifecycle status stays the truth for readiness.
    stage: str | None = Field(default=None, min_length=1, max_length=64, pattern=SLUG)
    # A task's place in its project's manual order: a fractional-index key, compared
    # as plain text. Unset sorts after every ranked task, oldest first.
    rank: str | None = Field(default=None, min_length=1, max_length=1000)
    # A marker on a task, dated by its own temporal fields.
    milestone: bool = False
    # The milestone task this task's work counts toward, in the same project.
    milestone_id: str | None = None
    # A project's optional item types ("epic", "bug"), and its own typed fields.
    types: list[ItemType] = Field(default_factory=list, max_length=20)
    fields: list[FieldDef] = Field(default_factory=list, max_length=50)
    # A task's type, one of its project's types, and its custom field values by
    # field id. Values are checked against the project when they are written.
    type: str | None = Field(default=None, min_length=1, max_length=64, pattern=SLUG)
    values: dict[str, Any] = Field(default_factory=dict, max_length=50)
    # A condition is something that has to be true for a goal to be reached. It is a
    # state of the world, judged from evidence, not an action that gets ticked off.
    # Its status follows from this: "met" reads as completed, anything else as open,
    # so whatever depends on a condition waits until it is met.
    condition: Literal["met", "partly_met", "unmet", "unknown"] | None = None
    # The conditions a task is meant to move toward being met.
    advances: list[str] = Field(default_factory=list, max_length=50)
    # A goal's optional single measure: where it stands against a target.
    measure: Measure | None = None
    # The system that owns and rewrites this project (for example "ledger"). Tools that
    # edit plans treat such a project as read-only. Daymark itself still accepts writes.
    managed_by: str | None = Field(default=None, min_length=1, max_length=100, pattern=SLUG)
    # An expiring working claim. It is advisory coordination, not authorization.
    claimed_by: str | None = Field(default=None, min_length=1, max_length=200)
    claim_until: datetime | None = None
    deadline: Temporal | None = None
    planned: Temporal | None = None
    earliest_start: Temporal | None = None
    latest_target: Temporal | None = None
    recurrence: Recurrence | None = None
    series_id: str | None = None
    occurrence_key: str | None = None
    source_refs: list[SourceRef] = Field(default_factory=list, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict)
    filter: dict[str, Any] | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    task_id: str | None = None
    scheduled_at: datetime | None = None
    channel: str = Field(default="recording", max_length=100)
    recipient_id: str | None = None
    reminder_state: Literal[
        "pending",
        "leased",
        "delivered",
        "snoozed",
        "dismissed",
        "acknowledged",
        "cancelled",
        "failed",
    ] = "pending"
    attempts: int = Field(default=0, ge=0)
    retry_at: datetime | None = None
    lease_owner: str | None = None
    lease_token: str | None = None
    lease_until: datetime | None = None
    delivery_key: str | None = None
    error: str | None = None

    @field_validator("rank")
    @classmethod
    def valid_rank(cls, value):
        if value is None:
            return value
        from .ranks import valid_rank  # Lazy: this module also loads on its own.

        if not valid_rank(value):
            raise ValueError("invalid order key")
        return value

    @field_validator(
        "created_at",
        "updated_at",
        "completed_at",
        "scheduled_at",
        "retry_at",
        "lease_until",
        "claim_until",
    )
    @classmethod
    def valid_instant(cls, value):
        return aware(value) if value else None

    @model_validator(mode="after")
    def valid_semantics(self):
        if self.kind == "reminder" and (not self.scheduled_at or not self.recipient_id):
            raise ValueError("reminder requires scheduled_at and recipient_id")
        if self.kind != "reminder" and (self.task_id or self.scheduled_at):
            raise ValueError("delivery fields require kind=reminder")
        # A civil earliest start begins its local day; a civil latest target
        # includes its whole local day. Exact latest instants remain inclusive.
        # Reuse civil lateness rather than turning a target date into midnight.
        earliest, latest = self.earliest_start, self.latest_target
        if earliest and latest and latest.is_before(earliest.local()):
            raise ValueError("earliest_start exceeds latest_target")
        if len({i.id for i in self.checklist}) != len(self.checklist):
            raise ValueError("checklist ids must be unique")
        if len({i.id for i in self.notes}) != len(self.notes):
            raise ValueError("note ids must be unique")
        if (self.claimed_by is None) != (self.claim_until is None):
            raise ValueError("claimed_by and claim_until are set together")
        if self.kind == "filter" and self.filter is None:
            raise ValueError("saved filter requires filter AST")
        if self.kind != "project" and (self.stages or self.managed_by or self.types or self.fields):
            raise ValueError("stages, types, fields and managed_by belong to projects")
        if self.kind != "task" and (
            self.stage
            or self.rank
            or self.milestone
            or self.type
            or self.values
            or self.milestone_id
            or self.delegate_id is not None
            or self.actual_duration_minutes is not None
            or self.waiting_detail is not None
            or self.bank is not None
            or self.obviated is not None
        ):
            raise ValueError(
                "stage, rank, type, values, delegate_id, actual_duration_minutes, waiting_detail, bank, obviated and milestones belong to tasks"
            )
        if (self.kind == "day") != (self.day_date is not None):
            raise ValueError("a day record, and only a day record, has a day_date")
        if self.kind != "day" and (self.capacity_minutes is not None or self.planned_task_ids):
            raise ValueError("capacity_minutes and planned_task_ids belong to day records")
        if (self.kind == "actor") != (self.actor_type is not None):
            raise ValueError("an actor, and only an actor, has an actor_type")
        if self.kind != "actor" and (self.aliases or self.messaging_principal is not None):
            raise ValueError("aliases and messaging_principal belong to actors")
        if self.aliases:
            cleaned = [a.strip() for a in self.aliases]
            if any(not a or len(a) > 100 for a in cleaned):
                raise ValueError("each alias is 1 to 100 non-blank characters")
            if len({a.casefold() for a in cleaned}) != len(cleaned):
                raise ValueError("actor aliases must be unique")
            self.aliases = cleaned
        if self.kind != "goal" and self.measure is not None:
            raise ValueError("a measure belongs to a goal")
        if (self.kind == "condition") != (self.condition is not None):
            raise ValueError("a condition, and only a condition, has a condition state")
        if self.kind == "condition":
            if not self.goal_id:
                raise ValueError("a condition belongs to a goal")
            if self.recurrence:
                raise ValueError("a condition does not repeat")
            follows = "completed" if self.condition == "met" else "open"
            if self.status not in (follows, "cancelled"):
                raise ValueError("a condition's status follows its state")
        if self.kind != "task" and self.advances:
            raise ValueError("only a task advances conditions")
        for name, items in (("type", self.types), ("field", self.fields)):
            if len({x.id for x in items}) != len(items):
                raise ValueError(f"{name} ids must be unique")
        for key, value in self.values.items():
            if not re.fullmatch(SLUG, key) or len(key) > 64:
                raise ValueError("value keys are field ids")
            if not _plain_value(value):
                raise ValueError("a value is text, a number, true or false, or a list of text")
        if self.stage and not self.project_id:
            raise ValueError("a stage requires a project")
        if self.stages:
            if len({s.id for s in self.stages}) != len(self.stages):
                raise ValueError("stage ids must be unique")
            if not {"open", "completed"} <= {s.status for s in self.stages}:
                raise ValueError("stages need at least one open and one completed stage")
        return self


def utcnow():
    return datetime.now(UTC)


def normalize_now(now=None):
    if isinstance(now, str):
        now = datetime.fromisoformat(now)
    return aware(now or utcnow()).astimezone(UTC)


def retry_delay(attempts: int):
    return timedelta(seconds=min(3600, 2 ** min(attempts, 12)))


# K1: Explicit per-kind field ownership over the shared base, separating reminder
# delivery state from ordinary task/project/actor/day shapes.
ENTITY_BASE_FIELDS: frozenset[str] = frozenset({
    "id", "workspace", "kind", "version", "title", "status", "archived",
    "description", "scope", "source_refs", "metadata", "notes",
    "created_at", "updated_at", "completed_at",
})
REMINDER_DELIVERY_FIELDS: frozenset[str] = frozenset({
    "task_id", "scheduled_at", "channel", "recipient_id", "reminder_state",
    "attempts", "retry_at", "lease_owner", "lease_token", "lease_until",
    "delivery_key", "error",
})
KIND_FIELDS: dict[str, frozenset[str]] = {
    "task": ENTITY_BASE_FIELDS | {
        "priority", "assignee_id", "delegate_id", "beneficiary_ids", "parent_id",
        "project_id", "goal_id", "label_ids", "context_ids", "depends_on",
        "checklist", "waiting_on", "waiting_detail", "bank", "obviated",
        "estimate_minutes", "actual_duration_minutes", "next_move", "focus", "stage", "rank",
        "milestone", "milestone_id", "type", "values", "advances",
        "claimed_by", "claim_until", "deadline", "planned", "earliest_start",
        "latest_target", "recurrence", "series_id", "occurrence_key",
    },
    "project": ENTITY_BASE_FIELDS | {
        "priority", "assignee_id", "beneficiary_ids", "parent_id", "goal_id",
        "label_ids", "context_ids", "stages", "types", "fields", "managed_by",
        "deadline", "planned", "earliest_start", "latest_target",
    },
    "goal": ENTITY_BASE_FIELDS | {
        "priority", "assignee_id", "beneficiary_ids", "parent_id", "label_ids",
        "context_ids", "measure", "deadline", "planned", "earliest_start",
        "latest_target",
    },
    "condition": ENTITY_BASE_FIELDS | {"goal_id", "depends_on", "condition"},
    "actor": ENTITY_BASE_FIELDS | {"actor_type", "aliases", "messaging_principal"},
    "day": ENTITY_BASE_FIELDS | {"day_date", "capacity_minutes", "planned_task_ids"},
    "reminder": ENTITY_BASE_FIELDS | REMINDER_DELIVERY_FIELDS,
    "filter": ENTITY_BASE_FIELDS | {"filter"},
    "person": ENTITY_BASE_FIELDS,
    "principal": ENTITY_BASE_FIELDS,
    "label": ENTITY_BASE_FIELDS,
    "context": ENTITY_BASE_FIELDS,
    "memory": ENTITY_BASE_FIELDS,
}


def entity_shape(kind: str) -> frozenset[str]:
    """Return the fields owned by one entity kind."""
    if kind not in KIND_FIELDS:
        raise DomainError("invalid", f"Unknown entity kind: {kind}")
    return KIND_FIELDS[kind]
