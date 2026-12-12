"""agent.quotes: checking the reader's verbatim quotes (docs/summary-plan.md §3.3). No DB, no model."""

import unicodedata

from agent.quotes import check_quotes, find_span, normalize
from agent.reading import QuoteOut, ReadOut

TEXT = "Affected fetuses show micrognathia, glossoptosis and a U-shaped cleft palate. Polyhydramnios may occur."


def read(*quotes: tuple) -> ReadOut:
    return ReadOut(quotes=[QuoteOut(source_id=s, quote=q, finding_ids=list(f), score=sc) for s, q, f, sc in quotes])


def test_find_span_exact_ignores_case():
    start, end = find_span("POLYHYDRAMNIOS may occur", TEXT)
    assert TEXT[start:end] == "Polyhydramnios may occur"


def test_find_span_after_normalizing_returns_the_original_text():
    start, end = find_span("micrognathia glossoptosis and a U shaped  cleft-palate", TEXT)
    assert TEXT[start:end] == "micrognathia, glossoptosis and a U-shaped cleft palate"


def test_find_span_decomposed_vietnamese():
    text = unicodedata.normalize("NFD", "Thai có thông liên thất.")
    start, end = find_span("thông liên thất", text)
    assert unicodedata.normalize("NFC", text[start:end]) == "thông liên thất"


def test_find_span_absent_or_empty():
    assert find_span("macroglossia", TEXT) is None
    assert find_span(" ,. ", TEXT) is None
    assert normalize("A-b, C.") == "abc"


def test_check_quotes_keeps_the_passage_text_and_counts_rejections():
    passages = {1: TEXT, 2: "Robin sequence is part of Stickler syndrome."}
    notes, rejected = check_quotes(read(
        (1, "micrognathia glossoptosis", ["f1"], 80),
        (1, "macroglossia is typical", [], 50),            # not in any passage
        (1, "part of Stickler syndrome", [], 40),          # in passage 2: moves there
    ), passages, {"f1"})
    assert rejected == 1
    assert notes == [
        {"chunk_id": 1, "quote": "micrognathia, glossoptosis", "finding_ids": ["f1"], "score": 80},
        {"chunk_id": 2, "quote": "part of Stickler syndrome", "finding_ids": [], "score": 40}]


def test_check_quotes_never_takes_another_diseases_passage():
    # chunk 9 belongs to another disease: it is not in this disease's passages, so the quote cannot be checked
    notes, rejected = check_quotes(read((9, "Robin sequence", [], 70)), {1: TEXT}, set())
    assert (notes, rejected) == ([], 1)


def test_check_quotes_filters_findings_and_clamps_score():
    notes, _ = check_quotes(read((1, "Polyhydramnios", ["f2", "f9", "f2", "f1"], 150),
                                 (1, "cleft palate", [], -3)), {1: TEXT}, {"f1", "f2"})
    assert [(n["finding_ids"], n["score"]) for n in notes] == [(["f2", "f1"], 100), ([], 0)]
