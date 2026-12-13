import httpx
import pytest

from core import embedding
from core.db import connect
from kb.search import engine
from kb.search.engine import PROFILES, Hit, _group, fuse, load_profile


def test_group_ranks_units_by_their_best_row():
    rows = [("A", "a1", 0.9), ("A", "a2", 0.8), ("B", "b1", 0.7), ("A", "a3", 0.6), ("C", "c1", 0.5)]
    hits = _group(rows)
    assert {k: h.rank for k, h in hits.items()} == {"A": 1, "B": 2, "C": 3}
    assert hits["A"].text == "a1"


def test_fuse_rrf_and_prior():
    profile = {"legs": {"dense": {}, "trigram": {"weight": 2.0}}, "rrf_k": 60, "prior": {"official": 0.5}}
    per_leg = {"dense": {"A": Hit(1, 0.9, "a"), "B": Hit(2, 0.8, "b")},
               "trigram": {"B": Hit(1, 1.0, "b")}}
    ranked = fuse(per_leg, profile, labels={"A": {"official"}})
    assert ranked[0].key == "B"  # in both legs, double-weighted trigram
    assert ranked[0].rrf == pytest.approx(1 / 62 + 2 / 61)
    assert ranked[1].fused == pytest.approx((1 / 61) * 1.5)


def test_all_profiles_load():
    names = [n for n, v in PROFILES.items() if isinstance(v, dict)]
    assert PROFILES["hpo_default"] in names
    for name in names:
        load_profile(name)


def test_search_hpo_finds_vsd(monkeypatch):
    """The query vector is the stored vector of the VSD label (bge-m3 gives the same vector, T143); the reranker of the
    default profile is faked to keep the fused order: no model call."""
    from kb.search.hpo import search_hpo

    with connect() as conn:
        stored = conn.execute("SELECT embedding::text FROM hpo_name WHERE hpo_id = 'HP:0001629' AND kind = 'label' "
                              "AND lang = 'en'").fetchone()[0]
    monkeypatch.setattr(engine, "embed_texts", lambda texts: [[float(x) for x in stored.strip("[]").split(",")]])
    monkeypatch.setattr(engine, "rerank", lambda query, texts, timeout: [-float(i) for i in range(len(texts))])
    top = search_hpo("thông liên thất", k=5)
    assert top[0]["hpo_id"] == "HP:0001629"
    assert top[0]["label_vi"]


def test_load_profile_accepts_new_legs_and_require_leg():
    for name in ("doc_rrf", "doc_rrf_lexical"):
        load_profile(name)


def test_load_profile_rejects_unknown_leg_and_foreign_require_leg(monkeypatch):
    monkeypatch.setitem(PROFILES, "bad_leg", {"legs": {"bogus": {"depth": 5}}})
    monkeypatch.setitem(PROFILES, "bad_req", {"legs": {"dense": {"depth": 5}, "fulltext": {"depth": 5}},
                                              "require_leg": "trigram"})
    for name, rerank in (("no_top", {}), ("zero_top", {"top": 0}), ("float_top", {"top": 2.5}),
                         ("old_method", {"method": "colbert", "top": 5})):
        monkeypatch.setitem(PROFILES, name, {"legs": {"dense": {"depth": 5}}, "rerank": rerank})
    for name in ("bad_leg", "bad_req", "no_top", "zero_top", "float_top", "old_method"):
        with pytest.raises(ValueError):
            load_profile(name)


def test_corpus_without_column_raises(monkeypatch):
    from kb.search import engine

    monkeypatch.setattr(engine, "connect", lambda *a, **k: pytest.fail("connected"))
    corpus = engine.Corpus(name="no_tsv", source="t", key="k", text="x", embedding="e")
    with pytest.raises(ValueError, match="tsv"):
        engine.retrieve(corpus, "q", "doc_rrf")


class _StubConn:
    def cursor(self):
        import contextlib
        return contextlib.nullcontext(None)


