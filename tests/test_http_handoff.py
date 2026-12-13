"""Regression tests for GET /v1/handoff, Client.handoff(), and loopback proxy safety."""

from __future__ import annotations

import socket
import threading
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from daymark import Client, Store, Tasks
from daymark.api import create_app
from daymark.client import _is_loopback_url
from daymark.errors import ClientError

NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _tasks(store: Store, actor: str) -> Tasks:
    return Tasks(store, "studio", actor=actor, timezone="UTC", now=NOW)


def _seed_workspace(store: Store) -> tuple[Tasks, Tasks]:
    lead = _tasks(store, "pat")
    worker = _tasks(store, "worker-a")
    lead.actor_add("Pat Lead", id="pat", type="person")
    lead.actor_add("Worker A", id="worker-a", type="agent")
    lead.project("Migration", id="mig", assignee="pat")
    lead.add(
        "Check schema",
        id="chk",
        project="mig",
        delegate="worker-a",
        priority=1,
        scope="db",
        note="Verify primary keys first.",
    )
    lead.add(
        "Routine cleanup",
        id="cln",
        project="mig",
        delegate="worker-a",
        priority=3,
        scope="ops",
    )
    done_task = lead.add("Already done", id="done-1", project="mig", delegate="worker-a", scope="db")
    lead.done(done_task["id"])
    # Record a seen cursor for worker-a before lead adds a follow-up steering note.
    worker.mark_seen()
    lead.note("chk", "Also verify foreign keys.", op="steer-fk")
    return lead, worker


class _CountingTransport(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner
        self.requests: list[tuple[str, str]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, str(request.url.path)))
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


@contextmanager
def _live_server(app):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None

    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started:
        if time.monotonic() > deadline:
            server.should_exit = True
            raise RuntimeError("Timed out starting live uvicorn test server")
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()


def test_http_handoff_endpoint_parity_single_roundtrip_and_guards() -> None:
    with closing(Store(":memory:")) as store:
        lead, worker = _seed_workspace(store)
        local_worker = worker.handoff("mig")
        assert local_worker["seen_cursor"] is not None
        assert local_worker["seen_cursor"] > 0
        local_chk = next(it for it in local_worker["items"] if it["id"] == "chk")
        assert local_chk["review_token"]
        assert local_chk["write_guards"]["review_token"] == local_chk["review_token"]

        app = create_app(
            store,
            {
                "worker-tok": {"workspace": "studio", "principal": "worker-a"},
                "lead-tok": {"workspace": "studio", "principal": "pat"},
            },
        )
        with TestClient(app) as http:
            # Direct FastAPI TestClient call to GET /v1/handoff.
            resp = http.get(
                "/v1/handoff",
                params={"project": "mig", "now": NOW.isoformat()},
                headers={"Authorization": "Bearer worker-tok"},
            )
            assert resp.status_code == 200
            assert resp.json() == local_worker

            # Unauthenticated request is rejected.
            assert http.get("/v1/handoff").status_code == 401

            # Client.handoff() and Tasks(client).handoff() each execute in 1 HTTP round-trip.
            counting = _CountingTransport(http._transport)
            with Client("http://testserver", "worker-tok", transport=counting, read_only=True) as ro_client:
                direct = ro_client.handoff("mig", now=NOW)
                assert direct == local_worker
                assert counting.requests == [("GET", "/v1/handoff")]

                counting.requests.clear()
                remote = Tasks(ro_client, "studio", now=NOW)
                via_tasks = remote.handoff("mig")
                assert via_tasks == local_worker
                assert counting.requests == [("GET", "/v1/handoff")]

                # Query parameters: for_actor, since, scope, include_closed.
                as_lead = remote.handoff("mig", for_actor="pat")
                assert as_lead == lead.handoff("mig")

                scoped = remote.handoff("mig", scope="db", include_closed=True)
                assert scoped == worker.handoff("mig", scope="db", include_closed=True)
                assert any(it["id"] == "done-1" for it in scoped["items"])

                since_view = remote.handoff("mig", since=local_worker["seen_cursor"])
                assert since_view == worker.handoff("mig", since=local_worker["seen_cursor"])
                since_chk = next(it for it in since_view["items"] if it["id"] == "chk")
                assert since_chk["changed_since_cursor"] is True

                # Error handling: missing project -> 404, invalid since -> 422.
                with pytest.raises(ClientError) as missing:
                    remote.handoff("no-such-project")
                assert missing.value.status_code == 404

                with pytest.raises(ClientError) as bad_since:
                    remote.handoff("mig", since=-1)
                assert bad_since.value.status_code == 422

            # Returned review_token works for a guarded write over HTTP.
            with Client("http://testserver", "worker-tok", transport=http._transport) as rw_client:
                rw_remote = Tasks(rw_client, "studio", now=NOW)
                updated = rw_remote.edit(
                    "chk",
                    priority=2,
                    review_token=local_chk["review_token"],
                    op="guarded-http-edit",
                )
                assert updated["priority"] == 2


def test_live_loopback_http_handoff_ignores_env_proxy(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "handoff-live.sqlite3"
    with closing(Store(db)) as store:
        _, worker = _seed_workspace(store)
        expected = worker.handoff("mig")
        expected_chk = next(it for it in expected["items"] if it["id"] == "chk")

        app = create_app(store, {"worker-tok": {"workspace": "studio", "principal": "worker-a"}})
        with _live_server(app) as base_url:
            # Poison proxy environment variables to an unreachable port.
            monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
            monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
            monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("all_proxy", "http://127.0.0.1:1")

            with Client(base_url, "worker-tok", timeout=5) as client:
                assert client._http._trust_env is False
                payload = client.handoff("mig", now=NOW)
                assert payload == expected
                assert payload["seen_cursor"] == expected["seen_cursor"]
                chk = next(it for it in payload["items"] if it["id"] == "chk")
                assert chk["review_token"] == expected_chk["review_token"]
                assert chk["write_guards"]["review_token"] == expected_chk["review_token"]

                remote = Tasks(client, "studio", now=NOW)
                assert remote.handoff("mig") == expected

            # Explicit trust_env=True on loopback honors the override and attempts the proxy.
            with Client(base_url, "worker-tok", timeout=2, trust_env=True) as proxied:
                assert proxied._http._trust_env is True
                with pytest.raises(ClientError):
                    proxied.handoff("mig", now=NOW)


def test_loopback_url_detection_and_trust_env_defaults() -> None:
    assert _is_loopback_url("http://127.0.0.1:8000") is True
    assert _is_loopback_url("http://127.0.0.2:8000") is True
    assert _is_loopback_url("http://localhost:8000") is True
    assert _is_loopback_url("https://LOCALHOST.:8443/v1") is True
    assert _is_loopback_url("http://api.localhost:8000") is True
    assert _is_loopback_url("http://[::1]:8000") is True

    assert _is_loopback_url("http://example.com:8000") is False
    assert _is_loopback_url("https://daymark.internal") is False
    assert _is_loopback_url("http://10.0.0.1:8000") is False

    with Client("http://localhost:8000", "tok") as loopback_client:
        assert loopback_client._http._trust_env is False
    with Client("http://[::1]:8000", "tok") as ipv6_loopback_client:
        assert ipv6_loopback_client._http._trust_env is False
    with Client("https://example.com", "tok") as remote_client:
        assert remote_client._http._trust_env is True
    with Client("https://example.com", "tok", trust_env=False) as remote_no_env:
        assert remote_no_env._http._trust_env is False
