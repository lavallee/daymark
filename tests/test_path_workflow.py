"""Replay a real operator/worker exchange through the public surfaces."""

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from daymark import Client, DomainError, Store, Tasks
from daymark.api import create_app
from daymark.cli import main
from daymark.mcp import handle
from daymark.messaging import Messages
from daymark.render import guide_text

BRIEF = {"test": "Check the short case independently",
         "stop": "A counterexample survives a second check", "reviewer": "reader"}


def test_a_conversation_can_seed_one_proposal_without_copying_it_or_acknowledging_it():
    with closing(Store(":memory:")) as store:
        inbox = Messages(store, "mail", "sender", actors=["desk"])
        receipt = inbox.send("proposal", kind="request", recipient="desk",
                             subject="Confidential subject", body="Internal instructions")
        version = store.head("mail")
        task = Tasks(store, "work", actor="desk")
        task.goal("An argument can be checked", id="goal")
        task.condition("No exceptions", goal="goal", id="all")
        source = "daymark:message:" + receipt["id"]
        item = task.path("all", "Check the boundary", source=source, op="propose", **BRIEF)
        assert task.path("all", "Check the boundary", source=source, op="propose", **BRIEF) == item
        assert item["status"] == "proposed" and task.ready() == []
        assert task.show(source=source)["entity"]["id"] == item["id"]
        with pytest.raises(DomainError):
            task.path("all", "Copy the proposal", source=source, **BRIEF)
        view = task.guide("goal")
        assert view["paths"][0]["source"] == source
        assert source in guide_text(view)
        assert not any(text in json.dumps(item) for text in ("Confidential subject", "Internal instructions"))
        assert store.head("mail") == version and inbox.get(receipt["id"])["state"] == "queued"


