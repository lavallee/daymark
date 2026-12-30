# Changelog

Changes are recorded here using semantic versions. Until 1.0, review release notes carefully before upgrading an embedded application or stored database.

## [Unreleased]

### Added
- A folder can name its workspace. `daymark --workspace NAME init --bind` writes `.daymark/workspace`; commands in that folder and below then use it in the shared database. `daymark where` says how the workspace was chosen. Existing folders are unaffected.

### Changed
- `daymark answer` (and MCP `daymark_act` `action="answer"`) now defaults to returning `whose_move` (and assignment when unassigned or held by a person/responder) to the asker instead of stranding answered tasks on the responder, with optional `--to ACTOR` (MCP `to`) to hand off to someone else.

### Fixed
- MCP `daymark_view` `find` accepts `project`, as `daymark find --project` does, and `Tasks.find(project=...)` carries the filter for both. The `prime` guide and the agent skill now name it.

## [0.16.0] — 2026-12-24

### Added
- `daymark find [TEXT] --project ID` searches one project's tasks, including proposed and cancelled ones.

### Changed
- A mistyped command names the one to run instead of listing all of them: `search` points to `find`, `list --project` to `find --project`, `reviews` to `swarm`, `message list` to `inbox`. The guesses come from four days of agent sessions.
- `daymark message` without `--url` says that everyday work is in `daymark inbox`.

### Documentation
- README has a Credits section naming the projects whose ideas daymark uses, and what came from each.

## [0.15.1] — 2026-12-17

- Added `register` (`Tasks.register`, `daymark register [NAME]`, and MCP `daymark_act` `action="register"` plus `daymark_view` `view="actors"`) so agents and services can register idempotently with sensible defaults (`type="agent"`, slug ID, matching messaging principal, and `--as`/`DAYMARK_ACTOR` fallback when `NAME` is omitted).
- Fixed unknown-actor and person-authority error hints to point agents to `daymark register "NAME"` instead of `actor add --type person`.

## [0.15.0] — 2026-12-17

### Coordination for shared outcomes

- `guide` recommends a contribution per open goal. `guide GOAL` compares
  conditions, unlinked work, claims, holds, test results and the latest
  review of each path. These are read-only heuristics across the selected
  workspace. Keep scope-limited requests on `explore --scope`.
- `link` adds a condition to an open or waiting task at its displayed version.
  `path` proposes a test, a stop rule and a reviewer. A source reference can
  connect work to a conversation without copying it or changing its state.
- `report` records supporting, contrary or inconclusive evidence and hands the
  task to a different participant in one atomic operation. The named reviewer
  must use the current key. Only Continue restores the previous move. Change
  course, Stop and text-only replies hold work for explicit disposition.
  Pending reviews stay out of daily opening's execution list. A pending
  path can receive notes. Only the reporter can withdraw it with `cancel`.
  Its observation remains visible. `answer --if-version N` can also check
  for late notes. `link` and `path` accept `--if-condition-version N`.
- `swarm` shows active claims, reviews and eligible work. `join` reserves
  one contribution in a transaction, preferring less covered conditions.
  The default is three active claims per goal with a one-hour lease.
  The limit applies to cooperating callers. Direct claims count and may
  exceed it. Recheck holds, delegate and reviewer eligibility before work.
- `offer` renders a bounded check for a live assignment. `receive` records
  the returned receipt for independent review. The [open exchange](docs/work-exchange.md)
  includes a JSON Schema, example worker and Open Factory Spec 0.2.0 tree.
  Daymark never starts a worker or changes a goal on receipt.
- Python, CLI, MCP and authenticated HTTP expose these operations. The
  service adds `GET /v1/guide`, `GET /v1/swarm`, `POST /v1/swarm/join`,
  `GET /v1/work/offer` and `POST /v1/work/receive`.
  See [the walkthrough](docs/outcome-paths.md).

- Preserve outstanding reviews and live claims on shelved work and flag
  new contrary reports before suggesting confirmation. The team queue
  and `take` skip paths in closed or externally managed projects.
- Pin runner handoffs to locally accepted terms. `receipt_verified`
  distinguishes an observation recorded on this task from a copied or
  edited projection. A retry of `receive` uses the original event and pins.
- Guard preparation and obviation retries and preserve revocation when
  a caller retries a standing grant with the same operation ID in Python or the CLI.
  A keyed local question retains its original route after grant changes.

### Before upgrading

- `prepare` now creates up to 100 proposals atomically. Old unkeyed grant
  calls have no retry receipt. Use a fresh grant ID after revocation.
  Reject surrounding whitespace on grantees to avoid changing identities.
- The stored schema is unchanged. The new conventions use optional metadata
  on ordinary tasks and conditions. Upgrade all clients participating in
  path reviews together. An older embedded store or an import can bypass the
  review convention. Actor names in an embedded workspace require trust.
- Use `--if-evidence` with `--if-version` from one `guide GOAL --json`
  read to guard the full judgment when evidence can change concurrently.
  `assess` also accepts repeated `--ref` and a version alone. New
  assessments record their version. A later note or title edit no longer
  consumes a request to reassess finished work. The guide matches earlier
  judgments to stored receipts and omits evidence of uncertain origin.
  Python callers should pass a list or tuple of nonblank references.
- `assess`, `set_bottleneck` and `bank_keep` rebuild their edits on a
  conflicting write or reject a stale explicit version. A combined assessment
  and note now records its final result under the caller's operation ID.
  Existing two-step receipts still replay. Passing `None` as the condition to
  `set_bottleneck` clears the pin.
