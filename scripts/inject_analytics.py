"""Inject the site's Google Tag Manager snippet into every built HTML page.

Intended to run right before GitHub Pages upload, after ``artoo verify`` /
``artoo status`` / ``artoo doctor`` (which enforce offline-only artifacts).

Usage:
    python3 scripts/inject_analytics.py [DIR]   # default: docs
"""

from __future__ import annotations

import sys
from pathlib import Path

GTM_ID = "GTM-5KKW832H"
SNIPPET = (
    f'<script async src="https://www.googletagmanager.com/gtm.js?id={GTM_ID}"></script>\n'
    "<script>\n"
    "  window.dataLayer = window.dataLayer || [];\n"
    "  function gtag(){dataLayer.push(arguments);}\n"
    "  gtag('js', new Date());\n"
    "</script>"
)


def inject_directory(
    target: Path, *, gtm_id: str = GTM_ID, snippet: str = SNIPPET
) -> tuple[int, int]:
    """Inject ``snippet`` before ``</head>`` in every ``.html`` file under ``target``.

    Returns ``(updated_count, total_html_count)``. Idempotent: files that
    already contain ``gtm_id`` or lack ``</head>`` are left untouched.
    """
    html_files = sorted(p for p in target.rglob("*.html") if p.is_file())
    updated = 0
    for path in html_files:
        src = path.read_text(encoding="utf-8")
        if gtm_id in src:
            continue
        idx = src.find("</head>")
        if idx == -1:
            continue
        path.write_text(f"{src[:idx]}{snippet}\n{src[idx:]}", encoding="utf-8")
        updated += 1
    return updated, len(html_files)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    target = Path(args[0]) if args else Path("docs")
    if not target.is_dir():
        print(f"error: directory not found: {target}", file=sys.stderr)
        return 1
    updated, total = inject_directory(target)
    print(f"ok  injected {GTM_ID} into {updated}/{total} HTML files in {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
