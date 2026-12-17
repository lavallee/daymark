"""Guards keeping package metadata, llms.txt mirrors, and version-sync checks healthy."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path

import daymark

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_check_version_sync():
    script_path = REPO_ROOT / "scripts" / "check_version_sync.py"
    spec = importlib.util.spec_from_file_location("check_version_sync", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pyproject_version_matches_package_version():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == daymark.__version__


def test_llms_txt_and_docs_llms_txt_share_release_header():
    root_text = (REPO_ROOT / "llms.txt").read_text(encoding="utf-8")
    docs_text = (REPO_ROOT / "docs" / "llms.txt").read_text(encoding="utf-8")
    pattern = re.compile(r"^- Current tagged release:.*$", re.MULTILINE)
    root_match = pattern.search(root_text)
    docs_match = pattern.search(docs_text)
    assert root_match is not None and docs_match is not None
    assert root_match.group(0) == docs_match.group(0)


def test_check_version_sync_script_passes_synced_tree_and_catches_drift(tmp_path):
    mod = _load_check_version_sync()
    version = daymark.__version__

    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "daymark-core"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "daymark").mkdir(parents=True)
    (tmp_path / "docs").mkdir(parents=True)
    (tmp_path / "skills" / "daymark").mkdir(parents=True)

    root_llms_content = (
        f"- Current tagged release: `v{version}`\n"
        f'uv tool install "daymark-core @ git+https://github.com/lavallee/daymark@v{version}"\n'
        "- [Agent guide](docs/agents.md)\n"
        "- [Examples](examples/README.md)\n"
    )
    docs_llms_content = (
        f"- Current tagged release: `v{version}`\n"
        f'uv tool install "daymark-core @ git+https://github.com/lavallee/daymark@v{version}"\n'
        "- [Agent guide](agents.md)\n"
        f"- [Examples](https://github.com/lavallee/daymark/blob/v{version}/examples/README.md)\n"
    )
    (tmp_path / "llms.txt").write_text(root_llms_content, encoding="utf-8")
    (tmp_path / "docs" / "llms.txt").write_text(docs_llms_content, encoding="utf-8")
    (tmp_path / "README.md").write_text(
        f'uv tool install "daymark-core @ git+https://github.com/lavallee/daymark@v{version}"\n'
        f"The tagged release is {version}.\n",
        encoding="utf-8",
    )
    (tmp_path / "docs" / "index.html").write_text(
        f'<span class="adm-ver">v{version}</span>\nDaymark v{version}\n',
        encoding="utf-8",
    )
    side_page = tmp_path / "docs" / "vs-beads-and-linear.html"
    side_page.write_text(f'<span class="adm-ver">v{version}</span>\n', encoding="utf-8")
    (tmp_path / "docs" / "mcp.md").write_text(
        f"This walkthrough uses Daymark {version}.\n"
        f"expect `daymark --version` to report `{version}`.\n"
        "On a v0.5.0 service the workspace profile is unavailable.\n",
        encoding="utf-8",
    )
    (tmp_path / "docs" / "agents.md").write_text(
        f"This guide accompanies `{version}`.\n"
        "For the previous tagged CLI, use the [0.5.0 agent guide](https://github.com/lavallee/daymark/blob/v0.5.0/docs/agents.md).\n",
        encoding="utf-8",
    )
    (tmp_path / "skills" / "daymark" / "SKILL.md").write_text(
        f"This guide accompanies Daymark `{version}`.\n",
        encoding="utf-8",
    )

    assert mod.check_version_sync(tmp_path) == []

    # Introduce drift in docs/llms.txt and README.md and confirm both are caught.
    (tmp_path / "docs" / "llms.txt").write_text(docs_llms_content + "\nextra\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("The tagged release is 0.11.2.\n", encoding="utf-8")
    side_page.write_text('<span class="adm-ver">v0.11.2</span>\n', encoding="utf-8")
    errors = mod.check_version_sync(tmp_path)
    assert any("vs-beads-and-linear.html" in e and "0.11.2" in e for e in errors)
    assert any("llms.txt does not match docs/llms.txt" in e for e in errors)
    assert any("README.md" in e and "0.11.2" in e for e in errors)
