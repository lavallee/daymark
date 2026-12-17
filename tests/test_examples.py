"""Smoke tests verifying the standalone examples stay runnable."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _daymark_bin() -> str:
    candidate = Path(sys.executable).with_name("daymark")
    return str(candidate) if candidate.exists() else "daymark"


def test_outcome_paths_example() -> None:
    output = subprocess.check_output(
        [sys.executable, str(REPO_ROOT / "examples/outcome-paths.py")], text=True,
    )
    assert "edge · against" in output and "sample · supports" in output
    assert "sample · waiting" in output and "least · met" in output
    assert "before explicitly closing" in output


def test_python_embedded_example() -> None:
    script = REPO_ROOT / "examples" / "python-embedded.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Ready for agent: ['draft']" in result.stdout
    assert "Ready for person:" in result.stdout
    assert "approve" in result.stdout


def test_cli_quickstart_example() -> None:
    script = REPO_ROOT / "examples" / "cli-quickstart.sh"
    env = {**os.environ, "DAYMARK_BIN": _daymark_bin()}
    result = subprocess.run(
        ["bash", str(script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "draft" in result.stdout
    assert "approve" in result.stdout
    assert "Draft is in the event folder." in result.stdout


def test_project_board_example() -> None:
    script = REPO_ROOT / "examples" / "project-board.sh"
    env = {**os.environ, "DAYMARK_BIN": _daymark_bin()}
    result = subprocess.run(
        ["bash", str(script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Move house" in result.stdout
    assert "cost=180" in result.stdout


def test_agent_handoff_example() -> None:
    script = REPO_ROOT / "examples" / "agent-handoff.sh"
    env = {**os.environ, "DAYMARK_BIN": _daymark_bin()}
    result = subprocess.run(
        ["bash", str(script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Approve DNS cutover for docs.example.com?" in result.stdout
    assert '"response_kind": "approve"' in result.stdout
    assert "claimed by agent-b" in result.stdout
    assert "Cutover verified on docs.example.com." in result.stdout
    assert '"status": "completed"' in result.stdout
