#!/usr/bin/env bash
# Self-contained Daymark project board example in a temporary directory.
set -euo pipefail

DAYMARK="${DAYMARK_BIN:-daymark}"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/daymark-board.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

cd "$TMP_DIR"
export DAYMARK_TZ="Europe/London"

"$DAYMARK" init --here
"$DAYMARK" project add "Move house" --id move --preset event --target 2030-06-28
"$DAYMARK" add "Moving day" --project move --id day --is-milestone --due 2030-06-28
"$DAYMARK" add "Book the van" --project move --id van --milestone day --stage book --set cost=180 --due 2030-06-01
"$DAYMARK" add "Pack the kitchen" --project move --id pack --milestone day --stage prepare --plan 2030-06-20

"$DAYMARK" plan move
