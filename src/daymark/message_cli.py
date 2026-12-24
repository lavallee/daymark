"""CLI commands for the authenticated messaging listener."""

import os
import sys

from .errors import DomainError
from .messaging import KINDS


def configure(commands):
    root = commands.add_parser("message", help="Send and handle conversations on a messaging endpoint")
    sub = root.add_subparsers(dest="message_command", required=True)
    for name in ("inbox", "sent", "all"):
        view = sub.add_parser(name)
        view.add_argument("--after")
        view.add_argument("--limit", type=int, default=50)
        view.add_argument("--state")
    sub.add_parser("flow")
    sub.add_parser("show").add_argument("id")
    send = sub.add_parser("send")
    address = send.add_mutually_exclusive_group(required=True)
    address.add_argument("--to", dest="recipient")
    address.add_argument("--project")
    send.add_argument("--op", required=True)
    send.add_argument("--kind", choices=KINDS, default="request")
    send.add_argument("--priority", type=int, default=3)
    send.add_argument("subject")
    send.add_argument("--body", required=True, help="Use - for standard input")
    action = sub.add_parser("act")
    action.add_argument("id")
    action.add_argument("action", choices=(
        "deliver", "read", "acknowledge", "start", "progress", "block", "reply", "transfer", "close",
    ))
    action.add_argument("--op", required=True)
    action.add_argument("--text", help="Use - for standard input")
    action.add_argument("--to", dest="recipient")
    action.add_argument("--revision", type=int)
    action.add_argument("--if-version", dest="version", type=int)


def run(args):
    from .client import Client

    if not args.url:
        raise DomainError("invalid", "Pass --url with a Daymark messaging endpoint",
                          details=["For work and questions in this workspace, run daymark inbox --for WHO; it needs no URL."])
    name = args.message_command
    args.retry_op = getattr(args, "op", None)
    with Client(args.url, os.environ.get(args.token_env, "")) as client:
        if name in {"inbox", "sent", "all"}:
            return client.messages(name, after=args.after, limit=args.limit, state=args.state)
        if name == "show":
            return client.message(args.id)
        if name == "flow":
            return client.message_flow()
        if name == "send":
            body = sys.stdin.read(12001) if args.body == "-" else args.body
            return client.send_message(args.op, subject=args.subject, body=body, kind=args.kind,
                                       priority=args.priority, project=args.project, recipient=args.recipient)
        value = sys.stdin.read(6001) if args.text == "-" else args.text
        return client.message_action(args.id, args.op, args.action, text=value, recipient=args.recipient,
                                     revision=args.revision, version=args.version)
