"""One isolated, finite check for the work exchange. Read one offer on stdin."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

SOURCE = r"urn:uuid:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
EXPIRES = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{6}Z"
TEST = r"Try totals (0|[1-9][0-9]?) to (0|[1-9][0-9]?) using 3s and 5s"
LIMIT = 65536


def require(valid):
    if not valid:
        raise ValueError


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def read_offer(raw, origin, runner):
    require(len(raw) <= LIMIT and re.fullmatch(SOURCE, origin) and re.fullmatch(SOURCE, runner))
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(event, dict) and set(event) == {
        "id", "specversion", "source", "type", "datacontenttype", "data",
    })
    require(event["source"] == origin and event["specversion"] == "1.0")
    require(event["type"] == "io.github.lavallee.work.v1.offered")
    require(event["datacontenttype"] == "application/json")
    require(isinstance(event["id"], str) and re.fullmatch("[0-9a-f]{64}", event["id"]))
    data = event["data"]
    require(isinstance(data, dict) and len(data) <= 12)
    for value in data.values():
        require(isinstance(value, str) and value.strip() and "\0" not in value)
        value.encode("utf-8")  # Reject unpaired surrogate escapes.
    for key in data.keys() - {"title", "test", "stop", "expiresAt"}:
        require(re.fullmatch(r"x-[a-z][a-z0-9.-]{0,62}", key) and len(data[key]) <= 256)
    # A fixed local test, with two small integers as its only parameters.
    require(data.get("title") == "Check tiles" and data.get("stop") == "Stop at the first gap")
    match = re.fullmatch(TEST, data.get("test", ""))
    require(match and re.fullmatch(EXPIRES, data.get("expiresAt", "")))
    start, end = map(int, match.groups())
    require(start <= end)
    return event, datetime.fromisoformat(data["expiresAt"]), start, end


def check(start, end):
    trace = {}
    for total in range(start, end + 1):
        for fives in range(total // 5 + 1):
            threes, remainder = divmod(total - 5 * fives, 3)
            if not remainder:
                trace[total] = [threes, fives]
                break
        else:
            trace[total] = None
            return trace, f"First gap at {total} in the range from {start} to {end}."
    return trace, f"All totals from {start} to {end} have a construction using 3s and 5s."


def process(args):
    event, expiry, start, end = read_offer(sys.stdin.buffer.read(LIMIT + 1), args.origin, args.runner)
    original = json.dumps(event, sort_keys=True)
    key = (args.origin, event["id"])
    with closing(sqlite3.connect(args.ledger.absolute())) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS checks (source, id, offer, reference UNIQUE, "
                   "trace, reply, PRIMARY KEY (source, id))")
        saved = db.execute("SELECT offer, reply FROM checks WHERE source=? AND id=?", key).fetchone()
        if saved:
            require(original == saved[0] and json.loads(saved[1])["source"] == args.runner)
            return saved[1]
        require(datetime.now(UTC) < expiry)
        trace, summary = check(start, end)
        token = hashlib.sha256("\n".join([args.runner, *key]).encode()).hexdigest()
        reference = "tiles:" + token
        reply = json.dumps({
            "specversion": "1.0", "source": args.runner, "id": token,
            "type": "io.github.lavallee.work.v1.returned", "datacontenttype": "application/json",
            "data": {"offerSource": key[0], "offerId": key[1], "jobId": "tiles-" + token,
                     "status": "succeeded", "summary": summary, "reference": reference},
        })
        db.execute("INSERT INTO checks VALUES (?,?,?,?,?,?)",
                   (*key, original, reference, json.dumps(trace), reply))
        return reply


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Expected coordinator UUID URN")
    parser.add_argument("--runner", required=True, help="Local runner UUID URN")
    parser.add_argument("--ledger", type=Path, required=True, help="Private SQLite file for retries")
    try:
        print(process(parser.parse_args()))
    except (ValueError, OSError, sqlite3.Error, RecursionError):
        parser.exit(2, "Offer refused. Check the template, identities, expiry and ledger.\n")