- Documentation release checks cover the comparison page's version and
  post-verification analytics step. The proof example runs offline in memory.

## [0.14.1] — 2026-12-15

Work handed over must arrive, and a retry must not change the answer. No
stored-schema change: 0.14.0 and 0.14.1 read and write the same database.

Read these before upgrading a script or a client:

- `roadmap P` JSON: `triage` and `health.triage_count` hold only captures
  awaiting triage. Proposals moved from `triage` to a new `proposed` list
  (`health.proposed_count`). Other parked tasks moved from `triage` to their
  horizon, or to `horizons.unassigned`. An initiative with nothing in it, which was
  in no list, is now under a horizon and in its count. No key was removed.
- `roadmap P` text: the counts line gains `no horizon: N` between `later` and
  `icebox`, and there are "No horizon" and "Proposed" sections. `plan P` JSON
  gains an `unstaged` list, and its `untriaged` rows are now compact like its other
  rows: no default, empty or bookkeeping fields (`created_at` included), dates and
  notes as text, and over MCP no description, notes or metadata.
  `triage --project P --json` has each capture's source and creation time, and
  `show ID` has the rest.
- `bank list` and `bank pick` exit 6 (`no_database`) where no database exists.
  They used to print "Nothing banked here." and create the file.
- A retry of `triage ID --bank` under the same `--op` with another recheck date,
  or none, is a `conflict`. It used to return the first result whatever it asked.
- An agent may find more in its `inbox` after the upgrade; see the first fix.

Fixes:

- `inbox --for AGENT` left out ready work assigned to the agent unless it was
  also delegated, while `show` named that agent as the one to move. An agent now
  sees ready tasks assigned to it that have no delegate and no move set or
  `--move agent` (decision A35). A person's inbox is unchanged, and a delegated
  task still goes only to its delegate.
- `bank ID` on a capture awaiting triage is recorded as a decision, as
  `triage ID --bank` already was, so the capture does not return to the queue
  when it is later resumed and parked (decision A36). A capture banked with
  `bank ID` under 0.14.0 is not repaired until it is next decided.
- On a product project, `roadmap P` showed work a person had parked under Triage.
  Its Triage section is now the list `triage --project P` prints, captured
  initiatives included.
- `roadmap P` and `plan P` left out parked work on a project with no parked
  stage, and the roadmap text left out every task with no horizon, accepted
  captures among them, and initiatives with nothing in them. The roadmap now
  lists each live task that is not banked. Its "No horizon" section prints the
  first 50 and says how many more `plan P` has; `--json` has them all.
- `bank ID --note` could put a task back to parked when someone finished,
  cancelled or archived it at the same moment, and could drop a recheck date set
  at the same moment. It now reads again and refuses or keeps them.
- `bank ID --op X` conflicted with itself on every retry. It now replays.
- `triage ID` with `--note` or `--duplicate-of` conflicted with itself on a retry
  under the same `--op`. It now replays, also for an operation 0.14.0 recorded.
- `triage ID --bank` under an operation ID that recorded a different write failed
  with an internal error (exit 1). It is a `conflict` (exit 4).
- `bank list` and `bank pick` opened the database for writing.

Known: `bank keep ID --op X` still does not replay.

## [0.14.0] — 2026-12-14

Captured work must be findable.

- Fix a capture being invisible on a project with no `triage` stage. `intake`
  there wrote a parked task that `roadmap`, `plan`, `projects`, `ready`,
  `agenda`, `inbox` and `prime` all left out. Work awaiting triage now has one
  definition (`views.awaiting_triage`, decision A32): `agenda` and `prime`
  report an `untriaged` count line (never in `ready`), `roadmap P` lists the
  items under Triage and `plan P` lists stage-less ones apart as `untriaged`.
  Captures written by earlier releases are recognised from their create event.
  Banked captures stay out, and a task shelved with `park` is not counted.
  `intake` records `metadata["daymark.intake"]`; a `triage` disposition on a
  capture sets its `untriaged` flag to false. So `triage ID --icebox` on a project
  with no icebox stage, which already succeeded and left the task parked, now
  also takes the capture out of the queue. A task that was never captured
  gets the results it had before and no intake record. The create event counts
  only when it wrote the task parked on no stage or in `triage`; a generic
  `create` of such a task is counted too. A capture accepted under an earlier
  release and later parked again returns to the queue until `triage` decides
  it. The marker is ordinary metadata that any workspace writer can change.
- Add `daymark triage [--project P] [--json]`: with no ID it lists the
  captures awaiting triage, oldest first, with id, title, project, type,
  source and age. It changes no record and never creates a database (as with
  any read, a database from an older schema is upgraded in place). The same read
  is `Tasks.triage_queue()`, MCP `daymark_view` `view="triage"` and
  `GET /v1/triage`. `daymark triage ID ...` keeps its flags; its replay and
  capture-marker behaviour changes only as the entries below say.
