"""Guesses agents really made, and where each should send them."""

import json
from contextlib import closing

import pytest

from daymark import DomainError, Store, Tasks
from daymark.cli import main
from daymark.mcp import call


@pytest.mark.parametrize("argv,expected", [
    (["search", "trawler"], "daymark find TEXT"),
    (["reviews"], "daymark swarm GOAL"),
    (["next"], "daymark ready"),
    (["list", "--project", "p"], "daymark find --project PROJECT"),
    (["message", "list"], "daymark inbox --for WHO"),
    (["message", "inbox", "--for", "ann"], "daymark inbox --for WHO"),
    (["agnda"], "did you mean: agenda"),
])
def test_a_wrong_guess_names_the_right_command(argv, expected, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    said = capsys.readouterr().err
    assert stopped.value.code == 2
    assert expected in said
    assert "choose from" not in said and "maybe you meant" not in said


def test_an_unknown_word_still_lists_the_commands(capsys):
    with pytest.raises(SystemExit):
        main(["zzzzqqq"])
    assert "choose from" in capsys.readouterr().err


def test_the_message_inbox_without_a_server_points_to_the_everyday_one(capsys):
    assert main(["message", "inbox"]) != 0
    assert "daymark inbox --for WHO" in "".join(capsys.readouterr())


def test_find_can_be_limited_to_one_project(tmp_path, capsys):
    with closing(Store(tmp_path / "work.sqlite3")) as store:
        t = Tasks(store, "trial", actor="reader")
        t.project("Print program", id="press")
        t.add("Check cover", project="press", id="cover")
        t.add("Check invoice", id="invoice")
        t.add("Fold guide", project="press", id="fold")
        t.propose("Check spine", project="press", id="spine")
        t.add("Check glue", project="press", id="glue")
        t.cancel("glue")

    def find(*args):
        code = main(["--db", str(tmp_path / "work.sqlite3"), "--workspace", "trial", "find", *args])
        return code, capsys.readouterr()

    def ids(*args):
        code, said = find(*args, "--json")
        assert code == 0, said.err
        return {item["id"] for item in json.loads(said.out)}

    assert ids("check", "--project", "press") == {"cover", "spine", "glue"}
    assert ids("--project", "press", "--status", "proposed") == {"spine"}
    assert len(ids("check", "--project", "press", "-n", "1")) == 1
    assert "Check cover" in find("cover", "--project", "press")[1].out
    for wrong in (["--project", "cover"], ["--project", "nowhere"], ["--project", "press", "--page"]):
        assert find(*wrong)[0] != 0

    with closing(Store(tmp_path / "work.sqlite3")) as store:
        t = Tasks(store, "trial", actor="reader")
        view = {"view": "find", "project": "press", "text": "check"}
        found = json.loads(call(t, "daymark_view", {**view, "json": True}))
        assert {item["id"] for item in found["items"]} == {"cover", "spine", "glue"}
        text = call(t, "daymark_view", view)
        assert "Check cover" in text and "Check invoice" not in text
        for wrong in ({"project": "cover"}, {"claimed": True}, {"after": "cover"}):
            with pytest.raises(DomainError):
                call(t, "daymark_view", {**view, **wrong})
