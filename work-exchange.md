# Work exchange v1

A coordinator offers one bounded check to a runner. The runner returns one
terminal record for independent review. Either party can be replaced. A
pair of files is sufficient. No shared database, SDK or service is required.

For example, checking totals 5 through 10 for sums of 3s and 5s can turn up
a gap at 7. The run succeeded. Its evidence challenges the proposed cutoff.
The reviewer decides what the team should do next.

## Try a runner on its own

From a source checkout, explicitly run this local example with Python 3.11+
and a fresh private directory. It reads one synthetic offer on stdin and
writes one return on stdout. It uses only the standard library.

```sh
umask 077
trial=$(mktemp -d)
worker="$PWD/examples/check-worker.py"
origin=urn:uuid:11111111-1111-4111-8111-111111111111
runner=urn:uuid:22222222-2222-4222-8222-222222222222
python3 -I "$worker" --origin "$origin" --runner "$runner" \
  --ledger "$trial/checks.db" <docs/work-exchange/fixtures/offered.json >"$trial/return.json"
cat "$trial/return.json"
```

Compare the decoded object with the [expected return](work-exchange/fixtures/returned.json).
Run the same command with the same ledger to recover the same return.
The example accepts only `Check tiles`, `Try totals A to B using 3s and 5s`
and `Stop at the first gap`. A and B are decimal integers from 0 to 99
without leading zeroes, A ≤ B. It enumerates nonnegative counts for that
inclusive range, stopping at the first gap. This finite check cannot prove
a statement about all larger numbers. An unsupported request exits 2.

A reviewer with access to the trusted ledger can bind `reference` to
`SELECT trace FROM checks WHERE reference = ?`. Each tested total maps to
the counts of 3s and 5s in one construction, or `null` for a gap. Keep
the ledger private. It retains offers and replies as well as traces.
Isolate the process and restrict its access locally. The script provides no
authentication or sandbox.

## Two documents

Use this [JSON Schema 2020-12](work-exchange/schema.json) and the rules
below. Each document is a single [CloudEvents 1.0.2](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/spec.md)
event in [structured JSON](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/formats/json-format.md)
(`application/cloudevents+json`). This profile requires exactly six keys.

| Key | Value |
| --- | --- |
| `specversion` | `"1.0"` |
| `source` | Configured coordinator on offer, configured runner on return |
| `id` | Stable event ID unique within this source |
| `type` | `io.github.lavallee.work.v1.offered` or `io.github.lavallee.work.v1.returned` |
| `datacontenttype` | `"application/json"` |
| `data` | Object for the event type below |

Sources are `urn:uuid:` followed by groups of 8-4-4-4-12 lowercase hex
digits separated by hyphens. Any UUID version and variant are allowed.
IDs are 64 lowercase hex digits. Treat both as opaque. Authenticate peers
separately and match their configured sources before trusting delivery.

Every field in the two tables below is a required string. Limits count
Unicode code points.

### [Offer](work-exchange/fixtures/offered.json)

| Field | Meaning | Limit |
| --- | --- | --- |
| `title` | Check to perform | 2,000 |
| `test` | Agreed test | 1,000 |
| `stop` | When to stop | 1,000 |
| `expiresAt` | UTC deadline, exactly `YYYY-MM-DDTHH:MM:SS.ffffffZ` | 27 |

Use a real Gregorian date in years 0001–9999, hours 00–23, minutes and
seconds 00–59, six fractional digits and uppercase T and Z.

### [Return](work-exchange/fixtures/returned.json)

| Field | Meaning | Limit |
| --- | --- | --- |
| `offerSource` | Original offer's `source`, exactly | 45 |
| `offerId` | Original offer's `id`, exactly | 64 |
| `jobId` | Runner's stable local job identifier | 128 |
| `status` | Final runner disposition for this attempt | See below |
| `summary` | Shareable observation or reason the check stopped | 700 |
| `reference` | Opaque artifact or receipt locator | 500 |

Use `succeeded` for a completed check, `needs_review` for a result requiring
inspection, `failed` for a failed run, `escalated` for a decision outside
the runner's authority, `parked` for work set aside or `cancelled` for
work withdrawn. All six end this attempt. Progress stays local.

## Validation and compatibility

- Limit each document to 65,536 bytes including whitespace. Decode strictly
  as UTF-8 JSON. Reject duplicate decoded keys at any depth, nonfinite
  numbers, NUL and unpaired surrogates before information is lost in parsing.
- Reject blank strings. At least one character must fall outside Unicode
  White_Space and U+001C through U+001F. Preserve all characters exactly.
- Reject unsupported versions, types and extra fields. Only `data` may
  include up to eight extra keys matching `x-[a-z][a-z0-9.-]{0,62}` in
  full. Values are nonblank strings of at most 256 code points. Ignore their
  meaning and include them in retry comparisons. New required behavior
  needs a new event type version.
