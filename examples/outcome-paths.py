"""Find the smallest total above which every amount uses only 3s and 5s.

All participants are simulated. The checks below do the mathematics. Daymark
preserves the proposals, counterexample, decisions and evidence references.
"""

from contextlib import closing

from daymark import Store, Tasks


def can_make(total):
    return any((total - 5 * fives) % 3 == 0 for fives in range(total // 5 + 1))


def trial():
    with closing(Store(":memory:")) as store:
        desk = Tasks(store, actor="desk")
        solver = Tasks(store, actor="solver")
        skeptic = Tasks(store, actor="skeptic")
        reader = Tasks(store, actor="reader")
        store.set_policy("default", deciders=["desk"])
        desk.goal("Find the first gap-free total with 3s and 5s", id="tiles")
        desk.condition("Every total from the proposed cutoff can be made", id="cover", goal="tiles")
        desk.condition("The preceding total is impossible", id="least", goal="tiles", requires=["cover"])

        def propose(actor, key, title, test, stop):
            actor.path("cover", title, id=key, reviewer="reader", test=test, stop=stop)
            offer = desk.show(key)
            assert offer["entity"]["status"] == "proposed"
            return desk.accept(key, review_token=offer["review_token"])["version"]

        def answer(key, choice, reason):
            questions = reader.inbox()["to_answer"]
            question = next(q for q in questions if q["id"] == key)
            return reader.answer(key, reason, choice=choice, question_key=question["key"])

        first = propose(solver, "sample", "Try a cutoff of 5", "Check 5 and 6", "Either total fails")
        second = propose(skeptic, "edge", "Challenge the cutoff of 5", "Try the next total", "7 is impossible")
        assert can_make(5) and can_make(6)
        solver.report("sample", "supports", evidence="5 and 6 work. This leaves other totals open.",
                      ref="check:sample:5-6", expected_version=first)
        assert not can_make(7)
        skeptic.report("edge", "against", evidence="Neither 7 nor 7 minus 5 is divisible by 3.",
                       ref="check:edge:7", expected_version=second)
        conflicting = reader.guide("tiles")
        assert any(m["kind"] == "reconcile" for m in conflicting["moves"])
        assert desk.get("cover")["condition"] == "unknown"

        answer("sample", 3, "A single gap rules out 5.")
        answer("edge", 2, "Find three consecutive totals after 7.")
        paused = solver.guide("tiles")
        assert solver.take() is None
        solver.cancel("sample")
        skeptic.done("edge", note="Preserve the gap at 7.")
        desk.assess("cover", "unmet", evidence="The proposed cutoff 5 fails at 7.",
                    evidence_refs=["check:edge:7"], expected_version=desk.get("cover")["version"])

        third = propose(solver, "induct", "Try a cutoff of 8", "Check 8, 9 and 10, then add 3",
                        "A residue class is missing")
        assert all(can_make(n) for n in (8, 9, 10))
        solver.report("induct", "supports", evidence="8, 9 and 10 work. Adding 3 preserves every representation.",
                      ref="proof:step:8", expected_version=third)
        # Independent check by construction, using none of the solver's search.
        assert [3 + 5, 3 + 3 + 3, 5 + 5] == [8, 9, 10]
        answer("induct", 1, "Three consecutive bases cover all residues on adding 3.")
        solver.done("induct")
        assert desk.get("cover")["condition"] == "unmet"
        desk.assess("cover", "met", evidence="Construct each base, then add 3 as often as needed.",
                    evidence_refs=["proof:step:8"], expected_version=desk.get("cover")["version"])
        # With zero or one 5, the remainders 7 and 2 cannot be made of 3s.
        assert 7 % 3 and 2 % 3 and 2 * 5 > 7
        desk.assess("least", "met", evidence="7 is impossible, so 8 is the least cutoff.",
                    evidence_refs=["check:edge:7"], expected_version=desk.get("least")["version"])
        outcome = desk.guide("tiles")
        assert outcome["next"]["kind"] == "confirm" and outcome["goal"]["status"] == "open"
        return conflicting, paused, outcome


def scenes():
    conflicting, paused, outcome = trial()
    yield "Why do two successful checks fall short?", "reader", [
        f"{t['id']} · {t['path']['report']['signal']} · {t['path']['report']['evidence']}"
        for t in conflicting["paths"]
    ] + [m["reason"] for m in conflicting["moves"] if m["kind"] == "reconcile"]
    yield "What happens when the reviewer says stop?", "solver", [
        f"{t['id']} · {t['status']} · {t['path']['report']['answer']['text']}"
        for t in paused["paths"]
    ] + [paused["next"]["reason"]]
    yield "What makes 8 the first gap-free total?", "desk", [
        f"{c['id']} · {c['state']} · {c['evidence'][0]} [{c['evidence_refs'][0]}]"
        for c in outcome["conditions"]
    ] + [outcome["next"]["reason"]]


if __name__ == "__main__":
    for question, actor, lines in scenes():
        print(question, f"({actor})")
        print(*lines, sep="\n", end="\n\n")
