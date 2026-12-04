"""HTTP resources exposed by a messaging-only Daymark listener."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .api import Identity, _audit, _invoke
from .messaging import Messages


class Send(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: str = Field(min_length=1, max_length=128)
    kind: Literal["fyi", "feature", "bug", "request", "question"]
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=12000)
    project: str | None = Field(default=None, min_length=1, max_length=128)
    recipient: str | None = Field(default=None, min_length=1, max_length=128)
    priority: int = Field(default=3, ge=1, le=4)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: str = Field(min_length=1, max_length=128)
    action: Literal["deliver", "read", "acknowledge", "start", "progress", "block", "reply", "transfer", "close"]
    text: str | None = Field(default=None, min_length=1, max_length=6000)
    recipient: str | None = Field(default=None, min_length=1, max_length=128)
    revision: int | None = Field(default=None, ge=1)
    version: int | None = Field(default=None, ge=1)


def router(store, routes, identities):
    if any(not isinstance(key, str) or not isinstance(value, str) or not 1 <= len(key) <= 128
           or not 1 <= len(value) <= 128 for key, value in routes.items()):
        raise ValueError("Invalid project route configuration")
    api = APIRouter(prefix="/v1")

    def get_identity(request):
        value = request.state.daymark_identity
        if not isinstance(value, Identity) or value.access not in {"participant", "operator"}:
            raise HTTPException(403, "Messaging credential required")
        return value

    def messages(request):
        actor = get_identity(request)
        return Messages(store, actor.workspace, actor.principal, operator=actor.access == "operator",
                        routes=routes, actors={id.principal for id in identities if id.workspace == actor.workspace})

    @api.get("/identity")
    def identity(request: Request):
        actor = get_identity(request)
        return {"actor": actor.principal, "workspace": actor.workspace, "access": actor.access}

    @api.get("/messages")
    def mailbox(request: Request, box: Literal["inbox", "sent", "all"] = "inbox",
                after: str = Query("", max_length=128), limit: int = Query(50, ge=1, le=100),
                state: Literal["open", "queued", "acknowledged", "working", "blocked", "closed"] | None = None):
        return _invoke(messages(request).mailbox, box, after=after, limit=limit, state=state)

    @api.get("/message-flow")
    def flow(request: Request, limit: int = Query(50, ge=1, le=100)):
        return _invoke(messages(request).flow, limit=limit)

    @api.get("/messages/{message_id}")
    def read_message(message_id: str, request: Request):
        return _invoke(messages(request).get, message_id)

    @api.post("/messages")
    def send(body: Send, request: Request):
        actor = get_identity(request)
        _audit("message_send_attempt", actor)
        return _invoke(messages(request).send, body.operation_id, **body.model_dump(exclude={"operation_id"}))

    @api.post("/messages/{message_id}/actions")
    def act(message_id: str, body: Action, request: Request):
        actor = get_identity(request)
        _audit("message_action_attempt", actor)
        return _invoke(messages(request).act, message_id, body.operation_id,
                       **body.model_dump(exclude={"operation_id"}))

    return api
