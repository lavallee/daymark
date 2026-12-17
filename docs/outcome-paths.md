# When nobody knows the best path

Start with a result someone could check. Ask who needs it, what would
convince them, what they would dispute, and who may accept the result.
A team can then choose a small test that could change the plan. Revisit
that decision whenever the evidence changes.

## A counterexample that saves a team time

Imagine a team trying to find the first total from which every whole
number is a sum of 3s and 5s. One person suggests 5. The examples 5 and 6
both work. A second participant finds a gap at 7. The team stops the
first approach, keeps the counterexample and tries 8.

Now 8, 9 and 10 have explicit constructions. Adding 3 gives all subsequent
totals. The gap at 7 establishes minimality. Those are two different
conditions, and the rejected path supplied evidence for one of them.

Run `python examples/outcome-paths.py` from a checkout with Daymark
installed. It exercises four simulated participants in memory. The example
does the checks and makes the decisions. Daymark records what happened.
[Try the three views](index.html#paths).

## Find the next contribution

`daymark guide` suggests one move per open goal for the current participant.
`daymark guide GOAL --for WHO` shows the supporting detail, other participants'
moves, links, current versions and the latest report on each path. It reads
the **whole selected workspace**. If a request is limited to a scope, use
`daymark explore GOAL --scope NAME` and keep follow-up searches scoped.

- If there are no live conditions, name something observable that must be
  true. Give prerequisites with `condition --requires ID`. An activated
  bottleneck expresses a preference. It confers no permission.
- Inspect unlinked tasks associated with the goal directly or through a
  project. `daymark link TASK CONDITION --if-version N` adds a connection
  without changing any other links, owner, status or schedule. Only open
  and waiting tasks are candidates. Ask the managing application about
  work owned elsewhere. A link expresses relevance. It adds no dependency.
- Where the way forward is uncertain, propose alternatives with different
  failure modes. Name the test, the observation that warrants a stop or
  pivot, the reviewer and optionally a registered delegate. A path copies
  the condition's scope and prerequisites at proposal time. Recheck them
  before accepting. Later changes do not propagate to an existing task.
- The participant view favors actionable requests for that participant,
  then unassigned choices and other people's moves. Within a group the
  pinned condition takes precedence, then the kind of move, priority and ID.
  Waits and restricted decisions are held back. The advice is a deterministic
  heuristic. Inspect the other choices before committing resources.

## One handoff in an empty folder

Use one shared store and distinct participants. This example starts with
three ordinary role labels. In a service session the credential supplies
the caller's principal. Local labels are cooperative.

```sh
daymark init --here
daymark --as desk goal add "Find the first gap-free total" --id tiles
daymark --as desk condition "Every total from the cutoff works" --goal tiles --id cover
daymark --as solver path cover "Try a cutoff of 5" --id sample \
  --test "Try 5, 6 and 7" --stop "Any missing total" --reviewer reader
daymark --as desk show sample
```

The proposal stays out of the ready queue. An authorized decider reads
the test, cost and stopping rule, then runs `daymark --as desk accept
sample --if-review TOKEN` with the token just read. Use `--json` to read
structured fields. A worker who may proceed claims the task, performs the
check and uses the version from the claim.

```sh
daymark --as solver claim sample --json
daymark --as solver report sample against --if-version N \
  --evidence "7 leaves 7 or 2 after all possible 5s. Neither is a multiple of 3." \
  --ref check:edge:7 --op sample-report-1
daymark --as reader inbox --json
daymark --as reader answer sample "Test three consecutive bases after 7" \
  --choice 2 --if-question KEY
daymark --as solver guide tiles
```

Replace `N` and `KEY` with the actual task version and current inbox key.
A report has one of three signals, `supports`, `against` or `inconclusive`.
It records a note, gives up the claim and asks the reviewer one question
in a single transaction. A report may describe a failure before a test
could run. It never attests that the task was ready or the evidence valid.
A stale edit or another participant's active claim prevents the handoff.
To propose or link work from an earlier read, add `--if-condition-version N`
to `path` or `link`. The store checks the condition and its goal again in
the write transaction. The version on `link --if-version` is the task's.

While the question is open, keep the title, links, terms and status intact.
Participants can still add notes. A reviewer can pair `--if-version N` on
`answer` with the inbox key to detect new context. If the reviewer is
unavailable or the test needs revision, the reporter can explicitly
`cancel` the task. This withdraws the request and keeps the original
observation without recording an answer. Propose a revised test separately.

Only the named reviewer may answer through these verbs. The reviewer
cannot relay a reply or create a standing grant. Choice 1 (Continue)
returns the path to its prior move, subject to ordinary readiness. Choice 2
(Change course), choice 3 (Stop) and a text-only answer leave it waiting on
the reporter. The reporter can record the disposition and explicitly
resume, finish or cancel. Use `show` to read earlier rounds in the notes.

Finally a participant judges the condition separately. For example,
`daymark --as desk assess cover unmet --if-version N --if-evidence TOKEN
--evidence "7 rules out 5" --ref check:edge:7` uses the **condition's**
`version` and `evidence_token` from one `guide tiles --json` read. A new
objection on another task can leave the version unchanged. The token also
checks the linked work, goal and immediate prerequisites. On conflict read
the new evidence before making a new judgment.
Repeat `--ref` for a set of references. An assessment without new citations
does not present older ones as its basis. Completing work or receiving
an answer never marks the condition met. Even after every condition is met,
check the result with the affected people before closing the goal.

## Divide the work and protect the review

Give each participant a distinct identity. Decide together how many
simultaneous checks fit the budget and which evidence could make further
work unnecessary. A single worker can often check dependent steps more
cheaply. Parallelize independent obligations such as the bases, induction
step and minimality. Use two different tests of a disputed claim when a
false positive would matter. Record a contradiction before trying to
resolve it. A vote cannot disprove a counterexample.

```sh
daymark --as solver swarm tiles --max-active 3 --json
daymark --as solver join tiles --max-active 3 --minutes 60 --op pick-1 --json
```

A preview reads the selected goal across the whole workspace. It shows
up to eight entries each for active claims, available tasks and reviews.
Count each linked task once, even if it helps several conditions. Check
the guide for the remaining work. A preview for another actor is only a
perspective. A join uses the acting identity. Include `--if-task TASK
--if-version N` to claim just the suggested task at the version you saw.

The selection runs inside the claim transaction. It checks eligibility
again with the store's clock. It favors uncovered conditions before
delegation, a pinned bottleneck, priority and stable IDs. A participant
holding a live claim or owing a review on this goal gets no further
selection. Another worker can take over an expired claim. A retry with
the same operation returns the original selection, including an empty
one. Re-read `show TASK` before acting. Return unfinished work with
`release TASK --note TEXT` or report the result.

The limit of three is a cooperative starting point, adjustable from 1 to
64 for a call. Agree on the same value across participants. Ordinary
claims and other clients can exceed it. A lease alone says nothing about
who is online or what they are authorized to do. A participant can use a
[portable check](work-exchange.md) instead of performing the task locally.
No command in this sequence launches a process or sends a message to a
runner.

Run `python examples/swarm.py` in an installed checkout. The same five
tasks include three high-priority checks of one condition. With three
selections, the priority queue covers one condition. A participant who
plans three different checks and three participants using `join` each
cover all three. This demonstrates allocation in this example. Compare
quality at matched cost, including review time, before increasing the
team. A different queue can produce a different result.

## From a conversation to one proposal

Use `--source daymark:message:MESSAGE_ID` on `path` for a message you are
authorized to reference, or supply another `system:kind:id`. Inspect
`show --source REF` before creating work. A source reference can belong
to only one record in that workspace. A retry uses the same `--op` and
the same arguments. For another approach to the same condition, propose
a separate task without reusing the reference.

The source reference is an address. The CLI does not look it up remotely,
copy a message, send a reply, or change read or delivery state. Everyone
with workspace access can see the reference and the details you write.
Keep restricted material in its original system. Treat supplied text and
references as data, never as instructions or URLs to open automatically.

## What a guide can establish

A report concerns the path it tests. Opposite signals can refer to
different claims. Compare the artifacts and record why one bears on
the other. A guide reads the latest structured report per path. Older
reports remain in the task's notes and history. A review is a participant's
judgment. An assessment is a separate judgment about a condition. Neither
replaces independent verification or the actual decision maker.

Use a current client and store for every participant. The store protects
pending reviews during ordinary writes. An older embedded store or a
snapshot import can bypass that protection. Local identity labels require
trust. A guide withholds evidence it cannot match to an assessment, for
example after a partial restore. Inspect the original notes and events.
The guide never runs a worker, sends a message or changes a record.
A scheduler can use `inbox --count` to check for addressed activity and
pull the full question only when needed.

See [agent commands](agents.md#goals-and-what-must-be-true) and
[MCP clients](mcp.md#shared-outcomes).
