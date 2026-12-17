"""Verify pyproject.toml, package version, llms.txt mirror, and docs version banners are in sync."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOC_FILES = (
    "README.md",
    "llms.txt",
    "docs/llms.txt",
    "docs/index.html",
    "docs/vs-beads-and-linear.html",
    "docs/mcp.md",
    "docs/agents.md",
    "skills/daymark/SKILL.md",
)

# Patterns that should always reference the current release version (not historical compatibility notes).
CURRENT_VERSION_PATTERNS = (
    ("git install ref", re.compile(r"git\+https://github\.com/lavallee/daymark(?:\.git)?@v(\d+\.\d+\.\d+)")),
    ("current tagged release", re.compile(r"Current tagged release:\s*`v?(\d+\.\d+\.\d+)`")),
    ("tagged release banner", re.compile(r"The tagged release is\s+v?(\d+\.\d+\.\d+)")),
    ("walkthrough version", re.compile(r"This walkthrough uses Daymark\s+v?(\d+\.\d+\.\d+)")),
    ("version expectation", re.compile(r"expect `daymark --version` to report `v?(\d+\.\d+\.\d+)`")),
    ("guide version header", re.compile(r"This guide accompanies (?:Daymark )?`v?(\d+\.\d+\.\d+)`")),
    ("html version badge", re.compile(r'<span class="adm-ver">v?(\d+\.\d+\.\d+)</span>')),
    ("daymark version label", re.compile(r"Daymark v(\d+\.\d+\.\d+)")),
)

# Files whose GitHub blob/vX.Y.Z links should always point to the current release tag.
STRICT_BLOB_TAG_FILES = frozenset({"README.md", "docs/index.html", "docs/llms.txt"})
BLOB_TAG_PATTERN = re.compile(r"github\.com/lavallee/daymark/blob/v(\d+\.\d+\.\d+)/")


def _expected_docs_llms(root_text: str, version: str) -> str:
    """Transform root llms.txt links into standalone docs/llms.txt links."""
    transformed = root_text.replace("](docs/", "](")
    transformed = transformed.replace(
        "](examples/README.md)",
        f"](https://github.com/lavallee/daymark/blob/v{version}/examples/README.md)",
    )
    return transformed


def _load_package_version(root: Path) -> str:
    sys.path.insert(0, str(root / "src"))
    import daymark

    return daymark.__version__


def check_version_sync(root: Path = REPO_ROOT) -> list[str]:
    errors: list[str] = []

    pyproject_path = root / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    pyproject_version = pyproject["project"]["version"]
    package_version = _load_package_version(root)

    if pyproject_version != package_version:
        errors.append(
            f"pyproject.toml version ({pyproject_version}) != daymark.__version__ ({package_version})"
        )

    expected = package_version

    root_llms = root / "llms.txt"
    docs_llms = root / "docs" / "llms.txt"
    if not root_llms.exists() or not docs_llms.exists():
        errors.append("Missing llms.txt or docs/llms.txt")
    else:
        expected_docs_text = _expected_docs_llms(
            root_llms.read_text(encoding="utf-8"), expected
        )
        actual_docs_text = docs_llms.read_text(encoding="utf-8")
        if actual_docs_text != expected_docs_text:
            errors.append(
                "llms.txt does not match docs/llms.txt (after standalone docs/ link normalization)"
            )

    for rel in DOC_FILES:
        path = root / rel
        if not path.exists():
            errors.append(f"{rel}: file not found")
            continue
        text = path.read_text(encoding="utf-8")
        if expected not in text:
            errors.append(f"{rel}: does not mention current version {expected}")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in CURRENT_VERSION_PATTERNS:
                for match in pattern.finditer(line):
                    found = match.group(1)
                    if found != expected:
                        errors.append(
                            f"{rel}:{lineno}: stale {label} ({found}, expected {expected})"
                        )
            if rel in STRICT_BLOB_TAG_FILES:
                for match in BLOB_TAG_PATTERN.finditer(line):
                    found = match.group(1)
                    if found != expected:
                        errors.append(
                            f"{rel}:{lineno}: stale release tag link (v{found}, expected v{expected})"
                        )

    return errors


def main() -> int:
    errors = check_version_sync()
    if errors:
        print("Version sync check FAILED:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    version = _load_package_version(REPO_ROOT)
    print(
        f"OK: version {version} is in sync across pyproject.toml, daymark.__version__, "
        f"llms.txt/docs/llms.txt, and {len(DOC_FILES)} doc files."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
