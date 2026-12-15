"""`bank list` and `bank pick` are reads: they never create or initialise a database.

Observed on 0.14.0: both opened the selected path for writing, so a mistyped path came back
as "Nothing banked here." beside a new, empty database, where `triage` with no ID refused it.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from daymark import Store, Tasks
from daymark.cli import main

READS = [
    ["bank", "list"], ["bank", "list", "--due"], ["bank", "list", "--project", "p"],
    ["bank", "pick"], ["bank", "pick", "--fit", "30", "--limit", "2"],
    ["triage"],  # the read these now behave like
]


@pytest.mark.parametrize("command", READS, ids=" ".join)
def test_a_missing_file_stays_missing(tmp_path, capsys, command):
    db = tmp_path / "missing database.sqlite"
    assert main(["--db", str(db), *command, "--json"]) == 6
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "no_database" and any("daymark where" in hint for hint in error["details"])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", READS, ids=" ".join)
def test_a_path_from_the_environment_and_a_foreign_file_are_left_alone(tmp_path, monkeypatch, capsys, command):
    db = tmp_path / "another tracker.sqlite"
    monkeypatch.setenv("DAYMARK_DB", str(db))
    assert main([*command, "--json"]) == 6 and not db.exists()
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE tracker_issues(id TEXT)")
        con.commit()
    before = db.read_bytes()
    capsys.readouterr()
    assert main([*command, "--json"]) == 6
    assert "no Daymark database" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


def test_on_a_database_they_answer_as_before_and_write_nothing(tmp_path, capsys):
    db = tmp_path / "bank.sqlite3"
    with closing(Store(db)) as store:
        tasks = Tasks(store, actor="sam")
        tasks.project("Sample", id="p")
        tasks.add("Sample idle work", project="p", id="idle", estimate_minutes=20, priority=2)
        tasks.add("Sample long work", project="p", id="long", estimate_minutes=90)
        tasks.bank("idle")
        tasks.bank("long", recheck_after="2001-01-01")
        head = store.head("default")

    def run(*argv):
        status = main(["--db", str(db), "--as", "sam", *argv])
        return status, capsys.readouterr().out

    def ids(*argv):
        status, out = run(*argv, "--json")
        assert status == 0
        return [x["id"] for x in json.loads(out)]

    assert ids("bank", "list") == ["idle", "long"]
    assert ids("bank", "list", "--due") == ["long"]
    assert ids("bank", "list", "--project", "p") == ["idle", "long"]
    assert ids("bank", "pick") == ["idle", "long"]
    assert ids("bank", "pick", "--fit", "30") == ["idle"]
    assert "Sample idle work" in run("bank", "list")[1] and "Sample idle work" in run("bank", "pick")[1]
    with closing(Store(db)) as store:
        assert store.head("default") == head


def test_the_bank_writes_still_write_and_replay(tmp_path, capsys):
    """Only the two reads changed: `bank ID` and `bank keep ID` take an operation ID and write."""
    db = tmp_path / "bank.sqlite3"

    def run(*argv):
        status = main(["--db", str(db), "--as", "sam", *argv])
        return status, capsys.readouterr().out

    # A write may still create the file, as every first write does.
    assert run("add", "Sample idle work", "--id", "idle")[0] == 0
    status, first = run("bank", "idle", "--op", "bank-1", "--json")
    assert status == 0 and json.loads(first)["id"] == "idle"
    assert run("bank", "idle", "--op", "bank-1", "--json") == (0, first)
    assert run("bank", "keep", "idle", "--op", "keep-1")[0] == 0
    fresh = tmp_path / "fresh.sqlite3"
    assert main(["--db", str(fresh), "bank", "missing-task", "--json"]) != 0 and fresh.exists()