- The strict core and `x-` convention draw on the
  [Open Factory Spec 0.2.0](https://github.com/warpdotdev/open-factory-spec/blob/b1eb020dfc8de1c475c6bfdc8d2a9b6274370785/SPEC.md).
  This independent exchange carries no factory configuration.
- A conforming validator must accept the two linked examples and reject
  both [extra authority](work-exchange/fixtures/invalid-offered-authority.json)
  and [self-acceptance](work-exchange/fixtures/invalid-returned-status.json).
  Check raw bytes, parsing, identities, correlation and time separately
  from schema validation. A valid offer can still be unsupported or expired.

## Delivery, retries and authority

1. The coordinator or its operator records one immutable offer for an approved,
   claimed check. Keep the task, exact version, lease, holder and assigned
   runner in a trusted local mapping. Use a fresh ID on every new attempt. Inspect
   the three text fields for disclosure before sharing. Leave names, task
   IDs, notes, conversations, private artifacts and credentials out.
2. An operator authorizes execution separately. Choose the runner, budget,
   permissions and execution environment locally. All incoming text is
   untrusted, including extensions and references. Never run supplied
   commands, follow links, resolve paths or grant access from the document.
   Verify the assignment is current and refuse new work at or after expiry.
3. Allow repeated delivery. Persist the original event and job correlation
   under `(source, id)` before external effects. Recover an existing job
   after interruption or reconcile uncertain state before retrying. Return
   one immutable terminal event. On replay, compare decoded objects exactly,
   ignoring key order and JSON encoding differences. Changed content under
   the same identity conflicts. A committed retry can recover a receipt
   after expiry without starting work or applying a result again.
   A file transport can additionally require byte-for-byte approval. Keep
   the approved original. If a retry has an equivalent encoding, compare
   decoded objects and recover the original return using the retained bytes.
   Never replace an approved file or approve a second launch for a retry.
4. The coordinator verifies the pinned runner, offer pair and still-live
   assignment before recording a new return. Atomically record the receipt
   and review request and relinquish the claim. Hold late, conflicting or
   unmatched receipts separately for manual reconciliation. Any repair or
   further work requires a fresh authorized assignment.

## A reusable team description

The [sample factory](work-exchange/factory/factory.yaml) uses
[Open Factory Spec 0.2.0](https://github.com/warpdotdev/open-factory-spec/blob/b1eb020dfc8de1c475c6bfdc8d2a9b6274370785/SPEC.md).
Its blueprint separates the [check](work-exchange/factory/workers/checker/worker.md),
the [independent challenge](work-exchange/factory/workers/critic/worker.md)
and the [decision](work-exchange/factory/workers/desk/worker.md). An
unconditional human gate precedes the end. The [rubric](work-exchange/factory/scorers/handoff/scorer.md)
asks whether someone could reconstruct the check. A counterexample can
earn full credit. Automatic scoring is disabled in this example.

Use that tree to share a static plan. The optional `x-work-exchange`
example maps the event names to the check and review stages. It has no
standard runtime semantics. The trusted host remains responsible for
admission, delivery and matching the actual reviewer. Where a person's
inbox already owns a decision, record their answer once. Wire the gate
to that answer or keep it manual. Use the current question key, confirm
the reviewer and reject a superseded question.

The files use the JSON subset of YAML. `local-example` stands for an
operator-selected model. No repositories, hooks or secrets are needed.
From a checkout of this project, run `python scripts/check_factory.py
PATH/TO/open-factory-spec/schemas` with `jsonschema` and `referencing`
installed. The script checks the pinned upstream schema bytes and validates
the five files offline. `pytest tests/test_factory_example.py` covers
the sample's cross-file links. This demonstrates compatibility with the
declaration format. Daymark does not interpret or execute factory files.

## Use with Daymark

Keeping the shell variables above, follow [the handoff](outcome-paths.md#one-handoff-in-an-empty-folder)
in a new empty folder through approval and claim. For the proposed path
use `Check tiles`, `Try totals 8 to 10 using 3s and 5s` and
`Stop at the first gap`. Substitute the task ID for `TASK` and
the version from the claim for `N`. Use the same worker and database
throughout. Choose stable source identities for real use.

```sh
daymark --as solver offer TASK --if-version N --origin "$origin" --json >"$trial/offer.json"
```

Inspect the offer and retain the link to this assignment and runner.
If authorized, run the example and return the resulting document.

```sh
python3 -I "$worker" --origin "$origin" --runner "$runner" \
  --ledger "$trial/checks.db" <"$trial/offer.json" >"$trial/reply.json"
daymark --as solver receive TASK --if-version N --origin "$origin" \
  --runner "$runner" --file "$trial/reply.json"
daymark --as reader inbox --json
```

Daymark derives the operation ID from the trusted runner and return ID.
Every status produces an `inconclusive` report for the named reviewer.
Only a separate judgment can assess a condition or complete a task.

Over authenticated HTTP, `GET /v1/work/offer` takes `id`, `origin` and
`expected_version`. `POST /v1/work/receive` takes those fields plus `runner`
and `event` in a strict object. The event is a JSON **string** so the
service can reject duplicate inner keys. The credential identifies the
worker and workspace. [MCP](mcp.md#shared-outcomes) offers the same actions.
The authenticated API wraps the event for transport. The files themselves
are ordinary UTF-8 JSON.

`offer` checks local history for acceptance of this task's title, project,
linked conditions, delegate, test, stop rule and reviewer. An ordinary
open task with copied metadata is insufficient. Missing history or
changed terms require a fresh proposal and acceptance. The operator must
still review the exact fields for disclosure and authorize each delivery.

`offer` is a projection of a specific version. It does not create a
dispatch ledger, bind a particular runner or grant permission to execute.
Save a private assignment record when you authorize delivery. Reserve a
fresh lease for a different run. Notes or edits can invalidate the
version. Reconcile stale work before replacement and explicitly cancel an
already dispatched job through its runner. A condition assessed during a
run can still receive evidence from an unchanged live reservation.

On a returned path, `guide` and `show` expose `receipt_verified`. True means
the projected observation matches the batch recorded for that task and
its local history, including the original assignment and all three actions
with matching receipts. An incomplete restore can require reconciliation.
It says nothing about sender authentication, the
artifact's correctness or anyone's judgment. Treat missing or false values
as unverified. Imported text cannot issue mentions through the generated
note. The original report and direct review keep the exact strings.
