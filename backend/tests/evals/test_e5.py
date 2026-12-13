"""E5 (docs/evidence-impl-plan.md task 5): dataset rules, metrics, judge reuse. No gateway."""

import pytest

from evals.e5 import dataset, run
from evals.e5.run import Judgement, Judgements, score, sha1


def test_dataset_deterministic_and_grouped():
    rows = dataset.build()
    assert rows == dataset.build()
    assert len({r["id"] for r in rows}) == len(rows) == dataset.CONFIG["pairs"]
    sides = {}
    for r in rows:
        sides.setdefault(r["group"], set()).add(r["split"])
    assert all(len(s) == 1 for s in sides.values())          # a group never spans dev and test
    assert {r["split"] for r in rows} == {"dev", "test"}


def test_components_join_diseases_sharing_a_document():
    groups = dataset.components([{"B", "C"}, {"C", "D"}, {"X"}], ["A", "B", "C", "D"])
    assert groups == {"A": "A", "B": "B", "C": "B", "D": "B"}


def hit(text: str) -> dict:
    return {"chunk_id": 1, "doc_id": 1, "kind": "text", "display_text": text, "tokens": len(text.split())}


def test_metrics():
    table = {"p1": {sha1("yes a"): {"supports": True}, sha1("no b"): {"supports": False}}, "p2": {}}
    out = score({"items": {"p1": {"hits": [hit("yes a"), hit("no b")]}, "p2": {"hits": []},
                           "p3": {"hits": [hit("unjudged")]}}}, table)
    assert out["p1"] == {"hit@5": 1.0, "precision@5": 0.5, "tokens@5": 4.0}
    assert out["p2"] == {"hit@5": 0.0, "precision@5": 0.0, "tokens@5": 0.0}
    assert out["p3"] is None


def test_judge_table_reused_across_configs(monkeypatch):
    calls = []

    def fake(system, human, schema, **kw):
        calls.append(human)
        return Judgements(judgements=[Judgement(index=i + 1, supports=True) for i in range(human.count("\n[") + 1)])
    monkeypatch.setattr(run, "invoke_json", fake)
    rows = [{"id": "p1", "disease_id": "OMIM:1", "disease_name": "D", "hpo_id": "HP:1", "hpo_label": "P"}]
    table: dict = {}
    run.judge(rows, [{"items": {"p1": {"hits": [hit("same"), hit("other")]}}}], table)
    run.judge(rows, [{"items": {"p1": {"hits": [hit("same")]}}}], table)
    assert len(calls) == 1 and set(table["p1"]) == {sha1("same"), sha1("other")}


def test_rejudge_keeps_agent_labels(monkeypatch):
    from evals.e5 import calibrate

    pairs = dataset.load_rows()[:2]
    entries = [{"id": f"{p['id']}:{i}", "chunk_id": i, "display_text": f"text {p['id']} {i}", "judge": True,
                "agent": True, "agent2": False, "tiebreak": True, "final": True} for p in pairs for i in range(3)]
    batches = []

    def fake(row, batch):
        batches.append((row["id"], len(batch)))
        return {sha1(e["display_text"]): False for e in batch}
    monkeypatch.setattr(run, "_judge_batch", fake)
    calibrate.rejudge(entries)
    assert sorted(batches) == sorted((p["id"], 3) for p in pairs)       # one request per pair
    assert all(e["judge"] is False and e["judge_model"] == dataset.CONFIG["judge_model"] for e in entries)
    assert all(e["agent"] and e["final"] for e in entries)


def test_rejudge_saves_nothing_when_a_batch_fails(monkeypatch):
    from evals.e5 import calibrate

    pair = dataset.load_rows()[0]
    entries = [{"id": f"{pair['id']}:0", "chunk_id": 0, "display_text": "t", "judge": True}]
    monkeypatch.setattr(run, "_judge_batch", lambda row, batch: {})
    with pytest.raises(SystemExit):
        calibrate.rejudge(entries)
    assert entries[0]["judge"] is True and "judge_model" not in entries[0]
