from fastapi.testclient import TestClient

from daymark.api import create_app
from daymark.store import Store


def test_message_boundary_and_workflow(tmp_path):
    actors = {
        key: {"workspace": "example", "principal": key, "access": access}
        for key, access in (("author", "participant"), ("receiver", "participant"),
                            ("next", "participant"), ("operator", "operator"))
    }
    actors["elsewhere"] = {"workspace": "another", "principal": "receiver", "access": "participant"}

    def use(client, actor):
        client.headers["Authorization"] = "Bearer " + actor

    store = Store(tmp_path / "tasks.sqlite3")
    with TestClient(create_app(store, actors, message_routes={"sample": "receiver"})) as client:
        assert client.get("/v1/messages").status_code == 401
        use(client, "author")
        assert client.get("/v1/entities").status_code == 404
        assert client.get("/v1/messages?box=all").status_code == 403
        payload = {"operation_id": "send-1", "project": "sample", "kind": "bug",
                   "subject": "Synthetic issue", "body": "Reproduce with the fixture"}
        created = client.post("/v1/messages", json=payload).json()
        assert client.post("/v1/messages", json=payload).json() == created
        assert client.post("/v1/messages", json={**payload, "subject": "Different"}).status_code == 409
        assert client.post("/v1/messages", json={**payload, "operation_id": "send-2", "sender": "operator"}).status_code == 422
        path = "/v1/messages/" + created["id"]
        assert client.post(path + "/actions", json={"operation_id": "deny", "action": "deliver"}).status_code == 403
        use(client, "elsewhere")
        assert client.get(path).status_code == 404
        use(client, "receiver")
        inbox = client.get("/v1/messages").json()
        assert inbox["items"][0]["unread"] is True
        assert inbox["items"][0]["delivered_at"] is None

        def act(action, **fields):
            result = client.post(path + "/actions", json={"operation_id": action, "action": action, **fields})
            assert result.status_code == 200, result.text
            return result.json()

        assert act("deliver")["delivered_at"]
        assert not act("read", revision=1)["unread"]
        assert act("acknowledge", text="I saw it")["acknowledged_at"]
        assert act("start")["state"] == "working"
        assert act("block", text="Need a fixture")["state"] == "blocked"
        progress = act("progress", text="Fixture found")
        assert progress["last_progress_at"]
        use(client, "author")
        assert client.get("/v1/messages?box=sent").json()["items"][0]["unread"]
        use(client, "operator")
        assert client.post(path + "/actions", json={
            "operation_id": "stale", "action": "transfer", "recipient": "next", "version": 1, "text": "Moving work",
        }).status_code == 409
        assert act("transfer", recipient="next", version=progress["version"], text="Next agent owns the fixture")["recipient"] == "next"
        use(client, "receiver")
        assert client.get(path).status_code == 404
        use(client, "next")
        thread = client.get(path).json()
        assert thread["unread"] is True
        assert thread["delivered_at"] is None
        assert thread["events"][-1]["action"] == "transfer"
        reply = act("reply", text="The fix is ready")
        closed = act("close", version=reply["version"], text="Verified")
        assert closed["state"] == "closed"
        assert closed["closed_at"]
        assert store.get("example", created["id"])["status"] == "completed"
        use(client, "operator")
        flow = client.get("/v1/message-flow").json()
        assert flow["counts"]["closed"] == 1
        assert flow["events"][0]["action"] == "close"
    store.close()


def test_message_pages_follow_priority_and_keep_closed_threads(tmp_path):
    with TestClient(create_app(
        Store(tmp_path / "tasks.sqlite3"), {"test-token": {"workspace": "example", "principal": "tester",
                                                          "access": "operator"}}, message_routes={},
    )) as client:
        client.headers["Authorization"] = "Bearer test-token"
        for priority in (4, 1, 2):
            assert client.post("/v1/messages", json={
                "operation_id": str(priority), "recipient": "tester", "kind": "fyi",
                "subject": "Synthetic", "body": "Example", "priority": priority,
            }).status_code == 200
        first = client.get("/v1/messages?box=all&state=open&limit=1").json()
        assert first["items"][0]["priority"] == 1
        second = client.get("/v1/messages", params={"box": "all", "after": first["next"]}).json()
        assert [item["priority"] for item in second["items"]] == [2, 4]
