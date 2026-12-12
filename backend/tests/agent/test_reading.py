"""agent.reading: the per-disease reader and the block the supervisor writes from (docs/summary-plan.md §3.4).
find_sections and the model call are faked: no DB, no model request."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent import reading
from agent.reading import QuoteOut, ReadOut, fan_out, findings_text, notes_block, reading_graph, reading_input
from tests.fakes import call, row, seed_case

WORDS = reading.SUMMARY["words"]


def _passage(chunk_id: int, role: str, disease_id: str):
    from kb.search.literature import Passage
    return Passage(chunk_id=chunk_id, ref=f"CHUNK:{chunk_id}", kind="text", display_text=f"Text\n  of {chunk_id}.",
                   figure_path=None, section_path=["Clinical Characteristics", "Clinical Description"], doc_id=1,
                   source="genereviews", title="T", citation=None, url=None, license="test",
                   disease_ids=[disease_id], active=True, section_role=role)


def _suggestion(disease_id: str, name: str | None, kind: str = "exact") -> dict:
    return {"disease_id": disease_id, "disease_name": name, "matches": [{"kind": kind}]}


def _ranking(*suggestions) -> dict:
    return {"suggestions": list(suggestions)}


CASE = seed_case([row("f1", "thông liên thất", "HP:0001629"),
                  row("f2", "đa ối", "HP:0001561", assertion="ABSENT"),
                  row("f3", "co giật", "HP:0001250", subject="FAMILY")],
                 edits={"f2": {"finding_id": "f2", "excluded": True}})


@pytest.fixture
def sections(monkeypatch):
    asked = []

    def fake(ids, rules, strategy=None):
        asked.append(list(ids))
        return {"OMIM:1": [_passage(11, "description", "OMIM:1"), _passage(12, "differential", "OMIM:1")],
                "OMIM:3": [_passage(31, "definition", "OMIM:3")]}
    monkeypatch.setattr("kb.search.literature.find_sections", fake)
    return asked


def test_findings_text_has_state_and_skips_excluded():
    lines = findings_text(CASE).splitlines()
    assert [ln.split(" | ")[0] for ln in lines] == ["- f1", "- f3"]
    assert lines[1].startswith('- f3 | "co giật" — có biểu hiện — tiền sử gia đình |')


def test_reading_input_and_fan_out_send_only_diseases_with_passages_in_rank_order(sections):
    state = reading_input(CASE, _ranking(_suggestion("OMIM:3", None), _suggestion("OMIM:9", "No match", kind="none"),
                                         _suggestion("OMIM:2", "No text"), _suggestion("OMIM:1", "One")))
    assert sections == [["OMIM:3", "OMIM:2", "OMIM:1"]]   # listed diseases only
    sends = fan_out(state)
    assert [(s.node, s.arg["disease_id"], s.arg["disease_name"]) for s in sends] == [
        ("read_disease", "OMIM:3", "OMIM:3"), ("read_disease", "OMIM:1", "One")]
    one = sends[1].arg
    assert one["finding_ids"] == ["f1", "f3"]
    assert one["passages"][0] == {"chunk_id": 11, "role": "description", "source": "genereviews",
                                  "section_path": ["Clinical Characteristics", "Clinical Description"],
                                  "text": "Text of 11."}


def test_reading_input_takes_the_configured_number_of_diseases(sections):
    n = reading.SUMMARY["diseases"]
    reading_input(CASE, _ranking(*[_suggestion(f"OMIM:{i}", None) for i in range(n + 3)]))
    assert len(sections[0]) == n


def test_failed_reader_is_marked_and_does_not_fail_the_others(sections, monkeypatch):
    asked = []

    def invoke_json(system, human, schema, **kwargs):
        asked.append(human)
        kwargs["usage"]["requests"] = 1
        if "# Bệnh: OMIM:3" in human:
            return None
        return ReadOut(quotes=[QuoteOut(source_id=12, quote="text OF 11", finding_ids=["f1", "f2"], score=60),
                               QuoteOut(source_id=11, quote="not there", score=90)])
    monkeypatch.setattr(reading, "invoke_json", invoke_json)
    state = reading_input(CASE, _ranking(_suggestion("OMIM:3", None), _suggestion("OMIM:1", "One")))
    notes = reading_graph.invoke(state)["notes"]
    assert len(asked) == 2
    assert any("Document [11] (mô tả · genereviews · Clinical Characteristics > Clinical Description): Text of 11."
               in h for h in asked)
    by = {n["disease_id"]: n for n in notes}
    assert by["OMIM:3"] == {"disease_id": "OMIM:3", "quotes": [], "rejected": 0, "failed": True,
                            "usage": {"requests": 1}}
    assert by["OMIM:1"]["failed"] is False and by["OMIM:1"]["rejected"] == 1
    assert by["OMIM:1"]["quotes"] == [{"chunk_id": 11, "quote": "Text of 11", "finding_ids": ["f1"], "score": 60}]


def _note(disease_id: str, *quotes, failed=False) -> dict:
    return {"disease_id": disease_id, "failed": failed, "rejected": 0, "usage": {},
            "quotes": [{"chunk_id": c, "quote": q, "finding_ids": f, "score": s} for c, q, f, s in quotes]}


RANKED = _ranking(_suggestion("OMIM:1", "One"), _suggestion("OMIM:9", "Skipped", kind="none"),
                  _suggestion("OMIM:2", None), _suggestion("OMIM:3", "Three"), _suggestion("OMIM:4", "Four"))


def test_notes_block_rank_order_scores_and_reasons():
    notes = [_note("OMIM:4", failed=True),                                         # order of notes does not matter
             _note("OMIM:3", (31, "irrelevant", [], 0)),                            # score 0: dropped -> no_quotes
             _note("OMIM:1", (11, "low", [], 20), (12, "high", ["f1", "f3", "f9"], 90))]
    assert notes_block(CASE, RANKED, notes).splitlines() == [
        WORDS["header"],
        "## One (OMIM:1)",
        f'- [CHUNK:12] "high" — {WORDS["related"]} "thông liên thất" (có biểu hiện); '
        '"co giật" (có biểu hiện — tiền sử gia đình)',
        '- [CHUNK:11] "low"',
        "## OMIM:2 (OMIM:2)",
        WORDS["no_passages"],
        "## Three (OMIM:3)",
        WORDS["no_quotes"],
        "## Four (OMIM:4)",
        WORDS["read_failed"],
        WORDS["footer"]]


def test_notes_block_token_budget_stops_for_every_later_disease(monkeypatch):
    monkeypatch.setattr(reading, "count_tokens", lambda text: len(text.split()))
    monkeypatch.setitem(reading.SUMMARY["reading"], "max_note_tokens", 8)
    notes = [_note("OMIM:1", (11, "a b", [], 90), (12, "c d", [], 80)),    # 4 tokens a line: both fit (8)
             _note("OMIM:2", (21, "e", [], 99)),                           # 3 more would make 11: cut
             _note("OMIM:3", (31, "f", [], 0))]                            # nothing kept anyway
    lines = notes_block(CASE, _ranking(_suggestion("OMIM:1", "One"), _suggestion("OMIM:2", "Two"),
                                       _suggestion("OMIM:3", "Three")), notes).splitlines()
    assert lines == [WORDS["header"], "## One (OMIM:1)", '- [CHUNK:11] "a b"', '- [CHUNK:12] "c d"',
                     "## Two (OMIM:2)", WORDS["over_budget"], "## Three (OMIM:3)", WORDS["no_quotes"], WORDS["footer"]]


def test_notes_block_empty_without_listed_diseases():
    assert notes_block(CASE, _ranking(_suggestion("OMIM:9", None, kind="none")), []) == ""


def test_guard_accepts_block_chunks_in_the_answer_right_after():
    from agent.guard import allowed_codes
    block = notes_block(CASE, _ranking(_suggestion("OMIM:1", "One")), [_note("OMIM:1", (11, "x", [], 50),
                                                                                (12, "y", [], 40))])
    state = seed_case([row("f1", "thông liên thất", "HP:0001629")])
    state["messages"] = [HumanMessage("Thai có thông liên thất."), call("analyze_findings", "c1"),
                         ToolMessage(block, tool_call_id="c1"), AIMessage("Bệnh này … [CHUNK:11] [CHUNK:12].")]
    assert {"CHUNK:11", "CHUNK:12"} <= allowed_codes(state)
    state["messages"].append(HumanMessage("Còn gì?"))
    state["messages"].append(AIMessage("[CHUNK:11]"))
    assert "CHUNK:11" not in allowed_codes(state)   # a later doctor turn must look it up again (T128)
