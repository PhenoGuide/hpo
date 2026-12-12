"""E6 (docs/summary-plan.md §4): sentences, judge batches and metrics on a hand-made record. No model is called."""

from evals.e6 import run
from evals.e6.run import FaithOut, case_counts, claims_of, evidence_text, judge


def case() -> dict:
    summary = ("[Disease A](OMIM:1) là bệnh xương hiếm [CHUNK:7]. Không có trích dẫn ở câu này.\n"
               "- Gan lớn thấy ở bệnh này [CHUNK:7][CHUNK:8]; thai có gan to.\n"
               "Câu dẫn đoạn ngoài câu chép [CHUNK:99].")
    return {"id": "E2-99", "summary": summary,
            "notes": [{"disease_id": "OMIM:1", "failed": False, "rejected": 1, "usage": {}, "quotes": [
                {"chunk_id": 7, "quote": "a rare bone disease", "finding_ids": [], "score": 80},
                {"chunk_id": 8, "quote": "liver is enlarged", "finding_ids": ["f1"], "score": 60}]}],
            "sources": {"7": {"disease_name": "Disease A", "text": "It is a rare bone disease."},
                        "8": {"disease_name": "Disease A", "text": "The liver is enlarged."}},
            "findings": {"f1": '"gan to" — có biểu hiện'}}


def test_only_sentences_with_a_citation_are_claims():
    claims = claims_of(case())
    assert [c["text"][:10] for c in claims] == ["[Disease A", "Gan lớn th", "Câu dẫn đo"]   # bullet stripped
    assert [e["chunk"] for e in claims[1]["evidence"]] == ["7", "8"]
    text = evidence_text(claims[1])
    assert 'quote: "liver is enlarged" — mentions case findings: "gan to" — có biểu hiện' in text
    assert "full passage: The liver is enlarged." in text
    assert "(no checked quote from this passage)" in evidence_text(claims[2])


def test_judge_fills_missing_sentences_in_batches(monkeypatch):
    sent = []

    def fake(system, user, schema, **kwargs):
        sent.append(user)
        items = user.split("\n\n")
        return FaithOut(judgements=[{"index": i + 1, "supported": "CHUNK:99" not in t} for i, t in enumerate(items)])

    monkeypatch.setattr(run, "invoke_json", fake)
    monkeypatch.setattr(run, "FAITH_BATCH", 2)
    record = {"cases": [case()]}
    judge(record)
    assert len(sent) == 2                         # 3 sentences, batches of 2
    judge(record)
    assert len(sent) == 2                         # nothing left to judge
    counts = case_counts(record["cases"][0], record)
    assert counts["faithfulness"] == (2, 3) and not counts["unjudged"]
    assert counts["cited_outside_notes"] == 1     # CHUNK:99 has no checked quote
    assert counts["quote_rejected_rate"] == (1, 3)


def test_restatement_ignores_the_anatomical_word():
    c = case()
    c["summary"] = "Trật khớp háng [CHUNK:7]."
    assert not case_counts(c)["restatement"]
    c["summary"] = "Tài liệu khớp với ca [CHUNK:7]."
    assert case_counts(c)["restatement"]