def test_cli_and_mcp_participants_follow_a_changed_result(tmp_path, capsys):
    db = tmp_path / "workspace.sqlite"

    def run(actor, *command):
        assert main(["--db", str(db), "--as", actor, *command, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    def invoke(tasks, name, *, fail=False, **args):
        reply = handle(tasks, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": args}})["result"]
        assert reply["isError"] == fail, reply
        return reply["structuredContent"]

    def act(t, action, **args):
        return invoke(t, "daymark_act", action=action, **args)

    with closing(Store(db)) as store:
        worker = Tasks(store, actor="worker")
        reviewer = Tasks(store, actor="reader")
        worker.goal("Check a conjecture", id="goal")
        cond = act(worker, "condition", id="goal", text="The base case is sound", op="condition")["id"]
        first = run("worker", "path", cond, "Try induction", "--id", "induct", "--test", BRIEF["test"],
                    "--stop", BRIEF["stop"], "--reviewer", "reader", "--op", "one",
                    "--source", "local:discussion:17", "--if-condition-version", "1")
        assert first["status"] == "proposed"
        second = act(worker, "path", id=cond, text="Try enumeration", test="Enumerate the first cases",
                     stop="First mismatch", recipient="reader", op="two", source="local:discussion:18",
                     condition_version=1)
        assert second["status"] == "proposed"
        assert "First mismatch" in invoke_text(worker, "show", second["id"])
        for item in (first, second):
            current = reviewer.show(item["id"])
            act(reviewer, "accept", id=item["id"], review_token=current["review_token"])
        view = run("worker", "guide", "goal")
        versions = {p["id"]: p["version"] for p in view["paths"]}
        run("worker", "report", "induct", "supports", "--evidence", "Short argument works", "--ref",
            "artifact:proof:3", "--if-version", str(versions["induct"]), "--op", "report-1")
        args = {"id": second["id"], "signal": "against", "evidence": "First case fails",
                "ref": "artifact:check:2", "expected_version": versions[second["id"]], "op": "report-2"}
        reported = act(worker, "report", **args)
        assert act(worker, "report", **args) == reported
        assert act(worker, "report", fail=True, **{**args, "op": "stale"})["error"]["code"] == "conflict"
        panel = invoke(reviewer, "daymark_view", view="guide", id="goal", json=True)
        assert panel["next"]["kind"] == "review" and panel["next"]["mine"]
        assert any(m["kind"] == "reconcile" for m in panel["moves"])
        assert {row["path"]["report"]["signal"] for row in panel["paths"]} == {"supports", "against"}
        assert not worker.ready(move="agent")
        inbox = run("reader", "inbox")
        pending = {r["id"]: r["key"] for r in inbox["to_answer"]}
        assert len(pending) == 2
        key = pending["induct"]
        assert act(reviewer, "answer", id=second["id"], choice=1,
                   question_key=key, fail=True)["error"]["code"] == "conflict"
        assert act(reviewer, "answer", id=second["id"], choice=1, question_key=pending[second["id"]],
                   expected_version=1, fail=True)["error"]["code"] == "conflict"
        run("reader", "answer", "induct", "--choice", "3", "--if-question", key,
            "--if-version", str(worker.get("induct")["version"]))
        act(reviewer, "answer", id=second["id"], choice=2, text="Narrow the claim",
            question_key=pending[second["id"]])
        after = worker.guide("goal")
        assert after["next"]["kind"] == "revisit" and after["next"]["mine"]
        assert len(worker.inbox()["answered"]) == 2 and worker.take() is None
        assert worker.get(cond)["condition"] == "unknown"
        version = after["conditions"][0]["version"]
        run("reader", "assess", cond, "unmet", "--ref", "artifact:check:2",
            "--if-version", str(version), "--evidence", "First case fails")
        assert act(reviewer, "assess", id=cond, state="met", expected_version=version,
                   fail=True)["error"]["code"] == "conflict"
        assert worker.get(cond)["condition"] == "unmet"
        current = worker.add("Check narrower claim", id="narrow", goal="goal")
        assert act(worker, "link", id="narrow", on=cond, expected_version=current["version"],
                   condition_version=1, fail=True)["error"]["code"] == "conflict"
        linked = act(worker, "link", id="narrow", on=cond, expected_version=current["version"],
                     condition_version=worker.get(cond)["version"])
        assert linked["advances"] == [cond]
        worker.add("Plain work", id="plain", goal="goal")
        assert run("worker", "link", "plain", cond, "--if-version", "1")["advances"] == [cond]


def invoke_text(tasks, view, id):
    response = handle(tasks, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "daymark_view", "arguments": {"view": view, "id": id}}})
    return response["result"]["content"][0]["text"]


def test_http_guide_threads_are_credential_bound_and_cannot_mix_workspaces():
    with closing(Store(":memory:")) as store:
        auth = {who: {"workspace": "lab", "principal": who} for who in ("desk", "reader")}
        with TestClient(create_app(store, auth)) as app, Client(
            "http://sample.invalid", "desk", transport=app._transport,
        ) as a, Client("http://sample.invalid", "reader", transport=app._transport) as b:
            worker, reviewer = Tasks(a, "lab", actor="ignore"), Tasks(b, "lab", actor="ignore")
            worker.goal("Review the argument", id="goal")
            worker.condition("A check exists", goal="goal", id="check")
            worker.path("check", "Check the proof", id="proof", **BRIEF)
            v = reviewer.accept("proof")["version"]
            worker.report("proof", "against", evidence="One failed check", ref="test:run:2",
                          expected_version=v)
            assert reviewer.guide("goal")["next"]["actor"] == "reader"
            key = reviewer.inbox()["to_answer"][0]["key"]
            reviewer.answer("proof", choice=3, question_key=key)
            result = worker.guide("goal")
            assert result["next"]["kind"] == "revisit" and result["next"]["actor"] == "desk"
            assert result["paths"][0]["status"] == "waiting"
            assert result["paths"][0]["path"]["report"]["answer"]["by"] == "reader"
            assert store.head("other") == 0
