"""Tests for K1 (per-kind entity shapes), K2 (pressure strategy), and K3 (workspace typed fields)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from daymark import DomainError, Store, Tasks
from daymark.models import (
    ENTITY_BASE_FIELDS,
    KIND_FIELDS,
    REMINDER_DELIVERY_FIELDS,
    Entity,
    entity_shape,
)
from daymark.strategies.builtin import BUILTINS

NOW = datetime(2030, 4, 3, 15, 0, tzinfo=UTC)


def test_k1_per_kind_shapes_cover_entity_and_separate_reminders():
    all_kind_fields = set().union(*KIND_FIELDS.values())
    assert set(Entity.model_fields) == all_kind_fields
    assert REMINDER_DELIVERY_FIELDS.isdisjoint(entity_shape("task"))
    assert REMINDER_DELIVERY_FIELDS <= entity_shape("reminder")
    assert ENTITY_BASE_FIELDS <= entity_shape("actor")
    assert "day_date" in entity_shape("day")
    assert "day_date" not in entity_shape("task")
    with pytest.raises(DomainError) as exc:
        entity_shape("bogus")
    assert exc.value.code == "invalid"


def test_k2_pressure_strategy_ranks_by_focus_and_time_pressure():
    assert "pressure" in BUILTINS
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    t.add("Low priority no date", id="low", priority=4)
    t.add("Overdue item", id="overdue", due="2030-04-01")
    t.add("Due today", id="today", due="2030-04-03")
    t.add("Focused item", id="focused")
    t.focus("focused", rank=1)

    adv = t.advise(profile="plain", settings=["pressure.respect_focus=true"])
    ids = [x["id"] for x in adv.picks]
    assert ids[0] == "focused"
    assert ids.index("overdue") < ids.index("today") < ids.index("low")

    adv_no_focus = t.advise(profile="plain", settings=["pressure.respect_focus=false"])
    ids2 = [x["id"] for x in adv_no_focus.picks]
    assert ids2[0] == "overdue"
    store.close()


def test_k3_workspace_typed_fields_for_plugins():
    store = Store(":memory:")
    t = Tasks(store, "home", actor="alice", timezone="Europe/London", now=NOW)
    declared = t.set_workspace_fields("points:Points:number:pts,energy:Energy:option:low|high")
    assert [f["id"] for f in declared] == ["points", "energy"]
    assert t.workspace_fields() == declared

    # Tasks without a project can store workspace-level typed values.
    parsed = t.parse_values(None, ["points=5", "energy=high"])
    task = t.add("Standalone plugin task", id="plug", values=parsed)
    assert task["values"] == {"points": 5, "energy": "high"}

    # Invalid option or unknown field is refused.
    with pytest.raises(DomainError) as exc:
        t.add("Bad energy", values={"energy": "turbo"})
    assert exc.value.code == "invalid"

    with pytest.raises(DomainError) as exc:
        t.add("Unknown field", values={"mystery": "x"})
    assert exc.value.code == "invalid"
    store.close()
