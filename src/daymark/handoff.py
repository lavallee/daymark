"""Derived, read-only project handoff and steering view.

Reads only Daymark's existing public records, event history, and local seen
marks. Writes nothing and adds no schema fields.

For a receiver (such as an agent picking up work), surfaces changed steering
instructions (priority changes, guidance notes, reassignments, answered
questions, or instructions revised after prior acknowledgement) ahead of
routine work. For a person or lead, surfaces unanswered questions, unpicked-up
steering instructions, and pending proposals while distinguishing ``seen`` from
``answered`` or ``picked_up``.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from . import coordination, plans, views
from .cursors import cursor_number
from .errors import ClientError, DomainError
from .models import normalize_now

EVENT_SCAN_LIMIT = 5000
_NOTE_PREVIEW_LIMIT = 240
_STEERING_FIELDS = (
    "priority",
    "title",
    "description",
    "assignee_id",
    "delegate_id",
    "status",
    "next_move",
    "stage",
    "deadline",
    "planned",
    "earliest_start",
    "latest_target",
    "waiting_on",
    "focus",
    "scope",
)
_CLOSED_STATUSES = frozenset({"completed", "cancelled"})


def _clip_note_text(text: str) -> tuple[str, bool]:
    if len(text) <= _NOTE_PREVIEW_LIMIT:
        return text, False
    return text[:_NOTE_PREVIEW_LIMIT], True


def _actor_directory(tasks) -> dict[str, set[str]]:
    """Build a lookup from any known spelling to the full set of names for that actor."""
    groups: dict[str, set[str]] = {}
    try:
        actors = tasks.engine.list(*tasks._ws, kind="actor")
    except (DomainError, ClientError):
        actors = []
    for entity in actors:
        if entity.get("archived"):
            continue
        names = {entity["id"], *(entity.get("aliases") or ())}
        if entity.get("messaging_principal"):
            names.add(entity["messaging_principal"])
        for spelling in names:
            groups[spelling] = names
    return groups


def _names_for(actor: str | None, groups: dict[str, set[str]]) -> set[str]:
    if not actor:
        return set()
    return groups.get(actor, {actor})


def _actor_is_person(actor_id: str | None, actor_kinds: dict[str, str]) -> bool:
    return bool(actor_id and actor_kinds.get(actor_id) == "person")


def _seen_cursor_for(tasks, actor: str | None, groups: dict[str, set[str]]) -> int | None:
    if not actor or not tasks._ws:
        return None
    names = _names_for(actor, groups)
    return max(tasks.seen(name) for name in names)


def _scan_events(tasks, *, project: str | None) -> tuple[list[dict], int, bool]:
    """Read up to the most recent EVENT_SCAN_LIMIT workspace events in ascending order.

    Returns ``(events, head_cursor, history_truncated)``. Uses only public
    ``head`` and ``events`` reads so it works inside local ``read_snapshot()``
    and over HTTP ``Client``.
    """
    head = tasks.engine.head(*tasks._ws)
    limit = max(1, EVENT_SCAN_LIMIT)
    start_after = max(0, head - limit)
    events: list[dict] = []
    after = start_after
    while len(events) < limit and after < head:
        batch_limit = min(500, limit - len(events))
        page = (
            tasks.engine.events(*tasks._ws, after=after, limit=batch_limit, project=project)
            if project is not None
            else tasks.engine.events(*tasks._ws, after=after, limit=batch_limit)
        )
        if not page:
            break
        events.extend(page)
        after = page[-1]["seq"]
        if len(page) < batch_limit or after >= head:
            break
    if events and events[-1]["seq"] > head:
        head = events[-1]["seq"]
    truncated = False
    if start_after > 0:
        probe = (
            tasks.engine.events(*tasks._ws, after=0, limit=1, project=project)
            if project is not None
            else tasks.engine.events(*tasks._ws, after=0, limit=1)
        )
        truncated = bool(probe and probe[0]["seq"] <= start_after)
    return events, head, truncated


def _changed_steering_fields(before: dict | None, after: dict | None) -> list[str]:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    return [field for field in _STEERING_FIELDS if before.get(field) != after.get(field)]


def _added_notes(before: dict | None, after: dict | None) -> list[dict]:
    if not isinstance(after, dict):
        return []
    after_notes = after.get("notes") or []
    before_count = len((before or {}).get("notes") or []) if isinstance(before, dict) else 0
    if len(after_notes) <= before_count:
        return []
    return list(after_notes[before_count:])


def _event_summary(event: dict) -> dict:
    return {
        "seq": event["seq"],
        "action": event["action"],
        "actor": event.get("actor"),
        "operation_id": event.get("operation_id"),
        "at": event.get("created_at"),
    }


def _note_record(note: dict, *, seq: int | None = None, operation_id: str | None = None) -> dict:
    text, truncated = _clip_note_text(note.get("text") or "")
    out = {
        "id": note.get("id"),
        "author": note.get("author"),
        "at": note.get("at"),
        "text": text,
        "seq": seq,
        "operation_id": operation_id,
    }
    if truncated:
        out["truncated"] = True
    return out


def _steering_event_info(
    event: dict,
    *,
    receiver_names: set[str],
    viewer_names: set[str],
) -> dict | None:
    """Classify an event as a steering/instruction change, or return None."""
    actor = event.get("actor")
    action = event["action"]
    before = event.get("before_data")
    after = event.get("after_data")

    # Events written by the designated receiver are pickup/progress, not steering.
    if receiver_names and actor in receiver_names:
        return None

    signals: list[str] = []
    changed: list[str] = []
    priority_change: dict[str, Any] | None = None

    if action == "note":
        added = _added_notes(before, after)
        text = added[-1].get("text") or "" if added else ""
        if text.startswith("Question for "):
            return None
        if text.startswith("Answer from "):
            signals.append("question_answered")
            changed.append("question_answer")
        else:
            signals.append("guidance_note")
            changed.append("note")
    elif action == "create":
        if not isinstance(after, dict):
            return None
        if after.get("notes"):
            signals.append("guidance_note")
            changed.append("note")
        if after.get("priority"):
            signals.append("priority_set")
            changed.append("priority")
            priority_change = {"from": 0, "to": after["priority"]}
        if after.get("focus") is not None:
            signals.append("focus_set")
            changed.append("focus")
        if after.get("delegate_id") or (after.get("assignee_id") and after["assignee_id"] != actor):
            signals.append("assigned_steering")
            if after.get("delegate_id"):
                changed.append("delegate_id")
            if after.get("assignee_id") and after["assignee_id"] != actor:
                changed.append("assignee_id")
        if not signals:
            return None
    elif action == "update":
        fields = _changed_steering_fields(before, after)
        before_q = ((before or {}).get("metadata") or {}).get(coordination.QUESTION)
        after_q = ((after or {}).get("metadata") or {}).get(coordination.QUESTION)
        q_answered = (
            isinstance(after_q, dict)
            and "answer" in after_q
            and (not isinstance(before_q, dict) or "answer" not in before_q)
        )
        q_asked = (
            isinstance(after_q, dict)
            and "answer" not in after_q
            and after_q != before_q
        )
        if q_answered:
            signals.append("question_answered")
            changed.append("question_answer")
            # Restoring next_move and handoff assignment is part of answering the question,
            # not an independent steering revision.
            fields = [f for f in fields if f not in ("next_move", "assignee_id", "delegate_id")]
        if q_asked:
            # Asking a question is tracked via the question block, not generic guidance.
            return None
        if fields:
            changed.extend(fields)
            if "priority" in fields:
                signals.append("priority_change")
                priority_change = {"from": (before or {}).get("priority", 0), "to": (after or {}).get("priority", 0)}
            other_fields = [f for f in fields if f != "priority"]
            if other_fields:
                signals.append("instruction_change")
        if not signals:
            return None
    elif action in {"reopen", "accept", "undo"}:
        signals.append("state_change")
        changed.append(action)
    else:
        return None

    # When there is no designated receiver, do not treat the viewer's own edits as
    # incoming steering unless another actor wrote them.
    if not receiver_names and actor in viewer_names:
        return None

    return {
        **_event_summary(event),
        "signals": list(dict.fromkeys(signals)),
        "changed": list(dict.fromkeys(changed)),
        "priority_change": priority_change,
    }


def _is_receiver_pickup_event(
    event: dict,
    *,
    receiver_names: set[str],
    steering_actor_names: set[str],
) -> bool:
    """Whether an event is concrete pickup, acknowledgement, or progress by the receiver."""
    actor = event.get("actor")
    if not actor:
        return False
    action = event["action"]
    if action not in {"claim", "note", "update", "release", "complete", "skip", "cancel"}:
        return False
    if receiver_names:
        return actor in receiver_names
    # Unassigned/shared work: any actor other than the steering author acting on the task.
    return actor not in steering_actor_names


def _resolve_question(
    task: dict,
    workspace: str,
    task_events: list[dict],
    *,
    tasks,
    groups: dict[str, set[str]],
    viewer_names: set[str],
    latest_receiver_seq: int | None,
) -> dict:
    raw = (task.get("metadata") or {}).get(coordination.QUESTION)
    if not isinstance(raw, dict):
        return {"status": "none"}

    qid = raw.get("id")
    asked_seq = None
    asked_op = None
    answered_seq = None
    answered_op = None
    for event in task_events:
        if event["action"] != "update":
            continue
        before_q = ((event.get("before_data") or {}).get("metadata") or {}).get(coordination.QUESTION)
        after_q = ((event.get("after_data") or {}).get("metadata") or {}).get(coordination.QUESTION)
        if not isinstance(after_q, dict) or after_q.get("id") != qid:
            continue
        if (not isinstance(before_q, dict) or before_q.get("id") != qid) and "answer" not in after_q:
            asked_seq = event["seq"]
            asked_op = event.get("operation_id")
        if "answer" in after_q and (not isinstance(before_q, dict) or "answer" not in before_q):
            answered_seq = event["seq"]
            answered_op = event.get("operation_id")

    key = coordination.inbox_question_key(workspace, task["id"], raw)
    recipient = raw.get("to")
    recipient_seen_cursor = _seen_cursor_for(tasks, recipient, groups)
    viewer_seen_cursor = _seen_cursor_for(tasks, next(iter(viewer_names), None), groups)

    if "answer" not in raw:
        seen_by_recipient = (
            recipient_seen_cursor >= asked_seq
            if recipient_seen_cursor is not None and asked_seq is not None
            else None
        )
        seen_by_viewer = (
            viewer_seen_cursor >= asked_seq
            if viewer_seen_cursor is not None and asked_seq is not None
            else None
        )
        out = {
            "status": "open",
            "key": key,
            "to": recipient,
            "by": raw.get("by"),
            "text": raw.get("text"),
            "options": list(raw.get("options") or []),
            "answered": False,
            "seen": seen_by_viewer if recipient in viewer_names else seen_by_recipient,
            "seen_by_recipient": seen_by_recipient,
            "asked_seq": asked_seq,
            "asked_operation_id": asked_op,
        }
        if raw.get("recommend") is not None:
            out["recommend"] = raw["recommend"]
        if raw.get("response_kind"):
            out["response_kind"] = raw["response_kind"]
        if raw.get("intent"):
            out["intent"] = raw["intent"]
        if raw.get("end_state"):
            out["end_state"] = raw["end_state"]
        if raw.get("grant_scope"):
            out["grant_scope"] = raw["grant_scope"]
        return out

    # Answered question: check whether anyone acted after the answer.
    asker = raw.get("by")
    acted_after = (
        latest_receiver_seq is not None and answered_seq is not None and latest_receiver_seq > answered_seq
    )
    if answered_seq is None:
        # Fallback when event history is missing (e.g. synced task).
        unacted = any(coordination.answered_waiting(task, alias) for alias in _names_for(asker, groups))
    else:
        unacted = not acted_after
    status = "answered_unacted" if unacted else "answered_acted"
    asker_seen_cursor = _seen_cursor_for(tasks, asker, groups)
    seen_by_asker = (
        asker_seen_cursor >= answered_seq
        if asker_seen_cursor is not None and answered_seq is not None
        else None
    )
    return {
        "status": status,
        "key": key,
        "to": recipient,
        "by": asker,
        "text": raw.get("text"),
        "options": list(raw.get("options") or []),
        "answered": True,
        "seen": seen_by_asker,
        "seen_by_recipient": True,
        "answer": dict(raw["answer"]),
        "asked_seq": asked_seq,
        "asked_operation_id": asked_op,
        "answered_seq": answered_seq,
        "answered_operation_id": answered_op,
    }


def _evaluate_task(
    task: dict,
    *,
    project: dict | None,
    board: list[dict],
    task_events: list[dict],
    ready_ids: set[str],
    tasks,
    now,
    viewer: str,
    viewer_names: set[str],
    viewer_seen: int | None,
    since: int | None,
    history_truncated: bool,
    groups: dict[str, set[str]],
    actor_kinds: dict[str, str],
) -> dict:
    workspace = tasks.workspace
    lead = project.get("assignee_id") if isinstance(project, dict) else None
    assignee = task.get("assignee_id")
    delegate = task.get("delegate_id")
    accountable = assignee or lead
    accountable_source = "assignee" if assignee else ("project_lead" if lead else None)
    active_holder = views.claim_holder(task, now)
    active_claim = (
        {"owner": active_holder, "until": task["claim_until"]}
        if active_holder
        else None
    )
    move = views.whose_move(task, project=project, now=now)
    resolved_stage = plans.resolve_stage(task, board) if board else None
    stage_id = resolved_stage["id"] if resolved_stage else task.get("stage")

    # Map note IDs to their creating event's (seq, operation_id).
    note_events: dict[str, tuple[int, str | None]] = {}
    for event in task_events:
        for added in _added_notes(event.get("before_data"), event.get("after_data")):
            if added.get("id"):
                note_events[added["id"]] = (event["seq"], event.get("operation_id"))

    latest_event = _event_summary(task_events[-1]) if task_events else None

    # Determine the designated receiver for pickup/progress tracking.
    # Precedence: explicit delegate -> active claimer (if not steering alone) ->
    # explicit assignee (unless move=agent and assignee is a person) -> None (shared queue).
    if delegate:
        receiver = delegate
    elif task.get("next_move") == "person" and accountable:
        receiver = accountable
    elif task.get("next_move") == "agent":
        if active_holder:
            receiver = active_holder
        elif assignee and not _actor_is_person(assignee, actor_kinds):
            receiver = assignee
        else:
            receiver = None
    elif assignee:
        receiver = assignee
    elif active_holder:
        receiver = active_holder
    else:
        receiver = None

    # If the designated receiver is the ONLY writer on the task (self-owned task
    # steered by a person with no delegate), check whether another actor steered it.
    receiver_names = _names_for(receiver, groups)

    # First pass: locate all steering events.
    steering_events: list[dict] = []
    for event in task_events:
        info = _steering_event_info(event, receiver_names=receiver_names, viewer_names=viewer_names)
        if info is not None:
            steering_events.append(info)

    # Special case: assignee is a person who steered their own task with no delegate
    # and next_move != "person" (e.g. a lead creating/steering a task for an agent team
    # to pick up). If no steering was found because receiver == assignee == steerer,
    # check if viewer is a different actor and treat assignee's steering as shared-queue steering.
    if (
        not steering_events
        and receiver
        and not delegate
        and task.get("next_move") != "person"
        and receiver_names
        and viewer_names
        and not (receiver_names & viewer_names)
    ):
        shared_steering = [
            info
            for event in task_events
            if (info := _steering_event_info(event, receiver_names=set(), viewer_names=viewer_names))
            is not None
        ]
        if shared_steering:
            steering_events = shared_steering
            receiver = (
                active_holder
                if active_holder and active_holder not in _names_for(shared_steering[-1].get("actor"), groups)
                else None
            )
            receiver_names = _names_for(receiver, groups)

    latest_steering = steering_events[-1] if steering_events else None
    steering_actor_names = (
        _names_for(latest_steering.get("actor"), groups) if latest_steering else set()
    )

    # Locate receiver pickup/progress events across task history.
    receiver_events = [
        event
        for event in task_events
        if _is_receiver_pickup_event(
            event,
            receiver_names=receiver_names,
            steering_actor_names=steering_actor_names,
        )
    ]
    latest_receiver_event = _event_summary(receiver_events[-1]) if receiver_events else None
    latest_receiver_seq = latest_receiver_event["seq"] if latest_receiver_event else None

    # Question status (may also supply an answered_seq steering trigger).
    question = _resolve_question(
        task,
        workspace,
        task_events,
        tasks=tasks,
        groups=groups,
        viewer_names=viewer_names,
        latest_receiver_seq=latest_receiver_seq,
    )

    # Missing or truncated local history for this task: either no events at all
    # (e.g. sparse sync or untouched since before the scan window), or the scan
    # window started after this task's creation event.
    notes = task.get("notes") or []
    no_task_events = not task_events
    event_history_missing = bool(
        (no_task_events and (notes or task.get("version", 1) > 1 or history_truncated))
        or (history_truncated and task_events and task_events[0]["action"] != "create")
    )

    # Extract latest guidance note (by steerer / non-receiver) and latest receiver note,
    # keeping their append-only note indices for exact ordering when events are absent.
    latest_guidance_note = None
    latest_guidance_idx = -1
    latest_receiver_note = None
    latest_receiver_idx = -1
    raw_q = (task.get("metadata") or {}).get(coordination.QUESTION)
    for idx in range(len(notes) - 1, -1, -1):
        note = notes[idx]
        author = note.get("author")
        seq_op = note_events.get(note.get("id") or "", (None, None))
        is_receiver_author = bool(
            author and (
                (receiver_names and author in receiver_names)
                or (not receiver_names and steering_actor_names and author not in steering_actor_names)
            )
        )
        if is_receiver_author:
            if latest_receiver_note is None and not (note.get("text") or "").startswith("Answer from "):
                latest_receiver_note = _note_record(note, seq=seq_op[0], operation_id=seq_op[1])
                latest_receiver_idx = idx
        else:
            if latest_guidance_note is None and not (
                isinstance(raw_q, dict) and (note.get("text") or "").startswith("Question for ")
            ):
                latest_guidance_note = _note_record(note, seq=seq_op[0], operation_id=seq_op[1])
                latest_guidance_idx = idx

    # Fallback steering detection when this task has no observed events in the window.
    if no_task_events and latest_steering is None and latest_guidance_note is not None:
        latest_steering = {
            "seq": None,
            "action": "note",
            "actor": latest_guidance_note["author"],
            "operation_id": None,
            "at": latest_guidance_note["at"],
            "signals": ["guidance_note"],
            "changed": ["note"],
            "priority_change": None,
        }

    # Determine pickup / acknowledgement state.
    steering_seq = latest_steering["seq"] if latest_steering else None
    answered_unacted = question["status"] == "answered_unacted"
    if (
        answered_unacted
        and question.get("answered_seq") is not None
        and (steering_seq is None or question["answered_seq"] >= steering_seq)
    ):
        steering_seq = question["answered_seq"]
        if latest_steering is None or (latest_steering["seq"] or 0) < question["answered_seq"]:
            latest_steering = {
                "seq": question["answered_seq"],
                "action": "update",
                "actor": (question.get("answer") or {}).get("by"),
                "operation_id": question.get("answered_operation_id"),
                "at": latest_event["at"] if latest_event else task.get("updated_at"),
                "signals": ["question_answered"],
                "changed": ["question_answer"],
                "priority_change": None,
            }

    receiver_seen_cursor = _seen_cursor_for(tasks, receiver, groups) if receiver else None
    seen_by_viewer = (
        viewer_seen >= steering_seq
        if viewer_seen is not None and steering_seq is not None
        else None
    )
    seen_by_receiver = (
        receiver_seen_cursor >= steering_seq
        if receiver_seen_cursor is not None and steering_seq is not None
        else None
    )

    changed_after_ack = False
    picked_up = False
    if latest_steering is None and not answered_unacted:
        if active_claim and (not receiver_names or active_claim["owner"] in receiver_names):
            ack_state = "in_progress"
            picked_up = True
        else:
            ack_state = "routine"
    elif no_task_events:
        # Compare append-only note indices when no events for this task were observed.
        if latest_receiver_idx > latest_guidance_idx and latest_receiver_idx >= 0:
            picked_up = True
            ack_state = "in_progress" if active_claim else "acknowledged"
        elif latest_receiver_idx >= 0 and latest_guidance_idx > latest_receiver_idx:
            changed_after_ack = True
            ack_state = "changed_after_ack"
        else:
            ack_state = "unseen"
    else:
        if latest_receiver_seq is not None and steering_seq is not None and latest_receiver_seq > steering_seq:
            picked_up = True
            ack_state = "in_progress" if active_claim else "acknowledged"
        else:
            pure_answer = bool(
                latest_steering and set(latest_steering["signals"]) == {"question_answered"}
            )
            had_prior_ack = bool(
                (
                    latest_receiver_seq is not None
                    and steering_seq is not None
                    and steering_seq > latest_receiver_seq
                )
                or (
                    event_history_missing
                    and latest_receiver_seq is None
                    and steering_seq is not None
                    and latest_receiver_note is not None
                    and latest_receiver_note.get("seq") is None
                )
            )
            if had_prior_ack and not pure_answer:
                changed_after_ack = True
                ack_state = "changed_after_ack"
            else:
                # Never acknowledged yet (or waiting on pickup of an answer): distinguish seen_only vs unseen.
                effective_seen = seen_by_receiver if receiver else seen_by_viewer
                ack_state = "seen_only" if effective_seen else "unseen"

    # Explicitly distinguish seen from answered:
    # - Open question -> answered is False (even when seen is True).
    # - Otherwise -> answered is True only when the receiver has picked up/acted
    #   after the latest steering/answer (or there is no pending steering).
    answered = not (
        question["status"] == "open"
        or ack_state in {"unseen", "seen_only", "changed_after_ack"}
        or answered_unacted
    )

    # Classify attention reasons and bucket from viewer's perspective.
    attention_reasons: list[str] = []
    viewer_is_question_recipient = question["status"] == "open" and question.get("to") in viewer_names
    viewer_is_question_asker = question["status"] == "answered_unacted" and question.get("by") in viewer_names
    viewer_is_steerer = bool(latest_steering and latest_steering.get("actor") in viewer_names)
    viewer_is_receiver = bool(
        (receiver_names and (receiver_names & viewer_names))
        or (
            not receiver_names
            and task.get("next_move") != "person"
            and not viewer_is_steerer
            and (
                latest_steering is not None
                or answered_unacted
                or task.get("next_move") == "agent"
            )
        )
    )

    needs_instruction_pickup = ack_state in {"unseen", "seen_only", "changed_after_ack"} or answered_unacted
    is_closed = task["status"] in _CLOSED_STATUSES

    if not is_closed:
        if viewer_is_question_recipient:
            attention_reasons.append("question_to_answer")
        if viewer_is_question_asker:
            attention_reasons.append("question_answered")
        if needs_instruction_pickup and (viewer_is_receiver or viewer_is_question_asker):
            if changed_after_ack:
                attention_reasons.append("changed_after_ack")
            elif answered_unacted:
                if "question_answered" not in attention_reasons:
                    attention_reasons.append("question_answered")
            else:
                attention_reasons.append("new_instructions")
            if latest_steering:
                for sig in latest_steering["signals"]:
                    if sig not in attention_reasons:
                        attention_reasons.append(sig)
        if task["status"] == "proposed" and accountable and _names_for(accountable, groups) & viewer_names:
            attention_reasons.append("proposal_decision")

    if attention_reasons:
        bucket = "action_required"
    elif is_closed:
        bucket = "closed"
    elif question["status"] == "open" or task["status"] == "proposed":
        bucket = "other"
    elif ack_state == "in_progress" or (ack_state == "acknowledged" and (viewer_is_receiver or not receiver)):
        bucket = "in_progress"
    elif (receiver and not viewer_is_receiver and task.get("next_move") == "person") or (
        needs_instruction_pickup and not viewer_is_receiver
    ):
        bucket = "other"
    else:
        bucket = "routine"

    # Local review token for guarded writes when backed by local Store.
    review_token = None
    if tasks._ws and hasattr(tasks.engine, "_review_token"):
        review_token = tasks.engine._review_token(workspace, task["id"])

    latest_seq = latest_event["seq"] if latest_event else 0
    changed_since_cursor = (latest_seq > since) if since is not None else None

    return {
        "id": task["id"],
        "title": task["title"],
        "project_id": task.get("project_id"),
        "status": task["status"],
        "stage": stage_id,
        "version": task["version"],
        "review_token": review_token,
        "priority": task.get("priority", 0),
        "focus": task.get("focus"),
        "next_move": task.get("next_move"),
        "waiting_on": task.get("waiting_on"),
        "deadline": task.get("deadline"),
        "planned": task.get("planned"),
        "accountable": accountable,
        "accountable_source": accountable_source,
        "delegate": delegate,
        "receiver": receiver,
        "whose_move": move,
        "ready": task["id"] in ready_ids,
        "bucket": bucket,
        "attention_reasons": attention_reasons,
        **({"changed_since_cursor": changed_since_cursor} if changed_since_cursor is not None else {}),
        "latest_event": latest_event,
        "steering": latest_steering,
        "latest_guidance_note": latest_guidance_note,
        "question": question,
        "pickup": {
            "ack_state": ack_state,
            "picked_up": picked_up,
            "seen": seen_by_viewer if question["status"] != "open" else question["seen"],
            "seen_by_receiver": seen_by_receiver,
            "answered": answered,
            "changed_after_ack": changed_after_ack,
            "active_claim": active_claim,
            "latest_receiver_event": latest_receiver_event,
            "latest_receiver_note": latest_receiver_note,
            "event_history_missing": event_history_missing,
        },
        "write_guards": {
            "expected_version": task["version"],
            "review_token": review_token,
            "question_key": question["key"] if question["status"] == "open" else None,
        },
        # Internal helper flag stripped before returning.
        "_unanswered_instruction": bool(not is_closed and question["status"] != "open" and needs_instruction_pickup),
    }


def _item_sort_key(item: dict) -> tuple:
    bucket_order = {
        "action_required": 0,
        "in_progress": 1,
        "other": 2,
        "routine": 3,
        "closed": 4,
    }
    pickup = item["pickup"]
    q_status = item["question"]["status"]
    urgency_tier = (
        0 if pickup["changed_after_ack"]
        else 1 if q_status == "open" and "question_to_answer" in item["attention_reasons"]
        else 2 if q_status == "answered_unacted"
        else 3 if item["bucket"] == "action_required"
        else 4
    )
    priority = item["priority"] or 9
    focus = (0, item["focus"]) if item.get("focus") is not None else (1, 0)
    latest_seq = (item.get("latest_event") or {}).get("seq") or 0
    return (
        bucket_order.get(item["bucket"], 9),
        urgency_tier,
        focus,
        priority,
        -latest_seq,
        item["id"],
    )


def read(
    tasks,
    project: str | None = None,
    *,
    for_actor: str | None = None,
    since: int | str | None = None,
    scope: str | None = None,
    include_closed: bool = False,
) -> dict:
    """Build a project or workspace handoff/steering view without mutating state."""
    if project is not None and (not isinstance(project, str) or not 1 <= len(project) <= 128):
        raise DomainError("invalid", "Project must be a nonempty entity ID of at most 128 characters")
    if scope is not None and not isinstance(scope, str):
        raise DomainError("invalid", "Scope must be a name or an empty string")
    if type(include_closed) is not bool:
        raise DomainError("invalid", "include_closed must be true or false")
    since_seq = cursor_number(since) if since is not None else None

    session = getattr(tasks, "read_snapshot", None)
    with (session() if session else nullcontext(tasks)) as reader:
        now = normalize_now(reader.now())
        viewer_input = for_actor or reader._me() or reader.actor
        canonical_viewer, viewer_names, viewer_entity = reader._actor_names(viewer_input)
        viewer = canonical_viewer if viewer_entity and viewer_entity["kind"] == "actor" else viewer_input

        groups = _actor_directory(reader)
        if viewer not in groups and len(viewer_names) > 1:
            for name in viewer_names:
                groups[name] = viewer_names
        actor_kinds: dict[str, str] = {}
        for kind in ("actor", "person", "principal"):
            try:
                rows = reader.engine.list(*reader._ws, kind=kind)
            except (DomainError, ClientError):
                rows = []
            for ent in rows:
                if ent.get("archived"):
                    continue
                actor_kinds[ent["id"]] = ent.get("actor_type") if kind == "actor" else kind

        project_info = None
        projects_by_id: dict[str, dict] = {}
        boards_by_project: dict[str, list[dict]] = {}
        banked_count = 0

        if project is not None:
            proj = reader.engine.get(*reader._ws, project)
            if proj.get("kind") != "project" or proj.get("archived"):
                raise DomainError("not_found", "Project not found in this workspace")
            projects_by_id[project] = proj
            boards_by_project[project] = plans.stages(proj)
            project_info = {
                "id": proj["id"],
                "title": proj["title"],
                "status": proj["status"],
                "lead": proj.get("assignee_id"),
            }
            all_tasks = [
                t
                for t in reader.engine.list(*reader._ws, kind="task")
                if not t.get("archived") and t.get("project_id") == project
            ]
        else:
            for proj in reader.engine.list(*reader._ws, kind="project"):
                if not proj.get("archived"):
                    projects_by_id[proj["id"]] = proj
                    boards_by_project[proj["id"]] = plans.stages(proj)
            all_tasks = [
                t
                for t in reader.engine.list(*reader._ws, kind="task")
                if not t.get("archived")
            ]

        selected_tasks = []
        for task in all_tasks:
            if not views.in_scope(task, scope):
                continue
            if task.get("bank"):
                banked_count += 1
                continue
            if not include_closed and task["status"] in _CLOSED_STATUSES:
                continue
            selected_tasks.append(task)

        ready_kwargs: dict[str, Any] = {"limit": 1000, "scope": scope, "brief": True}
        if project is not None:
            ready_kwargs["project"] = project
        if reader._ws and viewer != reader.actor:
            ready_rows = views.ready(
                reader.engine,
                reader.workspace,
                now=now,
                owner=viewer,
                limit=1000,
                scope=scope,
                project=project,
                brief=True,
            )
        else:
            ready_rows = reader.ready(**ready_kwargs)
        ready_ids = {row["id"] for row in ready_rows}

        events, head_cursor, history_truncated = _scan_events(reader, project=project)
        events_by_entity: dict[str, list[dict]] = {}
        for event in events:
            events_by_entity.setdefault(event["entity_id"], []).append(event)

        viewer_seen = _seen_cursor_for(reader, viewer, groups)

        items = []
        for task in selected_tasks:
            proj = projects_by_id.get(task.get("project_id") or "")
            board = boards_by_project.get(task.get("project_id") or "", [])
            evaluated = _evaluate_task(
                task,
                project=proj,
                board=board,
                task_events=events_by_entity.get(task["id"], []),
                ready_ids=ready_ids,
                tasks=reader,
                now=now,
                viewer=viewer,
                viewer_names=viewer_names,
                viewer_seen=viewer_seen,
                since=since_seq,
                history_truncated=history_truncated,
                groups=groups,
                actor_kinds=actor_kinds,
            )
            items.append(evaluated)

        items.sort(key=_item_sort_key)

        action_required = [it["id"] for it in items if it["bucket"] == "action_required"]
        in_progress = [it["id"] for it in items if it["bucket"] == "in_progress"]
        routine = [it["id"] for it in items if it["bucket"] == "routine"]
        other = [it["id"] for it in items if it["bucket"] == "other"]
        unanswered_questions = [
            it["id"]
            for it in items
            if it["status"] not in _CLOSED_STATUSES and it["question"]["status"] == "open"
        ]
        unanswered_instructions = [
            it["id"] for it in items if it["_unanswered_instruction"]
        ]
        pending_proposals = [
            it["id"] for it in items if it["status"] == "proposed"
        ]
        changed_after_ack_count = sum(
            1 for it in items if it["status"] not in _CLOSED_STATUSES and it["pickup"]["changed_after_ack"]
        )
        seen_not_acted_count = sum(
            1
            for it in items
            if it["status"] not in _CLOSED_STATUSES
            and not it["pickup"]["answered"]
            and (
                it["pickup"]["seen"] is True
                or it["pickup"]["seen_by_receiver"] is True
                or (it["question"]["status"] == "open" and it["question"].get("seen_by_recipient") is True)
            )
        )

        # Strip internal helper flag.
        clean_items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in items]

        return {
            "as_of": now.isoformat(),
            "workspace": reader.workspace,
            "project": project_info,
            "scope": scope,
            "viewer": viewer,
            "seen_cursor": viewer_seen,
            "since": since_seq,
            "cursor": head_cursor,
            "history_truncated": history_truncated,
            "counts": {
                "total": len(clean_items),
                "action_required": len(action_required),
                "changed_after_ack": changed_after_ack_count,
                "seen_not_acted": seen_not_acted_count,
                "unanswered_questions": len(unanswered_questions),
                "unanswered_instructions": len(unanswered_instructions),
                "pending_proposals": len(pending_proposals),
                "in_progress": len(in_progress),
                "routine": len(routine),
                "other": len(other),
                "banked": banked_count,
            },
            "action_required": action_required,
            "unanswered": {
                "questions": unanswered_questions,
                "instructions": unanswered_instructions,
                "proposals": pending_proposals,
            },
            "in_progress": in_progress,
            "routine": routine,
            "other": other,
            "items": clean_items,
        }