def test_require_leg_filters_after_fuse(monkeypatch):
    from kb.search import engine

    monkeypatch.setitem(engine.LEG_FUNCTIONS, "dense", lambda *a: [("A", "a", 0.9), ("B", "b", 0.8)])
    monkeypatch.setitem(engine.LEG_FUNCTIONS, "fulltext", lambda *a: [("B", "b", 0.5)])
    corpus = engine.Corpus(name="stub", source="t", key="k", text="x", embedding="e", tsv="t")
    lexical = engine.retrieve(corpus, "q", "doc_rrf_lexical", conn=_StubConn())
    plain = engine.retrieve(corpus, "q", "doc_rrf", conn=_StubConn())
    assert [c.key for c in lexical] == ["B"] and {c.key for c in plain} == {"A", "B"}


def test_rerank_reorders_head_and_keeps_tail(monkeypatch):
    """Top 2 reranked by the best score among the texts their legs matched; C (outside the top) keeps its place
    although the reranker would rate it highest; one request with every distinct text of the head."""
    monkeypatch.setitem(engine.LEG_FUNCTIONS, "dense", lambda *a: [("A", "a1", 0.9), ("B", "b1", 0.8), ("C", "c1", 0.7)])
    monkeypatch.setitem(engine.LEG_FUNCTIONS, "fulltext", lambda *a: [("B", "b2", 0.5), ("A", "a1", 0.4)])
    monkeypatch.setitem(PROFILES, "stub_rerank", {"legs": {"dense": {"depth": 5}, "fulltext": {"depth": 5}},
                                                  "rrf_k": 60, "rerank": {"top": 2}})
    sent = []
    relevance = {"a1": 0.1, "b1": 0.2, "b2": 0.9, "c1": 1.0}

    def fake_rerank(query, texts, timeout):
        sent.append(list(texts))
        return [relevance[t] for t in texts]
    monkeypatch.setattr(engine, "rerank", fake_rerank)
    corpus = engine.Corpus(name="stub", source="t", key="k", text="x", embedding="e", tsv="t")
    found = engine.retrieve(corpus, "q", "stub_rerank", conn=_StubConn())
    assert [c.key for c in found] == ["B", "A", "C"]
    assert sent == [["a1", "b1", "b2"]]
    assert [c.rerank for c in found] == [0.9, 0.1, None]


class _Response:
    def __init__(self, results):
        self.results = results

    def raise_for_status(self):
        pass

    def json(self):
        return {"results": self.results}


def test_rerank_request_and_order(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://gw/v1/")
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("RERANK_MODEL", "rr")
    calls = []

    def post(url, **kw):
        calls.append((url, kw))
        if len(calls) == 1:
            raise httpx.ConnectError("down")   # retried once
        return _Response([{"index": 1, "relevance_score": 0.8}, {"index": 0, "relevance_score": 0.3}])
    monkeypatch.setattr(embedding.httpx, "post", post)
    assert embedding.rerank("q", ["x", "y"], timeout=5) == [0.3, 0.8]
    url, kw = calls[-1]
    assert url == "http://gw/v1/rerank" and len(calls) == 2
    assert kw["json"] == {"model": "rr", "query": "q", "documents": ["x", "y"]}
    assert kw["headers"] == {"Authorization": "Bearer k"} and kw["timeout"] == 5


def test_rerank_raises_after_retry_and_on_missing_index(monkeypatch):
    monkeypatch.setenv("RERANK_MODEL", "rr")
    monkeypatch.setattr(embedding.httpx, "post", lambda url, **kw: (_ for _ in ()).throw(httpx.ConnectError("down")))
    with pytest.raises(httpx.ConnectError):
        embedding.rerank("q", ["x"], timeout=5)
    monkeypatch.setattr(embedding.httpx, "post", lambda url, **kw: _Response([{"index": 0, "relevance_score": 0.5}]))
    with pytest.raises(KeyError):
        embedding.rerank("q", ["x", "y"], timeout=5)
