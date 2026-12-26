"""One database can serve separate projects without an agent remembering a flag."""

import json

import pytest

from daymark.cli import main


@pytest.fixture
def estate(tmp_path, monkeypatch):
    for name in ("DAYMARK_DB", "DAYMARK_WORKSPACE", "DAYMARK_ACTOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    garden, studio = tmp_path / "garden", tmp_path / "studio"
    (garden / "beds" / "north").mkdir(parents=True)
    studio.mkdir()
    assert main(["init"]) == 0
    monkeypatch.chdir(garden)
    assert main(["--workspace", "garden", "init", "--bind"]) == 0
    return garden, studio


def _json(capsys, *argv):
    capsys.readouterr()
    assert main([*argv, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_folder_and_subfolders_use_their_workspace_and_others_do_not_see_it(estate, monkeypatch, capsys):
    garden, studio = estate
    monkeypatch.chdir(garden / "beds" / "north")
    assert main(["add", "Plant the garlic", "--id", "garlic", "--move", "agent"]) == 0
    where = _json(capsys, "where")
    assert where["workspace"] == "garden" and where["source"] == "user"
    assert where["workspace_source"] == str(garden / ".daymark" / "workspace")
    monkeypatch.chdir(studio)
    assert _json(capsys, "where")["workspace_source"] == "default"
    assert _json(capsys, "--as", "worker", "take") is None
    assert "Plant the garlic" not in json.dumps(_json(capsys, "find", "garlic"))
    assert main(["show", "garlic"]) != 0
    monkeypatch.chdir(garden)
    assert _json(capsys, "--as", "worker", "take")["id"] == "garlic"


def test_explicit_choices_win_and_another_database_ignores_the_folder(estate, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DAYMARK_WORKSPACE", "press")
    assert _json(capsys, "where")["workspace"] == "press"
    assert _json(capsys, "--workspace", "studio", "where")["workspace"] == "studio"
    monkeypatch.delenv("DAYMARK_WORKSPACE")
    assert _json(capsys, "--db", str(tmp_path / "other.sqlite3"), "where")["workspace"] == "default"


def test_a_nested_project_with_its_own_database_is_its_own_boundary(estate, monkeypatch, capsys):
    garden, _ = estate
    monkeypatch.chdir(garden / "beds")
    assert main(["init", "--here"]) == 0
    where = _json(capsys, "where")
    assert (where["workspace"], where["source"]) == ("default", "project")


@pytest.mark.parametrize("content", [b"", b" \n", b"garden\nstudio\n", b"\xff\xfe"])
def test_an_unusable_name_stops_the_write_instead_of_falling_back(estate, capsys, content):
    garden, _ = estate
    (garden / ".daymark" / "workspace").write_bytes(content)
    capsys.readouterr()
    assert main(["add", "Private work", "--json"]) == 5
    assert "one workspace name" in capsys.readouterr().err
    assert "Private work" not in json.dumps(_json(capsys, "--workspace", "default", "find", "Private"))


def test_binding_asks_for_a_name_and_never_moves_a_folder_silently(estate, tmp_path, capsys):
    garden, _ = estate
    assert main(["init", "--bind"]) == 5
    assert main(["--workspace", "garden", "init", "--bind"]) == 0
    assert main(["--workspace", "studio", "init", "--bind"]) != 0
    assert main(["--workspace", "garden", "init", "--bind", "--here"]) == 5
    assert main(["--workspace", "garden", "--db", str(tmp_path / "x.sqlite3"), "init", "--bind"]) == 5
    assert (garden / ".daymark" / "workspace").read_text() == "garden\n"
