"""E1 search helpers (docs/models-plan.md §4.2): one embedding per distinct query, the rerank ceiling. No gateway."""

import pytest

from evals.e1 import search_run


def test_embed_queries_once_in_batches(monkeypatch):
    calls = []
    monkeypatch.setattr(search_run, "embed_texts", lambda texts: calls.append(list(texts)) or [[len(t)] for t in texts])
    monkeypatch.setattr(search_run, "EMBED_BATCH", 2)
    vectors = search_run.embed_queries(["a", "bb", "a", "ccc"])
    assert calls == [["a", "bb"], ["ccc"]]
    assert vectors == {"a": [1], "bb": [2], "ccc": [3]}


def test_ceiling_counts_hard_gold_between_10_and_n():
    rows = [{"hard": True, "gold_rank": g} for g in (3, 11, 30, 31, 100, 0)] + [{"hard": False, "gold_rank": 20}]
    out = search_run.ceiling(rows)
    assert out["top30"][0] == pytest.approx(2 / 6) and out["top100"][0] == pytest.approx(4 / 6)
