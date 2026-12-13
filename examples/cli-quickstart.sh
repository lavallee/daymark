#!/usr/bin/env bash
# Self-contained Daymark CLI quickstart in a temporary directory.
set -euo pipefail

DAYMARK="${DAYMARK_BIN:-daymark}"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/daymark-quickstart.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

cd "$TMP_DIR"
export DAYMARK_TZ="Europe/London"

"$DAYMARK" init --here
"$DAYMARK" add "Pay venue deposit" --id deposit --due +7d --move person
"$DAYMARK" add "Draft invitation" --id draft --plan tomorrow --move agent
"$DAYMARK" add "Approve invitation" --id approve --after draft --move person
"$DAYMARK" propose "Design a poster" --id poster

echo "--- Ready for agent ---"
"$DAYMARK" ready --move agent

"$DAYMARK" done draft --note "Draft is in the event folder."

echo "--- Ready for person ---"
"$DAYMARK" ready --move person

echo "--- Task history ---"
"$DAYMARK" show draft
