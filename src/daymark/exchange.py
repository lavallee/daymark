"""Work exchange v1. Validate a return before writing a review.

A source is an identifier, not authentication. Operators own the transport,
its trust boundary, and authorization to deliver these documents.
"""

import hashlib
import json
import re

from .errors import DomainError
from .models import normalize_now

LIMIT = 65536
_PREFIX = "io.github.lavallee.work.v1."
_ID = re.compile("[0-9a-f]{64}")
_SOURCE = re.compile("urn:uuid:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_EXTENSION = re.compile("x-[a-z][a-z0-9.-]{0,62}")
_STATUSES = ("succeeded", "needs_review", "failed", "escalated", "parked", "cancelled")
_HEADER = {"specversion": "1.0", "datacontenttype": "application/json"}
_RECEIPT = {"source", "id", "offerSource", "offerId", "jobId", "status"}


def _require(ok):
    if not ok:
        raise DomainError("invalid", "Invalid work exchange v1 document")


def _string(value, maximum):
    _require(isinstance(value, str) and len(value) <= maximum and value.strip() and "\0" not in value)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise DomainError("invalid", "Work exchange requires UTF-8") from None


def source(value):
    if not isinstance(value, str) or not _SOURCE.fullmatch(value):
        raise DomainError("invalid", "Use a lowercase urn:uuid: identifier")
    return value


def encode(document):
    """Stable encoding for local identities and compact CLI output."""
    raw = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    _require(len(raw.encode("utf-8")) <= LIMIT)
    return raw


def _digest(values):
    return hashlib.sha256(encode(values).encode("utf-8")).hexdigest()


def offered(item, brief, origin):
    """Bind one event to this particular reservation without exporting the local record."""
    _string(item["title"], 2000)
    _string(brief["test"], 1000)
    _string(brief["stop"], 1000)
    expires = normalize_now(item["claim_until"]).isoformat(timespec="microseconds").replace("+00:00", "Z")
    data = {"title": item["title"], "test": brief["test"], "stop": brief["stop"], "expiresAt": expires}
    key = _digest([source(origin), item["workspace"], item["id"], item["created_at"], item["version"],
                   item["claimed_by"], item["claim_until"], item["advances"], brief["reviewer"], data])
    return {**_HEADER, "type": _PREFIX + "offered", "source": origin, "id": key, "data": data}


def unique_fields(pairs):
    """Reject shadowed JSON fields at every depth, including the surrounding transport."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def return_key(record):
    return "return-" + _digest([record["source"], record["id"]])


def receipt(fields):
    """Validate the persistent, non-executable projection, also on imported tasks."""
    _require(isinstance(fields, dict) and fields.keys() == _RECEIPT)
    for key in ("source", "offerSource"):
        source(fields[key])
    for key in ("id", "offerId"):
        _require(isinstance(fields[key], str) and _ID.fullmatch(fields[key]))
    _string(fields["jobId"], 128)
    _require(fields["status"] in _STATUSES)
    return dict(fields)


def returned(raw, *, origin, runner):
    """Accept one strict document. No parsing from paths, URLs or environment variables."""
    source(origin)
    source(runner)
    try:
        if isinstance(raw, dict):
            raw = encode(raw)
        if isinstance(raw, bytes):
            _require(len(raw) <= LIMIT)
            raw = raw.decode("utf-8")
        _require(isinstance(raw, str) and len(raw.encode("utf-8")) <= LIMIT)
        event = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise DomainError("invalid", "Use one UTF-8 work exchange v1 return") from None
    _require(isinstance(event, dict) and event.keys() == {*_HEADER, "source", "type", "id", "data"})
    _require(all(event[k] == v for k, v in _HEADER.items()) and event["type"] == _PREFIX + "returned")
    data = event["data"]
    required = {"jobId", "offerId", "offerSource", "reference", "summary", "status"}
    _require(isinstance(data, dict) and required <= data.keys() and len(data) <= len(required) + 8)
    for name in data.keys() - required:
        _require(_EXTENSION.fullmatch(name))
        _string(data[name], 256)
    _string(data["summary"], 700)
    _string(data["reference"], 500)
    record = receipt({"id": event["id"], "source": event["source"],
                      **{k: data[k] for k in ("jobId", "offerId", "offerSource", "status")}})
    if record["source"] != runner or record["offerSource"] != origin:
        raise DomainError("conflict", "Return does not match the configured coordinator and runner")
    return event, record, return_key(record)
