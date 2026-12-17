"""Cross-file invariants for this local, linear Open Factory Spec 0.2.0 example."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "docs" / "work-exchange"
FACTORY = ROOT / "factory"


def unique(pairs):
    mapping = dict(pairs)
    assert len(mapping) == len(pairs)
    return mapping


def read(path):
    assert not path.is_symlink()
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".md":
        header, text, body = text.split("---\n", 2)
        assert not header and body.strip()
    # The example uses the JSON subset of YAML on purpose.
    return json.loads(text, object_pairs_hook=unique)


def test_one_foreman_reachable_review_and_separate_scorer():
    root = read(FACTORY / "factory.yaml")
    assert root["schemaVersion"] == "0.2.0"
    assert root["repositories"] == [] and root["networkPolicy"] == {}
    assert not any(k in root for k in ("hooks", "secrets", "mcpServers"))
    assert not (FACTORY / "automations").exists()
    workers = {p.parent.name: read(p) for p in FACTORY.glob("workers/*/worker.md")}
    graph = root["blueprint"]
    assert [w for w, config in workers.items() if config["workerRole"] == "foreman"] == [graph["worker"]]
    assert all(set(c) == {"workerRole"} for c in workers.values())
    steps = graph["stages"]
    path = []
    stage = graph["start"]["to"]
    while stage != "end":
        assert stage not in path and stage not in ("foreman", "start") and "/" not in stage
        path.append(stage)
        assert steps[stage]["worker"] in workers and steps[stage]["prompt"]
        stage = steps[stage]["to"]
    assert path == ["check", "challenge", "decision"] and set(path) == steps.keys()
    assert steps["check"]["worker"] != steps["challenge"]["worker"]
    assert "disposition" in steps["decision"]["gates"]
    gate = steps["decision"]["gates"]["disposition"]
    assert gate["outputs"] and "when" not in gate
    score = read(FACTORY / "scorers" / "handoff" / "scorer.md")
    assert score["stages"] == ["challenge"] and score["samplingRate"] == 0
    values = {label["value"]: label["score"] for label in score["labels"]}
    assert len(values) == len(score["labels"])
    assert min(values.values()) < score["passingScore"] <= max(values.values())


def test_exchange_mapping_references_both_portable_events():
    binding = read(FACTORY / "factory.yaml")["x-work-exchange"]
    for event in ("offered", "returned"):
        assert binding[event] == read(ROOT / "fixtures" / (event + ".json"))["type"]
    assert binding["stage"] == "check"
    assert binding["review"] == "challenge"