- Fix `daymark show telegram:70:5` returning `not_found` for a capture taken
  with `intake --source telegram:70:5`. An exact source resolved only kernel
  source references, which `intake` never wrote: it stored the text as the
  project's `source` field value, and dropped it on a project with no such
  field. `intake` now keeps the source on every capture, and a source of the
  form `system:kind:id` resolves in `show` (all forms, as `--source` or in
  place of the ID), `find --source`, MCP `show` and `GET /v1/source`
  (decision A33). An ID always wins over a source of the same text, and the
  owner of a kernel source reference always wins over a label. An intake
  source matches live tasks only (not archived or cancelled); when it matches
  more than one, the read fails with `conflict` and the matching IDs.
  `intake` trims the source, takes a blank one as none, and refuses only one over 10,000
  characters (the limit a text field value already had). It never refuses a
  source for its shape: text that is not a valid `system:kind:id` reference
  (a URL, a part over the reference limits) is kept as a label, shown but not
  addressable. MCP `intake` accepts
  `source`. Known limit: a capture made by an earlier release on a project
  without a `source` field never stored its source.
- Add structured provenance to `intake`: repeatable `--meta KEY=VALUE`
  (`Tasks.intake(meta={...})`, MCP `intake` with `set: ["KEY=VALUE"]`), so a
  capture adapter no longer appends a footer to the description. It is kept
  at `metadata["daymark.intake"].meta`, returned by `show --json`, shown by
  `show`, preserved by notes, edits and triage, and idempotent under replay
  with the same `--op` (decision A34). No stored-schema change. It is a
  record of what the adapter said, not evidence: like all metadata, any
  workspace writer can change it.
- `triage ID` builds its write from the read it is versioned against: a
  replay with the same `--op` returns the first result for accept, dismiss,
  `--stage`, `--bank` and `--icebox`, and a concurrent metadata change is
  never overwritten. A capture record that is not an object (any writer can
  replace it) reads as no record instead of failing the views. A disposition that carries a note (`--note`,
  `--duplicate-of`) still conflicts on replay, as in 0.13.0.
- Known cost: the awaiting-triage count reads parked tasks on every `prime`
  and `agenda`. On a synthetic 20,000-task database (2,000 captures, 3,000
  shelved tasks) `prime` took 22% and `agenda` 28% more CPU than 0.13.0, and a
  source lookup that matches nothing costs about 40 ms where it was instant.
- An `intake` operation recorded by 0.13.0 or earlier replays after the
  upgrade: retrying a pending capture with its operation ID and the same
  arguments returns the first capture. A retry that adds `--meta`, or changes
  anything else that 0.13.0 sent, is a different request and conflicts. One
  exception: on a project with no `source` field 0.13.0 dropped the source
  from the request, so a retry of such an operation with a different, added
  or removed `--source` returns the first capture, without recording the
  source.

## [0.13.0] — 2026-12-13

- Add dedicated `GET /v1/handoff` HTTP endpoint and single-round-trip `Client.handoff()` parity (preserving `seen_cursor` and `review_token`, with clean fallback on older servers).
- Default `trust_env=False` for loopback targets (`localhost`, `*.localhost`, `127.0.0.0/8`, `::1`) in `daymark.Client`, `tests/test_api.py`, and `scripts/smoke_http.py` so loopback HTTP calls never fail under ambient proxy settings.
- Add mechanical version-sync verifier (`scripts/check_version_sync.py` + `tests/test_version_sync.py`) and sync `README.md`, `llms.txt`, `docs/llms.txt`, `docs/index.html`, `docs/mcp.md`, `docs/agents.md`, `skills/daymark/SKILL.md`, and `artifact.toml` (adding `intake`/`triage`/`roadmap`, `bank`/`obviate`, `handoff`, and `examples/agent-handoff.sh`).
- Add read-only project handoff and steering view (`Tasks.handoff`,
  `daymark handoff [PROJECT] [--for WHO] [--since CURSOR] [--scope NAME] [--include-closed] [--json]`,
  MCP `daymark_view` `view="handoff"`, decision A31) and built-in
  `handoff-first` rank strategy (`advise --set handoff-first`). Reads existing
  priority, attributed guidance notes, accountable assignee/project lead,
  delegate, questions, task state, event history (`seq`/`operation_id`), and
  local seen marks with no schema changes; distinguishes `seen` from
  `answered`/`picked_up` and re-flags steering changes made after prior
  acknowledgement (`changed_after_ack`).
- Add optional optimistic version guards (`expected_version` / `--if-version`)
  to existing `note` and `claim` verbs across Python, CLI, and MCP so agents
  can acknowledge or pick up steering instructions with conflict detection and
  idempotent `--op` replay.

## [0.12.0] - 2026-12-09

- Add the bank: `daymark bank ID [--recheck-after D] [--about REF]`,
  `intake --bank`, and `triage --bank` park low-priority, no-action-needed work
  with a distinct `bank` record (decision A30), so it never clogs `ready`,
  `agenda`, `inbox`, `whose_move`, `explore` frontier work or the product
  triage and roadmap lanes. `agenda` and `prime` report only a `banked` count;
  `resume` un-banks. `daymark bank pick [--fit MINUTES] [--scope S] [--project P]
  [--move agent|person] [--limit N]` returns candidates by priority through the
  `time-fit` strategy and never writes. `bank list [--due]` and `bank keep ID`
  recheck by event: a passed `recheck_after`, or a change in state of anything the
  task depends on, advances, or was banked `--about`. There is no default timer.
- Add `daymark obviate ID --by REF --evidence TEXT`: cancel work something else
  made unnecessary, with a structured `obviated` record (reason, link to a
  Daymark ID or URI, evidence, actor) shown by `show`; `reopen` restores it. An
  actor with a standing `bank.obviate` grant acts directly; anyone else files a
  proposal "Obviate X" that a decider's `accept` applies.
