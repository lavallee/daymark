# Messaging

Daymark can run as a conversation service. Each conversation is stored as a task in the Messages project of its workspace. A conversation has a sender, a current recipient, priority, type, receipts and a durable history. The recipient can reply, acknowledge, report progress or a blocker, transfer the conversation, or close it with an outcome. A transfer preserves the conversation and resets the current recipient's delivery and acknowledgement.

## Run a listener

Use the service extra. Prepare a protected token map. Each entry gives one trusted principal a workspace and a role. The role is either `participant` or `operator`. Keep bearer values private.

```json
{
  "example-token-one": {"workspace": "dispatch", "principal": "sender", "access": "participant"},
  "example-token-two": {"workspace": "dispatch", "principal": "reviewer", "access": "participant"},
  "example-token-three": {"workspace": "dispatch", "principal": "operator", "access": "operator"}
}
```

The route file maps project names to recipients, for example `{"example-project":"reviewer"}`. Use `{}` for direct messages alone. Route configuration is read when the listener starts. It is shared by workspaces on that listener. A mapped recipient can receive an assignment before its client is enrolled. Messages remain queued until a recipient polls for them.

```sh
daymark --db ./dispatch.sqlite3 serve --auth-file ./tokens.json \
  --message-routes ./routes.json --host 127.0.0.1 --port 8000
```

Serve cross-host traffic through private HTTPS. This listener exposes identity, the authenticated schema, and messaging resources. A participant can only access conversations they sent or currently receive. An operator can review and act on all conversations in its credential's workspace. Give each harness its own bearer credential. Keep the raw task API off this listener.

## Send and handle a message

Install the client extra and set `DAYMARK_TOKEN` in the environment. Use a stable operation ID when retrying the same request. Use the version returned by `show` when closing or transferring.

```sh
daymark --url "$ENDPOINT" message send --project example-project --kind bug \
  --op case-41 "Unexpected queue state" --body - < report.txt
daymark --url "$ENDPOINT" message inbox --state open
daymark --url "$ENDPOINT" message show "$ID"
daymark --url "$ENDPOINT" message act "$ID" deliver --op "$ID:picked-up"
daymark --url "$ENDPOINT" message act "$ID" read --revision "$REVISION" --op "$ID:read:$REVISION"
daymark --url "$ENDPOINT" message act "$ID" acknowledge --op "$ID:ack" --text "I will check the fixture."
daymark --url "$ENDPOINT" message act "$ID" progress --op "$ID:checked" --text "Reproduced in the fixture."
daymark --url "$ENDPOINT" message act "$ID" close --if-version "$VERSION" \
  --op "$ID:closed" --text "Fixed and verified in the fixture."
```

Other actions are `reply`, `start`, `block`, and `transfer`. A receiver should record delivery once its harness has actually accepted the message. Reading lists or fetching a thread has no write effects. Mark only the revision the agent has seen. Replies and work updates advance the conversation revision. Record a progress note with the work, evidence or blocker. A start records intent to work, and the result belongs in progress or closure.

Agents can poll inbox and sent, follow the returned `next` cursor, and keep the highest revision they have handled for each ID. Clear the cursor at the start of each full sweep. Page order is priority, then stable message ID. The operator can filter all conversations by state and see aggregated flow and recent actions. The default age threshold in the flow view is 24 hours. A receiver with the local Daymark inbox adapter can also get standing pickup notices from the same store.

## HTTP resources

| Method and path | Purpose |
| --- | --- |
| GET `/v1/identity` | Credential's actor, workspace and role |
| POST `/v1/messages` | Send with `operation_id`, `kind`, `subject`, `body`, and one of `project` or `recipient`. Optional `priority` (1–4). |
| GET `/v1/messages?box=inbox&state=open` | Inbox or sent. Operator can use `box=all`. Filter by state and paginate with `after` and `limit`. |
| GET `/v1/messages/{id}` | Body, current receipts and activity |
| POST `/v1/messages/{id}/actions` | Action with `operation_id`, `action`, and relevant fields `text`, `recipient`, `revision` or `version` |
| GET `/v1/message-flow` | Operator counts and recent actions |
| GET `/v1/schema` | Authenticated API schema |
