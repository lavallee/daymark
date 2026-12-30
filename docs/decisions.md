# Decisions for the first release

Decision date: 2026-11-09. The implementation owner chose these defaults under the
commissioner's delegated routine-decision authority. This records design choices;
it does not assert that an unfinished implementation has passed acceptance. The
[comparison ADRs](adr-comparison.md) retain the evidence and alternatives. Release
readiness follows `RELEASING.md` in the matching source checkout.
The [tagged release checklist](https://github.com/lavallee/daymark/blob/v0.5.0/RELEASING.md)
records the procedure shipped with 0.5.0.

| Research decision | Disposition for v1 | Contract and limit |
|---|---|---|
| C01 Authority independent of organization | Adopt distinction; defer team-role system | Workspace is the authorization scope. Projects, goals, labels, assignment and saved views grant no access. The standalone service maps server-configured bearer identities to one workspace; applications own membership and provisioning. No invitations or per-task sharing. |
| C02 Optional typed structure | Adopt | Independent task, project, goal, person, principal, label, context, filter and reminder kinds. One decomposition parent, separate project/goal associations, lightweight checklists. No automatic child-to-parent completion or multi-parent ownership. |
| C03 Separate temporal meanings | Adopt; structured period labels deferred | Deadline, planned, earliest start and latest target stay independent. A preferred evening can be retained as explicit preference/provenance without manufacturing a clock instant. No automatic interpretation of natural language. |
| C04 Date precision and timezone | Adopt date and zoned instant; defer floating local-clock type | Each temporal value is either a civil date plus governing IANA zone, or an aware instant plus zone. All-day lateness changes after the local day. The API rejects naive instants. A future floating-time type needs explicit migration semantics. |
| C05 Recurrence basis and history | Adopt | Fixed-anchor and after-completion recurrence differ. Materialized successors retain a durable series/occurrence identity and actual occurrence index. Replaying a completion must not spawn twice. User activity is never inferred from passage of time. |
| C06 Missed slots and calendar arithmetic | Adopt explicit bounded subset | Calendar rules support daily, weekly, monthly and yearly frequencies; subday expansion is rejected. DST gaps move forward; overlaps use first fold. Search limits raise an explicit error rather than pretend a series ended. Complex scheduling engines and automatic dependency date shifts are deferred. |
| C07 Reminder intent/firing/delivery | Adopt | Reminder state is separate from task timing and completion. Durable retry, leases, per-claim fencing and stable delivery keys support recovery. Default recording creates no external notification. A receiver must deduplicate for external side effects; exactly-once delivery is not promised. |
| C08 Dependencies separate from hierarchy | Adopt | Explicit dependency edges with workspace/kind checks and cycle rejection. No critical-path planner, automatic rescheduling, effort estimation or resource leveling. |
| C09 Saved views as authorized queries | Adopt | Bounded filter AST evaluates only authorized workspace records. No raw SQL, executable expressions, or view-granted permissions. Query semantics distinguish hard overdue from soft planned work. |
| C10 Offline/conflict contract | Adopt conflict safety; defer replicated offline editing | Stable operation receipts and expected versions make replay and stale-write outcomes explicit. SQLite is the local authority. No CRDT, device sync or automatic collaborative merge claim. |
| C11 Canonical export and loss reporting | Adopt canonical snapshots; defer third-party interchange | Native export/import preserves identities, versions, event history and operation replay receipts. Imports validate references atomically. Any application-specific downgrade must report/refuse semantic loss. The CLI checks that the input is readable JSON before opening the destination. No CalDAV/CSV/vendor round-trip guarantee. |
| C12 Extensibility and adapters | Adopt | Typed core fields plus structured metadata and source references. Application adapters and delivery sinks are separate; core does not import private producers. No plug-in execution from untrusted imports. |
| C13 Privacy/licensing | Adopt | MIT standalone source, synthetic examples, protected local state, redacted HTTP/worker errors. Source, dependencies and archives require privacy/security review. A successful secret scan does not establish absence of private data. |
| C14 Personal overlays | Defer | Planning fields currently belong to the shared record. Private per-person planning overlays need separate visibility/version semantics. |
| C15 Goals without mandatory methodology | Adopt basic kind; defer computed metrics | Goals and projects are optional explicit records; assignee and beneficiary differ. No mandatory household, GTD, sprint or OKR workflow. No implicit goal-progress formula. Amended by P13: a goal may carry one measure kept by hand, and its roll-up counts linked work; measured key results stay deferred. |
| C16 Standalone execution/deployment | Adopt | Embedded SQLite first, optional authenticated HTTP service/SDK/CLI. Supplied connections preserve the caller's unit of work; path-owned connections manage their own commits. Durable scheduler and restore drills are operational acceptance, separate from package build success. |

## Decisions for the agent surface

Decision date: 2026-11-09. These defaults were chosen by the implementing agent
under the commissioner's delegated routine-decision authority and are open to
reversal. [Work and life](work-and-life.md) gives the reasoning.

| Decision | Default chosen | Contract and limit |
|---|---|---|
| A01 One readiness rule | Adopt | Ready means open, unarchived, start date arrived, all dependencies completed or cancelled, no unfinished child task, and no live claim by another actor. The next round of a repeating task also waits for its planned day. Every surface uses `views.ready`. |
| A02 Cancelled prerequisites | A cancelled or archived dependency releases its dependents | Resolves the question C08 left open. The alternative, requiring an explicit unblock, strands work behind tasks nobody will do. |
| A03 Containers | A task with an open or waiting child task is not ready; a proposed child blocks nothing | Work the leaves. A parent becomes ready when its children are finished; it never completes automatically (C02 stands). |
| A04 Claims | Advisory lease, default 60 minutes, at most seven days | One live holder; the same owner may renew; completion, cancellation and archiving clear it. Not access control. |
| A05 Proposals | `proposed` status with `accept` and `dismiss` | Never ready; cannot be completed, skipped, reopened or moved to another status by update; its reminders stay pending but are not dispatched. Who may accept is set by A18. |
| A06 Next move | Optional `person`, `answer` or `agent`; never inferred | Unset matches no `--move` filter. |
| A07 Notes | Append-only, through the `note` action only | At most 1,000 per entity. Undo keeps notes and the current claim. A new round of a repeating task starts with none. |
| A08 Priority direction | 1 is most important, 4 least, 0 unset | Follows iCalendar. Previously undefined; ordering in `ready` now depends on it. |
| A09 Date input | Fixed grammar; anything else refused | No natural-language interpretation (C03 stands). The phrase used is stored as `expression` beside the resolved value. |
| A10 Readable identifiers | Short `dm-xxxx` IDs from the plain verbs; `series.N` for rounds of a repeating task | A round falls back to the hashed identity when `series.N` is or was used by an unrelated entity, or exceeds the ID limit; a slot that was ever materialized is never materialized again. Databases written before this change keep their hashed successors. |
| A11 Plain verbs and versions (amended) | By default `Tasks` reads the current version and retries stale reads. `edit` accepts a caller-observed version. | Plain verbs verify replay using recorded actor/action/target, the original before-state and the kernel request digest. Changed kernel writes under the same ID conflict. Existing operation receipts and event records carry the proof. An optional review token fingerprints the workspace, entity event and its recorded contents, preventing a prior read from authorizing a replacement record at the same version. Native history with no matching current event yields no token. |
| A12 Per-write validation | Each write validates its own references through derived lookup tables | Replaces whole-workspace validation on every write; snapshot import still validates the whole workspace. A randomized test checks the two agree. The 100,000-entity bound now applies to import only. |
| A13 Journal mode | Path-owned stores use WAL with default synchronous settings | One durable sync per commit. Caller-owned connections keep their own mode. Creates `-wal` and `-shm` files beside the database. |
| A14 Stored-shape upgrades | A schema marker triggers an in-place rewrite of stored entities when fields are added | Versions and event history are untouched. Snapshots exported by this version contain fields that 0.1.0 rejects. |
| A15 Error text | Domain failures print their stable code and rule; validation names fields without values | Other failures keep the generic message so stored content cannot reach logs. |
| A16 Database location | `--db`, `DAYMARK_DB`, nearest `.daymark/`, legacy `./daymark.sqlite3`, then the per-user database | The plain verbs refuse to run without a database and name `daymark init`. The engine commands keep creating `./daymark.sqlite3` as before. |
| A16b Workspace selection | `--workspace`, `DAYMARK_WORKSPACE`, nearest `.daymark/workspace`, then `default` | A shared database already separates workspaces, but an agent in a separate project wrote to `default` unless it remembered a flag. The nearest `.daymark/` decides, `--db` ignores the folder, and a bad name is an error so work never falls into another tenant. |

| A17 Actor on events | `execute(..., actor=)` is recorded on every event it causes | Scheduler and worker events have no actor. The HTTP service records the token's principal and overrides claim owner and note author with it. Snapshots carry the actor; events imported without one read as unattributed. Operation receipts do not include the actor. |
| A18 Decider policy | A workspace may name who can `accept` or `dismiss`; empty means any writer | Stored beside scheduler state, set locally (`daymark policy`), not exported in snapshots and not settable over HTTP. Enforced against whatever actor name the caller supplies: authenticated over HTTP, self-declared locally. It does not stop an actor creating open tasks directly. |
| A19 Private files | A database the command line creates is mode 0600 | Applies to every command, including the engine commands' legacy `./daymark.sqlite3`. |

| A20 Focus | Optional `focus` rank: the person's own short list, lowest first | Leads `ready` ahead of every computed order. Set only at the person's request; cleared when a task is completed, cancelled or archived. Ties fall back to the usual order; ranks need not be contiguous. |
| A21 Scope | Optional `scope` slug, a filter within a workspace | `ready`, `agenda` and `summary` accept a scope, or the empty string for unscoped items. It is never a boundary and is never inferred. |
| A22 Workspace isolation, stated | A workspace is the only boundary inside a database | Reads, references, history, exports, remembered facts and policy never cross. `Store.workspaces()` and `daymark workspaces` list them for local callers; the HTTP service exposes only the caller's own. |
| A23 Person inbox tasks | `to_do` shows ready person-move tasks for the assignee, falling back to the project lead for unassigned tasks | Resolve the recipient under P11. Unknown or ambiguous names and non-person principals have an empty task section. Reuse A01 readiness and omit tasks already in the recipient's `to_answer`. Order by priority, deadline, then ID, with unset priorities and deadlines last. Keys use `t:WORKSPACE:TASK`. Inbox counts and digest include these tasks. |
| A24 Actor directory | First-class `kind: actor` with `actor_type` (`person`, `agent`, `service`), unique `aliases`, and optional `messaging_principal` | Extends P11 resolution across ID, title, aliases and messaging principal while preserving `person` and `principal` records. Unknown or ambiguous names remain refused on writes. `ask --to` normalizes registered actor aliases to the canonical ID; `inbox` and `digest` match across all of an actor's spellings. Schema 7 (0.9.0). |
| A25 Accountable, delegate and whose-move | Separate `assignee_id` (accountable), `delegate_id` (doer, tasks only), and derived `whose_move` | `views.whose_move` derives `{actor, role, reason}` in one precedence order: open question, proposal decision, wait, live claim, explicit `next_move`, `delegate_id`, then `assignee_id` (falling back to project lead where applicable). Delegated tasks surface in the delegate's `inbox` `to_do` when `next_move` is unset or `agent`. Schema 7 (0.9.0). |
| A26 Core work fields (K4) | `actual_duration_minutes`, `parked` status, `waiting_detail`, and `kind: day` records | Admitted under S08 from `docs/architecture.md` K4. `done --actual-minutes N` records actual effort atomically beside `estimate_minutes`. `park` shelves a task out of `ready`, `agenda`, and `whose_move` without cancelling it; `resume` restores it to `open`. `wait --asked-on --next-nudge` and `nudge` track follow-through counts and nudge dates (`resume` clears them). `kind: day` (`day-YYYY-MM-DD`) stores `day_date`, `capacity_minutes`, `planned_task_ids`, and daily notes. Schema 7 (0.9.0). |
| A27 Kernel shapes, pressure strategy, and workspace fields (K1–K3) | Declarative `KIND_FIELDS` / `REMINDER_DELIVERY_FIELDS`, built-in `pressure` rank strategy, and workspace-level `FieldDef` declarations | `entity_shape(kind)` formalizes per-kind field ownership and separates reminder delivery fields from task fields. `pressure` exposes time-pressure ordering as an inspectable, configurable strategy (`respect_focus`). Workspace-level typed fields (`workspace_fields` / `set_workspace_fields`) let plugins and cross-project methods store validated typed `values` on any task without touching the kernel. |
| A28 Typed asks, autonomous standing grants, propose-only policy, and K5 anchors | Response kinds on `ask`, revocable standing grants (`grant`), `propose_only` actors, and `prepare` lead-time proposals | `ask` carries optional `response_kind` (`decide`, `approve`, `do`, `credential`, `review`, `set`, `session`, `fyi`), `intent`, `end_state`, and `grant_scope`. Both people and agents may create visible, scoped, audited, revocable standing grants (`grant add`/`list`/`revoke`, or `answer --make-standing`); matching asks auto-approve with an audit note instead of blocking. `set_propose_only` restricts named actors to `propose`. `prepare ANCHOR --step "Title:Nd"` generates backward-dated preparation proposals with idempotent source refs. |
| A29 Personal overlays, project roles, incremental sync, and Rev answer inbox (C14, C01, C10) | Per-actor overlays (`overlay`), project roles (`owner`/`editor`/`viewer`), incremental sync (`sync pull`/`push`), and Rev `answer` surfacing | Personal planning overlays (`planned`, `focus`, `note`) live separately per actor over shared tasks without mutating shared state (C14). Optional per-project member roles enforce read/write/admin when set while remaining workspace-open by default (C01). `sync pull --since CURSOR` and `sync push FILE` transfer incremental bundles idempotently and report explicit conflicts instead of silently overwriting diverged records (C10). Ready `next_move=answer` tasks in `rev` surface in `to_do` for a person actor. |
| A30 The bank and obviation | A banked task is a parked task carrying a kernel `bank` record; an obviated task is a cancelled task carrying an `obviated` record. Banked items leave every working view; recheck is by event, never by timer | `bank` is `{since, recheck_after, about, watching, checked_at}`: the disposition is the record, so product `triage`, `backlog` and `icebox` keep sharing plain `parked` and nothing else changes meaning. `watching` snapshots the state of each record the task depends on, advances, or was banked `--about`; `bank list --due` reports a task whose `recheck_after` has passed or whose watched state differs, and `bank keep` re-baselines. There is no default interval. The kernel drops `bank` when a task leaves `parked` and `obviated` when it leaves `cancelled`, and refuses a write that sets either in another state. `obviated` is `{reason: "obviated", by, evidence, by_actor, proposed_by, at}`; the kernel stamps `at` and `by_actor`. Authority sits in `Tasks`, not the kernel: an actor with a standing `bank.obviate` grant (A28) cancels directly; anyone else files a proposal "Obviate X" whose acceptance by a decider applies it and completes the proposal. The direct path still records actor, evidence and link (not a silent rewrite). The working views report only a `banked` count (`agenda`, `prime`, orientation); the deadline-only agenda keeps its fixed shape. `bank pick` applies the `time-fit` strategy then priority and never writes. Amendment (0.12.1 review, 2026-12-09): the kernel, not `Tasks`, holds the authority. `obviated` is set only by the `obviate` action (a grant for the acting actor, or an accepted proposal, plus a resolvable link and evidence); `create`/`update` refuse it on every surface. Accepting an obviation proposal closes its target in the same write, and the record keeps the `prior` state so `reopen` restores banked (with its recheck data), parked or waiting. Only a registered person actor may issue, widen or renew a `bank.obviate` grant; an agent may not, even for itself. Other grant scopes keep their rules until the wayfinding release widens the mandate rules. Recheck reads the event log (any state change of a linked record after the bank or keep event), timestamps compare as instants, `plan` leaves banked tasks out and counts them in `rollup.banked`, `find` labels banked results and an explicit mention still reaches the inbox. The `agenda` and MCP tool-definition size budgets were raised for this (6,500 to 7,200 characters). Second amendment (0.12.1 review round 2, 2026-12-10): who is a person is itself authority, so the kernel guards it. An actor's identity (`actor_type`, `title`, `messaging_principal`, `aliases`, the fields obviation authority matches on) changes only through the `identify` action; `update` refuses them. Creating, changing, archiving or deleting a person actor, or giving any actor a name, alias or principal a person already holds, needs an acting identity that is already a registered person. The one exception is bootstrap: a workspace with no person actor (archived ones included) may register its first. Agent and service registration stays open, and existing person records are unaffected. `undo` passes the same checks against the identity acting now: it cannot bring back a person record for a non-person, nor reinstate an obviation without a `bank.obviate` grant. Sync push and snapshot import are replication and restore, not agent actions, so they validate structure only and are never routed through `obviate` or `identify`; they carry the trust of their caller. Over HTTP, where identity is token-bound, `/v1/import` passes the authenticated actor to the store and refuses (403) a snapshot carrying an obviated record, or a person actor once the workspace has one, unless that actor is a person. Local CLI and library import and `sync push` (which has no HTTP route) keep local trust, since local identity is self-asserted anyway. Because sync push writes records without events, recheck keeps a fallback: a link whose current state differs from the state saved in `watching` is due even when no event records the change. Third amendment (0.12.1 review round 3, 2026-12-10): bootstrap is local only. `Store.execute` and `batch` take `authenticated`, which the HTTP service sets; a token-bound caller may never create a person or make an actor one, whoever it is, and `/v1/import` refuses any person actor not already a person here. "Person" means an unarchived person actor in both checks: archived people do not act as people, and while a workspace has no active person a local caller (CLI or library) may register one or restore an archived one, so archiving the last person never locks out person administration. Archived people's names stay reserved. Accepting an obviation proposal also needs the obviation authority: a person, or an acceptor holding `bank.obviate`; the general decider policy is unchanged for every other proposal, so `deciders: []` no longer lets any agent close a task through a proposal. `undo` that would reinstate an obviation applies the same link check as `obviate` and is refused when the link no longer resolves. When a bank record arrived by sync, so no local event wrote it, recheck's baseline is the record's own `checked_at` (or `since`): only local events after that instant count, so older local events, creation included, are no longer false triggers. Known limit: a synced transition that returns to the watched state (done, then reopened, on another replica) is not detected, because sync writes no events and the saved-state fallback sees no net change; sync events are out of scope for this release. Event times are written by the wall clock while `since` takes the operation's `now`, so a caller that supplies a far-off `now` can shift this baseline. Fourth amendment (round 4, 2026-12-10): over HTTP any change to or from type person is refused, demotion included, in single operations and batches; an HTTP import of a new obviated record needs the caller to hold `bank.obviate` and a resolvable link (local import keeps local trust); the generic `create`/`update`/`action` CLI passes `--as`/`DAYMARK_ACTOR` like the plain verbs. Admission (S08): the bank record is needed by the product triage, the maintenance ritual and agent hand-off clients, and a note cannot be filtered out of the working views. |
| A31 Project handoff and steering read | Derived, read-only `handoff` view (`Tasks.handoff`, `daymark handoff`, MCP `view=handoff`) and `handoff-first` rank strategy over existing priority, notes, ownership, questions, state, and event history; no schema change | Keeps steering out of the kernel (S08): reads existing priority, attributed notes, `assignee_id`/project lead, `delegate_id`, `daymark.question`, claims, event log (`seq`, `operation_id`), and local `seen_mark` in one read snapshot. Explicitly separates `seen` (digest cursor) from `answered`/`picked_up`, re-flags revisions made after a prior acknowledgement (`changed_after_ack`), excludes banked tasks (counting them in `counts.banked`), and reuses existing write verbs (`note` and `claim` gain optional `expected_version` / `--if-version` guards alongside `edit`, `answer`, `done`, `release`, `wait`, `resume`). Event scans read the most recent 5,000 workspace events (`history_truncated` when older events exist before the tail window) and tasks without full in-window history set `event_history_missing` and fall back to note order; CLI `handoff` opens databases read-only (`mode=ro`). |
| A32 Awaiting triage is one fact | A capture awaits triage while it is a live, unbanked, parked task in a project that either sits in the project's `triage` stage, or sits on no stage, was captured by `intake` and has no `triage` disposition. `views.awaiting_triage` is the only definition; `agenda`, `prime` and orientation report an `untriaged` count, `roadmap` lists the items under Triage, `plan` lists the stage-less ones apart as `untriaged` | Observed on 0.13.0: `intake` on a project with no `triage` stage wrote a parked task that `roadmap`, `plan`, `projects`, `ready`, `agenda`, `inbox` and `prime` all left out; only `find` returned it. A parked, stage-less capture was indistinguishable from a task a person shelved with `park`, so no view could list one without the other. `intake` now records the fact in `metadata["daymark.intake"]` (`{"untriaged": true}`; `false` for a capture taken with `--active` or `--bank`), and any `triage` disposition (accept, stage, icebox, dismiss, duplicate, bank) on a capture sets `untriaged` to `false`. The flag has three readings: `true` awaits triage, `false` does not, and a record that is missing or says nothing leaves it to the create event. On a project with no icebox stage `triage ID --icebox` already succeeded in 0.13.0 and left the task parked; it now also records the decision, so the capture leaves the queue. A task that was never captured keeps its 0.13.0 results and gets no intake record: `triage ID --accept` on an open, stage-less task is still refused as nothing to update. A note is not a decision, and neither is `park`. Leaving `parked` (accept, `resume`, cancel) or being banked also ends it; banked items stay out (A30). The working views say one count line and never put a capture in `ready`: collecting must not clutter the day. Captures written by 0.13.0 or earlier have no record, so for a parked, stage-less project task without one the view reads the task's create event and counts it only when that event wrote the task parked on no stage or in `triage`. That is what `intake` wrote: `add` creates open work or work on a named stage (`add --stage backlog` is parked work, not a capture), and `park` is always a later update. It is a heuristic, not proof: a generic `create` of a parked, stage-less task looks the same and is counted. A task still at version 1 is what its create wrote, so it answers from its own record; only an unmarked, stage-less, parked task that has changed since needs its create event, and those are read in one statement per view call, however many there are. There is no backfill or migration. Cost, measured in process on a synthetic workspace of 20,000 tasks with 2,000 captures and 3,000 person-parked stage-less tasks (CPU, median of 25 interleaved rounds, 2026-12-14): the working views read the parked tasks once for both the `banked` and the `untriaged` count, which takes `prime` from 153 ms on 0.13.0 to 188 ms and `agenda` from 120 ms to 155 ms. About half of the added time is the one create-event lookup per person-parked stage-less task, which only a stored marker on those tasks could remove. Known limits: an earlier capture that arrived by sync or import has no create event, so it is recognised only while it is still at version 1 (`find` still returns it after that); a capture that is resumed and then parked again without a `triage` disposition returns to the queue, because nobody decided; this includes a capture accepted under 0.13.0 (by `resume`, or by `triage --accept`, which recorded nothing then) and later parked. A `triage` disposition made with this release keeps it out. `triage ID` builds its write, the metadata change included, from the read it is versioned against, so a replay with the same operation ID returns the first result and a concurrent metadata change is a conflict that is retried, never overwritten. The marker is ordinary metadata: any workspace writer can set or clear it, so the queue is a working list, not an audit record. No stored-schema change: `metadata` is the existing home for plugin-grade data (as `daymark.question` is), and admission to a typed field (S08) can follow if a third client needs it. `plan.rollup` is unchanged: a capture is not work yet, like a proposal. `triage` with no ID (`Tasks.triage_queue`, MCP `view="triage"`, `GET /v1/triage`) lists the same items oldest first with their age; it is a kernel read (a fact with one definition), not a strategy: it neither ranks beyond capture order nor advises. Two inconsistencies were left here: `bank ID` on a capture was not recorded as a triage decision while `triage ID --bank` was, and the Triage line of `roadmap P` on a product project counted every task that read as the `triage` stage, a superset of awaiting triage. A36 settles both. |
| A33 An intake source is an address, not an identity | `intake --source` text is kept in `metadata["daymark.intake"].source` on every capture. Where a read takes an exact source, a `system:kind:id` text names the owner of that kernel source reference; only when there is none does it name the live capture that recorded the same text. An ID always wins over a source of the same text; more than one matching capture is a `conflict` listing the IDs | Observed on 0.13.0: `prime` says to use an exact source in place of an ID and `roadmap` prints `telegram:70:5` beside a capture, but `show telegram:70:5` and `show --source telegram:70:5` both answered `not_found`. Exact sources resolve through the kernel's `source_refs` index, which only `add`, `propose` and `remember` write. `intake` stored its source as the value of a project field named `source` and dropped it when the project declared none. The alternative, writing a kernel source reference from `intake`, was rejected: a source reference is unique in a workspace, so a second capture from the same message or ticket would start being refused, which changes what `intake` accepts and cannot cover captures already stored. So the text stays a label and resolution does the work, in one place (`Store._source_owner`): `show` in every form, `find --source`, MCP `show` and `GET /v1/source` all pass through it, locally and over HTTP. Text given in place of an ID is tried as a source only when it has the shape `system:kind:id` and no entity has that ID. The filtered search keeps its contract of at most one exact match, so it refuses an ambiguous source as `show` does. Amendment (audit, 2026-12-14): the owner of a kernel source reference wins outright, archived or not, and labels are consulted only when no entity owns the reference; otherwise setting a `source` field value on any task (`edit --set source=gh:issue:1`) would turn a working `show --source` into a conflict. Label matches leave out archived and cancelled tasks, so finished work does not shadow the live capture. `intake` trims the source. Second amendment (audit, 2026-12-14): it does not refuse text for failing the source-reference limits. That refusal lost captures 0.13.0 took (a deep-link URL has more than two colons), and for a capture verb a refusal is the worst outcome; such text is kept as a label that is shown but is not an address, and `show TEXT` answers `not_found`. A blank source is taken as none, as 0.13.0 took it. The only length limit is 10,000 characters, which is what 0.13.0 enforced through the text field value on a project with a `source` field (it enforced none where the project had no such field, because it dropped the text). Costs and limits, stated: a source read that finds no kernel owner scans the workspace's live tasks for a recorded intake source (a substring test, then a JSON filter in SQLite, not an index), while a read that finds one costs what it did before; the HTTP boundary redacts error details, so a remote `conflict` names no IDs and `triage` or `roadmap` tell the items apart; free text that is not `system:kind:id` is shown but is not an address; no write verb takes a source; a capture from 0.13.0 or earlier resolves through its `source` field value where the project had one and is otherwise unrecoverable by source, because the text was never stored. Not decided here: refusing a duplicate capture by source, which is the adapters' operation ID today. |
| A34 Capture provenance is a flat record on the capture | `intake` takes repeatable `--meta KEY=VALUE` (`meta={...}` in Python, `set: ["KEY=VALUE"]` in MCP) and keeps it at `metadata["daymark.intake"].meta`. No new kernel field | Capture adapters were appending a footer to the description (channel, received time, original path, content hash, attachment hashes), which mixes the person's words with machine facts and cannot be read back reliably. The existing `--set FIELD=VALUE` convention is for values of fields a project declares and types; provenance belongs to the adapter, not the project, so it reuses the spelling (repeatable `KEY=VALUE`) under its own flag and lives where plugin-grade data already lives (`metadata`, as `daymark.question` does). Admission (S08): one kind of client, the capture adapter, needs it stored and no invariant depends on it, so it does not enter the typed kernel; promote it if three clients come to rely on particular keys. The kernel does not interpret the keys and nothing searches them. Limits keep it a record rather than a document: keys of 1 to 64 letters, digits, `_`, `.` or `-`; scalar values (text of 1 to 2,000 characters; from Python also booleans and finite numbers, integers within 2^53 - 1); at most 50 keys; a repeated key is refused. A list, such as several attachment hashes, is spelled as numbered keys (`attachment.1.sha256`). Keys are stored sorted and the request is hashed canonically, so a replay with the same operation ID returns the first capture whatever order the pairs arrive in, and the same operation ID with different pairs is a `conflict`. A `triage` disposition changes only the `untriaged` flag (A32); source and provenance stay. Provenance is what the adapter reported, not evidence: it is ordinary metadata that any workspace writer can change, and a hash in it proves nothing by itself. An `intake` operation recorded by 0.13.0 or earlier, whose request carried no intake record, replays when retried with the same operation ID and arguments: on a conflict for an operation that exists, `intake` repeats the request in the earlier shape, which can only replay. A retry that adds provenance is a different request and conflicts. |
| A35 An assigned agent with no delegate is the doer | Inbox `to_do` also holds a ready task assigned to the reader with no delegate and `next_move` unset or `agent`, when the reader is a registered actor of type `agent` | Observed on 0.14.0: after `edit ID --assignee AGENT --move agent`, `show` reported `whose move: AGENT (agent, next_move)` and the task was ready, yet `inbox --for AGENT` held nothing until `--delegate AGENT` was added. A25 put a task in `to_do` only through `delegate_id`, and A23 only for `next_move` `person` (or `answer`), so work handed to an agent by assignment alone was invisible to it while `whose_move` already named it. The delegate rule now has one fallback: with no `delegate_id`, an agent assignee is the doer, for the same moves (unset or `agent`). A task with a delegate belongs to the delegate only, so an agent assigned a task that is delegated elsewhere does not see it, and a task both assigned and delegated to one agent is listed once. A task carrying an open question is left out: it is the answerer's move. A task already in the reader's `followups` stays there only, so one task wakes the agent once (the second case observed: a follow-up for an agent, also assigned to it). A01 readiness applies as before (waiting, parked, proposed, finished, archived, not yet started, blocked, or claimed by someone else stay out). Deliberately not changed: a person reader (a `person` actor or a legacy `kind: person` record). A person is usually the accountable owner of work marked `--move agent` for any worker's `take`, and of tasks with no move set; putting those in `to_do` would wake the person for every task they own, so A23 still shows a person only their `person` and `answer` moves. `whose_move` is unchanged and still names such a person; inbox is narrower than `whose_move` there, as it was. A `service` actor and an unregistered name get no assignment rule, and the project-lead fallback of A23 does not extend to agent moves, as `whose_move` does not extend it either. The rule lives in `Tasks._inbox_to_do`, which the CLI, the Python API, MCP `view=inbox`, the HTTP client, `inbox --all-workspaces`, the digest and the open ritual all read. No stored-schema change. |
| A36 One triage queue: every verb that decides a capture records it, and the roadmap lists the queue | `bank ID` on a capture awaiting triage sets `metadata["daymark.intake"].untriaged` to `false`, exactly as `triage ID --bank` does. One helper (`Tasks._capture_decided`) writes the record for `bank` and for every `triage` disposition. A task in a project's `triage` stage that has no intake record gets one from any of them. The Triage section of `roadmap P` and `health.triage_count` are the triage queue for that project (`views.awaiting_triage`), nothing more; proposals move to their own `proposed` list with `health.proposed_count` | Observed on 0.14.0: intake, `bank ID`, `resume`, `park` returned the capture to the triage queue, while the same steps with `triage ID --bank` kept it out. Banking is a decision whichever command makes it, and A32 already said a banked capture stays out. The record is written only where a decision is being made on something that awaits one: a capture whose flag is `true`, an unmarked capture from 0.13.0 or earlier that the queue lists, and (new here, for `triage` as well) an unmarked task sitting in the `triage` stage. That last case was a hole in A32: a 0.13.0 capture on a product project was accepted, iced or banked without a record, so `resume` then `park` took it off its stage and the create-event rule put it back in the queue. A task that was never captured still gets no record from `bank`: an open task, a task a person shelved, and a capture taken with `--active` or `--bank` are written as 0.14.0 wrote them. `park` and a note remain no decision (A32), so a capture resumed and parked again without one still returns. Not repaired: a capture that 0.14.0 banked with `bank ID` keeps `untriaged: true` and returns to the queue if it is resumed and parked; banking it again, or any `triage` disposition, records the decision. There is no backfill. Replay: a retry rebuilds its request from the record the first attempt read and writes the record only if the first result shows it was written, so an operation recorded by 0.14.0 (no record in its payload) replays unchanged and stays undecided. Two replay defects in the same writes were fixed with this, because a write that changes must replay: `bank ID --op X` without a note never replayed on 0.14.0 (the retry sent back the `since` stamp the kernel adds), and `triage ID` or `bank ID` with a note rebuilt the request from the task as it is now. A retry of `bank` or `triage --bank` that asks for another recheck date or other watched records is a `conflict`; `triage --bank` used to return the first result whatever date the retry gave. Cost: `bank ID` on a parked, stage-less, unmarked project task asks the triage queue for that project once, as `triage ID` does; on any other task it reads nothing more. No stored-schema change. Known and left: `bank keep ID --op X` does not replay (the retry's `checked_at` is spelled differently from the first request's); it was so in 0.14.0 and is not changed here. The roadmap: observed on 0.13.0 and 0.14.0, a product project whose queue held one capture showed `Triage (4)`, the other three being a task added and parked, a backlog task resumed and parked, and a decided capture resumed and parked. None was put in the `triage` stage. A parked task with no stage of its own reads as the board's first parked lane (`plans.home`), which on the product board is Triage, and the roadmap sorted by that resolved lane. "Everything that reads as the triage lane" was never the intent: the command, the guide and `docs/agents.md` all call the section the triage queue, and A32 lists the superset as an inconsistency. So the roadmap asks the one definition instead: a task is under Triage when `awaiting_triage` says so (in the `triage` stage by its own stored stage, or listed by the plan as `untriaged`). The parked tasks that are not waiting for a decision fall to the horizons like any other work: under their `horizon` value when they have one, otherwise `unassigned`. The text view prints that list as "No horizon (N)" after Later and counts it in its first line (amendment, audit 2026-12-14: it first printed only Now, Next, Later and Triage, so these tasks left the text a person reads and stayed only in the JSON; a task must not vanish from a view because it was reclassified). The section holds unplanned work, parked or not, which the text view had never printed before; it prints the first 50 and counts the rest, because this view is a summary and `plan` is the list. Second amendment (audit, 2026-12-15): a parked task on a board with no parked stage has no lane, so it was in neither `plan` nor `roadmap`, and a capture banked, resumed and parked on such a project fell out of both once banking decided it. `plan` now lists such work as `unstaged` and the roadmap takes it in. The triage test now runs before the test for a container type, so a captured initiative is under Triage as the queue says, and an initiative with nothing in it is listed as work until it has a child. Otherwise the `plan` board is unchanged and still shows them in the Triage lane, because there a lane is a stage, not a claim about decisions. Proposals were also listed under Triage. A proposal waits for a person's accept or dismiss, the queue has never held one (A32: status `parked`), and leaving them in would keep the two counts apart, so the roadmap lists them under `proposed` (text: `Proposed (N)`), as `plan` and `agenda` already list them apart. Any reader of `roadmap.triage` that looked for proposals there must read `roadmap.proposed`. No added read: the roadmap is shaped from the plan, which already carries the stored stage and the `untriaged` list. |
| A37 Simple idempotent agent registration | `register` (`Tasks.register`, `daymark register [NAME]`, MCP `daymark_act` `action="register"` and `daymark_view` `view="actors"`) registers an `agent` (or `service`) actor idempotently, defaulting `NAME` to `--as`/`DAYMARK_ACTOR`, deriving a slug ID and matching messaging principal, and returning an already-registered matching actor without error | `actor add` defaulted to `--type person` (which A30 forbids non-persons from creating), generated random IDs when `--id` was omitted, failed on repeat calls, had no MCP surface, and unknown-actor hints told agents to run `actor add --type person`. Keeping `actor add` unchanged preserves existing person-registration scripts and tests, while `register` gives agents one safe, idempotent command across Python, CLI and MCP without weakening A30 person-name reservation. No stored-schema change. |

## Decisions for projects

Decision date: 2026-11-13. Chosen by the implementing agent under the
commissioner's delegated routine-decision authority, open to reversal. A project
can be as plain or as structured as the work needs: each piece below is optional
and independent, and a bare project behaves as before. They also give an
application what it needs to show and edit a project with Daymark as the system
of record. C08 and C11 stand: this is a stored model with a read and write
surface, not a scheduler, and there is no third-party interchange guarantee.

| Decision | Default chosen | Contract and limit |
|---|---|---|
| P01 Stages | A project may define up to 30 ordered stages `{id, label, status, color?}`; a task has an optional `stage` | Lifecycle status stays the truth for readiness; the stage is only where the card sits. A defined set needs at least one open and one completed stage. Colours come from a fixed thirteen-name vocabulary. |
| P02 Default board | A project with no stages reads as To do (open), Waiting (waiting), Done (completed) | Derived, not stored: a task with no stored stage reads in the first stage for its status, so existing projects read as boards with no rewrite. |
| P03 Stage and status, both ways | Moving to a stage sets the task's status to the stage's; a status change by any verb clears a stored stage that no longer fits | Complete, cancel, skip, reopen, wait, resume, accept, dismiss and undo all land the card in its status's first stage. A waiting task may stay in an open stage when the board has no waiting stage. A cancelled task with no cancelled stage is off the board. A proposal sits in no stage and is listed apart. |
| P04 Changing stages and projects | Removing a stage, or changing its status, clears the stage of the tasks it no longer fits | Their status never changes; each such task gets a version and a `stage.reset` event in the same transaction. A task that moves to another project loses its stage (unless the write sets one) and its milestone membership, and goes last there; its type and custom values stay and are reported if the new project does not declare them. Undoing a configuration change is one unit: it also restores the stages it cleared on tasks nobody has written since (`stage.restore`). |
| P05 Manual order (amended) | One order per project: a `rank` key (fractional indexing with an integer part, base 62, compared as text), set only by the `place` action | A task never placed reads as its creation time, so new tasks go last and a placement writes only the moved task: no mass ranking, no version change on tasks nobody touched. Appends and prepends grow keys logarithmically; repeated inserts at one spot add about a character per six. `create` and `update` refuse a rank. Archived tasks keep their place. A new round of a repeating task goes directly after the round it follows. Equal ranks in damaged data still allow a placement. Children are listed in project order under their parent, so a reorder within an epic is a placement next to a sibling. Order is total: by key, then by ID. Placing between tasks that share a key re-keys only the tied tasks after the insertion point; an undo that would restore a key another task now holds moves just past it; a key longer than 128 characters re-keys the whole project evenly. Every key is validated on the way in (including import). `create` refuses `created_at`, which orders tasks never placed. |
| P06 Milestones (amended) | A milestone is a task marked `milestone`, dated by its own dates; other tasks may name it in `milestone_id` | Membership must point at a milestone task in the same project (not itself). The plan reports each milestone's progress, field totals, items ending after its date (`late`) and whether all its items are done. A milestone is reached only when someone completes it, never automatically. Removing the marker later keeps memberships and reports them. A milestone does not belong to a milestone. One that moves to another project releases its members, each visibly (`milestone.detach`). Every unarchived milestone is listed with its status, including a proposed or cancelled one. |
| P07 Plan dates | start = `planned`, else `earliest_start`; end = `latest_target`, else `deadline`; the deadline is also given on its own | `plans.schedule` writes start to `planned` and end to `latest_target`, so a plan move never moves a deadline; a deadline changes only when written as itself. A date equal to the current one changes nothing, so a timed value keeps its time; a moved timed value keeps its clock time. Only dates being written are checked; a start after an end, or a target before `earliest_start`, is refused, never clamped. Clearing a plan's start clears both `planned` and `earliest_start`, so it reads as unset; clearing its end clears `latest_target`, and a deadline still shows through as the end. |
| P08 Plan read and project feed | `Store.plan` reads a project in one transaction: stages, types, field declarations, tasks in order with resolved stage and dates, in-project dependencies (and outside ones), milestones and parents with roll-ups, facts, health, warnings and the head cursor | `Store.changes(project, after)` reads the head and project membership in one SQLite snapshot. It also notices changes to what the project's tasks depend on outside it, its goal, and any person, label or goal it can name. A cursor ahead of the head reads as changed. `Store.projects` reads the workspace once. One blocker rule everywhere (A02): a completed, cancelled or archived dependency, inside the project or outside it, releases its dependent. Date conflicts are reported for live work only. |
| P09 Batch writes (amended) | `Store.batch`: up to 100 operations in one transaction, each with its own operation ID, expected version and receipt; optional `request_id` and `request` | `atomic=True` writes all or nothing and reports the rest `aborted`; `atomic=False` rolls back only the refused ones. With a request ID, a committed batch replays as a unit when the same request is sent again, and a different request under the same ID is a `conflict`. Operation IDs must be text. |
| P10 Externally owned projects | An optional `managed_by` on a project names the system that rewrites it | Advisory: Daymark accepts writes as before; applications that edit plans should treat the project as read-only. Never inferred. |
| P11 Assigning by name | `--assignee` takes a person's ID or exact name, ignoring case | An unknown name is refused, not created; several matches are refused with their IDs. Workspace isolation (A22) is unchanged. |
| P12 Item types and hierarchy | A project may declare up to 20 types `{id, label, color?, container?}`; a task has an optional `type`; hierarchy stays `parent_id` | A type is checked against its project when written. Each parent's children roll up (counts by status, percent done, estimate, span, field totals); `tree` reads to a depth. A child of a non-container type, or a parent outside the project, is a warning, never a refusal. A3 stands: a parent with open children is not ready. Every parent in the project rolls up its children whatever its own status, and the roll-up carries that status: a cancelled epic's children are still work. |
| P13 Goals (C15 amended) | A goal has a target date (its plan end), its status, and an optional single `measure` `{label, target, current?, unit?}` | `goal_plan` rolls up the projects linked by `goal_id` and tasks linked directly: progress, counts, and live items at risk (overdue, or ending after the target). The measure is kept by hand: no formula, history or key-result tree. |
| P14 Custom fields | A project may declare up to 50 typed fields `{id, label, type, options?, unit?}` (text, number, option, options, date, bool, person, url); a task keeps `values` by field ID | Only values a write changes are checked; an unknown ID or wrong type is refused with the declared list. Removing a declaration or an option keeps every value and reports it as a warning. Filter with `values.ID`; number fields are summed in roll-ups. Points, cost, risk or an iteration are fields, not concepts. An `update` carrying `values` merges per field on every path (null clears one). Numbers are finite; whole numbers are exact within ±(2**53 − 1); anything else is refused. |
| P15 Presets and configuration | Five presets (simple, kanban, milestones, epics, event) write stages, types and fields once | A project never records or enforces a preset. Its configuration (stages, types, fields) reads and applies as one JSON document, part by part, so it can be reshaped in one reviewed write or copied. |
| P16 Project facts and health | A project's dates, lead (`assignee_id`), status and goal are facts; health is counts | Overdue, blocked, unowned, past a milestone, date conflicts, warnings, span and items beyond the target. No score, no colour rating. |
| P17 Dependency facts | Finish-to-start, no lag (C08 stands) | The plan lists each item's open blockers and, as facts, items that start before a blocker ends. Nothing is rescheduled. |
| P18 Iterations | No sprint entity | A time box is a milestone (dated; work counts toward it) or an option field. |
| P19 Schema upgrades are one-way (amended) | Commands opening a writable Store upgrade the file and announce the first upgrade on standard error; the library's reads never upgrade | Back up with the release you are leaving, before installing the new one (`daymark backup` copies without opening a Store). A newer schema is refused, never downgraded. Library reads on a schema the caller has not upgraded refuse with one `conflict` message. `Store(path, upgrade=False)` refuses an old schema without writing; a read-only connection on an old schema gets `conflict`. |

## Decisions for the kernel and strategy split

Decision date: 2026-11-15. [Architecture](architecture.md) gives the design and
[the research digest](research/working-methods.md) the evidence.

| Decision | Default chosen | Contract and limit |
|---|---|---|
| S01 Three layers | Kernel, strategies, plugins | The kernel stores facts and enforces invariants. Ways of working live above it and can be swapped per workspace. |
| S02 Strategies advise | A strategy returns an ordering, notes and suggestions; it never writes | A suggestion becomes a task only through `propose`. A test forbids the strategy package from importing the engine. |
| S03 Evidence labels | Every strategy states clinical, practitioner, folk or convention | Shown by `daymark strategies`. A label describes the idea, not Daymark's implementation of it. |
| S04 Plain is the default | With no profile chosen, `advise` uses the eligibility and order of `ready` | Optional waiting checks honor the recorded earliest start and use elapsed time since the last task update. The ordinary ready page defaults to 20 rows and advice inspects at most 1,000. A person explicitly chooses further changes to the order, limits or wording. |
| S05 Profiles per workspace | Stored as a workspace setting | Settings and their local replay receipts belong to workspace configuration. Entity history and exports omit them. Current HTTP services read the authenticated workspace’s active or named configuration and evaluate built-in stages. Older services use a labeled plain fallback. Preference mutations remain local. A stored entry that can no longer be loaded is skipped and reported. Independent edits preserve its position and configuration until explicitly removed. |
| S06 Plugins load by name | Entry points in `daymark.strategies`, imported only when a profile names one | Installing a package never runs its code by itself. No hook may rewrite a write. |
| S07 Conditions | A `condition` kind with a judged state; its status follows the state | A condition belongs to a goal, cannot be proposed, parked or repeated, and a write that sets its status against its state is refused. "Met" reads as completed, so existing dependency rules apply unchanged. Reopening a met condition marks it unmet; bringing back an archived or dropped one keeps its assessment. Frontier and gap are kernel facts; choosing the bottleneck is a strategy's judgement. |
| S08 Kernel admission | A field enters the kernel when three independent methods or clients need it stored, or an invariant depends on it | Otherwise it is plugin data. Existing fields that fail this test are listed as debt in the architecture document. |
| S09 Personal adjustments | A temporary instruction applies to one advice request. Named copies and active defaults are explicit workspace settings. | Named copies retain strategy order and parameters, support configuration export, and check their version on replacement or removal. Active settings have a separate revision. Each preference write and its replay receipt commit in one local transaction. A version-guarded undo restores the active setting preceding a change. Configuration receipts stay outside entity exports. |

These choices deliberately avoid parity claims with any surveyed product. A future
feature should reopen its linked decision with a concrete use case, migration
impact and a regression test, rather than inherit a vendor's label without its
meaning.

## Harness adaptation

The [implementation review](implementation-review.md) inspects pinned upstream
source and test harnesses without executing or copying them. For this release,
borrow the independent reference-model technique through bounded deterministic
operation histories (`tests/test_state_sequences.py`): five seeded histories,
forty command opportunities each, two isolated workspaces, deliberate stale
writes, replay, restart and native snapshot transfer. The reference model tracks
only expected title/status/version and cannot stand in for the implementation's
own database logic. Barrier/lease and subprocess-crash regressions remain separate.

Adding a property-testing runtime is deferred; a new dependency is unnecessary to
exercise this bounded contract. A useful future generated trace should become a
small explicit regression before broadening the trial. Neither a bounded run nor
an inspected upstream test is a proof of all interleavings or deployment behavior.


## Starting a session

The full MCP primer describes native tool arguments. The CLI primer describes
shell commands. Initialization names the first scoped read so a request about
one setting can stay there from the start. [Cold client comparison](research/mcp-client-trials.md#choosing-the-first-read)

Show the current workspace, actor and live work before the command guide.
A returning session can opt into a brief view. Over HTTP the credential selects
the workspace and actor. Ready counts and task listings use the same claim
perspective, including work claimed by the current actor. The count includes
every matching task, even when only the first page is displayed.


## MCP results and retries

Clients negotiate a supported, dated protocol revision. Invalid requests return
JSON-RPC errors. A well-formed tool call that Daymark refuses returns an error
tool result so the agent can correct it. All write tools accept an operation ID.
Revisions with structured results expose the committed ID and version alongside
the existing human-readable line. A receipt describes the original write.

### Taking work from an agent queue

`take` uses the canonical ready order and selects only an unclaimed task
whose recorded next move is `agent`. This lets a worker request one piece of
authorized work without treating every open commitment as delegated. A named
local actor or an authenticated HTTP principal owns the claim. Selection,
the version check on the selected entity, and its ordinary claim event
share one database transaction. The workspace-level request uses expected
version zero because it names no entity. Its receipt binds the actor, scope, context
and lease duration to the selected task or the empty result. Replaying a
selection cannot claim more work.


## Initializing a project folder

`init --here` selects the current folder explicitly. If an explicit database
setting points elsewhere, the command reports the conflict before creating
either database. In a project store, Daymark writes ignore patterns for its
SQLite file and SQLite sidecars when the directory has no ignore file.
The project owner controls existing ignore rules. Project instruction updates
remain opt-in and preserve the text around Daymark's marked section.

Ordinary workspace display commands require a recognized Daymark file.
Previously a typo created an empty database, and a read of another tracker’s
SQLite file installed Daymark tables there. An explicit first write can still
initialize a new file. Recognized older Daymark databases follow the usual
upgrade rules.

### Accepting a proposal with a recorded wait

A proposal created with `--waiting-on` records a dependency on an outside
person or event while the proposal awaits a decision. On acceptance, its
status becomes `waiting`. Without a recorded wait, acceptance makes it
`open`. This preserves the same actionable state as direct capture with
the same fields. `accept` and `dismiss` accept an optional reviewed-version
precondition across the plain verbs, CLI and MCP.


## Reading by context

A context filter selects explicit membership in a context in the current
workspace. Filter before ranking and limiting. Prerequisites, child work and
claims elsewhere in the workspace still determine eligibility. The ordinary
ready list includes untagged work. A missing context ID produces a diagnostic
so the caller can discover the available IDs.


## Recording a waiting reason on existing work

Setting a nonempty `waiting_on` on an unarchived open task takes it into
waiting in the same edit. A waiting task can have a reason added, changed or
removed. Resuming is an explicit action. Editing a reason preserves a
proposal, a closed task and an archived task in their existing state. The
engine applies this inference after validating an operation receipt so that
an identical retry of an earlier release's edit returns the recorded result.


## Retiring remembered facts

Memory remains shared workspace context. A recorded scope gives the fact
an area of applicability and is visible in the startup preview. A source
names where it came from. `forget` checks the target is a memory in the
same transaction as archiving it. A review token or expected version can
guard a retirement. Ordinary archive receipts for memories from earlier
versions still verify and replay. Archive retains the record and its history.


The contributor source distribution includes the command guides, skill and
verification scripts. An installed CLI prints its matching agent skill with
`onboard --skill`. The project onboarding snippet asks agents to keep other
trackers authoritative for the commitments they already own.


## Resuming after a compact startup

Compact startup includes a portable checkpoint bound to the workspace and
the event at the returned cursor. Checked activity paging rejects a missing
or different boundary, including a workspace switch. It can resume after an
intact native transfer. Integer cursors and their response shape remain
available. Native import can merge materialized entities independently of
events, so a fresh read of affected records is required after such a merge.


## Interpreting a one-off local clock reading

An explicit Daymark timezone (Python, `--tz` or `DAYMARK_TZ`) must be an IANA
zone. A typo previously let the environment setting silently select the host
zone. This could attach a reminder to a different instant. The CLI now gives
an actionable error before capturing work. Host timezone discovery still
handles systems whose generic `TZ` value is a POSIX expression.

An explicit local clock reading denotes one instant. If a timezone
transition skips it, the person chooses an existing time. If the clock
repeats it, the person chooses the numeric offset. A dated input with an
explicit offset already identifies an instant. This applies to absolute and
relative inputs with clock times, including the supplied anchor of a series.

Recurring rules continue to advance through a gap and select the first
occurrence of a repeated slot when generating future occurrences. Existing
operation receipts retain their original interpretation, including the
historical handling of gaps and repeated hours.


## Restoring a recorded prior state

Entity history uses the workspace event number preserved by native export.
Undo requires the latest event to describe the current materialized record,
or a matching deletion to describe the absent record. Older event shapes
are compared after applying today's defaults. A sparse restore that lacks
this evidence needs the corresponding native events or an explicit edit.

## Setting revisions across schema 6 clients

v0.5.0 and the development version share the same SQLite setting rows.
SQLite triggers increment the revision on insert, changed value and delete,
even for an older writer. A deletion retains the revision so a later
recreation cannot reuse an old version. Entity-only readers can open an
untouched v0.5.0 file. The first writable open installs tracking in the
owner's transaction before guarded settings reads become available.


## Undo after a concurrent change

Undo reverses one verified latest event. If another write wins between
reading that event and trying to undo it, Daymark reports a conflict.
Automatically repeating the action against the new head would reverse a
different event. A matching successful receipt still replays exactly.
For an earlier field change, the caller can inspect history and submit a
guarded edit after checking intervening work.


## Restoring visibility

Unarchive is a plain verb for a versioned update of the archive flag. It
retains lifecycle status, completion time, waiting reason and source identity.
A fresh restoration of a visible record returns a conflict. Identical retries
return their original result. A fresh acceptance requires a visible proposal.
Existing accepted-operation receipts replay and the decider policy still
governs both acceptance and dismissal. Unarchive uses existing record and
event fields, including the recorded update in activity history.

A delayed wait or resume refuses finished and archived work at the version
being changed. Restarting a finished task requires an explicit reopen.
Receipts for earlier successful waits and resumes still replay.


## Correcting a recurring occurrence

Fresh skip and completion of a recurring round require a visible unfinished
occurrence. A one-off task can be cancelled. A successful skip from an older
release remains replayable under its original operation ID. Reopening or
undoing the outcome of an earlier round preserves every materialized later
round, with its distinct occurrence identity, notes, claims and reminders.
The next slot already reserved by a later round stays reserved after a
correction or deletion.


A new recurring task without an explicit first date uses the first rule
match on or after the current local day. The same default applies when an
undated one-off joins a series. An explicit first plan or deadline is
preserved and counts as the first occurrence even if it falls off-pattern.
For Tuesday January 1, 2030 followed by Fridays with COUNT=2, the final
round is Friday January 4. Existing materialized records and receipts
keep their dates. [Calendar trial](research/recurring-work.md)

## Starting from a terminal

Running `daymark` with no arguments prints a compact starting guide and
exits successfully before database selection. It introduces folder-local
setup, pending proposals, session pickup and command-specific help. Full
`--help` keeps the parser-generated command and option index. Commands
missing their own required arguments retain their usage errors.

The guide occupies 17 lines at 80 columns and also appears at the end of
full help, where an ordinary terminal leaves its cursor. In a synthetic
80×24 terminal, fresh Claude Code sessions saved one pending proposal in
the intended folder on v0.5.0, the development baseline and the revised CLI.
They used 21, 21 and 15 command or scroll calls respectively. With scrollback
unavailable, separate baseline and revised sessions used 20 and 10 commands.
Both found the proposal again. The counts describe these individual agent
sessions.

Local health, policy and export commands also require an existing database. A
misspelled path previously produced a zero-item export or a decision policy naming
no restrictions. Explicit initialization preserves the mode of an existing file.


## Guarding local decider policy edits

A policy handover replaces the full decider list. An editor working from the
previous list can overwrite that handover by applying their earlier review.
The opt-in local workflow carries the observed version and a stable operation
ID. A retry returns the original write result. The default CLI output and
unconditional writes remain available to existing callers.

The policy row keeps its existing format and remains authoritative. SQLite
tracks its revision even when an older client writes it. Existing local
configuration receipts provide replay without a schema marker change. The
native backup covers this state. Logical workspace imports keep destination
authority and local policy receipts.


## Questions, watching and follow-ups

A review of one deployment's records showed where shared work fails. Most
questions put to a person through an agent ledger were answered in
conversation and closed by the asker, not answered in the ledger. Most open
items belonged to a session that no longer existed. Some answers given after
a long wait reached no agent. A hosted agent message board
([Vercel Board](https://vercel.com/docs/board/concepts/tasks), 2026-11)
supplied the mechanisms to compare against.

| Choice | Decision | Why |
|---|---|---|
| Where a question lives | In `metadata["daymark.question"]`, with its wording and the answer as notes | Four clients store a question with options and an answer, which meets the admission rule (S08). It stays plugin data for one release so no embedding application needs an upgrade; promote it to a typed field with the per-kind record split (K1). |
| Asking gives the task up | `ask` releases the claim and sets `next_move` to answer; `answer` restores the earlier `next_move` | The answer must not depend on the asking session surviving. Any worker can take the task and read the thread. |
| Who may answer | Anyone but the asker; the asker may relay a named person's answer, recorded as relayed | Most answers arrive in conversation, so a rule that forbade relaying would be bypassed. An actor name is still a label, not proof. |
| Waiting | `watch` reads the event log after a cursor and returns the last event examined | A cursor, not a subscription: nothing has to stay running, and a change made before the watcher started is not lost. Own writes do not wake the watcher. A timeout is a distinct result with exit 8. |
| Follow-ups | An ordinary agent task with an earliest start, created by `followup` | A reminder needs a person and a delivery channel. Ready work needs neither and survives the session. Intervals use `min`, `h`, `d`; a bare `m` is refused because `+Nm` already means months. |
| Claims stay advisory | No fencing of a lapsed holder's writes yet | A person must be able to finish a task an agent holds. `--if-version` already fences a worker that keeps the version from `take`. Revisit if two workers are seen settling the same task. |
| Not adopted | Channels, free-form messages between agents, two-way sync, per-channel grants | Messages hang off a task. Other systems are linked with a source reference, not mirrored. |


## Who is woken, and what waits

Two agent message boards were reviewed in 2026-11: [TalkTo](https://github.com/plannotator/talkto)
(Apache-2.0, integrations MIT) and [chirp](https://github.com/CryogenicPlanet/chirp)
(MIT). Both found that the cost of shared work is attention, not storage:
every message can start a turn. No code was copied.

| Choice | Decision | Why |
|---|---|---|
| What wakes an actor | Only what is addressed to them by exact name: a question to them, an answer to their question, their ready follow-up, an `@name` mention | Both boards wake on direct messages and exact mentions and hold everything else. Fuzzy names wake the wrong agent. |
| How a scheduler decides | `inbox --count`: counts and a cursor, no task text | A wake carries ids and counts, then the agent pulls with its own cursor (TalkTo's wake notices carry no message text). Keeps instructions out of the trigger. |
| Answers waiting | Stateless: the answer is the newest note on the task | Needs no cursor, so a new session of the asker still finds it. |
| A person's view | A per-reader seen mark, monotonic, no event; the digest reads without marking | chirp keeps unread for people and cursors for agents apart, and background reads never mark. A digest that marked would hide what the person did not read. |
| Summary caps | Up to eight tasks, three names each, 100 characters of the latest words | TalkTo's held-message summary uses the same shape. A digest must stay readable on a phone. |
| Not adopted | A self-editing board; webhooks that retry forever unsigned; a post count called a standup; agent-to-agent direct chats | Daymark keeps kernel rules out of reach of agents, and messages hang off a task. |

## Steering a shared outcome

Decision date 2026-12-17. These defaults are reversible. The approach is
a design hypothesis. A synthetic exercise demonstrates the handoff, with
no estimate of its effect on a team's real outcomes.

| Choice | Default | Reason |
|---|---|---|
| Evidence for a goal | A separate condition, assessed explicitly | A failed attempt can supply the decisive counterexample. A task count cannot express it. |
| First contribution | `guide` offers one move per open goal. `guide GOAL` shows the competing routes and already available work. | A participant should be able to find a contribution before receiving an assignment. A read has no side effects. |
| Reuse | `link` adds one `advances` edge. `path` creates an inert proposal with a test, stopping rule and reviewer. | A plan may already exist. Copying creates competing owners. |
| Handoff | `report` uses the task's existing question and returns its claim. Daily opening excludes pending path reviews from execution. | A review needs one named reader. It should not compete with a one-click completion action. |
| Who may review | The named reviewer with the current key, distinct from the reporter. No relay or grant. | A separate judgment is necessary for a disputed claim. Local actor labels still require trust. Ordinary questions retain their existing rules. |
| Pending review | Hold the task's identity, links, terms and disposition stable. Keep notes open. Only the reporter can withdraw by explicitly cancelling the task. | A board move, a second worker or an undo must never strand a review. Withdrawal preserves the result and records who cancelled it. |
| Concurrent inputs | Recheck the condition, open goal and proposal prerequisites when writing. Bind supplied versions and original actor selections to the request digest. | A participant can act on an earlier read. A later directory edit must not change a receipt. |
| What resumes work | Only an explicit Continue. A note, Change course or Stop waits on the reporter. | A worker must not pick up a stopped experiment simply because a person answered. A hold is reversible. |
| Evidence guard | Pair `--if-version` with `--if-evidence` on a reviewed judgment. | A contrary report changes a linked task without advancing the condition. Compare the goal, prerequisite and work snapshots in the same transaction. |
| Shelved work | Preserve live claims, outstanding reviews and unassessed reports in team guidance. | Moving work off a list cannot discharge an obligation or retract an observation. |
| Reassessment | Match the latest judgment to its event and receipt, including legacy operations. A later note does not consume the prompt. | Repeating a verdict is meaningful. Missing receipts must not attach prior evidence to a newer verdict. |
| Storage | Optional `daymark.path` and `daymark.assessment` metadata, source references, ordinary task state and notes. No new entity fields. | S08 favors existing facts. Request guards protect live transitions in current stores. Imports and older embedded stores can bypass them. |
| Retry | A combined update and evidence note uses the caller's operation ID on the final note. Reconstruct older payloads on retry. | A plain update sharing that ID must never silently reuse the first half of the pair. |
| Parallel work | `swarm` suggests tasks on less covered conditions first. `join` uses the same rule under the claim lock. A worker with a live claim or review obligation on the goal gets no new selection. | Different people and agents can cover more independent questions. A dedicated delegate and the chosen bottleneck break ties before ordinary priority. |
| Limits | Preview eight rows per group. Use a cooperative limit of three claims per goal and a 60-minute lease by default. A direct claim still counts and can exceed it. | Bound the handoff and make concurrent work visible. The right team size and lease depend on cost, independence and reviewer capacity. |
| Standing grants and preparation | Reject padded grantees. Bind retries to the original request, including every step, and keep local `ask` decisions under the same lock as the grant check. Historical receipts confer no current authority. | Retrying an old grant after revocation must never restore authority. An appended step requires new intent. |
| External execution | Use the versioned [work exchange](work-exchange.md) for delivery by the operator. Render only an accepted check held by that worker. A receipt returns the live claim for independent review with signal `inconclusive`. | A job can succeed by finding a gap. The operator must pin the trusted runner and original offer. Two portable events allow either side to change independently. |
| Workflow templates | A static Open Factory Spec 0.2.0 tree demonstrates the roles, human gate and separate rubric. Nothing is auto-imported. | Workflow declarations and execution receipts have different lifetimes. An approved task conveys no authority to execute supplied hooks, access credentials or launch further work. |
| Answer handoff | Ordinary `answer` defaults to returning `whose_move` (and assignment when unassigned or held by a person/responder) to the asker; `--to ACTOR` (MCP `to`) hands off to another registered actor. | Restoring a prior `next_move=person` stranded answered tasks on the responder instead of returning them to the asking actor. |