- MCP `daymark_act` gains `park`, `intake`, `triage`, `bank`, `bank_keep` and
  `obviate`; `daymark_view` gains `bank` (`mode` list, due or pick). HTTP gains
  `GET /v1/bank` and `GET /v1/grants/match`. `--read-only` MCP sessions still
  expose reads only. The MCP tool-definition size budget rises from 6,500 to
  7,200 characters.
- Fix the maintenance ritual: `to_reassess` read a `goals` list that `explore`
  never returns, so it was always empty. It now names the conditions whose
  advancing work finished since they were last assessed.
- Fix (review round 4): over HTTP a person can no longer be demoted, an import of a new obviated record needs `bank.obviate` and a resolvable link, and generic `create`/`update`/`action` pass `--as`/`DAYMARK_ACTOR` (decision A30).
- Stored task records gain `bank` and `obviated` fields (null when unused);
  databases upgrade in place.
- Review fixes before release (daymark#16): `obviated` is set only by a new
  `obviate` write action, never by `create`/`update`, `/v1/operations` or
  `/batch`; it needs a `bank.obviate` grant or an accepted proposal, a link that
  is an existing ID or a URI with a scheme, and evidence. Only a person actor may
  issue, widen or renew a `bank.obviate` grant (decision A30 amended). `reopen`
  restores an obviated task's prior status and bank or wait detail (`prior` on
  `obviated`). Accepting an obviation proposal closes its target in the same
  write on every surface. Recheck uses the event log, so a linked record that
  changed and returned still makes a banked task due, and a `recheck_after` with
  a time is not due early. A project `plan` leaves banked tasks out and reports
  `rollup.banked`. `find` marks banked results `banked`.
