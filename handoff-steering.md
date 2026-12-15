# Project handoff and steering

Daymark's `handoff` view and `handoff-first` strategy provide a read-only
steering lens over existing Daymark records: task priority, latest attributed
guidance in notes, accountable assignee and delegate, open or answered
questions, task state, and evidence of receiver pickup or progress.

It writes nothing, adds no schema fields, and changes no authority. Writes
continue to use Daymark's existing verbs (`edit`, `note`, `claim`, `release`,
`ask`, `answer`, `done`, `wait`, `resume`, `seen`). All examples below use
synthetic records.

## Commands and surfaces

- **CLI (text or JSON):**
  ```sh
  daymark --as worker-a handoff PROJECT [--for WHO] [--since CURSOR] [--scope NAME] [--include-closed] [--json]
  ```
  Omit `PROJECT` to inspect the whole workspace (optionally narrowed with `--scope`).
- **Strategy (`advise`):**
  ```sh
  daymark --as worker-a advise --set handoff-first [--set handoff-first.limit=5] [--scope NAME] [--json]
  ```
  Promotes ready tasks with changed steering instructions or unacted answers
  ahead of routine ready work and adds notes for changes after acknowledgement,
  seen-only instructions, and unanswered questions.
- **MCP (`daymark_view`, read-only safe):**
  ```json
  {"view": "handoff", "project": "rollout", "by": "worker-a", "after": 0, "json": true}
  ```
  Accepts `project` (or `id`), `by` (actor perspective), `after` (event cursor),
  `scope`, and `json`.

## Operating loop

### For an agent picking up work

1. Run `daymark --as worker-a handoff PROJECT --json` (or `advise --set handoff-first`)
   before routine work.
2. Act on `action_required` first. Items with `pickup.changed_after_ack: true`
   lead the list, followed by open questions addressed to the viewer, answered
   questions awaiting pickup, and new steering instructions (ordered by focus,
   priority 1–4, and latest event).
3. Inspect `latest_guidance_note`, `steering.priority_change`, `question`, and
   `write_guards` (`expected_version`, `review_token`, `question_key`).
4. Pick up or acknowledge with existing guarded verbs and a stable `--op`:
   ```sh
   daymark --as worker-a claim TASK_ID --if-version N --op pick-01
   daymark --as worker-a note TASK_ID "Picked up: starting check." --if-version N --op ack-01
   ```
   - Repeating the same write with the same `--op` replays the original receipt
     with no duplicate note or event.
   - If steering changed after your read, `--if-version` (or `--if-review` /
     `--if-question`) fails with `conflict` (exit 4). Re-read `handoff` before
     acting.

### For a person or lead checking what is unanswered

1. Run `daymark --as pat handoff PROJECT --json`.
2. Inspect `unanswered`:
   - `unanswered.questions`: open `ask` items waiting for an answer.
   - `unanswered.instructions`: tasks whose latest steering note, priority
     change, assignment, or answer has no subsequent receiver pickup or progress.
   - `unanswered.proposals`: `proposed` tasks awaiting acceptance or dismissal.
3. Steer with existing verbs (`edit ID -p 1`, `note ID "..."`, `ask`, `answer`).
   If you revise priority or leave new guidance after a receiver already picked
   up or acknowledged the task, `pickup.changed_after_ack` flips to `true` and
   returns the task to the top of the receiver's `action_required`.

## Seen versus answered

- `daymark seen --through CURSOR` advances a reader's local digest cursor only.
  It records no entity event, answers no question, and is never treated as
  receiver pickup or progress.
- A task whose steering cursor was passed by `seen` without a subsequent
  receiver `claim`, `note`, `update`, `release`, or `complete` reports
  `pickup.seen: true`, `pickup.picked_up: false`, `pickup.answered: false`, and
  `pickup.ack_state: "seen_only"` (or `"changed_after_ack"` if revised after a
  prior acknowledgement).
- An open question whose recipient marked `seen` reports
  `question.seen_by_recipient: true` and `question.answered: false` until an
  explicit `daymark answer` is recorded.

## Key JSON fields

- Top level: `as_of`, `workspace`, `project`, `scope`, `viewer`, `seen_cursor`,
  `since`, `cursor`, `history_truncated`, `counts`, `action_required`,
  `unanswered` (`questions`, `instructions`, `proposals`), `in_progress`,
  `routine`, `other`, `items`.
- Per task in `items`:
  - Identity and state: `id`, `title`, `project_id`, `status`, `stage`,
    `version`, `review_token`, `priority`, `focus`, `next_move`, `waiting_on`,
    `deadline`, `planned`, `ready`, `bucket`, `attention_reasons`.
  - Ownership: `accountable`, `accountable_source` (`assignee` or `project_lead`),
    `delegate`, `receiver`, `whose_move`.
  - Steering and notes: `latest_event`, `steering` (`seq`, `action`, `actor`,
    `operation_id`, `at`, `signals`, `changed`, `priority_change`),
    `latest_guidance_note`.
  - Questions and pickup: `question` (`status`, `key`, `to`, `by`, `answered`,
    `seen_by_recipient`, `answer`, `asked_seq`, `asked_operation_id`,
    `answered_seq`, `answered_operation_id`) and `pickup` (`ack_state`,
    `picked_up`, `seen`, `seen_by_receiver`, `answered`, `changed_after_ack`,
    `active_claim`, `latest_receiver_event`, `latest_receiver_note`,
    `event_history_missing`).
  - Write preconditions: `write_guards` (`expected_version`, `review_token`,
    `question_key`).

## Known limits

- Banked tasks (`status=parked` with a `bank` record) remain out of working
  handoff lists and are counted only in `counts.banked`.
- Event scanning reads the most recent 5,000 workspace events (`head - 5000`
  through `head`) via public `head` and `events` APIs; when older events exist
  before that window, `history_truncated` is `true` and affected tasks set
  `pickup.event_history_missing: true` while falling back to append-only note
  order where no in-window events exist.
- `daymark handoff` opens local files strictly read-only (`mode=ro`, no schema
  upgrades or WAL writes) and marks HTTP clients read-only.
- Over an HTTP client connection, local `seen_cursor` and local `review_token`
  are unavailable (`null`); `version`, `operation_id`, event ordering, and
  `expected_version` guards work across both local SQLite and HTTP.
- Records imported via sparse sync without local events set
  `pickup.event_history_missing: true` and fall back to materialized note order.
