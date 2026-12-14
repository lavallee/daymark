"""Tests for post-verify analytics injection."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "inject_analytics.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("inject_analytics", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_injects_before_closing_head_and_is_idempotent(tmp_path: Path):
    mod = _load_module()
    index = tmp_path / "index.html"
    nested = tmp_path / "sub" / "page.html"
    nested.parent.mkdir()
    fragment = tmp_path / "fragment.html"
    other = tmp_path / "notes.txt"

    index.write_text(
        "<!doctype html><html><head><title>A</title></head><body>hi</body></html>",
        encoding="utf-8",
    )
    nested.write_text(
        "<html><head>\n<meta charset='utf-8'>\n</head><body>nested</body></html>",
        encoding="utf-8",
    )
    fragment.write_text("<div>no head tag here</div>", encoding="utf-8")
    other.write_text("</head>", encoding="utf-8")

    updated, total = mod.inject_directory(tmp_path)
    assert (updated, total) == (2, 3)

    for page in (index, nested):
        text = page.read_text(encoding="utf-8")
        assert mod.GTM_ID in text
        assert text.index(mod.GTM_ID) < text.index("</head>")

    assert fragment.read_text(encoding="utf-8") == "<div>no head tag here</div>"
    assert other.read_text(encoding="utf-8") == "</head>"

    # Second run is a no-op (idempotent).
    updated2, total2 = mod.inject_directory(tmp_path)
    assert (updated2, total2) == (0, 3)
    assert index.read_text(encoding="utf-8").count(mod.GTM_ID) == 1


def test_main_cli_returns_zero_on_valid_dir_and_nonzero_on_missing(tmp_path: Path, capsys):
    mod = _load_module()
    (tmp_path / "index.html").write_text("<head></head>", encoding="utf-8")

    assert mod.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert f"injected {mod.GTM_ID} into 1/1 HTML files" in out

    assert mod.main([str(tmp_path / "does-not-exist")]) == 1