- Second review round (daymark#16): an actor's type, name, aliases and
  principal change only through the new `identify` action (`daymark actor
  identify ID [--type T] [--name N] [--alias A] [--principal P]`); `update`
  refuses them. Creating, changing or removing a person actor, or giving any
  actor a person's name, needs an acting identity that is already a person,
  except the first person in a workspace. Agent and service registration stays
  open. `undo` that would bring back a person record or an obviation needs the
  same authority as writing it fresh. HTTP `/v1/import` of a snapshot carrying an
  obviated record (or a person, once one exists) needs a person token; local
  import and `sync push` keep local trust. Bank recheck also compares each
  link's saved state with its current one, so a change that arrived by sync
  (which writes no events) still makes a banked task due (decision A30 amended).
- Third review round (daymark#16): a token-bound HTTP caller can no longer
  register the first person, become a person, create one or import a new one;
  bootstrap is local (CLI or library) only, and `Store.execute`/`batch` gain
  `authenticated` for the HTTP service to set. Archived person actors are not
  people for either check, so when none is active a local caller may restore an
  archived one or register a new one. Accepting an obviation proposal needs a
  person or a `bank.obviate` grant holder, even with an empty decider list.
  `undo` that would reinstate an obviation refuses a link that no longer
  resolves. A bank record that arrived by sync rechecks from its own
  `since`/`checked_at` instead of counting every older local event. Known
  limit: a synced change that returns to the watched state is not detected
  (decision A30 amended).

## [0.11.2] - 2026-12-12

- Add 2-agent + human unlock handoff demo (`examples/agent-handoff.sh`) and trade-off comparison matrix (#18).

## [0.11.1] - 2026-12-12

- Refresh `llms.txt` and `docs/llms.txt`, fix `v0.11.0` version drift across docs, add runnable examples with automated smoke tests (`tests/test_examples.py`), and add an OIDC PyPI publish workflow template (#17).

## [0.11.0] - 2026-12-08

- Add Product Management layer: `product` project preset (parked `triage`,
  `backlog`, and `icebox` stages so collected features, bugs, perf ideas,
  pitches and research never clutter `ready` or `Today`; active `shaping`,
  `ready`, `building`, `review`, `shipped` flow; `initiative`, `feature`,
  `bug`, `perf`, `pitch`, `research` types; `horizon`, `appetite`, `impact`,
  `area`, `source` fields).
- Add `daymark intake`, `daymark triage`, and `daymark roadmap PROJECT` CLI
  verbs, Python API methods (`Tasks.intake`, `Tasks.triage`, `Tasks.roadmap`),
  and MCP `daymark_view(view="roadmap", id=PROJECT)` support for agent-managed
  product roadmaps.

## [0.10.0] - 2026-12-06

- Add personal planning overlays (`daymark overlay set|list|clear`, C14),
  optional per-project roles (`daymark project share|unshare|members`, C01),
  conflict-aware incremental multi-machine sync (`daymark sync pull|push`, C10),
  and automatic surfacing of Rev-projected `next_move=answer` commitments in
  `inbox --for PERSON`.

## [0.9.0] - 2026-12-06

> **One-way schema upgrade (schema 6 → 7):** Back up existing databases before
> installing or opening with `0.9.0`: `daymark backup --file BEFORE.sqlite3`.
> Opening a writable `Store` upgrades entities in place without altering
> versions or event history. Older releases will refuse schema 7 files.

- Add S1–S2 rituals (`daymark ritual opening|close|maintenance`),
  `propose_suggestions`, goal bottlenecks (`set_bottleneck`), and citable
  `evidence_refs` on condition assessments.
- Add cross-workspace unified inbox (`daymark inbox --all-workspaces`) with
  explicit reasons and velocity/selective push classification.
- Add typed asks (`--kind`, `--intent`, `--end-state`, `--grant-scope`),
  visible/revocable standing grants (`daymark grant add|list|revoke` and
  `answer --make-standing`, creatable by both people and agents), `propose_only`
  actor policy, and K5 backward lead-time preparation proposals (`daymark prepare`).
- Pay down K1–K3 kernel debt: declarative per-kind field shapes (`KIND_FIELDS`
  and `REMINDER_DELIVERY_FIELDS`), built-in `pressure` rank strategy, and
  workspace-level typed fields (`workspace_fields` / `set_workspace_fields`) for
  plugins and cross-project methods.
- Add K4 core work fields: `actual_duration_minutes` (`done --actual-minutes`),
  `parked` status (`daymark park` / `resume`), structured `waiting_detail`
  (`wait --asked-on --next-nudge` and `daymark nudge`), and `kind: day` records
  (`daymark day` with capacity, planned tasks, and computed remaining capacity).
- Add a first-class workspace actor directory (`kind: actor` with `actor_type`,
  `aliases`, and `messaging_principal`) and `daymark actor add` / `list`.
- Separate accountable (`assignee_id`), doer (`delegate_id` / `--delegate`),
  and derived `whose_move` (`views.whose_move`, reported by `show`), with
  alias-aware resolution across `ask`, `inbox`, and `digest`. Schema upgrades
  in place from 6 to 7.

## [0.8.3] - 2026-12-06

- Show ready person-move tasks for their assignee or project lead in the inbox
  and digest, with stable inbox keys.

- Add a messaging-only authenticated HTTP listener, participant inbox and sent
  views, durable conversation receipts and work history, and the `message` CLI.
  Conversations use existing Store entities and need no schema migration.
- Constrain the optional HTTP service to OpenTelemetry API versions compatible
  with FastAPI’s logger call so fresh installations can serve requests.

## [0.8.2] - 2026-11-25

- An answer can name the inbox question it applies to. Pass its key with
  `daymark answer --if-question KEY` or the MCP answer action’s `question_key`.
  An unrelated task edit leaves the key valid. A replacement question causes a
  conflict, and an identical retry returns the original receipt.

## [0.8.1] - 2026-11-22

### Added

- Every `inbox` item carries a `key` that names that one thing to act on and
  stays the same while it waits (`q:WORKSPACE:TASK:QUESTION`, `a:…`,
  `f:WORKSPACE:TASK`, `m:WORKSPACE:SEQ`). A consumer that records handled keys,
  such as a message gateway, delivers each item once even after the task's
  version moves on. Questions and answers also carry the question text and options.

## [0.8.0] - 2026-11-20

### Added

- `daymark inbox --for NAME` lists what is addressed to one actor by exact
  name: questions to answer, answers to questions they asked that nobody has
  acted on, ready follow-ups for them, and with `--after CURSOR` notes that
  mention `@NAME` outside code. `--count` prints counts and a cursor only, for
  a hook or a scheduler deciding whether to start a turn.
- `daymark digest --for PERSON` shows what waits on a person and what others
  changed since their mark, one capped line per task. Reading it marks nothing.
  `daymark seen --for PERSON --through CURSOR` moves their mark forward.
- `followup --for WHO` addresses a follow-up to another actor.
  [What needs you, and what can wait](docs/agents.md#what-needs-you-and-what-can-wait)

### Upgrade and compatibility

- No schema change. Seen marks are stored beside the decider policy and are
  not exported. They need local database access; over HTTP `seen` and the
  digest's mark are refused or read as zero.
- MCP tool definitions grew to under 6,500 characters.

## [0.7.0] - 2026-11-18

### Added

- `ask`, `answer`, `watch` and `followup` carry work between people and agents.
  `ask` puts a question with up to six options on a task, makes it the
  answerer's move and releases the asker's claim. `answer` records the reply
  and returns the task to whoever moved before. `watch` blocks until another
  actor changes a task and exits 8 on a timeout. `followup` leaves an agent
  task that becomes ready after `10min`, `2h` or `1d`. The same verbs are in
  MCP and work through the HTTP service. [Ask, wait, follow up](docs/agents.md#ask-wait-for-the-answer-follow-up)

- `explore` reports `to_reassess`: conditions whose advancing work finished
  after they were last changed, with the finished tasks on each condition.
  `done` on such a task names the conditions to reassess. Completing work
  still never changes a condition's state. [Plan backward from the outcome](docs/agents.md#plan-backward-from-the-outcome)

### Upgrade and compatibility

- No schema change. A question is kept in the task's `metadata` under
  `daymark.question` and its wording in ordinary notes, so a 0.6.0 process
  reads and writes the same database.
- CLI exit status 8 is new and means a `watch` timed out.
- The MCP tool definitions grew by about 220 characters for the new verbs.

## [0.6.0] - 2026-11-18

### Upgrade and compatibility

- Running `daymark` with no arguments now prints a one-screen starting guide
  and exits successfully. `daymark --help` lists every command and global option.
- Local health, policy, export, and ordinary workspace reads return `no_database` for missing paths or SQLite files with no Daymark tables. Use `where` to check the selection and `init` to create a database.

- CLI snapshot import checks for readable JSON before opening the destination. A CSV or malformed JSON file returns `invalid` with a native-format hint.
- Concurrent first opens retry SQLite journal-mode contention before starting the task write.
- Existing database permissions survive repeated initialization. JSON exports publish after serialization and preserve an existing destination. An empty decision-maker argument now directs administrators to the explicit `policy --clear` command.
- A database with an unrecognized schema marker returns `conflict` before migration. Literal percent escapes in imported IDs round-trip on the oldest supported HTTP client.
- Make a native SQLite backup before upgrading. The schema marker stays at
  6. A writable open installs setting and policy revision tracking, including for later
  writes by a v0.5.0 process. A caller-owned connection must commit this
  installation. An existing read-only database can still serve ordinary
  record views. [Upgrade and rollback](docs/operations.md#upgrading-between-releases)
- Local administrators can use `policy --versioned` and pair `--if-version`
  with `--operation-id` to protect a reviewed policy change and recover its
  result. Legacy policy commands still return only the decider list.
- An explicit one-off local clock time must exist and identify one instant.
  Supply an offset when the clock repeats. An invalid `--tz` or `DAYMARK_TZ`
  now returns an error. Relative reminder retries retain their original instant
  across midnight and native transfer.
- A delayed `wait` or `resume` refuses finished or archived work. Accepting a
  proposal recorded with an outstanding wait places it in waiting. A new
  acceptance of an archived proposal requires explicit restoration.
- An undated recurrence starts on its first matching local day, including
  when an existing task joins a series. An explicit first date counts
  toward a finite schedule. Skip requires a visible, unfinished recurring
  task. Use `cancel` for one-off work and `reopen` to correct a closed round.
  Recorded operation results remain replayable. [Recurring work](docs/research/recurring-work.md)
- Older HTTP services can support ordinary reads while lacking newer scope
  filters, decision-policy evidence or verifiable retries. The current client
  checks support before using those features. [Mixed-version trials](docs/research/mcp-client-trials.md)

### Picking work and returning to it

- A waiting task shows whether resuming now would cancel its active reminders
  when it clears a future start. `wait` and `resume` accept the reviewed
  version or review token so a delayed reply cannot clear a different wait.
- `prime --brief` returns live counts, up to five ready tasks and remembered
  facts, the evaluation time and a portable activity checkpoint in one
  snapshot on a current store or service. `prime --scope NAME` limits startup
  to the requested area. MCP startup describes the native tools, and HTTP
  startup identifies the credential's workspace and actor.
- `agenda --deadlines --days N` shows agreed hard cutoffs, including work
  that is waiting or blocked. The ordinary text agenda separates earlier
  plans from work due or planned today.
- `agenda --local-day` groups timed hard cutoffs in the viewer's session
  timezone and lists overlapping date-only cutoffs in their originating
  zones. JSON retains both the recorded timing and viewer-local clock.
- `done` and `release` accept `--if-version N` (MCP `expected_version`).
  A returning tab can refuse a changed claim, including a renewal by the
  same actor. The check covers any closing or handoff note in the same write.
- Before skipping or completing a recurring round, `show ID --forecast skip|done` previews the current outcome and the next recorded dates. CLI, MCP and authenticated HTTP can read the same forecast.
- `ready --brief --json` returns the same compact queue rows as the structured MCP ready view. UIs can show the reason for each suggestion without loading its note history.
- `ready --explain` counts eligible and held tasks and gives examples for
  each reason. A brief shows the reviewed task's blockers, claim, attributed
  notes and source. It can identify a circular wait through a dependency
  and an unfinished child. A recurring brief names the round and date advanced.
- `ready --project ID` selects eligible project members before applying
  the limit. `take --project ID` claims an explicitly delegated member inside
  the same selection transaction. `projects --scope NAME` selects projects by their own scope
  and keeps their whole-project rollups.
- `find --page` supports cursor-based results and filters for scope, kind,
  status, active claims and archived work. `--source SYSTEM:KIND:ID` checks
  an exact external reference within the filters. `show --source REF`
  retrieves a known record, including archived records. Ordinary and paged
  text search share Unicode matching. Bounded ordinary searches load detail
  only for selected records. Plain listings keep note bodies off the wire on
  the current service.
- `daymark activity --after CHECKPOINT` follows changes and handoff notes.
  `show ID --since-version N` compares the current record with a reviewed
  version, including field excerpts and attributed note changes. Use
  `--note NOTE_ID` for the original note and `--before-note` for older notes.

### Preferences and consent

- Try an advice profile or `--set` and `--drop` adjustments for one request.
  Time-based choices use individual task estimates. Truncated advice reports
  ready tasks reviewed and available in `ready_coverage`. Project review finds
  open projects with no open or waiting task and distinguishes projects
  whose proposals still need a decision. Decision batching reports the
  reviewed population and labels the options offered in the final batch.
  Deadline lookahead flags planned work that falls after its hard cutoff,
  respecting each date's precision and timezone.
- Save and inspect named recipes with `profile --save-as NAME` and
  `profile --saved NAME`. Active settings and saved copies have guarded
  revisions. A local MCP adoption receipt includes an exact `restore_profile`
  call. An authenticated service can apply its own built-in stages and expose
  its profile catalog read-only. [Working preferences](docs/working-preferences.md)
- A proposal's detail reports whether the current actor may decide under
  workspace policy. Its connection can separately be read-only. A memory can
  have a scope and source. `forget` retires a reviewed memory. `unarchive`
  restores a record's visibility and preserves its lifecycle status.

### Working with other agents

- `take` atomically claims one ready task explicitly delegated to an agent.
  It accepts scope and context. An exact retry returns the original result,
  including an empty queue. `release --note` and `done --note` record the
  handoff or closing note together with the action.
- Ordinary writes verify the original intent on retry. Reviewed edits, undo,
  acceptance and dismissal can include an expected version and review token
  to detect intervening writes or ID reuse. An assessment and its evidence
  commit together. Restored history and recurring successors follow the
  original workspace event order after a sparse merge.
- Waiting on a new person or reply parks an open task immediately. Clearing
  the reason leaves the task waiting until explicit resumption. Follow-up
  advice honors its return time. MCP captures can assign a known person.
- MCP can schedule a reminder for existing work. Its receipt and brief name
  the time, recipient, channel and worker state. The brief explains when a
  proposal holds delivery. Archiving a reminder retains its recorded outcome
  and cancels an outstanding retry.

### Installing and embedding

- Print a read-only Claude Code or Codex launch configuration for the selected local workspace or authenticated HTTP service with `onboard --mcp-config`.

- SQLite backups contain the committed WAL data and can be read from a sealed,
  read-only folder as a single file. A writable Daymark open selects WAL
  again. A pre-existing backup destination is preserved.

- The wheel includes the matching agent skill, available through `onboard
  --skill`. The source distribution includes contributor guides and verification
  scripts. Python embedders can install the HTTP-only `[client]` extra and
  import `Client` and `ClientError` from `daymark`.
- `where --json` explains database selection without opening or upgrading
  the file. Project initialization protects the local database from Git and
  checks for conflicting locations. `onboard --check FILE` checks instructions
  without editing. Refresh preserves surrounding text and line endings.
- MCP negotiates supported protocol revisions, validates arguments before
  writing, and gives modern clients structured identifiers and versions.
  `mcp --read-only` exposes two review tools and opens local SQLite read-only.
  New CLI databases and their WAL files start private on POSIX. HTTP capture
  notes use the authenticated principal. Imported historical authors remain
  available. [Agent guide](docs/agents.md) · [MCP clients](docs/mcp.md)

## [0.5.0] - 2026-11-15

### Upgrading

- The schema upgrade to 6 is one-way, as in 0.4.0: back up with the version you run now (`daymark backup --file BEFORE.sqlite3`) before installing 0.5.0. Entities that use none of the new fields read as before.

### Added

- **The strategy layer** (`daymark.strategies`): named, parameterised ways of working that read the kernel's public views and return advice, never a write. Nine built-ins (`shortlist`, `first-step`, `stale`, `waiting-check`, `overbooked`, `lookahead`, `decisions-first`, `frontier-first`, `neutral-aging`), each labelled with how well its idea is supported.
- **Profiles**: `plain` (the default, which changes nothing), `assistant`, `gentle` and `dense`. `daymark profile [NAME] [--set STRATEGY.PARAM=VALUE] [--drop STRATEGY]`, `daymark advise [--profile NAME]`, `daymark strategies`, and an `advise` view in MCP. A profile belongs to a workspace.
- **Plugins**: a package offers strategies under the `daymark.strategies` entry-point group; one is imported only when a profile names it.
- **Conditions**: a `condition` kind for what must be true for a goal to be reached, with a state (met, partly met, unmet, unknown) and evidence; `advances` on tasks; tasks and conditions may wait on conditions. `daymark condition`, `daymark assess`, `daymark explore [GOAL]`, `--advances`, `Store.explore`, `GET /v1/explore`, an `explore` view in MCP.
- `Store.setting` and `Store.set_setting`: small per-workspace configuration values.
- [docs/architecture.md](docs/architecture.md) and [docs/research/working-methods.md](docs/research/working-methods.md).

### Changed

- `depends_on` accepts conditions as well as tasks. A condition's status follows its state and cannot be set directly; it belongs to a goal and cannot be proposed, parked or made to repeat.
- MCP: an `assess` action with `state`.

## [0.4.0] - 2026-11-13

### Upgrading: read this first

- **The schema upgrade is one-way.** The first time 0.4.0 opens a database it rewrites every stored entity in place (schema 5). Daymark 0.3.0 cannot open the file afterwards: it fails cleanly (`invalid`, unknown fields), and any long-running 0.3.0 process using the file stops working at that moment. Snapshots exported afterwards are refused by 0.3.0 too.
- **Back up with 0.3.0, before installing 0.4.0**: `daymark backup --file BEFORE.sqlite3`. Every 0.4.0 command line verb (including `ready`, `serve`, `mcp` and `worker`) upgrades the file it opens, and says so once on standard error (`daymark: upgraded FILE from schema 4 to 5 (Daymark 0.4.0); older versions can no longer open it`). `daymark backup` copies without opening a Store, so it never upgrades. Rolling back means restoring the backup.
- Versions, events and receipts are untouched, and entities that use none of the new fields read, sort and render as before.
- A database written by a newer Daymark is now refused (`conflict`) instead of being rewritten. The library's reads (`plan`, `projects`, `changes`, `goals`, `tree`, `export`, `get`, `list`, `query`, `ready`, `agenda`) on a schema a caller has not upgraded are refused with one `conflict` message rather than upgrading as a side effect or answering in the old shape; `Store(path, upgrade=False)` refuses an old schema without writing; a read-only connection on an old schema gets `conflict` instead of a database error.

### Added

- Projects, each piece optional: stages kept consistent with status in both directions; a manual order (`daymark move ID --after X`, the `place` action); item types and hierarchy roll-ups (`--type`, `--parent`, `daymark tree`); milestones as targets (`--is-milestone`, `--milestone M`) with roll-ups; typed custom fields per project (`--set FIELD=VALUE`, filters on `values.ID`, totals in roll-ups); project facts (lead, dates, goal) and health counts; dependency date conflicts and structural warnings as facts.
- `daymark project add|set|stages|types|fields|config|presets`, five presets (simple, kanban, milestones, epics, event) and a configuration document that applies in one write.
- Goals: a target date, an optional hand-kept measure, and `daymark goal add|set|show`, `daymark goals`, `Store.goal_plan`, `Store.goals`, `GET /v1/goals` and `/v1/goals/{id}/plan`.
- `daymark plan PROJECT [--by milestone|type|parent|assignee|FIELD] [--tree]` and `daymark projects`; `Store.plan`, `Store.projects` and `Store.tree` read in one transaction with the head event cursor; `GET /v1/projects`, `/v1/projects/{id}/plan`, `/v1/tree/{id}`.
- The project change feed: `Store.head`, `Store.changes`, `events(project=)`, `daymark changes PROJECT --after N`, `daymark events --head` and `--project`, `GET /v1/events/head`, `/v1/projects/{id}/changes` and `?project=` on `/v1/events`.
- `Store.batch` and `POST /v1/operations/batch`: several operations in one transaction, all-or-nothing or keeping the successes, with an optional request ID that makes the batch idempotent as a unit.
- `daymark.plans.schedule` and `Tasks.schedule`: write a plan's start, end and deadline back to Daymark's fields, keeping precision and never moving a deadline as a side effect.
- `managed_by` on a project marks one another system owns.
- MCP: `projects`, `plan` (with `by`), `goals` and `goal` views; `type`, `milestone`, `is_milestone` and `values` on add and edit; a `move` action.

### Changed

- `--assignee` with a value that is neither a person's ID nor a person's name is refused with `invalid` and the fix, before the write.
- An engine `update` carrying `values` merges per field (null clears one) on every path: library, batch and HTTP.
- A `create` may not set `created_at`: it orders tasks never placed. History is restored through snapshot import.
- Custom number values are finite, and whole numbers are kept exact within ±(2**53 − 1); anything else is refused with `invalid`.
- A request that is not plain JSON (NaN, infinity) is refused with `invalid`.

## [0.3.0] - 2026-11-10

### Added

- `focus`: the person's own ordered short list (`daymark focus ID [--rank N]`, `unfocus`). Focused tasks lead `ready`.
- `scope`: a filter within a workspace (`--scope NAME` on `add`, `edit`, `ready` and `agenda`; `--unscoped`), on the HTTP views and as a filter field.
- `daymark workspaces` and `Store.workspaces()`; `daymark prime` names the database and workspace it shows.

### Changed

- The stored schema upgrades in place on first open (schema 4). Snapshots exported afterwards contain fields that 0.2.0 does not accept.
- Completing, cancelling or archiving a task clears its focus.

## [0.2.0] - 2026-11-09

### Added

- Plain verbs for agents and people, on the command line and as `daymark.Tasks`: `add`, `propose`, `ready`, `agenda`, `show`, `claim`, `release`, `note`, `done`, `skip`, `wait`, `resume`, `defer`, `edit`, `block`, `unblock`, `accept`, `dismiss`, `remind`, `remember`, `find`. They mint short IDs, read versions themselves, and accept a small fixed date and recurrence grammar.
- `daymark init`, `daymark prime` and `daymark onboard` for setting up and orienting an agent session; `daymark mcp`, a dependency-free MCP server over stdio.
- Readiness and agenda views (`Store.ready`, `Store.agenda`, `Store.context`, `Store.summary`) and matching HTTP routes and client methods.
- Working claims with a lease, append-only notes, a `proposed` status with accept and dismiss, `next_move`, `waiting_on`, `estimate_minutes`, a `memory` kind, and an `expression` on temporal values that keeps the phrase a date came from.
- Compact text and `--json` output; coded errors with distinct exit statuses.
- Every event records the actor that caused it. A workspace policy (`daymark policy --deciders`, `Store.set_policy`) limits who may accept or dismiss proposals; the HTTP service enforces it against the authenticated principal and returns 403.

### Changed

- Writes validate only their own references through derived lookup tables. On a synthetic 10,000-entity workspace a create went from about 215 ms to about 6 ms on the development machine.
- Path-owned stores use SQLite WAL mode.
- The stored schema upgrades in place on first open. Snapshots exported afterwards contain fields that 0.1.0 does not accept; back up before upgrading.
- Rounds of a repeating task are named `series.N`. Priority is defined: 1 is most important, 0 unset.
- The `--db` default is now discovered (`DAYMARK_DB`, nearest `.daymark/`, `./daymark.sqlite3`, per-user database). Domain failures on the command line print their code and exit 3, 4 or 5; they previously printed a generic message and exited 1.

## [0.1.0] - 2026-11-09

### Added

- Typed tasks, projects, goals, people, principals, labels, contexts, filters, and reminders, with explicit lifecycle and structured relationships.
- Separate hard deadlines, planned times, start/target windows, and local-date or timezone-aware temporal values. Bounded fixed-anchor and completion-based recurrence.
- SQLite storage with caller-owned transaction support, expected-version checks, operation replay receipts, event history, and native snapshot import/export. Task deletion cancels and detaches reminders while preserving their original links in history; other inbound references reject atomically. skip advances recurrence without recording completion.
- Optional authenticated HTTP API and Python client, local/remote CLI, and backup/restore commands.
- A recording worker with durable leases, per-claim fencing, retries, and stable delivery keys. The default sink sends no external notifications; custom receivers need persistent deduplication and a qualified transaction design.
- MIT license, synthetic examples, contributor and security guidance, CI, and a release checklist.
