"""Self-contained embedded Python example using Store(':memory:') and Tasks."""

from __future__ import annotations

from contextlib import closing

from daymark import Store, Tasks


def main() -> int:
    with closing(Store(":memory:")) as store:
        tasks = Tasks(store, workspace="demo", actor="planner")

        deposit = tasks.add(
            "Pay venue deposit",
            id="deposit",
            due="2030-06-01",
            move="person",
            op="add-deposit-01",
        )
        # Replaying the same op ID is idempotent and returns the same record.
        replayed = tasks.add(
            "Pay venue deposit",
            id="deposit",
            due="2030-06-01",
            move="person",
            op="add-deposit-01",
        )
        assert replayed["id"] == deposit["id"]
        assert replayed["version"] == deposit["version"]

        tasks.add(
            "Draft invitation",
            id="draft",
            plan="2030-05-20",
            move="agent",
            op="add-draft-01",
        )
        tasks.add(
            "Approve invitation",
            id="approve",
            after=["draft"],
            move="person",
            op="add-approve-01",
        )

        print("Ready for agent:", [t["id"] for t in tasks.ready(move="agent")])
        tasks.done("draft", note="Draft is ready for review.", op="done-draft-01")
        print("Ready for person:", [t["id"] for t in tasks.ready(move="person")])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
