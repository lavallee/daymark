"""The public example interoperates from a separate process with no installed SDK."""

import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs/work-exchange"
WORKER = ROOT / "examples/check-worker.py"


def example(name):
    return (SPEC / "fixtures" / f"{name}.json").read_bytes()


def invoke(tmp_path, raw, *, refuse=False, runner=None):
    offer = json.loads(example("offered"))
    if runner is None:
        runner = json.loads(example("returned"))["source"]
    result = subprocess.run(
        [sys.executable, "-I", str(WORKER), "--origin", offer["source"],
         "--runner", runner, "--ledger", str(tmp_path / "ledger.db")],
        cwd=tmp_path, input=raw, capture_output=True, timeout=20, check=False,
    )
    if refuse:
        assert result.returncode == 2 and result.stdout == b""
        assert b"Offer refused" in result.stderr and b"Traceback" not in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)


def test_worker_and_schema_examples_agree(tmp_path):
    shape = json.loads((SPEC / "schema.json").read_text(encoding="utf-8"))
    for kind in ("offered", "returned"):
        record = json.loads(example(kind))
        assert set(record) == set(shape["required"])
        data = shape["$defs"][kind]
        assert {k for k in record["data"] if not k.startswith("x-")} == set(data["required"])
        assert data["maxProperties"] == len(data["required"]) + 8
    fields = shape["$defs"]["offered"]["properties"]
    invalid = json.loads(example("invalid-offered-authority"))["data"]
    assert set(invalid) - set(fields) == {"command", "x-example"}
    statuses = shape["$defs"]["returned"]["properties"]["status"]["enum"]
    assert json.loads(example("invalid-returned-status"))["data"]["status"] not in statuses
    assert invoke(tmp_path, example("offered")) == json.loads(example("returned"))


def test_retry_preserves_private_ledger_identity_and_extensions(tmp_path):
    raw = example("offered")
    reply = invoke(tmp_path, raw)
    if os.name == "posix":
        assert (tmp_path / "ledger.db").stat().st_mode & 0o077 == 0
    invoke(tmp_path, raw, runner="urn:uuid:33333333-3333-4333-8333-333333333333", refuse=True)
    invoke(tmp_path, raw.replace(b"Synthetic case", b"Another case"), refuse=True)
    assert invoke(tmp_path, raw) == reply


def test_two_deliveries_cannot_duplicate_work_or_replace_the_same_offer(tmp_path):
    raw = example("offered")
    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(pool.map(lambda _: invoke(tmp_path, raw), range(2)))
    assert out[0] == out[1]
    offer = json.loads(raw)
    assert invoke(tmp_path, json.dumps(offer, sort_keys=True).encode()) == out[0]
    offer["data"]["test"] = "Try totals 5 to 10 using 3s and 5s"
    invoke(tmp_path, json.dumps(offer).encode(), refuse=True)
    offer["id"] = "b" * 64
    reply = invoke(tmp_path, json.dumps(offer).encode())
    assert reply["data"]["status"] == "succeeded" and "gap at 7" in reply["data"]["summary"]
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as db:
        assert db.execute("SELECT count(*) FROM checks").fetchone() == (2,)
        trace, = db.execute("SELECT trace FROM checks WHERE reference=?",
                            (reply["data"]["reference"],)).fetchone()
        assert json.loads(trace) == {"5": [0, 1], "6": [2, 0], "7": None}


@pytest.mark.parametrize("changes", [
    {"expiresAt": "2000-01-01T00:00:00.000000Z"},
    {"expiresAt": "2099-02-29T12:00:00.000000Z"},
    {"expiresAt": "2099-01-01T00:00:00.000Z"},
    {"expiresAt": "2099-01-01T24:00:00.000000Z"},
    {"test": "Try totals 4 to 3 using 3s and 5s"},
    {"test": "Perform another kind of check"},
    {"x-hidden": " \u200a"}, {"x-bad": 1}, {"x-bad": "\udc00"},
    {"x-bad": "abc\0def"}, {"x-bad": "a" * 257}, {"x-bad\n": "valid"},
    {f"x-probe{i}": "valid" for i in range(8)},  # plus x-example
])
def test_invalid_or_unsupported_offers_do_no_work(tmp_path, changes):
    offer = json.loads(example("offered"))
    offer["data"].update(changes)
    invoke(tmp_path, json.dumps(offer).encode(), refuse=True)


def test_only_valid_assigned_offers_reach_the_fixed_check(tmp_path):
    raw = example("offered")
    for message in (
        example("returned"), example("invalid-offered-authority"), example("invalid-returned-status"),
        raw.replace(b'"title":', b'"title":"extra","title":'),
        raw.replace(b'"title":', b'"\\u0074itle":"extra","title":'),
        raw.replace(b'"x-example":', b'"x-example":NaN,"x-valid":'),
        raw.replace(b'"source":', b'"source":"extra","source":'),
        raw.replace(b"11111111-", b"22222222-"), raw.replace(b'"1.0"', b'"2.0"'),
        raw + b" " * (65537 - len(raw)), raw + b"\xff",
    ):
        invoke(tmp_path, message, refuse=True)
    assert invoke(tmp_path, raw + b" " * (65536 - len(raw))) == json.loads(example("returned"))
