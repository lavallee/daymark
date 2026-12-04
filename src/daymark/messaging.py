"""Participant-scoped conversations persisted as Daymark tasks."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from .errors import DomainError
from .models import normalize_now
from .store import canonical

PROJECT = "daymark-messages"
KEY = "daymark.message/v1"
KINDS = ("fyi", "feature", "bug", "request", "question")
WORK_ACTIONS = {"acknowledge", "start", "progress", "block", "close", "transfer"}
CONTENT_ACTIONS = {"reply", "progress", "block", "close", "transfer"}
TEXT_ACTIONS = CONTENT_ACTIONS | {"acknowledge"}
ACTIONS = TEXT_ACTIONS | {"start", "deliver", "read"}
MAX_EVENTS = 500


def operation_key(actor, operation):
    return "message:" + hashlib.sha256(canonical([actor, operation]).encode()).hexdigest()


class Messages:
    def __init__(self, store, workspace, actor, *, operator=False, routes=None, actors=()):
        self.store = store
        self.workspace = workspace
        self.actor = actor
        self.operator = operator
        self.routes = routes or {}
        self.enrolled = set(actors)
        self.actors = self.enrolled | set(self.routes.values())

    def _receipt(self, item):
        data = item["metadata"][KEY]
        return {
            "id": item["id"], "version": item["version"], "subject": item["title"],
            "created_at": item["created_at"], "closed_at": item["completed_at"],
            **{field: data[field] for field in (
                "project", "kind", "sender", "recipient", "priority", "state", "revision",
                "delivered_at", "acknowledged_at", "started_at", "last_progress_at",
            )},
            "unread": data["seen"].get(self.actor, 0) < data["revision"],
        }

    def _get(self, message_id):
        item = self.store.get(self.workspace, message_id)
        data = item["metadata"].get(KEY)
        if item["project_id"] != PROJECT or not data or (
            not self.operator and self.actor not in (data["sender"], data["recipient"])
        ):
            raise DomainError("not_found", "Message not found")
        return item

    def _rows(self):
        return [row for row in self.store._project_tasks(self.workspace, PROJECT)
                if KEY in row["metadata"] and not row["archived"]]

    def get(self, message_id):
        item = self._get(message_id)
        return {**self._receipt(item), "body": item["description"],
                "events": item["metadata"][KEY]["events"]}

    def mailbox(self, box, *, after="", limit=50, state=None):
        if box == "all" and not self.operator:
            raise DomainError("forbidden", "An operator can see all messages")
        with self.store.read_snapshot():
            if after and (len(after) != 38 or after[0] not in "1234" or after[1:6] != ":msg-"):
                raise DomainError("invalid", "Invalid mailbox cursor")
            items = []
            for item in sorted(self._rows(), key=lambda row: self._cursor(row)):
                data = item["metadata"][KEY]
                role = "recipient" if box == "inbox" else "sender"
                state_matches = not state or (data["state"] != "closed" if state == "open" else data["state"] == state)
                if self._cursor(item) > after and (box == "all" or data[role] == self.actor) and state_matches:
                    items.append(item)
                    if len(items) > limit:
                        break
            return {"items": [self._receipt(item) for item in items[:limit]],
                    "next": self._cursor(items[limit - 1]) if len(items) > limit else None}

    @staticmethod
    def _cursor(item):
        return f"{item['metadata'][KEY]['priority']}:{item['id']}"

    def flow(self, *, limit=50):
        if not self.operator:
            raise DomainError("forbidden", "An operator can see message flow")
        counts = dict.fromkeys(("undelivered", "awaiting_acknowledgement", "working", "blocked", "closed",
                               "stale_acknowledgement", "stale_progress"), 0)
        now = normalize_now()
        with self.store.read_snapshot():
            rows = self._rows()
            timeline = []
            for item in rows:
                receipt = self._receipt(item)
                data = item["metadata"][KEY]
                if receipt["state"] == "closed":
                    counts["closed"] += 1
                else:
                    if not receipt["delivered_at"]:
                        counts["undelivered"] += 1
                    if not receipt["acknowledged_at"]:
                        counts["awaiting_acknowledgement"] += 1
                        if now - datetime.fromisoformat(data["routed_at"]) >= timedelta(hours=24):
                            counts["stale_acknowledgement"] += 1
                    if receipt["state"] in ("working", "blocked"):
                        counts[receipt["state"]] += 1
                        last = receipt["last_progress_at"] or receipt["started_at"] or data["routed_at"]
                        if now - datetime.fromisoformat(last) >= timedelta(hours=24):
                            counts["stale_progress"] += 1
                timeline.extend({
                    "id": item["id"], "subject": item["title"], "project": receipt["project"],
                    **{key: event[key] for key in ("action", "actor", "at")},
                } for event in data["events"][-limit:])
            recent = {(item["metadata"][KEY]["project"], item["metadata"][KEY]["recipient"])
                      for item in rows if item["metadata"][KEY]["delivered_at"]
                      and now - datetime.fromisoformat(item["metadata"][KEY]["delivered_at"]) < timedelta(hours=24)}
            return {"counts": counts, "events": sorted(timeline, key=lambda event: event["at"], reverse=True)[:limit],
                    "routes": self.routes, "route_counts": {
                        "total": len(self.routes),
                        "credentials": sum(actor in self.enrolled for actor in self.routes.values()),
                        "recent_delivery": sum((project, actor) in recent for project, actor in self.routes.items()),
                    }}

    def _event(self, action, now, **details):
        return {"action": action, "at": now, "actor": self.actor, **details}

    def _ensure_project(self):
        try:
            item = self.store.get(self.workspace, PROJECT)
        except DomainError as error:
            if error.code != "not_found":
                raise
            item = self.store.execute(self.workspace, "message:project", "create", {
                "id": PROJECT, "kind": "project", "title": "Messages",
            }, expected_version=0, actor=self.actor)
        if item["kind"] != "project" or item["archived"]:
            raise DomainError("conflict", "The messaging project is unavailable")

    def send(self, operation, *, kind, subject, body, project=None, recipient=None, priority=3):
        if not operation.strip() or kind not in KINDS or not subject.strip() or not body.strip() or priority not in range(1, 5):
            raise DomainError("invalid", "Supply an operation ID, type, subject, body and priority")
        if bool(project) == bool(recipient):
            raise DomainError("invalid", "Supply one project or recipient")
        key = operation_key(self.actor, operation)
        message_id = "msg-" + key.removeprefix("message:")[:32]
        request = [project, recipient, kind, subject, body, priority]
        with self.store._transaction():
            digest, replay = self.store._receipt(self.workspace, key, "message.send", request, 0)
            if replay is not None:
                return replay
            receiver = self.routes.get(project) if project else recipient
            if receiver not in self.actors:
                raise DomainError("not_found", "No registered recipient for this address")
            self._ensure_project()
            now = normalize_now().isoformat()
            state = {
                "project": project, "sender": self.actor, "recipient": receiver, "kind": kind,
                "priority": priority, "state": "queued", "routed_at": now, "revision": 1,
                "seen": {self.actor: 1}, "delivered_at": None, "acknowledged_at": None,
                "started_at": None, "last_progress_at": None,
                "events": [self._event("sent", now, recipient=receiver)],
            }
            item = self.store.execute(self.workspace, key + ":task", "create", {
                "id": message_id, "kind": "task", "title": subject, "description": body,
                "project_id": PROJECT, "metadata": {KEY: state, "daymark.followup": {"for": receiver, "by": self.actor}},
            }, expected_version=0, actor=self.actor)
            result = self._receipt(item)
            self.store._record(self.workspace, key, digest, result)
            return result

    def act(self, message_id, operation, action, *, text=None, recipient=None, revision=None, version=None):
        if not operation.strip() or action not in ACTIONS:
            raise DomainError("invalid", "Supply an operation ID and a valid action")
        if action in {"transfer", "close"} and version is None:
            raise DomainError("invalid", "Supply the version you reviewed")
        if action in TEXT_ACTIONS and not (text and text.strip()):
            raise DomainError("invalid", "Write a note for this action")
        if (recipient is not None) != (action == "transfer") or (revision is not None) != (action == "read"):
            raise DomainError("invalid", "Invalid action fields")
        key = operation_key(self.actor, operation)
        request = [message_id, action, text, recipient, revision, version]
        with self.store._transaction():
            item = self._get(message_id)
            digest, replay = self.store._receipt(self.workspace, key, "message.act", request, 0)
            if replay is not None:
                return replay
            data = item["metadata"][KEY]
            recipient_only = action == "deliver" or (action in WORK_ACTIONS and not self.operator)
            if recipient_only and self.actor != data["recipient"]:
                raise DomainError("forbidden", "This action belongs to the current recipient")
            if version is not None and item["version"] != version:
                raise DomainError("conflict", "The conversation has changed")
            if data["state"] == "closed" and action not in {"read", "reply"}:
                raise DomainError("conflict", "The conversation is closed")
            now = normalize_now().isoformat()
            changed = self._transition(data, action, now, recipient, revision)
            if changed:
                if action == "transfer":
                    item["metadata"]["daymark.followup"]["for"] = recipient
                if len(data["events"]) >= MAX_EVENTS - (action != "close"):
                    raise DomainError("conflict", "This conversation has reached its history limit")
                details = {"text": text} if text else {}
                if action == "transfer":
                    details["recipient"] = recipient
                if action == "read":
                    details["revision"] = revision
                data["events"].append(self._event(action, now, **details))
                if action in CONTENT_ACTIONS:
                    data["revision"] += 1
                    data["seen"][self.actor] = data["revision"]
                item = self.store.execute(self.workspace, key + ":task", "update", {
                    "id": message_id, "metadata": item["metadata"],
                }, expected_version=item["version"], actor=self.actor)
                if action == "close":
                    item = self.store.execute(self.workspace, key + ":close", "complete", {
                        "id": message_id,
                    }, expected_version=item["version"], actor=self.actor)
            result = self._receipt(item)
            self.store._record(self.workspace, key, digest, result)
            return result

    def _transition(self, data, action, now, recipient, revision):
        if action == "deliver":
            if data["delivered_at"]:
                return False
            data["delivered_at"] = now
        elif action == "read":
            if not 1 <= revision <= data["revision"]:
                raise DomainError("conflict", "Read receipt must name an existing revision")
            if revision <= data["seen"].get(self.actor, 0):
                return False
            data["seen"][self.actor] = revision
        elif action == "acknowledge":
            if data["acknowledged_at"]:
                return False
            data["acknowledged_at"] = now
            if data["state"] == "queued":
                data["state"] = "acknowledged"
        elif action == "start":
            data.update(state="working", started_at=data["started_at"] or now)
        elif action in {"progress", "block"}:
            data.update(state="blocked" if action == "block" else "working", last_progress_at=now,
                        started_at=data["started_at"] or now)
        elif action == "close":
            data["state"] = "closed"
        elif action == "transfer":
            if recipient not in self.actors or recipient == data["recipient"]:
                raise DomainError("invalid", "Choose a different registered recipient")
            data["seen"].pop(recipient, None)
            data.update(recipient=recipient, state="queued", routed_at=now, delivered_at=None,
                        acknowledged_at=None, started_at=None, last_progress_at=None)
        return True
