#!/usr/bin/env bash
# Self-contained 2-agent + human unlock handoff demo in a temporary SQLite DB.
#
# Flow:
#   1. agent-a files a human unlock ask for owner with structured choices and
#      queues a downstream task for agent-b that depends on the unlock.
#   2. owner inspects the inbox (human + --json views), answers, and closes the unlock.
#   3. agent-b sees the unblocked task in `ready`, claims it, completes it, and
#      inspects the final audit trail (human + --json views).
set -euo pipefail

DAYMARK="${DAYMARK_BIN:-daymark}"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/daymark-handoff.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

cd "$TMP_DIR"
export DAYMARK_TZ="Europe/London"

"$DAYMARK" init --here
"$DAYMARK" actor add "Owner" --type person --id owner
"$DAYMARK" actor add "Release Agent" --type agent --id agent-a
"$DAYMARK" actor add "Deploy Agent" --type agent --id agent-b
"$DAYMARK" project add "v1.2 Launch" --id launch

echo "=== 1. agent-a files human unlock ask + downstream task ==="
"$DAYMARK" --as agent-a add "Approve docs.example.com DNS cutover" \
  --id unlock-dns \
  --project launch \
  --due +2d \
  --move answer \
  --minutes 2
"$DAYMARK" --as agent-a ask unlock-dns \
  "Approve DNS cutover for docs.example.com?" \
  --to owner \
  --kind approve \
  --intent "Domain owner (2 min): unlocks automated v1.2 docs cutover" \
  --end-state "docs.example.com serves v1.2" \
  --option "Approve cutover now" \
  --option "Hold until tomorrow" \
  --recommend 1
"$DAYMARK" --as agent-a add "Run v1.2 docs cutover and smoke check" \
  --id deploy-docs \
  --project launch \
  --after unlock-dns \
  --move agent \
  --assignee agent-b

echo "--- Ready for agent before unlock (deploy-docs is blocked) ---"
"$DAYMARK" ready --move agent

echo "--- Owner's inbox (human view) ---"
"$DAYMARK" inbox --for owner

echo "--- Owner's inbox (--json view) ---"
"$DAYMARK" inbox --for owner --json

echo "=== 2. owner answers the unlock ask and closes it ==="
"$DAYMARK" --as owner answer unlock-dns "Approved — proceed with cutover." --choice 1
"$DAYMARK" --as owner done unlock-dns --note "DNS cutover approved."

echo "=== 3. agent-b claims and completes the unblocked task ==="
echo "--- Ready for agent after unlock ---"
"$DAYMARK" ready --move agent

"$DAYMARK" --as agent-b claim deploy-docs --minutes 30
"$DAYMARK" --as agent-b done deploy-docs --note "Cutover verified on docs.example.com."

echo "--- Final task record (human view) ---"
"$DAYMARK" show deploy-docs

echo "--- Final task record (--json view) ---"
"$DAYMARK" show deploy-docs --json
