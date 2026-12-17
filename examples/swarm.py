"""Compare three allocation rules on the same synthetic proof.

Run with Python 3.11+ and Daymark installed. No services, accounts or models.
A selection costs one check. Compute, time and quality are not controlled.
"""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from daymark import Store, Tasks

ORIGIN = "urn:uuid:11111111-1111-4111-8111-111111111111"
RUNNER = "urn:uuid:22222222-2222-4222-8222-222222222222"


def prepare(desk):
    desk.goal("Prove 8 is the least gap-free total with 3s and 5s", id="tiles")
    # There are three high-priority requests to check the same bases.
    for condition, title, test, stop, count in [
        ("bases", "Check tiles", "Try totals 8 to 10 using 3s and 5s", "Stop at the first gap", 3),
        ("step", "Preserve a construction", "Add a 3", "A count becomes invalid", 1),
        ("least", "Rule out 7", "Enumerate counts of 5", "A remainder is divisible by 3", 1),
    ]:
        desk.condition(title, id=condition, goal="tiles")
        for n in range(count):
            key = f"{condition}-{n}"
            desk.path(condition, title, test=test, stop=stop, id=key, reviewer="checker")
            desk.accept(key)
            desk.edit(key, priority=1 if condition == "bases" else 2)


def check(worker, item, ledger):
    condition = item["advances"][0]
    task = item["id"]
    version = item["version"]
    if condition == "bases":
        # This demonstration authorizes only the specific local arithmetic check.
        guard = {"origin": ORIGIN, "expected_version": version}
        offer = worker.offer(task, **guard)
        processor = Path(__file__).with_name("check-worker.py")
        output = subprocess.check_output(
            [sys.executable, "-I", str(processor), "--origin", ORIGIN, "--runner", RUNNER,
             "--ledger", str(ledger)], input=json.dumps(offer).encode(), timeout=10,
        )
        worker.receive(task, output, runner=RUNNER, **guard)
        return
    if condition == "step":
        evidence = "If n = 3a + 5b, then n + 3 = 3(a + 1) + 5b with both counts nonnegative."
    else:
        remainders = [7 - 5 * fives for fives in range(7 // 5 + 1)]
        assert all(value % 3 for value in remainders)
        evidence = f"Removing all possible counts of 5 gives {remainders}. Neither is a multiple of 3."
    worker.report(task, "supports", evidence=evidence, ref=f"argument:{condition}", expected_version=version)


def review(desk, checker, ledger):
    """A separate simulated reviewer checks the trace and the two arguments."""
    questions = checker.inbox()["to_answer"]
    assert len(questions) == 3
    assert all(desk.get(k)["condition"] == "unknown" for k in ("bases", "step", "least"))
    print("3 reports waiting for review · 0 conditions assessed")
    judgments = {
        "step": "Every n ≥ 8 equals one of 8, 9, 10 plus 3k for nonnegative k. Repeat the step k times.",
        "least": "With zero, one or two 3s, the remainder of 7 is 7, 4 or 1. None is a multiple of 5.",
        "bases": "The three explicit witnesses give 8, 9 and 10.",
    }
    for question in questions:
        task = question["id"]
        item = checker.get(task)
        condition = item["advances"][0]
        report = item["metadata"]["daymark.path"]["report"]
        if condition == "bases":
            assert report["signal"] == "inconclusive"
            with closing(sqlite3.connect(ledger)) as conn:
                row = conn.execute("SELECT trace FROM checks WHERE reference=?", (report["ref"],)).fetchone()
            trace = json.loads(row[0])
            assert set(trace) == {"8", "9", "10"}
            for total, (a, b) in trace.items():
                assert min(a, b) >= 0 and 3 * a + 5 * b == int(total)
            print("Independent witness check · 8, 9, 10")
        checker.answer(task, judgments[condition], choice=1, question_key=question["key"])
        Tasks(desk.engine, actor=report["by"]).done(task)
        current = desk.get(condition)
        assert current["condition"] == "unknown"
        desk.assess(condition, "met", expected_version=current["version"],
                    evidence=judgments[condition], evidence_refs=[report["ref"]])
    assert desk.get("tiles")["status"] == "open"
    assert all(desk.get(k)["condition"] == "met" for k in judgments)
    print("3 met · goal open · confirm the result with the people who asked")


def trial(mode, label):
    with TemporaryDirectory() as temp, closing(Store(":memory:")) as store:
        ledger = Path(temp) / "trace.sqlite"
        desk = Tasks(store, actor="desk")
        prepare(desk)
        selected = []
        for i, target in enumerate(("bases-0", "step-0", "least-0")):
            actor = "solo" if mode == "planned" else f"worker-{i}"
            worker = Tasks(store, actor=actor)
            if mode == "planned":
                item = worker.claim(target)
                check(worker, item, ledger)
            elif mode == "priority":
                item = worker.take()
            else:
                preview = worker.swarm("tiles", max_active=3)["pick"]
                item = worker.join("tiles", expected_task=preview["id"],
                                   expected_version=preview["version"], max_active=3)
            selected.append((worker, item))
        if mode != "planned":
            for worker, item in selected:
                check(worker, item, ledger)
        distinct = len({item["advances"][0] for _, item in selected})
        print(f"{label} · {distinct} distinct condition{'s' if distinct != 1 else ''}")
        if mode == "join":
            review(desk, Tasks(store, actor="checker"), ledger)


if __name__ == "__main__":
    trial("priority", "Three selections by priority")
    trial("planned", "One participant, three planned checks")
    trial("join", "Three participants using join")
