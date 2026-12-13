# Daymark Examples

Self-contained, offline examples that run in temporary or in-memory SQLite
databases — no account, server, or ambient config required.

| Example | What it demonstrates | Run |
|---|---|---|
| [`cli-quickstart.sh`](cli-quickstart.sh) | Deadlines, plans, dependencies, proposals, and handoff between person and agent | `bash examples/cli-quickstart.sh` |
| [`agent-handoff.sh`](agent-handoff.sh) | 2-agent + human unlock commitment handoff (`ask`, `inbox`, `answer`, `claim`, `done`, human + `--json` views) | `bash examples/agent-handoff.sh` |
| [`python-embedded.py`](python-embedded.py) | Embedded `Store(":memory:")` + `Tasks` API with idempotent `op` retries and readiness | `python examples/python-embedded.py` |
| [`project-board.sh`](project-board.sh) | Event project preset, milestones, custom fields (`cost`), and `daymark plan` | `bash examples/project-board.sh` |

From a source checkout with `uv`, prefix Python commands with `uv run` (or
activate `.venv` before running the `.sh` scripts).
